#!/usr/bin/env python3
"""launcher plugin: open apps, websites, folders and files.

Protocol: read one JSON line {"id", "tool", "args"} from stdin, print one JSON
line {"id", "ok": true, "output": ...} or {"id", "ok": false, "error": ...}.
Logs go to stderr. Standard library only.

Safety: arguments are never run as shell commands. Apps are picked only from
the Start Menu (shortcuts and Get-StartApps) or a short list of built-in
Windows tools, and everything is opened with os.startfile or explorer.exe
(open / xdg-open on macOS and Linux). Programs and scripts found by
find_file are never opened.

LAUNCHER_DRY_RUN=1 reports what would open instead of opening it.
"""

import base64
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

SEARCH_SECONDS = 4.0        # find_file time cap
SEARCH_MAX_ENTRIES = 150000  # find_file entry cap
MAX_RESULTS = 8

# Words people say that map to a Start Menu name.
APP_ALIASES = {
    "calc": "calculator",
    "chrome": "google chrome",
    "edge": "microsoft edge",
    "firefox": "firefox",
    "vscode": "visual studio code",
    "vs code": "visual studio code",
    "explorer": "file explorer",
    "files": "file explorer",
    "file manager": "file explorer",
    "my files": "file explorer",
    "cmd": "command prompt",
    "store": "microsoft store",
    "app store": "microsoft store",
    "teams": "microsoft teams",
    "settings app": "settings",
    "windows settings": "settings",
    "control panel": "control panel",
    "snipping tool": "snipping tool",
    "word": "word",
}

# Fallback when nothing in the Start Menu matches (Windows built-in programs).
WIN_BUILTINS = {
    "notepad": ("Notepad", "notepad.exe"),
    "calculator": ("Calculator", "calc.exe"),
    "paint": ("Paint", "mspaint.exe"),
    "task manager": ("Task Manager", "taskmgr.exe"),
    "control panel": ("Control Panel", "control.exe"),
    "file explorer": ("File Explorer", "explorer.exe"),
    "command prompt": ("Command Prompt", "cmd.exe"),
    "snipping tool": ("Snipping Tool", "snippingtool.exe"),
}

# Start Menu entries that are rarely what someone means by "open X".
JUNK_WORDS = ("uninstall", "readme", "read me", "release notes", "documentation", "manual",
              "license", "help", "website", "on the web", "changelog", "what's new")

SITES = {
    "google": "https://www.google.com",
    "youtube": "https://www.youtube.com",
    "gmail": "https://mail.google.com",
    "google maps": "https://maps.google.com",
    "maps": "https://maps.google.com",
    "google drive": "https://drive.google.com",
    "drive": "https://drive.google.com",
    "google calendar": "https://calendar.google.com",
    "calendar": "https://calendar.google.com",
    "google docs": "https://docs.google.com",
    "translate": "https://translate.google.com",
    "google translate": "https://translate.google.com",
    "facebook": "https://www.facebook.com",
    "instagram": "https://www.instagram.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "reddit": "https://www.reddit.com",
    "wikipedia": "https://www.wikipedia.org",
    "github": "https://github.com",
    "linkedin": "https://www.linkedin.com",
    "netflix": "https://www.netflix.com",
    "amazon": "https://www.amazon.com",
    "whatsapp": "https://web.whatsapp.com",
    "whatsapp web": "https://web.whatsapp.com",
    "outlook": "https://outlook.live.com",
    "spotify": "https://open.spotify.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
}

# Never opened by open_file: they would run code instead of showing a document.
BLOCKED_EXT = {
    ".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf",
    ".wsh", ".msi", ".msp", ".msc", ".scr", ".cpl", ".hta", ".jar", ".pif", ".reg", ".lnk",
    ".url", ".application", ".appref-ms", ".appx", ".msix", ".py", ".pyw", ".sh", ".app",
    ".command", ".desktop", ".scf", ".inf", ".gadget", ".settingcontent-ms",
}

