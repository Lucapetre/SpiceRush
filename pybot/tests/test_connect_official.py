"""Unit tests for the official server connection launcher connect_official.py."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import logging
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import connect_official  # noqa: E402


class ConnectOfficialTests(unittest.TestCase):
    def test_defaults_load_final_sniper_with_default_name_and_persist(self):
        with patch.dict("os.environ", {}, clear=True):
            settings, args = connect_official.build_bot_settings([
                "--server", "https://official.example.com/",
                "--api-key", "secret-official-key-1234",
            ])
        self.assertEqual(settings.server, "https://official.example.com")
        self.assertEqual(settings.api_key, "secret-official-key-1234")
        self.assertEqual(settings.display_name, connect_official.DEFAULT_BOT_NAME)
        self.assertTrue(settings.auction_sniping)
        self.assertEqual(settings.playing_ticks, 500)
        self.assertTrue(settings.persist)
        self.assertEqual(args.model.name, "final-sniper.json")

    def test_custom_name_and_no_rename(self):
        settings, _ = connect_official.build_bot_settings([
            "--server", "http://10.0.0.5:8080",
            "--api-key", "key-1",
            "--name", "Echipa Noastra",
        ])
        self.assertEqual(settings.display_name, "Echipa Noastra")

        settings_no_rename, _ = connect_official.build_bot_settings([
            "--server", "http://10.0.0.5:8080",
            "--api-key", "key-1",
            "--no-rename",
        ])
        self.assertIsNone(settings_no_rename.display_name)

    def test_overrides_and_passthrough_flags(self):
        settings, _ = connect_official.build_bot_settings([
            "--server", "https://official.example.com",
            "--api-key", "key-2",
            "--playing-ticks", "250",
            "--no-persist",
            "--demand-per-customer", "2.0",
        ])
        self.assertEqual(settings.playing_ticks, 250)
        self.assertFalse(settings.persist)
        self.assertAlmostEqual(settings.demand_per_customer, 2.0)

    def test_interactive_prompts_and_key_not_printed(self):
        secret = "super-secret-official-key-999"
        stdout = StringIO()
        with tempfile.TemporaryDirectory() as tmpdir, \
                patch.dict("os.environ", {}, clear=True), \
                patch("builtins.input", return_value="https://contest.example.org:8443/"), \
                patch("connect_official.getpass.getpass", return_value=secret), \
                patch("connect_official.Bot") as bot_cls, \
                redirect_stdout(stdout):
            rc = connect_official.main(["--log-dir", tmpdir, "--name", "Team Alpha"])
            self.assertEqual(rc, 0)
            bot_cls.assert_called_once()
            settings = bot_cls.call_args.args[0]
            self.assertEqual(settings.server, "https://contest.example.org:8443")
            self.assertEqual(settings.api_key, secret)
            self.assertEqual(settings.display_name, "Team Alpha")
            bot_cls.return_value.run.assert_called_once_with()
            out = stdout.getvalue()
            self.assertNotIn(secret, out)
            self.assertIn("Team Alpha", out)
            self.assertTrue(list(Path(tmpdir).glob("official-*.log")))
            logging.getLogger().handlers.clear()

    def test_rejects_invalid_server_and_long_display_name_before_bot(self):
        with patch("connect_official.Bot") as bot_cls:
            for bad_url in ("ftp://bad.example.com", "not-a-url", "http://bad.example.com?x=1", "http://bad.example.com:99999"):
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as err:
                    connect_official.main(["--server", bad_url, "--api-key", "key-1"])
                self.assertEqual(err.exception.code, 2)
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as err:
                connect_official.main([
                    "--server", "https://official.example.com",
                    "--api-key", "key-1",
                    "--name", "A" * 41,
                ])
            self.assertEqual(err.exception.code, 2)
        bot_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
