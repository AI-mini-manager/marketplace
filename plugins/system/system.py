#!/usr/bin/env python3
"""system plugin: exact volume and brightness, battery, lock, sleep, system info.

Protocol: read one JSON line {"id", "tool", "args"} from stdin, print one JSON
line {"id", "ok": true, "output": ...} or {"id", "ok": false, "error": ...}.
Logs go to stderr. Standard library only.

Windows: volume through Core Audio (IMMDeviceEnumerator / IAudioEndpointVolume)
called directly with ctypes; brightness through WMI (WmiMonitorBrightness /
WmiMonitorBrightnessMethods) via Windows PowerShell; battery with
GetSystemPowerStatus; lock with LockWorkStation; sleep with SetSuspendState;
system info with GetSystemTimes, GlobalMemoryStatusEx, GetTickCount64.
Linux and macOS: pactl/amixer, brightnessctl, /sys and /proc, pmset, osascript.

SYSTEM_DRY_RUN=1 reports what lock_screen, sleep, set_volume and
set_brightness would do instead of doing it. Read-only tools always run.
"""

import base64
import glob
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"


class ToolError(Exception):
    pass


def log(*parts):
    print("[system]", *parts, file=sys.stderr)


def dry_run():
    return os.environ.get("SYSTEM_DRY_RUN", "").strip().lower() in ("1", "true", "yes", "on")


def parse_level(args, name="level"):
    v = args.get(name)
    if v is None:
        raise ToolError(f"Please give '{name}' as a number from 0 to 100.")
    if isinstance(v, str):
        s = v.strip().rstrip("%").strip()  # small models sometimes send "40" or "40%"
        try:
            v = float(s)
        except ValueError:
            raise ToolError(f"'{name}' must be a number from 0 to 100.")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ToolError(f"'{name}' must be a number from 0 to 100.")
    if v != v or not 0 <= v <= 100:
        raise ToolError(f"'{name}' must be between 0 and 100.")
    return int(round(v))


def run(cmd, timeout=6):
    log("run:", " ".join(cmd))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise ToolError(f"'{cmd[0]}' is not installed.")
    except subprocess.TimeoutExpired:
        raise ToolError(f"'{cmd[0]}' did not respond in time.")
    if r.returncode != 0:
        raise ToolError((r.stderr or r.stdout).strip() or f"'{cmd[0]}' failed (exit code {r.returncode}).")
    return r.stdout


def run_powershell(script, timeout=10):
    ps = shutil.which("powershell") or shutil.which("powershell.exe")
    if not ps:
        raise ToolError("Windows PowerShell is not available.")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    log("run: powershell script")
    try:
        r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-EncodedCommand", encoded], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError("Windows took too long to answer.")
    out = r.stdout.decode("utf-8", errors="replace").strip()
    if r.returncode != 0:
        log("powershell stderr:", r.stderr.decode("utf-8", errors="replace").strip()[:500])
    return r.returncode, out


# ---------------------------------------------------------------- Windows volume (Core Audio)

