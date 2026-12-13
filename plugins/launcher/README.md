# Open Apps & Files

Ask the assistant to open an app, a website, a folder or a file by name, and it opens it for you.
It can also find files you've lost track of in your Desktop, Documents and Downloads folders.

| Tool | What it does |
|---|---|
| `open_app` | Opens an installed app by name. Matches Start Menu shortcuts and Store apps, so "chrome", "calc" or "the paint app" all work |
| `open_website` | Opens a web address (adds `https://` when missing) or a well-known site by name (YouTube, Gmail, GitHub...). Anything else becomes a web search |
| `open_folder` | Opens Downloads, Documents, Desktop, Pictures, Music, Videos, your home folder, or any folder path in File Explorer |
| `find_file` | Searches file names in Desktop, Documents and Downloads and lists the best matches with size and date (read-only) |
| `open_file` | Opens a file by its full path, or searches for it by name and opens the best match. If several files match equally well, it lists them and asks which one |

## Example requests

- "Open Notepad" / "Launch Spotify" / "Start the calculator"
- "Open YouTube" / "Go to github.com" / "Open a search for pasta recipes"
- "Open my Downloads folder" / "Show me the desktop"
- "Where is my resume?" / "Find the budget spreadsheet"
- "Open the file called trip photos" / "Open C:\Users\me\Documents\notes.txt"

## Setup

Nothing to set up. Python 3 standard library only.

- **Windows:** apps are found in the Start Menu folders
  (`%ProgramData%` and `%AppData%\Microsoft\Windows\Start Menu\Programs`, `.lnk` and `.url`)
  and through Windows PowerShell's `Get-StartApps` (Store apps such as Calculator and Notepad).
  Shortcuts open with `os.startfile`; Store apps open with `explorer.exe shell:AppsFolder\<AppID>`.
  Known folders are looked up with `SHGetKnownFolderPath`, so folders moved to OneDrive work too.
- **macOS:** apps from `/Applications`, `/System/Applications` and `~/Applications`; things open with `open`.
- **Linux:** apps from `.desktop` files, started with `gtk-launch` (or `gio launch`); things open with `xdg-open`.

Optional settings (environment variables):

| Variable | Default | Meaning |
|---|---|---|
| `LAUNCHER_SEARCH_URL` | `https://www.google.com/search?q={}` | Search page used when `open_website` gets words instead of an address (`{}` is replaced by the words) |
| `LAUNCHER_DRY_RUN` | off | `1` reports what would open instead of opening it |

## Safety notes

- Nothing you say is ever run as a command. Apps are chosen only from the Start Menu (plus a
  few built-in Windows tools such as Task Manager), and everything is opened with
  `os.startfile` / `explorer.exe` (or `open` / `xdg-open`), never through a shell.
- `open_file` refuses programs, scripts and shortcuts (`.exe`, `.bat`, `.ps1`, `.vbs`, `.msi`,
  `.lnk`, `.url`, `.py` and similar). To start a program, ask for the app by name.
- `open_website` only opens `http` and `https` addresses; `file:`, `javascript:` and other
  schemes are refused.
- `find_file` only reads file names. It skips hidden folders, `node_modules`, `AppData` and
  similar, does not follow folder links, and stops after about 4 seconds or 150,000 entries.

## Testing without opening anything

```
set LAUNCHER_DRY_RUN=1
echo {"id":1,"tool":"open_app","args":{"name":"calculator"}} | python launcher.py
{"id": 1, "ok": true, "output": "[dry run] Would open Calculator (shell:AppsFolder\\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App). Opening Calculator."}
```
