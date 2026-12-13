#!/usr/bin/env python3
"""reminders plugin: timers and reminders that pop up a notification with a sound.

Protocol: read one JSON line {"id", "tool", "args"} from stdin, print one JSON
line {"id", "ok": true, "output": ...} or {"id", "ok": false, "error": ...}.
Logs go to stderr. Standard library only.

The plugin runs once per call, so the waiting is handed to something that
outlives it:
  Windows: a one-time Windows Task Scheduler task (registered from XML with
           schtasks, so it has second precision, runs only while you're logged
           on, and fires late if the PC was off). The task runs fire.ps1 in a
           hidden Windows PowerShell 5.1, which shows a toast
           (Windows.UI.Notifications), plays a sound and deletes its own task.
           If a task can't be created, a detached background process is used.
  Linux:   a detached sleeping process, then notify-send (+ paplay/canberra).
  macOS:   a detached sleeping process, then osascript "display notification".
Reminder metadata lives in reminders.json next to this file.

Internal entry point (used by the background fallback, not by the assistant):
  python reminders.py --wait <reminder id>
"""

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from xml.sax.saxutils import escape as xml_escape

PLUGIN_DIR = os.environ.get("ASSISTANT_PLUGIN_DIR") or os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(PLUGIN_DIR, "reminders.json")
FIRE_PS1 = os.path.join(PLUGIN_DIR, "fire.ps1")
TASK_FOLDER = "\\AssistantReminders\\"
MAX_AHEAD = timedelta(days=366)
TOOLS = ("set_timer", "remind_me", "list_reminders", "cancel_reminder")


class ToolError(Exception):
    pass


def log(*parts):
    print("[reminders]", *parts, file=sys.stderr)


# ---------------------------------------------------------------- storage

def load_data():
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as e:
        log("reminders.json unreadable, starting fresh:", e)
        data = {}
    data.setdefault("next_id", 1)
    data.setdefault("reminders", [])
    return data


def save_data(data):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)


# ---------------------------------------------------------------- parsing args

def as_number(value, name):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ToolError(f"'{name}' must be a number.")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", "."))  # small models sometimes send "5"
        except ValueError:
            pass
    raise ToolError(f"'{name}' must be a number.")


def as_text(value):
    if value is None:
        return ""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise ToolError("Text arguments must be plain strings.")
    return str(value).strip()


TIME_RE = re.compile(r"^(\d{1,2})(?:[:.](\d{2}))?(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$", re.I)


