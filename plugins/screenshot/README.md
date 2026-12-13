# Screenshot & Ask

Ask the assistant about whatever is on your screen: "what does this error
say?", "summarize this page", "which button do I click?". It can also save a
screenshot for you.

Python standard library only. Works on Windows, macOS and Linux.

## Tools

| Tool | What it does |
|---|---|
| `look_at_screen` | Takes a screenshot of the main screen, sends it with your `question` to a vision model, and returns the model's answer |
| `save_screenshot` | Saves a full-size screenshot as a PNG file and says where (by default `Pictures\Screenshots`) |

## Example requests

```
assistant ask "what does this error on my screen mean?"
assistant ask "summarize what's on my screen"
assistant ask "read me the text in this window"
assistant ask "which of these flights is cheapest?"
assistant ask "take a screenshot"

assistant call screenshot__look_at_screen "{\"question\": \"What app is open?\"}"
assistant call screenshot__save_screenshot "{}"
```

## Setup

`save_screenshot` works right away. `look_at_screen` needs a model that can
**see images** (a vision model).

By default the plugin uses the assistant's own model from its
`config.toml` (`[model]` section). Many small text models, such as the
default `qwen3:4b`, can't see images. In that case, pick a vision model for
this plugin only:

### Option A: a local vision model with Ollama (free, private)

1. Install Ollama from <https://ollama.com> if you don't have it.
2. Download a vision model (once). Pick one that fits your computer:

   ```
   ollama pull qwen2.5vl:3b     # small and good at reading text (about 3 GB)
   ollama pull gemma3:4b        # another good small choice
   ollama pull qwen2.5vl:7b     # better answers, needs more memory
   ```

3. Create `settings.json` in this plugin's folder:

   ```json
   {"provider": "openai_compat", "base_url": "http://localhost:11434/v1", "model": "qwen2.5vl:3b"}
   ```

   If the assistant already uses Ollama, `{"model": "qwen2.5vl:3b"}` is
   enough.

### Option B: Claude (Anthropic)

1. Get an API key at <https://console.anthropic.com>.
2. Store it in an environment variable, for example in PowerShell:
   `setx ANTHROPIC_API_KEY "your-key"` (then restart the assistant).
3. `settings.json`:

   ```json
   {"provider": "anthropic", "model": "claude-haiku-4-5", "api_key_env": "ANTHROPIC_API_KEY"}
   ```

### Option C: any OpenAI-compatible service

OpenAI, OpenRouter, LM Studio, llama.cpp server, vLLM and others work if the
model accepts images:

```json
{"provider": "openai_compat", "base_url": "https://api.openai.com/v1", "model": "gpt-4.1-mini", "api_key_env": "OPENAI_API_KEY"}
```

### Check it

```
python screenshot.py status
```

It shows which model will be used and takes a test capture (nothing is sent).

### All settings

| Key | Meaning | Default |
|---|---|---|
| `provider` | `openai_compat` or `anthropic` | the assistant's provider |
| `base_url` | API address | the assistant's, or Ollama's / Anthropic's default |
| `model` | vision model name | the assistant's model |
| `api_key_env` | name of the environment variable holding the API key (preferred) | the assistant's key, when the same server is used |
| `api_key` | the key itself (less safe) | |
| `max_width` | width the screenshot is shrunk to before sending | `1280` |
| `save_folder` | where `save_screenshot` puts files | `Pictures\Screenshots` |

## Privacy

- **Your screen is sent to whichever model is configured.** With a local
  model (Ollama on this computer), the screenshot stays on your computer.
  With a cloud service (Anthropic, OpenAI, OpenRouter...), the screenshot,
  including anything visible such as messages, documents or passwords on
  screen, is uploaded to that service.
- A screenshot is taken only when you ask, through the assistant. Nothing
  runs in the background.
- `look_at_screen` keeps the screenshot in memory only and doesn't save it.
- `save_screenshot` saves the file on your computer only.
- The model's answer goes back to the assistant's own model to write the
  reply.

## Notes

- Only the **main (primary) screen** is captured. On Linux, some tools
  capture all screens together.
- Windows: uses the built-in Windows graphics API. Locked screens and
  copy-protected video come out black.
- macOS: uses the built-in `screencapture`. The first time, allow **Screen
  Recording** for the app that runs the assistant (System Settings >
  Privacy & Security).
- Linux: needs one of `grim` (Wayland), `gnome-screenshot`, `spectacle` or
  `scrot`.
- The screenshot is shrunk to 1280 pixels wide before sending. That keeps
  requests fast and is enough for most text. If tiny text is misread, set
  `max_width` to `1600` or more.

## Troubleshooting

- **"This model can't see images"**: set a vision model (see Setup).
- **"isn't installed in Ollama"**: run `ollama pull <model>`.
- **"couldn't reach the model ... Is Ollama running?"**: start Ollama.
- **"took too long"**: the first request loads the model into memory and can
  be slow. Try again, or use a smaller model.
- **Black screenshot**: the screen is locked, or the window shows protected
  content.

## Credits

- [Ollama](https://ollama.com) runs local vision models such as Qwen2.5-VL,
  Gemma 3 and LLaVA.
- [Anthropic](https://docs.anthropic.com/en/docs/build-with-claude/vision)
  and [OpenAI-compatible](https://platform.openai.com/docs/guides/images-vision)
  services can also be used.
- PNG encoding and screen capture use only the Python standard library.