def _win_volume_session():
    """Return (call, release_all) for the default speaker's IAudioEndpointVolume."""
    import ctypes
    import uuid
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("b", ctypes.c_ubyte * 16)]

    def guid(s):
        g = GUID()
        ctypes.memmove(ctypes.byref(g), uuid.UUID(s).bytes_le, 16)
        return g

    CLSID_MMDeviceEnumerator = guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
    IID_IMMDeviceEnumerator = guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
    IID_IAudioEndpointVolume = guid("5CDF2C82-841E-4546-9722-0CF74078229A")
    CLSCTX_ALL = 0x17
    E_NOTFOUND = 0x80070490

    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoCreateInstance.argtypes = [ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD,
                                       ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
    ole32.CoCreateInstance.restype = ctypes.c_long
    ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED

    def method(obj, index, *argtypes):
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)
        fn = proto(vtbl[index])
        return lambda *a: fn(obj, *a) & 0xFFFFFFFF

    objs = []

    def release_all():
        for o in reversed(objs):
            try:
                method(o, 2)()
            except Exception:
                pass

    def check(hr, what):
        if hr == E_NOTFOUND:
            raise ToolError("No speakers or headphones are connected.")
        if hr & 0x80000000:
            raise ToolError(f"Windows couldn't {what} (error 0x{hr:08X}).")

    try:
        enum = ctypes.c_void_p()
        check(ole32.CoCreateInstance(ctypes.byref(CLSID_MMDeviceEnumerator), None, CLSCTX_ALL,
                                     ctypes.byref(IID_IMMDeviceEnumerator), ctypes.byref(enum))
              & 0xFFFFFFFF, "reach the audio system")
        objs.append(enum)
        dev = ctypes.c_void_p()
        # IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender=0, eMultimedia=1, **device)
        check(method(enum, 4, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
            0, 1, ctypes.byref(dev)), "find the speakers")
        objs.append(dev)
        vol = ctypes.c_void_p()
        # IMMDevice::Activate(iid, clsctx, params, **interface)
        check(method(dev, 3, ctypes.POINTER(GUID), wintypes.DWORD, ctypes.c_void_p,
                     ctypes.POINTER(ctypes.c_void_p))(
            ctypes.byref(IID_IAudioEndpointVolume), CLSCTX_ALL, None, ctypes.byref(vol)),
            "open the volume control")
        objs.append(vol)
    except Exception:
        release_all()
        raise

    def get():
        level = ctypes.c_float()
        muted = wintypes.BOOL()
        check(method(vol, 9, ctypes.POINTER(ctypes.c_float))(ctypes.byref(level)), "read the volume")
        check(method(vol, 15, ctypes.POINTER(wintypes.BOOL))(ctypes.byref(muted)), "read mute")
        return int(round(level.value * 100)), bool(muted.value)

    def set_level(pct):
        check(method(vol, 7, ctypes.c_float, ctypes.c_void_p)(ctypes.c_float(pct / 100.0), None),
              "set the volume")

    def set_mute(on):
        check(method(vol, 14, wintypes.BOOL, ctypes.c_void_p)(1 if on else 0, None), "change mute")

    return get, set_level, set_mute, release_all


def win_get_volume():
    get, _s, _m, release = _win_volume_session()
    try:
        return get()
    finally:
        release()


def win_set_volume(pct):
    get, set_level, set_mute, release = _win_volume_session()
    try:
        _old, muted = get()
        set_level(pct)
        unmuted = False
        if pct > 0 and muted:
            set_mute(False)
            unmuted = True
        return unmuted
    finally:
        release()


# ---------------------------------------------------------------- volume, other platforms

def other_get_volume():
    if IS_MAC:
        out = run(["osascript", "-e", "get volume settings"])
        m = re.search(r"output volume:(\d+)", out)
        muted = "output muted:true" in out
        if not m:
            raise ToolError("Couldn't read the volume.")
        return int(m.group(1)), muted
    if shutil.which("pactl"):
        out = run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
        m = re.search(r"(\d+)%", out)
        mute = run(["pactl", "get-sink-mute", "@DEFAULT_SINK@"])
        if not m:
            raise ToolError("Couldn't read the volume.")
        return int(m.group(1)), "yes" in mute.lower()
    if shutil.which("amixer"):
        out = run(["amixer", "sget", "Master"])
        m = re.search(r"\[(\d+)%\]", out)
        if not m:
            raise ToolError("Couldn't read the volume.")
        return int(m.group(1)), "[off]" in out
    raise ToolError("Neither pactl nor amixer is installed, so I can't read the volume.")


def other_set_volume(pct):
    _old, muted = other_get_volume()
    unmute = pct > 0 and muted
    if IS_MAC:
        run(["osascript", "-e", f"set volume output volume {pct}"
             + (" without output muted" if unmute else "")])
    elif shutil.which("pactl"):
        run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"])
        if unmute:
            run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"])
    else:
        run(["amixer", "-q", "sset", "Master", f"{pct}%"] + (["unmute"] if unmute else []))
    return unmute


def get_volume():
    return win_get_volume() if IS_WIN else other_get_volume()


def tool_get_volume(args):
    level, muted = get_volume()
    if muted:
        return f"The volume is at {level}%, but the sound is muted."
    return f"The volume is at {level}%."


def tool_set_volume(args):
    pct = parse_level(args)
    if dry_run():
        level, muted = get_volume()
        extra = " and unmute the sound" if pct > 0 and muted else ""
        return f"[dry run] Would change the volume from {level}% to {pct}%{extra}. Set the volume to {pct}%."
    unmuted = win_set_volume(pct) if IS_WIN else other_set_volume(pct)
    return f"Set the volume to {pct}%" + (" and turned the sound back on." if unmuted else ".")


# ---------------------------------------------------------------- brightness

