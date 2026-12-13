"""Weather plugin: current weather and daily forecasts from Open-Meteo.

Protocol: one JSON request line on stdin, one JSON reply line on stdout.
Logs go to stderr. Standard library only. No API key needed.

Location: the `city` argument, else WEATHER_CITY, else settings.json "city",
else an approximate location from your IP address (ipwho.is).
Units: metric by default; WEATHER_UNITS=imperial or settings.json "units".
"""
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.environ.get("ASSISTANT_PLUGIN_DIR") or os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(HERE, "settings.json")
LOCATION_CACHE = os.path.join(HERE, "location_cache.json")
LOCATION_CACHE_SECS = 6 * 3600

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
IP_URL = "https://ipwho.is/"
UA = "assistant-weather-plugin/0.1 (+https://github.com/AI-mini-manager/marketplace)"
TIMEOUT = 8
OUTPUT_LIMIT = 3800

# WMO weather interpretation codes (as documented by Open-Meteo).
WMO = {
    0: "clear skies", 1: "mostly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "light freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain",
    66: "light freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "violent showers",
    85: "light snow showers", 86: "heavy snow showers",
    95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with heavy hail",
}

COUNTRY_ALIASES = {"uk": "gb", "england": "gb", "scotland": "gb", "wales": "gb",
                   "usa": "us", "america": "us", "united states": "us"}


def log(*a):
    print("[weather]", *a, file=sys.stderr, flush=True)


def http_json(url, params):
    full = url + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(full, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read(2_000_000).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read().decode("utf-8", "replace")).get("reason", "")
        except Exception:
            pass
        raise RuntimeError(f"weather service error HTTP {e.code} {detail or e.reason}".strip())
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise RuntimeError(f"could not reach the weather service ({reason}); check the internet connection")


def read_json_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        log(f"ignoring unreadable {os.path.basename(path)}: {e}")
        return {}


def settings():
    s = read_json_file(SETTINGS_FILE)
    city = (os.environ.get("WEATHER_CITY") or str(s.get("city") or "")).strip()
    units = (os.environ.get("WEATHER_UNITS") or str(s.get("units") or "metric")).strip().lower()
    return city, ("imperial" if units in ("imperial", "us", "fahrenheit", "f") else "metric")


# ---------- location ----------

def place_label(name, admin1, country):
    parts = [name]
    if admin1 and admin1 != name and country in ("United States", "Canada", "Australia"):
        parts.append(admin1)
    if country:
        parts.append(country)
    return ", ".join(p for p in parts if p)


def geocode(city):
    name, _, region = city.partition(",")
    name, region = name.strip(), region.strip().lower()
    if len(name) < 2:
        raise ValueError("city name is too short")
    data = http_json(GEOCODE_URL, {"name": name, "count": 10, "language": "en", "format": "json"})
    results = data.get("results") or []
    if not results:
        raise ValueError(f"I couldn't find a place called '{city}'. Try the spelling, or add the country, like 'Springfield, US'.")
    pick = results[0]
    if region:
        code = COUNTRY_ALIASES.get(region, region)
        for r in results:
            fields = [str(r.get(k) or "").lower() for k in ("country", "admin1", "admin2")]
            if code == str(r.get("country_code") or "").lower() or any(f and f.startswith(region) for f in fields):
                pick = r
                break
    label = place_label(pick.get("name"), pick.get("admin1"), pick.get("country"))
    others = sorted({r.get("country") for r in results
                     if r.get("country") and r.get("country") != pick.get("country")
                     and str(r.get("name", "")).lower() == str(pick.get("name", "")).lower()
                     and ((r.get("population") or 0) >= 20000
                          or str(r.get("feature_code", "")).startswith(("PPLA", "PPLC")))})
    note = ""
    if others and not region:
        note = f" (There's also a {pick.get('name')} in {', '.join(others[:2])}; add the country to pick it.)"
    return pick["latitude"], pick["longitude"], label, note


def ip_location():
    cached = read_json_file(LOCATION_CACHE)
    if cached.get("lat") is not None and time.time() - cached.get("ts", 0) < LOCATION_CACHE_SECS:
        return cached["lat"], cached["lon"], cached["label"]
    try:
        data = http_json(IP_URL, {"fields": "success,message,city,region,country,latitude,longitude"})
    except RuntimeError as e:
        raise RuntimeError(f"no city given and I couldn't detect your location ({e}). Set a home city (see the plugin README).")
    if not data.get("success") or data.get("latitude") is None:
        raise RuntimeError("no city given and I couldn't detect your location. Set a home city (see the plugin README).")
    label = ", ".join(p for p in (data.get("city"), data.get("country")) if p) or "your area"
    try:
        with open(LOCATION_CACHE, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "lat": data["latitude"], "lon": data["longitude"], "label": label}, f)
    except OSError as e:
        log(f"could not write location cache: {e}")
    return data["latitude"], data["longitude"], label