SKIP_DIRS = {"node_modules", "__pycache__", "$recycle.bin", "appdata", "site-packages",
             "venv", ".venv", "env", ".git", ".svn", ".hg", "target", "build", "dist"}

FILLER = {"the", "my", "a", "an", "file", "called", "named", "document", "doc"}

KNOWN_FOLDERS = {
    # name: (Windows known-folder GUID, home sub-folder elsewhere)
    "desktop": ("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}", "Desktop"),
    "documents": ("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}", "Documents"),
    "downloads": ("{374DE290-123F-4565-9164-39C4925E467B}", "Downloads"),
    "pictures": ("{33E28130-4E1E-4676-835A-98395C3BC3BB}", "Pictures"),
    "music": ("{4BD8D571-6D19-48D3-BE97-422220080E43}", "Music"),
    "videos": ("{18989B1D-99B5-455B-841C-AB7C74E4DDFC}", "Videos"),
}
FOLDER_ALIASES = {
    "download": "downloads", "document": "documents", "my documents": "documents",
    "docs": "documents", "picture": "pictures", "photos": "pictures", "images": "pictures",
    "video": "videos", "movies": "videos", "songs": "music", "home": "home",
    "user folder": "home", "my folder": "home",
}


class ToolError(Exception):
    pass


def log(*parts):
    print("[launcher]", *parts, file=sys.stderr)


def dry_run():
    return os.environ.get("LAUNCHER_DRY_RUN", "").strip().lower() in ("1", "true", "yes", "on")


def get_text_arg(args, *names, required=True, label=None):
    for n in names:
        v = args.get(n)
        if v is None:
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            v = str(v)
        if not isinstance(v, str):
            raise ToolError(f"'{names[0]}' must be text.")
        v = v.strip().strip('"').strip()
        if v:
            if len(v) > 500:
                raise ToolError(f"'{names[0]}' is too long.")
            return v
    if required:
        raise ToolError(f"Please tell me {label or 'what to open'} ('{names[0]}').")
    return ""


def norm(s):
    s = s.lower().replace("&", " and ")
    s = re.sub(r"[^\w+#.' ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------- opening

def open_target(target):
    """Open a file, folder or URL with the default handler. No shell."""
    log("open:", target)
    if IS_WIN:
        os.startfile(target)
    elif IS_MAC:
        subprocess.Popen(["open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        if not shutil.which("xdg-open"):
            raise ToolError("xdg-open is not installed, so I can't open things.")
        subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)


# ---------------------------------------------------------------- known folders

def win_known_folder(guid_str):
    import ctypes
    import uuid
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("data", ctypes.c_byte * 16)]

    guid = GUID()
    ctypes.memmove(ctypes.byref(guid), uuid.UUID(guid_str).bytes_le, 16)
    shell32 = ctypes.WinDLL("shell32")
    ole32 = ctypes.WinDLL("ole32")
    shell32.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
                                             ctypes.POINTER(ctypes.c_void_p)]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    p = ctypes.c_void_p()
    hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(p))
    try:
        if hr != 0 or not p.value:
            return None
        return ctypes.wstring_at(p.value)
    finally:
        if p.value:
            ole32.CoTaskMemFree(p)


def known_folder(key):
    if key == "home":
        return os.path.expanduser("~")
    guid, sub = KNOWN_FOLDERS[key]
    if IS_WIN:
        try:
            path = win_known_folder(guid)
            if path:
                return path
        except Exception as e:
            log("SHGetKnownFolderPath failed:", repr(e))
    return os.path.join(os.path.expanduser("~"), sub)


def folder_key(name):
    n = norm(name)
    n = re.sub(r"^(my|the) ", "", n)
    n = re.sub(r" (folder|directory)$", "", n)
    if n in KNOWN_FOLDERS or n == "home":
        return n
    return FOLDER_ALIASES.get(n)


# ---------------------------------------------------------------- apps

