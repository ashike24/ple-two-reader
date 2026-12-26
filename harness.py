# Copyright 2026 Google LLC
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
#
# Modified by Ashik E, 2026: this file started as the official `pi-opus`
# sample. The provider and catalog code is the sample's. The phases, the
# deliverable guard, the ledger and the model proxy are new.

"""Two-Reader: a Pi harness with independent readers and a requirement ledger.

Phases for one task:
  1. readers      two read-only sessions list the requirements separately
  2. compare      Python converts units and compares the lists
  3. adjudicate   a session reopens the sources for rows in dispute
  4. work         one agent makes the deliverables from the merged ledger
  5. recover      missing or broken deliverables send the agent back (max 2)
  6. check        a fresh session tests the files against the ledger
  7. repair       findings go to a repair session (max 2 rounds)

Switches (submission.yaml `env`): RECOVERY, TWO_READER, MARGIN. If an added
phase fails, the task goes on as the base agent would.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import pathlib
import secrets
import shutil
import subprocess
import tempfile
import time
from typing import Any

import delivery
import ledger
import modelproxy
import prompts
import taskbridge

HERE = pathlib.Path(__file__).resolve().parent
# npm ci, from package-lock.json
PI = shutil.which("pi") or str(HERE / "node_modules" / ".bin" / "pi")
CATALOG_TIMEOUT_SEC = 30
STOP_BEFORE_SEC = 90
SETTINGS = {
    "defaultProjectTrust": "never",
    "quietStartup": True,
    "cacheWarming": "streaming",
    "retry": {"maxRetries": 8, "baseDelayMs": 2000, "maxAgentDelayMs": 60000},
    "httpIdleTimeoutMs": 3_600_000,
}
# Request features the Google Cloud route for Claude refuses. pi leaves them
# out, and the Anthropic API works without them too.
COMPAT = {
    "supportsStrictTools": False,
    "supportsMidConvoEffort": False,
    "supportsMidConvoSystemMessages": False,
    "supportsMidConvoToolChanges": False,
}
# Limits for models that Pi's catalog lacks (the Gemini 4 models). `reasoning`
# stays unset: with it Pi sends a token budget, which those models refuse.
UNKNOWN_MODEL = {
    "input": ["text", "image"],
    "contextWindow": 1048576,
    "maxTokens": 65536,
}
MAX_RESTARTS = 2
MAX_REPAIRS = 2
BACKUP_EVERY_SEC = 180


def switch(name: str, default: str = "0") -> bool:
  return os.environ.get(name, default).strip().lower() in ("1", "true", "on", "yes")


def seconds(name: str, default: int) -> int:
  try:
    return max(1, int(os.environ.get(name, default)))
  except ValueError:
    return default


def provider(gemini_url: str) -> tuple[str, dict[str, Any]]:
  """Returns the Pi provider name and its `models.json` entry.

  Args:
    gemini_url: Base URL for Gemini models (the local `ModelProxy`).

  Returns:
    A tuple of `(provider_name, provider_config)`.
  """
  if os.environ.get("ANTHROPIC_BASE_URL"):
    return "anthropic", {
        "baseUrl": os.environ["ANTHROPIC_BASE_URL"],
        "api": "anthropic-messages",
        "apiKey": "$ANTHROPIC_API_KEY",
        "compat": COMPAT,
    }
  if os.environ.get("GOOGLE_GEMINI_BASE_URL"):
    return "google", {
        "baseUrl": gemini_url + "/v1beta",
        "api": "google-generative-ai",
        "apiKey": "$GEMINI_API_KEY",
    }
  return "model", {
      "baseUrl": os.environ["MODEL_BASE_URL"],
      "api": "openai-completions",
      "apiKey": "$MODEL_API_KEY",
  }


def in_catalog(name: str, model: str, env: dict[str, str]) -> bool:
  """Checks whether Pi's built-in model catalog recognizes `model`.

  If the probe hangs beyond `CATALOG_TIMEOUT_SEC` or fails, returns `False` so
  the model is configured explicitly with `UNKNOWN_MODEL` limits.

  Args:
    name: Provider name (`anthropic`, `google`, or `model`).
    model: Model identifier string.
    env: Subprocess environment variables for the Pi CLI probe.

  Returns:
    `True` if `(name, model)` appears in `pi --list-models`, else `False`.
  """
  try:
    out = subprocess.run(
        [PI, "--offline", "--list-models", model],
        env=env,
        capture_output=True,
        text=True,
        timeout=CATALOG_TIMEOUT_SEC,
        check=False,
    ).stdout
  except (subprocess.TimeoutExpired, OSError):
    return False
  return any(line.split()[:2] == [name, model] for line in out.splitlines())


def configure(
    agent_dir: pathlib.Path,
    relay: taskbridge.Relay,
    session: taskbridge.Session,
    env: dict[str, str],
    gemini_url: str,
) -> tuple[str, str]:
  """Writes Pi's model, settings, and MCP configuration files for a task.

  Args:
    agent_dir: Directory where Pi reads its configuration files.
    relay: Local HTTP relay for the task container and its MCP servers.
    session: Active task session.
    env: Environment dictionary passed to Pi subprocesses.
    gemini_url: Base URL for Gemini models.

  Returns:
    A tuple of `(provider_name, model_name)`.
  """
  model = os.environ["MODEL_NAME"]
  name, config = provider(gemini_url)
  models = agent_dir / "models.json"
  # `pi --list-models` reads the provider here
  models.write_text(json.dumps({"providers": {name: config}}))
  if not in_catalog(name, model, env):
    config["models"] = [{"id": model, "name": model, **UNKNOWN_MODEL}]
    models.write_text(json.dumps({"providers": {name: config}}))
  (agent_dir / "settings.json").write_text(json.dumps(SETTINGS))
  servers = {
      s["name"]: {"url": relay.mcp_url(s["name"]), "timeout": 300}
      for s in session.mcp_servers
  }
  (agent_dir / "mcp.json").write_text(json.dumps({"mcpServers": servers}))
  return name, model


class QuotaExhausted(Exception):
  """The model's daily quota is used up, so no phase can go on."""


