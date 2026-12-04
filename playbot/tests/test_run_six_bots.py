"""Launcher assignment, cleanup and six real bot connections against HTTP/SSE."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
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
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_six_bots import BOTS, bot_commands, run_bots


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.args = argparse.Namespace(server="http://localhost:9000", playing_ticks=75, log_level="debug")

    def test_exact_assignments_and_forwarded_settings(self):
        with patch.dict(os.environ, {}, clear=True):
            commands = bot_commands(self.args)
        self.assertEqual([(spec.team, spec.version) for spec, _ in commands],
                         [("Alpha", 3), ("Beta", 3), ("Gamma", 4), ("Delta", 4), ("Epsilon", 3), ("Zeta", 4)])
        for spec, command in commands:
            self.assertEqual(command[0], sys.executable)
            self.assertEqual(Path(command[2]).name, f"bot_v{spec.version}.py")
            self.assertEqual(command[command.index("--server") + 1], self.args.server)
            self.assertEqual(command[command.index("--playing-ticks") + 1], "75")
            self.assertEqual(command[command.index("--api-key") + 1], spec.default_key)

    def test_environment_keys_override_defaults_and_reject_duplicates(self):
        with patch.dict(os.environ, {"ALPHA_API_KEY": "custom-alpha"}, clear=True):
            commands = bot_commands(self.args)
            self.assertIn("custom-alpha", commands[0][1])
        for overrides in ({"ALPHA_API_KEY": " "}, {"ALPHA_API_KEY": "same", "BETA_API_KEY": "same"}):
            with self.subTest(overrides=overrides), patch.dict(os.environ, overrides, clear=True):
                with self.assertRaises(ValueError):
                    bot_commands(self.args)

    def test_failed_child_stops_the_other_children(self):
        children = [Mock() for _ in BOTS]
        for index, child in enumerate(children):
            child.stdout = StringIO("")
            child.poll.return_value = 1 if index == 1 else None
            child.wait.return_value = 0
        with patch.dict(os.environ, {}, clear=True):
            commands = bot_commands(self.args)
        with patch("run_six_bots.subprocess.Popen", side_effect=children), redirect_stdout(StringIO()):
            self.assertEqual(run_bots(commands, threading.Event()), 1)
        children[1].terminate.assert_not_called()
        for index, child in enumerate(children):
            if index != 1:
                child.terminate.assert_called_once()
            child.wait.assert_called_once()

    def test_partial_launch_failure_cleans_up_already_started_child(self):
        child = Mock()
        child.stdout = StringIO("")
        child.poll.return_value = None
        child.wait.return_value = 0
        with patch.dict(os.environ, {}, clear=True):
            commands = bot_commands(self.args)
        with patch("run_six_bots.subprocess.Popen", side_effect=[child, OSError("process limit")]), redirect_stdout(StringIO()):
            self.assertEqual(run_bots(commands, threading.Event()), 1)
        child.terminate.assert_called_once()
        child.wait.assert_called_once()


class LauncherHttpTests(unittest.TestCase):
    def test_all_six_real_bots_connect_and_exit_without_starting_the_game(self):
        connected = set()
        lock, release = threading.Lock(), threading.Event()
        credentials = {f"launcher-test-{spec.team.lower()}": f"Team {spec.team}" for spec in BOTS}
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
                    return
                if self.path == "/teams/me":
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
                        if len(connected) == 6:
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

        launcher = Path(__file__).resolve().parents[1] / "run_six_bots.py"
        env = os.environ.copy()
        env.update({f"{spec.team.upper()}_API_KEY": f"launcher-test-{spec.team.lower()}" for spec in BOTS})
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory() as working_dir:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                result = subprocess.run([sys.executable, str(launcher), "--server", f"http://127.0.0.1:{server.server_port}"],
                                        cwd=working_dir, env=env, capture_output=True, text=True, timeout=20)
            finally:
                release.set()
                server.shutdown()
                worker.join(timeout=2)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(connected, set(credentials.values()))
        self.assertEqual(mutations, [])
        output = result.stdout + result.stderr
        self.assertEqual(output.count("SSE stream connected"), 6)
        starting = [line for line in result.stdout.splitlines() if line.startswith("Starting Team")]
        self.assertEqual(starting, [f"Starting Team {spec.team} (V{spec.version})" for spec in BOTS])
        self.assertTrue(all(key not in output for key in credentials))


if __name__ == "__main__":
    unittest.main()
