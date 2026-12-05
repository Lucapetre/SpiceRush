"""JSON match transport and a leased HTTP queue for distributed evolution."""
from __future__ import annotations

import copy
from collections import deque
from dataclasses import asdict, dataclass
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from .engine import GameConfig, MapData
from .maps import REPO, load_map
from .match import AgentSpec, run_match

PROTOCOL_VERSION = 1
MAX_BODY = 8 * 1024 * 1024
TOKEN_ENV = "SPICERUSH_TRAINING_TOKEN"


def source_manifest() -> dict[str, str]:
    paths = [path for folder in ("pybot/spicesim", "pybot/spicebot") for path in (REPO / folder).glob("*.py")]
    paths += [REPO / "playbot" / f"{name}.py" for name in
              ("bot", "bot_v1", "bot_v2", "bot_v3", "bot_v4", "bot_evo", "strategy_common")]
    # Git may check out CRLF on Windows. Line endings do not change game logic.
    return {path.relative_to(REPO).as_posix(): hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for path in sorted(paths)}


def runtime_signature() -> dict:
    return {"protocol": PROTOCOL_VERSION, "python": list(sys.version_info[:2]), "sources": source_manifest()}


def make_payload(roster: list[dict], scenario: dict) -> dict:
    """Send model values and map contents, never coordinator filesystem paths."""
    return {"roster": [{"name": row["name"], "kind": row["kind"], "params": copy.deepcopy(row["params"])}
                       for row in roster],
            "scenario": copy.deepcopy(scenario), "map": asdict(load_map(scenario["map_spec"]))}


def execute_payload(payload: dict) -> dict:
    scenario = payload["scenario"]
    try:
        roster = payload["roster"]
        if len(roster) != 20 or len({row["name"] for row in roster}) != 20:
            raise ValueError("a training match requires 20 distinct team names")
        if sum(row["kind"] == "weak" for row in roster) > 5:
            raise ValueError("a training match allows at most five deliberately weak bots")
        game_map = MapData(**payload["map"])
        if len(game_map.stores) != 40:
            raise ValueError("a training map requires exactly 40 outposts")
        specs = []
        with tempfile.TemporaryDirectory(prefix="spicerush-match-") as directory:
            for i, row in enumerate(roster):
                if row["kind"] == "evo":
                    # Index-only names keep all writes inside our temporary directory.
                    path = Path(directory) / f"model-{i:02d}.json"
                    path.write_text(json.dumps({**row["params"], "name": row["name"]}), encoding="utf-8")
                    spec = AgentSpec("evo", genome=str(path), name=row["name"])
                elif row["kind"] in ("spice", "weak"):
                    spec = AgentSpec(row["kind"], dict(row["params"]), name=row["name"])
                else:
                    raise ValueError(f"unsupported training bot: {row['kind']}")
                specs.append(spec)
            import random
            random.Random(scenario["seed"]).shuffle(specs)
            result = run_match(game_map, GameConfig(**scenario["config"]), specs, seed=scenario["seed"])
        return {**scenario, **result.to_json()}
    except Exception as error:  # noqa: BLE001
        return {**scenario, "error": f"{type(error).__name__}: {error}"}


