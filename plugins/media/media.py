#!/usr/bin/env python3
"""media plugin: control any music/video player with the system media keys.

Protocol: read one JSON line {"id", "tool", "args"} from stdin, print one JSON
line {"id", "ok": true, "output": ...} or {"id", "ok": false, "error": ...}.
Logs go to stderr. Standard library only.

Windows: user32 keybd_event with the VK_MEDIA_* / VK_VOLUME_* keys; now_playing
via PowerShell + WinRT GlobalSystemMediaTransportControlsSessionManager.
Linux:   playerctl for playback, pactl (or amixer) for volume.
macOS:   osascript (Spotify / Music for playback, system volume for volume).

MEDIA_PLUGIN_DRY_RUN=1 reports which key would be pressed instead of pressing it.
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import time

VK = {
    "play_pause": 0xB3,   # VK_MEDIA_PLAY_PAUSE
    "next": 0xB0,         # VK_MEDIA_NEXT_TRACK
    "previous": 0xB1,     # VK_MEDIA_PREV_TRACK
    "stop": 0xB2,         # VK_MEDIA_STOP
    "volume_up": 0xAF,    # VK_VOLUME_UP
    "volume_down": 0xAE,  # VK_VOLUME_DOWN
    "mute": 0xAD,         # VK_VOLUME_MUTE
}
KEY_NAMES = {
    0xB3: "VK_MEDIA_PLAY_PAUSE", 0xB0: "VK_MEDIA_NEXT_TRACK", 0xB1: "VK_MEDIA_PREV_TRACK",
    0xB2: "VK_MEDIA_STOP", 0xAF: "VK_VOLUME_UP", 0xAE: "VK_VOLUME_DOWN", 0xAD: "VK_VOLUME_MUTE",
}

MESSAGES = {
    "play_pause": "Paused or resumed playback.",
    "next": "Skipped to the next track.",
    "previous": "Went back to the previous track.",
    "stop": "Stopped playback.",
    "mute": "Muted or unmuted the sound.",
}

DEFAULT_STEPS = 2


class ToolError(Exception):
    pass


def log(*parts):
    print("[media]", *parts, file=sys.stderr)


def dry_run():
    return os.environ.get("MEDIA_PLUGIN_DRY_RUN", "").strip().lower() in ("1", "true", "yes", "on")


def parse_steps(args):
    steps = args.get("steps", DEFAULT_STEPS)
    if steps is None:
        steps = DEFAULT_STEPS
    if isinstance(steps, str) and steps.strip().lstrip("-").isdigit():
        steps = int(steps.strip())  # small models sometimes send "3"
    if isinstance(steps, float) and steps.is_integer():
        steps = int(steps)
    if isinstance(steps, bool) or not isinstance(steps, int):
        raise ToolError("'steps' must be a whole number from 1 to 10.")
    if not 1 <= steps <= 10:
        raise ToolError("'steps' must be between 1 and 10.")
    return steps


def run(cmd, timeout=5):
    log("run:", " ".join(cmd))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise ToolError(f"'{cmd[0]}' is not installed.")
    except subprocess.TimeoutExpired:
        raise ToolError(f"'{cmd[0]}' did not respond in time.")
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip()
        if "No players found" in msg:
            raise ToolError("No media player is running.")
        raise ToolError(msg or f"'{cmd[0]}' failed (exit code {r.returncode}).")
    return r.stdout


# ---------------------------------------------------------------- Windows

def win_press(vk, times=1):
    import ctypes
    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    for i in range(times):
        user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY, 0)
        user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
        if i + 1 < times:
            time.sleep(0.02)


NOW_PLAYING_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$type) {
  $t = $asTaskGeneric.MakeGenericMethod($type).Invoke($null, @($op))
  if (-not $t.Wait(4000)) { throw 'timeout' }
  $t.Result
}
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType = WindowsRuntime]
$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
$s = $mgr.GetCurrentSession()
if ($null -eq $s) { '{"none":true}'; exit 0 }
$p = Await ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
$status = "$($s.GetPlaybackInfo().PlaybackStatus)"
[pscustomobject]@{ title = "$($p.Title)"; artist = "$($p.Artist)"; album = "$($p.AlbumTitle)";
  app = "$($s.SourceAppUserModelId)"; status = $status } | ConvertTo-Json -Compress
"""


def friendly_app(app_id):
    a = app_id.lower()
    known = [("spotify", "Spotify"), ("chrome", "Chrome"), ("msedge", "Edge"), ("firefox", "Firefox"),
             ("vlc", "VLC"), ("zunemusic", "Media Player"), ("zunevideo", "Movies & TV"),
             ("brave", "Brave"), ("opera", "Opera"), ("itunes", "iTunes"), ("applemusic", "Apple Music")]
    for needle, name in known:
        if needle in a:
            return name
    name = app_id.split("!")[0].split("\\")[-1]
    if name.lower().endswith(".exe"):
        name = name[:-4]
    return name.split("_")[0] or app_id


def win_now_playing():
    # Windows PowerShell 5.1 is needed: pwsh (.NET Core) has no WinRT projection.
    ps = shutil.which("powershell") or shutil.which("powershell.exe")
    if not ps:
        raise ToolError("Windows PowerShell is not available, so I can't read what's playing.")
    encoded = base64.b64encode(NOW_PLAYING_PS.encode("utf-16-le")).decode("ascii")
    cmd = [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]
    log("run: powershell now_playing script")
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=8)
    except subprocess.TimeoutExpired:
        raise ToolError("Reading the current media timed out.")
    out = r.stdout.decode("utf-8", errors="replace").strip()
    if r.returncode != 0 or not out:
        log("powershell stderr:", r.stderr.decode("utf-8", errors="replace").strip()[:500])
        raise ToolError("Couldn't read what's playing from Windows.")
    try:
        info = json.loads(out.splitlines()[-1])
    except ValueError:
        log("unexpected powershell output:", out[:500])
        raise ToolError("Couldn't read what's playing from Windows.")
    return info


