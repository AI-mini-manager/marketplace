#!/usr/bin/env python3
"""notes plugin: notes and to-do lists kept as plain markdown files.

Protocol: read one JSON line {"id", "tool", "args"} from stdin, print one JSON
line {"id", "ok": true, "output": ...} or {"id", "ok": false, "error": ...}.
Logs go to stderr. Standard library only.

Layout (default folder: Documents\\Assistant Notes, or NOTES_DIR, or
"notes_dir" in settings.json next to this file):
  <folder>/<Note title>.md        one file per note, starting with "# Title"
  <folder>/To-dos/<list>.md       one file per to-do list, "- [ ] item" / "- [x] item"
"""

import difflib
import json
import os
import re
import sys
from datetime import datetime

PLUGIN_DIR = os.environ.get("ASSISTANT_PLUGIN_DIR") or os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(PLUGIN_DIR, "settings.json")
TODO_SUBDIR = "To-dos"
DEFAULT_LIST = "todo"
MAX_OUTPUT = 3500
TOOLS = ("add_note", "find_notes", "read_note", "add_todo", "list_todos", "complete_todo", "delete_todo")
CHECKBOX_RE = re.compile(r"^(\s*[-*+]\s+\[)([ xX])(\]\s?)(.*)$")


class ToolError(Exception):
    pass


def log(*parts):
    print("[notes]", *parts, file=sys.stderr)


# ---------------------------------------------------------------- folders and files

def documents_folder():
    if sys.platform == "win32":
        try:  # the real Documents folder, also when it is moved to OneDrive
            import ctypes
            from ctypes import wintypes
            buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
                return buf.value
        except Exception as e:
            log("SHGetFolderPathW failed:", e)
        return os.path.join(os.environ.get("USERPROFILE") or os.path.expanduser("~"), "Documents")
    return os.path.join(os.path.expanduser("~"), "Documents")


def notes_dir():
    path = os.environ.get("NOTES_DIR", "").strip()
    if not path:
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                path = str(json.load(f).get("notes_dir") or "").strip()
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as e:
            log("settings.json unreadable:", e)
    if not path:
        path = os.path.join(documents_folder(), "Assistant Notes")
    path = os.path.abspath(os.path.expandvars(os.path.expanduser(path)))
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        raise ToolError(f"I can't use the notes folder {path}: {e.strerror or e}.")
    return path


def todo_dir():
    path = os.path.join(notes_dir(), TODO_SUBDIR)
    os.makedirs(path, exist_ok=True)
    return path


def read_file(path):
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        return f.read()


def write_file(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}


def safe_filename(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name)
    name = re.sub(r"\s+", " ", name).strip().strip(".").strip()
    name = name[:80].rstrip(". ")
    if not name or name.lower() in RESERVED:
        name = "Note " + datetime.now().strftime("%Y-%m-%d %H%M")
    return name


def as_text(value, name):
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ToolError(f"'{name}' must be text.")
    return str(value).strip()


def as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "y")
    return False


def clip(text, limit=MAX_OUTPUT):
    return text if len(text) <= limit else text[:limit].rstrip() + "\n... (cut short)"


# ---------------------------------------------------------------- notes

def note_files():
    d = notes_dir()
    files = []
    for name in os.listdir(d):
        p = os.path.join(d, name)
        if name.lower().endswith(".md") and os.path.isfile(p):
            files.append(p)
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return files


def note_title(path, text=None):
    if text is None:
        try:
            text = read_file(path)
        except OSError:
            text = ""
    for line in text.splitlines():
        if line.strip():
            if line.startswith("# "):
                return line[2:].strip()
            break
    return os.path.splitext(os.path.basename(path))[0]


def note_body(text):
    lines = text.splitlines()
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i < len(lines) and lines[i].startswith("# "):
        i += 1
    return "\n".join(lines[i:]).strip()


def title_from_text(text):
    first = text.strip().splitlines()[0]
    words = re.sub(r"[#*_`>\[\]]", "", first).split()
    title = " ".join(words[:7])
    if len(words) > 7:
        title += "..."
    return title.rstrip(".,;:!?") or "Note"