def parse_at(text, now):
    """Accept '17:30', '5:30 pm', '9am', '2026-12-14T09:00', '2026-12-14 09:00',
    'tomorrow 9:00', 'today 18:00'. Returns a naive local datetime."""
    s = text.strip().lower()
    if not s:
        raise ToolError("'at' is empty.")
    day_offset = None
    for word, off in (("today", 0), ("tonight", 0), ("tomorrow", 1)):
        if s.startswith(word):
            day_offset = off
            s = s[len(word):].strip().lstrip(",").strip()
            if s.startswith("at "):
                s = s[3:].strip()
            break
    # Plain clock time ("17:30", "5:30 pm", "9am").
    m = TIME_RE.match(re.sub(r"\s+", "", s))
    if m:
        hour, minute, second = int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0)
        ampm = (m.group(4) or "").replace(".", "")
        if ampm:
            if not 1 <= hour <= 12:
                raise ToolError(f"'{text}' is not a valid time.")
            hour = hour % 12 + (12 if ampm == "pm" else 0)
        if hour > 23 or minute > 59 or second > 59:
            raise ToolError(f"'{text}' is not a valid time.")
        due = now.replace(hour=hour, minute=minute, second=second, microsecond=0)
        if day_offset is not None:
            due += timedelta(days=day_offset)
        elif due <= now:
            due += timedelta(days=1)  # "17:30" when it's already 18:00 means tomorrow
        return due

    if day_offset is not None:
        raise ToolError(f"I couldn't understand the time in '{text}'. Use e.g. 'tomorrow 09:00'.")

    # ISO date or date-time.
    iso = text.strip()
    if iso.endswith(("Z", "z")):
        iso = iso[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        raise ToolError(f"I couldn't understand the time '{text}'. Use 'HH:MM' (like 17:30) "
                        "or a date and time like 2026-12-14T09:00.")
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    if len(iso) == 10:  # a bare date: 9 in the morning
        dt = dt.replace(hour=9)
    return dt.replace(microsecond=0)


# ---------------------------------------------------------------- formatting

def fmt_duration(seconds):
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    parts = []
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if minutes and not days:
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    if secs and not days and not hours:
        parts.append(f"{secs} second{'s' if secs != 1 else ''}")
    return " and ".join(parts) if len(parts) <= 2 else ", ".join(parts[:-1]) + " and " + parts[-1]


def fmt_when(due, now):
    clock = due.strftime("%H:%M:%S") if due.second else due.strftime("%H:%M")
    if due.date() == now.date():
        return f"today at {clock}"
    if due.date() == (now + timedelta(days=1)).date():
        return f"tomorrow at {clock}"
    if due - now < timedelta(days=6):
        return f"on {due.strftime('%A')} at {clock}"
    return f"on {due.strftime('%Y-%m-%d')} at {clock}"


def describe(r):
    if r["kind"] == "timer":
        name = f" \"{r['label']}\"" if r.get("label") else ""
        return f"#{r['id']} {fmt_duration(r['duration'])} timer{name}"
    return f"#{r['id']} \"{r['message']}\""


# ---------------------------------------------------------------- Windows: Task Scheduler

def no_window():
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def schtasks(args, timeout=15):
    exe = shutil.which("schtasks") or "schtasks"
    log("run: schtasks", " ".join(args))
    try:
        r = subprocess.run([exe] + args, capture_output=True, timeout=timeout, creationflags=no_window())
    except FileNotFoundError:
        raise ToolError("Windows Task Scheduler (schtasks) is not available.")
    except subprocess.TimeoutExpired:
        raise ToolError("Windows Task Scheduler did not respond in time.")
    out = (r.stdout + r.stderr).decode("mbcs" if sys.platform == "win32" else "utf-8", errors="replace").strip()
    return r.returncode, out


def powershell_exe():
    # Toasts need Windows PowerShell 5.1 (pwsh has no WinRT projection).
    root = os.environ.get("SystemRoot", r"C:\Windows")
    path = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return path if os.path.exists(path) else (shutil.which("powershell") or "powershell.exe")


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def fire_arg_list(r, task_name=""):
    args = ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
            "-File", FIRE_PS1, "-Id", str(r["id"]), "-Title64", b64(r["title"]), "-Body64", b64(r["body"])]
    if task_name:
        args += ["-TaskName", task_name]
    return args


def fire_arguments(r, task_name):
    # Only the paths can contain spaces; base64 and ids never do.
    return " ".join(f'"{a}"' if " " in a else a for a in fire_arg_list(r, task_name))


