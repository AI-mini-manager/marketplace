"""Screenshot & Ask plugin for the assistant. Python standard library only.

Takes a screenshot of the primary screen and asks a vision model about it,
or saves the screenshot as a PNG file.

Tool calls: one JSON line on stdin -> one JSON line on stdout.
  {"id": 1, "tool": "look_at_screen", "args": {"question": "What does this error say?"}}

Commands (run in this folder):
  python screenshot.py status    show which model will be used and test a capture
  python screenshot.py capture   save a screenshot and print its path

Model: by default the assistant's own model from config.toml ([model]),
overridable in settings.json next to this file:
  {"provider": "openai_compat", "base_url": "http://localhost:11434/v1", "model": "qwen2.5vl:3b"}
"""
import base64
import datetime as dt
import json
import operator
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(HERE, "settings.json")
DEFAULT_MAX_WIDTH = 1280
HTTP_TIMEOUT = 80  # the plugin's timeout_secs is 90
MAX_OUTPUT = 3500
MAX_TOKENS = 500
ANTHROPIC_VERSION = "2023-06-01"
OLLAMA_DEFAULT = "http://localhost:11434/v1"
ANTHROPIC_DEFAULT = "https://api.anthropic.com"
SYSTEM_PROMPT = ("You are looking at a screenshot of the user's computer screen. Answer the user's question "
                 "about it briefly and directly, in plain sentences that can be read aloud. Quote short "
                 "on-screen text exactly when it matters. If the answer isn't visible on the screen, say so.")

VISION_HINT = ("set a vision model in the screenshot plugin's settings.json, e.g. run `ollama pull qwen2.5vl:3b` "
               "and put {\"model\": \"qwen2.5vl:3b\"} in settings.json (see the README)")


class PluginError(Exception):
    pass


def log(*a):
    print(*a, file=sys.stderr)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def settings():
    return read_json(SETTINGS_FILE)


# ---------- PNG encode / decode ----------

def png_chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def encode_png(width, height, rows, level=6):
    """rows: iterable of RGB row bytes (width * 3 each)."""
    comp = zlib.compressobj(level)
    parts = []
    for row in rows:
        parts.append(comp.compress(b"\x00" + row))  # filter type 0 (None)
    parts.append(comp.flush())
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit RGB
    return b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr) + png_chunk(b"IDAT", b"".join(parts)) + png_chunk(b"IEND", b"")


def png_size(data):
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise PluginError("The screenshot is not a valid PNG image.")
    return struct.unpack(">II", data[16:24])


def decode_png(data):
    """Decode an 8-bit RGB/RGBA non-interlaced PNG -> (w, h, bytes_per_pixel, rows)."""
    w, h = png_size(data)
    pos, idat, info = 8, [], None
    while pos < len(data):
        n = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            info = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
        pos += 12 + n
    depth, ctype, interlace = info[2], info[3], info[6]
    if depth != 8 or ctype not in (2, 6) or interlace:
        raise PluginError("Unsupported PNG format from the screenshot tool.")
    bpp = 3 if ctype == 2 else 4
    raw = zlib.decompress(b"".join(idat))
    stride = w * bpp
    rows, prev = [], bytearray(stride)
    for y in range(h):
        f = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if f == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif f == 2:
            line = bytearray((a + b) & 0xFF for a, b in zip(line, prev))
        elif f == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif f == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 0xFF
        rows.append(bytes(line))
        prev = line
    return w, h, bpp, rows


def avg_bytes(a, b, mask):
    """Byte-wise average of two equal-length byte strings, done on big integers (fast, no carries)."""
    ia, ib = int.from_bytes(a, "little"), int.from_bytes(b, "little")
    return ((ia & ib) + (((ia ^ ib) & mask) >> 1)).to_bytes(len(a), "little")


