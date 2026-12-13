# Base plugin marketplace

The official base plugins for the Mini AI assistant. Add this repo as a
marketplace in the assistant and install any of its plugins.

| Plugin    | What it does |
|-----------|--------------|
| `web`     | Search the web and read pages. No key needed (DuckDuckGo); set `BRAVE_API_KEY` for Brave Search. |
| `media`   | Play/pause, next, previous, volume and mute for any player, using the system media keys. |
| `spotify` | Play your playlists or Liked Songs, search, play songs, queue, skip, shuffle, volume. Needs Spotify Premium and a one-time login (see `plugins/spotify/README.md`). |

All three are Python, standard library only, so they need `python` on your
PATH and nothing else.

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
