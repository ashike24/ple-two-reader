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
"""Local proxy between Pi and the Gemini API.

Pi 1.1.0 does not retry an error whose text says "quota exceeded", which is
what a per-minute limit returns. This proxy waits such limits out, retries
server errors, and tells the harness when a daily quota is used up. It forwards
only to the evaluator's model URL and only the declared model's requests.
"""

from __future__ import annotations

import collections
import http.server
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request

FIRST_BYTE_SEC = 600
MAX_WAIT_SEC = 1500  # total time one request may spend waiting on limits
MAX_SERVER_ERRORS = 12
_HOP = {"host", "content-length", "connection", "transfer-encoding", "accept-encoding", "proxy-connection", "keep-alive"}


def read_limits(body: bytes) -> dict:
  """Reads {daily, delay, rpm, tokens} out of a 429 body."""
  out = {"daily": False, "delay": None, "rpm": None, "tokens": None}
  try:
    details = json.loads(body)
    details = (details[0] if isinstance(details, list) else details)["error"].get("details") or []
  except (ValueError, KeyError, TypeError, IndexError, AttributeError):
    return out
  for d in details:
    if not isinstance(d, dict):
      continue
    m = re.fullmatch(r"([\d.]+)s", str(d.get("retryDelay") or ""))
    if m:
      out["delay"] = float(m.group(1))
    for v in d.get("violations") or []:
      name, value = str(v.get("quotaId") or ""), str(v.get("quotaValue") or "")
      if "PerDay" in name:
        out["daily"] = True
      elif "PerMinute" in name and value.isdigit():
        out["tokens" if "Token" in name else "rpm"] = int(value)
  return out


class ModelProxy:
  """Threaded HTTP proxy. `daily` is set once a daily quota is exhausted."""

  def __init__(self, upstream: str, thinking: str = ""):
    self.upstream, self.thinking = upstream.rstrip("/"), thinking
    self.daily = threading.Event()
    self.closed = threading.Event()
    self.rpm: int | None = None
    self.starts: collections.deque[float] = collections.deque()
    self.lock = threading.Lock()
    self.counts = collections.Counter()
    self.url = ""
    self._server = None

  def __enter__(self) -> ModelProxy:
    proxy = self

    class Handler(http.server.BaseHTTPRequestHandler):
      protocol_version = "HTTP/1.1"

      def do_POST(self):  # pylint: disable=invalid-name
        proxy.handle(self)

      def log_message(self, *args):  # no request lines in the log
        pass

    self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    self._server.daemon_threads = True
    threading.Thread(target=self._server.serve_forever, daemon=True).start()
    self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
    return self

  def __exit__(self, *exc) -> None:
    self.closed.set()
    self._server.shutdown()
    self._server.server_close()

  def _pace(self) -> None:
    """Spaces requests once the server has said what its limit is."""
    while not self.closed.is_set():
      with self.lock:
        now = time.monotonic()
        while self.starts and now - self.starts[0] > 61:
          self.starts.popleft()
        if not self.rpm or len(self.starts) < self.rpm:
          self.starts.append(now)
          return
        wait = 61 - (now - self.starts[0])
      self.closed.wait(max(wait, 0.1))

  def _body(self, body: bytes) -> bytes:
    if not self.thinking:
      return body
    try:
      data = json.loads(body)
      data.setdefault("generationConfig", {})["thinkingConfig"] = {"thinkingLevel": self.thinking}
      return json.dumps(data).encode()
    except (ValueError, AttributeError, TypeError):
      return body

  def handle(self, h) -> None:
    body = self._body(h.rfile.read(int(h.headers.get("Content-Length") or 0)))
    headers = {k: v for k, v in h.headers.items() if k.lower() not in _HOP}
    status, out_headers, payload = 503, {}, b"{}"
    waited, errors, token_hits = 0.0, 0, 0
    while not self.closed.is_set():
      if self.daily.is_set():
        status, payload = 429, b'{"error":{"code":429,"message":"daily quota exceeded","status":"RESOURCE_EXHAUSTED"}}'
        break
      self._pace()
      self.counts["requests"] += 1
      req = urllib.request.Request(self.upstream + h.path, data=body, headers=headers, method="POST")
      try:
        with urllib.request.urlopen(req, timeout=FIRST_BYTE_SEC) as r:
          self._stream(h, r)
        return
      except _ClientGone:
        return
      except urllib.error.HTTPError as exc:
        status, out_headers, payload = exc.code, dict(exc.headers), exc.read()
      except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as exc:
        status, payload = 503, json.dumps({"error": {"code": 503, "message": f"service unavailable: {type(exc).__name__}"}}).encode()
      self.counts[f"http_{status}"] += 1
      if status == 429:
        limits = read_limits(payload)
        if limits["daily"]:
          self.daily.set()
          continue
        if limits["rpm"]:
          self.rpm = limits["rpm"]
        if limits["tokens"]:
          token_hits += 1
          if token_hits >= 4:
            # One request larger than the per-minute token limit never passes.
            # Pi compacts its history when it reads this message.
            status = 400
            payload = json.dumps({"error": {"code": 400, "status": "INVALID_ARGUMENT", "message":
                f"The input token count exceeds the maximum number of tokens allowed ({limits['tokens']})."}}).encode()
            break
        delay = min((limits["delay"] or 15) + 1, 120)
      elif status >= 500:
        errors += 1
        delay = min(2 ** errors, 60)
        if errors > MAX_SERVER_ERRORS:
          break
      else:
        break
      waited += delay
      if waited > MAX_WAIT_SEC:
        break
      self.counts["waited_sec"] += int(delay)
      self.closed.wait(delay)
    try:
      h.send_response(status)
      h.send_header("Content-Type", out_headers.get("Content-Type", "application/json"))
      h.send_header("Content-Length", str(len(payload)))
      h.end_headers()
      h.wfile.write(payload)
    except OSError:
      pass

  def _stream(self, h, r) -> None:
    """Copies a successful reply, passing each piece on as it arrives."""
    first = r.read1(65536)  # an upstream failure before this point is retried
    try:
      h.send_response(r.status)
      h.send_header("Content-Type", r.headers.get("Content-Type", "application/json"))
      h.send_header("Transfer-Encoding", "chunked")
      h.end_headers()
      piece = first
      while piece:
        h.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
        h.wfile.flush()
        try:
          piece = r.read1(65536)
        except (OSError, ValueError) as exc:
          # Close without the last chunk: Pi sees a broken stream and retries.
          h.close_connection = True
          raise _ClientGone() from exc
      h.wfile.write(b"0\r\n\r\n")
    except OSError as exc:
      h.close_connection = True
      raise _ClientGone() from exc


class _ClientGone(Exception):
  """The reply has started, so this request cannot be retried here."""
