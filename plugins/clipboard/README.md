# Clipboard

Copy some text anywhere, then ask the assistant to summarize, translate or explain "what I copied".
It can also put its own answer on the clipboard so you can paste it wherever you like.

| Tool | What it does |
|---|---|
| `get_clipboard` | Reads the text on the clipboard (up to about 3,500 characters; longer text is cut and the reply says so). Says so if the clipboard holds a picture, copied files, or nothing (read-only) |
| `set_clipboard` | Puts `text` on the clipboard, replacing what was there |

The plugin only moves text. The summarizing, translating and explaining is done by the
assistant's own model from the text `get_clipboard` returns.

## Example requests

- "Summarize what I copied"
- "Translate the text on my clipboard to Spanish"
- "Explain this code I copied"
- "What's on my clipboard?"
- "Copy that answer" / "Put that email on my clipboard"

## Setup

Nothing to set up on Windows or macOS. Python 3 standard library only.

- **Windows:** `user32` / `kernel32` through `ctypes` (`OpenClipboard`, `GetClipboardData`
  with `CF_UNICODETEXT`, `SetClipboardData`). Any language and emoji work.
- **macOS:** `pbpaste` / `pbcopy`.
- **Linux:** `wl-paste` / `wl-copy` on Wayland (package `wl-clipboard`), otherwise `xclip`
  or `xsel` on X11. Install one of them if none is present.

## Safety notes

- `get_clipboard` only reads. Whatever you copied (including passwords, if you copied one) is
  sent to the assistant's model when you ask about it, so only ask when you mean it.
- `set_clipboard` replaces what is on the clipboard; the old contents are not kept.
- Set `CLIPBOARD_DRY_RUN=1` to make `set_clipboard` report what it would copy instead.

```
echo {"id":1,"tool":"get_clipboard"} | python clipboard.py
{"id": 1, "ok": true, "output": "The clipboard has 45 characters of text:\nHello from the clipboard test ..."}
```
