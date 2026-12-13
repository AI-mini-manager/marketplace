"""Spotify plugin for the assistant. Python standard library only.

Tool calls: one JSON line on stdin -> one JSON line on stdout.
  {"id": 1, "tool": "play", "args": {"query": "bohemian rhapsody"}}

Commands (run in this folder):
  python spotify.py login [CLIENT_ID]   one-time login (Authorization Code with PKCE)
  python spotify.py status              show whether the plugin is set up
  python spotify.py logout              forget the saved login
"""
import base64
import difflib
import hashlib
import http.server
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(HERE, "settings.json")  # {"client_id": "...", "port": 8888}
TOKEN_FILE = os.path.join(HERE, ".token.json")
DEFAULT_PORT = 8888
SCOPES = " ".join([
    "user-read-playback-state",
    "user-modify-playback-state",
    "user-read-currently-playing",
    "playlist-read-private",
    "playlist-read-collaborative",
    "user-library-read",
])
API = "https://api.spotify.com/v1"
ACCOUNTS = "https://accounts.spotify.com"
HTTP_TIMEOUT = 8
KINDS = ("track", "artist", "album", "playlist")
MAX_OUTPUT = 3500  # the assistant cuts output at 4000 characters

NOT_SET_UP = "Spotify isn't set up yet: run `python spotify.py login` in the spotify plugin folder (see its README)."
NOT_LOGGED_IN = "Spotify isn't logged in: run `python spotify.py login` in the spotify plugin folder."
LOGIN_EXPIRED = "Your Spotify login has expired: run `python spotify.py login` again in the spotify plugin folder."
NEED_PREMIUM = "Controlling Spotify playback needs a Spotify Premium account."
NO_DEVICE = "No Spotify device is available. Open the Spotify app on this computer or your phone, then try again."


class PluginError(Exception):
    pass


class SpotifyError(PluginError):
    def __init__(self, msg, code=None, reason=None):
        super().__init__(msg)
        self.code = code
        self.reason = reason


class NoDevice(Exception):
    pass


# ---------- settings and tokens ----------

def log(*a):
    print(*a, file=sys.stderr)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def settings():
    return read_json(SETTINGS_FILE)


def client_id(required=True):
    cid = (os.environ.get("SPOTIFY_CLIENT_ID") or settings().get("client_id") or "").strip()
    if not cid and required:
        raise PluginError(NOT_SET_UP)
    return cid