def create_task(r, due):
    task_name = f"{TASK_FOLDER}reminder-{r['id']}-{int(time.time())}"
    user = os.environ.get("USERNAME", "")
    domain = os.environ.get("USERDOMAIN", "")
    user_xml = f"<UserId>{xml_escape(domain + chr(92) + user if domain else user)}</UserId>" if user else ""
    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{xml_escape("Assistant reminder " + describe(r))}</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <StartBoundary>{due.strftime("%Y-%m-%dT%H:%M:%S")}</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      {user_xml}
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{xml_escape(powershell_exe())}</Command>
      <Arguments>{xml_escape(fire_arguments(r, task_name))}</Arguments>
      <WorkingDirectory>{xml_escape(PLUGIN_DIR)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""
    fd, path = tempfile.mkstemp(suffix=".xml", prefix="reminder-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(b"\xff\xfe" + xml.encode("utf-16-le"))
        code, out = schtasks(["/Create", "/TN", task_name, "/XML", path, "/F"])
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if code != 0:
        raise ToolError(f"Task Scheduler refused the reminder: {out}")
    return task_name


def task_exists(task_name):
    code, _ = schtasks(["/Query", "/TN", task_name])
    return code == 0


def delete_task(task_name):
    code, out = schtasks(["/Delete", "/TN", task_name, "/F"])
    if code != 0:
        log("delete failed:", out)
    return code == 0


# ---------------------------------------------------------------- background-process fallback

def pid_alive(pid):
    if not pid:
        return False
    if sys.platform == "win32":
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def kill_pid(pid):
    if not pid_alive(pid):
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10,
                           creationflags=no_window())
        else:
            import signal
            os.kill(int(pid), signal.SIGTERM)
    except Exception as e:
        log("kill failed:", e)


def spawn_waiter(r):
    cmd = [sys.executable, os.path.abspath(__file__), "--wait", str(r["id"])]
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  close_fds=True, cwd=PLUGIN_DIR)
    if sys.platform == "win32":
        pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if os.path.exists(pyw):
            cmd[0] = pyw
        base = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        try:
            p = subprocess.Popen(cmd, creationflags=base | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kwargs)
        except OSError:
            p = subprocess.Popen(cmd, creationflags=base, **kwargs)
    else:
        p = subprocess.Popen(cmd, start_new_session=True, **kwargs)
    log("background waiter pid", p.pid)
    return p.pid


def notify_now(r):
    """Show the notification immediately (used by the background waiter)."""
    title, body = r["title"], r["body"]
    if sys.platform == "win32":
        subprocess.run([powershell_exe()] + fire_arg_list(r), capture_output=True, timeout=120,
                       creationflags=no_window())
    elif sys.platform == "darwin":
        script = ('on run argv\n display notification (item 2 of argv) with title (item 1 of argv) '
                  'sound name "Glass"\nend run')
        subprocess.run(["osascript", "-e", script, title, body], capture_output=True, timeout=30)
        if shutil.which("afplay") and os.path.exists("/System/Library/Sounds/Glass.aiff"):
            subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"], capture_output=True, timeout=30)
    else:
        if shutil.which("notify-send"):
            subprocess.run(["notify-send", "-u", "critical", "-a", "Assistant", title, body],
                           capture_output=True, timeout=30)
        for player, snd in (("canberra-gtk-play", ["-i", "alarm-clock-elapsed"]),
                            ("paplay", ["/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga"])):
            if shutil.which(player):
                subprocess.run([player] + snd, capture_output=True, timeout=30)
                break
        else:
            sys.stdout.write("\a")


def wait_and_fire(rid):
    while True:
        r = next((x for x in load_data()["reminders"] if str(x["id"]) == str(rid)), None)
        if r is None:
            return  # cancelled
        left = (datetime.fromisoformat(r["due"]) - datetime.now()).total_seconds()
        if left <= 0:
            break
        time.sleep(min(left, 30))  # re-check so a cancel is noticed and clock changes are followed
    try:
        notify_now(r)
    finally:
        data = load_data()
        data["reminders"] = [x for x in data["reminders"] if str(x["id"]) != str(rid)]
        save_data(data)


# ---------------------------------------------------------------- scheduling

def is_pending(r, now):
    if r.get("task"):
        if datetime.fromisoformat(r["due"]) > now + timedelta(seconds=5):
            return True  # assume a future task is still there (checked again when listing)
        return task_exists(r["task"])  # past due: the task deletes itself after firing
    return pid_alive(r.get("pid"))


