"""Calculator & Converter plugin: math, unit conversion and currency exchange.

Protocol: one JSON request line on stdin, one JSON reply line on stdout.
Logs go to stderr. Standard library only.

Math is evaluated by walking a Python AST with a small whitelist of node
types; eval/exec are never used. Currency rates come from Frankfurter
(https://frankfurter.dev, no key) and are cached in rates_cache.json for 12h.
"""
import ast
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request

HERE = os.environ.get("ASSISTANT_PLUGIN_DIR") or os.path.dirname(os.path.abspath(__file__))
RATES_CACHE = os.path.join(HERE, "rates_cache.json")
RATES_MAX_AGE = 12 * 3600
RATES_URL = "https://api.frankfurter.dev/v2/rates?base=EUR"
UA = "assistant-calculator-plugin/0.1 (+https://github.com/AI-mini-manager/marketplace)"
TIMEOUT = 8

MAX_EXPR_LEN = 300
MAX_NODES = 200
MAX_INT_BITS = 20_000        # about 6,000 decimal digits
MAX_POW_EXPONENT = 10_000
MAX_FACTORIAL = 1_000


def log(*a):
    print("[calculator]", *a, file=sys.stderr, flush=True)


def fmt(x, sig=10):
    """Format a number for speaking: no float noise, sensible size."""
    if isinstance(x, bool):
        x = int(x)
    if isinstance(x, int):
        if abs(x) < 10 ** 21:
            return f"{x:,}" if abs(x) >= 10_000 else str(x)
        s = str(abs(x))
        mant = s[1:sig].rstrip("0")
        return f"{'-' if x < 0 else ''}{s[0]}{'.' + mant if mant else ''}e+{len(s) - 1}"
    if isinstance(x, float):
        if math.isnan(x):
            return "not a number"
        if math.isinf(x):
            return "infinity" if x > 0 else "minus infinity"
        if x == 0:
            return "0"
        if abs(x) >= 1e15 or abs(x) < 1e-6:
            m, _, ex = f"{x:.{sig - 1}e}".partition("e")
            m = m.rstrip("0").rstrip(".") if "." in m else m
            return f"{m}e{'+' if int(ex) >= 0 else '-'}{abs(int(ex))}"
        r = float(f"{x:.{sig}g}")
        if r == int(r) and abs(r) < 1e15:
            return fmt(int(r))
        decimals = max(0, sig - 1 - math.floor(math.log10(abs(r))))
        s = f"{r:.{decimals}f}".rstrip("0").rstrip(".")
        whole, _, frac = s.partition(".")
        if abs(r) >= 10_000:
            whole = f"{int(whole):,}"
        return whole + ("." + frac if frac else "")
    return str(x)


# ---------- safe calculator ----------

class CalcError(ValueError):
    """A calculator error with a message meant for the user."""


def _factorial(n):
    if isinstance(n, float):
        if not n.is_integer():
            raise CalcError("factorial needs a whole number")
        n = int(n)
    if n < 0:
        raise CalcError("factorial needs a number that is not negative")
    if n > MAX_FACTORIAL:
        raise CalcError(f"factorial is limited to {MAX_FACTORIAL}!")
    return math.factorial(n)


def _log(x, base=None):
    return math.log10(x) if base is None else math.log(x, base)


def _round(x, n=0):
    n = int(n)
    return round(x) if n == 0 else round(x, n)


def _root(x, n):
    if x < 0 and float(n).is_integer() and int(n) % 2 == 1:
        return -((-x) ** (1.0 / n))
    return x ** (1.0 / n)


FUNCS = {
    "sqrt": math.sqrt, "cbrt": lambda x: _root(x, 3), "root": _root,
    "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh,
    "log": _log, "log10": math.log10, "log2": math.log2, "ln": math.log, "exp": math.exp,
    "abs": abs, "round": _round, "floor": math.floor, "ceil": math.ceil,
    "factorial": _factorial, "fact": _factorial,
    "radians": math.radians, "degrees": math.degrees, "hypot": math.hypot,
}
CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}

ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow)