START_APPS_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress
"""


def win_start_apps():
    ps = shutil.which("powershell") or shutil.which("powershell.exe")
    if not ps:
        return []
    encoded = base64.b64encode(START_APPS_PS.encode("utf-16-le")).decode("ascii")
    try:
        r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-EncodedCommand", encoded], capture_output=True, timeout=8)
    except (subprocess.TimeoutExpired, OSError) as e:
        log("Get-StartApps failed:", repr(e))
        return []
    out = r.stdout.decode("utf-8", errors="replace").strip()
    if r.returncode != 0 or not out:
        log("Get-StartApps error:", r.stderr.decode("utf-8", errors="replace")[:300])
        return []
    try:
        data = json.loads(out)
    except ValueError:
        log("Get-StartApps output was not JSON")
        return []
    if isinstance(data, dict):
        data = [data]
    apps = []
    for item in data:
        name, app_id = (item.get("Name") or "").strip(), (item.get("AppID") or "").strip()
        if name and app_id:
            apps.append({"name": name, "kind": "appid", "target": app_id})
    return apps


def win_shortcuts():
    roots = []
    for var in ("ProgramData", "APPDATA"):
        base = os.environ.get(var)
        if base:
            roots.append(os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs"))
    apps = []
    for root in roots:
        for dirpath, _dirs, files in os.walk(root):
            for f in files:
                stem, ext = os.path.splitext(f)
                if ext.lower() in (".lnk", ".url"):
                    apps.append({"name": stem, "kind": "path", "target": os.path.join(dirpath, f)})
    return apps


def mac_apps():
    apps = []
    for root in ("/Applications", "/System/Applications", "/System/Applications/Utilities",
                 os.path.expanduser("~/Applications")):
        try:
            for entry in os.scandir(root):
                if entry.name.endswith(".app"):
                    apps.append({"name": entry.name[:-4], "kind": "mac", "target": entry.path})
        except OSError:
            pass
    return apps


def linux_apps():
    apps = []
    dirs = [os.path.expanduser("~/.local/share/applications"), "/usr/share/applications",
            "/usr/local/share/applications", "/var/lib/flatpak/exports/share/applications",
            "/var/lib/snapd/desktop/applications"]
    for root in dirs:
        try:
            entries = list(os.scandir(root))
        except OSError:
            continue
        for entry in entries:
            if not entry.name.endswith(".desktop"):
                continue
            name, hidden = None, False
            try:
                with open(entry.path, encoding="utf-8", errors="replace") as fh:
                    section = ""
                    for line in fh:
                        line = line.strip()
                        if line.startswith("["):
                            section = line
                        elif section == "[Desktop Entry]":
                            if line.startswith("Name=") and name is None:
                                name = line[5:].strip()
                            elif line in ("NoDisplay=true", "Hidden=true"):
                                hidden = True
            except OSError:
                continue
            if name and not hidden:
                apps.append({"name": name, "kind": "desktop", "target": entry.name[:-8]})
    return apps


def collect_apps():
    if IS_WIN:
        apps = win_shortcuts() + win_start_apps()
    elif IS_MAC:
        apps = mac_apps()
    else:
        apps = linux_apps()
    # Dedupe by name; a real shortcut file is preferred over an AppID.
    seen = {}
    for a in apps:
        key = norm(a["name"])
        if key and (key not in seen or (seen[key]["kind"] == "appid" and a["kind"] == "path"
                                         and a["target"].lower().endswith(".lnk"))):
            seen[key] = a
    return list(seen.values())


def score_name(query, name):
    q, n = norm(query), norm(name)
    if not q or not n:
        return 0.0
    words = n.split()
    if n == q:
        s = 100.0
    elif n.replace(" ", "") == q.replace(" ", ""):
        s = 97.0
    elif re.search(r"(^| )" + re.escape(q) + r"( |$)", n):
        s = 88.0 - 0.3 * (len(n) - len(q))
    elif n.startswith(q):
        s = 84.0 - 0.3 * (len(n) - len(q))
    elif all(any(w.startswith(t) for w in words) for t in q.split()):
        s = 76.0 - 0.2 * (len(n) - len(q))
    elif q in n:
        s = 68.0 - 0.2 * (len(n) - len(q))
    else:
        s = 60.0 * difflib.SequenceMatcher(None, q, n).ratio()
    if any(j in n for j in JUNK_WORDS) and not any(j in q for j in JUNK_WORDS):
        s -= 35
    return s


def clean_app_query(name):
    q = norm(name)
    q = re.sub(r"^(the|my) ", "", q)
    q = re.sub(r" (app|application|program)$", "", q)
    return APP_ALIASES.get(q, q)


def find_app(name):
    query = clean_app_query(name)
    plain = norm(name)
    apps = collect_apps()
    log(f"{len(apps)} apps found; query '{query}'")
    ranked = sorted(((max(score_name(query, a["name"]), score_name(plain, a["name"]) - 5), a)
                     for a in apps),
                    key=lambda t: (-t[0], len(t[1]["name"])))
    if ranked and ranked[0][0] >= 55:
        return ranked[0][1], ranked
    if IS_WIN and query in WIN_BUILTINS:
        title, exe = WIN_BUILTINS[query]
        return {"name": title, "kind": "exe", "target": exe}, ranked
    return None, ranked


def launch_app(app):
    kind, target = app["kind"], app["target"]
    if kind == "appid":
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + target])
    elif kind in ("path", "exe"):
        os.startfile(target)
    elif kind == "mac":
        subprocess.Popen(["open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif kind == "desktop":
        tool = shutil.which("gtk-launch")
        if tool:
            subprocess.Popen([tool, target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        elif shutil.which("gio"):
            path = None
            for root in ("~/.local/share/applications", "/usr/share/applications"):
                p = os.path.join(os.path.expanduser(root), target + ".desktop")
                if os.path.exists(p):
                    path = p
                    break
            if not path:
                raise ToolError("I found the app but couldn't start it.")
            subprocess.Popen(["gio", "launch", path], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        else:
            raise ToolError("Neither gtk-launch nor gio is installed, so I can't start apps.")


def tool_open_app(args):
    name = get_text_arg(args, "name", "app", label="which app to open")
    app, ranked = find_app(name)
    if not app:
        close = [a["name"] for s, a in ranked[:3] if s >= 45]
        hint = f" Did you mean {', '.join(close)}?" if close else ""
        raise ToolError(f"I couldn't find an app called '{name}'.{hint}")
    message = f"Opening {app['name']}."
    if dry_run():
        how = ("shell:AppsFolder\\" + app["target"]) if app["kind"] == "appid" else app["target"]
        return f"[dry run] Would open {app['name']} ({how}). {message}"
    try:
        launch_app(app)
    except OSError as e:
        log("launch failed:", repr(e))
        raise ToolError(f"I found {app['name']} but Windows couldn't start it.")
    return message


# ---------------------------------------------------------------- websites

URL_RE = re.compile(r"^(?:https?://)?(?:localhost|(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}"
                    r"|\d{1,3}(?:\.\d{1,3}){3})(?::\d{1,5})?(?:[/?#]\S*)?$", re.IGNORECASE)


def tool_open_website(args):
    raw = get_text_arg(args, "url_or_name", "url", "name", "query", label="which website to open")
    low = raw.lower().strip()
    key = re.sub(r"^(the )?", "", low)
    key = re.sub(r"\s+(website|site|web site|homepage)$", "", key).strip()
    scheme = re.match(r"^([a-z][a-z0-9+.-]*):", low)
    if key in SITES:
        url = SITES[key]
        pretty = {"youtube": "YouTube", "github": "GitHub", "linkedin": "LinkedIn", "chatgpt": "ChatGPT",
                  "whatsapp": "WhatsApp", "whatsapp web": "WhatsApp Web", "x": "X"}
        message = f"Opening {pretty.get(key, key.title())}."
    elif scheme and scheme.group(1) not in ("http", "https") and not re.match(r"^[^/]+:\d", low):
        raise ToolError("I can only open web addresses that start with http or https.")
    elif " " not in raw and URL_RE.match(raw):
        local = re.match(r"^(localhost|\d{1,3}(\.\d{1,3}){3})([:/]|$)", low)
        url = raw if re.match(r"^https?://", low) else ("http://" if local else "https://") + raw
        parsed = urllib.parse.urlsplit(url)
        if not parsed.netloc:
            raise ToolError(f"'{raw}' doesn't look like a web address.")
        message = f"Opening {parsed.netloc}."
    else:
        template = os.environ.get("LAUNCHER_SEARCH_URL", "https://www.google.com/search?q={}")
        if "{}" not in template or not template.lower().startswith(("http://", "https://")):
            template = "https://www.google.com/search?q={}"
        url = template.replace("{}", urllib.parse.quote_plus(raw))
        message = f"Searching the web for {raw}."
    if dry_run():
        return f"[dry run] Would open {url} in the browser. {message}"
    try:
        open_target(url)
    except OSError as e:
        log("open url failed:", repr(e))
        raise ToolError("I couldn't open the browser.")
    return message


# ---------------------------------------------------------------- folders

def tool_open_folder(args):
    name = get_text_arg(args, "name", "folder", "path", label="which folder to open")
    key = folder_key(name)
    if key:
        path = known_folder(key)
        label = "your home folder" if key == "home" else f"your {key.title()} folder"
    else:
        path = os.path.abspath(os.path.expandvars(os.path.expanduser(name)))
        label = path
    if not os.path.exists(path):
        raise ToolError(f"I couldn't find the folder '{name}'. Try downloads, documents, desktop, "
                        "pictures, music, videos, or a full folder path.")
    select = None
    if os.path.isfile(path):
        select, path = path, os.path.dirname(path)
        label = f"the folder that has {os.path.basename(select)}"
    message = f"Opening {label}."
    if dry_run():
        return f"[dry run] Would open the folder {path}. {message}"
    try:
        if select and IS_WIN:
            subprocess.Popen(["explorer.exe", "/select," + select])
        else:
            open_target(path)
    except OSError as e:
        log("open folder failed:", repr(e))
        raise ToolError("I couldn't open that folder.")
    return message


# ---------------------------------------------------------------- files

def search_roots():
    roots, seen = [], set()
    for key in ("desktop", "documents", "downloads"):
        p = known_folder(key)
        if p and os.path.isdir(p) and os.path.normcase(p) not in seen:
            seen.add(os.path.normcase(p))
            roots.append(p)
    return roots


def query_tokens(query):
    toks = [t for t in re.split(r"[\s_\-.,()\[\]]+", query.lower()) if t]
    useful = [t for t in toks if t not in FILLER]
    return useful or toks


def score_file(q, tokens, name):
    low = name.lower()
    stem = os.path.splitext(low)[0]
    if stem == q or low == q:
        return 100
    if stem.startswith(q):
        return 90
    if q in low:
        return 80
    if all(t in low for t in tokens):
        return 70
    return 0


def search_files(query):
    q = query.lower().strip()
    tokens = query_tokens(q)
    q = " ".join(tokens) if tokens else q
    roots = search_roots()
    deadline = time.monotonic() + SEARCH_SECONDS
    seen = 0
    complete = True
    hits = []
    stack = list(reversed(roots))
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for entry in it:
                seen += 1
                if seen > SEARCH_MAX_ENTRIES or time.monotonic() > deadline:
                    complete = False
                    stack = []
                    break
                name = entry.name
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if name.startswith(".") or name.lower() in SKIP_DIRS:
                            continue
                        if hasattr(entry, "is_junction") and entry.is_junction():
                            continue
                        stack.append(entry.path)
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                s = score_file(q, tokens, name)
                if s:
                    try:
                        st = entry.stat()
                        size, mtime = st.st_size, st.st_mtime
                    except OSError:
                        size, mtime = 0, 0
                    hits.append((s, mtime, entry.path, size))
    hits.sort(key=lambda h: (-h[0], -h[1]))
    log(f"searched {seen} entries in {', '.join(roots)}; {len(hits)} hits; complete={complete}")
    return hits, complete, roots


def human_size(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n} {unit}" if unit == "bytes" else f"{n:.1f} {unit}".replace(".0 ", " ")
        n /= 1024
    return f"{n} bytes"


def describe(hit):
    _s, mtime, path, size = hit
    when = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d") if mtime else "unknown date"
    return f"{path} ({human_size(size)}, modified {when})"


def tool_find_file(args):
    query = get_text_arg(args, "query", "name", label="what file to look for")
    hits, complete, roots = search_files(query)
    where = ", ".join(os.path.basename(r) or r for r in roots) or "your folders"
    if not hits:
        extra = "" if complete else " (the search stopped early because there are a lot of files)"
        return f"I didn't find any file matching '{query}' in {where}{extra}."
    top = hits[:MAX_RESULTS]
    lines = [f"{i}. {describe(h)}" for i, h in enumerate(top, 1)]
    head = f"Found {len(hits)} file{'s' if len(hits) != 1 else ''} matching '{query}' in {where}"
    head += ":" if len(hits) <= MAX_RESULTS else f"; the top {MAX_RESULTS}:"
    tail = "" if complete else "\n(The search stopped early because there are a lot of files.)"
    return head + "\n" + "\n".join(lines) + tail


def open_one_file(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in BLOCKED_EXT:
        raise ToolError(f"For safety I don't open programs, scripts or shortcuts ({ext} files). "
                        "To start an app, ask me to open the app by name.")
    name = os.path.basename(path)
    message = f"Opening {name}."
    if dry_run():
        return f"[dry run] Would open the file {path}. {message}"
    try:
        open_target(path)
    except OSError as e:
        log("open file failed:", repr(e))
        raise ToolError(f"I couldn't open {name}; there may be no app installed for this kind of file.")
    return message


def tool_open_file(args):
    raw = get_text_arg(args, "file", "path", "query", "name", label="which file to open")
    path = os.path.expandvars(os.path.expanduser(raw))
    if os.path.isfile(path):
        return open_one_file(os.path.abspath(path))
    if os.path.isdir(path):
        return tool_open_folder({"name": path})
    if re.search(r"[\\/]|^[a-zA-Z]:", raw):
        raise ToolError(f"I couldn't find the file '{raw}'.")
    hits, complete, roots = search_files(raw)
    hits = [h for h in hits if os.path.splitext(h[2])[1].lower() not in BLOCKED_EXT]
    if not hits:
        where = ", ".join(os.path.basename(r) or r for r in roots) or "your folders"
        raise ToolError(f"I didn't find a file matching '{raw}' in {where}.")
    best = hits[0]
    ties = [h for h in hits if h[0] == best[0]]
    if len(ties) == 1 or best[0] >= 100 and len({os.path.basename(h[2]).lower() for h in ties}) == 1:
        return open_one_file(best[2])
    lines = [f"{i}. {describe(h)}" for i, h in enumerate(ties[:MAX_RESULTS], 1)]
    return (f"I found {len(ties)} files that match '{raw}'. Which one should I open?\n"
            + "\n".join(lines))


# ---------------------------------------------------------------- dispatch

TOOLS = {
    "open_app": tool_open_app,
    "open_website": tool_open_website,
    "open_folder": tool_open_folder,
    "find_file": tool_find_file,
    "open_file": tool_open_file,
}


def do_tool(tool, args):
    fn = TOOLS.get(tool)
    if not fn:
        raise ToolError(f"Unknown tool '{tool}'. Available: {', '.join(TOOLS)}.")
    return fn(args)


def read_request_line():
    data = sys.stdin.buffer.readline()
    return data.decode("utf-8-sig", errors="replace")


def main():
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