def redirect_uri():
    try:
        port = int(settings().get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    return f"http://127.0.0.1:{port}/callback", port


def save_token(tok):
    tok = dict(tok)
    tok["expires_at"] = time.time() + int(tok.get("expires_in", 3600)) - 60
    old = read_json(TOKEN_FILE)
    if not tok.get("refresh_token") and old.get("refresh_token"):
        tok["refresh_token"] = old["refresh_token"]  # Spotify may not rotate it
    write_json(TOKEN_FILE, tok)
    return tok


def post_form(url, fields):
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        return json.load(r)


def access_token():
    cid = client_id()  # "not set up" comes first
    tok = read_json(TOKEN_FILE)
    if not tok.get("access_token"):
        raise PluginError(NOT_LOGGED_IN)
    if time.time() >= tok.get("expires_at", 0):
        if not tok.get("refresh_token"):
            raise PluginError(LOGIN_EXPIRED)
        try:
            new = post_form(ACCOUNTS + "/api/token", {
                "grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": cid,
            })
        except urllib.error.HTTPError as e:
            log("token refresh failed:", e.code, e.read()[:300])
            raise PluginError(LOGIN_EXPIRED)
        except (urllib.error.URLError, OSError):
            raise PluginError("I couldn't reach Spotify. Check the internet connection.")
        tok = save_token(new)
    return tok["access_token"]


# ---------- login (Authorization Code with PKCE; no client secret) ----------

def make_pkce(verifier=None):
    """Return (code_verifier, code_challenge) using S256 (RFC 7636)."""
    if verifier is None:
        verifier = secrets.token_urlsafe(64)  # 86 chars, within 43..128
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def login(argv):
    cid = (argv[0].strip() if argv else "") or client_id(required=False)
    if not cid:
        cid = input("Paste your Spotify app's Client ID: ").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{32}", cid):
        log("Warning: that doesn't look like a Spotify Client ID (32 hex characters).")
    s = settings()
    s["client_id"] = cid
    write_json(SETTINGS_FILE, s)

    uri, port = redirect_uri()
    verifier, challenge = make_pkce()
    state = secrets.token_urlsafe(16)
    url = ACCOUNTS + "/authorize?" + urllib.parse.urlencode({
        "client_id": cid, "response_type": "code", "redirect_uri": uri, "scope": SCOPES,
        "code_challenge_method": "S256", "code_challenge": challenge, "state": state,
    })
    result = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(parsed.query)
            ok = parsed.path == "/callback" and q.get("state", [None])[0] == state
            if ok:
                result["code"] = q.get("code", [None])[0]
                result["error"] = q.get("error", [None])[0]
            self.send_response(200 if ok else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Spotify login finished. You can close this tab." if ok and result.get("code") else "Spotify login did not complete."
            self.wfile.write(f"<html><body><h2>{msg}</h2></body></html>".encode())

        def log_message(self, *a):
            pass

    try:
        server = http.server.HTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        sys.exit(f"Can't listen on 127.0.0.1:{port} ({e}). Set another \"port\" in settings.json, "
                 f"and add http://127.0.0.1:<port>/callback to your Spotify app's redirect URIs.")
    server.timeout = 1
    print(f"Redirect URI in use: {uri}  (it must be listed in your Spotify app settings)")
    print("Opening your browser to log in to Spotify...")
    print("If it doesn't open, visit this address:\n" + url)
    webbrowser.open(url)
    deadline = time.time() + 300
    try:
        while not result and time.time() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if not result.get("code"):
        sys.exit(f"Login failed: {result.get('error') or 'timed out after 5 minutes'}")
    try:
        tok = post_form(ACCOUNTS + "/api/token", {
            "grant_type": "authorization_code", "code": result["code"], "redirect_uri": uri,
            "client_id": cid, "code_verifier": verifier,
        })
    except urllib.error.HTTPError as e:
        sys.exit(f"Login failed: Spotify said {e.code} {e.read()[:300]!r}")
    save_token(tok)
    print("Logged in. The assistant can now control Spotify.")


def status():
    if not client_id(required=False):
        print(NOT_SET_UP)
    elif not read_json(TOKEN_FILE).get("access_token"):
        print(NOT_LOGGED_IN)
    else:
        print(f"Set up. Client ID ...{client_id()[-4:]}, redirect {redirect_uri()[0]}.")


def logout():
    if os.path.exists(TOKEN_FILE):
        os.remove(TOKEN_FILE)
    print("Logged out (removed .token.json).")


# ---------- Web API ----------

def api(method, path, params=None, body=None):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    data = json.dumps(body).encode() if body is not None else (b"" if method in ("PUT", "POST") else None)
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + access_token(), "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raise http_error(e, method, path)
    except (urllib.error.URLError, OSError):
        raise PluginError("I couldn't reach Spotify. Check the internet connection.")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def http_error(e, method, path):
    try:
        raw = e.read()
        err = json.loads(raw).get("error", {})
    except Exception:
        raw, err = b"", {}
    reason = err.get("reason") if isinstance(err, dict) else None
    msg = (err.get("message") if isinstance(err, dict) else str(err)) or e.reason or ""
    log(f"Spotify {method} {path} -> {e.code} {reason or ''} {msg}")
    low = str(msg).lower()
    if reason == "NO_ACTIVE_DEVICE" or (e.code == 404 and path.startswith("/me/player") and method != "GET"):
        return NoDevice()
    if e.code == 401:
        return SpotifyError(LOGIN_EXPIRED, e.code, reason)
    if e.code == 403:
        if reason == "PREMIUM_REQUIRED" or "premium" in low:
            return SpotifyError(NEED_PREMIUM, e.code, reason)
        if "not registered" in low or "developer dashboard" in low:
            return SpotifyError("This Spotify account isn't allowed to use your developer app yet: add it under "
                                "User Management in the Spotify developer dashboard, then log in again.", e.code, reason)
        if reason == "VOLUME_CONTROL_DISALLOW":
            return SpotifyError("That device doesn't let Spotify change its volume.", e.code, reason)
        if "scope" in low:
            return SpotifyError("Spotify needs extra permissions: run `python spotify.py login` again.", e.code, reason)
        return SpotifyError(f"Spotify refused that: {msg}.", e.code, reason)
    if e.code == 429:
        return SpotifyError("Spotify is limiting requests right now. Try again in a minute.", e.code, reason)
    if e.code >= 500:
        return SpotifyError("Spotify is having trouble right now. Try again shortly.", e.code, reason)
    return SpotifyError(f"Spotify error {e.code}: {msg}", e.code, reason)


def list_devices():
    return [d for d in (api("GET", "/me/player/devices") or {}).get("devices", []) if d]


def pick_device():
    devices = list_devices()
    usable = [d for d in devices if d.get("id") and not d.get("is_restricted")]
    if not usable:
        if devices:
            raise PluginError("Your Spotify devices can't be controlled remotely. Open the Spotify app on this computer.")
        raise PluginError(NO_DEVICE)
    return next((d for d in usable if d.get("is_active")), None) or \
        next((d for d in usable if d.get("type") == "Computer"), None) or usable[0]


def player(method, path, params=None, body=None):
    """Player call. If no device is active, transfer playback to the first available device and retry once."""
    try:
        return api(method, path, params, body)
    except NoDevice:
        pass
    dev = pick_device()
    log("no active device; transferring to", dev.get("name"))
    try:
        api("PUT", "/me/player", body={"device_ids": [dev["id"]], "play": False})
    except NoDevice:
        pass
    time.sleep(0.8)  # transfer is asynchronous
    try:
        return api(method, path, dict(params or {}, device_id=dev["id"]), body)
    except NoDevice:
        raise PluginError(f"Spotify on {dev.get('name') or 'your device'} didn't respond. "
                          "Press play once in the Spotify app, then try again.")


def find(query, kind, limit=5):
    limit = max(1, min(int(limit), 10))  # Feb 2026: search limit max is 10
    res = api("GET", "/search", {"q": query, "type": kind, "limit": limit})
    return [x for x in ((res or {}).get(kind + "s") or {}).get("items", []) if x]


def artists_of(item):
    return ", ".join(a.get("name", "") for a in item.get("artists") or [] if a)


def describe(item, kind):
    name = item.get("name") or "something"
    if kind == "track":
        by = artists_of(item)
        return f"{name} by {by}" if by else name
    if kind == "album":
        by = artists_of(item)
        return f"the album {name}" + (f" by {by}" if by else "")
    if kind == "playlist":
        return f"the playlist {name}"
    return name


def clip(text):
    return text if len(text) <= MAX_OUTPUT else text[:MAX_OUTPUT - 3].rsplit(",", 1)[0] + "..."


# ---------- fuzzy playlist matching ----------

_FILLER = {"my", "the", "a", "playlist", "playlists", "list", "songs"}


def _norm(s):
    s = re.sub(r"[^\w\s]", " ", (s or "").lower())
    return " ".join(s.split())


def _core(s):
    words = [w for w in _norm(s).split() if w not in _FILLER]
    return " ".join(words) or _norm(s)


def _stems(s):
    return {x[:-1] if len(x) > 3 and x.endswith("s") else x for x in s.split()}


def match_playlist(want, playlists):
    """Best playlist for a spoken name, or None. Exact > prefix > substring > word overlap > similarity."""
    w = _core(want)
    if not w:
        return None
    best, best_score = None, 0.0
    for p in playlists:
        n = _core(p.get("name", ""))
        if not n:
            continue
        if n == w:
            score = 1.0
        elif n.startswith(w) or w.startswith(n):
            score = 0.9
        elif w in n or n in w:
            score = 0.8
        else:
            ww, nw = _stems(w), _stems(n)
            overlap = len(ww & nw) / len(ww | nw)
            ratio = difflib.SequenceMatcher(None, w, n).ratio()
            score = max(0.75 * overlap, 0.7 * ratio)
        if score > best_score:
            best, best_score = p, score
    return best if best_score >= 0.5 else None


# ---------- argument validation ----------

def arg_str(args, key, required=False):
    v = args.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise PluginError(f"Missing '{key}'.")
        return ""
    if not isinstance(v, str):
        raise PluginError(f"'{key}' must be text.")
    return v.strip()


def arg_kind(args):
    k = args.get("kind")
    if k in (None, ""):
        return "track"
    if not isinstance(k, str) or k.lower().rstrip("s") not in KINDS:
        raise PluginError("'kind' must be one of: track, artist, album, playlist.")
    return k.lower().rstrip("s")


# ---------- tools ----------

def tool_play(args):
    query, kind = arg_str(args, "query"), arg_kind(args)
    if not query:
        player("PUT", "/me/player/play")
        return "Resumed."
    items = find(query, kind, 1)
    if not items:
        return f"I couldn't find {query} on Spotify."
    item = items[0]
    body = {"uris": [item["uri"]]} if kind == "track" else {"context_uri": item["uri"]}
    player("PUT", "/me/player/play", body=body)
    return f"Playing {describe(item, kind)}."


def tool_pause(args):
    try:
        api("PUT", "/me/player/pause")
    except NoDevice:
        return "Nothing is playing on Spotify."
    except SpotifyError as e:
        if e.code == 403 and e.reason in (None, "UNKNOWN", "ALREADY_PAUSED") and "premium" not in str(e).lower():
            return "Spotify is already paused."
        raise
    return "Paused."


def tool_next(args):
    player("POST", "/me/player/next")
    return "Skipped."


def tool_previous(args):
    player("POST", "/me/player/previous")
    return "Going back."


def tool_now_playing(args):
    cur = api("GET", "/me/player/currently-playing")
    if not cur or not cur.get("item"):
        return "Nothing is playing on Spotify."
    item = cur["item"]
    state = "Playing" if cur.get("is_playing") else "Paused on"
    if cur.get("currently_playing_type") == "episode" or item.get("type") == "episode":
        show = (item.get("show") or {}).get("name")
        return f"{state} {item.get('name')}" + (f" from {show}." if show else ".")
    return f"{state} {describe(item, 'track')}."


def tool_search(args):
    query, kind = arg_str(args, "query", required=True), arg_kind(args)
    items = find(query, kind, 5)
    if not items:
        return f"No {kind}s found for {query}."
    return "\n".join(f"{i}. {describe(x, kind)}" for i, x in enumerate(items, 1))


def fetch_my_playlists(cap=200):
    out, offset = [], 0
    while offset < cap:
        page = api("GET", "/me/playlists", {"limit": 50, "offset": offset}) or {}
        out += [p for p in page.get("items", []) if p and p.get("name")]
        if not page.get("next"):
            break
        offset += 50
    return out


def tool_my_playlists(args):
    names = [p["name"] for p in fetch_my_playlists()]
    if not names:
        return "You have no Spotify playlists."
    return clip(f"Your {len(names)} playlists: " + ", ".join(names))


def tool_play_playlist(args):
    name = arg_str(args, "name", required=True)
    lists = fetch_my_playlists()
    match = match_playlist(name, lists)
    if not match:
        if not lists:
            return "You have no Spotify playlists."
        return clip(f"I couldn't find a playlist called {name}. Your playlists: " + ", ".join(p["name"] for p in lists))
    player("PUT", "/me/player/play", body={"context_uri": match["uri"]})
    return f"Playing your playlist {match['name']}."


def tool_play_liked(args):
    uris, offset = [], 0
    while offset < 100:
        page = api("GET", "/me/tracks", {"limit": 50, "offset": offset}) or {}
        for it in page.get("items", []):
            tr = (it or {}).get("track") or (it or {}).get("item") or {}
            if tr.get("uri") and not tr.get("is_local"):
                uris.append(tr["uri"])
        if not page.get("next"):
            break
        offset += 50
    if not uris:
        return "You have no Liked Songs on Spotify."
    player("PUT", "/me/player/play", body={"uris": uris})
    return "Playing your Liked Songs."


def tool_shuffle(args):
    v = args.get("state")
    if isinstance(v, bool):
        on = v
    elif isinstance(v, str) and v.strip().lower() in ("on", "true", "yes", "1"):
        on = True
    elif isinstance(v, str) and v.strip().lower() in ("off", "false", "no", "0"):
        on = False
    else:
        raise PluginError("'state' must be on or off.")
    player("PUT", "/me/player/shuffle", {"state": "true" if on else "false"})
    return "Shuffle is on." if on else "Shuffle is off."


def tool_volume(args):
    v = args.get("level", args.get("volume"))
    if isinstance(v, str):
        v = v.strip().rstrip("%")
    try:
        if isinstance(v, bool):
            raise ValueError
        level = float(v)
        if level != int(level):
            raise ValueError
        level = int(level)
    except (TypeError, ValueError):
        raise PluginError("'level' must be a whole number from 0 to 100.")
    if not 0 <= level <= 100:
        raise PluginError("'level' must be from 0 to 100.")
    player("PUT", "/me/player/volume", {"volume_percent": level})
    return f"Volume set to {level}%."


def tool_queue(args):
    query = arg_str(args, "query", required=True)
    items = find(query, "track", 1)
    if not items:
        return f"I couldn't find {query} on Spotify."
    player("POST", "/me/player/queue", {"uri": items[0]["uri"]})
    return f"Added {describe(items[0], 'track')} to the queue."


def tool_devices(args):
    devices = list_devices()
    if not devices:
        return NO_DEVICE
    parts = []
    for d in devices:
        extra = [d.get("type") or "device"]
        if d.get("is_active"):
            extra.append("active")
        if d.get("volume_percent") is not None:
            extra.append(f"volume {d['volume_percent']}%")
        if d.get("is_restricted"):
            extra.append("can't be controlled")
        parts.append(f"{d.get('name') or 'Unnamed'} ({', '.join(extra)})")
    return clip("Your Spotify devices: " + "; ".join(parts) + ".")


TOOLS = {
    "play": tool_play, "pause": tool_pause, "next": tool_next, "previous": tool_previous,
    "now_playing": tool_now_playing, "search": tool_search,
    "my_playlists": tool_my_playlists, "play_playlist": tool_play_playlist, "play_liked": tool_play_liked,
    "shuffle": tool_shuffle, "volume": tool_volume, "queue": tool_queue, "devices": tool_devices,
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
    except NoDevice:
        return {"id": rid, "ok": False, "error": NO_DEVICE}
    except Exception as e:  # never crash without a reply
        log("unexpected error:", repr(e))
        return {"id": rid, "ok": False, "error": f"Something went wrong with Spotify ({type(e).__name__}: {e})."}


def main():
    cmd = sys.argv[1].lower() if len(sys.argv) > 1 else ""
    if cmd == "login":
        login(sys.argv[2:])
        return
    if cmd == "status":
        status()
        return
    if cmd == "logout":
        logout()
        return
    try:
        line = sys.stdin.buffer.readline().decode("utf-8", "replace")
    except Exception:
        line = ""
    if not line.strip():
        reply = {"id": None, "ok": False, "error": "Bad request: no input. Send one JSON line on stdin."}
    else:
        reply = handle(line)
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
