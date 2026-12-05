"""Saved native models launch with the same effective strategy as training."""
from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spicebot.__main__ import main
from spicebot.config import AUCTION_FIELDS, GAME_FIELDS, TRADING_FIELDS, Settings, parse_args
from spicesim.evolve import Member
from spicesim.runtime import make_settings

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / 'models/final.json'


class BotModelTests(unittest.TestCase):
    def test_existing_cli_defaults_remain_unchanged(self):
        self.assertEqual(parse_args(['--api-key', 'test']),
                         Settings(server='http://localhost:8080', api_key='test'))

    def test_sniper_export_matches_frozen_finalist_and_completed_holdout(self):
        path = ROOT / 'models/final-sniper.json'
        profile = json.loads(path.read_text())
        session = ROOT / 'spicesim/training/sessions' / profile['source']['session']
        frozen = json.loads((session / 'frozen-finalists.json').read_text())
        self.assertEqual(profile['params'], frozen['challenger'])
        self.assertEqual(profile['source']['fingerprint'],
                         Member(profile['name'], 'spice', profile['params']).fingerprint)
        actual = parse_args(['--api-key', 'test', '--model', str(path)])
        self.assertTrue(actual.auction_sniping)
        self.assertEqual(actual.playing_ticks, 500)
        self.assertEqual(actual.snipe_cap_fraction, 0.2)
        for mode in ('lan', 'mixed'):
            self.assertEqual(profile['validation'][mode]['games'], 40)
            self.assertEqual(profile['validation'][mode]['dnq'], 0)

    def test_final_profile_matches_the_last_iteration_and_its_simulator_settings(self):
        profile = json.loads(MODEL.read_text())
        source = ROOT / 'spicesim/training/sessions' / profile['source']['session']
        best = json.loads((source / 'best.json').read_text())
        self.assertEqual(profile['params'], best['params'])
        self.assertEqual(profile['source']['iteration'], best['iteration'])
        self.assertEqual(Member(profile['name'], 'spice', profile['params']).fingerprint,
                         best['metrics']['fingerprint'])
        expected = make_settings('test', dict(best['params']), 500)
        actual = parse_args(['--api-key', 'test', '--model', str(MODEL)])
        for field in GAME_FIELDS + AUCTION_FIELDS + TRADING_FIELDS:
            self.assertEqual(getattr(actual, field), getattr(expected, field), field)
        self.assertEqual(actual.playing_ticks, 500)
        self.assertFalse(actual.first_store_fallback)
        self.assertFalse(actual.queue_patience)

    def test_explicit_flags_override_model_values_in_either_argument_order(self):
        overrides = ['--preferred-duration', '50', '--queue-patience', '--no-shade-bids']
        for args in (overrides + ['--model', str(MODEL)], ['--model', str(MODEL)] + overrides):
            actual = parse_args(['--api-key', 'test', *args])
            self.assertEqual(actual.preferred_duration, 50)
            self.assertTrue(actual.queue_patience)
            self.assertFalse(actual.shade_bids)

    def test_accepts_training_snapshots_and_plain_settings_without_a_training_dependency(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'model.json'
            for value in ({'safety_stock': 0.0, 'queue_patience': False},
                          {'name': 'trained', 'kind': 'spice',
                           'params': {'safety_stock': 0.0, 'queue_patience': False}}):
                path.write_text(json.dumps(value))
                actual = parse_args(['--api-key', 'test', '--model', str(path)])
                self.assertEqual(actual.safety_stock, 0.0)
                self.assertFalse(actual.queue_patience)

    def test_invalid_profiles_fail_before_connecting(self):
        bad = [[], {'kind': 'evo', 'params': {}}, {'params': []}, {'params': {}, 'settings': []},
               {'params': {'server': 'http://example.test'}}, {'safety_stock': 'lots'},
               {'preferred_duration': True}, {'queue_patience': 1}, {'safety_stock': float('nan')}]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'bad.json'
            for value in bad:
                path.write_text(json.dumps(value))
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                    parse_args(['--api-key', 'test', '--model', str(path)])
                self.assertEqual(error.exception.code, 2)
            path.write_text('{broken')
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                parse_args(['--api-key', 'test', '--model', str(path)])

    def test_live_entry_point_passes_the_model_and_connection_options_to_the_bot(self):
        with patch('spicebot.__main__.Bot') as bot:
            self.assertEqual(main(['--server', 'http://example.test:8080/', '--api-key', 'test',
                                   '--model', str(MODEL), '--persist', '--log-level', 'WARNING']), 0)
        settings = bot.call_args.args[0]
        self.assertEqual(settings.server, 'http://example.test:8080')
        self.assertTrue(settings.persist)
        self.assertEqual(settings.playing_ticks, 500)
        self.assertEqual(settings.preferred_duration, 20)
        self.assertFalse(settings.queue_patience)
        bot.return_value.run.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