def validate_result(payload: dict, result: dict) -> None:
    if not isinstance(result, dict):
        raise ValueError("result must be a JSON object")
    if any(result.get(key) != value for key, value in payload["scenario"].items()):
        raise ValueError("result belongs to a different match")
    if "error" in result:
        if not isinstance(result["error"], str) or not result["error"]:
            raise ValueError("invalid match error")
        return
    teams = result.get("teams", [])
    expected = {row["name"] for row in payload["roster"]}
    if len(teams) != len(expected) or {team["team"] for team in teams} != expected:
        raise ValueError("result team names do not match the population")
    if result.get("map") != payload["map"]["name"] or not math.isfinite(result.get("wall_s", math.inf)):
        raise ValueError("invalid result map or duration")
    stores = {store["name"] for store in payload["map"]["stores"]}
    awarded = set()
    previous_score = math.inf
    for rank, team in enumerate(teams, 1):
        for key in ("score", "balance", "revenue", "inventory_value", "refund_value", "paid_auction"):
            if type(team.get(key)) is not int or team[key] < 0:
                raise ValueError(f"invalid monetary field: {key}")
        if team["score"] != team["balance"] + team["inventory_value"] + team["refund_value"]:
            raise ValueError("net worth does not match its components")
        owned = team.get("stores")
        if not isinstance(owned, list) or not all(isinstance(store, str) for store in owned):
            raise ValueError("invalid owned stores")
        if (len(owned) != len(set(owned)) or not set(owned) <= stores or awarded.intersection(owned)
                or len(owned) > payload["scenario"]["config"]["max_stores"]):
            raise ValueError("invalid or duplicate store awards")
        if type(team.get("dnq")) is not bool or team["dnq"] != (not owned):
            raise ValueError("invalid qualification status")
        if type(team.get("rank")) is not int or team["rank"] != rank or team["score"] > previous_score:
            raise ValueError("invalid leaderboard order")
        awarded.update(owned)
        previous_score = team["score"]


@dataclass
class Job:
    payload: dict
    state: str = "pending"
    attempts: int = 0
    worker: str | None = None
    lease: str | None = None
    deadline: float = 0


