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
"""Deliverable guard: find the required paths, check the files, back them up."""

from __future__ import annotations

import ast
import csv
import io
import json
import posixpath
import re
import shlex
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

import taskbridge

READ_LIMIT = 10_000_000
EXTENSIONS = (
    "zip docx xlsx pptx pdf md txt csv json yaml yml py ifc dxf html xml rtf svg png jpg jpeg ipynb inp fds".split()
)
_PATH = re.compile(
    r"(?<![\w:/.])((?:~|\.{1,2})?/?(?:[\w.\-+@]+/)*[\w.\-+@]+\.(?:" + "|".join(EXTENSIONS) + r"))(?![\w/])", re.I)
_DIR = re.compile(r"(?<![\w:/.])(/(?:[\w.\-+@]+/)*[\w.\-+@]+/?)(?=[\s`'\"),.;:]|$)")
_OUT_PART = re.compile(r"(?:^|/)(outputs?|submissions?|deliverables?|results?)(?=/|\.|$)", re.I)
_MAKE = re.compile(r"\b(write|save|creat|produc|deliver|submit|output|export|generat|plac|put|packag|issu|name)\w*\b", re.I)
_TAKE = re.compile(r"\b(read|provided|given|inputs?|located|refer|see|review|open|using|based on|from)\b", re.I)


def required_paths(instruction: str, workdir: str) -> list[str]:
  """File paths that the instruction asks the agent to deliver.

  A path counts when it lies in an output-like folder, or when the nearest verb
  before it on its line is about making a file rather than reading one.
  """
  found: list[str] = []
  for m in _PATH.finditer(instruction):
    path = m.group(1)
    line_start = instruction.rfind("\n", 0, m.start()) + 1
    before = instruction[max(line_start, m.start() - 160) : m.start()]
    make = max((x.start() for x in _MAKE.finditer(before)), default=-1)
    take = max((x.start() for x in _TAKE.finditer(before)), default=-1)
    folder = bool(_OUT_PART.search(posixpath.dirname(path)))
    if not (folder and make >= take or make > take):
      continue
    full = posixpath.normpath(posixpath.join(workdir, path.replace("~/", "")))
    if full not in found:
      found.append(full)
  # "report.md" and "/app/output/report.md" name the same file: keep the full one
  names = {posixpath.basename(p) for p in found if _OUT_PART.search(posixpath.dirname(p))}
  return [p for p in found
          if _OUT_PART.search(posixpath.dirname(p)) or posixpath.basename(p) not in names]


def output_dirs(instruction: str, workdir: str) -> list[str]:
  """Output-like folders the instruction names without naming a file."""
  out = []
  for m in _DIR.finditer(instruction):
    path = m.group(1).rstrip("/.")
    if posixpath.splitext(path)[1] or not re.search(r"/(outputs?|submissions?|deliverables?)$", path, re.I):
      continue
    if path not in out:
      out.append(path)
  return out


def problem(path: str, data: bytes) -> str | None:
  """Says what is wrong with a file's content, or None if it opens."""
  if not data.strip():
    return "is empty"
  ext = posixpath.splitext(path)[1].lower().lstrip(".")
  try:
    if ext in ("zip", "docx", "xlsx", "pptx"):
      with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        if not names:
          return "is an archive with no files in it"
        bad = z.testzip()
        if bad:
          return f"has a corrupt member {bad}"
        need = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}.get(ext)
        if need and need not in names:
          return f"is not a valid .{ext} file ({need} is missing)"
        if ext == "zip":
          for n in names:
            inner = problem(n, z.read(n)) if n.lower().endswith((".json", ".docx", ".xlsx", ".pdf", ".ifc")) else None
            if inner:
              return f"holds {n}, which {inner}"
    elif ext == "pdf":
      if not data.lstrip().startswith(b"%PDF-") or b"%%EOF" not in data[-2048:]:
        return "is not a complete PDF"
    elif ext in ("json", "ipynb"):
      json.loads(data.decode("utf-8-sig"))
    elif ext == "py":
      ast.parse(data.decode("utf-8-sig"))
    elif ext in ("xml", "svg"):
      ET.fromstring(data)
    elif ext == "csv":
      if not any(any(c.strip() for c in r) for r in csv.reader(io.StringIO(data.decode("utf-8-sig", "replace")))):
        return "has no rows"
    elif ext == "ifc":
      if not data.lstrip().startswith(b"ISO-10303-21") or b"END-ISO-10303-21" not in data[-4096:]:
        return "is not a complete IFC file"
    elif ext == "png":
      if not data.startswith(b"\x89PNG"):
        return "is not a PNG image"
  except (zipfile.BadZipFile, ValueError, SyntaxError, ET.ParseError, RuntimeError, NotImplementedError, OSError) as exc:
    return f"does not open as .{ext} ({type(exc).__name__}: {str(exc)[:160]})"
  return None


