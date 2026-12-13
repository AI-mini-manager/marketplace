# System Controls

Set the volume or screen brightness to an exact level, check your battery, lock the computer or
put it to sleep, and see how busy your PC is, all by asking the assistant.

| Tool | What it does |
|---|---|
| `set_volume` | Sets the system volume to an exact level, `level` 0-100. Unmutes the sound if it was muted and the level is above 0 |
| `get_volume` | Says the current volume and whether it is muted (read-only) |
| `set_brightness` | Sets the screen brightness, `level` 0-100. Laptop and tablet built-in screens only |
| `get_brightness` | Says the current screen brightness (read-only) |
| `battery` | Battery percent, charging or not, time left, battery saver (read-only) |
| `lock_screen` | Locks the computer right away |
| `sleep` | Puts the computer to sleep (after a 2 second pause, so the assistant can answer first) |
| `system_info` | CPU use, memory use, free space on each drive, uptime and Windows version (read-only) |

To turn the volume up or down a little, or mute, use the **media** plugin; this plugin sets exact levels.

## Example requests

- "Set the volume to 30" / "What's the volume?"
- "Make the screen brightness 70 percent" / "How bright is the screen?"
- "How much battery do I have left?" / "Is my laptop charging?"
- "Lock my computer" / "Put the PC to sleep"
- "How much RAM am I using?" / "How much disk space is free?" / "How long has my computer been on?"

## Setup

Nothing to set up. Python 3 standard library only.

- **Windows:** volume uses the Windows Core Audio API (`IAudioEndpointVolume` on the default
  speakers) called directly through `ctypes`. Brightness uses WMI (`WmiMonitorBrightness` and
  `WmiMonitorBrightnessMethods`) through Windows PowerShell and takes under a second. Battery uses
  `GetSystemPowerStatus`, lock uses `LockWorkStation`, sleep uses `SetSuspendState`, and system
  info uses `GetSystemTimes`, `GlobalMemoryStatusEx` and `GetTickCount64`.
- **Linux:** volume with `pactl` (or `amixer`), brightness with `brightnessctl`, battery from
  `/sys/class/power_supply`, lock with `loginctl lock-session`, sleep with `systemctl suspend`.
- **macOS:** volume with `osascript`, battery with `pmset`, `lock_screen` turns the display off
  (`pmset displaysleepnow`), sleep with `pmset sleepnow`. Brightness is not supported.

On a desktop PC, brightness and battery give a friendly "not available" answer: desktop monitors
are usually adjusted with their own buttons, and there is no battery.

## Safety notes

- `lock_screen` and `sleep` act immediately. Unsaved work stays open (nothing is closed or shut
  down), but the person will have to sign in again after locking.
- The plugin never shuts down, restarts or signs out, and it runs no commands from your words:
  the only arguments are numbers from 0 to 100.
- Set `SYSTEM_DRY_RUN=1` to test safely: `lock_screen`, `sleep`, `set_volume` and
  `set_brightness` then only report what they would do (they still read the current level).
  The read-only tools always run normally.

```
set SYSTEM_DRY_RUN=1
echo {"id":1,"tool":"set_volume","args":{"level":35}} | python system.py
{"id": 1, "ok": true, "output": "[dry run] Would change the volume from 53% to 35%. Set the volume to 35%."}
```
