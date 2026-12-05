"""Ten bot credentials, startup, per-bot logs and group shutdown."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import run_final_bots as launcher
from spicebot.config import parse_args


KEYS = [f'test-key-{i:02d}' for i in range(10)]


class FakeProcess:
    def __init__(self, number, *, target, name, args, exitcode=0, start_error=False):
        self.number, self.target, self.name, self.args = number, target, name, args
        self.exitcode, self.start_error = exitcode, start_error
        self.pid = None
        self.terminated = self.closed = self.killed = False

    def start(self):
        if self.start_error:
            raise OSError('could not start process')
        self.pid = 1000 + self.number

    def is_alive(self):
        return self.pid is not None and self.exitcode is None

    def terminate(self):
        self.terminated = True
        self.exitcode = -15

    def join(self, timeout=None):
        pass

    def kill(self):
        self.killed = True
        self.exitcode = -9

    def close(self):
        self.closed = True


class FinalBotsLauncherTests(unittest.TestCase):
    def test_interactive_keys_accept_batches_and_reprompt_without_echoing_bad_keys(self):
        answers = ['', ','.join(KEYS + ['extra']), f'{KEYS[0]},{KEYS[0]}',
                   KEYS[0], KEYS[0], ' '.join(KEYS[1:])]
        output = StringIO()
        with patch('run_final_bots.getpass.getpass', side_effect=answers), redirect_stdout(output):
            self.assertEqual(launcher.read_keys(), KEYS)
        self.assertIn('Duplicate', output.getvalue())
        for key in KEYS:
            self.assertNotIn(key, output.getvalue())

    def test_json_keys_accept_array_or_object_and_reject_invalid_or_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'keys.json'
            teams = [{'name': f'Team-{i}', 'apiKey': key} for i, key in enumerate(KEYS)]
            for value in (KEYS, {'keys': KEYS}, {'keys': [f' {k} ' for k in KEYS]},
                          teams, {'teams': teams, 'server': 'http://example.test:8080'}):
                path.write_text(json.dumps(value))
                self.assertEqual(launcher.load_keys(path), KEYS)
            for value in (KEYS[:9], KEYS + ['extra'], [KEYS[0]] * 10, {'keys': 'not-an-array'},
                          KEYS[:9] + [' '], KEYS[:9] + [None], KEYS[:9] + [123],
                          {'teams': teams[:9] + [{'name': 'Missing key'}]}):
                path.write_text(json.dumps(value))
                with self.assertRaises(ValueError) as error:
                    launcher.load_keys(path)
                for key in KEYS:
                    self.assertNotIn(key, str(error.exception))

    def context(self):
        processes = []

        def process(**kwargs):
            index = len(processes)
            item = FakeProcess(index, **kwargs)
            processes.append(item)
            return item

        return SimpleNamespace(Process=process), processes

    def test_all_ten_bots_receive_distinct_credentials_same_profile_and_separate_logs(self):
        context, processes = self.context()
        options = launcher.bot_options('http://example.test:8080', launcher.ROOT / 'models/final.json', True)
        output = StringIO()
        with patch('run_final_bots.mp.get_context', return_value=context) as spawn, redirect_stdout(output):
            self.assertEqual(launcher.run_bots(options, KEYS, Path('/test/logs')), 0)
        spawn.assert_called_once_with('spawn')
        self.assertEqual(len(processes), 10)
        settings = [parse_args(p.args[0]) for p in processes]
        self.assertEqual([s.api_key for s in settings], KEYS)
        self.assertTrue(all(s.playing_ticks == 500 and s.persist for s in settings))
        self.assertTrue(all(s.preferred_duration == 20 and not s.first_store_fallback for s in settings))
        self.assertEqual(len({p.args[1] for p in processes}), 10)
        self.assertTrue(all(p.closed for p in processes))
        for key in KEYS:
            self.assertNotIn(key, output.getvalue())

    def test_one_failed_bot_returns_failure_after_waiting_for_the_other_bots(self):
        context, processes = self.context()
        # Set the exit status after construction, before the monitor reads it.
        factory = context.Process

        def fail_fourth(**kwargs):
            process = factory(**kwargs)
            if process.number == 3:
                process.exitcode = 1
            return process

        context.Process = fail_fourth
        with patch('run_final_bots.mp.get_context', return_value=context), redirect_stdout(StringIO()):
            self.assertEqual(launcher.run_bots([], KEYS, Path('/test/logs')), 1)
        self.assertEqual(len(processes), 10)
        self.assertTrue(all(p.closed for p in processes))

    def test_ctrl_c_stops_every_running_child(self):
        context, processes = self.context()
        factory = context.Process

        def running(**kwargs):
            process = factory(**kwargs)
            process.exitcode = None
            return process

        context.Process = running
        with patch('run_final_bots.mp.get_context', return_value=context), \
                patch('run_final_bots.time.sleep', side_effect=KeyboardInterrupt), redirect_stdout(StringIO()):
            self.assertEqual(launcher.run_bots([], KEYS, Path('/test/logs')), 130)
        self.assertTrue(all(p.terminated and p.closed for p in processes))

    def test_failed_start_stops_already_started_children(self):
        context, processes = self.context()
        factory = context.Process

        def fail_third(**kwargs):
            process = factory(**kwargs)
            process.exitcode = None
            process.start_error = process.number == 2
            return process

        context.Process = fail_third
        with patch('run_final_bots.mp.get_context', return_value=context), redirect_stdout(StringIO()), \
                self.assertRaises(OSError):
            launcher.run_bots([], KEYS, Path('/test/logs'))
        self.assertTrue(all(p.terminated and p.closed for p in processes[:2]))

    def test_worker_errors_are_written_to_its_log(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'bot.log'
            with patch('run_final_bots.signal.signal'), \
                    patch('run_final_bots.bot_main', side_effect=RuntimeError('connection failed')), \
                    self.assertRaises(SystemExit) as error:
                launcher._run_bot([], path)
            self.assertEqual(error.exception.code, 1)
            self.assertIn('connection failed', path.read_text())

    def test_keys_file_skips_interactive_credentials_and_invalid_file_never_launches(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / 'keys.json'
            path.write_text(json.dumps(KEYS))
            with patch('run_final_bots.read_keys') as prompt, \
                    patch('run_final_bots.run_bots', return_value=0) as run, redirect_stdout(StringIO()):
                self.assertEqual(launcher.main(['--server', 'http://example.test:8080',
                                                '--keys-file', str(path), '--log-dir', str(root)]), 0)
                prompt.assert_not_called()
                self.assertEqual(run.call_args.args[1], KEYS)
                self.assertTrue(run.call_args.args[2].is_dir())
                settings = parse_args([*run.call_args.args[0], '--api-key', 'preflight-test'])
                self.assertTrue(settings.auction_sniping)
                self.assertEqual(settings.snipe_cap_fraction, 0.2)
                run.reset_mock()
                path.write_text('[]')
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    launcher.main(['--server', 'http://example.test:8080', '--keys-file', str(path)])
                run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
