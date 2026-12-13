# Weather

Ask what the weather is like right now or what the next few days will bring, for your home or any city in the world. No account or API key needed.

Python standard library only; no pip installs. Data comes from [Open-Meteo](https://open-meteo.com/).

## Tools

| Tool | Arguments | What it does |
|------|-----------|--------------|
| `weather__current_weather` | `city` (optional) | Temperature, conditions, feels-like, wind and humidity right now, plus today's high, low and rain chance. |
| `weather__forecast` | `city` (optional), `days` (1-7, default 3) | One short sentence per day: conditions, high and low, chance of rain, top wind speed. |

City names can include a country or state to pick the right place: `Paris, France`, `Paris, Texas`, `Springfield, US`. If a name matches several places, the most populated one is used, the reply names its country, and it mentions other big places with the same name.

## Example requests

- "What's the weather like?"
- "Do I need an umbrella tomorrow?"
- "What's the forecast for Tokyo this week?"
- "How hot is it in Paris, Texas right now?"

Run these from inside this folder. Each one prints a single JSON reply line.

```powershell
'{"id":1,"tool":"current_weather","args":{"city":"Paris"}}' | python main.py
'{"id":2,"tool":"forecast","args":{"city":"Tokyo","days":3}}' | python main.py
'{"id":3,"tool":"forecast","args":{}}' | python main.py
```

```
assistant call weather__current_weather "{\"city\": \"London\"}"
assistant call weather__forecast "{\"days\": 2}"
```

Example reply:

```
Forecast for Tokyo, Japan:
Today: Light rain, high 11°C, low 5°C, 89% chance of rain, wind up to 6 km/h.
Tomorrow: Rain, high 7°C, low 6°C, 100% chance of rain, wind up to 8 km/h.
```

## Setup: your home city and units

With no `city`, the plugin uses, in this order:

1. the `WEATHER_CITY` environment variable,
2. `"city"` in `settings.json` in this plugin's folder,
3. your approximate location from your internet (IP) address, found with [ipwho.is](https://ipwhois.io/). This can be off by a city or more, especially on a VPN or mobile network, so setting a home city is better. The detected location is cached for 6 hours in `location_cache.json`.

To set a home city, create `settings.json` next to `main.py`:

```json
{"city": "Tel Aviv, Israel", "units": "metric"}
```

or set environment variables:

```powershell
setx WEATHER_CITY "Tel Aviv, Israel"     # persistent (new terminals)
setx WEATHER_UNITS "imperial"            # °F and mph; default is metric (°C, km/h)
```

`units` / `WEATHER_UNITS` is `metric` (default) or `imperial`. Environment variables win over `settings.json`. Both `settings.json` and `location_cache.json` are your own files: they are in `.gitignore` and are kept when the plugin updates.

## Credits

- **[Open-Meteo](https://open-meteo.com/)**: forecast and geocoding APIs. [Weather data by Open-Meteo.com](https://open-meteo.com/), licensed [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The free API is for non-commercial use, under 10,000 calls per day.
- **[GeoNames](https://www.geonames.org/)**: place names used by the Open-Meteo geocoding API, licensed CC BY 4.0.
- **[ipwho.is](https://ipwhois.io/)**: approximate location from your IP address, only when no city is given or set. Free tier without a key, 1,000 requests per day.

Weather condition names follow the WMO weather interpretation codes.