def scaled_rgb_rows(get_row, w, h, bpp, order, out_w):
    """Resize to out_w wide and convert pixels to RGB.

    Each output pixel averages 2x2 samples spread over the source area it
    covers (a cheap box filter that keeps small text readable).
    get_row(y) -> source row bytes; order = byte offsets of R, G, B within a pixel."""
    out_w = max(1, min(out_w, w))
    out_h = max(1, round(h * out_w / w))
    r, g, b = order
    if out_w == w:
        def conv(row):
            out = bytearray(w * 3)
            out[0::3] = row[r::bpp]
            out[1::3] = row[g::bpp]
            out[2::3] = row[b::bpp]
            return bytes(out)
        return out_w, out_h, (conv(get_row(y)) for y in range(h))
    sx, sy = w / out_w, h / out_h

    def picker(frac):
        idx = []
        for x in range(out_w):
            s = min(w - 1, int((x + frac) * sx)) * bpp
            idx += (s + r, s + g, s + b)
        return operator.itemgetter(*idx)
    pick_a, pick_b = picker(0.25), picker(0.75)
    mask = int.from_bytes(b"\xfe" * (out_w * 3), "little")

    def rows():
        for y in range(out_h):
            ya = min(h - 1, int((y + 0.25) * sy))
            yb = min(h - 1, int((y + 0.75) * sy))
            ra, rb = get_row(ya), get_row(yb)
            top = avg_bytes(bytes(pick_a(ra)), bytes(pick_b(ra)), mask)
            bottom = top if yb == ya else avg_bytes(bytes(pick_a(rb)), bytes(pick_b(rb)), mask)
            yield avg_bytes(top, bottom, mask)
    return out_w, out_h, rows()


# ---------- screen capture ----------

