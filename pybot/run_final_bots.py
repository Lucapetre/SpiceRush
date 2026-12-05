"""Launch ten final-model bots; ask for the server and API keys at runtime."""
from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
import getpass
import json
import multiprocessing as mp
from pathlib import Path
import signal
import sys
import tempfile
import time
import traceback
from urllib.parse import urlsplit

from spicebot.__main__ import main as bot_main
from spicebot.config import parse_args as bot_settings

ROOT = Path(__file__).resolve().parent
BOT_COUNT = 10


def load_keys(path: Path) -> list[str]:
    data = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(data, dict):
        data = data.get('keys', data.get('teams'))
    if not isinstance(data, list) or len(data) != BOT_COUNT:
        raise ValueError(f'keys JSON must contain an array of exactly {BOT_COUNT} API keys')
    data = [entry.get('apiKey') if isinstance(entry, dict) else entry for entry in data]
    if any(not isinstance(key, str) or not key.strip() for key in data):
        raise ValueError('every API key must be a nonempty string')
    keys = [key.strip() for key in data]
    if len(set(keys)) != BOT_COUNT:
        raise ValueError('every API key must be different')
    return keys


def read_keys(count: int = BOT_COUNT) -> list[str]:
    keys: list[str] = []
    print(f'Enter {count} different API keys. Enter one per prompt, or paste a comma/space-separated batch.')
    while len(keys) < count:
        value = getpass.getpass(f'API key {len(keys) + 1}/{count} (hidden): ')
        batch = value.replace(',', ' ').split()
        if not batch:
            print('Enter at least one API key.')
        elif len(keys) + len(batch) > count:
            print(f'Only {count - len(keys)} keys are still needed; try again.')
        elif len(set(batch)) != len(batch) or set(batch).intersection(keys):
            print('Duplicate key supplied. Use a different key for every bot; try again.')
        else:
            keys.extend(batch)
    return keys


def bot_options(server: str, model: Path, persist: bool) -> list[str]:
    options = ['--server', server, '--model', str(model), '--playing-ticks', '500']
    if persist:
        options.append('--persist')
    return options


def _run_bot(options: list[str], log_path: Path) -> None:
    # The parent handles Ctrl+C and stops the entire group together.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    with log_path.open('w', encoding='utf-8', buffering=1) as log:
        with redirect_stdout(log), redirect_stderr(log):
            try:
                result = bot_main(options)
            except Exception:
                traceback.print_exc()
                result = 1
            raise SystemExit(result)


def stop_bots(processes: list[mp.Process]) -> None:
    for process in processes:
        if process.is_alive():
            process.terminate()
    deadline = time.monotonic() + 5
    for process in processes:
        process.join(timeout=max(0, deadline - time.monotonic()))
    for process in processes:
        if process.is_alive():
            process.kill()
            process.join()
        process.close()


def run_bots(options: list[str], keys: list[str], log_dir: Path) -> int:
    if len(keys) != BOT_COUNT or len(set(keys)) != BOT_COUNT:
        raise ValueError(f'Exactly {BOT_COUNT} distinct API keys are required')
    context = mp.get_context('spawn')
    processes = []
    failed = False
    try:
        for index, key in enumerate(keys, 1):
            log_path = log_dir / f'bot-{index:02d}.log'
            # Spawn passes these arguments through an internal pipe, not OS command-line arguments.
            process = context.Process(target=_run_bot, name=f'final-bot-{index:02d}',
                                      args=([*options, '--api-key', key], log_path))
            process.start()
            processes.append(process)
            print(f'Started bot {index:02d}, PID {process.pid}; log: {log_path}', flush=True)
        remaining = list(enumerate(processes, 1))
        while remaining:
            for index, process in remaining[:]:
                if process.exitcode is not None:
                    failed |= process.exitcode != 0
                    print(f'Bot {index:02d} exited with code {process.exitcode}.', flush=True)
                    remaining.remove((index, process))
            if remaining:
                time.sleep(0.25)
    except KeyboardInterrupt:
        print('\nStopping all bots...', flush=True)
        return 130
    finally:
        stop_bots(processes)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--server', help='game server URL; prompted when omitted')
    parser.add_argument('--keys-file', type=Path,
                        help='10 API keys: an array, {"keys": [...]}, or a LAN export with teams[].apiKey')
    parser.add_argument('--model', type=Path, default=ROOT / 'models/final-sniper.json')
    parser.add_argument('--log-dir', type=Path, default=ROOT / 'logs', help='parent directory for this run\'s logs')
    parser.add_argument('--persist', action='store_true', help='keep each bot running for subsequent games')
    args = parser.parse_args(argv)
    try:
        server = (args.server if args.server is not None
                  else input('Server URL [http://localhost:8080]: ')).strip().rstrip('/')
        server = server or 'http://localhost:8080'
        try:
            url = urlsplit(server)
            valid_url = url.scheme in ('http', 'https') and url.hostname is not None
            url.port  # validate an explicitly supplied port as well
        except ValueError:
            valid_url = False
        if not valid_url:
            parser.error('--server must be an absolute http:// or https:// URL')
        options = bot_options(server, args.model.resolve(), args.persist)
        # Validate the model and all settings before asking for credentials or launching any bots.
        bot_settings([*options, '--api-key', 'launcher-preflight'])
        if args.keys_file is None:
            keys = read_keys()
        else:
            try:
                keys = load_keys(args.keys_file)
            except (OSError, ValueError) as error:
                parser.error(f'cannot read keys file: {error}')
        args.log_dir.mkdir(parents=True, exist_ok=True)
        prefix = datetime.now().strftime('final-bots-%Y%m%d-%H%M%S-')
        log_dir = Path(tempfile.mkdtemp(prefix=prefix, dir=args.log_dir)).resolve()
        print(f'Launching {BOT_COUNT} bots at 500 ticks. Logs: {log_dir}', flush=True)
        print('Keep this terminal open. Ctrl+C stops all bots.', flush=True)
        return run_bots(options, keys, log_dir)
    except (KeyboardInterrupt, EOFError):
        print('\nCancelled.', flush=True)
        return 130
    except OSError as error:
        print(f'Could not launch the bots: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    mp.freeze_support()
    raise SystemExit(main())
