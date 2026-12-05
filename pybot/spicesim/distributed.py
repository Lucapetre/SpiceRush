"""JSON match transport and a leased HTTP queue for distributed evolution."""
from __future__ import annotations

import copy
from collections import deque
from dataclasses import asdict, dataclass, field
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

PROTOCOL_VERSION = 2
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


def execute_checked_payload(payload: dict) -> dict:
    """Execute a match and enforce the same result contract as remote workers."""
    result = execute_payload(payload)
    validate_result(payload, result)
    return result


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
class Assignment:
    worker: str
    started: float
    deadline: float
    attempt: int
    assisted: bool = False


@dataclass
class Job:
    payload: dict
    state: str = "pending"
    attempts: int = 0
    leases: dict[str, Assignment] = field(default_factory=dict)
    assisted_attempt: int = 0
    assists: int = 0
    winner: tuple[str, str] | None = None


class JobQueue:
    def __init__(self, signature: dict, lease_seconds: float = 90, max_attempts: int = 3, clock=time.monotonic,
                 assist_after: float = 30):
        if not math.isfinite(lease_seconds) or lease_seconds <= 0 or max_attempts < 1:
            raise ValueError("lease duration and maximum attempts must be positive")
        self.signature, self.lease_seconds, self.max_attempts = signature, lease_seconds, max_attempts
        if not math.isfinite(assist_after) or (assist_after < 0 and assist_after != -1):
            raise ValueError("assist_after must be nonnegative, or -1 to disable assistance")
        self.assist_after = assist_after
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
            return {"worker_id": worker_id, "lease_seconds": self.lease_seconds,
                    "heartbeat_seconds": min(5.0, self.lease_seconds / 3)}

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
            raise LookupError("Unknown worker; register again")
        self.last_contact = self.workers[worker_id]["last_seen"] = self.clock()

    def _finish(self, job_id: str, result: dict, lease_id: str, assignment: Assignment) -> None:
        job = self.jobs[job_id]
        worker = self.workers.get(assignment.worker, {})
        result = copy.deepcopy(result)
        result["execution"] = {"job_id": job_id, "worker": worker.get("name"), "worker_id": assignment.worker,
                               "attempt": assignment.attempt, "assisted": assignment.assisted}
        job.state = "done"
        job.winner = (assignment.worker, lease_id)
        job.leases.clear()
        worker["completed"] = worker.get("completed", 0) + 1
        self.completed.append(result)
        self.condition.notify_all()

    def _lose_lease(self, job_id: str, lease_id: str, error: str) -> None:
        job = self.jobs[job_id]
        assignment = job.leases.pop(lease_id)
        if job.leases:
            return
        if job.attempts >= self.max_attempts:
            self._finish(job_id, {**job.payload["scenario"], "error": f"Failed after {job.attempts} attempts: {error}"},
                         lease_id, assignment)
        else:
            job.state = "pending"
            self.pending.append(job_id)
            self.condition.notify_all()

    def _expire(self) -> None:
        for job_id, job in self.jobs.items():
            for lease_id, assignment in list(job.leases.items()):
                if assignment.deadline <= self.clock():
                    self._lose_lease(job_id, lease_id, "worker lease expired")

    def claim(self, worker_id: str) -> dict:
        with self.condition:
            self._touch(worker_id)
            self._expire()
            if self.closed:
                return {"status": "finished"}
            assisted = False
            if self.pending:
                job_id = self.pending.popleft()
                self.jobs[job_id].attempts += 1
            else:
                candidates = [(assignment.started, job_id) for job_id, job in self.jobs.items()
                              if self.assist_after >= 0 and job.state == "leased" and len(job.leases) == 1
                              and job.assisted_attempt != job.attempts
                              for assignment in job.leases.values()
                              if assignment.worker != worker_id and self.clock() - assignment.started >= self.assist_after]
                if not candidates:
                    return {"status": "wait"}
                _, job_id = min(candidates)
                assisted = True
            job = self.jobs[job_id]
            if assisted:
                job.assisted_attempt = job.attempts
                job.assists += 1
            job.state = "leased"
            lease_id = secrets.token_hex(16)
            job.leases[lease_id] = Assignment(worker_id, self.clock(), self.clock() + self.lease_seconds,
                                             job.attempts, assisted)
            return {"status": "job", "job_id": job_id, "lease_id": lease_id, "assisted": assisted,
                    "payload": copy.deepcopy(job.payload)}

    def heartbeat(self, worker_id: str, leases: list[dict]) -> dict:
        with self.condition:
            self._touch(worker_id)
            self._expire()
            valid = {}
            for lease in leases:
                job = self.jobs.get(lease["job_id"])
                assignment = job.leases.get(lease["lease_id"]) if job is not None else None
                current = (not self.closed and assignment is not None and assignment.worker == worker_id)
                valid[lease["job_id"]] = current
                if current:
                    assignment.deadline = self.clock() + self.lease_seconds
            return {"valid": valid, "finished": self.closed}

    def submit(self, worker_id: str, job_id: str, lease_id: str, result: dict) -> dict:
        with self.condition:
            self._touch(worker_id)
            self._expire()
            job = self.jobs.get(job_id)
            if job is None:
                return {"status": "stale"}
            if job.state == "done":
                return ({"status": "accepted", "duplicate": True} if job.winner == (worker_id, lease_id)
                        else {"status": "stale"})
            assignment = job.leases.get(lease_id)
            if assignment is None or assignment.worker != worker_id:
                return {"status": "stale"}
            if job.state != "leased" or self.closed:
                return {"status": "stale"}
            try:
                validate_result(job.payload, result)
                if "error" in result:
                    raise ValueError(result["error"])
            except (ValueError, KeyError, TypeError) as error:
                self._lose_lease(job_id, lease_id, str(error))
                return {"status": "retry"}
            self._finish(job_id, result, lease_id, assignment)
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
                    "running_copies": sum(len(job.leases) for job in self.jobs.values()),
                    "completed": sum(job.state == "done" for job in self.jobs.values()),
                    "retries": sum(max(0, job.attempts - 1) for job in self.jobs.values()),
                    "assists": sum(job.assists for job in self.jobs.values()),
                    "workers": [{"id": worker_id, "name": worker["name"], "completed": worker["completed"],
                                 "last_seen_seconds": round(self.clock() - worker["last_seen"], 1)}
                                for worker_id, worker in self.workers.items()]}

    def finish(self) -> None:
        with self.condition:
            self.closed = True
            self.condition.notify_all()


class RemoteError(RuntimeError):
    def __init__(self, status: int, message: str, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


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
                body = json.loads(raw)
                message, code = body["error"], body.get("code")
            except (ValueError, KeyError, TypeError):
                message, code = raw[:500], None
            raise RemoteError(error.code, message, code) from error


class Coordinator:
    def __init__(self, host: str, port: int, token: str, lease_seconds: float = 90,
                 max_attempts: int = 3, worker_timeout: float = 0, shutdown_grace: float = 6,
                 assist_after: float = 30):
        if not token:
            raise ValueError("remote training requires a shared token")
        self.token, self.worker_timeout, self.shutdown_grace = token, worker_timeout, shutdown_grace
        self.queue = JobQueue(runtime_signature(), lease_seconds, max_attempts, assist_after=assist_after)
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
                    self.reply(404, {"error": str(error), "code": "UNKNOWN_WORKER"})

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
                if self.worker_timeout and time.monotonic() - self.queue.last_contact > self.worker_timeout:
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