def prune(data, now, check_future=False):
    keep = []
    for r in data["reminders"]:
        alive = task_exists(r["task"]) if (check_future and r.get("task")) else is_pending(r, now)
        if alive:
            keep.append(r)
        else:
            log("dropping finished reminder", r["id"])
    changed = len(keep) != len(data["reminders"])
    data["reminders"] = keep
    return changed


def schedule(data, kind, due, title, body, now, **extra):
    if due <= now:
        raise ToolError("That time has already passed. Pick a time in the future.")
    if due - now > MAX_AHEAD:
        raise ToolError("That's more than a year away. Pick a time within the next year.")
    r = {"id": data["next_id"], "kind": kind, "due": due.isoformat(timespec="seconds"),
         "created": now.isoformat(timespec="seconds"), "title": title, "body": body}
    r.update(extra)
    data["next_id"] += 1
    backend = None
    if sys.platform == "win32" and os.environ.get("REMINDERS_BACKEND", "").lower() != "process":
        try:
            r["task"] = create_task(r, due)
            backend = "task"
        except ToolError as e:
            log("task scheduler failed, using a background process:", e)
    if backend is None:
        data["reminders"].append(r)
        save_data(data)  # the waiter reads the entry, so save first
        r["pid"] = spawn_waiter(r)
    else:
        data["reminders"].append(r)
    save_data(data)
    return r


# ---------------------------------------------------------------- tools

def tool_set_timer(args, now):
    minutes = as_number(args.get("minutes"), "minutes") or 0
    seconds = as_number(args.get("seconds"), "seconds") or 0
    hours = as_number(args.get("hours"), "hours") or 0  # not advertised, but harmless
    total = hours * 3600 + minutes * 60 + seconds
    if total < 1:
        raise ToolError("Tell me how long the timer should be, e.g. minutes=5 or seconds=30.")
    total = int(round(total))
    label = as_text(args.get("label"))
    data = load_data()
    prune(data, now)
    due = now.replace(microsecond=0) + timedelta(seconds=total)
    title = label or "Timer"
    body = f"Your {fmt_duration(total)} timer is done."
    r = schedule(data, "timer", due, title, body, now, duration=total, label=label)
    name = f" \"{label}\"" if label else ""
    return (f"Timer{name} set for {fmt_duration(total)}. It will go off "
            f"{fmt_when(due, now)} (reminder #{r['id']}).")


def tool_remind_me(args, now):
    message = as_text(args.get("message"))
    if not message:
        raise ToolError("What should I remind you about? 'message' is missing.")
    in_minutes = as_number(args.get("in_minutes"), "in_minutes")
    at = as_text(args.get("at"))
    if in_minutes is None and not at:
        raise ToolError("Tell me when: give 'in_minutes' (like 30) or 'at' (like 17:30 or 2026-12-14T09:00).")
    if in_minutes is not None:
        if in_minutes <= 0:
            raise ToolError("'in_minutes' must be more than 0.")
        due = now.replace(microsecond=0) + timedelta(seconds=int(round(in_minutes * 60)))
    else:
        due = parse_at(at, now)
    data = load_data()
    prune(data, now)
    r = schedule(data, "reminder", due, "Reminder", message, now, message=message)
    return f"OK, I'll remind you {fmt_when(due, now)}: {message} (reminder #{r['id']})."


def tool_list_reminders(args, now):
    data = load_data()
    if prune(data, now, check_future=True):
        save_data(data)
    items = sorted(data["reminders"], key=lambda r: r["due"])
    if not items:
        return "You have no timers or reminders set."
    lines = []
    for r in items:
        due = datetime.fromisoformat(r["due"])
        left = (due - now).total_seconds()
        left_txt = f"in {fmt_duration(left)}" if left > 0 else "due now"
        lines.append(f"{describe(r)} - {fmt_when(due, now)} ({left_txt})")
    head = "You have 1 timer or reminder:" if len(items) == 1 else f"You have {len(items)} timers and reminders:"
    return head + "\n" + "\n".join(lines)