class Phase:
  """One Pi session: collects its last reply and its token counts."""

  def __init__(self, session: taskbridge.Session, name: str, model: str, final: bool):
    self.session, self.name, self.model, self.final = session, name, model, final
    self.text, self.error = "", ""
    self.calls = self.input = self.output = self.cached = self.tools = 0

  async def on_line(self, line: bytes) -> None:
    try:
      event = json.loads(line)
    except ValueError:
      return
    if not isinstance(event, dict):
      return
    kind, message = event.get("type"), event.get("message") or {}
    if kind == "message_end" and message.get("role") == "assistant":
      if message.get("stopReason") == "error":
        self.error = str(message.get("errorMessage"))[:600]
        await self.session.log(f"{self.name}: model error: {self.error}")
      else:
        self.calls += 1
      text = "\n".join(
          b.get("text", "") for b in message.get("content") or [] if b.get("type") == "text"
      ).strip()
      if text:
        self.text = text
        if self.final:
          self.session.final_message = text
      u = message.get("usage") or {}
      sent = u.get("input", 0) + u.get("cacheRead", 0) + u.get("cacheWrite", 0)
      self.input += sent
      self.output += u.get("output", 0)
      self.cached += u.get("cacheRead", 0)
      await self.session.usage(
          self.model, input_tokens=sent, output_tokens=u.get("output", 0), cache_read_tokens=u.get("cacheRead", 0)
      )
    elif kind == "tool_execution_start":
      self.tools += 1
      await self.session.log(f"{self.name}: {event.get('toolName')} {json.dumps(event.get('args'))[:300]}")
    elif kind in ("auto_retry_start", "compaction_start"):
      await self.session.log(f"{self.name}: {kind} {json.dumps(event)[:300]}")


