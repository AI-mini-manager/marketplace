"""Calendar plugin for the assistant (read-only). Python standard library only.

Reads one or more calendars from their private iCal (ICS) address, e.g. the
Google Calendar "Secret address in iCal format" or an Outlook.com /
Microsoft 365 "Publish calendar" ICS link.

Tool calls: one JSON line on stdin -> one JSON line on stdout.
  {"id": 1, "tool": "events", "args": {"day": "tomorrow"}}

Commands (run in this folder):
  python calendar_plugin.py add <url> [name]   add a calendar
  python calendar_plugin.py list               list your calendars
  python calendar_plugin.py remove <name|number>
  python calendar_plugin.py status             check every calendar and show the next event

(The file is not called calendar.py on purpose: that name would hide
Python's own `calendar` module.)
"""
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import zoneinfo
except ImportError:  # Python < 3.9
    zoneinfo = None

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(HERE, "settings.json")  # {"calendars": [{"name": "...", "url": "..."}], "clock": "24h"}
CACHE_DIR = os.path.join(HERE, "cache")
CACHE_SECS = 600  # 10 minutes
HTTP_TIMEOUT = 15
MAX_DOWNLOAD = 30 * 1024 * 1024
MAX_OUTPUT = 3500  # the assistant cuts output at 4000 characters
MAX_DAYS = 14
NEXT_EVENT_LOOKAHEAD_DAYS = 60
USER_AGENT = "assistant-calendar-plugin/0.1 (+https://github.com/AI-mini-manager/marketplace)"

NOT_SET_UP = ("Your calendar isn't set up yet: run `python calendar_plugin.py add <your calendar's secret iCal address>` "
              "in the calendar plugin folder (see its README).")

WEEKDAY_CODES = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August",
               "September", "October", "November", "December"]

# Windows time zone names (used by Outlook / Exchange in TZID) -> IANA names.
WINDOWS_ZONES = {
    "Dateline Standard Time": "Etc/GMT+12",
    "UTC-11": "Etc/GMT+11",
    "Hawaiian Standard Time": "Pacific/Honolulu",
    "Alaskan Standard Time": "America/Anchorage",
    "Pacific Standard Time": "America/Los_Angeles",
    "Pacific Standard Time (Mexico)": "America/Tijuana",
    "US Mountain Standard Time": "America/Phoenix",
    "Mountain Standard Time": "America/Denver",
    "Mountain Standard Time (Mexico)": "America/Mazatlan",
    "Central America Standard Time": "America/Guatemala",
    "Central Standard Time": "America/Chicago",
    "Central Standard Time (Mexico)": "America/Mexico_City",
    "Canada Central Standard Time": "America/Regina",
    "SA Pacific Standard Time": "America/Bogota",
    "Eastern Standard Time": "America/New_York",
    "US Eastern Standard Time": "America/Indiana/Indianapolis",
    "Venezuela Standard Time": "America/Caracas",
    "Atlantic Standard Time": "America/Halifax",
    "SA Western Standard Time": "America/La_Paz",
    "Pacific SA Standard Time": "America/Santiago",
    "Newfoundland Standard Time": "America/St_Johns",
    "E. South America Standard Time": "America/Sao_Paulo",
    "Argentina Standard Time": "America/Argentina/Buenos_Aires",
    "SA Eastern Standard Time": "America/Cayenne",
    "UTC": "Etc/UTC",
    "Coordinated Universal Time": "Etc/UTC",
    "GMT Standard Time": "Europe/London",
    "Greenwich Standard Time": "Atlantic/Reykjavik",
    "Morocco Standard Time": "Africa/Casablanca",
    "W. Europe Standard Time": "Europe/Berlin",
    "Central Europe Standard Time": "Europe/Budapest",
    "Romance Standard Time": "Europe/Paris",
    "Central European Standard Time": "Europe/Warsaw",
    "W. Central Africa Standard Time": "Africa/Lagos",
    "GTB Standard Time": "Europe/Bucharest",
    "E. Europe Standard Time": "Europe/Chisinau",
    "FLE Standard Time": "Europe/Kiev",
    "Israel Standard Time": "Asia/Jerusalem",
    "Jerusalem Standard Time": "Asia/Jerusalem",
    "Egypt Standard Time": "Africa/Cairo",
    "South Africa Standard Time": "Africa/Johannesburg",
    "Jordan Standard Time": "Asia/Amman",
    "Middle East Standard Time": "Asia/Beirut",
    "Turkey Standard Time": "Europe/Istanbul",
    "Russian Standard Time": "Europe/Moscow",
    "Arab Standard Time": "Asia/Riyadh",
    "E. Africa Standard Time": "Africa/Nairobi",
    "Iran Standard Time": "Asia/Tehran",
    "Arabian Standard Time": "Asia/Dubai",
    "Pakistan Standard Time": "Asia/Karachi",
    "India Standard Time": "Asia/Kolkata",
    "Nepal Standard Time": "Asia/Kathmandu",
    "Bangladesh Standard Time": "Asia/Dhaka",
    "SE Asia Standard Time": "Asia/Bangkok",
    "China Standard Time": "Asia/Shanghai",
    "Singapore Standard Time": "Asia/Singapore",
    "Taipei Standard Time": "Asia/Taipei",
    "W. Australia Standard Time": "Australia/Perth",
    "Tokyo Standard Time": "Asia/Tokyo",
    "Korea Standard Time": "Asia/Seoul",
    "Cen. Australia Standard Time": "Australia/Adelaide",
    "AUS Central Standard Time": "Australia/Darwin",
    "E. Australia Standard Time": "Australia/Brisbane",
    "AUS Eastern Standard Time": "Australia/Sydney",
    "Tasmania Standard Time": "Australia/Hobart",
    "New Zealand Standard Time": "Pacific/Auckland",
}
UTC_NAMES = {"UTC", "GMT", "Z", "ETC/UTC", "ETC/GMT", "UNIVERSAL", "ZULU", "COORDINATED UNIVERSAL TIME"}