NO_BRIGHTNESS = ("I can't change the brightness of this screen. Brightness control works on laptop "
                 "and tablet built-in screens; desktop monitors usually need their own buttons.")

WIN_GET_BRIGHTNESS_PS = r"""
$ErrorActionPreference = 'Stop'
try { $b = @(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness) } catch { 'UNSUPPORTED'; exit 0 }
if ($b.Count -eq 0) { 'UNSUPPORTED'; exit 0 }
$b[0].CurrentBrightness
"""

WIN_SET_BRIGHTNESS_PS = r"""
$ErrorActionPreference = 'Stop'
try { $m = @(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods) } catch { 'UNSUPPORTED'; exit 0 }
if ($m.Count -eq 0) { 'UNSUPPORTED'; exit 0 }
$m | Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{ Timeout = [uint32]1; Brightness = [byte]__LEVEL__ } | Out-Null
'OK'
"""


def win_get_brightness():
    code, out = run_powershell(WIN_GET_BRIGHTNESS_PS)
    last = out.splitlines()[-1].strip() if out else ""
    if last == "UNSUPPORTED":
        raise ToolError(NO_BRIGHTNESS)
    if code != 0 or not last.isdigit():
        log("unexpected brightness output:", out[:300])
        raise ToolError("Couldn't read the screen brightness.")
    return int(last)


def linux_backlight():
    if not shutil.which("brightnessctl"):
        if not glob.glob("/sys/class/backlight/*"):
            raise ToolError(NO_BRIGHTNESS)
        raise ToolError("brightnessctl is not installed (e.g. 'sudo apt install brightnessctl').")


def get_brightness():
    if IS_WIN:
        return win_get_brightness()
    if IS_MAC:
        raise ToolError("Changing brightness isn't supported on macOS by this plugin yet.")
    linux_backlight()
    cur = int(run(["brightnessctl", "get"]).strip() or 0)
    mx = int(run(["brightnessctl", "max"]).strip() or 1)
    return int(round(cur * 100 / max(mx, 1)))


def tool_get_brightness(args):
    return f"The screen brightness is at {get_brightness()}%."


def tool_set_brightness(args):
    pct = parse_level(args)
    current = get_brightness()  # also checks that the screen supports it
    if dry_run():
        return f"[dry run] Would change the brightness from {current}% to {pct}%. Set the brightness to {pct}%."
    if IS_WIN:
        code, out = run_powershell(WIN_SET_BRIGHTNESS_PS.replace("__LEVEL__", str(int(pct))))
        last = out.splitlines()[-1].strip() if out else ""
        if last == "UNSUPPORTED":
            raise ToolError(NO_BRIGHTNESS)
        if code != 0 or last != "OK":
            raise ToolError("Windows couldn't change the brightness.")
    else:
        run(["brightnessctl", "set", f"{pct}%"])
    return f"Set the screen brightness to {pct}%."


# ---------------------------------------------------------------- battery

