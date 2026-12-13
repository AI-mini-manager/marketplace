# web

Lets the assistant search the web and read web pages. Python standard library only; no pip installs.

## Tools

- `web__search` (`query`, optional `max_results` 1-8, default 5): returns numbered results, each with a title, a snippet and a URL.
- `web__read_page` (`url`, optional `max_chars`, default 3000): fetches an http/https page and returns its readable text, with scripts, styles and tags removed.

## Search backends

- **Default:** DuckDuckGo HTML (`html.duckduckgo.com`). If it errors or returns nothing (it sometimes shows a bot check), the plugin tries DuckDuckGo lite (`lite.duckduckgo.com/lite/`).
- **Brave Search API:** set the `BRAVE_API_KEY` environment variable (free tier at https://brave.com/search/api/). Brave is then used first, and DuckDuckGo becomes the fallback. Brave is more reliable.

```powershell
$env:BRAVE_API_KEY = "your-key"        # this session only
setx BRAVE_API_KEY "your-key"          # persistent (new terminals)
```

## Example requests

Run these from inside this folder. Each one prints a single JSON reply line.

```powershell
'{"id":1,"tool":"search","args":{"query":"rust programming language","max_results":3}}' | python main.py
'{"id":2,"tool":"read_page","args":{"url":"https://example.com"}}' | python main.py
```

```
assistant call web__search "{\"query\": \"weather in Paris\"}"
assistant call web__read_page "{\"url\": \"https://example.com\", \"max_chars\": 1500}"
```

Replies look like `{"id": 2, "ok": true, "output": "Example Domain\n..."}`. Errors look like `{"id": 3, "ok": false, "error": "query is required"}`. Logs go to stderr.