def capture_windows():
    """Primary screen as (width, height, BGRA bytes, top-down) using GDI BitBlt."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    # Physical pixels, not DPI-scaled ones.
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if not user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            raise AttributeError
    except AttributeError:
        try:
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            user32.SetProcessDPIAware()

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    gdi32.BitBlt.restype = wintypes.BOOL
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                ctypes.POINTER(BITMAPINFO), wintypes.UINT]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]

    w, h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)  # SM_CXSCREEN, SM_CYSCREEN
    if w <= 0 or h <= 0:
        raise PluginError("I couldn't find a screen to capture.")
    screen = user32.GetDC(None)
    if not screen:
        raise PluginError("I couldn't access the screen (no desktop session?).")
    mem = bmp = None
    try:
        mem = gdi32.CreateCompatibleDC(screen)
        bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
        if not mem or not bmp:
            raise PluginError("I couldn't capture the screen (out of graphics memory).")
        old = gdi32.SelectObject(mem, bmp)
        ok = gdi32.BitBlt(mem, 0, 0, w, h, screen, 0, 0, 0x00CC0020 | 0x40000000)  # SRCCOPY | CAPTUREBLT
        gdi32.SelectObject(mem, old)
        if not ok:
            raise PluginError("I couldn't capture the screen. It may be locked.")
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down rows
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        buf = ctypes.create_string_buffer(w * h * 4)
        if gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bmi), 0) != h:
            raise PluginError("I couldn't read the captured screen image.")
        data = buf.raw
    finally:
        if bmp:
            gdi32.DeleteObject(bmp)
        if mem:
            gdi32.DeleteDC(mem)
        user32.ReleaseDC(None, screen)
    if not data.strip(b"\x00"):
        raise PluginError("The screenshot came out black. The screen may be locked or showing protected content.")
    return w, h, data


def run_quiet(cmd, timeout=20):
    try:
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=timeout).returncode == 0
    except (OSError, subprocess.SubprocessError) as e:
        log("capture command failed:", cmd[0], e)
        return False


def capture_png_file_unix(path):
    if sys.platform == "darwin":
        if run_quiet(["screencapture", "-x", "-m", "-t", "png", path]) and os.path.getsize(path) > 0:
            return
        raise PluginError("I couldn't take a screenshot. On macOS, allow Screen Recording for the app running the "
                          "assistant (System Settings > Privacy & Security > Screen & System Audio Recording).")
    candidates = []
    if os.environ.get("WAYLAND_DISPLAY"):
        candidates.append(["grim", path])
    candidates += [
        ["gnome-screenshot", "-f", path],
        ["spectacle", "-b", "-n", "-f", "-o", path],
        ["scrot", "-o", path],
        ["import", "-window", "root", path],
        ["grim", path],
    ]
    for cmd in candidates:
        if shutil.which(cmd[0]) and run_quiet(cmd) and os.path.exists(path) and os.path.getsize(path) > 0:
            return
    raise PluginError("I couldn't take a screenshot. Install one of: grim (Wayland), gnome-screenshot, "
                      "spectacle or scrot.")


def capture(max_width=None):
    """Capture the primary screen -> (png_bytes, width, height). max_width=None keeps full size."""
    if os.name == "nt":
        w, h, bgra = capture_windows()
        out_w, out_h, rows = scaled_rgb_rows(lambda y: bgra[y * w * 4:(y + 1) * w * 4], w, h, 4, (2, 1, 0),
                                             max_width or w)
        return encode_png(out_w, out_h, rows), out_w, out_h
    tmpdir = tempfile.mkdtemp(prefix="assistant-shot-")
    try:
        path = os.path.join(tmpdir, "screen.png")
        capture_png_file_unix(path)
        with open(path, "rb") as f:
            data = f.read()
        w, h = png_size(data)
        if not max_width or w <= max_width:
            return data, w, h
        if sys.platform == "darwin":
            small = os.path.join(tmpdir, "small.png")
            if run_quiet(["sips", "--resampleWidth", str(max_width), path, "--out", small]):
                with open(small, "rb") as f:
                    data = f.read()
                w2, h2 = png_size(data)
                return data, w2, h2
        try:
            w, h, bpp, src = decode_png(data)
        except PluginError as e:
            log("can't shrink the screenshot, sending full size:", e)
            return data, w, h
        out_w, out_h, rows = scaled_rgb_rows(lambda y: src[y], w, h, bpp, (0, 1, 2), max_width)
        return encode_png(out_w, out_h, rows), out_w, out_h
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------- where screenshots are saved ----------

def pictures_dir():
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]
            # FOLDERID_Pictures {33E28130-4E1E-4676-835A-98395C3BC3BB}
            fid = GUID(0x33E28130, 0x4E1E, 0x4676, (ctypes.c_ubyte * 8)(0x83, 0x5A, 0x98, 0x39, 0x5C, 0x3B, 0xC3, 0xBB))
            p = ctypes.c_wchar_p()
            shell32 = ctypes.WinDLL("shell32")
            shell32.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
                                                     ctypes.POINTER(ctypes.c_wchar_p)]
            if shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(p)) == 0 and p.value:
                path = p.value
                ctypes.WinDLL("ole32").CoTaskMemFree(p)
                return path
        except (OSError, AttributeError) as e:
            log("known folder lookup failed:", e)
    elif sys.platform != "darwin" and shutil.which("xdg-user-dir"):
        try:
            out = subprocess.run(["xdg-user-dir", "PICTURES"], capture_output=True, text=True, timeout=5).stdout.strip()
            if out and os.path.isdir(out):
                return out
        except (OSError, subprocess.SubprocessError):
            pass
    return os.path.join(os.path.expanduser("~"), "Pictures")


def save_folder():
    custom = str(settings().get("save_folder") or "").strip()
    folder = os.path.expandvars(os.path.expanduser(custom)) if custom else os.path.join(pictures_dir(), "Screenshots")
    return os.path.normpath(folder)


def tool_save_screenshot(args):
    png, w, h = capture(None)
    folder = save_folder()
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as e:
        raise PluginError(f"I couldn't create the folder {folder} ({e.strerror}).")
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H%M%S")
    path = os.path.join(folder, f"Screenshot {stamp}.png")
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"Screenshot {stamp} ({n}).png")
        n += 1
    with open(path, "wb") as f:
        f.write(png)
    return f"Saved the screenshot to {path}"


# ---------- which model to ask ----------

def assistant_config_path():
    env = os.environ.get("ASSISTANT_CONFIG")
    if env:
        return env
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "assistant", "config.toml")


def assistant_model_config():
    path = assistant_config_path()
    try:
        import tomllib
        with open(path, "rb") as f:
            model = tomllib.load(f).get("model") or {}
        return model if isinstance(model, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:  # bad TOML, old Python without tomllib
        log("couldn't read", path, e)
        return {}


def norm_provider(p):
    p = str(p or "").strip().lower().replace("-", "_")
    if p in ("", "openai_compat", "openai", "ollama", "lmstudio", "openai_compatible"):
        return "openai_compat"
    return p


def model_settings():
    """-> dict(provider, base_url, model, api_key, source)."""
    base = assistant_model_config()
    s = settings()
    b_provider = norm_provider(base.get("provider"))
    b_url = str(base.get("base_url") or (ANTHROPIC_DEFAULT if b_provider == "anthropic" else OLLAMA_DEFAULT))
    b_model = str(base.get("model") or ("" if base else "qwen3:4b"))
    provider = norm_provider(s.get("provider") or b_provider)
    if s.get("base_url"):
        url = str(s["base_url"])
    elif provider == b_provider:
        url = b_url
    else:
        url = ANTHROPIC_DEFAULT if provider == "anthropic" else OLLAMA_DEFAULT
    model = str(s.get("model") or b_model).strip()
    overridden = any(s.get(k) for k in ("provider", "base_url", "model"))
    key = None
    if s.get("api_key_env"):
        key = os.environ.get(str(s["api_key_env"])) or None
        if not key:
            raise PluginError(f"The environment variable {s['api_key_env']} (api_key_env in the screenshot plugin's "
                              "settings.json) is not set.")
    elif s.get("api_key"):
        key = str(s["api_key"])
    elif provider == b_provider and url.rstrip("/") == b_url.rstrip("/"):
        if base.get("api_key_env"):
            key = os.environ.get(str(base["api_key_env"])) or None
        key = key or (str(base.get("api_key") or "") or None)
    return {"provider": provider, "base_url": url.rstrip("/"), "model": model, "api_key": key,
            "source": "settings.json" if overridden else "the assistant's config.toml"}


# ---------- request builders ----------

def build_openai_request(cfg, question, png_b64):
    url = cfg["base_url"] + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = "Bearer " + cfg["api_key"]
    body = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": [
                {"type": "text", "text": question},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + png_b64}},
            ]},
        ],
        "max_tokens": MAX_TOKENS,
        "temperature": 0.2,
        "stream": False,
    }
    return url, headers, body


def build_anthropic_request(cfg, question, png_b64):
    base = cfg["base_url"]
    url = base + ("/messages" if base.endswith("/v1") else "/v1/messages")
    headers = {"Content-Type": "application/json", "anthropic-version": ANTHROPIC_VERSION}
    if cfg.get("api_key"):
        headers["x-api-key"] = cfg["api_key"]
    body = {
        "model": cfg["model"],
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": png_b64}},
            {"type": "text", "text": question},
        ]}],
    }
    return url, headers, body


def parse_openai_answer(data):
    try:
        msg = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise PluginError("The model sent an answer I couldn't read.")
    content = msg.get("content")
    if isinstance(content, list):
        content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content or ""


def parse_anthropic_answer(data):
    parts = data.get("content") if isinstance(data, dict) else None
    if not isinstance(parts, list):
        raise PluginError("The model sent an answer I couldn't read.")
    return " ".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text")


def post_json(url, headers, body, timeout=HTTP_TIMEOUT):
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def is_local(url):
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def ollama_vision_check(cfg):
    """If base_url looks like Ollama, ask it whether the model can see images (best effort)."""
    parts = urllib.parse.urlsplit(cfg["base_url"])
    if not (is_local(cfg["base_url"]) or parts.port == 11434):
        return
    root = cfg["base_url"][:-3] if cfg["base_url"].endswith("/v1") else cfg["base_url"]
    try:
        info = post_json(root + "/api/show", {"Content-Type": "application/json"}, {"model": cfg["model"]}, timeout=5)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            body = e.read()[:300].decode("utf-8", "replace").lower()
            if "not found" in body and "model" in body:
                raise PluginError(f"The model {cfg['model']} isn't installed in Ollama. Run `ollama pull {cfg['model']}`, "
                                  f"or {VISION_HINT}.")
        return
    except (urllib.error.URLError, OSError, ValueError):
        return
    caps = info.get("capabilities") if isinstance(info, dict) else None
    if isinstance(caps, list) and caps and "vision" not in caps:
        raise PluginError(f"This model ({cfg['model']}) can't see images; {VISION_HINT}.")


def friendly_http_error(e, cfg):
    try:
        body = e.read()[:2000].decode("utf-8", "replace")
    except Exception:
        body = ""
    log("model request failed:", e.code, body[:500])
    low = body.lower()
    if re.search(r"image|vision|multimodal|multi-modal|image_url|does not support", low) and e.code in (400, 404, 415, 422, 500):
        return PluginError(f"This model ({cfg['model']}) can't see images; {VISION_HINT}.")
    if e.code in (401, 403):
        return PluginError("The model service refused the API key. Check api_key_env in the screenshot plugin's "
                           "settings.json (or the assistant's model settings).")
    if e.code == 404:
        if "model" in low:
            return PluginError(f"The model {cfg['model']} wasn't found. If it's an Ollama model, run "
                               f"`ollama pull {cfg['model']}`.")
        return PluginError(f"The model address {cfg['base_url']} doesn't look right (HTTP 404). Check base_url.")
    if e.code == 429:
        return PluginError("The model service says too many requests or no credit left. Try again later.")
    if e.code == 413:
        return PluginError("The screenshot is too big for this model service. Set a smaller \"max_width\" in settings.json.")
    return PluginError(f"The model service returned an error (HTTP {e.code}).")


def checked_model_settings():
    """Model settings, checked before taking the screenshot so setup problems fail fast."""
    cfg = model_settings()
    if cfg["provider"] == "builtin":
        raise PluginError(f"The assistant's built-in model can't be used for screenshots; {VISION_HINT}.")
    if cfg["provider"] not in ("openai_compat", "anthropic"):
        raise PluginError(f"Unknown provider {cfg['provider']!r} in settings. Use \"openai_compat\" or \"anthropic\".")
    if not cfg["model"]:
        raise PluginError(f"No model is configured; {VISION_HINT}.")
    if cfg["provider"] == "anthropic" and not cfg["api_key"]:
        raise PluginError("Anthropic needs an API key: set \"api_key_env\" in the screenshot plugin's settings.json "
                          "to the name of an environment variable holding it.")
    if cfg["provider"] == "openai_compat":
        ollama_vision_check(cfg)
    return cfg


def ask_model(cfg, question, png):
    png_b64 = base64.b64encode(png).decode("ascii")
    if cfg["provider"] == "anthropic":
        url, headers, body = build_anthropic_request(cfg, question, png_b64)
    else:
        url, headers, body = build_openai_request(cfg, question, png_b64)
    try:
        data = post_json(url, headers, body)
    except urllib.error.HTTPError as e:
        raise friendly_http_error(e, cfg)
    except (urllib.error.URLError, OSError) as e:
        log("model request failed:", repr(e))
        if isinstance(getattr(e, "reason", e), TimeoutError) or isinstance(e, TimeoutError):
            raise PluginError("The model took too long to answer. A smaller vision model may be faster.")
        if is_local(cfg["base_url"]):
            raise PluginError(f"I couldn't reach the model at {cfg['base_url']}. Is Ollama (or your model server) running?")
        raise PluginError("I couldn't reach the model service. Check the internet connection.")
    except ValueError:
        raise PluginError("The model service sent an answer I couldn't read.")
    answer = parse_anthropic_answer(data) if cfg["provider"] == "anthropic" else parse_openai_answer(data)
    answer = re.sub(r"<think>.*?</think>", "", answer, flags=re.S).strip()
    if not answer:
        raise PluginError("The model looked at the screen but gave no answer. Try asking differently.")
    return answer


def max_width():
    try:
        return max(320, min(4096, int(settings().get("max_width") or DEFAULT_MAX_WIDTH)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_WIDTH


def tool_look_at_screen(args):
    question = args.get("question")
    if question is not None and not isinstance(question, str):
        raise PluginError("'question' must be text.")
    question = (question or "").strip() or "Describe what is on the screen."
    cfg = checked_model_settings()
    png, w, h = capture(max_width())
    log(f"screenshot {w}x{h}, {len(png) // 1024} KB, asking {cfg['model']}")
    answer = ask_model(cfg, question, png)
    if len(answer) > MAX_OUTPUT:
        answer = answer[:MAX_OUTPUT].rsplit(" ", 1)[0] + "..."
    return answer


TOOLS = {
    "look_at_screen": tool_look_at_screen,
    "save_screenshot": tool_save_screenshot,
}


def handle(line):
    try:
        req = json.loads(line)
    except ValueError:
        return {"id": None, "ok": False, "error": "Bad request: the input is not valid JSON."}
    if not isinstance(req, dict):
        return {"id": None, "ok": False, "error": "Bad request: expected a JSON object."}
    rid = req.get("id")
    try:
        fn = TOOLS.get(req.get("tool"))
        if not fn:
            raise PluginError(f"Unknown tool {req.get('tool')!r}. Available: {', '.join(TOOLS)}.")
        args = req.get("args")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise PluginError("Bad request: 'args' must be a JSON object.")
        return {"id": rid, "ok": True, "output": fn(args)}
    except PluginError as e:
        return {"id": rid, "ok": False, "error": str(e)}
    except Exception as e:  # never crash without a reply
        log("unexpected error:", repr(e))
        return {"id": rid, "ok": False, "error": f"Something went wrong with the screenshot ({type(e).__name__}: {e})."}


def cmd_status():
    try:
        cfg = model_settings()
        print(f"Model: {cfg['model'] or '(none)'} via {cfg['provider']} at {cfg['base_url']} (from {cfg['source']})")
        print("API key: " + ("set" if cfg["api_key"] else "none"))
    except PluginError as e:
        print(e)
    try:
        png, w, h = capture(max_width())
        print(f"Screen capture OK: {w}x{h} sent to the model ({len(png) // 1024} KB PNG).")
    except PluginError as e:
        print(f"Screen capture failed: {e}")
    print(f"Screenshots are saved in: {save_folder()}")


def main():
    cmd = sys.argv[1].lower() if len(sys.argv) > 1 else ""
    if cmd == "status":
        return cmd_status()
    if cmd == "capture":
        reply = handle(json.dumps({"id": 0, "tool": "save_screenshot"}))
        print(reply.get("output") or reply.get("error"))
        return
    try:
        line = sys.stdin.readline()
    except Exception:
        line = ""
    if not line.strip():
        reply = {"id": None, "ok": False, "error": "Bad request: no input. Send one JSON line on stdin."}
    else:
        reply = handle(line)
    sys.stdout.write(json.dumps(reply, ensure_ascii=True) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