class Guard:
  """Checks, backs up and restores one task's deliverables."""

  def __init__(self, session: taskbridge.Session, token: str):
    self.session = session
    self.paths = required_paths(session.instruction, session.workdir)
    self.dirs = output_dirs(session.instruction, session.workdir)
    self.store = f"/var/tmp/.{token}"  # outside every deliverable folder
    self.good: dict[str, str] = {}  # path -> digest of the last valid version
    self.before: dict[str, str] = {}

  async def start(self) -> None:
    """Marks the start time and drops required paths that are really inputs."""
    await self.session.exec(f"mkdir -p {self.store} && touch {self.store}/start && sleep 1.1")
    self.before = await self.digests(self.paths)

  async def digests(self, paths: list[str]) -> dict[str, str]:
    """Returns the sha256 of each path that exists as a regular file."""
    if not paths:
      return {}
    names = " ".join(shlex.quote(p) for p in paths)
    r = await self.session.exec(f'for f in {names}; do [ -f "$f" ] && sha256sum "$f"; done; true', 300)
    out = {}
    for line in r["output"].splitlines():
      digest, _, name = line.partition("  ")
      if re.fullmatch(r"\\?[0-9a-f]{64}", digest):
        out[name] = digest
    return out

  async def created(self) -> list[str]:
    """Files made or changed since the start, for tasks that name no file."""
    roots = " ".join(shlex.quote(d) for d in dict.fromkeys([*self.dirs, self.session.workdir, "/filesystem"]))
    r = await self.session.exec(
        f"find {roots} -xdev -type f -newer {self.store}/start -not -path '*/.*' -not -name '*.pyc'"
        " 2>/dev/null | head -200", 300)
    return [p for p in r["output"].splitlines() if p.startswith("/")]

  async def targets(self) -> list[str]:
    return self.paths or await self.created()

  async def problems(self) -> list[str]:
    """One line per missing, untouched or broken deliverable."""
    targets = await self.targets()
    if not targets:
      return ["No deliverable file has been written yet."]
    now, out = await self.digests(targets), []
    for path in targets:
      if path not in now:
        out.append(f"{path} does not exist.")
      elif self.before.get(path) == now[path]:
        out.append(f"{path} has not been changed since the task started.")
      else:
        said = await self.check(path)
        if said:
          out.append(f"{path} {said}.")
    return out

  async def check(self, path: str) -> str | None:
    r = await self.session.read_result(path)
    if not r.get("ok"):
      return f"cannot be read ({r.get('error')})"
    if r.get("truncated"):
      return None  # too large to open here; its size shows that it is not empty
    import base64
    return problem(path, base64.b64decode(r["content_b64"]))

  async def backup(self) -> None:
    """Copies every valid deliverable whose content changed."""
    targets = await self.targets()
    for path, digest in (await self.digests(targets)).items():
      if self.good.get(path) == digest or self.before.get(path) == digest or await self.check(path):
        continue
      copy = shlex.quote(self.store + path)
      r = await self.session.exec(f"mkdir -p $(dirname {copy}) && cp -p {shlex.quote(path)} {copy} && sha256sum {copy}")
      if r["output"].startswith(digest):  # unchanged while it was copied
        self.good[path] = digest

  async def restore(self) -> list[str]:
    """Puts the last valid version back where a deliverable is broken or gone."""
    now, out = await self.digests(list(self.good)), []
    for path in self.good:
      if path in now and not await self.check(path):
        continue
      await self.put_back(path)
      out.append(path)
    return out

  async def put_back(self, path: str) -> None:
    await self.session.exec(
        f"mkdir -p $(dirname {shlex.quote(path)}) && cp -p {shlex.quote(self.store + path)} {shlex.quote(path)}")

  async def snapshot(self) -> dict[str, str]:
    """Backs up, then returns the digests a read-only phase must preserve."""
    await self.backup()
    return await self.digests(await self.targets())

  async def undo(self, seen: dict[str, str]) -> list[str]:
    """Reverts deliverables that a read-only phase created or changed."""
    out = []
    for path, digest in (await self.digests(await self.targets())).items():
      if seen.get(path) == digest or self.before.get(path) == digest:
        continue
      if path in self.good:
        await self.put_back(path)
      elif path not in seen and path not in self.before:
        await self.session.exec(f"rm -f {shlex.quote(path)}")
      out.append(path)
    for path in seen:
      if path in self.good and path not in await self.digests([path]):
        await self.put_back(path)
        out.append(path)
    return out

  async def clean(self) -> None:
    await self.session.exec(f"rm -rf {self.store}")
