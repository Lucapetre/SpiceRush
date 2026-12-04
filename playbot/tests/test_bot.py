"""Run from playbot with: python3 -m unittest discover -s tests -v."""

from contextlib import redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
import json
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import ApiError, Client, Config, NaiveStrategy, Snapshot, State, parse_args, stream_events, watch_phase


SUPPLIER = {"id": 7, "name": "Drill", "productCategory": "PRODUCE", "qualityTier": "STANDARD",
            "pricePerUnit": 18, "capacityPerTick": 100}
STORE = {"storeId": 12, "storeName": "Outpost"}
CONTRACT = {"contractId": 3, "supplierId": 7, "storeId": 12, "status": "QUEUED"}
LEADERBOARD = [{"teamName": "Team Beta", "balance": 70000, "score": 71000, "totalRevenue": 1000}]


class BotTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(spec=Client)
        self.strategy = NaiveStrategy(Config(), self.client)
        self.stopped = threading.Event()

    def test_sse_multiline_comments_and_invalid_events(self):
        wire = (b': heartbeat\r\n\r\nevent: tick\r\ndata: {"tick": 1,\r\n'
                b'data: "phase": "PLAYING"}\r\n\r\nevent: unknown\ndata: {}\n\n'
                b'event: tick\ndata: broken\n\nevent: market\ndata: {"stores": []}\n\n')
        self.assertEqual(list(stream_events(BytesIO(wire))), [
            ("tick", {"tick": 1, "phase": "PLAYING"}), ("market", {"stores": []}),
        ])

    def test_state_snapshot_balance_and_reconnect(self):
        state = State("Team Beta", 0, [SUPPLIER])
        state.apply("tick", {"phase": "AUCTION", "tick": 0, "leaderboard": LEADERBOARD})
        state.apply("auction", {"roundId": 1, "status": "OPEN", "currentLeader": "Team Beta"})
        snapshot = state.snapshot()
        snapshot.suppliers[0]["pricePerUnit"] = 999
        self.assertEqual(state.snapshot().suppliers[0]["pricePerUnit"], 18)
        self.assertEqual(snapshot.balance, 70000)
        self.assertEqual(snapshot.won_stores, 1)
        state.prepare_stream([SUPPLIER])
        self.assertEqual(state.snapshot().auctions, {})

    def test_auction_bid_is_integer_and_only_submitted_once(self):
        state = Snapshot("Team Beta", 100000, [SUPPLIER], phase="AUCTION", auctions={
            1: {"roundId": 1, "currentHighBid": 40000, "currentLeader": "Other"},
            2: {"roundId": 2, "currentHighBid": 0},
        })
        self.strategy.on_tick(state, self.stopped)
        self.strategy.on_tick(state, self.stopped)
        self.client.bid.assert_called_once_with(1, 40001)
        self.assertIs(type(self.client.bid.call_args.args[1]), int)

    def test_failed_bid_can_retry(self):
        self.client.bid.side_effect = [ApiError("temporary failure"), None]
        state = Snapshot("Team Beta", 100000, [], phase="AUCTION", auctions={1: {"roundId": 1}})
        self.strategy.on_tick(state, self.stopped)
        self.strategy.on_tick(state, self.stopped)
        self.assertEqual(self.client.bid.call_count, 2)

    def test_contract_coverage_and_price_before_supply(self):
        state = Snapshot("Team Beta", 100000, [SUPPLIER, {**SUPPLIER, "id": 8}],
                         phase="PLAYING", stores=[STORE])
        self.strategy.on_tick(state, self.stopped)
        self.client.price.assert_called_once_with(12, {
            "productCategory": "PRODUCE", "qualityTier": "STANDARD", "price": 21,
        })
        self.client.contract.assert_called_once_with({
            "supplierId": 7, "storeId": 12, "quantityPerTick": 10,
            "offeredPrice": 18, "durationTicks": 5,
        })
        self.assertEqual([call[0] for call in self.client.method_calls], ["price", "contract"])
        state.contracts = [CONTRACT]
        self.strategy.on_tick(state, self.stopped)
        self.assertEqual(self.client.contract.call_count, 1)
        self.assertEqual(self.client.price.call_count, 1)

    def test_contract_limit_and_finished_no_actions(self):
        strategy = NaiveStrategy(Config(max_contracts=1), self.client)
        state = Snapshot("Team Beta", 100000, [SUPPLIER], phase="PLAYING", stores=[STORE],
                         contracts=[{**CONTRACT, "supplierId": 999}])
        strategy.on_tick(state, self.stopped)
        self.client.contract.assert_not_called()
        state.phase = "FINISHED"
        strategy.on_tick(state, self.stopped)
        self.client.bid.assert_not_called()
        self.client.price.assert_not_called()

    def test_watchdog_stops_even_when_final_leaderboard_fails(self):
        self.client.game_state.return_value = {"phase": "FINISHED", "tick": 50}
        self.client.request.side_effect = ApiError("leaderboard offline")
        state = State("Team Beta", 0, [])
        wake, stopped = threading.Event(), Mock(spec=threading.Event)
        stopped.wait.return_value = False
        watch_phase(self.client, state, wake, stopped)
        stopped.set.assert_called_once()
        self.assertTrue(wake.is_set())
        self.assertEqual(state.snapshot().phase, "FINISHED")

    def test_cli_options_and_invalid_numbers(self):
        args = parse_args(["--api-key", "test", "--contract-dur", "20"])
        self.assertEqual(args.contract_dur, 20)
        with redirect_stderr(StringIO()):
            for arguments in ([], ["--api-key", ""], ["--api-key", "test", "--bid-multiplier", "nan"],
                              ["--api-key", "test", "--contract-qty", "0"]):
                with self.subTest(arguments=arguments), self.assertRaises(SystemExit):
                    parse_args(arguments)


