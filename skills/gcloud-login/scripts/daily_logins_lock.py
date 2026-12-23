#!/usr/bin/env python3
"""The daily-logins run lock: tells gcloud-login that a daily-logins run is refreshing an account.

While daily-logins refreshes gcloud credentials on a host, it holds an exclusive
flock on ``$XDG_STATE_HOME/daily-logins/run.lock`` (default
``~/.local/state/daily-logins/run.lock``) and writes into it which accounts it
refreshes. The kernel drops the lock when the holder exits for any reason,
SIGKILL and crashes included, so a stale file never looks like a live run.

The gcloud-login helper calls ``live_run()`` before it starts a login. If a live
run covers its account, it waits for that run instead of starting a second login.

CLI (daily-logins runs ``hold`` on the Mac over SSH, with this file's source
sent on the command line, so a stale Mac checkout cannot break it):

    daily_logins_lock.py hold --accounts a@x,b@y [--label TEXT] [--max-seconds N]
        Takes the lock, prints "locked", and keeps it until stdin reaches EOF
        (the SSH session ends) or N seconds pass. Exit 3 if another run holds it.
    daily_logins_lock.py status
        Prints the live run as JSON and exits 0, or prints "none" and exits 1.
    daily_logins_lock.py --self-test
"""

from __future__ import annotations

import argparse
import datetime as dt
import errno
import fcntl
import json
import os
from pathlib import Path
import select
import socket
import sys
import tempfile
import time
from typing import Any, Optional, Sequence

STATE_DIR_NAME = "daily-logins"
LOCK_NAME = "run.lock"
ACQUIRE_SECONDS = 5.0
# A holder on the Mac also stops on its own after this long, in case its SSH
# session hangs without an EOF.
DEFAULT_MAX_SECONDS = 4 * 3600


def lock_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    return Path(state) / STATE_DIR_NAME / LOCK_NAME


class LockBusy(RuntimeError):
    """Another live daily-logins run holds the lock."""


class RunLock:
    """Holds the run lock for the life of the object; release() or exit drops it."""

    def __init__(self, accounts: Sequence[str], label: str, path: Optional[Path] = None) -> None:
        self.path = path or lock_path()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        # A status check takes a shared lock for a moment, so retry briefly.
        deadline = time.monotonic() + ACQUIRE_SECONDS
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if error.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                    os.close(self.fd)
                    raise
                if time.monotonic() >= deadline:
                    holder = read_record(self.fd)
                    os.close(self.fd)
                    raise LockBusy(describe(holder)) from None
                time.sleep(0.2)
        record = {
            "accounts": sorted({a.casefold() for a in accounts}),
            "label": label,
            "host": socket.gethostname(),
            "pid": os.getpid(),
            "started": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        os.ftruncate(self.fd, 0)
        os.pwrite(self.fd, json.dumps(record).encode("utf-8"), 0)
        os.fsync(self.fd)

    def release(self) -> None:
        if self.fd is not None:
            # Keep the file: deleting it would let two holders lock two inodes.
            os.close(self.fd)
            self.fd = None

    def __enter__(self) -> "RunLock":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


def read_record(fd: int) -> dict[str, Any]:
    try:
        data = os.pread(fd, 65536, 0)
        record = json.loads(data.decode("utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def live_run(path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """The live run's record, or None. A record that cannot be read covers every account."""
    path = path or lock_path()
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                raise
            return read_record(fd)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return None
    finally:
        os.close(fd)


def covers(record: Optional[dict[str, Any]], account: str) -> bool:
    if record is None:
        return False
    accounts = record.get("accounts")
    if not isinstance(accounts, list) or not accounts:
        return True  # the holder is still writing, or wrote nothing readable
    return account.casefold() in {str(a).casefold() for a in accounts}


def describe(record: Optional[dict[str, Any]]) -> str:
    if not record:
        return "a daily-logins run (details not readable yet)"
    return (
        f"{record.get('label') or 'a daily-logins run'} "
        f"(pid {record.get('pid', '?')} on {record.get('host', '?')}, "
        f"started {record.get('started', '?')})"
    )


def hold(accounts: Sequence[str], label: str, max_seconds: float) -> int:
    try:
        lock = RunLock(accounts, label)
    except LockBusy as error:
        print(f"busy: {error}", flush=True)
        return 3
    try:
        print("locked", flush=True)
        deadline = time.monotonic() + max_seconds
        while time.monotonic() < deadline:
            ready, _, _ = select.select([sys.stdin], [], [], min(30.0, max(0.1, deadline - time.monotonic())))
            if ready and not os.read(sys.stdin.fileno(), 4096):
                break
    except KeyboardInterrupt:
        pass
    finally:
        lock.release()
    return 0


def self_test() -> int:
    import subprocess

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["XDG_STATE_HOME"] = tmp
        path = lock_path()
        assert live_run() is None, "no file: no run"
        with RunLock(["Juan@T0Trade.com"], "test run"):
            record = live_run()
            assert record is not None and covers(record, "juan@t0trade.com")
            assert not covers(record, "juan@s01issuer.com")
            try:
                RunLock(["juan@s01issuer.com"], "second")
            except LockBusy:
                pass
            else:
                raise AssertionError("a second holder must be refused")
        assert path.exists() and live_run() is None, "released: file stays, no live run"
        assert covers({}, "juan@t0trade.com"), "an unreadable record covers every account"

        # A holder killed with SIGKILL leaves no live run.
        child = subprocess.Popen(
            [sys.executable, __file__, "hold", "--accounts", "juan@t0trade.com"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        assert child.stdout is not None and child.stdout.readline().strip() == "locked"
        assert covers(live_run(), "juan@t0trade.com")
        child.kill()
        child.wait(timeout=5)
        assert live_run() is None, "SIGKILL must release the lock"

        # The SSH-style holder releases on stdin EOF.
        child = subprocess.Popen(
            [sys.executable, __file__, "hold", "--accounts", "juan@t0trade.com,juan@s01issuer.com"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        assert child.stdout is not None and child.stdout.readline().strip() == "locked"
        assert covers(live_run(), "juan@s01issuer.com")
        busy = subprocess.run(
            [sys.executable, __file__, "hold", "--accounts", "x@y"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
        )
        assert busy.returncode == 3 and busy.stdout.startswith("busy:"), busy
        assert child.stdin is not None
        child.stdin.close()
        assert child.wait(timeout=5) == 0
        assert live_run() is None, "EOF must release the lock"
    print("self-test passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--self-test", action="store_true")
    sub = parser.add_subparsers(dest="command")
    hold_parser = sub.add_parser("hold")
    hold_parser.add_argument("--accounts", required=True, help="comma list")
    hold_parser.add_argument("--label", default="daily-logins")
    hold_parser.add_argument("--max-seconds", type=float, default=DEFAULT_MAX_SECONDS)
    sub.add_parser("status")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.command == "hold":
        accounts = [a for a in args.accounts.split(",") if a]
        return hold(accounts, args.label, args.max_seconds)
    if args.command == "status":
        record = live_run()
        if record is None:
            print("none")
            return 1
        print(json.dumps(record))
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
