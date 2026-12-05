"""Remote match reproducibility, leases, result validation and HTTP workers."""
import copy
from dataclasses import asdict
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from urllib.error import URLError

from spicesim.distributed import (Client, Coordinator, JobQueue, RemoteError, execute_payload,
                                 make_payload, runtime_signature, source_manifest)
from spicesim.engine import GameConfig
from spicesim.worker import run_worker


def match_payload(index=1):
    roster = [{"name": f"Team-{i:02d}", "kind": "spice", "params": {"base_aggression": 0.35}}
              for i in range(15)]
    roster.append({"name": "Evo", "kind": "evo", "params": {"fast_start_supply": True}})
    roster.extend({"name": f"Weak-{i}", "kind": "weak", "params": {"mode": mode}}
                  for i, mode in enumerate(("idle", "allin", "random", "random")))
    config = asdict(GameConfig(playing_ticks=10, round_s=1, tick_ms=1000, max_contract_fraction=0.5))
    return {"roster": roster,
            "scenario": {"index": index, "map_spec": f"fixture:{index}", "seed": 73, "config": config},
            "map": {"name": "Remote fixture",
                    "zones": [{"name": "Zone", "population": 4000, "stores": [f"Store-{i}" for i in range(40)]}],
                    "stores": [{"name": f"Store-{i}", "shelfCapacity": 200} for i in range(40)],
                    "suppliers": [{"name": "Supplier", "pricePerUnit": 20, "capacityPerTick": 5000}]}}


def valid_result(payload):
    teams = [{"team": row["name"], "score": 100000, "balance": 100000, "revenue": 0,
              "inventory_value": 0, "refund_value": 0, "paid_auction": 0, "stores": [],
              "dnq": True, "rank": rank} for rank, row in enumerate(payload["roster"], 1)]
    return {**payload["scenario"], "map": payload["map"]["name"], "teams": teams, "wall_s": 1.0}