class Task:
  """Runs the phases of one task."""

  def __init__(self, session: taskbridge.Session, relay: taskbridge.Relay, proxy: modelproxy.ModelProxy,
               home: pathlib.Path):
    self.session, self.relay, self.proxy, self.home = session, relay, proxy, home
    total = seconds("TOTAL_SEC", 16200)
    left = session.time_left()
    self.total = total if left is None else min(total, max(left - STOP_BEFORE_SEC, left * 0.75))
    self.end = time.monotonic() + self.total
    self.phases: list[dict[str, Any]] = []
    self.guard = delivery.Guard(session, "trh-" + secrets.token_hex(6))
    self.provider = self.model = ""
    self.env: dict[str, str] = {}

  def left(self) -> float:
    return self.end - time.monotonic()

  async def setup(self) -> None:
    agent_dir = self.home / "agent"
    agent_dir.mkdir()
    self.env = self.relay.env()
    self.env.update(
        PI_CODING_AGENT_DIR=str(agent_dir),
        PI_OFFLINE="1",
        PI_SKIP_VERSION_CHECK="1",
        PI_TELEMETRY="0",
        NODE_NO_WARNINGS="1",
        TASK_WORKDIR=self.session.workdir,
    )
    self.provider, self.model = await asyncio.to_thread(
        configure, agent_dir, self.relay, self.session, self.env, self.proxy.url
    )

  async def pi(self, name: str, prompt: str, budget: float, *, tools: str = "all", note: str = "",
               final: bool = False) -> Phase:
    """Runs one fresh Pi session. `tools` is all, read or none."""
    if self.proxy.daily.is_set():
      raise QuotaExhausted()
    budget = max(min(budget, self.left()), 1)
    work = self.home / f"work-{name}"
    work.mkdir(exist_ok=True)
    argv = [PI, "--print", "--mode", "json", "--no-session", "-nc", "-ns", "-np", "-na"]
    if tools == "none":
      argv += ["-nt", "--no-mcp"]
    else:
      argv += ["-e", str(HERE / "task-tools.ts")]
      if tools == "read":  # leaving them unregistered would expose Pi's own
        argv += ["--exclude-tools", "write,edit"]
    argv += ["--provider", self.provider, "--model", self.model]
    if self.provider == "anthropic":
      argv += ["--thinking", "max"]
    argv += ["--append-system-prompt",
             prompts.SYSTEM.format(workdir=self.session.workdir, minutes=int(budget // 60)) + note]
    phase, begun, stopped = Phase(self.session, name, self.model, final), time.monotonic(), False
    code: int | None = None
    try:
      done = await asyncio.wait_for(
          taskbridge.run_process(argv, self.session, env=self.env, cwd=str(work), on_line=phase.on_line,
                                 stdin=prompt.encode(), stop_before_sec=STOP_BEFORE_SEC, log_prefix=f"{name}: "),
          budget,
      )
      code, stopped = done.code, done.stopped
    except asyncio.TimeoutError:
      stopped = True
    record = {
        "phase": name, "sec": round(time.monotonic() - begun), "calls": phase.calls, "tools": phase.tools,
        "input": phase.input, "output": phase.output, "cached": phase.cached, "exit": code, "stopped": stopped,
    }
    self.phases.append(record)
    await self.session.log("TRH_PHASE " + json.dumps(record))
    if self.proxy.daily.is_set():
      raise QuotaExhausted()
    return phase

  async def looking(self, name: str, prompt: str, budget: float, note: str = "") -> Phase:
    """A read-only session. Deliverables it touches are put back."""
    seen = await self.guard.snapshot()
    try:
      return await self.pi(name, prompt, budget, tools="read", note=note)
    finally:
      if not self.session.cancelled.is_set():
        changed = await self.guard.undo(seen)
        if changed:
          await self.session.log(f"{name}: reverted changes to {changed}")

  async def read(self) -> tuple[list[dict[str, Any]], list[str]]:
    """Readers, comparison and adjudication. Returns (ledger rows, findings)."""
    share = self.total * 0.15
    ask = {k: prompts.READER.format(style=prompts.STYLE[k], instruction=self.session.instruction) for k in "ab"}
    seen = await self.guard.snapshot()
    got = await asyncio.gather(
        *(self.pi(f"reader_{k}", ask[k], share * 0.65, tools="read") for k in "ab"), return_exceptions=True
    )
    changed = await self.guard.undo(seen)
    if changed:
      await self.session.log(f"readers: reverted changes to {changed}")
    for g in got:
      if isinstance(g, (QuotaExhausted, taskbridge.Cancelled)):
        raise g
    lists = [ledger.parse(g.text) if isinstance(g, Phase) else ([], []) for g in got]
    if not (lists[0][0] and lists[1][0]):
      # One reader is no check on the other, but its list is still useful.
      await self.session.log(f"readers: rows a={len(lists[0][0])} b={len(lists[1][0])}; no comparison is possible")
    (a, found_a), (b, found_b) = lists
    findings = list(dict.fromkeys(found_a + found_b))
    extra = await self.match(a, b) if a and b else []
    entries = ledger.compare(a, b, extra)
    open_rows = ledger.disputes(entries) if a and b else []
    if open_rows:
      ask_rows = [{k: e[k] for k in ("id", "status", "differs", "a", "b")} for e in open_rows]
      try:
        judge = await self.looking(
            "adjudicator",
            prompts.ADJUDICATOR.format(rows=json.dumps(ask_rows, ensure_ascii=False),
                                       instruction=self.session.instruction),
            share * 0.35,
        )
        ledger.rule(entries, ledger.extract_json(judge.text))
      except (QuotaExhausted, taskbridge.Cancelled):
        raise
      except Exception as exc:  # pylint: disable=broad-exception-caught
        await self.session.log(f"adjudicator failed, both readings are kept: {type(exc).__name__}: {exc}")
    await self.session.log("TRH_LEDGER " + json.dumps(ledger.stats(entries)))
    return ledger.merge(entries, switch("MARGIN")), findings

  async def match(self, a: list[dict[str, Any]], b: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """One short call that pairs rows the text comparison could not pair."""
    _, only_a, only_b = ledger.pair(a, b)
    if not only_a or not only_b:
      return []
    short = lambda rows, ids: [{"i": i, **{k: rows[i][k] for k in ("requirement", "value", "units", "source")}} for i in ids]
    try:
      reply = await self.pi(
          "matcher",
          prompts.MATCHER.format(a=json.dumps(short(a, only_a), ensure_ascii=False),
                                 b=json.dumps(short(b, only_b), ensure_ascii=False)),
          300, tools="none",
      )
      data = ledger.extract_json(reply.text)
      data = data.get("pairs") if isinstance(data, dict) else data
      return [(int(p[0]), int(p[1])) for p in data or [] if isinstance(p, list) and len(p) == 2]
    except (QuotaExhausted, taskbridge.Cancelled):
      raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
      await self.session.log(f"matcher failed: {type(exc).__name__}: {exc}")
      return []

  @contextlib.asynccontextmanager
  async def backups(self):
    """Backs up valid deliverables while an agent that may edit them runs."""

    async def loop():
      while True:
        await asyncio.sleep(BACKUP_EVERY_SEC)
        with contextlib.suppress(taskbridge.TaskError):
          await self.guard.backup()

    task = asyncio.create_task(loop())
    try:
      yield
    finally:
      task.cancel()
      with contextlib.suppress(asyncio.CancelledError, Exception):
        await task

  async def settle(self) -> list[str]:
    """Backs up what is valid, restores what broke, returns open problems."""
    await self.guard.backup()
    restored = await self.guard.restore()
    if restored:
      await self.session.log(f"recovery: restored {restored}")
    return await self.guard.problems()

  async def recover(self, context: str, reserve: float) -> None:
    """Sends the agent back while a deliverable is missing or broken."""
    for attempt in range(1, MAX_RESTARTS + 1):
      issues = await self.settle()
      if not issues or self.left() < 120:
        break
      await self.session.log(f"recovery: restart {attempt}: {issues}")
      budget = max(self.left() - reserve, self.left() * 0.6)
      async with self.backups():
        await self.pi(
            f"restart_{attempt}",
            prompts.RESTART.format(issues="\n".join(f"- {i}" for i in issues), minutes=int(budget // 60),
                                   context=context),
            budget, final=True,
        )
    left_over = await self.settle()
    await self.session.log("TRH_DELIVERY " + json.dumps({"problems": left_over, "paths": self.guard.paths}))

  async def run(self) -> str:
    await self.setup()
    recovery, two, margin = switch("RECOVERY", "1"), switch("TWO_READER"), switch("MARGIN")
    await self.session.log("TRH_START " + json.dumps(
        {"recovery": recovery, "two_reader": two, "margin": margin, "model": self.model, "total_sec": int(self.total)}))
    await self.guard.start()
    rows: list[dict[str, Any]] = []
    findings: list[str] = []
    if two:
      try:
        rows, findings = await self.read()
      except (QuotaExhausted, taskbridge.Cancelled):
        raise
      except Exception as exc:  # pylint: disable=broad-exception-caught
        await self.session.log(f"readers failed, going on as the base agent: {type(exc).__name__}: {exc}")
    context = self.session.instruction
    if rows or findings:
      context += "\n\n" + prompts.LEDGER.format(
          rows=json.dumps(rows, ensure_ascii=False, indent=0), findings=json.dumps(findings, ensure_ascii=False))
    if margin:
      context += "\n\n" + prompts.MARGIN
    reserve = self.total * 0.25 if two else self.total * 0.1
    note = prompts.DRAFT_FIRST if recovery else ""
    async with self.backups():
      worker = await self.pi("worker", context, self.left() - reserve, note=note, final=True)
    if not worker.calls and not recovery:
      raise RuntimeError(f"the model never answered: {worker.error}")
    if recovery:
      await self.recover(context, reserve)
    if two and rows:
      try:
        await self.verify(rows, context)
      except (QuotaExhausted, taskbridge.Cancelled):
        raise
      except Exception as exc:  # pylint: disable=broad-exception-caught
        await self.session.log(f"checker failed, the work stands: {type(exc).__name__}: {exc}")
    if not any(p["calls"] for p in self.phases):
      raise RuntimeError(f"the model never answered: {worker.error}")
    return self.session.final_message or "(stopped without a final message)"

  async def verify(self, rows: list[dict[str, Any]], context: str) -> None:
    """Checks the files against the ledger in a fresh session, then repairs."""
    for round_no in range(1, MAX_REPAIRS + 1):
      if self.left() < 300:
        return
      files = await self.guard.targets()
      checker = await self.looking(
          f"checker_{round_no}",
          prompts.CHECKER.format(rows=json.dumps(rows, ensure_ascii=False, indent=0), files="\n".join(files),
                                 instruction=self.session.instruction),
          self.left() * 0.4,
      )
      data = ledger.extract_json(checker.text)
      failures = data.get("failures") if isinstance(data, dict) else None
      if not isinstance(failures, list):
        await self.session.log(f"checker {round_no}: no usable report")
        return
      await self.session.log("TRH_CHECK " + json.dumps(
          {"round": round_no, "failures": len(failures), "ids": [str(f.get("id"))[:12] for f in failures if isinstance(f, dict)]}))
      if not failures:
        return
      before = self.session.final_message
      async with self.backups():
        await self.pi(
            f"repair_{round_no}",
            prompts.REPAIR.format(failures=json.dumps(failures, ensure_ascii=False, indent=0), context=context),
            self.left() * (0.6 if round_no < MAX_REPAIRS else 0.9), final=True,
        )
      if not self.session.final_message:
        self.session.final_message = before
      await self.settle()

  async def close(self) -> None:
    total = {k: sum(p[k] for p in self.phases) for k in ("sec", "calls", "input", "output", "cached")}
    await self.session.log("TRH_TOTAL " + json.dumps({**total, "proxy": dict(self.proxy.counts)}))


async def solve(session: taskbridge.Session) -> str:
  """Runs one task and returns the final message."""
  with tempfile.TemporaryDirectory(
      prefix="pi-", dir=os.environ.get("HOME") or None, ignore_cleanup_errors=True
  ) as scratch, modelproxy.ModelProxy(
      os.environ.get("GOOGLE_GEMINI_BASE_URL", ""), os.environ.get("THINKING_LEVEL", "")
  ) as proxy:
    async with taskbridge.Relay(session) as relay:
      task = Task(session, relay, proxy, pathlib.Path(scratch))
      try:
        return await task.run()
      except QuotaExhausted:
        # The lab workflow reads this marker and records the task as pending.
        await session.log("TRH_QUOTA_DAILY")
        with contextlib.suppress(taskbridge.TaskError, taskbridge.Cancelled):
          await task.settle()
        if not any(p["calls"] for p in task.phases):
          raise RuntimeError("the model's daily quota was exhausted before any reply") from None
        return session.final_message or "(stopped: the model's daily quota is used up)"
      finally:
        with contextlib.suppress(Exception):
          await task.close()
        if not session.cancelled.is_set():
          with contextlib.suppress(Exception):
            await task.guard.clean()