def duration_text(seconds):
    minutes = int(seconds // 60)
    h, m = divmod(minutes, 60)
    parts = []
    if h:
        parts.append(f"{h} hour{'s' if h != 1 else ''}")
    if m or not h:
        parts.append(f"{m} minute{'s' if m != 1 else ''}")
    return " ".join(parts)


def win_battery():
    import ctypes
    from ctypes import wintypes

    class SYSTEM_POWER_STATUS(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]

    st = SYSTEM_POWER_STATUS()
    if not ctypes.WinDLL("kernel32").GetSystemPowerStatus(ctypes.byref(st)):
        raise ToolError("Couldn't read the battery status.")
    if st.BatteryFlag == 255 and st.BatteryLifePercent == 255:
        raise ToolError("Windows doesn't know the battery status right now.")
    if st.BatteryFlag & 128:
        return {"none": True}
    return {
        "percent": None if st.BatteryLifePercent == 255 else st.BatteryLifePercent,
        "plugged": {1: True, 0: False}.get(st.ACLineStatus),
        "charging": bool(st.BatteryFlag & 8),
        "seconds_left": None if st.BatteryLifeTime == 0xFFFFFFFF else st.BatteryLifeTime,
        "saver": bool(st.SystemStatusFlag & 1),
    }


def linux_battery():
    bats = sorted(glob.glob("/sys/class/power_supply/BAT*"))
    if not bats:
        return {"none": True}

    def read(name):
        try:
            with open(os.path.join(bats[0], name)) as fh:
                return fh.read().strip()
        except OSError:
            return ""

    status = read("status").lower()
    cap = read("capacity")
    return {"percent": int(cap) if cap.isdigit() else None,
            "plugged": status in ("charging", "full", "not charging"),
            "charging": status == "charging", "seconds_left": None, "saver": False}


def mac_battery():
    out = run(["pmset", "-g", "batt"])
    m = re.search(r"(\d+)%;\s*([^;]+);\s*(\d+:\d+)?", out)
    if not m:
        return {"none": True}
    state = m.group(2).strip().lower()
    secs = None
    if m.group(3) and state == "discharging":
        h, mi = m.group(3).split(":")
        secs = int(h) * 3600 + int(mi) * 60
    return {"percent": int(m.group(1)), "plugged": "ac power" in out.lower(),
            "charging": state == "charging", "seconds_left": secs, "saver": False}


def tool_battery(args):
    info = win_battery() if IS_WIN else (mac_battery() if IS_MAC else linux_battery())
    if info.get("none"):
        return "This computer has no battery; it runs on mains power."
    pct = info["percent"]
    text = f"The battery is at {pct}%" if pct is not None else "The battery level is unknown"
    if info["charging"]:
        text += " and charging"
    elif info["plugged"]:
        text += " and plugged in" + (" (fully charged)" if pct is not None and pct >= 99 else "")
    elif info["seconds_left"]:
        text += f", about {duration_text(info['seconds_left'])} left"
    elif info["plugged"] is False:
        text += ", running on battery"
    text += "."
    if info.get("saver"):
        text += " Battery saver is on."
    return text


# ---------------------------------------------------------------- lock and sleep

def tool_lock_screen(args):
    message = "Locked the computer."
    if dry_run():
        return f"[dry run] Would lock the computer now. {message}"
    if IS_WIN:
        import ctypes
        if not ctypes.WinDLL("user32").LockWorkStation():
            raise ToolError("Windows couldn't lock the computer.")
    elif IS_MAC:
        run(["pmset", "displaysleepnow"])
        message = "Turned the screen off; it will ask for your password if locking is on."
    else:
        if shutil.which("loginctl"):
            run(["loginctl", "lock-session"])
        elif shutil.which("xdg-screensaver"):
            run(["xdg-screensaver", "lock"])
        else:
            raise ToolError("I don't know how to lock the screen on this system.")
    return message


# Runs in a separate, detached process so the reply is delivered before the
# machine goes to sleep. Fixed code: nothing from the request goes in here.
WIN_SLEEP_CODE = ("import time, ctypes; time.sleep(2); "
                  "ctypes.WinDLL('powrprof').SetSuspendState(False, False, False)")


def tool_sleep(args):
    message = "Putting the computer to sleep now."
    if dry_run():
        return f"[dry run] Would put the computer to sleep in 2 seconds. {message}"
    if IS_WIN:
        flags = 0x00000200 | 0x08000000  # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        try:
            subprocess.Popen([sys.executable, "-c", WIN_SLEEP_CODE], creationflags=flags,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True)
        except OSError as e:
            log("sleep spawn failed:", repr(e))
            raise ToolError("Windows couldn't put the computer to sleep.")
    elif IS_MAC:
        subprocess.Popen(["sh", "-c", "sleep 2; pmset sleepnow"], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        if not shutil.which("systemctl"):
            raise ToolError("I don't know how to put this system to sleep.")
        subprocess.Popen(["sh", "-c", "sleep 2; systemctl suspend"], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return message


# ---------------------------------------------------------------- system info

def gb(n):
    if n >= 1024 ** 4:
        return f"{n / 1024 ** 4:.1f} TB"
    return f"{n / 1024 ** 3:.1f} GB"


def win_cpu_percent(interval=0.5):
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32")

    def sample():
        idle, kern, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user))
        val = lambda ft: (ft.dwHighDateTime << 32) | ft.dwLowDateTime
        return val(idle), val(kern) + val(user)  # kernel time includes idle time

    i1, t1 = sample()
    time.sleep(interval)
    i2, t2 = sample()
    total = t2 - t1
    return max(0.0, min(100.0, 100.0 * (total - (i2 - i1)) / total)) if total else 0.0


def win_memory():
    import ctypes
    from ctypes import wintypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(m)):
        return None
    return m.ullTotalPhys, m.ullTotalPhys - m.ullAvailPhys


