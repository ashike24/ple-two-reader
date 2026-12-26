# Copyright 2026 Ashik E
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit parsing and conversion for comparing two readers' requirement rows."""

from __future__ import annotations

import re

# unit -> (dimension, factor to the dimension's base unit)
_U = {
    "length": {"m": 1, "mm": 1e-3, "cm": 1e-2, "km": 1e3, "in": 0.0254, "inch": 0.0254, "inches": 0.0254,
               "ft": 0.3048, "feet": 0.3048, "foot": 0.3048, "yd": 0.9144, "mi": 1609.344, "mil": 2.54e-5},
    "area": {"m2": 1, "mm2": 1e-6, "cm2": 1e-4, "ft2": 0.09290304, "sf": 0.09290304, "sqft": 0.09290304,
             "in2": 6.4516e-4, "acre": 4046.8564224, "acres": 4046.8564224, "ac": 4046.8564224, "ha": 1e4},
    "volume": {"m3": 1, "l": 1e-3, "liter": 1e-3, "liters": 1e-3, "gal": 3.785411784e-3, "gallon": 3.785411784e-3,
               "gallons": 3.785411784e-3, "ft3": 0.028316846592, "cf": 0.028316846592, "yd3": 0.764554857984,
               "cy": 0.764554857984},
    "speed": {"m/s": 1, "ft/s": 0.3048, "fps": 0.3048, "ft/min": 0.00508, "fpm": 0.00508, "mph": 0.44704,
              "km/h": 1 / 3.6, "kph": 1 / 3.6},
    "flow": {"m3/s": 1, "l/s": 1e-3, "lps": 1e-3, "l/min": 1e-3 / 60, "lpm": 1e-3 / 60, "m3/h": 1 / 3600,
             "gpm": 6.30901964e-5, "cfm": 4.719474432e-4, "cfs": 0.028316846592},
    "force": {"n": 1, "kn": 1e3, "mn": 1e6, "lb": 4.4482216152605, "lbs": 4.4482216152605, "lbf": 4.4482216152605,
              "kip": 4448.2216152605, "kips": 4448.2216152605},
    "line_load": {"n/m": 1, "kn/m": 1e3, "plf": 14.5939029372, "lb/ft": 14.5939029372, "lbs/ft": 14.5939029372,
                  "klf": 14593.9029372, "kip/ft": 14593.9029372, "kips/ft": 14593.9029372},
    "pressure": {"pa": 1, "kpa": 1e3, "mpa": 1e6, "bar": 1e5, "mbar": 100, "psi": 6894.757293168,
                 "psig": 6894.757293168, "ksi": 6894757.293168, "psf": 47.88025898, "ksf": 47880.25898,
                 "tsf": 95760.51796, "inwg": 249.0889, "inh2o": 249.0889, "inhg": 3386.389, "fthd": 2989.067,
                 "fth2o": 2989.067},
    "power": {"w": 1, "kw": 1e3, "mw": 1e6, "hp": 745.6998715822702, "btu/h": 0.2930710701722222,
              "btuh": 0.2930710701722222, "mbh": 293.0710701722222, "ton": 3516.8528420667, "tons": 3516.8528420667,
              "tr": 3516.8528420667},
    "apparent_power": {"va": 1, "kva": 1e3, "mva": 1e6},
    "reactive_power": {"var": 1, "kvar": 1e3, "mvar": 1e6},
    "energy": {"j": 1, "kj": 1e3, "mj": 1e6, "wh": 3600, "kwh": 3.6e6, "mwh": 3.6e9, "btu": 1055.05585262},
    "voltage": {"v": 1, "mv": 1e-3, "kv": 1e3},
    "current": {"a": 1, "amp": 1, "amps": 1, "ma": 1e-3, "ka": 1e3},
    "time": {"s": 1, "sec": 1, "min": 60, "mins": 60, "minutes": 60, "h": 3600, "hr": 3600, "hrs": 3600,
             "hours": 3600, "d": 86400, "day": 86400, "days": 86400, "wk": 604800, "weeks": 604800,
             "yr": 31557600, "yrs": 31557600, "years": 31557600},
    "mass": {"kg": 1, "g": 1e-3, "tonne": 1e3, "tonnes": 1e3, "lbm": 0.45359237},
    "density": {"kg/m3": 1, "pcf": 16.01846337396, "lb/ft3": 16.01846337396, "g/cm3": 1000},
    "concentration": {"mg/l": 1, "ppm": 1, "ppb": 1e-3, "ug/l": 1e-3},
    "conductivity": {"us/cm": 1, "ms/cm": 1e3, "umho/cm": 1},
    "ratio": {"%": 0.01, "percent": 0.01, "": 1, "-": 1, "ratio": 1, "x": 1},
    "money": {"$": 1, "usd": 1, "k$": 1e3, "$k": 1e3, "m$": 1e6, "$m": 1e6},
    "frequency": {"hz": 1, "khz": 1e3, "rpm": 1 / 60},
    "resistance": {"ohm": 1, "ohms": 1, "kohm": 1e3},
    "angle": {"deg": 1, "degree": 1, "degrees": 1, "rad": 57.29577951308232},
}
# These pairs differ only by case ("mW"/"MW", "mV"/"MV", "mPa"/"MPa"), so the
# exact spelling decides before the case-insensitive table is used.
_CASED = {"mW": ("power", 1e-3), "MW": ("power", 1e6), "MV": ("voltage", 1e6), "mPa": ("pressure", 1e-3),
          "mN": ("force", 1e-3), "mJ": ("energy", 1e-3), "MVA": ("apparent_power", 1e6)}