class PluginError(Exception):
    pass


def log(*a):
    print(*a, file=sys.stderr)


# ---------- settings ----------

def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def settings():
    return read_json(SETTINGS_FILE)


def calendars():
    cals = []
    for i, c in enumerate(settings().get("calendars") or []):
        if isinstance(c, str):
            c = {"url": c}
        if isinstance(c, dict) and str(c.get("url") or "").strip():
            cals.append({"name": str(c.get("name") or f"Calendar {i + 1}"), "url": str(c["url"]).strip()})
    return cals


def safe_url(url):
    """The address without its secret part, for messages."""
    try:
        p = urllib.parse.urlsplit(url)
        if p.scheme == "file":
            return "a local file"
        return p.netloc or "the calendar address"
    except ValueError:
        return "the calendar address"


# ---------- downloading with a 10-minute cache ----------

def normalize_url(url):
    url = url.strip()
    if url.lower().startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    return url


def cache_path(url):
    return os.path.join(CACHE_DIR, hashlib.sha256(url.encode()).hexdigest()[:20] + ".ics")


def download(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/calendar, */*"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        data = r.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise PluginError("That calendar is too big to read (over 30 MB).")
    text = data.decode("utf-8", errors="replace").lstrip("﻿")
    if "BEGIN:VCALENDAR" not in text[:5000].upper():
        raise PluginError(f"The address for {safe_url(url)} didn't return a calendar (iCal) file. "
                          "Use the calendar's secret/private iCal (ICS) address; see the README.")
    return text


def fetch_ics(cal, force=False):
    url = normalize_url(cal["url"])
    path = cache_path(url)
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        age = None
    if age is not None and age < CACHE_SECS and not force:
        with open(path, encoding="utf-8") as f:
            return f.read()
    try:
        text = download(url)
    except urllib.error.HTTPError as e:
        log("calendar download failed:", e.code)
        if e.code in (401, 403, 404, 410):
            raise PluginError(f"The calendar \"{cal['name']}\" refused its address (HTTP {e.code}). It may have been "
                              "reset or unpublished; copy the secret iCal address again and re-add it.")
        return stale_or_raise(path, cal, f"HTTP {e.code}")
    except (urllib.error.URLError, OSError) as e:
        log("calendar download failed:", repr(e))
        return stale_or_raise(path, cal, "no connection")
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError as e:
        log("couldn't write cache:", e)
    return text


def stale_or_raise(path, cal, why):
    try:
        with open(path, encoding="utf-8") as f:
            log(f"using the older saved copy of {cal['name']} ({why})")
            return f.read()
    except OSError:
        raise PluginError(f"I couldn't download the calendar \"{cal['name']}\" ({why}). Check the internet connection.")


# ---------- ICS parsing ----------

def unfold(text):
    lines = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and lines:
            lines[-1] += line[1:]
        elif line.strip():
            lines.append(line)
    return lines


def split_unquoted(s, sep):
    out, cur, inq = [], [], False
    for ch in s:
        if ch == '"':
            inq = not inq
        if ch == sep and not inq:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


def parse_line(line):
    inq = False
    for i, ch in enumerate(line):
        if ch == '"':
            inq = not inq
        elif ch == ":" and not inq:
            head, value = line[:i], line[i + 1:]
            break
    else:
        return None
    parts = split_unquoted(head, ";")
    params = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return parts[0].strip().upper(), params, value


def parse_components(text):
    root = {"type": "ROOT", "props": [], "children": []}
    stack = [root]
    for line in unfold(text):
        p = parse_line(line)
        if not p:
            continue
        name, params, value = p
        if name == "BEGIN":
            comp = {"type": value.strip().upper(), "props": [], "children": []}
            stack[-1]["children"].append(comp)
            stack.append(comp)
        elif name == "END":
            if len(stack) > 1:
                stack.pop()
        else:
            stack[-1]["props"].append((name, params, value))
    return root


def walk(comp, kind):
    for ch in comp["children"]:
        if ch["type"] == kind:
            yield ch
        yield from walk(ch, kind)


def prop(comp, name):
    for n, params, value in comp["props"]:
        if n == name:
            return params, value
    return None, None


def props(comp, name):
    return [(params, value) for n, params, value in comp["props"] if n == name]


def unescape(s):
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), s or "").strip()


def parse_offset(s):
    m = re.fullmatch(r"\s*([+-])(\d{2})(\d{2})(\d{2})?\s*", s or "")
    if not m:
        raise ValueError(f"bad UTC offset {s!r}")
    secs = int(m.group(2)) * 3600 + int(m.group(3)) * 60 + int(m.group(4) or 0)
    return dt.timedelta(seconds=-secs if m.group(1) == "-" else secs)


def parse_duration(s):
    m = re.fullmatch(r"\s*([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?\s*", s or "")
    if not m:
        return None
    sign, w, d, h, mi, sec = m.groups()
    td = dt.timedelta(weeks=int(w or 0), days=int(d or 0), hours=int(h or 0), minutes=int(mi or 0), seconds=int(sec or 0))
    return -td if sign == "-" else td


def parse_value(value, params, zones, tzid=None):
    """-> date (all-day), aware datetime, or naive datetime (floating time)."""
    v = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", v):
        return dt.date(int(v[0:4]), int(v[4:6]), int(v[6:8]))
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})?(Z)?", v)
    if not m:
        raise ValueError(f"bad date {v!r}")
    y, mo, d, h, mi, s = (int(x or 0) for x in m.groups()[:6])
    when = dt.datetime(y, mo, d, h, mi, min(s, 59))
    if m.group(7):
        return when.replace(tzinfo=dt.timezone.utc)
    tzid = params.get("TZID") or tzid
    if tzid:
        tz = zones.get(tzid)
        return when.replace(tzinfo=tz) if tz else when
    return when


def parse_multi(params, value, zones):
    out = []
    for part in value.split(","):
        part = part.strip()
        if not part or "/" in part:  # PERIOD values are not supported
            continue
        try:
            out.append(parse_value(part, params, zones))
        except ValueError:
            pass
    return out


# ---------- time zones ----------

_local_zone_name = None


def local_zone_names():
    """Names (Windows and IANA) of this computer's own time zone, for the no-tzdata fallback."""
    global _local_zone_name
    if _local_zone_name is None:
        names = set()
        if os.name == "nt":
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                    r"SYSTEM\CurrentControlSet\Control\TimeZoneInformation") as k:
                    key = winreg.QueryValueEx(k, "TimeZoneKeyName")[0]
                names.add(key)
                if key in WINDOWS_ZONES:
                    names.add(WINDOWS_ZONES[key])
            except OSError:
                pass
        else:
            tz = os.environ.get("TZ", "").lstrip(":")
            if tz:
                names.add(tz)
            try:
                link = os.path.realpath("/etc/localtime")
                if "zoneinfo/" in link:
                    names.add(link.split("zoneinfo/", 1)[1])
            except OSError:
                pass
        _local_zone_name = names
    return _local_zone_name


def zone_info(name):
    if zoneinfo is None or not name:
        return None
    try:
        return zoneinfo.ZoneInfo(name)
    except Exception:  # ZoneInfoNotFoundError (no tzdata), ValueError for odd keys
        return None


def nth_weekday(year, month, n, wd):
    """n-th (1..5, or -1..-5) weekday wd (0=Monday) of a month, or None."""
    days = days_in_month(year, month)
    if n > 0:
        first = dt.date(year, month, 1)
        d = 1 + (wd - first.weekday()) % 7 + (n - 1) * 7
    else:
        last = dt.date(year, month, days)
        d = days - (last.weekday() - wd) % 7 + (n + 1) * 7
    return dt.date(year, month, d) if 1 <= d <= days else None


def days_in_month(year, month):
    nxt = dt.date(year + (month == 12), month % 12 + 1, 1)
    return (nxt - dt.timedelta(days=1)).day


class VTimezone(dt.tzinfo):
    """A tzinfo built from the calendar's own VTIMEZONE block (used when tzdata is missing)."""

    def __init__(self, comp):
        self.tzid = (prop(comp, "TZID")[1] or "").strip()
        self.rules = []
        for ch in comp["children"]:
            if ch["type"] not in ("STANDARD", "DAYLIGHT"):
                continue
            start = parse_value(prop(ch, "DTSTART")[1] or "19700101T000000", {}, {})
            if not isinstance(start, dt.datetime):
                start = dt.datetime.combine(start, dt.time())
            rr = parse_rrule(prop(ch, "RRULE")[1]) if prop(ch, "RRULE")[1] else None
            rdates = []
            for params, value in props(ch, "RDATE"):
                for d in parse_multi({"VALUE": params.get("VALUE", "")}, value, {}):
                    rdates.append(d if isinstance(d, dt.datetime) else dt.datetime.combine(d, start.time()))
            self.rules.append({
                "start": start.replace(tzinfo=None),
                "from": parse_offset(prop(ch, "TZOFFSETFROM")[1]),
                "to": parse_offset(prop(ch, "TZOFFSETTO")[1]),
                "rrule": rr, "rdates": rdates,
            })
        if not self.rules:
            raise ValueError("empty VTIMEZONE")
        self._years = {}

    def _onsets(self, year):
        if year in self._years:
            return self._years[year]
        out = []
        for r in self.rules:
            s = r["start"]
            if r["rrule"]:
                if s.year <= year:
                    until = None
                    if r["rrule"]["UNTIL"]:
                        try:  # UTC or local; close enough for picking a year's transitions
                            u = parse_value(r["rrule"]["UNTIL"], {}, {})
                            until = u.replace(tzinfo=None) if isinstance(u, dt.datetime) else dt.datetime.combine(u, dt.time(23, 59))
                        except ValueError:
                            until = None
                    for d in year_onsets(r["rrule"], s.date(), year):
                        when = dt.datetime.combine(d, s.time())
                        if when >= s and (until is None or when <= until):
                            out.append((when, r["to"]))
            elif s.year == year:
                out.append((s, r["to"]))
            out.extend((d.replace(tzinfo=None), r["to"]) for d in r["rdates"] if d.year == year)
        self._years[year] = out
        return out

    def utcoffset(self, when):
        if when is None:
            return self.rules[0]["to"]
        w = when.replace(tzinfo=None)
        best = None
        for y in (w.year - 1, w.year):
            for onset, off in self._onsets(y):
                if onset <= w and (best is None or onset > best[0]):
                    best = (onset, off)
        if best is None:
            return min(self.rules, key=lambda r: r["start"])["from"]
        return best[1]

    def dst(self, when):
        return dt.timedelta(0)

    def tzname(self, when):
        return self.tzid

    def fromutc(self, when):
        u = when.replace(tzinfo=None)
        for off in sorted({r["to"] for r in self.rules}, reverse=True):
            if self.utcoffset(u + off) == off:
                return (u + off).replace(tzinfo=self)
        return (u + self.utcoffset(u)).replace(tzinfo=self)


def year_onsets(rr, sdate, year):
    months = rr["BYMONTH"] or [sdate.month]
    out = []
    for m in months:
        out.extend(month_candidates(rr, year, m, sdate))
    return sorted(out)


class Zones:
    def __init__(self, root):
        self.vtz = {}
        for comp in walk(root, "VTIMEZONE"):
            try:
                vt = VTimezone(comp)
                self.vtz[vt.tzid] = vt
            except (ValueError, TypeError) as e:
                log("ignoring a VTIMEZONE:", e)
        self.cache = {}

    def get(self, tzid):
        tzid = (tzid or "").strip().strip('"')
        if tzid not in self.cache:
            self.cache[tzid] = self.resolve(tzid)
        return self.cache[tzid]

    def resolve(self, tzid):
        """tzinfo for a TZID, or None to treat the time as this computer's local time."""
        if tzid.upper() in UTC_NAMES:
            return dt.timezone.utc
        # 1. IANA name (also "/mozilla.org/.../Europe/Berlin" style prefixes)
        parts = tzid.strip("/").split("/")
        for i in range(len(parts)):
            tz = zone_info("/".join(parts[i:]))
            if tz:
                return tz
        # 2. Windows name, as Outlook writes it
        tz = zone_info(WINDOWS_ZONES.get(tzid))
        if tz:
            return tz
        # 3. Without tzdata: same zone as this computer -> local time is exact
        local = local_zone_names()
        if tzid in local or WINDOWS_ZONES.get(tzid) in local:
            return None
        # 4. The calendar's own VTIMEZONE rules
        if tzid in self.vtz:
            return self.vtz[tzid]
        # 5. A fixed offset written in the name, e.g. "(UTC+02:00) Athens" or "GMT-0500"
        m = re.search(r"(?:UTC|GMT)\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?", tzid, re.I)
        if m:
            off = dt.timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0))
            return dt.timezone(-off if m.group(1) == "-" else off)
        log(f"unknown time zone {tzid!r}; treating its times as local time (install tzdata: pip install tzdata)")
        return None


# ---------- recurrence (RRULE) ----------

def parse_rrule(value):
    rr = {}
    for part in (value or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            rr[k.strip().upper()] = v.strip()
    out = {"FREQ": rr.get("FREQ", "").upper(), "RAW": rr}
    try:
        out["INTERVAL"] = max(1, int(rr.get("INTERVAL") or 1))
    except ValueError:
        out["INTERVAL"] = 1
    try:
        out["COUNT"] = int(rr["COUNT"]) if "COUNT" in rr else None
    except ValueError:
        out["COUNT"] = None
    out["UNTIL"] = rr.get("UNTIL")
    byday = []
    for item in (rr.get("BYDAY") or "").split(","):
        m = re.fullmatch(r"\s*([+-]?\d{1,2})?(MO|TU|WE|TH|FR|SA|SU)\s*", item.upper())
        if m:
            byday.append((int(m.group(1)) if m.group(1) else None, WEEKDAY_CODES[m.group(2)]))
    out["BYDAY"] = byday

    def ints(key):
        vals = []
        for x in (rr.get(key) or "").split(","):
            try:
                vals.append(int(x))
            except ValueError:
                pass
        return vals
    out["BYMONTH"] = ints("BYMONTH")
    out["BYMONTHDAY"] = ints("BYMONTHDAY")
    out["BYSETPOS"] = ints("BYSETPOS")
    out["WKST"] = WEEKDAY_CODES.get((rr.get("WKST") or "MO").upper(), 0)
    return out


def rrule_until(rr, start, tz):
    """UNTIL as the same kind of value as the event's start (date, or naive wall time in the event's zone)."""
    u = rr.get("UNTIL")
    if not u:
        return None
    try:
        val = parse_value(u, {}, {})
    except ValueError:
        return None
    if not isinstance(start, dt.datetime):
        return val.date() if isinstance(val, dt.datetime) else val
    if not isinstance(val, dt.datetime):
        return dt.datetime.combine(val, dt.time(23, 59, 59))
    if val.tzinfo is not None:  # UTC
        if tz is not None:
            return val.astimezone(tz).replace(tzinfo=None)
        if start.tzinfo is None:  # floating / local
            return val.astimezone().replace(tzinfo=None)
        return val.replace(tzinfo=None)
    return val


def month_candidates(rr, year, month, sdate):
    days = days_in_month(year, month)
    if rr["BYDAY"]:
        out = set()
        for n, wd in rr["BYDAY"]:
            if n:
                d = nth_weekday(year, month, n, wd)
                if d:
                    out.add(d)
            else:
                first = dt.date(year, month, 1)
                d = 1 + (wd - first.weekday()) % 7
                while d <= days:
                    out.add(dt.date(year, month, d))
                    d += 7
        if rr["BYMONTHDAY"]:
            allowed = {md if md > 0 else days + md + 1 for md in rr["BYMONTHDAY"]}
            out = {d for d in out if d.day in allowed}
        return sorted(out)
    if rr["BYMONTHDAY"]:
        out = set()
        for md in rr["BYMONTHDAY"]:
            d = md if md > 0 else days + md + 1
            if 1 <= d <= days:
                out.add(dt.date(year, month, d))
        return sorted(out)
    return [dt.date(year, month, sdate.day)] if sdate.day <= days else []


def rrule_iter(rr, start, until, stop_date):
    """Yield occurrence starts (date or naive datetime) in order, DTSTART first.

    stop_date: stop once the rule's periods are past this date."""
    is_dt = isinstance(start, dt.datetime)
    sdate = start.date() if is_dt else start
    tod = start.time() if is_dt else None
    freq, interval, count = rr["FREQ"], rr["INTERVAL"], rr["COUNT"]
    yield start
    emitted = 1
    if count is not None and emitted >= count:
        return
    if freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        log(f"unsupported repeat rule FREQ={freq}; showing only the first time")
        return
    week0 = sdate - dt.timedelta(days=(sdate.weekday() - rr["WKST"]) % 7)
    period = 0
    while True:
        if freq == "DAILY":
            day = sdate + dt.timedelta(days=period * interval)
            pstart = day
            cands = [day]
            if rr["BYDAY"]:
                cands = [d for d in cands if d.weekday() in {wd for _, wd in rr["BYDAY"]}]
            if rr["BYMONTHDAY"]:
                cands = [d for d in cands if d.day in {md if md > 0 else days_in_month(d.year, d.month) + md + 1
                                                       for md in rr["BYMONTHDAY"]}]
        elif freq == "WEEKLY":
            pstart = week0 + dt.timedelta(days=7 * period * interval)
            wds = sorted({wd for _, wd in rr["BYDAY"]}) or [sdate.weekday()]
            cands = sorted(pstart + dt.timedelta(days=(wd - rr["WKST"]) % 7) for wd in wds)
        elif freq == "MONTHLY":
            idx = sdate.year * 12 + sdate.month - 1 + period * interval
            y, m = divmod(idx, 12)
            m += 1
            pstart = dt.date(y, m, 1)
            cands = [] if rr["BYMONTH"] and m not in rr["BYMONTH"] else month_candidates(rr, y, m, sdate)
        else:  # YEARLY
            y = sdate.year + period * interval
            if y > 9998:
                return
            pstart = dt.date(y, 1, 1)
            cands = year_onsets(rr, sdate, y)
        if freq != "DAILY" and rr["BYMONTH"] and freq != "MONTHLY":
            cands = [d for d in cands if d.month in rr["BYMONTH"]]
        elif freq == "DAILY" and rr["BYMONTH"]:
            cands = [d for d in cands if d.month in rr["BYMONTH"]]
        if rr["BYSETPOS"] and cands:
            picked = []
            for pos in rr["BYSETPOS"]:
                i = pos - 1 if pos > 0 else len(cands) + pos
                if 0 <= i < len(cands):
                    picked.append(cands[i])
            cands = sorted(set(picked))
        if pstart > stop_date:
            return
        for d in cands:
            if d <= sdate:
                continue
            val = dt.datetime.combine(d, tod) if is_dt else d
            if until is not None and val > until:
                return
            yield val
            emitted += 1
            if count is not None and emitted >= count:
                return
        period += 1


# ---------- events -> occurrences in local time ----------

def to_local(value):
    """date stays a date; aware datetime -> naive local; naive (floating) stays as is."""
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            return value.astimezone().replace(tzinfo=None)
        return value
    return value


def instant_key(value, all_day):
    v = to_local(value)
    if all_day:
        return v.date() if isinstance(v, dt.datetime) else v
    if not isinstance(v, dt.datetime):
        return dt.datetime.combine(v, dt.time())
    return v


def load_events(text, cal_name):
    root = parse_components(text)
    zones = Zones(root)
    events = []
    for comp in walk(root, "VEVENT"):
        params, value = prop(comp, "DTSTART")
        if value is None:
            continue
        status = (prop(comp, "STATUS")[1] or "").strip().upper()
        try:
            start = parse_value(value, params, zones)
        except ValueError as e:
            log("skipping an event:", e)
            continue
        all_day = not isinstance(start, dt.datetime)
        end = None
        eparams, evalue = prop(comp, "DTEND")
        if evalue:
            try:
                end = parse_value(evalue, eparams, zones)
            except ValueError:
                end = None
        if end is not None and isinstance(end, dt.datetime) != (not all_day):
            end = None
        if end is not None:
            if all_day:
                duration = end - start
            elif (start.tzinfo is None) != (end.tzinfo is None):
                duration = end.replace(tzinfo=None) - start.replace(tzinfo=None)
            else:
                duration = end - start
        else:
            duration = parse_duration(prop(comp, "DURATION")[1]) or (dt.timedelta(days=1) if all_day else dt.timedelta(0))
        if duration < dt.timedelta(0):
            duration = dt.timedelta(0)
        if all_day and duration < dt.timedelta(days=1):
            duration = dt.timedelta(days=1)
        exdates = set()
        for p, v in props(comp, "EXDATE"):
            for x in parse_multi(p, v, zones):
                exdates.add(instant_key(x, all_day))
        rdates = []
        for p, v in props(comp, "RDATE"):
            rdates.extend(parse_multi(p, v, zones))
        rid = None
        rp, rv = prop(comp, "RECURRENCE-ID")
        if rv:
            try:
                rid = instant_key(parse_value(rv, rp, zones), all_day)
            except ValueError:
                rid = None
        rrule_val = prop(comp, "RRULE")[1]
        events.append({
            "uid": (prop(comp, "UID")[1] or "").strip(),
            "title": unescape(prop(comp, "SUMMARY")[1]) or "Untitled event",
            "location": unescape(prop(comp, "LOCATION")[1]),
            "start": start, "duration": duration, "all_day": all_day,
            "rrule": parse_rrule(rrule_val) if rrule_val else None,
            "exdates": exdates, "rdates": rdates, "recurrence_id": rid,
            "cancelled": status == "CANCELLED", "calendar": cal_name,
        })
    return events


def occurrences(events, win_start, win_end):
    """All occurrences overlapping [win_start, win_end) (naive local datetimes), sorted."""
    overridden = {(e["uid"], e["recurrence_id"]) for e in events if e["recurrence_id"] is not None}
    stop_date = win_end.date() + dt.timedelta(days=2)
    out = []
    for e in events:
        if e["cancelled"]:
            continue
        start = e["start"]
        tz = start.tzinfo if isinstance(start, dt.datetime) else None
        if e["rrule"] and e["recurrence_id"] is None:
            wall = start.replace(tzinfo=None) if isinstance(start, dt.datetime) else start
            until = rrule_until(e["rrule"], start, tz)
            starts = []
            for occ in rrule_iter(e["rrule"], wall, until, stop_date):
                starts.append(occ.replace(tzinfo=tz) if isinstance(occ, dt.datetime) and tz else occ)
            starts.extend(e["rdates"])
        else:
            starts = [start]
        seen = set()
        for s in starts:
            key = instant_key(s, e["all_day"])
            if key in seen or key in e["exdates"]:
                continue
            seen.add(key)
            if e["recurrence_id"] is None and e["rrule"] and (e["uid"], key) in overridden:
                continue
            if e["all_day"]:
                d0 = key
                d1 = d0 + dt.timedelta(days=max(1, e["duration"].days))
                if d0 < win_end.date() + (dt.timedelta(days=1) if win_end.time() else dt.timedelta(0)) and d1 > win_start.date():
                    out.append({"start": dt.datetime.combine(d0, dt.time()), "end": dt.datetime.combine(d1, dt.time()),
                                "all_day": True, "title": e["title"], "location": e["location"]})
            else:
                ls = key
                le = ls + e["duration"]
                if ls < win_end and (le > win_start or ls >= win_start):
                    out.append({"start": ls, "end": le, "all_day": False,
                                "title": e["title"], "location": e["location"]})
    uniq = {}
    for o in out:
        uniq.setdefault((o["title"].lower(), o["start"], o["all_day"]), o)
    return sorted(uniq.values(), key=lambda o: (o["start"], not o["all_day"], o["title"].lower()))


def all_events():
    cals = calendars()
    if not cals:
        raise PluginError(NOT_SET_UP)
    events, errors = [], []
    for cal in cals:
        try:
            events.extend(load_events(fetch_ics(cal), cal["name"]))
        except PluginError as e:
            errors.append(str(e))
    if errors and not events:
        raise PluginError(" ".join(errors))
    return events, errors


# ---------- spoken output ----------

def clock_24h():
    return str(settings().get("clock", "24h")).lower() not in ("12h", "12", "am/pm", "ampm")


def fmt_time(t):
    if clock_24h():
        return f"{t.hour}:{t.minute:02d}"
    h = t.hour % 12 or 12
    return f"{h}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def day_label(d, today):
    if d == today:
        return "today"
    if d == today + dt.timedelta(days=1):
        return "tomorrow"
    if d == today - dt.timedelta(days=1):
        return "yesterday"
    if today < d < today + dt.timedelta(days=7):
        return f"on {DAY_NAMES[d.weekday()]}"
    return f"on {DAY_NAMES[d.weekday()]}, {MONTH_NAMES[d.month - 1]} {d.day}"


def describe(o, day_start, day_end):
    if o["all_day"]:
        return f"{o['title']} (all day)"
    if o["start"] < day_start:
        if o["end"] < day_end:
            return f"{o['title']} (until {fmt_time(o['end'])})"
        return f"{o['title']} (all day)"
    return f"{o['title']} at {fmt_time(o['start'])}"


def day_items(occ, d):
    ds = dt.datetime.combine(d, dt.time())
    de = ds + dt.timedelta(days=1)
    items = [o for o in occ if o["start"] < de and (o["end"] > ds or (o["start"] >= ds and not o["all_day"]))]
    return [describe(o, ds, de) for o in items]


def plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def parse_day(text, today):
    s = str(text or "today").strip().lower()
    if s in ("", "today", "now"):
        return today
    if s == "tomorrow":
        return today + dt.timedelta(days=1)
    if s == "yesterday":
        return today - dt.timedelta(days=1)
    for i, name in enumerate(DAY_NAMES):
        if s in (name.lower(), name.lower()[:3], "next " + name.lower()):
            return today + dt.timedelta(days=(i - today.weekday()) % 7 or (7 if s.startswith("next") else 0))
    try:
        return dt.date.fromisoformat(s[:10])
    except ValueError:
        raise PluginError(f"I didn't understand the day {text!r}. Use today, tomorrow, a weekday, or a date like 2026-12-24.")


def now_local():
    return dt.datetime.now().replace(microsecond=0)


def tool_events(args):
    today = now_local().date()
    first = parse_day(args.get("day"), today)
    days = args.get("days", 1)
    try:
        days = int(days if days not in (None, "") else 1)
    except (TypeError, ValueError):
        raise PluginError("'days' must be a whole number from 1 to 14.")
    if not 1 <= days <= MAX_DAYS:
        raise PluginError("'days' must be from 1 to 14.")
    win_start = dt.datetime.combine(first, dt.time())
    win_end = win_start + dt.timedelta(days=days)
    events, errors = all_events()
    occ = occurrences(events, win_start, win_end)
    note = (" (" + " ".join(errors) + ")") if errors else ""
    if days == 1:
        items = day_items(occ, first)
        label = day_label(first, today)
        if not items:
            return f"You have nothing on your calendar {label}.{note}"
        return clip(f"You have {plural(len(items), 'event')} {label}: " + ", ".join(items) + "." + note)
    parts = []
    total = 0
    for i in range(days):
        d = first + dt.timedelta(days=i)
        items = day_items(occ, d)
        if items:
            total += len(items)
            label = day_label(d, today)
            label = label[3:] if label.startswith("on ") else label
            parts.append(f"{label[0].upper() + label[1:]}: " + ", ".join(items) + ".")
    if first == today:
        span = f"the next {days} days"
    else:
        label = day_label(first, today)
        span = f"the {days} days starting {label[3:] if label.startswith('on ') else label}"
    if not parts:
        return f"You have nothing on your calendar in {span}.{note}"
    tail = " The other days are free." if len(parts) < days else ""
    return clip(f"In {span} you have {plural(total, 'event')}. " + " ".join(parts) + tail + note)


def tool_events_today(args):
    return tool_events({"day": "today"})


def tool_next_event(args):
    now = now_local()
    today = now.date()
    events, errors = all_events()
    occ = occurrences(events, now, now + dt.timedelta(days=NEXT_EVENT_LOOKAHEAD_DAYS))
    upcoming = [o for o in occ if (not o["all_day"] and o["start"] >= now) or (o["all_day"] and o["start"].date() > today)]
    if not upcoming:
        return f"You have no upcoming events in the next {NEXT_EVENT_LOOKAHEAD_DAYS} days."
    o = upcoming[0]
    d = o["start"].date()
    where = f" at {o['location'].splitlines()[0]}" if o["location"] else ""
    if o["all_day"]:
        return f"Your next event is {o['title']}, all day {day_label(d, today)}{where}."
    mins = int((o["start"] - now).total_seconds() // 60)
    if mins < 60:
        until = f", in {plural(mins, 'minute')}" if mins > 0 else ", starting now"
    elif mins < 24 * 60:
        h, m = divmod(mins, 60)
        until = f", in {plural(h, 'hour')}" + (f" {plural(m, 'minute')}" if m else "")
    else:
        until = ""
    also = [x for x in upcoming[1:] if x["start"] == o["start"] and not x["all_day"]]
    extra = (" (and also " + ", ".join(x["title"] for x in also) + ")") if also else ""
    return f"Your next event is {o['title']}{extra} {day_label(d, today)} at {fmt_time(o['start'])}{where}{until}."


def clip(s):
    if len(s) <= MAX_OUTPUT:
        return s
    cut = s[:MAX_OUTPUT].rsplit(", ", 1)[0]
    return cut + ", and more."


TOOLS = {
    "events_today": tool_events_today,
    "events": tool_events,
    "next_event": tool_next_event,
}


def handle(line):
    try:
        req = json.loads(line)
    except ValueError:
        return {"id": None, "ok": False, "error": "Bad request: the input is not valid JSON."}
    if not isinstance(req, dict):
        return {"id": None, "ok": False, "error": "Bad request: expected a JSON object."}
    rid = req.get("id")
    try:
        fn = TOOLS.get(req.get("tool"))
        if not fn:
            raise PluginError(f"Unknown tool {req.get('tool')!r}. Available: {', '.join(TOOLS)}.")
        args = req.get("args")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise PluginError("Bad request: 'args' must be a JSON object.")
        return {"id": rid, "ok": True, "output": fn(args)}
    except PluginError as e:
        return {"id": rid, "ok": False, "error": str(e)}
    except Exception as e:  # never crash without a reply
        log("unexpected error:", repr(e))
        return {"id": rid, "ok": False, "error": f"Something went wrong reading the calendar ({type(e).__name__}: {e})."}


# ---------- setup commands ----------

def cmd_add(argv):
    if not argv:
        print("Usage: python calendar_plugin.py add <secret iCal address> [name]")
        sys.exit(2)
    url = normalize_url(argv[0])
    name = " ".join(argv[1:]).strip()
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ("http", "https", "file"):
        print("That doesn't look like a calendar address. It should start with https:// (or webcal://).")
        sys.exit(2)
    data = settings()
    cals = [c for c in (data.get("calendars") or []) if isinstance(c, dict)]
    if any(normalize_url(str(c.get("url", ""))) == url for c in cals):
        print("That calendar is already added.")
        return
    name = name or f"Calendar {len(cals) + 1}"
    cal = {"name": name, "url": url}
    try:
        events = load_events(fetch_ics(cal, force=True), name)
        print(f"OK: read {plural(len(events), 'event')} from {safe_url(url)}.")
    except PluginError as e:
        print(f"Warning: {e}\nSaved anyway; fix the address if this keeps failing.")
    cals.append(cal)
    data["calendars"] = cals
    write_json(SETTINGS_FILE, data)
    print(f"Added \"{name}\". Keep settings.json private: the address gives read access to your calendar.")


def cmd_list():
    cals = calendars()
    if not cals:
        print("No calendars yet. Add one with: python calendar_plugin.py add <url> [name]")
        return
    for i, c in enumerate(cals, 1):
        print(f"{i}. {c['name']} ({safe_url(normalize_url(c['url']))})")


def cmd_remove(argv):
    target = " ".join(argv).strip()
    data = settings()
    cals = [c for c in (data.get("calendars") or []) if isinstance(c, dict)]
    keep = [c for i, c in enumerate(cals, 1) if not (target == str(i) or target.lower() == str(c.get("name", "")).lower())]
    if len(keep) == len(cals):
        print(f"No calendar named {target!r}. See: python calendar_plugin.py list")
        sys.exit(1)
    for c in cals:
        if c not in keep:
            try:
                os.remove(cache_path(normalize_url(str(c.get("url", "")))))
            except OSError:
                pass
    data["calendars"] = keep
    write_json(SETTINGS_FILE, data)
    print("Removed.")


def cmd_status():
    cals = calendars()
    if not cals:
        print(NOT_SET_UP)
        return
    if zone_info("Europe/London") is None:
        print("Note: Python's time zone data is missing (on Windows: python -m pip install tzdata). "
              "Using the calendar's own time zone rules instead.")
    for c in cals:
        try:
            events = load_events(fetch_ics(c, force=True), c["name"])
            print(f"{c['name']}: OK, {plural(len(events), 'event')}.")
        except PluginError as e:
            print(f"{c['name']}: {e}")
    reply = handle(json.dumps({"id": 0, "tool": "next_event"}))
    print(reply.get("output") or reply.get("error") or "")


def main():
    cmd = sys.argv[1].lower() if len(sys.argv) > 1 else ""
    if cmd == "add":
        return cmd_add(sys.argv[2:])
    if cmd == "list":
        return cmd_list()
    if cmd == "remove":
        return cmd_remove(sys.argv[2:])
    if cmd == "status":
        return cmd_status()
    try:
        line = sys.stdin.readline()
    except Exception:
        line = ""
    if not line.strip():
        reply = {"id": None, "ok": False, "error": "Bad request: no input. Send one JSON line on stdin."}
    else:
        reply = handle(line)
    sys.stdout.write(json.dumps(reply, ensure_ascii=True) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
