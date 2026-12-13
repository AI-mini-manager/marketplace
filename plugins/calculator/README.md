# Calculator & Converter

Do quick math, work out percentages and tips, convert units like miles to kilometers or Fahrenheit to Celsius, and change money between currencies at today's rates.

Python standard library only; no pip installs and no API key.

## Tools

| Tool | Arguments | What it does |
|------|-----------|--------------|
| `calculator__calculate` | `expression` | Works out a math expression and answers `expression = result`. |
| `calculator__convert_units` | `value`, `from_unit`, `to_unit` | Converts length, weight, volume, temperature, speed, area, time and data sizes. |
| `calculator__convert_currency` | `amount`, `from`, `to` | Converts money using current reference exchange rates. |

### calculate

- Operators: `+ - * / // % **` (`^` also means power), parentheses, unary minus, `5!`.
- Functions: `sqrt`, `cbrt`, `root(x, n)`, `sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `sinh`, `cosh`, `tanh`, `log` (base 10, or `log(x, base)`), `ln`, `log2`, `exp`, `abs`, `round(x, digits)`, `floor`, `ceil`, `factorial`, `hypot`, `radians`, `degrees`.
- Constants: `pi`, `e`, `tau`.
- Angles are in radians; write `sin(30 degrees)` or `sin(30°)` for degrees.
- Percentages: `15% of 80` (12), `80 + 15%` (92), `100 - 20%` (80), `50%` (0.5). `10 % 3` is the remainder (1).
- Simple words work too: `3 times 4`, `square root of 81`, `2 to the power of 10`, `1,000,000 / 7`.

The expression is parsed with Python's `ast` module, and only numbers, the operators above and the listed functions are allowed. It never uses `eval` or `exec`, so input like `__import__('os')` is rejected. Exponents above 10,000, results over about 6,000 digits and factorials above 1000 are refused so a request can't hang the computer.

### convert_units

| Kind | Examples |
|------|----------|
| Length | mm, cm, m, km, in, ft, yd, mi, nautical mile, light year |
| Weight | mg, g, kg, t (metric ton), oz, lb, stone, US ton, carat |
| Volume | ml, cl, l, m3, tsp, tbsp, fl oz, cup, pint, quart, gallon (US), imperial pint/gallon, cubic inch/foot |
| Temperature | C / celsius / °C, F / fahrenheit / °F, K / kelvin |
| Speed | m/s, km/h (kph), mph, knots, ft/s |
| Area | mm², cm², m² (sq m), km², hectare, acre, sq in, sq ft, sq yd, sq mi |
| Time | ns, ms, s, min, h, day, week, month, year, decade, century |
| Data size | bit, B, kB, MB, GB, TB, PB (powers of 1000), KiB, MiB, GiB, TiB (powers of 1024), Mb / Mbit (megabits) |

Full names and plurals work (`kilometers`, `pounds`, `square feet`, `degrees fahrenheit`). Capital `B` is bytes and lowercase `b` is bits (`Mb` = megabits, `MB` = megabytes). US measures are used for cups, pints, quarts, gallons and fluid ounces unless you say imperial. `ton` means a metric ton; say `US ton` for 2000 lb.

### convert_currency

Use 3-letter codes (`USD`, `EUR`, `GBP`, `JPY`, `ILS`, `CHF`, ...) or common names and symbols (`dollars`, `euro`, `£`, `yen`, `shekel`, `rupee`). About 200 currencies are available, including some crypto. Rates are reference rates, not the rate a bank or card will give you.

## Example requests

- "What's 15% of 80?"
- "What's the tip on 64 dollars at 18 percent?"
- "What's the square root of 2?"
- "How many kilometers is 10 miles?"
- "What's 350 Fahrenheit in Celsius?"
- "How much is 100 dollars in euros?"

Run these from inside this folder. Each one prints a single JSON reply line.

```powershell
'{"id":1,"tool":"calculate","args":{"expression":"15% of 80"}}' | python main.py
'{"id":2,"tool":"convert_units","args":{"value":10,"from_unit":"miles","to_unit":"km"}}' | python main.py
'{"id":3,"tool":"convert_currency","args":{"amount":100,"from":"USD","to":"EUR"}}' | python main.py
```

```
assistant call calculator__calculate "{\"expression\": \"sqrt(2) * 10\"}"
assistant call calculator__convert_units "{\"value\": 350, \"from_unit\": \"F\", \"to_unit\": \"C\"}"
assistant call calculator__convert_currency "{\"amount\": 50, \"from\": \"GBP\", \"to\": \"JPY\"}"
```

Example replies: `15% of 80 = 12`, `10 miles = 16.0934 kilometers`, `100 USD = 92.47 EUR (1 USD = 0.924727 EUR, rates from 2026-12-13)`.

## Setup

Nothing to set up. Math and unit conversion work offline. Currency conversion needs the internet the first time; rates are then saved in `rates_cache.json` in this folder and refreshed after 12 hours. If the rates can't be refreshed, the saved ones are used and the reply says so. `rates_cache.json` is in `.gitignore` and is kept when the plugin updates; delete it to force fresh rates.

## Credits

- **[Frankfurter](https://frankfurter.dev/)**: free, open-source (MIT) exchange rate API, no key needed. It collects reference rates published by central banks and other official sources.
- **[European Central Bank](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html)**: euro foreign exchange reference rates, one of Frankfurter's sources. Reuse is free with the ECB acknowledged as the source.
