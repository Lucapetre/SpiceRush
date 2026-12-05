"""Run match workers on another PC, using portable spawned Python processes.

    python -m spicesim.worker --coordinator http://MAIN_PC:8765 --token SHARED_TOKEN --workers 4
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import math
import multiprocessing as mp
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
import os
import socket
import threading
import time
from urllib.error import URLError

from .distributed import Client, TOKEN_ENV, execute_payload, runtime_signature


def _execute(payload, connection) -> None:
    try:
        connection.send(execute_payload(payload))
    finally:
        connection.close()


@dataclass
class Slot:
    lease: dict
    process: BaseProcess
    connection: Connection
    result: dict | None = None

    def close(self) -> None:
        if self.process.is_alive():
            self.process.terminate()
        self.process.join(timeout=5)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(timeout=5)
        self.connection.close()
        self.process.close()


def run_worker(url: str, token: str, workers: int, name: str, *, stop=None,
               connect_timeout: float = 60, poll_seconds: float = 0.25, quiet: bool = False) -> None:
    if (workers < 1 or not math.isfinite(connect_timeout) or connect_timeout <= 0
            or not math.isfinite(poll_seconds) or poll_seconds <= 0):
        raise ValueError("worker count and timeout intervals must be positive")
    stop = stop if stop is not None else threading.Event()
    client = Client(url, token)
    signature = runtime_signature()
    last_contact = time.monotonic()

    def call(endpoint, body):
        nonlocal last_contact
        result = client.call(endpoint, body)
        last_contact = time.monotonic()
        return result

    registration = None
    while not stop.is_set() and registration is None:
        try:
            registration = call("/register", {"name": name, "signature": signature})
        except (URLError, TimeoutError, OSError) as error:
            if time.monotonic() - last_contact >= connect_timeout:
                raise ConnectionError(f"Cannot reach training coordinator: {error}") from error
            stop.wait(1)
    if registration is None:
        return
    worker_id = registration["worker_id"]
    interval = registration["lease_seconds"] / 3
    next_heartbeat = time.monotonic() + interval
    if not quiet:
        print(f"Connected as {name}: {workers} match processes", flush=True)
    context = mp.get_context("spawn")
    slots: dict[str, Slot] = {}
    try:
        while not stop.is_set():
            try:
                for job_id, slot in list(slots.items()):
                    if slot.result is None:
                        if slot.connection.poll():
                            try:
                                slot.result = slot.connection.recv()
                            except (EOFError, OSError):
                                slot.result = {**slot.lease["payload"]["scenario"], "error": "Match subprocess closed without a result"}
                        elif not slot.process.is_alive():
                            slot.result = {**slot.lease["payload"]["scenario"],
                                           "error": f"Match subprocess exited with code {slot.process.exitcode}"}
                    if slot.result is not None:
                        response = call("/result", {"worker_id": worker_id, "job_id": job_id,
                                                   "lease_id": slot.lease["lease_id"], "result": slot.result})
                        if not quiet:
                            print(f"Match {slot.result['index']}: {response['status']}", flush=True)
                        slot.close()
                        del slots[job_id]
                if slots and time.monotonic() >= next_heartbeat:
                    leases = [{"job_id": key, "lease_id": slot.lease["lease_id"]} for key, slot in slots.items()]
                    reply = call("/heartbeat", {"worker_id": worker_id, "leases": leases})
                    for job_id, valid in reply["valid"].items():
                        if not valid and job_id in slots:
                            slots.pop(job_id).close()
                    next_heartbeat = time.monotonic() + interval
                while len(slots) < workers and not stop.is_set():
                    lease = call("/claim", {"worker_id": worker_id})
                    if lease["status"] == "finished":
                        return
                    if lease["status"] == "wait":
                        break
                    receive, send = context.Pipe(duplex=False)
                    process = context.Process(target=_execute, args=(lease["payload"], send))
                    try:
                        process.start()
                    except BaseException:
                        receive.close()
                        send.close()
                        raise
                    send.close()
                    slots[lease["job_id"]] = Slot(lease, process, receive)
                    next_heartbeat = min(next_heartbeat, time.monotonic() + interval)
            except (URLError, TimeoutError, OSError) as error:
                if time.monotonic() - last_contact >= connect_timeout:
                    raise ConnectionError(f"Lost training coordinator: {error}") from error
                stop.wait(1)
                continue
            stop.wait(min(poll_seconds, interval / 2))
    finally:
        for slot in slots.values():
            slot.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--coordinator", required=True, help="http://MAIN_PC_LAN_IP:8765")
    parser.add_argument("--token", default=os.environ.get(TOKEN_ENV), help=f"shared token; defaults to {TOKEN_ENV}")
    parser.add_argument("--workers", type=int, default=min(8, mp.cpu_count()))
    parser.add_argument("--name", default=f"{socket.gethostname()}-{os.getpid()}")
    parser.add_argument("--connect-timeout", type=float, default=60)
    args = parser.parse_args(argv)
    if not args.token or args.workers < 1 or not math.isfinite(args.connect_timeout) or args.connect_timeout <= 0:
        parser.error("a shared token, workers >= 1 and a positive connect timeout are required")
    try:
        run_worker(args.coordinator, args.token, args.workers, args.name, connect_timeout=args.connect_timeout)
    except KeyboardInterrupt:
        return 0
    except Exception as error:  # noqa: BLE001
        parser.exit(1, f"Worker stopped: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
