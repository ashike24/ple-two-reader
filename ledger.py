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
"""Requirement ledger: parse two readers' rows, compare them, merge them."""

from __future__ import annotations

import json
import re
from typing import Any

import units

DIRECTIONS = ("max", "min", "equal", "forbidden", "required")
MARGIN_AGREED = 0.02
MARGIN_DISPUTED = 0.05
_STOP = set("the a an of for to in on at and or be is are shall must with by per from any all each not".split())
_DIR = {
    "max": "max", "maximum": "max", "at most": "max", "<=": "max", "≤": "max", "<": "max", "not exceed": "max",
    "min": "min", "minimum": "min", "at least": "min", ">=": "min", "≥": "min", ">": "min",
    "equal": "equal", "exact": "equal", "exactly": "equal", "=": "equal", "==": "equal",
    "forbidden": "forbidden", "prohibited": "forbidden", "not allowed": "forbidden",
}


def extract_json(text: str) -> Any:
  """Returns the last complete JSON value in a model reply, or None."""
  text = text or ""
  blocks = re.findall(r"```(?:json)?\s*\n(.*?)```", text, re.S)
  for block in reversed(blocks):
    try:
      return json.loads(block)
    except ValueError:
      continue
  decoder, best, i = json.JSONDecoder(), None, 0
  while i < len(text):
    if text[i] in "[{":
      try:
        value, end = decoder.raw_decode(text, i)
      except ValueError:
        i += 1
        continue
      if best is None or end - i >= best[1]:
        best = (value, end - i)
      i = end
    else:
      i += 1
  return best[0] if best else None


def _truth(value: Any) -> bool:
  return value is True or str(value).strip().lower() in ("true", "yes", "superseded", "1")


def _cases(value: Any) -> list[str]:
  if isinstance(value, str):
    value = re.split(r"[,;/]", value)
  if not isinstance(value, (list, tuple)):
    return []
  out = sorted({re.sub(r"\s+", " ", str(v)).strip().lower() for v in value} - {"", "none", "n/a"})
  return [c for c in out if c not in ("all", "any", "general", "normal")]


def row(raw: Any) -> dict[str, Any] | None:
  """Normalises one reader row, or returns None if it says nothing."""
  if not isinstance(raw, dict):
    return None
  need = str(raw.get("requirement") or "").strip()
  if not need:
    return None
  said = str(raw.get("direction") or "").strip().lower()
  return {
      "requirement": need,
      "value": raw.get("value"),
      "units": str(raw.get("units") or "").strip(),
      "direction": _DIR.get(said, said if said in DIRECTIONS else "required"),
      "cases": _cases(raw.get("cases")),
      "source": str(raw.get("source") or "").strip(),
      "clause": str(raw.get("clause") or "").strip(),
      "hard": str(raw.get("strength") or "hard").strip().lower() != "soft",
      "superseded": _truth(raw.get("superseded")),
      # "calculated": compliance comes out of the designer's own model.
      # "fixed": the documents fix the number, count or geometry.
      "basis": "calculated" if str(raw.get("basis")).strip().lower() == "calculated" else "fixed",
  }


def parse(text: str) -> tuple[list[dict[str, Any]], list[str]]:
  """Returns (rows, findings) from a reader's reply."""
  data = extract_json(text)
  if isinstance(data, list):
    data = {"rows": data}
  if not isinstance(data, dict):
    return [], []
  raw = data.get("rows") if isinstance(data.get("rows"), list) else []
  found = data.get("findings") if isinstance(data.get("findings"), list) else []
  findings = [f if isinstance(f, str) else json.dumps(f, ensure_ascii=False) for f in found if f]
  return [r for r in map(row, raw) if r], findings


def _tokens(text: str) -> set[str]:
  words = re.findall(r"[a-z0-9]+", text.lower())
  return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words if w not in _STOP}


def _jaccard(a: set[str], b: set[str]) -> float:
  return len(a & b) / len(a | b) if a and b else 0.0


def _base(name: str) -> str:
  return re.split(r"[\\/]", name.strip().lower())[-1]


def similarity(a: dict[str, Any], b: dict[str, Any]) -> float:
  """How likely two rows state the same requirement, from 0 to about 1.3."""
  score = _jaccard(_tokens(a["requirement"]), _tokens(b["requirement"]))
  if score < 0.15:
    return 0.0
  if a["source"] and _base(a["source"]) == _base(b["source"]):
    score += 0.1
    if a["clause"] and _tokens(a["clause"]) == _tokens(b["clause"]):
      score += 0.15
  if units.is_numeric(a["value"]) and units.is_numeric(b["value"]):
    da, db = units.lookup(a["units"]), units.lookup(b["units"])
    if da and db and da[0] != db[0]:
      return 0.0
    if units.same_value(a["value"], a["units"], b["value"], b["units"]):
      score += 0.15
  return score


def pair(
    a: list[dict[str, Any]], b: list[dict[str, Any]], threshold: float = 0.45
) -> tuple[list[tuple[int, int]], list[int], list[int]]:
  """Greedy one-to-one matching. Returns (pairs, only in A, only in B)."""
  scored = sorted(
      ((similarity(x, y), i, j) for i, x in enumerate(a) for j, y in enumerate(b)),
      key=lambda t: (-t[0], t[1], t[2]),
  )
  used_a, used_b, pairs = set(), set(), []
  for score, i, j in scored:
    if score < threshold:
      break
    if i not in used_a and j not in used_b:
      used_a.add(i)
      used_b.add(j)
      pairs.append((i, j))
  return (
      sorted(pairs),
      [i for i in range(len(a)) if i not in used_a],
      [j for j in range(len(b)) if j not in used_b],
  )