class WorkerReconnectTests(unittest.TestCase):
    def run_script(self, request, **kwargs):
        now = [0.0]
        processes = []

        class Stop:
            def is_set(self):
                return False

            def wait(self, seconds):
                now[0] += seconds

        class Connection:
            def poll(self):
                return True

            def recv(self):
                return valid_result(match_payload())

            def close(self):
                pass

        class Process:
            def __init__(self, **options):
                self.closed = False
                processes.append(self)

            def start(self):
                pass

            def is_alive(self):
                return False

            def join(self, **options):
                pass

            def close(self):
                self.closed = True

        def call(endpoint, body):
            return request(endpoint, body, now)

        client = SimpleNamespace(call=call)
        context = SimpleNamespace(Pipe=lambda **options: (Connection(), Connection()), Process=Process)
        clock = SimpleNamespace(monotonic=lambda: now[0])
        with patch("spicesim.worker.Client", return_value=client), patch("spicesim.worker.time", clock), \
                patch("spicesim.worker.mp.get_context", return_value=context):
            run_worker("http://coordinator:8765", "test-token", 1, "reconnect-test", stop=Stop(), quiet=True, **kwargs)
        return processes

    def test_initial_connection_retries_after_more_than_sixty_seconds(self):
        attempts = []

        def request(endpoint, body, now):
            if endpoint == "/register":
                attempts.append(endpoint)
                if len(attempts) < 4:
                    now[0] += 61
                    raise URLError("offline")
                return {"worker_id": "worker", "lease_seconds": 90}
            return {"status": "finished"}

        self.run_script(request)
        self.assertEqual(len(attempts), 4)

    def test_unknown_worker_after_reconnect_registers_again(self):
        registered, claims = [], []

        def request(endpoint, body, now):
            if endpoint == "/register":
                worker_id = f"worker-{len(registered)}"
                registered.append(worker_id)
                return {"worker_id": worker_id, "lease_seconds": 90}
            if endpoint == "/claim":
                claims.append(body["worker_id"])
                if len(claims) == 1:
                    now[0] += 61
                    raise URLError("offline")
                return {"status": "finished"}
            error = RemoteError(404, "Unknown worker")
            error.code = "UNKNOWN_WORKER"
            raise error

        self.run_script(request)
        self.assertEqual(registered, ["worker-0", "worker-1"])
        self.assertEqual(claims, registered)

    def test_reconnect_preserves_a_completed_result_while_lease_is_valid(self):
        events = []
        submitted = []
        claimed = []

        def request(endpoint, body, now):
            events.append(endpoint)
            if endpoint == "/register":
                return {"worker_id": "worker", "lease_seconds": 90}
            if endpoint == "/claim":
                claimed.append(endpoint)
                return ({"status": "job", "job_id": "job", "lease_id": "lease", "payload": match_payload()}
                        if len(claimed) == 1 else {"status": "finished"})
            if endpoint == "/heartbeat":
                return {"valid": {"job": True}}
            submitted.append(body)
            if len(submitted) == 1:
                raise URLError("reply lost")
            return {"status": "accepted"}

        processes = self.run_script(request)
        self.assertEqual(len(processes), 1)
        self.assertTrue(processes[0].closed)
        self.assertEqual(submitted[0], submitted[1])
        self.assertLess(events.index("/heartbeat"), len(events) - 1 - events[::-1].index("/result"))

    def test_reconnect_discards_expired_work_before_claiming_replacement(self):
        claimed, submitted = [], []

        def request(endpoint, body, now):
            if endpoint == "/register":
                return {"worker_id": "worker", "lease_seconds": 90}
            if endpoint == "/heartbeat":
                return {"valid": {"job": False}}
            if endpoint == "/claim":
                claimed.append(endpoint)
                return ({"status": "job", "job_id": "job", "lease_id": f"lease-{len(claimed)}",
                         "payload": match_payload()} if len(claimed) <= 2 else {"status": "finished"})
            submitted.append(body["lease_id"])
            if len(submitted) == 1:
                raise URLError("offline")
            return {"status": "accepted"}

        processes = self.run_script(request)
        self.assertEqual(submitted, ["lease-1", "lease-2"])
        self.assertEqual(len(processes), 2)
        self.assertTrue(all(process.closed for process in processes))

    def test_explicit_reconnect_timeout_still_exits(self):
        def request(endpoint, body, now):
            now[0] += 10
            raise URLError("offline")

        with self.assertRaises(ConnectionError):
            self.run_script(request, connect_timeout=5)

    def test_temporary_server_errors_retry_but_authentication_errors_stop(self):
        calls = []

        def request(endpoint, body, now):
            calls.append(endpoint)
            if endpoint == "/register" and len(calls) == 1:
                raise RemoteError(503, "temporarily unavailable")
            if endpoint == "/register":
                return {"worker_id": "worker", "lease_seconds": 90}
            return {"status": "finished"}

        self.run_script(request)
        self.assertEqual(calls, ["/register", "/register", "/claim"])

        def unauthorized(endpoint, body, now):
            raise RemoteError(401, "wrong token")

        with self.assertRaises(RemoteError):
            self.run_script(unauthorized)


