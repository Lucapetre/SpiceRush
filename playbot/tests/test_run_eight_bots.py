"""Eight-bot rosters, tick options and real HTTP/SSE connections in all modes."""

from __future__ import annotations

from contextlib import redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_eight_bots import TEAM_KEYS, bot_commands, parse_args, roster


class EightBotLauncherTests(unittest.TestCase):
    def test_all_modes_select_eight_distinct_teams_and_correct_executables(self):
        for mode, counts in (("v3", (8, 0)), ("v4", (0, 8)), ("mixed", (4, 4))):
            with self.subTest(mode=mode), patch.dict(os.environ, {}, clear=True):
                args = parse_args(["--mode", mode, "--server", "http://localhost:9000", "--playing-ticks", "75"])
                commands = bot_commands(args)
                self.assertEqual(len(commands), 8)
                versions = [spec.version for spec, _ in commands]
                self.assertEqual((versions.count(3), versions.count(4)), counts)
                keys = set()
                for spec, command in commands:
                    self.assertEqual(command[0], sys.executable)
                    self.assertEqual(Path(command[2]).name, f"bot_v{spec.version}.py")
                    self.assertEqual(command[command.index("--server") + 1], "http://localhost:9000")
                    self.assertEqual(command[command.index("--playing-ticks") + 1], "75")
                    self.assertNotIn("--auction-ticks", command)
                    keys.add(command[command.index("--api-key") + 1])
                self.assertEqual(len(keys), 8)

    def test_mixed_default_alternates_from_alpha_to_theta(self):
        self.assertEqual(parse_args([]).mode, "mixed")
        self.assertEqual([(spec.team, spec.version) for spec in roster("mixed")],
                         [("Alpha", 3), ("Beta", 4), ("Gamma", 3), ("Delta", 4),
                          ("Epsilon", 3), ("Zeta", 4), ("Eta", 3), ("Theta", 4)])

    def test_automatic_tick_discovery_only_changes_v4_arguments(self):
        for mode in ("mixed", "v3", "v4"):
            with self.subTest(mode=mode), patch.dict(os.environ, {}, clear=True):
                args = parse_args(["--mode", mode, "--v4-auto-ticks", "--playing-ticks", "1800"])
                for spec, command in bot_commands(args):
                    expected = "--auction-ticks" if spec.version == 4 else "--playing-ticks"
                    excluded = "--playing-ticks" if spec.version == 4 else "--auction-ticks"
                    self.assertEqual(command[command.index(expected) + 1], "1800")
                    self.assertNotIn(excluded, command)

    def test_all_eight_credentials_can_be_overridden_and_must_be_unique(self):
        overrides = {f"{team.upper()}_API_KEY": f"custom-{team.lower()}" for team, _ in TEAM_KEYS}
        with patch.dict(os.environ, overrides, clear=True):
            commands = bot_commands(parse_args([]))
            for spec, command in commands:
                self.assertEqual(command[command.index("--api-key") + 1], f"custom-{spec.team.lower()}")
        for overrides in ({"ETA_API_KEY": " "}, {"ETA_API_KEY": "same", "THETA_API_KEY": "same"}):
            with self.subTest(overrides=overrides), patch.dict(os.environ, overrides, clear=True):
                with self.assertRaises(ValueError):
                    bot_commands(parse_args([]))

    def test_invalid_mode_server_and_game_length_are_rejected(self):
        with redirect_stderr(StringIO()):
            for options in (["--mode", "v2"], ["--playing-ticks", "0"], ["--playing-ticks", "100001"],
                            ["--server", "file:///tmp/server"], ["--server", "http://localhost:8080?key=1"]):
                with self.subTest(options=options), self.assertRaises(SystemExit):
                    parse_args(options)


class EightBotHttpTests(unittest.TestCase):
    def test_eight_real_bots_connect_and_exit_in_each_mode(self):
        for mode in ("v3", "v4", "mixed"):
            with self.subTest(mode=mode):
                self.run_mode(mode)

    def run_mode(self, mode):
        bots = roster(mode)
        connected = set()
        lock, release = threading.Lock(), threading.Event()
        credentials = {f"eight-test-{spec.team.lower()}": f"Team {spec.team}" for spec in bots}
        mutations = []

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
                key = self.headers.get("X-Api-Key")
                if key not in credentials:
                    self.send_error(401)
                elif self.path == "/teams/me":
                    self.send_json({"teamName": credentials[key], "balance": 0})
                elif self.path == "/suppliers":
                    self.send_json([{"id": 7, "name": "Drill", "productCategory": "PRODUCE", "qualityTier": "STANDARD",
                                     "pricePerUnit": 18, "capacityPerTick": 100, "usedCapacity": 0}])
                elif self.path == "/game/state":
                    self.send_json({"phase": "LOBBY", "tick": 0, "stores": [], "zones": [], "auctionSettings": {}})
                elif self.path == "/game/map":
                    self.send_json({"data": None})
                elif self.path == "/stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.event("tick", {"phase": "LOBBY", "tick": 0})
                    with lock:
                        connected.add(credentials[key])
                        if len(connected) == 8:
                            release.set()
                    if release.wait(10):
                        self.event("tick", {"phase": "FINISHED", "tick": 50})
                else:
                    self.send_error(404)

            def do_POST(self):
                mutations.append(self.path)
                self.send_error(400)

            do_PUT = do_POST
            do_DELETE = do_POST

        launcher = Path(__file__).resolve().parents[1] / "run_eight_bots.py"
        env = os.environ.copy()
        env.update({f"{spec.team.upper()}_API_KEY": f"eight-test-{spec.team.lower()}" for spec in bots})
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory() as working_dir:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                result = subprocess.run([sys.executable, str(launcher), "--mode", mode,
                                         "--server", f"http://127.0.0.1:{server.server_port}"],
                                        cwd=working_dir, env=env, capture_output=True, text=True, timeout=20)
            finally:
                release.set()
                server.shutdown()
                worker.join(timeout=2)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(connected, set(credentials.values()))
        self.assertEqual(mutations, [])
        self.assertEqual(result.stdout.count("SSE stream connected"), 8)
        self.assertIn("8 bots launched", result.stdout)
        starting = [line for line in result.stdout.splitlines() if line.startswith("Starting Team")]
        self.assertEqual(starting, [f"Starting Team {spec.team} (V{spec.version})" for spec in bots])
        self.assertTrue(all(key not in result.stdout + result.stderr for key in credentials))


if __name__ == "__main__":
    unittest.main()