def differences(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
  """Names the fields on which two matched rows disagree."""
  out = []
  if units.same_value(a["value"], a["units"], b["value"], b["units"]) is not True:
    # Two prose values worded differently are not a dispute by themselves.
    if units.is_numeric(a["value"]) or units.is_numeric(b["value"]):
      out.append("value")
  if a["direction"] != b["direction"]:
    out.append("direction")
  # A case only one reader noticed is exactly what the second reader is for.
  if a["cases"] != b["cases"]:
    out.append("cases")
  if a["source"] and b["source"] and _base(a["source"]) != _base(b["source"]):
    out.append("source")
  if a["superseded"] != b["superseded"]:
    out.append("superseded")
  return out


def compare(
    a: list[dict[str, Any]],
    b: list[dict[str, Any]],
    extra_pairs: list[tuple[int, int]] = (),
) -> list[dict[str, Any]]:
  """Builds the ledger. Each entry has a status: agreed, differs, only_a, only_b."""
  pairs, only_a, only_b = pair(a, b)
  for i, j in extra_pairs:
    if i in only_a and j in only_b:
      pairs.append((i, j))
      only_a.remove(i)
      only_b.remove(j)
  out = []
  for i, j in pairs:
    diff = differences(a[i], b[j])
    out.append({"status": "differs" if diff else "agreed", "differs": diff, "a": a[i], "b": b[j]})
  out += [{"status": "only_a", "differs": ["missing"], "a": a[i], "b": None} for i in only_a]
  out += [{"status": "only_b", "differs": ["missing"], "a": None, "b": b[j]} for j in only_b]
  for n, entry in enumerate(out, 1):
    entry["id"] = f"R{n:03d}"
  return out


def disputes(entries: list[dict[str, Any]], cap: int = 60) -> list[dict[str, Any]]:
  """Rows for the adjudicator, hard requirements first."""
  open_rows = [e for e in entries if e["status"] != "agreed"]
  return sorted(open_rows, key=lambda e: not (e["a"] or e["b"])["hard"])[:cap]


def rule(entries: list[dict[str, Any]], rulings: Any) -> None:
  """Applies the adjudicator's rulings in place."""
  if isinstance(rulings, dict):
    rulings = rulings.get("rulings")
  by_id = {str(r.get("id")): r for r in rulings or [] if isinstance(r, dict)}
  for entry in entries:
    r = by_id.get(entry["id"])
    if r is None or entry["status"] == "agreed":
      continue
    said = str(r.get("ruling") or "").strip().lower()
    if said not in ("a", "b", "both", "neither", "corrected"):
      continue
    if said == "neither" and not str(r.get("quote") or "").strip():
      continue  # a requirement is dropped only on quoted evidence
    entry["ruling"] = said
    entry["quote"] = str(r.get("quote") or "")[:600]
    entry["location"] = str(r.get("location") or "")[:200]
    entry["reason"] = str(r.get("reason") or "")[:600]
    if said == "corrected":
      entry["corrected"] = row(r.get("row"))


def merge(entries: list[dict[str, Any]], margin: bool) -> list[dict[str, Any]]:
  """Flattens the ledger into the rows the worker and checker receive."""
  out = []
  for e in entries:
    ruling, a, b = e.get("ruling"), e["a"], e["b"]
    if ruling == "neither":
      continue
    if ruling == "corrected" and e.get("corrected"):
      readings = [e["corrected"]]
    elif ruling == "a" and a:
      readings = [a]
    elif ruling == "b" and b:
      readings = [b]
    elif e["status"] == "agreed":
      readings = [a]
    else:  # unresolved, or "both": every reading has to be satisfied
      readings = [r for r in (a, b) if r]
    disputed = e["status"] != "agreed"
    for k, r in enumerate(readings):
      if r["superseded"]:
        continue
      item = {
          "id": e["id"] + ("" if len(readings) == 1 else "ab"[k]),
          **{f: r[f] for f in ("requirement", "value", "units", "direction", "cases", "source", "clause", "basis")},
          "strength": "hard" if r["hard"] else "soft",
          "agreement": "disputed" if disputed else "agreed",
      }
      if disputed and e.get("quote"):
        item["evidence"] = f"{e['quote']} [{e.get('location', '')}]"
      if disputed and len(readings) > 1:
        item["note"] = "two readings are possible: satisfy both; if impossible, follow the governing document"
      if margin:
        add_target(item)
      out.append(item)
  return out


def add_target(item: dict[str, Any]) -> None:
  """Adds a design target inside the limit, for calculated limits only."""
  if item["basis"] != "calculated" or item["direction"] not in ("max", "min"):
    return
  if not units.is_numeric(item["value"]):
    return
  values = units.numbers(item["value"])
  if len(values) != 1 or values[0] == 0:
    return
  share = MARGIN_DISPUTED if item["agreement"] == "disputed" else MARGIN_AGREED
  sign = -1 if item["direction"] == "max" else 1
  # abs() keeps the target on the safe side of a negative limit
  item["design_target"] = float(f"{values[0] + sign * share * abs(values[0]):.6g}")


def stats(entries: list[dict[str, Any]]) -> dict[str, int]:
  """Counts for the log."""
  out = {"rows": len(entries), "agreed": 0, "differs": 0, "only_a": 0, "only_b": 0, "ruled": 0}
  for e in entries:
    out[e["status"]] += 1
    out["ruled"] += "ruling" in e
  return out