class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.signature = {"protocol": 1}
        self.queue = JobQueue(self.signature, lease_seconds=10, max_attempts=2, clock=lambda: self.now)
        self.first = self.queue.register("first", self.signature)["worker_id"]
        self.second = self.queue.register("second", self.signature)["worker_id"]
        self.payload = match_payload()
        self.queue.add([self.payload])

    def submit(self, worker, lease, result=None):
        return self.queue.submit(worker, lease["job_id"], lease["lease_id"],
                                 valid_result(self.payload) if result is None else result)

    def test_disconnect_reassigns_match_and_rejects_late_result(self):
        old = self.queue.claim(self.first)
        self.now = 11
        new = self.queue.claim(self.second)
        self.assertEqual(old["job_id"], new["job_id"])
        self.assertNotEqual(old["lease_id"], new["lease_id"])
        self.assertEqual(self.submit(self.first, old)["status"], "stale")
        self.assertEqual(self.submit(self.second, new)["status"], "accepted")
        result = self.queue.take(0)
        self.assertEqual(result["execution"]["attempt"], 2)
        self.assertEqual(result["execution"]["worker"], "second")
        self.assertTrue(self.submit(self.second, new)["duplicate"])
        self.assertIsNone(self.queue.take(0))

    def test_heartbeats_keep_long_matches_assigned(self):
        lease = self.queue.claim(self.first)
        self.now = 9
        heartbeat = {"job_id": lease["job_id"], "lease_id": lease["lease_id"]}
        self.assertTrue(self.queue.heartbeat(self.first, [heartbeat])["valid"][lease["job_id"]])
        self.now = 11
        self.assertEqual(self.queue.claim(self.second)["status"], "wait")
        self.now = 20
        self.assertEqual(self.queue.claim(self.second)["status"], "job")

    def test_wrong_owner_and_corrupt_scores_cannot_finish_a_match(self):
        lease = self.queue.claim(self.first)
        self.assertEqual(self.submit(self.second, lease)["status"], "stale")
        bad = valid_result(self.payload)
        bad["teams"][0]["score"] += 1
        self.assertEqual(self.submit(self.first, lease, bad)["status"], "retry")
        self.assertIsNone(self.queue.take(0))
        next_lease = self.queue.claim(self.second)
        self.assertEqual(self.submit(self.second, next_lease)["status"], "accepted")

    def test_retry_limit_returns_failure_instead_of_waiting_forever(self):
        failure = {**self.payload["scenario"], "error": "test failure"}
        self.submit(self.first, self.queue.claim(self.first), failure)
        self.submit(self.second, self.queue.claim(self.second), failure)
        result = self.queue.take(0)
        self.assertIn("Failed after 2 attempts", result["error"])

    def test_result_from_another_scenario_is_rejected(self):
        lease = self.queue.claim(self.first)
        result = valid_result(self.payload)
        result["seed"] += 1
        self.assertEqual(self.submit(self.first, lease, result)["status"], "retry")


class AssistanceTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.signature = {"protocol": 2}
        self.queue = JobQueue(self.signature, lease_seconds=20, max_attempts=1,
                              clock=lambda: self.now, assist_after=10)
        self.workers = [self.queue.register(name, self.signature)["worker_id"]
                        for name in ("slow", "fast", "third")]
        self.payload = match_payload()
        self.queue.add([self.payload])

    def submit(self, worker, lease, failure=False):
        result = ({**self.payload["scenario"], "error": "failed copy"} if failure else valid_result(self.payload))
        return self.queue.submit(worker, lease["job_id"], lease["lease_id"], result)

    def copies(self):
        primary = self.queue.claim(self.workers[0])
        self.now = 10
        helper = self.queue.claim(self.workers[1])
        self.assertEqual(helper["status"], "job")
        self.assertEqual(primary["job_id"], helper["job_id"])
        self.assertTrue(helper["assisted"])
        return primary, helper

    def test_idle_workers_help_old_matches_with_at_most_two_copies(self):
        primary = self.queue.claim(self.workers[0])
        self.now = 9
        self.assertEqual(self.queue.claim(self.workers[1])["status"], "wait")
        self.now = 10
        self.assertEqual(self.queue.claim(self.workers[0])["status"], "wait")
        helper = self.queue.claim(self.workers[1])
        self.assertEqual(primary["job_id"], helper["job_id"])
        self.assertTrue(helper["assisted"])
        self.assertEqual(self.queue.claim(self.workers[2])["status"], "wait")
        self.assertEqual(self.queue.stats()["running_copies"], 2)
        self.assertEqual(self.queue.stats()["assists"], 1)
        self.assertEqual(self.queue.stats()["retries"], 0)

    def test_first_valid_result_wins_and_cancels_the_other_copy(self):
        for winner in (0, 1):
            with self.subTest(winner=winner):
                self.setUp()
                copies = self.copies()
                self.assertEqual(self.submit(self.workers[winner], copies[winner])["status"], "accepted")
                self.assertEqual(self.submit(self.workers[1-winner], copies[1-winner])["status"], "stale")
                losing_lease = {"job_id": copies[1-winner]["job_id"], "lease_id": copies[1-winner]["lease_id"]}
                heartbeat = self.queue.heartbeat(self.workers[1-winner], [losing_lease])
                self.assertFalse(heartbeat["valid"][losing_lease["job_id"]])
                self.assertEqual(self.queue.take(0)["execution"]["assisted"], bool(winner))
                self.assertIsNone(self.queue.take(0))
                self.assertTrue(self.submit(self.workers[winner], copies[winner])["duplicate"])

    def test_failed_helper_does_not_fail_or_duplicate_the_remaining_primary(self):
        primary, helper = self.copies()
        self.assertEqual(self.submit(self.workers[1], helper, failure=True)["status"], "retry")
        self.assertIsNone(self.queue.take(0))
        self.assertEqual(self.queue.claim(self.workers[2])["status"], "wait")
        self.assertEqual(self.submit(self.workers[0], primary)["status"], "accepted")
        self.assertNotIn("error", self.queue.take(0))

    def test_expired_primary_does_not_invalidate_a_live_helper(self):
        primary, helper = self.copies()
        self.now = 21
        self.assertEqual(self.submit(self.workers[0], primary)["status"], "stale")
        self.assertEqual(self.submit(self.workers[1], helper)["status"], "accepted")
        self.assertEqual(self.queue.take(0)["execution"]["attempt"], 1)

    def test_iteration_fails_only_after_both_copies_fail(self):
        primary, helper = self.copies()
        self.submit(self.workers[0], primary, failure=True)
        self.assertIsNone(self.queue.take(0))
        self.submit(self.workers[1], helper, failure=True)
        self.assertIn("Failed after 1 attempts", self.queue.take(0)["error"])

    def test_queued_matches_take_priority_over_assistance(self):
        primary = self.queue.claim(self.workers[0])
        self.now = 10
        self.queue.add([match_payload(2)])
        next_job = self.queue.claim(self.workers[1])
        self.assertNotEqual(primary["job_id"], next_job["job_id"])
        self.assertFalse(next_job["assisted"])

    def test_assistance_can_be_disabled(self):
        self.queue.assist_after = -1
        self.queue.claim(self.workers[0])
        self.now = 10
        self.assertEqual(self.queue.claim(self.workers[1])["status"], "wait")