def remove_reminder(r):
    if r.get("task"):
        delete_task(r["task"])
    if r.get("pid"):
        kill_pid(r["pid"])


def tool_cancel_reminder(args, now):
    rid = args.get("id")
    text = as_text(args.get("text"))
    if rid in (None, "") and text.lstrip("#").isdigit():
        rid, text = text.lstrip("#"), ""
    data = load_data()
    prune(data, now)
    items = data["reminders"]
    if not items:
        save_data(data)
        return "There are no timers or reminders to cancel."
    if rid not in (None, ""):
        rid_s = str(rid).strip().lstrip("#")
        if isinstance(rid, float) and rid.is_integer():
            rid_s = str(int(rid))
        matches = [r for r in items if str(r["id"]) == rid_s]
        if not matches:
            raise ToolError(f"There's no reminder #{rid_s}. " + tool_list_reminders({}, now))
    elif text:
        t = text.lower()
        if t in ("all", "everything", "all reminders", "all timers"):
            matches = list(items)
        elif t in ("timer", "the timer", "my timer"):
            matches = [r for r in items if r["kind"] == "timer"]
        else:
            matches = [r for r in items
                       if t in (r.get("message") or "").lower() or t in (r.get("label") or "").lower()]
        if not matches:
            raise ToolError(f"No reminder matches '{text}'. " + tool_list_reminders({}, now))
        if len(matches) > 1 and t not in ("all", "everything", "all reminders", "all timers"):
            raise ToolError("More than one reminder matches. Which one? "
                            + "; ".join(describe(r) for r in matches) + ". Cancel by number.")
    else:
        if len(items) == 1:
            matches = list(items)
        else:
            raise ToolError("Which one? Give the reminder's number or some words from it. "
                            + tool_list_reminders({}, now))
    for r in matches:
        remove_reminder(r)
    ids = {r["id"] for r in matches}
    data["reminders"] = [r for r in items if r["id"] not in ids]
    save_data(data)
    if len(matches) == 1:
        return f"Cancelled {describe(matches[0])}."
    return f"Cancelled {len(matches)} timers and reminders."


def do_tool(tool, args):
    now = datetime.now()
    if tool == "set_timer":
        return tool_set_timer(args, now)
    if tool == "remind_me":
        return tool_remind_me(args, now)
    if tool == "list_reminders":
        return tool_list_reminders(args, now)
    if tool == "cancel_reminder":
        return tool_cancel_reminder(args, now)
    raise ToolError(f"Unknown tool '{tool}'. Available: {', '.join(TOOLS)}.")


def read_request_line():
    # Read bytes and decode as UTF-8 ourselves: on Windows sys.stdin uses the
    # ANSI code page, which mangles non-English text.
    raw = sys.stdin.buffer.readline()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode(sys.stdin.encoding or "utf-8", errors="replace")


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--wait":
        wait_and_fire(sys.argv[2])
        return
    line = read_request_line()
    req_id = None
    try:
        try:
            req = json.loads(line)
        except ValueError:
            raise ToolError("Request is not valid JSON.")
        if not isinstance(req, dict):
            raise ToolError("Request must be a JSON object.")
        req_id = req.get("id")
        tool = req.get("tool")
        if not isinstance(tool, str) or not tool:
            raise ToolError("Request is missing 'tool'.")
        args = req.get("args") or {}
        if not isinstance(args, dict):
            raise ToolError("'args' must be a JSON object.")
        reply = {"id": req_id, "ok": True, "output": do_tool(tool, args)}
    except ToolError as e:
        reply = {"id": req_id, "ok": False, "error": str(e)}
    except Exception as e:  # never die without a reply
        log("unexpected error:", repr(e))
        reply = {"id": req_id, "ok": False, "error": f"Unexpected error: {e}"}
    # ensure_ascii keeps the line valid whatever the console code page is.
    sys.stdout.write(json.dumps(reply, ensure_ascii=True) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
