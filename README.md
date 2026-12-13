# Base plugin marketplace

The official base plugins for the Mini AI assistant. Add this repo as a
marketplace in the assistant and install any of its plugins.

| | Plugin | What it does |
|---|--------|--------------|
| <img src="plugins/web_search/icon.png" width="32"> | `web` | Search the web and read pages. No key needed (DuckDuckGo); set `BRAVE_API_KEY` for Brave Search. |
| <img src="plugins/media/icon.png" width="32"> | `media` | Play/pause, next, previous, volume and mute for any player, plus what's playing. |
| <img src="plugins/spotify/icon.png" width="32"> | `spotify` | Play your playlists or Liked Songs, search, queue, skip, shuffle, volume. Needs Spotify Premium and a one-time login. |
| <img src="plugins/reminders/icon.png" width="32"> | `reminders` | Timers and reminders with a Windows notification and sound; they survive restarts. |
| <img src="plugins/notes/icon.png" width="32"> | `notes` | Notes and to-do lists saved as markdown files in Documents. |
| <img src="plugins/launcher/icon.png" width="32"> | `launcher` | Open apps, websites, folders and files by name. |
| <img src="plugins/system/icon.png" width="32"> | `system` | Exact volume, screen brightness, battery, lock, sleep and system info. |
| <img src="plugins/clipboard/icon.png" width="32"> | `clipboard` | Read what you copied (to summarize or translate it) and copy answers. |
| <img src="plugins/weather/icon.png" width="32"> | `weather` | Current weather and forecasts from Open-Meteo, no key needed. |
| <img src="plugins/calculator/icon.png" width="32"> | `calculator` | Safe math, unit conversion and currency conversion. |
| <img src="plugins/calendar/icon.png" width="32"> | `calendar` | Read today's and upcoming events from Google or Outlook calendar links. |
| <img src="plugins/screenshot/icon.png" width="32"> | `screenshot` | Take a screenshot and ask a vision model about it. |

All plugins are Python, standard library only, so they need `python` on your
PATH and nothing else. Each plugin's README is shown on its page in the app.

## How a marketplace works

A marketplace is any git repo with a `marketplace.toml` at its root. It can:

- hold plugins in the repo itself (`[[plugins]]` with `path`),
- link to plugins in other repos (`[[plugins]]` with `git`, optional `rev` and `subdir`),
- include other marketplaces (`[[marketplaces]]` with `git`, optional `rev`).

See `marketplace.toml` for the format, and `docs/MARKETPLACE.md` and
`docs/PLUGINS.md` in the assistant repo for the full spec and how to write a
plugin.

## Adding your plugin

Open a pull request that either adds your plugin folder under `plugins/`, or
adds a `[[plugins]]` entry with a `git` link to your own repo. Give it a few
`keywords` so the assistant's tool search can find it.

## Plugin page fields

Optional `plugin.toml` fields used for the plugin's card and page:

```toml
display_name = "Weather"         # title on the card
icon = "icon.png"                # 128x128 PNG in the plugin folder
readme = "README.md"             # shown on the plugin's page
authors = ["Your Name"]
license = "MIT"
homepage = "https://github.com/you/your-plugin"

[[credits]]                      # services or libraries to credit, zero or more
name = "Open-Meteo"
url = "https://open-meteo.com"
note = "Weather data, CC BY 4.0"
```

The icons here are drawn by `tools/make_icons.py` (needs Pillow).