class TransportTests(unittest.TestCase):
    def test_reconnected_worker_discards_a_lost_race_and_takes_the_next_match(self):
        stop, helper_stop, offline = threading.Event(), threading.Event(), threading.Event()
        injected, errors, threads = [], [], []
        original_call = Client.call

        def gated_call(client, endpoint, body=None):
            if endpoint == "/register" and body["name"] == "recovering-pc":
                client.test_recovering = True
            if getattr(client, "test_recovering", False) and offline.is_set():
                raise URLError("simulated disconnected PC")
            result = original_call(client, endpoint, body)
            if (getattr(client, "test_recovering", False) and endpoint == "/claim"
                    and result["status"] == "job" and not injected):
                injected.append(True)
                offline.set()
            return result

        with Coordinator("127.0.0.1", 0, "test-token", lease_seconds=2, assist_after=0,
                         shutdown_grace=0) as coordinator, patch.object(Client, "call", gated_call):
            def work(name, event):
                try:
                    run_worker(coordinator.url, "test-token", 1, name, stop=event, poll_seconds=0.05, quiet=True)
                except Exception as error:
                    errors.append(error)

            def take_result():
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    result = coordinator.queue.take(timeout=0.1)
                    if result is not None:
                        return result
                self.fail(f"Worker did not finish: {errors}")

            try:
                recovering = threading.Thread(target=work, args=("recovering-pc", stop), daemon=True)
                threads.append(recovering)
                recovering.start()
                coordinator.queue.add([match_payload()])
                self.assertTrue(offline.wait(timeout=5))
                helper = threading.Thread(target=work, args=("helping-pc", helper_stop), daemon=True)
                threads.append(helper)
                helper.start()
                first = take_result()
                self.assertEqual(first["execution"]["worker"], "helping-pc")
                self.assertTrue(first["execution"]["assisted"])
                helper_stop.set()
                helper.join(timeout=5)
                coordinator.queue.add([match_payload(2)])
                offline.clear()
                second = take_result()
                self.assertEqual(second["execution"]["worker"], "recovering-pc")
                self.assertEqual(second["index"], 2)
                self.assertEqual(coordinator.queue.stats()["completed"], 2)
                self.assertIsNone(coordinator.queue.take(0))
            finally:
                stop.set()
                helper_stop.set()
                for thread in threads:
                    thread.join(timeout=10)
        self.assertEqual(errors, [])

    def test_coordinator_can_wait_for_disconnected_workers_indefinitely(self):
        with Coordinator("127.0.0.1", 0, "test-token", shutdown_grace=0) as coordinator:
            def no_contact():
                coordinator.queue.last_contact = time.monotonic() - 1000
                return None

            with patch.object(coordinator.queue, "take", side_effect=no_contact):
                self.assertIsNone(next(coordinator.results([match_payload()])))
                coordinator.worker_timeout = 1
                with self.assertRaises(TimeoutError):
                    next(coordinator.results([match_payload(2)]))

    def test_payload_has_inline_models_and_no_coordinator_paths(self):
        payload = match_payload()
        for row in payload["roster"]:
            row["spec"] = "evo:/coordinator-only/models/not-present.json"
        from spicesim.engine import MapData
        with patch("spicesim.distributed.load_map", return_value=MapData(**payload["map"])):
            packed = make_payload(payload["roster"], payload["scenario"])
        self.assertNotIn("coordinator-only", json.dumps(packed))
        self.assertEqual(packed["roster"][-5]["params"], {"fast_start_supply": True})
        result = execute_payload(packed)
        self.assertNotIn("error", result)
        self.assertEqual(len(result["teams"]), 20)
        self.assertTrue(any(team["revenue"] > 0 for team in result["teams"]))

    def test_source_hashes_ignore_windows_line_endings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for folder in ("pybot/spicesim", "pybot/spicebot", "playbot"):
                (root / folder).mkdir(parents=True)
            paths = [root / "pybot/spicesim/example.py"]
            paths += [root / "playbot" / f"{name}.py" for name in
                      ("bot", "bot_v1", "bot_v2", "bot_v3", "bot_v4", "bot_evo", "strategy_common")]
            for path in paths:
                path.write_bytes(b"first\nsecond\n")
            with patch("spicesim.distributed.REPO", root):
                expected = source_manifest()
                for path in paths:
                    path.write_bytes(b"first\r\nsecond\r\n")
                self.assertEqual(source_manifest(), expected)

    def test_http_rejects_wrong_tokens_and_incompatible_workers(self):
        with Coordinator("127.0.0.1", 0, "test-token", shutdown_grace=0) as coordinator:
            with self.assertRaises(RemoteError) as error:
                Client(coordinator.url, "wrong-token").call("/status")
            self.assertEqual(error.exception.status, 401)
            client = Client(coordinator.url, "test-token")
            signature = runtime_signature()
            signature["protocol"] = -1
            with self.assertRaises(RemoteError) as error:
                client.call("/register", {"name": "incompatible", "signature": signature})
            self.assertEqual(error.exception.status, 409)
            with self.assertRaises(RemoteError) as error:
                client.call("/claim", {"worker_id": "forgotten-registration"})
            self.assertEqual(error.exception.status, 404)
            self.assertEqual(error.exception.code, "UNKNOWN_WORKER")
            self.assertEqual(client.call("/status")["workers"], [])

    def test_coordinator_and_two_remote_workers_match_local_results(self):
        payloads = [match_payload(index) for index in (1, 2, 3)]
        local = execute_payload(copy.deepcopy(payloads[0]))
        self.assertNotIn("error", local)
        stop, errors, threads = threading.Event(), [], []
        with Coordinator("127.0.0.1", 0, "test-token", lease_seconds=2, shutdown_grace=0) as coordinator:
            coordinator.start_local_workers(1)

            def work(name):
                try:
                    run_worker(coordinator.url, "test-token", 1, name, stop=stop,
                               connect_timeout=5, poll_seconds=0.05, quiet=True)
                except Exception as error:
                    errors.append(error)

            try:
                for name in ("pc-one", "pc-two"):
                    thread = threading.Thread(target=work, args=(name,), daemon=True)
                    threads.append(thread)
                    thread.start()
                deadline = time.monotonic() + 10
                while len(coordinator.queue.stats()["workers"]) < 3 and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(len(coordinator.queue.stats()["workers"]), 3)
                results = [result for result in coordinator.results(payloads) if result is not None]
                self.assertEqual(len(results), 3)
                self.assertEqual({result["execution"]["worker"] for result in results},
                                 {"coordinator-local", "pc-one", "pc-two"})
                for result in results:
                    self.assertEqual(result["teams"], local["teams"])
                self.assertEqual(coordinator.queue.stats()["retries"], 0)
            finally:
                stop.set()
                for thread in threads:
                    thread.join(timeout=10)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
