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


class TransportTests(unittest.TestCase):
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
