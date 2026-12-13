# media

Control whatever is playing (Spotify, YouTube in a browser, VLC, Media Player...)
by pressing the system media keys. Python standard library only.

| Tool | What it does |
|---|---|
| `play_pause` | Pause or resume playback (toggle) |
| `next` / `previous` | Next / previous track |
| `stop` | Stop playback |
| `volume_up` / `volume_down` | Change system volume; `steps` 1-10, default 2 (one step is about 2%) |
| `mute` | Mute or unmute (toggle) |
| `now_playing` | Title, artist and app of the current media (read-only) |

## How it works

- **Windows:** `user32.keybd_event` with `VK_MEDIA_PLAY_PAUSE`, `VK_MEDIA_NEXT_TRACK`,
  `VK_VOLUME_UP` and so on. `now_playing` runs Windows PowerShell (`powershell.exe`, 5.1)
  to query the WinRT `GlobalSystemMediaTransportControlsSessionManager`; it takes about half a second.
- **Linux:** `playerctl` for playback and `now_playing`; `pactl` (or `amixer`) for volume.
- **macOS:** `osascript`. Playback controls Spotify or Music, whichever is running; volume
  and mute use the system output volume.

## Testing without touching your audio

Set `MEDIA_PLUGIN_DRY_RUN=1` and the plugin reports which key it would press
instead of pressing it. `now_playing` only reads, so it runs normally.

```
set MEDIA_PLUGIN_DRY_RUN=1
echo {"id":1,"tool":"volume_up","args":{"steps":3}} | python media.py
{"id": 1, "ok": true, "output": "[dry run] Would press VK_VOLUME_UP (0xAF) x3. Turned the volume up by 3 steps."}
```

Notes: media keys go to whichever app Windows considers the active media session.
Play/pause and mute are toggles, so the reply says "Paused or resumed" rather than guessing.
