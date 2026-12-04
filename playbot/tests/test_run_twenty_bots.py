"""Private-roster validation, version assignment and waiting-connection handoff."""

from contextlib import redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_six_bots import bot_commands
from run_twenty_bots import load_roster, parse_args, wait_for_game


class TwentyBotTests(unittest.TestCase):
    def credentials(self):
        return {"teams": [{"id": index + 1, "name": f"Team Player{index + 1}", "apiKey": f"unique-test-key-{index}"}
                          for index in range(20)]}

    def test_exact_roster_counts_and_real_bot_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "roster.json"
            path.write_text(json.dumps(self.credentials()))
            for mode, counts in (("mixed", (10, 10)), ("v3", (20, 0)), ("v4", (0, 20))):
                args = parse_args(["--roster", str(path), "--mode", mode, "--playing-ticks", "75", "--v4-auto-ticks"])
                specs = load_roster(path, mode)
                self.assertEqual((sum(s.version == 3 for s in specs), sum(s.version == 4 for s in specs)), counts)
                with patch.dict(os.environ, {}, clear=True):
                    commands = bot_commands(args, specs)
                self.assertEqual(len(commands), 20)
                for spec, command in commands:
                    self.assertEqual(Path(command[2]).name, f"bot_v{spec.version}.py")
                    flag = "--auction-ticks" if spec.version == 4 else "--playing-ticks"
                    self.assertEqual(command[command.index(flag) + 1], "75")

    def test_invalid_private_rosters_never_echo_keys(self):
        for problem in ("short", "duplicate-name", "duplicate-key", "spectator", "empty-key"):
            data = self.credentials()
            if problem == "short":
                data["teams"].pop()
            elif problem == "duplicate-name":
                data["teams"][1]["name"] = data["teams"][0]["name"]
            elif problem == "duplicate-key":
                data["teams"][1]["apiKey"] = data["teams"][0]["apiKey"]
            elif problem == "spectator":
                data["teams"][0]["name"] = "Spectator"
            else:
                data["teams"][0]["apiKey"] = " "
            with self.subTest(problem=problem), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "roster.json"
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError) as error:
                    load_roster(path, "mixed")
                self.assertNotIn("unique-test-key", str(error.exception))

    def test_finished_state_keeps_20_connections_until_lobby_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "roster.json"
            path.write_text(json.dumps(self.credentials()))
            args = parse_args(["--roster", str(path)])
            with patch.dict(os.environ, {}, clear=True):
                commands = bot_commands(args, load_roster(path, "mixed"))
        clients = [MagicMock() for _ in range(20)]
        clients[0].game_state.side_effect = [{"phase": "FINISHED"}, {"phase": "LOBBY"}]
        stop = MagicMock()
        stop.is_set.return_value = False
        stop.wait.return_value = False
        with patch("run_twenty_bots.Client", side_effect=clients), patch("run_twenty_bots.threading.Event", return_value=stop), \
                patch("run_twenty_bots.report"):
            self.assertTrue(wait_for_game("http://localhost:8080", commands))
        for client in clients:
            client.open_stream.assert_called_once()
            client.open_stream.return_value.__exit__.assert_called_once()

    def test_invalid_settings_are_rejected(self):
        with redirect_stderr(StringIO()):
            for options in (["--playing-ticks", "0"], ["--playing-ticks", "100001"], ["--server", "file:///tmp"]):
                with self.subTest(options=options), self.assertRaises(SystemExit):
                    parse_args(options)


if __name__ == "__main__":
    unittest.main()