class JobQueue:
    def __init__(self, signature: dict, lease_seconds: float = 90, max_attempts: int = 3, clock=time.monotonic):
        if not math.isfinite(lease_seconds) or lease_seconds <= 0 or max_attempts < 1:
            raise ValueError("lease duration and maximum attempts must be positive")
        self.signature, self.lease_seconds, self.max_attempts = signature, lease_seconds, max_attempts
        self.clock = clock
        self.condition = threading.Condition()
        self.jobs: dict[str, Job] = {}
        self.pending = deque()
        self.completed = deque()
        self.workers: dict[str, dict] = {}
        self.closed = False
        self.last_contact = self.clock()

    def register(self, name: str, signature: dict) -> dict:
        if signature != self.signature:
            raise ValueError("Worker runtime mismatch: use identical source code and Python major.minor version")
        if not isinstance(name, str) or not name.strip() or len(name) > 100:
            raise ValueError("worker name must contain 1-100 characters")
        with self.condition:
            worker_id = secrets.token_hex(12)
            self.workers[worker_id] = {"name": name, "last_seen": self.clock(), "completed": 0}
            self.last_contact = self.clock()
            return {"worker_id": worker_id, "lease_seconds": self.lease_seconds}

    def add(self, payloads: list[dict]) -> set[str]:
        with self.condition:
            if self.closed:
                raise ValueError("coordinator is closed")
            ids = set()
            for payload in payloads:
                job_id = secrets.token_hex(12)
                self.jobs[job_id] = Job(copy.deepcopy(payload))
                self.pending.append(job_id)
                ids.add(job_id)
            self.last_contact = self.clock()
            self.condition.notify_all()
            return ids

    def _touch(self, worker_id: str) -> None:
        if worker_id not in self.workers:
            raise LookupError("Unknown worker; restart the worker after restarting the coordinator")
        self.last_contact = self.workers[worker_id]["last_seen"] = self.clock()

    def _finish(self, job_id: str, result: dict) -> None:
        job = self.jobs[job_id]
        worker = self.workers.get(job.worker, {})
        result = copy.deepcopy(result)
        result["execution"] = {"job_id": job_id, "worker": worker.get("name"), "worker_id": job.worker,
                               "attempt": job.attempts}
        job.state = "done"
        worker["completed"] = worker.get("completed", 0) + 1
        self.completed.append(result)
        self.condition.notify_all()

    def _retry(self, job_id: str, error: str) -> None:
        job = self.jobs[job_id]
        if job.attempts >= self.max_attempts:
            self._finish(job_id, {**job.payload["scenario"], "error": f"Failed after {job.attempts} attempts: {error}"})
        else:
            job.state, job.worker, job.lease = "pending", None, None
            self.pending.append(job_id)
            self.condition.notify_all()

    def _expire(self) -> None:
        for job_id, job in self.jobs.items():
            if job.state == "leased" and job.deadline <= self.clock():
                self._retry(job_id, "worker lease expired")

    def claim(self, worker_id: str) -> dict:
        with self.condition:
            self._touch(worker_id)
            self._expire()
            if self.closed:
                return {"status": "finished"}
            if not self.pending:
                return {"status": "wait"}
            job_id = self.pending.popleft()
            job = self.jobs[job_id]
            job.state, job.worker, job.lease = "leased", worker_id, secrets.token_hex(16)
            job.attempts += 1
            job.deadline = self.clock() + self.lease_seconds
            return {"status": "job", "job_id": job_id, "lease_id": job.lease,
                    "payload": copy.deepcopy(job.payload)}

    def heartbeat(self, worker_id: str, leases: list[dict]) -> dict:
        with self.condition:
            self._touch(worker_id)
            self._expire()
            valid = {}
            for lease in leases:
                job = self.jobs.get(lease["job_id"])
                current = (not self.closed and job is not None and job.state == "leased"
                           and job.worker == worker_id and job.lease == lease["lease_id"])
                valid[lease["job_id"]] = current
                if current:
                    job.deadline = self.clock() + self.lease_seconds
            return {"valid": valid}

    def submit(self, worker_id: str, job_id: str, lease_id: str, result: dict) -> dict:
        with self.condition:
            self._touch(worker_id)
            self._expire()
            job = self.jobs.get(job_id)
            if job is None or job.worker != worker_id or job.lease != lease_id:
                return {"status": "stale"}
            if job.state == "done":
                return {"status": "accepted", "duplicate": True}
            if job.state != "leased" or self.closed:
                return {"status": "stale"}
            try:
                validate_result(job.payload, result)
                if "error" in result:
                    raise ValueError(result["error"])
            except (ValueError, KeyError, TypeError) as error:
                self._retry(job_id, str(error))
                return {"status": "retry"}
            self._finish(job_id, result)
            return {"status": "accepted", "duplicate": False}

    def take(self, timeout: float = 1) -> dict | None:
        with self.condition:
            self._expire()
            if not self.completed:
                self.condition.wait(timeout)
                self._expire()
            return self.completed.popleft() if self.completed else None

    def stats(self) -> dict:
        with self.condition:
            return {"pending": sum(job.state == "pending" for job in self.jobs.values()),
                    "running": sum(job.state == "leased" for job in self.jobs.values()),
                    "completed": sum(job.state == "done" for job in self.jobs.values()),
                    "retries": sum(max(0, job.attempts - 1) for job in self.jobs.values()),
                    "workers": [{"id": worker_id, "name": worker["name"], "completed": worker["completed"],
                                 "last_seen_seconds": round(self.clock() - worker["last_seen"], 1)}
                                for worker_id, worker in self.workers.items()]}

    def finish(self) -> None:
        with self.condition:
            self.closed = True
            self.condition.notify_all()


class RemoteError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Client:
    def __init__(self, url: str, token: str, timeout: float = 5):
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.query or parsed.fragment:
            raise ValueError("coordinator must be an HTTP(S) URL")
        self.url, self.token, self.timeout = url.rstrip("/"), token, timeout
        self.opener = build_opener(ProxyHandler({}))

    def call(self, endpoint: str, body: dict | None = None) -> dict:
        request = Request(self.url + endpoint, method="GET" if body is None else "POST",
                          headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
                          data=None if body is None else json.dumps(body, allow_nan=False).encode())
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                return json.loads(response.read(MAX_BODY + 1))
        except HTTPError as error:
            try:
                raw = error.read(MAX_BODY).decode("utf-8", errors="replace")
            finally:
                error.close()
            try:
                message = json.loads(raw)["error"]
            except (ValueError, KeyError, TypeError):
                message = raw[:500]
            raise RemoteError(error.code, message) from error