_FLAT = {u: (dim, f) for dim, table in _U.items() for u, f in table.items()}
_TEMP = {"c", "degc", "celsius", "f", "degf", "fahrenheit", "k", "kelvin"}
_TEMP_DIFF = {"deltac": 1.0, "deltaf": 5 / 9, "deltak": 1.0}
_NUM = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?|[-+]?\.\d+")


def clean_unit(unit) -> str:
  """Normalises spelling but keeps letter case."""
  u = str(unit or "").strip()
  for a, b in (("²", "2"), ("³", "3"), ("^", ""), ("µ", "u"), ("μ", "u"), ("°", "deg"), ("Ω", "ohm"), ("Δ", "delta"),
               ("·", ""), ("*", ""), (" per ", "/")):
    u = u.replace(a, b)
  u = re.sub(r"\bsq\.?\s*(ft|in|m|mm)\b", r"\g<1>2", u, flags=re.I)
  u = re.sub(r"\bcu\.?\s*(ft|yd|m)\b", r"\g<1>3", u, flags=re.I)
  u = re.sub(r"\s+", "", u).rstrip(".")
  return u


def lookup(unit) -> tuple[str, float] | None:
  """Returns (dimension, factor), or None for a unit this table lacks."""
  u = clean_unit(unit)
  if u in _CASED:
    return _CASED[u]
  low = u.lower()
  if low in _TEMP_DIFF:
    return "temperature_difference", _TEMP_DIFF[low]
  if low in _TEMP:
    return "temperature", 1.0
  return _FLAT.get(low)


def to_base(value: float, unit) -> tuple[str, float] | None:
  """Converts to (dimension, value in base units), or None if unknown."""
  found = lookup(unit)
  if found is None:
    return None
  dim, factor = found
  if dim == "temperature":
    low = clean_unit(unit).lower()
    if low in ("f", "degf", "fahrenheit"):
      return dim, (value - 32) * 5 / 9
    if low in ("k", "kelvin"):
      return dim, value - 273.15
    return dim, value
  return dim, value * factor


def numbers(value) -> list[float]:
  """All numbers in a value: 5, "1,200", "40-60" or [40, 60]."""
  if isinstance(value, bool) or value is None:
    return []
  if isinstance(value, (int, float)):
    return [float(value)]
  if isinstance(value, (list, tuple)):
    return [n for v in value for n in numbers(v)]
  text = str(value)
  # "40-60" and "40 – 60" are ranges, not 40 and minus 60
  text = re.sub(r"(?<=\d)\s*[-–—]\s*(?=\.?\d)", " to ", text)
  return [float(m.group().replace(",", "")) for m in _NUM.finditer(text)]


def is_numeric(value) -> bool:
  """Whether a value is a number or range rather than prose holding digits."""
  if isinstance(value, (int, float)) and not isinstance(value, bool):
    return True
  if isinstance(value, (list, tuple)):
    return bool(value) and all(is_numeric(v) for v in value)
  if not isinstance(value, str) or not numbers(value):
    return False
  rest = _NUM.sub("", value)
  return not re.sub(r"\b(to|and)\b|[\s\-–—<>=≤≥±~$%]", "", rest)


def same_value(a, unit_a, b, unit_b, rel: float = 0.01) -> bool | None:
  """Compares two values. None means the units cannot be compared."""
  if is_numeric(a) and is_numeric(b):
    na, nb = numbers(a), numbers(b)
    if len(na) != len(nb):
      return False
    ua, ub = clean_unit(unit_a), clean_unit(unit_b)
    cased = ua in _CASED or ub in _CASED
    if ua == ub or (not cased and ua.lower() == ub.lower()):
      ca, cb = na, nb
    else:
      pa, pb = [to_base(x, unit_a) for x in na], [to_base(x, unit_b) for x in nb]
      if None in pa or None in pb:
        return None
      if pa[0][0] != pb[0][0]:
        return False
      ca, cb = [x[1] for x in pa], [x[1] for x in pb]
    return all(abs(x - y) <= max(rel * max(abs(x), abs(y)), 1e-12) for x, y in zip(ca, cb))
  norm = lambda v: re.sub(r"[^a-z0-9]+", " ", str(v or "").lower()).strip()
  return norm(a) == norm(b)