def find_note(title):
    """Return (path, None) for the best match, or (None, [candidates])."""
    files = note_files()
    if not files:
        return None, []
    t = title.lower().strip()
    titled = [(p, note_title(p)) for p in files]
    for p, name in titled:
        if name.lower() == t or os.path.splitext(os.path.basename(p))[0].lower() == t:
            return p, None
    partial = [(p, name) for p, name in titled if t in name.lower()]
    if len(partial) == 1:
        return partial[0][0], None
    if len(partial) > 1:
        return None, [name for _, name in partial]
    names = [name for _, name in titled]
    close = difflib.get_close_matches(title, names, n=3, cutoff=0.6)
    if len(close) == 1:
        return dict((name, p) for p, name in titled)[close[0]], None
    return None, close


def tool_add_note(args):
    text = as_text(args.get("text"), "text")
    if not text:
        raise ToolError("What should the note say? 'text' is missing.")
    title = as_text(args.get("title"), "title")
    d = notes_dir()
    if title:
        existing, _ = find_note(title)
        if existing and note_title(existing).lower() == title.lower():
            old = read_file(existing).rstrip("\n")
            write_file(existing, old + "\n\n" + text + "\n")
            return f"Added to your note \"{note_title(existing)}\"."
    else:
        title = title_from_text(text)
    base = safe_filename(title)
    path = os.path.join(d, base + ".md")
    n = 2
    while os.path.exists(path):
        path = os.path.join(d, f"{base} ({n}).md")
        n += 1
    shown = title if n == 2 else f"{title} ({n - 1})"
    write_file(path, f"# {shown}\n\n{text}\n")
    return f"Saved a new note \"{shown}\"."