# ---------------------------------------------------------------- Linux

def linux_action(tool, steps):
    if tool in ("play_pause", "next", "previous", "stop"):
        verb = {"play_pause": "play-pause", "next": "next", "previous": "previous", "stop": "stop"}[tool]
        if not shutil.which("playerctl"):
            raise ToolError("playerctl is not installed (e.g. 'sudo apt install playerctl').")
        run(["playerctl", verb])
        return
    pct = steps * 2
    if shutil.which("pactl"):
        if tool == "mute":
            run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"])
        else:
            sign = "+" if tool == "volume_up" else "-"
            run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{sign}{pct}%"])
    elif shutil.which("amixer"):
        if tool == "mute":
            run(["amixer", "-q", "-D", "pulse", "sset", "Master", "toggle"])
        else:
            sign = "+" if tool == "volume_up" else "-"
            run(["amixer", "-q", "sset", "Master", f"{pct}%{sign}"])
    else:
        raise ToolError("Neither pactl nor amixer is installed, so I can't change the volume.")


def linux_now_playing():
    if not shutil.which("playerctl"):
        raise ToolError("playerctl is not installed (e.g. 'sudo apt install playerctl').")
    fmt = "{{playerName}}\t{{status}}\t{{title}}\t{{artist}}\t{{album}}"
    try:
        out = run(["playerctl", "metadata", "--format", fmt]).strip()
    except ToolError as e:
        if "No media player" in str(e) or "No player" in str(e):
            return {"none": True}
        raise
    parts = (out.split("\t") + [""] * 5)[:5]
    return {"app": parts[0], "status": parts[1], "title": parts[2], "artist": parts[3], "album": parts[4]}


# ---------------------------------------------------------------- macOS

MAC_PLAYER = """
on run argv
  set cmd to item 1 of argv
  repeat with appName in {"Spotify", "Music"}
    if application appName is running then
      using terms from application "Music"
        tell application appName
          if cmd is "playpause" then playpause
          if cmd is "next" then next track
          if cmd is "previous" then previous track
          if cmd is "stop" then pause
        end tell
      end using terms from
      return appName
    end if
  end repeat
  return "none"
end run
"""

MAC_NOW = """
repeat with appName in {"Spotify", "Music"}
  if application appName is running then
    using terms from application "Music"
      tell application appName
        if player state is stopped then return "none"
        return appName & tab & (player state as text) & tab & (name of current track) & tab & (artist of current track) & tab & (album of current track)
      end tell
    end using terms from
  end if
end repeat
return "none"
"""


def mac_action(tool, steps):
    if tool in ("play_pause", "next", "previous", "stop"):
        verb = {"play_pause": "playpause", "next": "next", "previous": "previous", "stop": "stop"}[tool]
        res = run(["osascript", "-e", MAC_PLAYER, verb]).strip()
        if res == "none":
            raise ToolError("No supported player (Spotify or Music) is running.")
        return
    if tool == "mute":
        run(["osascript", "-e", "set volume output muted (not (output muted of (get volume settings)))"])
    else:
        delta = steps * 2 if tool == "volume_up" else -steps * 2
        run(["osascript", "-e",
             f"set volume output volume ((output volume of (get volume settings)) + ({delta}))"])


def mac_now_playing():
    out = run(["osascript", "-e", MAC_NOW]).strip()
    if out == "none" or not out:
        return {"none": True}
    parts = (out.split("\t") + [""] * 5)[:5]
    return {"app": parts[0], "status": parts[1], "title": parts[2], "artist": parts[3], "album": parts[4]}


# ---------------------------------------------------------------- tools

def format_now_playing(info):
    if info.get("none") or not (info.get("title") or "").strip():
        return "Nothing is playing right now."
    title = info["title"].strip()
    artist = (info.get("artist") or "").strip()
    app = friendly_app(info.get("app") or "") if sys.platform == "win32" else (info.get("app") or "").strip()
    status = (info.get("status") or "").strip().lower()
    verb = "Paused" if status == "paused" else ("Stopped" if status == "stopped" else "Playing")
    text = f"{verb}: {title}"
    if artist:
        text += f" by {artist}"
    if app:
        text += f" ({app})"
    return text + "."


def do_tool(tool, args):
    if tool == "now_playing":
        if sys.platform == "win32":
            info = win_now_playing()
        elif sys.platform == "darwin":
            info = mac_now_playing()
        else:
            info = linux_now_playing()
        return format_now_playing(info)

    if tool not in VK:
        raise ToolError(f"Unknown tool '{tool}'. Available: {', '.join(list(VK) + ['now_playing'])}.")

    steps = parse_steps(args) if tool in ("volume_up", "volume_down") else 1

    if tool == "volume_up":
        message = f"Turned the volume up by {steps} step{'s' if steps != 1 else ''}."
    elif tool == "volume_down":
        message = f"Turned the volume down by {steps} step{'s' if steps != 1 else ''}."
    else:
        message = MESSAGES[tool]

    if dry_run():
        vk = VK[tool]
        times = f" x{steps}" if steps != 1 else ""
        return f"[dry run] Would press {KEY_NAMES[vk]} (0x{vk:02X}){times}. {message}"

    if sys.platform == "win32":
        win_press(VK[tool], steps)
    elif sys.platform == "darwin":
        mac_action(tool, steps)
    else:
        linux_action(tool, steps)
    return message


def main():
    line = sys.stdin.buffer.readline().decode("utf-8", "replace")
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
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