class Coordinator:
    def __init__(self, host: str, port: int, token: str, lease_seconds: float = 90,
                 max_attempts: int = 3, worker_timeout: float = 300, shutdown_grace: float = 1):
        if not token:
            raise ValueError("remote training requires a shared token")
        self.token, self.worker_timeout, self.shutdown_grace = token, worker_timeout, shutdown_grace
        self.queue = JobQueue(runtime_signature(), lease_seconds, max_attempts)
        self.local_stop = threading.Event()
        self.local_thread = None
        self.local_error = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def setup(self):
                super().setup()
                self.connection.settimeout(10)

            def reply(self, status, value):
                encoded = json.dumps(value, allow_nan=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def authenticated(self):
                expected = f"Bearer {owner.token}".encode()
                actual = self.headers.get("Authorization", "").encode()
                if not hmac.compare_digest(expected, actual):
                    self.reply(401, {"error": "Invalid training token"})
                    return False
                return True

            def do_GET(self):
                if self.authenticated():
                    self.reply(200, owner.queue.stats()) if self.path == "/status" else self.reply(404, {"error": "Not found"})

            def do_POST(self):
                if not self.authenticated():
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_BODY:
                        self.reply(413, {"error": "Invalid request size"})
                        return
                    body = json.loads(self.rfile.read(length))
                    if self.path == "/register":
                        if body["signature"] != owner.queue.signature:
                            self.reply(409, {"error": "Worker runtime mismatch: copy the same code and use the same Python major.minor version"})
                            return
                        result = owner.queue.register(body["name"], body["signature"])
                    elif self.path == "/claim":
                        result = owner.queue.claim(body["worker_id"])
                    elif self.path == "/heartbeat":
                        result = owner.queue.heartbeat(body["worker_id"], body["leases"])
                    elif self.path == "/result":
                        result = owner.queue.submit(body["worker_id"], body["job_id"], body["lease_id"], body["result"])
                    else:
                        self.reply(404, {"error": "Not found"})
                        return
                    self.reply(200, result)
                except (ValueError, TypeError, KeyError) as error:
                    self.reply(400, {"error": str(error)})
                except LookupError as error:
                    self.reply(404, {"error": str(error)})

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        local_host = "127.0.0.1" if host in ("", "0.0.0.0") else host
        self.url = f"http://{local_host}:{self.server.server_port}"

    def __enter__(self):
        self.thread.start()
        return self

    def start_local_workers(self, workers: int) -> None:
        from .worker import run_worker

        def run():
            try:
                run_worker(self.url, self.token, workers, "coordinator-local", stop=self.local_stop, quiet=True)
            except Exception as error:  # noqa: BLE001
                self.local_error = error

        self.local_thread = threading.Thread(target=run, daemon=True)
        self.local_thread.start()

    def results(self, payloads: list[dict]):
        waiting = self.queue.add(payloads)
        while waiting:
            if self.local_error is not None:
                raise RuntimeError(f"Local training worker failed: {self.local_error}") from self.local_error
            result = self.queue.take()
            if result is None:
                if time.monotonic() - self.queue.last_contact > self.worker_timeout:
                    raise TimeoutError("No worker contact; start a worker or check its connection")
                yield None
                continue
            job_id = result["execution"]["job_id"]
            if job_id not in waiting:
                raise RuntimeError("Received a result outside the current iteration")
            waiting.remove(job_id)
            yield result

    def __exit__(self, *exc):
        self.queue.finish()
        self.local_stop.set()
        if self.local_thread is not None:
            self.local_thread.join(timeout=15)
        time.sleep(self.shutdown_grace)
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