WORDS = [
    (r"\bwhat\s+is\b|\bwhat's\b|\bcalculate\b|\bcompute\b|\bequals?\b|\?|=\s*$", " "),
    (r"\bto\s+the\s+power\s+of\b|\braised\s+to\b", "**"),
    (r"\bsquared\b", "**2"), (r"\bcubed\b", "**3"),
    (r"\bsquare\s+root\s+of\b", "sqrt "), (r"\bcube\s+root\s+of\b", "cbrt "),
    (r"\bper\s?cent\b", "%"),
    (r"\bplus\b", "+"), (r"\bminus\b", "-"),
    (r"\btimes\b|\bmultiplied\s+by\b", "*"), (r"\bdivided\s+by\b|\bover\b", "/"),
    (r"\bmod(ulo)?\b", "%"),
]


def preprocess(expr):
    s = expr.strip().lower()
    s = (s.replace("×", "*").replace("÷", "/").replace("−", "-").replace("–", "-")
         .replace("^", "**").replace("π", "pi").replace("√", "sqrt "))
    for pat, rep in WORDS:
        s = re.sub(pat, rep, s)
    s = re.sub(r"(?<![\d.])\d{1,3}(?:,\d{3})+(?!\d)", lambda m: m.group().replace(",", ""), s)  # 1,000,000
    s = re.sub(r"(?<=[\d)])\s*x\s*(?=[\d(])", "*", s)          # 3 x 4 -> 3*4
    s = re.sub(r"(\d+(?:\.\d+)?)\s*(?:°|degrees?\b|deg\b)", r"radians(\1)", s)
    num = r"\d+(?:\.\d+)?"
    # "15% of 80" -> (15/100)*80
    s = re.sub(rf"({num})\s*%\s*of\b", r"(\1/100)*", s)
    # "80 + 15%" -> 80*(1+15/100); "80 - 15%" -> 80*(1-15/100)
    s = re.sub(rf"({num}|\))\s*([+-])\s*({num})\s*%(?!\s*[\d(a-z])", r"\1*(1\2\3/100)", s)
    # remaining "N%" not followed by an operand is a percentage, else modulo
    s = re.sub(rf"({num})\s*%(?!\s*[\d(a-z.])", r"(\1/100)", s)
    # implicit calls: "sqrt 16" -> sqrt(16)
    s = re.sub(r"(\d+)\s*!(?!=)", r"factorial(\1)", s)                 # 5! -> factorial(5)
    names = "|".join(sorted(FUNCS, key=len, reverse=True))
    s = re.sub(rf"\b({names})\s+(-?{num})", r"\1(\2)", s)
    return re.sub(r"\s+", " ", s).strip()


def check_int(v):
    if isinstance(v, int) and v.bit_length() > MAX_INT_BITS:
        raise CalcError("the result is too large to work with")
    return v


def safe_pow(a, b):
    if isinstance(b, (int, float)) and abs(b) > MAX_POW_EXPONENT and abs(a) not in (0, 1):
        raise CalcError(f"exponent too large (limit {MAX_POW_EXPONENT})")
    if isinstance(a, int) and isinstance(b, int) and b > 0 and a not in (0, 1, -1):
        if a.bit_length() * b > MAX_INT_BITS + 64:
            raise CalcError("the result is too large to work with")
    if a == 0 and b < 0:
        raise ZeroDivisionError
    r = a ** b
    if isinstance(r, complex):
        raise CalcError("the result is not a real number")
    return r