def win_uptime():
    import ctypes
    k32 = ctypes.WinDLL("kernel32")
    k32.GetTickCount64.restype = ctypes.c_ulonglong
    return k32.GetTickCount64() / 1000.0


def win_drives():
    import ctypes
    k32 = ctypes.WinDLL("kernel32")
    k32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    mask = k32.GetLogicalDrives()
    drives = []
    for i in range(26):
        if mask & (1 << i):
            root = f"{chr(65 + i)}:\\"
            if k32.GetDriveTypeW(root) == 3:  # DRIVE_FIXED
                drives.append(root)
    return drives


def win_cpu_name():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
    except OSError:
        return ""


def linux_cpu_percent(interval=0.5):
    def sample():
        with open("/proc/stat") as fh:
            vals = [int(x) for x in fh.readline().split()[1:]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        return idle, sum(vals)
    i1, t1 = sample()
    time.sleep(interval)
    i2, t2 = sample()
    return 100.0 * ((t2 - t1) - (i2 - i1)) / (t2 - t1) if t2 > t1 else 0.0


def linux_memory():
    info = {}
    with open("/proc/meminfo") as fh:
        for line in fh:
            k, v = line.split(":", 1)
            info[k] = int(v.split()[0]) * 1024
    total = info.get("MemTotal", 0)
    return total, total - info.get("MemAvailable", info.get("MemFree", 0))


def uptime_text(seconds):
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    parts = []
    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if not days and (minutes or not hours):
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    return ", ".join(parts)


def tool_system_info(args):
    lines = []
    cpu = mem = up = None
    drives = []
    cpu_name = ""
    try:
        if IS_WIN:
            cpu, mem, up, drives, cpu_name = (win_cpu_percent(), win_memory(), win_uptime(),
                                              win_drives(), win_cpu_name())
            os_name = f"Windows {platform.release()}"
        elif IS_MAC:
            os_name = f"macOS {platform.mac_ver()[0]}"
            drives = ["/"]
            try:
                total = int(run(["sysctl", "-n", "hw.memsize"]).strip())
                mem = (total, None)
                boot = int(re.search(r"sec = (\d+)", run(["sysctl", "-n", "kern.boottime"])).group(1))
                up = time.time() - boot
                load = os.getloadavg()[0]
                cpu = min(100.0, 100.0 * load / (os.cpu_count() or 1))
            except (ToolError, AttributeError, ValueError):
                pass
        else:
            os_name = platform.system() + " " + platform.release()
            cpu, mem = linux_cpu_percent(), linux_memory()
            with open("/proc/uptime") as fh:
                up = float(fh.read().split()[0])
            drives = ["/"]
    except OSError as e:
        log("system info partly failed:", repr(e))
        os_name = platform.system()

    if cpu is not None:
        threads = os.cpu_count()
        detail = ", ".join(x for x in (cpu_name, f"{threads} threads" if threads else "") if x)
        lines.append(f"CPU: {cpu:.0f}% busy" + (f" ({detail})" if detail else "") + ".")
    if mem:
        total, used = mem
        if used is not None and total:
            lines.append(f"Memory: {gb(used)} of {gb(total)} used ({100 * used / total:.0f}%).")
        elif total:
            lines.append(f"Memory: {gb(total)} installed.")
    disk_parts = []
    for d in drives:
        try:
            u = shutil.disk_usage(d)
        except OSError:
            continue
        label = d.rstrip("\\") if IS_WIN else d
        disk_parts.append(f"{label} {gb(u.free)} free of {gb(u.total)}")
    if disk_parts:
        lines.append("Disk: " + "; ".join(disk_parts) + ".")
    if up is not None:
        lines.append(f"Up for {uptime_text(up)}.")
    lines.append(f"System: {os_name}.")
    return "\n".join(lines)


# ---------------------------------------------------------------- dispatch

TOOLS = {
    "get_volume": tool_get_volume,
    "set_volume": tool_set_volume,
    "get_brightness": tool_get_brightness,
    "set_brightness": tool_set_brightness,
    "battery": tool_battery,
    "lock_screen": tool_lock_screen,
    "sleep": tool_sleep,
    "system_info": tool_system_info,
}


def do_tool(tool, args):
    fn = TOOLS.get(tool)
    if not fn:
        raise ToolError(f"Unknown tool '{tool}'. Available: {', '.join(TOOLS)}.")
    return fn(args)


def main():
    line = sys.stdin.buffer.readline().decode("utf-8-sig", errors="replace")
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
