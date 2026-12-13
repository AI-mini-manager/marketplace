# Spotify plugin

Control Spotify by voice or chat: play songs, artists, albums and your own
playlists, play your Liked Songs, pause, skip, shuffle, set the volume, add
songs to the queue, search, and see what's playing.

Python standard library only. Works on Windows, macOS and Linux.

## What you need

- **A Spotify account and your own free Spotify developer app.** Spotify
  doesn't let one shared app serve everyone, so each user makes a small
  personal app (5 minutes, once).
- **Spotify Premium** for anything that controls playback (play, pause,
  skip, shuffle, volume, queue, Liked Songs, playlists). This is Spotify's
  rule. Since February 2026 Spotify also requires the *owner* of a personal
  developer app to have Premium, so in practice you need Premium to use this
  plugin at all. Read-only tools (search, now playing, devices, list
  playlists) don't control playback.
- **A Spotify app running somewhere** (desktop app, phone, web player,
  speaker). The plugin controls an existing Spotify player; it doesn't play
  audio itself. If nothing is active, it wakes your first available device.

## One-time setup

1. **Create a developer app.** Go to
   <https://developer.spotify.com/dashboard>, log in, and click
   **Create app**.
   - App name / description: anything, e.g. "My assistant".
   - **Redirect URI:** `http://127.0.0.1:8888/callback` (type it exactly,
     then click **Add**). Spotify doesn't accept `localhost`; use
     `127.0.0.1`.
   - Under "Which API/SDKs are you planning to use?" tick **Web API**.
   - Accept the terms and **Save**.
2. **Copy the Client ID** from the app's **Settings** page. You don't need
   the Client Secret: the plugin logs in with PKCE.
3. *(Only if you'll log in with a different Spotify account than the one
   that owns the app)* open **User Management** in the app and add that
   account's name and email. A personal app allows a few users.
4. **Log in.** Open a terminal in this plugin folder and run:

   ```
   python spotify.py login
   ```

   Paste the Client ID when asked (or run
   `python spotify.py login YOUR_CLIENT_ID`, or set the
   `SPOTIFY_CLIENT_ID` environment variable). Your browser opens. Approve
   the access, and you'll see "Spotify login finished".

   This creates two files here:
   - `settings.json`: your Client ID (and optional `"port"`)
   - `.token.json`: your login. **Keep it private**: it grants control of
     your Spotify account. Both files are git-ignored.

   The login refreshes itself. Run `login` again only if the assistant says
   your login expired.

5. **Check it:** `python spotify.py status`

### Port 8888 already in use?

Put a different port in `settings.json`, e.g.
`{"client_id": "...", "port": 8901}`, add
`http://127.0.0.1:8901/callback` to the app's redirect URIs, and run
`login` again.

### Other commands

- `python spotify.py status`: shows whether setup is done
- `python spotify.py logout`: deletes `.token.json`

## Tools

| Tool | What it does |
|---|---|
| `play` | Play a song, artist, album or playlist by name (`query`, `kind`), or resume with no query |
| `pause` | Pause |
| `next` / `previous` | Skip forward / back |
| `now_playing` | What's playing now |
| `search` | Search without playing (up to 5 results) |
| `my_playlists` | List your own playlists |
| `play_playlist` | Play one of your playlists; the name can be partial or approximate |
| `play_liked` | Play your Liked Songs (the 100 most recent) |
| `shuffle` | Shuffle `on` / `off` |
| `volume` | Volume 0-100 (some devices, such as phones, don't allow it) |
| `queue` | Add a song to the queue |
| `devices` | List your Spotify devices |

## Example requests

```
assistant ask "play bohemian rhapsody"
assistant ask "play some daft punk"
assistant ask "play my workout playlist"
assistant ask "play my liked songs"
assistant ask "what's playing?"
assistant ask "turn shuffle on and skip this song"
assistant ask "set spotify volume to 40"
assistant ask "queue up hey jude"

assistant call spotify__play "{\"query\": \"random access memories\", \"kind\": \"album\"}"
assistant call spotify__play_playlist "{\"name\": \"chill\"}"
assistant call spotify__volume "{\"level\": 30}"
```

## Troubleshooting

- **"Spotify isn't set up yet" / "isn't logged in"**: run the login step.
- **"needs a Spotify Premium account"**: playback control is Premium-only.
- **"No Spotify device is available"**: open Spotify on your PC or phone
  first. Play something once if it still doesn't respond.
- **"This Spotify account isn't allowed to use your developer app"**: add
  the account under User Management (step 3), then log in again.
- **INVALID_CLIENT: Invalid redirect URI** in the browser: the redirect URI
  in the dashboard must be exactly `http://127.0.0.1:8888/callback` (or your
  custom port).
