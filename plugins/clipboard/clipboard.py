#!/usr/bin/env python3
"""clipboard plugin: read the text the user copied, or copy text for them.

Protocol: read one JSON line {"id", "tool", "args"} from stdin, print one JSON
line {"id", "ok": true, "output": ...} or {"id", "ok": false, "error": ...}.
Logs go to stderr. Standard library only.

Windows: user32/kernel32 through ctypes (OpenClipboard, GetClipboardData
CF_UNICODETEXT, SetClipboardData). macOS: pbpaste/pbcopy. Linux: wl-paste/
wl-copy on Wayland, otherwise xclip or xsel.

The assistant's own model does any summarizing or translating; this plugin
only moves text in and out of the clipboard.

CLIPBOARD_DRY_RUN=1 makes set_clipboard report what it would copy instead of
replacing the clipboard. get_clipboard only reads, so it always runs.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

MAX_READ_CHARS = 3500     # what get_clipboard returns to the model
MAX_WRITE_CHARS = 200000  # what set_clipboard accepts

CF_BITMAP, CF_DIB, CF_HDROP, CF_UNICODETEXT, CF_DIBV5 = 2, 8, 15, 13, 17


class ToolError(Exception):
    pass


def log(*parts):
    print("[clipboard]", *parts, file=sys.stderr)


def dry_run():
    return os.environ.get("CLIPBOARD_DRY_RUN", "").strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------- Windows

def _win_api():
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32")
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CountClipboardFormats.restype = ctypes.c_int
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    shell32.DragQueryFileW.restype = wintypes.UINT
    return ctypes, user32, kernel32, shell32


class _WinClipboard:
    """Context manager that opens the clipboard, retrying while another app holds it."""

    def __init__(self, user32):
        self.user32 = user32

    def __enter__(self):
        for _ in range(20):
            if self.user32.OpenClipboard(None):
                return self
            time.sleep(0.05)
        raise ToolError("Another app is using the clipboard right now. Please try again.")

    def __exit__(self, *exc):
        self.user32.CloseClipboard()


def win_get():
    """Return ("text", str) | ("image", None) | ("files", [names]) | ("empty", None) | ("other", None)."""
    ctypes, user32, kernel32, shell32 = _win_api()
    with _WinClipboard(user32):
        if user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            h = user32.GetClipboardData(CF_UNICODETEXT)
            if not h:
                raise ToolError("Couldn't read the clipboard.")
            ptr = kernel32.GlobalLock(h)
            if not ptr:
                raise ToolError("Couldn't read the clipboard.")
            try:
                size = kernel32.GlobalSize(h)
                text = ctypes.wstring_at(ptr, size // 2) if size else ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(h)
            return "text", text.split("\x00", 1)[0]
        if user32.IsClipboardFormatAvailable(CF_HDROP):
            h = user32.GetClipboardData(CF_HDROP)
            names = []
            if h:
                count = shell32.DragQueryFileW(h, 0xFFFFFFFF, None, 0)
                for i in range(min(count, 50)):
                    n = shell32.DragQueryFileW(h, i, None, 0)
                    buf = ctypes.create_unicode_buffer(n + 1)
                    shell32.DragQueryFileW(h, i, buf, n + 1)
                    names.append(buf.value)
            return "files", names
        png = user32.RegisterClipboardFormatW("PNG")
        for fmt in (CF_BITMAP, CF_DIB, CF_DIBV5, png):
            if fmt and user32.IsClipboardFormatAvailable(fmt):
                return "image", None
        if user32.CountClipboardFormats() == 0:
            return "empty", None
        return "other", None


def win_set(text):
    ctypes, user32, kernel32, _shell32 = _win_api()
    text = re.sub(r"(?<!\r)\n", "\r\n", text)  # Windows apps expect CRLF line ends
    data = text.encode("utf-16-le") + b"\x00\x00"
    GMEM_MOVEABLE = 0x0002
    with _WinClipboard(user32):
        if not user32.EmptyClipboard():
            raise ToolError("Couldn't clear the clipboard.")
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            raise ToolError("Not enough memory to copy that text.")
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            kernel32.GlobalFree(h)
            raise ToolError("Couldn't copy to the clipboard.")
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(h)
        if not user32.SetClipboardData(CF_UNICODETEXT, h):
            kernel32.GlobalFree(h)  # ownership passes to Windows only on success
            raise ToolError("Couldn't copy to the clipboard.")


# ---------------------------------------------------------------- macOS / Linux

def run(cmd, input_text=None, timeout=5):
    log("run:", " ".join(cmd))
    env = dict(os.environ)
    env.setdefault("LANG", "en_US.UTF-8")
    try:
        r = subprocess.run(cmd, input=None if input_text is None else input_text.encode("utf-8"),
                           capture_output=True, timeout=timeout, env=env)
    except FileNotFoundError:
        raise ToolError(f"'{cmd[0]}' is not installed.")
    except subprocess.TimeoutExpired:
        raise ToolError(f"'{cmd[0]}' did not respond in time.")
    return r.returncode, r.stdout.decode("utf-8", errors="replace"), r.stderr.decode("utf-8", errors="replace")


def unix_tools():
    """Return (read_cmd, write_cmd, list_types_cmd or None)."""
    if IS_MAC:
        return ["pbpaste"], ["pbcopy"], None
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste") and shutil.which("wl-copy"):
        return ["wl-paste", "--no-newline"], ["wl-copy"], ["wl-paste", "--list-types"]
    if shutil.which("xclip"):
        return (["xclip", "-selection", "clipboard", "-o"], ["xclip", "-selection", "clipboard", "-i"],
                ["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"])
    if shutil.which("xsel"):
        return ["xsel", "--clipboard", "--output"], ["xsel", "--clipboard", "--input"], None
    raise ToolError("No clipboard tool found. Install wl-clipboard (Wayland) or xclip (X11).")


def unix_get():
    read_cmd, _w, types_cmd = unix_tools()
    code, out, err = run(read_cmd)
    if code == 0 and out:
        return "text", out
    if types_cmd:
        tcode, types, _e = run(types_cmd)
        if tcode == 0 and re.search(r"^image/", types, re.MULTILINE):
            return "image", None
    if code != 0 and err.strip() and "nothing is copied" not in err.lower() and "no selection" not in err.lower():
        log("read failed:", err.strip()[:300])
    return "empty", None


def unix_set(text):
    _r, write_cmd, _t = unix_tools()
    if write_cmd[0] in ("xclip", "wl-copy", "xsel"):
        # These keep running to serve the clipboard, so don't wait for them to exit.
        log("run:", " ".join(write_cmd))
        try:
            p = subprocess.Popen(write_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
            p.stdin.write(text.encode("utf-8"))
            p.stdin.close()
        except OSError as e:
            raise ToolError(f"Couldn't copy to the clipboard ({e}).")
        return
    code, _out, err = run(write_cmd, input_text=text)
    if code != 0:
        raise ToolError(err.strip() or "Couldn't copy to the clipboard.")


# ---------------------------------------------------------------- tools

def tool_get_clipboard(args):
    kind, value = win_get() if IS_WIN else unix_get()
    if kind == "image":
        return "The clipboard holds a picture, not text, so there's nothing for me to read."
    if kind == "files":
        if not value:
            return "The clipboard holds copied files, not text."
        names = [os.path.basename(v.rstrip("\\/")) or v for v in value]
        shown = ", ".join(names[:10]) + (f" and {len(names) - 10} more" if len(names) > 10 else "")
        return (f"The clipboard holds {len(names)} copied file{'s' if len(names) != 1 else ''} "
                f"({shown}), not text.")
    if kind == "other":
        return "The clipboard holds something that isn't text, so there's nothing for me to read."
    text = (value or "").replace("\r\n", "\n").replace("\r", "\n")
    if kind == "empty" or not text.strip():
        return "The clipboard is empty."
    text = text.strip("\n")
    total = len(text)
    if total > MAX_READ_CHARS:
        cut = text[:MAX_READ_CHARS]
        space = cut.rfind(" ", MAX_READ_CHARS - 200)
        if space > 0:
            cut = cut[:space]
        return (f"The clipboard has {total:,} characters of text; here are the first {len(cut):,} "
                f"(the rest was cut):\n{cut}")
    return f"The clipboard has {total:,} characters of text:\n{text}"


def tool_set_clipboard(args):
    text = args.get("text")
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        text = str(text)
    if not isinstance(text, str):
        raise ToolError("Please give the 'text' to copy.")
    if not text.strip():
        raise ToolError("There's no text to copy.")
    if len(text) > MAX_WRITE_CHARS:
        raise ToolError(f"That text is too long to copy ({len(text):,} characters; the limit is {MAX_WRITE_CHARS:,}).")
    n = len(text)
    message = f"Copied {n:,} character{'s' if n != 1 else ''} to the clipboard. You can paste it with Ctrl+V."
    if not IS_WIN:
        message = message.replace("Ctrl+V", "Cmd+V" if IS_MAC else "Ctrl+V")
    if dry_run():
        preview = text if len(text) <= 60 else text[:57] + "..."
        return f"[dry run] Would copy {preview!r} to the clipboard. {message}"
    if IS_WIN:
        win_set(text)
    else:
        unix_set(text)
    return message


TOOLS = {"get_clipboard": tool_get_clipboard, "set_clipboard": tool_set_clipboard}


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