def resolve(args):
    city = str(args.get("city") or "").strip()
    if city:
        return geocode(city)
    home, _ = settings()
    if home:
        return geocode(home)
    lat, lon, label = ip_location()
    return lat, lon, label, ""


# ---------- formatting ----------

def unit_params(units):
    if units == "imperial":
        return {"temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch"}, "°F", "mph"
    return {}, "°C", "km/h"


def condition(code):
    try:
        return WMO.get(int(code), "unknown conditions")
    except (TypeError, ValueError):
        return "unknown conditions"


def num(v):
    return "?" if v is None else str(round(v))


def current_weather(args):
    lat, lon, label, note = resolve(args)
    _, units = settings()
    extra, t_unit, w_unit = unit_params(units)
    params = {"latitude": lat, "longitude": lon, "timezone": "auto",
              "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
              "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
              "forecast_days": 1, **extra}
    data = http_json(FORECAST_URL, params)
    c = data.get("current") or {}
    if c.get("temperature_2m") is None:
        raise RuntimeError("the weather service returned no current data")
    d = data.get("daily") or {}
    text = (f"Right now in {label} it's {num(c.get('temperature_2m'))}{t_unit} and {condition(c.get('weather_code'))}"
            f", feels like {num(c.get('apparent_temperature'))}{t_unit}, wind {num(c.get('wind_speed_10m'))} {w_unit}"
            f", humidity {num(c.get('relative_humidity_2m'))}%.")
    try:
        hi, lo, rain = d["temperature_2m_max"][0], d["temperature_2m_min"][0], d["precipitation_probability_max"][0]
        text += f" Today: high {num(hi)}{t_unit}, low {num(lo)}{t_unit}"
        text += f", {num(rain)}% chance of rain." if rain is not None else "."
    except (KeyError, IndexError, TypeError):
        pass
    return text + note


def day_name(iso, i):
    if i == 0:
        return "Today"
    if i == 1:
        return "Tomorrow"
    try:
        return datetime.date.fromisoformat(iso).strftime("%A")
    except (TypeError, ValueError):
        return iso


def forecast(args):
    try:
        days = int(args.get("days") or 3)
    except (TypeError, ValueError):
        raise ValueError("days must be a whole number from 1 to 7")
    days = max(1, min(7, days))
    lat, lon, label, note = resolve(args)
    _, units = settings()
    extra, t_unit, w_unit = unit_params(units)
    params = {"latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": days,
              "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max",
              **extra}
    d = (http_json(FORECAST_URL, params).get("daily") or {})
    dates = d.get("time") or []
    if not dates:
        raise RuntimeError("the weather service returned no forecast")

    def col(key, i):
        vals = d.get(key) or []
        return vals[i] if i < len(vals) else None

    lines = [f"Forecast for {label}:"]
    for i, iso in enumerate(dates[:days]):
        cond = condition(col("weather_code", i))
        s = (f"{day_name(iso, i)}: {cond[0].upper()}{cond[1:]}, high {num(col('temperature_2m_max', i))}{t_unit}"
             f", low {num(col('temperature_2m_min', i))}{t_unit}")
        rain = col("precipitation_probability_max", i)
        if rain is not None:
            s += f", {num(rain)}% chance of rain"
        s += f", wind up to {num(col('wind_speed_10m_max', i))} {w_unit}."
        lines.append(s)
    return ("\n".join(lines) + note)[:OUTPUT_LIMIT]


TOOLS = {"current_weather": current_weather, "forecast": forecast}


def main():
    raw = sys.stdin.buffer.readline().decode("utf-8", "replace").strip()
    req_id = None
    try:
        try:
            req = json.loads(raw) if raw else None
        except json.JSONDecodeError as e:
            raise ValueError(f"bad JSON request: {e.msg}")
        if not isinstance(req, dict):
            raise ValueError("request must be a JSON object like {\"id\":1,\"tool\":\"forecast\",\"args\":{...}}")
        req_id = req.get("id")
        tool = req.get("tool")
        if tool not in TOOLS:
            raise ValueError(f"unknown tool {tool!r} (available: {', '.join(TOOLS)})")
        args = req.get("args") or {}
        if not isinstance(args, dict):
            raise ValueError("args must be a JSON object")
        reply = {"id": req_id, "ok": True, "output": TOOLS[tool](args)}
    except Exception as e:  # report every failure to the assistant
        log(f"error: {type(e).__name__}: {e}")
        msg = str(e) if isinstance(e, (ValueError, RuntimeError)) else f"{type(e).__name__}: {e}"
        reply = {"id": req_id, "ok": False, "error": msg}
    sys.stdout.write(json.dumps(reply, ensure_ascii=True) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
