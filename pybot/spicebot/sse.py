"""Server-Sent Events reader thread with reconnect and backoff."""
from __future__ import annotations

import codecs
import json
import logging
import queue
import threading
import time

import requests

log = logging.getLogger("spicebot.sse")

CONNECTED = "__connected__"
DISCONNECTED = "__disconnected__"


class SseClient(threading.Thread):
    """Puts (event_name, data, local_receive_time) tuples on `out`."""

    def __init__(self, base_url: str, api_key: str, out: "queue.Queue[tuple[str, object, float]]"):
        super().__init__(name="sse", daemon=True)
        self.url = base_url.rstrip("/") + "/stream"
        self.key = api_key
        self.out = out
        self._halt = threading.Event()
        self._resp: requests.Response | None = None

    def stop(self) -> None:
        self._halt.set()
        resp = self._resp
        if resp is not None:
            try:
                resp.close()
            except Exception:  # noqa: BLE001 - best effort on shutdown
                pass

    def run(self) -> None:
        backoff = 1.0
        while not self._halt.is_set():
            wait = backoff
            try:
                with requests.get(self.url, stream=True, timeout=(5, 45), headers={
                        "X-Api-Key": self.key, "Accept": "text/event-stream",
                        "User-Agent": "spicebot/1.0"}) as r:
                    if r.status_code != 200:
                        retry = r.headers.get("Retry-After")
                        wait = max(backoff, float(retry)) if retry else backoff
                        log.warning("stream refused: HTTP %s %s", r.status_code, r.text[:160])
                    else:
                        self._resp = r
                        backoff = 1.0
                        wait = 0.5
                        log.info("event stream connected")
                        self.out.put((CONNECTED, None, time.time()))
                        self._read(r)
            except Exception as e:  # noqa: BLE001 - any failure: reconnect, never lose the stream
                if not self._halt.is_set():
                    log.warning("stream error: %s: %s", type(e).__name__, e)
            finally:
                self._resp = None
            if self._halt.is_set():
                break
            self.out.put((DISCONNECTED, None, time.time()))
            time.sleep(wait)
            backoff = min(backoff * 2, 15.0)

    def _read(self, r: requests.Response) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        buf = ""
        event: str | None = None
        data_lines: list[str] = []
        # chunk_size=None yields each HTTP chunk as soon as it arrives.
        for chunk in r.iter_content(chunk_size=None):
            if self._halt.is_set():
                return
            if not chunk:
                continue
            buf += decoder.decode(chunk)
            while True:
                nl = buf.find("\n")
                if nl < 0:
                    break
                line = buf[:nl].rstrip("\r")
                buf = buf[nl + 1:]
                if line == "":
                    if data_lines:
                        self._dispatch(event or "message", "\n".join(data_lines))
                    event, data_lines = None, []
                elif line.startswith(":"):
                    continue
                else:
                    field, _, value = line.partition(":")
                    if value.startswith(" "):
                        value = value[1:]
                    if field == "event":
                        event = value
                    elif field == "data":
                        data_lines.append(value)

    def _dispatch(self, name: str, raw: str) -> None:
        try:
            data = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            log.debug("bad %s payload: %.120s", name, raw)
            return
        self.out.put((name, data, time.time()))