def snippet(text, words, width=90):
    flat = re.sub(r"\s+", " ", text).strip()
    low = flat.lower()
    pos = min((low.find(w) for w in words if low.find(w) >= 0), default=0)
    start = max(0, pos - width // 3)
    if start > 0 and " " in flat[start:pos]:
        start = flat.index(" ", start) + 1  # don't start in the middle of a word
    piece = flat[start:start + width]
    return ("..." if start > 0 else "") + piece + ("..." if start + width < len(flat) else "")


def tool_find_notes(args):
    query = as_text(args.get("query"), "query")
    words = [w for w in re.split(r"\s+", query.lower()) if w]
    files = note_files()
    if not words:
        if not files:
            return f"You have no notes yet. They will be saved in {notes_dir()}."
        names = [note_title(p) for p in files[:20]]
        more = f" (showing the 20 newest of {len(files)})" if len(files) > 20 else ""
        return f"Your notes{more}: " + "; ".join(names) + "."
    results = []
    for p in files:
        text = read_file(p)
        title = note_title(p, text)
        body = note_body(text)
        hay_title, hay_body = title.lower(), body.lower()
        if all(w in hay_title or w in hay_body for w in words):
            score = sum(2 for w in words if w in hay_title) + sum(1 for w in words if w in hay_body)
            results.append((score, f"Note \"{title}\": {snippet(body, words)}"))
    tdir = os.path.join(notes_dir(), TODO_SUBDIR)
    if os.path.isdir(tdir):
        for name in sorted(os.listdir(tdir)):
            if not name.lower().endswith(".md"):
                continue
            lst = os.path.splitext(name)[0]
            for _, done, item in parse_todos(read_file(os.path.join(tdir, name)))[1]:
                if all(w in item.lower() for w in words):
                    state = "done" if done else "open"
                    results.append((1, f"To-do in {lst} list ({state}): {item}"))
    if not results:
        return f"I found nothing about \"{query}\" in your notes or to-do lists."
    results.sort(key=lambda r: -r[0])
    lines = [r[1] for r in results[:8]]
    extra = f"\n(and {len(results) - 8} more)" if len(results) > 8 else ""
    return clip(f"Found {len(results)} match{'es' if len(results) != 1 else ''} for \"{query}\":\n"
                + "\n".join(lines) + extra)


def tool_read_note(args):
    title = as_text(args.get("title"), "title")
    if not title:
        raise ToolError("Which note? 'title' is missing.")
    path, candidates = find_note(title)
    if path is None:
        if candidates:
            raise ToolError(f"Which note do you mean: " + "; ".join(f"\"{c}\"" for c in candidates[:8]) + "?")
        raise ToolError(f"There's no note called \"{title}\". Try find_notes to search.")
    text = read_file(path)
    body = note_body(text) or "(empty)"
    return clip(f"Note \"{note_title(path, text)}\":\n{body}")


# ---------------------------------------------------------------- to-do lists

def list_name(value):
    name = as_text(value, "list").lower()
    name = re.sub(r"^(my|the)\s+", "", name)
    name = re.sub(r"\s+list$", "", name).strip()
    if name in ("", "to-do", "to do", "todos", "to-dos", "to dos", "todo's", "tasks", "task", "default"):
        name = DEFAULT_LIST
    return name


def list_path(name):
    return os.path.join(todo_dir(), safe_filename(name) + ".md")


def existing_lists():
    d = os.path.join(notes_dir(), TODO_SUBDIR)
    if not os.path.isdir(d):
        return []
    return sorted(os.path.splitext(n)[0] for n in os.listdir(d) if n.lower().endswith(".md"))


def parse_todos(text):
    """Return (lines, items) where items is [(line_index, done, text)]."""
    lines = text.splitlines()
    items = []
    for i, line in enumerate(lines):
        m = CHECKBOX_RE.match(line)
        if m:
            items.append((i, m.group(2).lower() == "x", m.group(4).strip()))
    return lines, items


def load_list(name):
    path = list_path(name)
    if not os.path.exists(path):
        return path, [f"# {name[:1].upper() + name[1:]}", ""], []
    lines, items = parse_todos(read_file(path))
    return path, lines, items


def save_list(path, lines):
    write_file(path, "\n".join(lines).rstrip("\n") + "\n")


def tool_add_todo(args):
    text = as_text(args.get("text"), "text")
    if not text:
        raise ToolError("What should I add? 'text' is missing.")
    name = list_name(args.get("list"))
    new = [re.sub(r"^\s*([-*+]\s+(\[[ xX]\]\s*)?)", "", t).strip() for t in text.splitlines()]
    new = [t for t in new if t]
    path, lines, items = load_list(name)
    open_items = {t.lower() for _, done, t in items if not done}
    added, skipped = [], []
    for t in new:
        if t.lower() in open_items:
            skipped.append(t)
            continue
        lines.append(f"- [ ] {t}")
        open_items.add(t.lower())
        added.append(t)
    if added:
        save_list(path, lines)
    count = len([1 for _, done, _ in items if not done]) + len(added)
    if not added:
        return f"\"{skipped[0]}\" is already on your {name} list."
    what = f"\"{added[0]}\"" if len(added) == 1 else f"{len(added)} items"
    tail = f" ({count} open item{'s' if count != 1 else ''})"
    return f"Added {what} to your {name} list{tail}."


def format_list(name, items, include_done):
    open_items = [t for _, done, t in items if not done]
    done_items = [t for _, done, t in items if done]
    if not open_items and not (include_done and done_items):
        msg = f"Your {name} list is empty."
        if done_items:
            msg = f"Everything on your {name} list is done ({len(done_items)} item{'s' if len(done_items) != 1 else ''})."
        return msg
    out = [f"Your {name} list:"] if open_items else [f"Nothing left to do on your {name} list."]
    out += [f"{i}. {t}" for i, t in enumerate(open_items, 1)]
    if include_done and done_items:
        out.append("Done: " + "; ".join(done_items))
    return "\n".join(out)


def tool_list_todos(args):
    raw = as_text(args.get("list"), "list").lower()
    include_done = as_bool(args.get("include_done", False))
    lists = existing_lists()
    if raw in ("all", "every", "all lists", "everything"):
        if not lists:
            return "You have no to-do lists yet."
        parts = [format_list(n, load_list(n)[2], include_done) for n in lists]
        return clip("\n\n".join(parts))
    name = list_name(raw)
    if not os.path.exists(list_path(name)):
        others = [n for n in lists if n != name]
        msg = f"You don't have a {name} list yet."
        if others:
            msg += " Your lists: " + ", ".join(others) + "."
        return msg
    return clip(format_list(name, load_list(name)[2], include_done))


def pick_item(args, want_open_only):
    """Find the item named by args['item'] (number or words). Returns (path, lines, item, name)."""
    raw_item = args.get("item")
    if isinstance(raw_item, float) and raw_item.is_integer():
        raw_item = int(raw_item)
    item = as_text(raw_item, "item")
    if not item:
        raise ToolError("Which item? Give its number from the list or some words from it.")
    given_list = args.get("list") not in (None, "")
    name = list_name(args.get("list"))
    num = item.lstrip("#").rstrip(".")
    if num.isdigit():
        path, lines, items = load_list(name)
        open_items = [x for x in items if not x[1]]
        n = int(num)
        if not open_items:
            raise ToolError(f"Your {name} list has no open items.")
        if not 1 <= n <= len(open_items):
            raise ToolError(f"Your {name} list has {len(open_items)} open item"
                            f"{'s' if len(open_items) != 1 else ''}, so there's no number {n}.")
        return path, lines, open_items[n - 1], name

    def matches(items):
        t = item.lower()
        pool = [x for x in items if not x[1]] if want_open_only else sorted(items, key=lambda x: x[1])
        exact = [x for x in pool if x[2].lower() == t]
        if exact:
            return exact[:1]
        return [x for x in pool if t in x[2].lower()]

    search = [name] if given_list else [name] + [n for n in existing_lists() if n != name]
    for lst in search:
        if not os.path.exists(list_path(lst)):
            continue
        path, lines, items = load_list(lst)
        found = matches(items)
        if len(found) > 1:
            raise ToolError(f"More than one item on your {lst} list matches \"{item}\": "
                            + "; ".join(x[2] for x in found[:8]) + ". Which one?")
        if found:
            return path, lines, found[0], lst
    where = f"your {name} list" if given_list or len(search) == 1 else "any of your lists"
    state = "open item" if want_open_only else "item"
    raise ToolError(f"I couldn't find an {state} matching \"{item}\" on {where}.")


def tool_complete_todo(args):
    path, lines, (idx, done, text), name = pick_item(args, want_open_only=True)
    m = CHECKBOX_RE.match(lines[idx])
    lines[idx] = f"{m.group(1)}x{m.group(3)}{m.group(4)}"
    save_list(path, lines)
    left = len([1 for _, d, _ in parse_todos("\n".join(lines))[1] if not d])
    tail = f"{left} left on your {name} list." if left else f"Your {name} list is all done!"
    return f"Marked \"{text}\" as done. {tail}"


def tool_delete_todo(args):
    path, lines, (idx, done, text), name = pick_item(args, want_open_only=False)
    del lines[idx]
    save_list(path, lines)
    return f"Removed \"{text}\" from your {name} list."


def do_tool(tool, args):
    handlers = {
        "add_note": tool_add_note, "find_notes": tool_find_notes, "read_note": tool_read_note,
        "add_todo": tool_add_todo, "list_todos": tool_list_todos,
        "complete_todo": tool_complete_todo, "delete_todo": tool_delete_todo,
    }
    if tool not in handlers:
        raise ToolError(f"Unknown tool '{tool}'. Available: {', '.join(TOOLS)}.")
    return handlers[tool](args)


def read_request_line():
    # Read bytes and decode as UTF-8 ourselves: on Windows sys.stdin uses the
    # ANSI code page, which mangles non-English text.
    raw = sys.stdin.buffer.readline()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode(sys.stdin.encoding or "utf-8", errors="replace")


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
    except OSError as e:
        log("file error:", repr(e))
        reply = {"id": req_id, "ok": False, "error": f"I couldn't read or write a notes file: {e.strerror or e}."}
    except Exception as e:  # never die without a reply
        log("unexpected error:", repr(e))
        reply = {"id": req_id, "ok": False, "error": f"Unexpected error: {e}"}
    # ensure_ascii keeps the line valid whatever the console code page is.
    sys.stdout.write(json.dumps(reply, ensure_ascii=True) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