class HttpIntegrationTest(unittest.TestCase):
    def test_bot_reconnects_bids_trades_and_exits(self):
        calls = []
        bid, supplied = threading.Event(), threading.Event()
        stream_count = 0

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send_json(self, payload):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def event(self, name, payload):
                self.wfile.write(f"event: {name}\ndata: {json.dumps(payload)}\n\n".encode())
                self.wfile.flush()

            def do_GET(self):
                nonlocal stream_count
                calls.append(("GET", self.path, self.headers.get("X-Api-Key"), None))
                if self.path == "/suppliers":
                    self.send_json([SUPPLIER])
                elif self.path == "/teams/me":
                    self.send_json({"teamName": "Team Beta", "balance": 100000})
                elif self.path == "/game/state":
                    self.send_json({"phase": "LOBBY", "tick": 0})
                elif self.path == "/stream":
                    stream_count += 1
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    if stream_count == 2:
                        self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    if stream_count == 1:
                        return  # A clean EOF must reconnect with backoff.
                    if stream_count == 2:
                        self.wfile.write(b"20\r\npartial")
                        self.wfile.flush()
                        return  # A truncated HTTP chunk must also reconnect.
                    self.event("tick", {"phase": "LOBBY", "tick": 0})
                    self.event("auction", {"roundId": 1, "status": "OPEN", "currentHighBid": 0})
                    if not bid.wait(5):
                        return
                    self.event("market", {"stores": [STORE]})
                    self.event("contracts", {"contracts": []})
                    self.event("tick", {"phase": "PLAYING", "tick": 1})
                    if not supplied.wait(5):
                        return
                    self.event("tick", {"phase": "FINISHED", "tick": 50, "leaderboard": LEADERBOARD})
                else:
                    self.send_error(404)

            def write_action(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.command, self.path, self.headers.get("X-Api-Key"), payload))
                self.send_response(200)
                self.end_headers()
                if self.path == "/auction/bid":
                    bid.set()
                elif self.path == "/contracts":
                    supplied.set()

            do_POST = write_action
            do_PUT = write_action

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server_thread = threading.Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            try:
                result = subprocess.run([
                    sys.executable, str(Path(__file__).resolve().parents[1] / "bot.py"),
                    "--api-key", "test-key", "--server", f"http://127.0.0.1:{server.server_port}",
                ], capture_output=True, text=True, timeout=15)
            finally:
                bid.set()
                supplied.set()
                server.shutdown()
                server_thread.join(timeout=2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stream_count, 3)
        self.assertIn("Final position=1", result.stderr)
        self.assertNotIn("test-key", result.stderr)
        self.assertTrue(all(call[2] == "test-key" for call in calls))
        writes = [(method, path, body) for method, path, _, body in calls if method != "GET"]
        self.assertEqual([path for _, path, _ in writes], ["/auction/bid", "/stores/12/pricing", "/contracts"])
        self.assertEqual(writes[0][2], {"roundId": 1, "amount": 30000})
        for _, _, body in writes:
            self.assertTrue(all(type(value) is int for value in body.values() if not isinstance(value, str)))


if __name__ == "__main__":
    unittest.main()