def ev(node):
    if isinstance(node, ast.Expression):
        return ev(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise CalcError("only numbers are allowed")
        return check_int(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = ev(node.operand)
        return -v if isinstance(node.op, ast.USub) else +v
    if isinstance(node, ast.BinOp) and isinstance(node.op, ALLOWED_BINOPS):
        a, b = ev(node.left), ev(node.right)
        op = node.op
        if isinstance(op, ast.Pow):
            return check_int(safe_pow(a, b))
        if isinstance(op, ast.Mult) and isinstance(a, int) and isinstance(b, int) \
                and a.bit_length() + b.bit_length() > MAX_INT_BITS + 64:
            raise CalcError("the result is too large to work with")
        if isinstance(op, ast.Add):
            return a + b
        if isinstance(op, ast.Sub):
            return a - b
        if isinstance(op, ast.Mult):
            return check_int(a * b)
        if isinstance(op, ast.Div):
            r = a / b
            return int(r) if isinstance(a, int) and isinstance(b, int) and a % b == 0 and abs(r) < 2 ** 53 else r
        if isinstance(op, ast.FloorDiv):
            return a // b
        if isinstance(op, ast.Mod):
            return a % b
    if isinstance(node, ast.Name):
        if node.id in CONSTS:
            return CONSTS[node.id]
        raise CalcError(f"unknown name '{node.id}'")
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in FUNCS:
            name = node.func.id if isinstance(node.func, ast.Name) else "that"
            raise CalcError(f"unknown function '{name}' (available: {', '.join(sorted(FUNCS))})")
        if node.keywords or not 1 <= len(node.args) <= 2 or any(isinstance(a, ast.Starred) for a in node.args):
            raise CalcError(f"wrong arguments for {node.func.id}()")
        args = [ev(a) for a in node.args]
        try:
            return check_int(FUNCS[node.func.id](*args))
        except CalcError:
            raise
        except ValueError:
            shown = ", ".join(fmt(a) for a in args)
            raise CalcError(f"{node.func.id}({shown}) isn't defined (the value is outside what the function allows)")
    raise CalcError("that expression uses something the calculator doesn't allow")


def calculate(args):
    expr = str(args.get("expression") or "").strip()
    if not expr:
        raise CalcError("expression is required")
    if len(expr) > MAX_EXPR_LEN:
        raise CalcError(f"expression is too long (limit {MAX_EXPR_LEN} characters)")
    src = preprocess(expr)
    if "__" in src or not re.fullmatch(r"[0-9a-z_+\-*/%().,\s]*", src):
        raise CalcError("that expression has characters the calculator doesn't understand")
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError:
        raise CalcError(f"I couldn't understand '{expr}' as a math expression")
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise CalcError("expression is too complex")
    try:
        result = ev(tree)
    except ZeroDivisionError:
        raise CalcError("can't divide by zero")
    except OverflowError:
        raise CalcError("the result is too large to work with")
    except CalcError:
        raise
    except (TypeError, ValueError) as e:
        log(f"evaluation error: {type(e).__name__}: {e}")
        raise CalcError("that expression can't be calculated")
    if isinstance(result, float) and math.isinf(result):
        raise CalcError("the result is too large to work with")
    if isinstance(result, float) and abs(result) < 1e-12 and result != 0:
        result = 0.0
    return f"{expr} = {fmt(result)}"


# ---------- unit conversion ----------
# kind -> {canonical unit: factor to base unit}; aliases map to canonical.

UNITS = {
    "length": {"m": 1, "mm": 1e-3, "cm": 1e-2, "km": 1e3, "um": 1e-6, "nm": 1e-9,
               "in": 0.0254, "ft": 0.3048, "yd": 0.9144, "mi": 1609.344, "nmi": 1852, "ly": 9.4607304725808e15},
    "mass": {"kg": 1, "g": 1e-3, "mg": 1e-6, "ug": 1e-9, "t": 1000, "lb": 0.45359237, "oz": 0.028349523125,
             "st": 6.35029318, "short ton": 907.18474, "long ton": 1016.0469088, "ct": 2e-4},
    "volume": {"l": 1, "ml": 1e-3, "cl": 1e-2, "dl": 0.1, "m3": 1000, "cm3": 1e-3,
               "tsp": 0.00492892159375, "tbsp": 0.01478676478125, "fl oz": 0.0295735295625,
               "cup": 0.2365882365, "pt": 0.473176473, "qt": 0.946352946, "gal": 3.785411784,
               "imp pt": 0.56826125, "imp gal": 4.54609, "in3": 0.016387064, "ft3": 28.316846592},
    "speed": {"m/s": 1, "km/h": 1 / 3.6, "mph": 0.44704, "kn": 0.514444444444, "ft/s": 0.3048},
    "area": {"m2": 1, "mm2": 1e-6, "cm2": 1e-4, "km2": 1e6, "ha": 1e4, "acre": 4046.8564224,
             "in2": 0.00064516, "ft2": 0.09290304, "yd2": 0.83612736, "mi2": 2589988.110336},
    "time": {"s": 1, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "min": 60, "h": 3600, "day": 86400,
             "week": 604800, "month": 2629746, "year": 31556952, "decade": 315569520, "century": 3155695200},
    "data size": {"B": 1, "bit": 0.125, "kB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12, "PB": 1e15,
                  "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4, "PiB": 1024 ** 5,
                  "kbit": 125, "Mbit": 125e3, "Gbit": 125e6, "Tbit": 125e9},
    "temperature": {"C": None, "F": None, "K": None},
}

NAMES = {  # how a canonical unit is spoken
    "m": "meters", "mm": "millimeters", "cm": "centimeters", "km": "kilometers", "um": "micrometers",
    "nm": "nanometers", "in": "inches", "ft": "feet", "yd": "yards", "mi": "miles", "nmi": "nautical miles",
    "ly": "light-years", "kg": "kg", "g": "grams", "mg": "milligrams", "ug": "micrograms", "t": "metric tons",
    "lb": "pounds", "oz": "ounces", "st": "stone", "short ton": "US tons", "long ton": "UK tons", "ct": "carats",
    "l": "liters", "ml": "milliliters", "cl": "centiliters", "dl": "deciliters", "m3": "cubic meters",
    "cm3": "cubic centimeters", "tsp": "teaspoons", "tbsp": "tablespoons", "fl oz": "US fluid ounces",
    "cup": "US cups", "pt": "US pints", "qt": "US quarts", "gal": "US gallons", "imp pt": "imperial pints",
    "imp gal": "imperial gallons", "in3": "cubic inches", "ft3": "cubic feet",
    "m/s": "m/s", "km/h": "km/h", "mph": "mph", "kn": "knots", "ft/s": "ft/s",
    "m2": "square meters", "mm2": "square millimeters", "cm2": "square centimeters", "km2": "square kilometers",
    "ha": "hectares", "acre": "acres", "in2": "square inches", "ft2": "square feet", "yd2": "square yards",
    "mi2": "square miles", "s": "seconds", "ms": "milliseconds", "us": "microseconds", "ns": "nanoseconds",
    "min": "minutes", "h": "hours", "day": "days", "week": "weeks", "month": "months", "year": "years",
    "decade": "decades", "century": "centuries", "B": "bytes", "bit": "bits", "kB": "kB", "MB": "MB",
    "GB": "GB", "TB": "TB", "PB": "PB", "KiB": "KiB", "MiB": "MiB", "GiB": "GiB", "TiB": "TiB", "PiB": "PiB",
    "kbit": "kilobits", "Mbit": "megabits", "Gbit": "gigabits", "Tbit": "terabits",
    "C": "°C", "F": "°F", "K": "K",
}

# Case-sensitive aliases are checked first (bits vs bytes).
CASE_ALIASES = {"b": "bit", "B": "B", "Kb": "kbit", "Mb": "Mbit", "Gb": "Gbit", "Tb": "Tbit",
                "KB": "kB", "kB": "kB", "MB": "MB", "GB": "GB", "TB": "TB", "PB": "PB", "K": "K"}

ALIASES = {
    # length
    "meter": "m", "metre": "m", "millimeter": "mm", "millimetre": "mm", "centimeter": "cm", "centimetre": "cm",
    "kilometer": "km", "kilometre": "km", "kms": "km", "micrometer": "um", "micron": "um", "µm": "um",
    "nanometer": "nm", "inch": "in", "inches": "in", '"': "in", "foot": "ft", "feet": "ft", "'": "ft",
    "yard": "yd", "mile": "mi", "miles": "mi", "nautical mile": "nmi", "light year": "ly", "light-year": "ly", "lightyear": "ly",
    # mass
    "kilo": "kg", "kilogram": "kg", "kilogramme": "kg", "kgs": "kg", "gram": "g", "gramme": "g", "gr": "g",
    "milligram": "mg", "microgram": "ug", "µg": "ug", "mcg": "ug", "tonne": "t", "metric ton": "t", "ton": "t",
    "pound": "lb", "lbs": "lb", "ounce": "oz", "stone": "st", "us ton": "short ton", "uk ton": "long ton",
    "carat": "ct",
    # volume
    "liter": "l", "litre": "l", "ltr": "l", "milliliter": "ml", "millilitre": "ml", "centiliter": "cl",
    "centilitre": "cl", "deciliter": "dl", "decilitre": "dl", "cubic meter": "m3", "cubic metre": "m3",
    "cu m": "m3", "cc": "cm3", "cubic centimeter": "cm3", "cu cm": "cm3", "teaspoon": "tsp",
    "tablespoon": "tbsp", "fluid ounce": "fl oz", "floz": "fl oz", "us fl oz": "fl oz", "cups": "cup",
    "pint": "pt", "us pint": "pt", "quart": "qt", "gallon": "gal", "us gallon": "gal",
    "imperial pint": "imp pt", "uk pint": "imp pt", "imperial gallon": "imp gal", "uk gallon": "imp gal",
    "cubic inch": "in3", "cu in": "in3", "cubic foot": "ft3", "cubic feet": "ft3", "cu ft": "ft3",
    # speed
    "mps": "m/s", "meters per second": "m/s", "metres per second": "m/s", "m per s": "m/s",
    "kph": "km/h", "kmh": "km/h", "kmph": "km/h", "km per hour": "km/h", "kilometers per hour": "km/h",
    "kilometres per hour": "km/h", "miles per hour": "mph", "mi/h": "mph", "knot": "kn", "kt": "kn", "kts": "kn",
    "fps": "ft/s", "feet per second": "ft/s",
    # area
    "sq m": "m2", "square meter": "m2", "square metre": "m2", "sqm": "m2", "sq mm": "mm2",
    "square millimeter": "mm2", "sq cm": "cm2", "square centimeter": "cm2", "sq km": "km2",
    "square kilometer": "km2", "square kilometre": "km2", "hectare": "ha", "acres": "acre", "ac": "acre",
    "sq in": "in2", "square inch": "in2", "sq ft": "ft2", "square foot": "ft2", "square feet": "ft2",
    "sqft": "ft2", "sq yd": "yd2", "square yard": "yd2", "sq mi": "mi2", "square mile": "mi2",
    # time
    "sec": "s", "secs": "s", "second": "s", "millisecond": "ms", "microsecond": "us", "µs": "us",
    "nanosecond": "ns", "mins": "min", "minute": "min", "hr": "h", "hrs": "h", "hour": "h",
    "d": "day", "wk": "week", "mo": "month", "yr": "year", "yrs": "year", "y": "year", "centuries": "century",
    # data
    "byte": "B", "bits": "bit", "kilobyte": "kB", "megabyte": "MB", "gigabyte": "GB", "terabyte": "TB",
    "petabyte": "PB", "kibibyte": "KiB", "mebibyte": "MiB", "gibibyte": "GiB", "tebibyte": "TiB",
    "pebibyte": "PiB", "kilobit": "kbit", "megabit": "Mbit", "gigabit": "Gbit", "terabit": "Tbit",
    "mbit": "Mbit", "gbit": "Gbit", "tbit": "Tbit",
    # temperature
    "c": "C", "celsius": "C", "centigrade": "C", "f": "F", "fahrenheit": "F", "k": "K", "kelvin": "K",
}

KIND_OF = {u: kind for kind, table in UNITS.items() for u in table}
LOWER_CANON = {u.lower(): u for u in KIND_OF if u not in ("B",)}


def norm_unit(raw, which="unit"):
    s = str(raw or "").strip()
    if not s:
        raise ValueError(f"{which} is required")
    if s in CASE_ALIASES:
        return CASE_ALIASES[s]
    s = s.replace("²", "2").replace("³", "3").replace("^2", "2").replace("^3", "3").replace("°", "").strip()
    if s in CASE_ALIASES:
        return CASE_ALIASES[s]
    if s in KIND_OF:
        return s
    low = re.sub(r"\s+", " ", s.lower().rstrip("."))
    low = re.sub(r"^degrees? ", "", low)
    for cand in (low, low.replace(" per ", "/"), low.replace("/", " per "),
                 low[:-1] if low.endswith("s") else None, low[:-2] if low.endswith("es") else None):
        if not cand:
            continue
        if cand in ALIASES:
            return ALIASES[cand]
        if cand in LOWER_CANON:
            return LOWER_CANON[cand]
    raise ValueError(f"unknown unit '{raw}' (I know length, mass, volume, temperature, speed, area, time and data size units)")


SINGULAR = {"feet": "foot", "inches": "inch", "centuries": "century", "stone": "stone"}


def unit_name(u, x):
    name = NAMES[u]
    head, _, last = name.rpartition(" ")
    if abs(x) != 1 or "/" in name or not (last in SINGULAR or last.endswith("s")):
        return name
    last = SINGULAR.get(last, last[:-1])
    return f"{head} {last}".strip()


def to_number(v, what="value"):
    if isinstance(v, bool):
        raise ValueError(f"{what} must be a number")
    if isinstance(v, (int, float)):
        x = float(v)
    else:
        try:
            x = float(str(v).replace(",", "").strip())
        except ValueError:
            raise ValueError(f"{what} must be a number, got {v!r}")
    if math.isnan(x) or math.isinf(x):
        raise ValueError(f"{what} must be a finite number")
    return x


def convert_temp(x, a, b):
    c = x if a == "C" else (x - 32) * 5 / 9 if a == "F" else x - 273.15
    if c < -273.15 - 1e-9:
        raise ValueError("that's below absolute zero")
    return c if b == "C" else c * 9 / 5 + 32 if b == "F" else c + 273.15


def convert_units(args):
    x = to_number(args.get("value"))
    a, b = norm_unit(args.get("from_unit"), "from_unit"), norm_unit(args.get("to_unit"), "to_unit")
    ka, kb = KIND_OF[a], KIND_OF[b]
    if ka != kb:
        raise ValueError(f"can't convert {ka} ({NAMES[a]}) to {kb} ({NAMES[b]})")
    if ka == "temperature":
        r = convert_temp(x, a, b)
    else:
        r = x * UNITS[ka][a] / UNITS[kb][b]
    return f"{fmt(x)} {unit_name(a, x)} = {fmt(r, 6)} {unit_name(b, r)}"


# ---------- currency ----------

CURRENCY_ALIASES = {
    "$": "USD", "us$": "USD", "dollar": "USD", "dollars": "USD", "us dollar": "USD", "buck": "USD", "bucks": "USD",
    "€": "EUR", "euro": "EUR", "euros": "EUR", "£": "GBP", "pound": "GBP", "pounds": "GBP", "sterling": "GBP",
    "quid": "GBP", "¥": "JPY", "yen": "JPY", "₪": "ILS", "nis": "ILS", "shekel": "ILS", "shekels": "ILS",
    "sheqel": "ILS", "₹": "INR", "rupee": "INR", "rupees": "INR", "yuan": "CNY", "rmb": "CNY", "renminbi": "CNY",
    "franc": "CHF", "swiss franc": "CHF", "won": "KRW", "₩": "KRW", "ruble": "RUB", "rouble": "RUB",
    "real": "BRL", "reais": "BRL", "peso": "MXN", "lira": "TRY", "₺": "TRY", "rand": "ZAR", "zloty": "PLN",
    "krona": "SEK", "krone": "NOK", "canadian dollar": "CAD", "aussie dollar": "AUD", "australian dollar": "AUD",
    "hong kong dollar": "HKD", "singapore dollar": "SGD", "bitcoin": "BTC", "ether": "ETH", "ethereum": "ETH",
}


def load_rates():
    cached = None
    try:
        with open(RATES_CACHE, encoding="utf-8") as f:
            cached = json.load(f)
        if not isinstance(cached.get("rates"), dict):
            cached = None
    except FileNotFoundError:
        pass
    except Exception as e:
        log(f"ignoring unreadable rates cache: {e}")
        cached = None
    if cached and time.time() - cached.get("ts", 0) < RATES_MAX_AGE:
        return cached, False
    try:
        req = urllib.request.Request(RATES_URL, headers={"User-Agent": UA, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            rows = json.loads(r.read(2_000_000).decode("utf-8"))
        rates, dates = {"EUR": 1.0}, {}
        for row in rows:
            if row.get("rate") and row.get("quote"):
                code = str(row["quote"]).upper()
                rates[code] = float(row["rate"])
                dates[code] = str(row.get("date") or "")
        if len(rates) < 10:
            raise RuntimeError("rate list looks empty")
        data = {"ts": time.time(), "rates": rates, "dates": dates}
        try:
            with open(RATES_CACHE, "w", encoding="utf-8") as f:
                json.dump(data, f)
        except OSError as e:
            log(f"could not write rates cache: {e}")
        return data, False
    except Exception as e:
        log(f"rate fetch failed: {type(e).__name__}: {e}")
        if cached:
            return cached, True
        raise RuntimeError("couldn't get exchange rates (no internet connection?) and no saved rates are available")


def norm_currency(raw):
    s = str(raw or "").strip()
    if not s:
        raise ValueError("currency is required")
    low = s.lower()
    if low in CURRENCY_ALIASES:
        return CURRENCY_ALIASES[low]
    if low.endswith("s") and low[:-1] in CURRENCY_ALIASES:
        return CURRENCY_ALIASES[low[:-1]]
    return s.upper()


def convert_currency(args):
    amount = to_number(args.get("amount"), "amount")
    a, b = norm_currency(args.get("from")), norm_currency(args.get("to"))
    data, stale = load_rates()
    rates = data["rates"]
    for code, raw in ((a, args.get("from")), (b, args.get("to"))):
        if code not in rates:
            raise ValueError(f"unknown currency '{raw}'; use a 3-letter code like USD, EUR, GBP, JPY, ILS")
    r = amount * rates[b] / rates[a]
    one = rates[b] / rates[a]
    dates = data.get("dates") or {}
    day = min((dates[c] for c in (a, b) if dates.get(c)), default="") or "an unknown date"
    out = (f"{fmt(round(amount, 2) if abs(amount) >= 0.01 else amount, 12)} {a} = "
           f"{fmt(round(r, 2), 12) if abs(r) >= 1 else fmt(r, 4)} {b}"
           f" (1 {a} = {fmt(one, 6)} {b}, rates from {day})")
    if stale:
        out += ". Note: couldn't refresh rates, these are older saved rates."
    return out


TOOLS = {"calculate": calculate, "convert_units": convert_units, "convert_currency": convert_currency}


def main():
    raw = sys.stdin.buffer.readline().decode("utf-8", "replace").strip()
    req_id = None
    try:
        try:
            req = json.loads(raw) if raw else None
        except json.JSONDecodeError as e:
            raise ValueError(f"bad JSON request: {e.msg}")
        if not isinstance(req, dict):
            raise ValueError("request must be a JSON object like {\"id\":1,\"tool\":\"calculate\",\"args\":{...}}")
        req_id = req.get("id")
        tool = req.get("tool")
        if tool not in TOOLS:
            raise ValueError(f"unknown tool {tool!r} (available: {', '.join(TOOLS)})")
        args = req.get("args") or {}
        if not isinstance(args, dict):
            raise ValueError("args must be a JSON object")
        reply = {"id": req_id, "ok": True, "output": TOOLS[tool](args)}
    except Exception as e:  # report every failure to the assistant
        log(f"error: {type(e).__name__}: {e}")
        msg = str(e) if isinstance(e, (ValueError, RuntimeError)) else f"{type(e).__name__}: {e}"
        reply = {"id": req_id, "ok": False, "error": msg}
    sys.stdout.write(json.dumps(reply, ensure_ascii=True) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
