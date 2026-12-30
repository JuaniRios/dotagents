#!/usr/bin/env python3
"""Refresh every login Juan's agents need, on juan-dev-server and the Mac.

Runs on juan-dev-server. It first asks Juan on Telegram and waits for "go";
it signs nothing in without that reply. Each Google sign-in then goes through
the gcloud-login skill's helpers over the same Telegram bot, one at a time. Tokens are then shared where one sign-in
can serve several places: the liquidity client's token also signs in to the
Alpaca gateway (it admits that OAuth client), the issuance client's production
token serves staging too (one OAuth client), and every cache file plus the
gcloud credentials go to the Mac over SSH.

This script never prints, logs, or puts on a command line a token, code, or
credential file. Files move file to file (or through an SSH stdin pipe) with
mode 600.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import html
import json
import os
import shutil
import sqlite3
import subprocess
import secrets
import select
import shlex
import sys
from pathlib import Path
from typing import Callable, Optional

HOME = Path.home()
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")
HELPERS = HOME / "Github/dotagents/skills/gcloud-login/scripts"
LOG_DIR = HOME / "Github/dotagents/data/daily-logins"
TELEGRAM_ENV = "~/.config/telegram-bot.env"  # same path on the Mac
sys.path.insert(0, str(HELPERS))
from telegram_bot import INBOX_SOCKET, TelegramBot, TelegramError  # noqa: E402
from daily_logins_lock import LockBusy, RunLock  # noqa: E402

CONFIRM_HOURS = 12
# A sign-in request with less than this left in the day is not sent.
MIN_REQUEST_SECONDS = 60
LOGIN_NAMES = {
    "server-gcloud-t0": "gcloud T0",
    "server-gcloud-s01": "gcloud S01",
    "liquidity-production": "liquidity production",
    "liquidity-staging": "liquidity staging",
    "issuance": "issuance",
}
MAC = "mac-logins"  # ssh alias in nix-darwin-config home/server.nix
T0 = "juan@t0trade.com"
S01 = "juan@s01issuer.com"
LOOPYLOUPE = "https://loopyloupe.t0trade.com/?gcp-iap-mode=CLEAR_LOGIN_COOKIE"
ALPACA_URL = {
    "production": "https://alpaca-ops.t0trade.com",
    "staging": "https://alpaca-ops-staging.t0trade.com",
}
ALPACA_ENV = {"production": "T0_ALPACA_PROD_URL", "staging": "T0_ALPACA_STAGING_URL"}

# Cache files to copy on the server: (source, destination), under CONFIG.
LOCAL_COPIES = [
    ("st0x-liquidity-client/oauth-production.json", "st0x-liquidity-client/oauth-alpaca-production.json"),
    ("st0x-liquidity-client/oauth-staging.json", "st0x-liquidity-client/oauth-alpaca-staging.json"),
    ("st0x-issuance-client/oauth-production.json", "st0x-issuance-client/oauth-staging.json"),
]
# Every cache file the Mac gets, under CONFIG on both hosts.
MAC_FILES = [
    "st0x-liquidity-client/oauth-production.json",
    "st0x-liquidity-client/oauth-staging.json",
    "st0x-liquidity-client/oauth-alpaca-production.json",
    "st0x-liquidity-client/oauth-alpaca-staging.json",
    "st0x-issuance-client/oauth-production.json",
    "st0x-issuance-client/oauth-staging.json",
    "gcloud/application_default_credentials.json",
]
# The Mac's non-interactive SSH shell has a bare PATH.
MAC_PATH = (
    'export PATH="/etc/profiles/per-user/$USER/bin:/run/current-system/sw/bin:'
    '$HOME/.nix-profile/bin:/nix/var/nix/profiles/default/bin:/opt/homebrew/bin:'
    '/usr/local/bin:$PATH"'
)

STEPS = [
    "server-gcloud-t0",
    "server-gcloud-s01",
    "liquidity-production",
    "liquidity-staging",
    "issuance",
    "server-copies",
    "verify-server",
    "mac-copies",
    "mac-gcloud",
    "verify-mac",
    "loopyloupe",
]
MAC_STEPS = {"mac-copies", "mac-gcloud", "verify-mac", "loopyloupe"}
# The run lock (gcloud-login/scripts/daily_logins_lock.py) tells a gcloud-login
# helper on that host that this run is refreshing these accounts, so it waits
# instead of starting a second login. Each lock drops after the last step that
# can change that host's gcloud credentials.
SERVER_LOCK_STEPS = {"server-gcloud-t0": T0, "server-gcloud-s01": S01}
MAC_LOCK_STEPS = {"mac-copies": T0, "mac-gcloud": None}  # None: both accounts
LOCK_SOURCE = HELPERS / "daily_logins_lock.py"
INSIDE_ENV = "DAILY_LOGINS_INSIDE"  # tells the gcloud-login helper not to wait on this run


def lock_accounts(steps: list[str], table: dict[str, Optional[str]]) -> list[str]:
    accounts: set[str] = set()
    for step in steps:
        if step in table:
            accounts |= {table[step]} if table[step] else {T0, S01}
    return sorted(accounts)


def last_lock_step(steps: list[str], table: dict[str, Optional[str]]) -> Optional[str]:
    return next((s for s in reversed(steps) if s in table), None)


class MacLock:
    """Holds the run lock on the Mac through one SSH session.

    The holder on the Mac keeps the lock until its stdin reaches EOF, so it
    drops when this object releases it, when this script dies, or when the SSH
    connection does. The lock module's source goes on the command line, so a
    stale Mac checkout cannot break it."""

    def __init__(self, run: "Run", accounts: list[str]) -> None:
        self.proc: Optional[subprocess.Popen[str]] = None
        source = base64.b64encode(LOCK_SOURCE.read_bytes()).decode()
        script = (
            f'{MAC_PATH}; exec python3 -c "$(echo {source} | base64 -D)" hold '
            f"--accounts {','.join(accounts)} --label daily-logins@juan-dev-server"
        )
        assert "'" not in script
        proc = subprocess.Popen(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
             "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
             MAC, f"/bin/bash -c {shlex.quote(script)}"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        assert proc.stdout is not None
        ready, _, _ = select.select([proc.stdout], [], [], 30)
        line = proc.stdout.readline().strip() if ready else ""
        if line == "locked":
            self.proc = proc
            run.log(f"[mac] holding the daily-logins run lock for {', '.join(accounts)}")
            return
        self._stop(proc)
        run.log(f"[mac] could not take the daily-logins run lock ({line or 'no answer'}); "
                "a gcloud-login helper on the Mac will not know this run is refreshing it")

    @staticmethod
    def _stop(proc: subprocess.Popen[str]) -> None:
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
            proc.wait()

    def release(self) -> None:
        if self.proc is not None:
            self._stop(self.proc)
            self.proc = None


class Run:
    def __init__(self, dry_run: bool) -> None:
        self.dry_run = dry_run
        self.results: list[tuple[str, str, str]] = []  # (credential, host, result)
        self.failed: set[str] = set()
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.log_path = LOG_DIR / f"{dt.date.today().isoformat()}.log"
        self.log_file = self.log_path.open("a", encoding="utf-8")
        started = dt.datetime.now()
        # Every sign-in request of this run ends at the same time: the end of
        # the day the run started on. A helper started after that sends nothing.
        self.day_end = dt.datetime.combine(started.date() + dt.timedelta(days=1), dt.time())
        self.log(f"=== run started {started.isoformat(timespec='seconds')}")

    def seconds_left(self, now: Optional[dt.datetime] = None) -> int:
        """Seconds until the end of the day this run started on; 0 once it is over."""
        return max(0, int((self.day_end - (now or dt.datetime.now())).total_seconds()))

    def request_timeout(self, credential: str, host: str) -> Optional[list[str]]:
        """The helper's --timeout for a sign-in request, or None (and a result row) when the day is over."""
        left = self.seconds_left()
        if left < MIN_REQUEST_SECONDS and not self.dry_run:
            self.record(credential, host, "skipped (the day ended before this request; nothing sent)")
            return None
        return ["--timeout", str(left)]

    def log(self, line: str) -> None:
        print(line, flush=True)
        self.log_file.write(line + "\n")
        self.log_file.flush()

    def record(self, credential: str, host: str, result: str) -> None:
        self.results.append((credential, host, result))
        self.log(f"[{host}] {credential}: {result}")

    def command(self, argv: list[str], *, stdin: Optional[str] = None,
                env: Optional[dict[str, str]] = None, quiet: bool = False,
                timeout: Optional[float] = None) -> int:
        """Runs a command, logging its output unless quiet. Never pass a secret in argv."""
        if self.dry_run:
            self.log(f"dry-run: {' '.join(argv[:6])}{' ...' if len(argv) > 6 else ''}")
            return 0
        try:
            proc = subprocess.run(
                argv,
                input=stdin,
                text=True,
                env={**os.environ, **(env or {})},
                stdin=None if stdin is not None else subprocess.DEVNULL,
                stdout=subprocess.DEVNULL if quiet else subprocess.PIPE,
                stderr=subprocess.DEVNULL if quiet else subprocess.STDOUT,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return 124
        if not quiet and proc.stdout:
            for line in proc.stdout.splitlines()[-15:]:
                self.log(f"    {line}")
        return proc.returncode

    def mac(self, script: str, *, quiet: bool = False, timeout: Optional[float] = None,
            inbox: bool = False) -> int:
        """Runs a bash script on the Mac, sent on stdin so no shell quoting is needed.

        inbox=True forwards Juan-Bot's Telegram inbox socket to the Mac for this SSH session only, so a
        helper there gets Juan's replies from Juan-Bot instead of reading the bot itself. If the forward
        fails, the helper finds no socket and reads directly (it says so)."""
        forward, env = [], ""
        if inbox and os.path.exists(INBOX_SOCKET):
            remote = f"/tmp/jb-inbox-{secrets.token_hex(8)}.sock"
            forward = ["-o", "StreamLocalBindMask=0177", "-R", f"{remote}:{INBOX_SOCKET}"]
            env = f"export JB_INBOX_SOCKET={remote}\ntrap 'rm -f {remote}' EXIT\n"
        return self.command(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", *forward, MAC, "/bin/bash", "-s"],
            stdin=f"set -u\n{MAC_PATH}\n{env}{script}\n",
            quiet=quiet,
            timeout=timeout,
        )


def gcloud_login(run: Run, account: str, update_adc: bool, host: str, remote: bool) -> bool:
    timeout = run.request_timeout(f"gcloud {account}{' + ADC' if update_adc else ''}", host)
    if timeout is None:
        return False
    args = [
        "--account", account,
        "--transport", "telegram",
        "--telegram-env", TELEGRAM_ENV,
        *timeout,
    ] + (["--update-adc"] if update_adc else [])
    # This run holds the lock the helper would wait on. An env var, not
    # --inside-daily-logins, so a helper checkout older than this script still runs.
    if remote:
        helper = '"$HOME/Github/dotagents/skills/gcloud-login/scripts/zulip_remote_login.py"'
        code = run.mac(f"set +x\n{INSIDE_ENV}=1 python3 {helper} {' '.join(args)}", inbox=True)
    else:
        code = run.command(["python3", str(HELPERS / "zulip_remote_login.py"), *args],
                           env={INSIDE_ENV: "1"})
    ok = code == 0
    run.record(f"gcloud {account}{' + ADC' if update_adc else ''}", host,
               "ok" if ok else f"failed (helper exit {code})")
    return ok


# The wrappers read each OAuth client secret from these files. An empty one
# fails only at the token exchange, after Juan has signed in on his phone.
SECRET_KEYS = {
    ("liquidity", "production"): ("st0x/liquidity-client.nuon", "prod_client_secret"),
    ("liquidity", "staging"): ("st0x/liquidity-client.nuon", "staging_client_secret"),
    ("issuance", "production"): ("st0x/issuance-client.nuon", "client_secret"),
}


def missing_secret(client: str, env: str) -> Optional[str]:
    """Names the empty or missing secret for a client, reading only its length."""
    rel, key = SECRET_KEYS[(client, env)]
    proc = subprocess.run(
        ["nu", "-c", f"open '{CONFIG / rel}' | get -i {key} | default '' | str length"],
        capture_output=True, text=True, stdin=subprocess.DEVNULL,
    )
    if proc.returncode != 0 or proc.stdout.strip() in ("", "0"):
        return f"{key} in ~/.config/{rel}"
    return None


def ops_login(run: Run, client: str, env: str) -> bool:
    missing = missing_secret(client, env)
    if missing:
        run.record(f"{client} {env} sign-in", "server", f"failed (empty {missing}; no prompt sent)")
        return False
    timeout = run.request_timeout(f"{client} {env} sign-in", "server")
    if timeout is None:
        return False
    token = CONFIG / f"st0x-{client}-client/oauth-{env}.json"
    before = token.stat().st_mtime_ns if token.exists() else None
    code = run.command([
        "python3", str(HELPERS / "zulip_ops_client_login.py"),
        "--client", client, "--env", env, "--force",
        "--transport", "telegram",
        "--telegram-env", TELEGRAM_ENV,
        *timeout,
    ])
    if code == 0:
        run.record(f"{client} {env} sign-in", "server", "ok")
        return True
    # The helper also runs a read-only check after the sign-in. If the new
    # refresh token was saved, the sign-in worked and only that check failed
    # (for example a 503 from the bot); the verify rows report the bot.
    if not run.dry_run and token.exists() and token.stat().st_mtime_ns != before:
        run.record(f"{client} {env} sign-in", "server", "ok")
        run.log(f"    note: signed in, but the client's own check failed (helper exit {code})")
        return True
    run.record(f"{client} {env} sign-in", "server", f"failed (helper exit {code})")
    return False


def copy_private(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
        shutil.copyfileobj(inp, out)
    os.chmod(tmp, 0o600)
    os.replace(tmp, dst)


def server_copies(run: Run) -> None:
    for src_rel, dst_rel in LOCAL_COPIES:
        src, dst = CONFIG / src_rel, CONFIG / dst_rel
        if not src.is_file():
            run.record(f"copy {dst_rel}", "server", "skipped (source missing)")
            continue
        if not run.dry_run:
            copy_private(src, dst)
        run.record(f"copy {dst_rel}", "server", "ok")


# The ops checks run the nushell wrappers, which fetch the client's default
# branch and build it, so the first run of a day can take minutes. A client
# with no cached sign-in would open a browser sign-in and wait forever, so a
# check runs only when its cache file exists, and under a time limit.
CHECK_TIMEOUT_SECONDS = 20 * 60


def ops_checks() -> list[tuple[str, str, dict[str, str], str]]:
    """(name, nushell command, extra env, cache file under CONFIG)."""
    checks = []
    for env in ("production", "staging"):
        checks.append((f"liquidity {env}", f"st0x-liquidity-client --env {env} read resource health", {},
                       f"st0x-liquidity-client/oauth-{env}.json"))
        checks.append((f"alpaca gateway {env}", f"st0x-liquidity-client --env {env} alpaca market-status",
                       {ALPACA_ENV[env]: ALPACA_URL[env]}, f"st0x-liquidity-client/oauth-alpaca-{env}.json"))
        checks.append((f"issuance {env}", f"st0x-issuance-client --env {env} read orchestrator-health", {},
                       f"st0x-issuance-client/oauth-{env}.json"))
    return checks


def check_result(code: int) -> str:
    if code == 0:
        return "ok"
    if code == 124:
        return f"failed (no answer in {CHECK_TIMEOUT_SECONDS // 60} min)"
    if code == 77:
        return "failed (IAP refused the account, exit 77)"
    return f"failed (exit {code})"


def verify_server(run: Run) -> None:
    for account in (T0, S01):
        code = run.command(["gcloud", "auth", "print-access-token", f"--account={account}"], quiet=True)
        run.record(f"check gcloud {account}", "server", "ok" if code == 0 else "failed")
    code = run.command(["gcloud", "auth", "application-default", "print-access-token"], quiet=True)
    run.record("check ADC", "server", "ok" if code == 0 else "failed")
    for name, nu_command, env, cache in ops_checks():
        if not (CONFIG / cache).is_file():
            run.record(f"check {name}", "server", "failed (not signed in: no cached token)")
            continue
        code = run.command(["nu", "-l", "-c", f"{nu_command} | ignore"], env=env, quiet=True,
                           timeout=CHECK_TIMEOUT_SECONDS)
        run.record(f"check {name}", "server", check_result(code))


def mac_copies(run: Run) -> bool:
    """Sends each cache file through the SSH stdin pipe, base64 inside a heredoc."""
    parts = ["umask 077"]
    sent = []
    for rel in MAC_FILES:
        src = CONFIG / rel
        if not src.is_file():
            run.record(f"copy {rel}", "mac", "skipped (missing on server)")
            continue
        data = "" if run.dry_run else base64.b64encode(src.read_bytes()).decode()
        dst = f'"$HOME/.config/{rel}"'
        parts += [
            f'mkdir -p "$(dirname {dst})"',
            f"base64 -D > {dst}.tmp <<'B64'\n{data}\nB64",
            f"chmod 600 {dst}.tmp && mv {dst}.tmp {dst}",
        ]
        sent.append(rel)
    code = run.mac("\n".join(parts), quiet=True)
    for rel in sent:
        run.record(f"copy {rel}", "mac", "ok" if code == 0 else f"failed (ssh exit {code})")
    return code == 0


MAC_GCLOUD_IMPORT = r'''
import base64, json, os, sqlite3, sys
rows = json.loads(base64.b64decode(sys.stdin.read()))
home = os.path.expanduser("~/.config/gcloud")
os.makedirs(home, exist_ok=True)
creds = sqlite3.connect(os.path.join(home, "credentials.db"))
creds.execute("CREATE TABLE IF NOT EXISTS credentials (account_id TEXT PRIMARY KEY, value BLOB)")
for account, value in rows:
    creds.execute("INSERT OR REPLACE INTO credentials VALUES (?, ?)", (account, value))
creds.commit()
tokens_path = os.path.join(home, "access_tokens.db")
if os.path.exists(tokens_path):
    tokens = sqlite3.connect(tokens_path)
    try:
        for account, _ in rows:
            tokens.execute("DELETE FROM access_tokens WHERE account_id = ?", (account,))
        tokens.commit()
    except sqlite3.Error:
        pass
os.chmod(os.path.join(home, "credentials.db"), 0o600)
'''


def mac_gcloud(run: Run) -> None:
    """Copies the two accounts' gcloud credentials to the Mac; falls back to Telegram logins there."""
    accounts = (T0, S01)
    copied = False
    if not run.dry_run:
        db = sqlite3.connect(CONFIG / "gcloud/credentials.db")
        rows = db.execute(
            "SELECT account_id, value FROM credentials WHERE account_id IN (?, ?)", accounts
        ).fetchall()
        db.close()
        if len(rows) == 2:
            payload = base64.b64encode(json.dumps(rows).encode()).decode()
            importer = base64.b64encode(MAC_GCLOUD_IMPORT.encode()).decode()
            script = (
                f"echo {payload} | python3 -c \"$(echo {importer} | base64 -D)\" && "
                f"gcloud config set account {T0} >/dev/null 2>&1"
            )
            copied = run.mac(script, quiet=True) == 0
    run.record("gcloud credentials copy", "mac", "ok" if copied else "failed")

    for account in accounts:
        ok = copied and run.mac(f"gcloud auth print-access-token --account={account} >/dev/null 2>&1", quiet=True) == 0
        if ok:
            run.record(f"check gcloud {account}", "mac", "ok")
            continue
        run.log(f"[mac] gcloud {account} did not work from the copy; logging in on the Mac over Telegram")
        gcloud_login(run, account, update_adc=False, host="mac", remote=True)
    run.mac(f"gcloud config set account {T0} >/dev/null 2>&1", quiet=True)


def verify_mac(run: Run) -> None:
    code = run.mac("gcloud auth application-default print-access-token >/dev/null 2>&1", quiet=True)
    run.record("check ADC", "mac", "ok" if code == 0 else "failed")
    for name, nu_command, env, cache in ops_checks():
        exports = "".join(f"export {k}={v}; " for k, v in env.items())
        code = run.mac(
            f'test -s "$HOME/.config/{cache}" || exit 3\n'
            f"{exports}nu -l -c '{nu_command} | ignore' </dev/null >/dev/null 2>&1",
            quiet=True, timeout=CHECK_TIMEOUT_SECONDS,
        )
        run.record(f"check {name}", "mac",
                   "failed (not signed in: no cached token)" if code == 3 else check_result(code))


def loopyloupe(run: Run) -> None:
    code = run.mac(f"/usr/bin/open '{LOOPYLOUPE}'", quiet=True)
    run.record("Loopyloupe sign-in", "mac",
               "opened in the browser, sign in there" if code == 0 else f"failed to open (ssh exit {code})")


def ipv6_on() -> bool:
    out = subprocess.run(["ip", "-6", "addr", "show", "scope", "global"],
                         capture_output=True, text=True).stdout
    return bool(out.strip())


def is_ok(result: str) -> bool:
    return result == "ok" or result.startswith("opened")


def report(run: Run, bot: Optional[TelegramBot]) -> int:
    bad = [(c, h, r) for c, h, r in run.results if not is_ok(r)]
    summary = f"Daily logins {dt.date.today().isoformat()}: {len(run.results) - len(bad)} ok, {len(bad)} not ok."
    lines = [summary, "", "| Host | Credential | Result |", "|---|---|---|"]
    lines += [f"| {h} | {c} | {r} |" for c, h, r in run.results]
    lines += ["", f"Log: `{run.log_path}` on juan-dev-server."]
    run.log("\n".join(lines))
    if bot is not None and not run.dry_run:
        rows = "\n".join(f"{'✅' if is_ok(r) else '❌'} {h} · {c}: {r}" for c, h, r in run.results)
        text = (f"<b>{html.escape(summary)}</b>\n\n<pre>{html.escape(rows)}</pre>\n"
                f"Log: <code>{html.escape(str(run.log_path))}</code>")
        try:
            bot.send_html(text[:4096])
        except TelegramError as error:
            run.log(f"could not send the report to Telegram: {error}")
    return 0 if not bad else 1


def confirm(run: Run, bot: TelegramBot, logins: list[str], hours: float) -> bool:
    """Asks on Telegram and waits for "go". Returns False on "skip" or no answer."""
    deadline = (dt.datetime.now() + dt.timedelta(hours=hours)).strftime("%H:%M")
    prompt = bot.dm(
        f"**Daily logins ready.** {len(logins)} sign-ins: {', '.join(logins)}.\n\n"
        f"Reply `go` when you are at your phone, or `skip`. Nothing starts before you "
        f"reply. Waiting until {deadline}."
    )
    run.log(f"--- confirm: asked on Telegram, waiting until {deadline}")
    answer = bot.wait_for_word(prompt, {"go", "skip"}, timeout=hours * 3600)
    if answer is None:
        bot.dm(f"No reply by {deadline}. Skipped today's logins.")
        run.record("confirmation", "server", f"skipped (no reply in {hours:g} h)")
        return False
    if answer[1] == "skip":
        bot.dm("Skipped today's logins.")
        run.record("confirmation", "server", "skipped (you replied skip)")
        return False
    bot.dm(f"Starting. The sign-in requests come one at a time: {', '.join(logins)}.")
    run.log("--- confirm: go")
    return True


def self_test() -> int:
    """Checks the run-lock logic offline: a fake ssh runs the Mac side locally."""
    import tempfile
    import time
    from daily_logins_lock import covers, live_run

    assert lock_accounts(STEPS, SERVER_LOCK_STEPS) == sorted([T0, S01])
    assert lock_accounts(["server-gcloud-s01", "verify-server"], SERVER_LOCK_STEPS) == [S01]
    assert lock_accounts(["verify-server"], SERVER_LOCK_STEPS) == []
    assert lock_accounts(["mac-copies"], MAC_LOCK_STEPS) == [T0]
    assert lock_accounts(STEPS, MAC_LOCK_STEPS) == sorted([T0, S01])
    assert last_lock_step(STEPS, SERVER_LOCK_STEPS) == "server-gcloud-s01"
    assert last_lock_step(STEPS, MAC_LOCK_STEPS) == "mac-gcloud"

    # One deadline for every request of a run: the end of the day it started
    # on. After it, a sign-in step sends nothing and reports a skip.
    class Day(Run):
        def __init__(self) -> None:
            self.dry_run, self.results, self.failed = False, [], set()
            self.day_end = dt.datetime(2026, 12, 30)

        def log(self, line: str) -> None:
            pass

    day = Day()
    assert day.seconds_left(dt.datetime(2026, 12, 29, 23, 0)) == 3600
    assert day.seconds_left(dt.datetime(2026, 12, 30, 0, 0, 7)) == 0
    assert day.request_timeout("gcloud x", "server") is None and "skipped" in day.results[-1][2]
    assert not gcloud_login(day, T0, False, "server", False) and len(day.results) == 2
    assert not ops_login(day, "liquidity", "production")
    day.day_end = dt.datetime.now() + dt.timedelta(hours=1)
    assert 3590 <= int(day.request_timeout("gcloud x", "server")[1]) <= 3600

    class Log:
        lines: list[str] = []

        def log(self, line: str) -> None:
            self.lines.append(line)

    saved_path, saved_state = os.environ.get("PATH", ""), os.environ.get("XDG_STATE_HOME")
    with tempfile.TemporaryDirectory() as tmp:
        fake_ssh = Path(tmp) / "ssh"
        # Runs the remote `/bin/bash -c <script>` locally. Portable to the
        # server (NixOS has no /bin/bash or /bin/zsh, and GNU base64 decodes
        # with -d, not the Mac's -D); the real Mac command stays unchanged.
        fake_ssh.write_text(
            f"#!{sys.executable}\n"
            "import os, shlex, shutil, sys\n"
            "script = shlex.split(sys.argv[-1])[-1]\n"
            "if sys.platform != 'darwin':\n"
            "    script = script.replace('base64 -D', 'base64 -d')\n"
            "os.execv(shutil.which('bash') or '/bin/sh', ['bash', '-c', script])\n"
        )
        fake_ssh.chmod(0o700)
        os.environ["PATH"] = f"{tmp}:{saved_path}"
        os.environ["XDG_STATE_HOME"] = tmp
        try:
            run = Log()
            lock = MacLock(run, [T0, S01])  # type: ignore[arg-type]
            assert lock.proc is not None, run.lines
            assert covers(live_run(), T0) and covers(live_run(), S01)
            assert live_run().get("label") == "daily-logins@juan-dev-server"
            # A second run cannot take it; it logs and goes on without it.
            second = MacLock(run, [T0])  # type: ignore[arg-type]
            assert second.proc is None and "busy" in run.lines[-1], run.lines
            lock.release()
            assert live_run() is None, "release drops the Mac lock"
            # This script dying drops it too: kill the ssh session.
            lock = MacLock(run, [T0])  # type: ignore[arg-type]
            assert lock.proc is not None
            lock.proc.kill()
            lock.proc.wait()
            deadline = time.monotonic() + 5
            while live_run() is not None and time.monotonic() < deadline:
                time.sleep(0.1)
            assert live_run() is None, "a dead ssh session drops the Mac lock"
            lock.proc = None
        finally:
            os.environ["PATH"] = saved_path
            if saved_state is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = saved_state
    print("self-test passed")
    return 0


def main() -> int:
    if sys.argv[1:] == ["--self-test"]:
        return self_test()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", help="comma list of steps: " + ",".join(STEPS) + ", or 'mac'")
    parser.add_argument("--skip-mac", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-confirm", action="store_true",
                        help="start at once; for runs Juan starts himself")
    parser.add_argument("--confirm-hours", type=float, default=CONFIRM_HOURS)
    args = parser.parse_args()

    steps = STEPS
    if args.only:
        wanted = set(args.only.split(","))
        if "mac" in wanted:
            wanted |= MAC_STEPS
        unknown = wanted - set(STEPS) - {"mac"}
        if unknown:
            parser.error(f"unknown steps: {', '.join(sorted(unknown))}")
        steps = [s for s in STEPS if s in wanted]
    if args.skip_mac:
        steps = [s for s in steps if s not in MAC_STEPS]

    os.umask(0o077)
    run = Run(args.dry_run)
    try:
        bot = TelegramBot(TELEGRAM_ENV)
        bot.connectivity_gate()
    except TelegramError as error:
        run.record("Telegram bot", "server", f"failed ({error})")
        return report(run, None)
    if ipv6_on():
        run.record("IPv6 check", "server", "failed (IPv6 is on; gcloud-login forbids it)")
        return report(run, bot)

    logins = [LOGIN_NAMES[s] for s in steps if s in LOGIN_NAMES]
    if logins and not args.no_confirm and not args.dry_run:
        try:
            if not confirm(run, bot, logins, args.confirm_hours):
                report(run, None)  # the skip message already went to Telegram
                return 0
        except TelegramError as error:
            run.record("confirmation", "server", f"failed ({error})")
            return report(run, None)

    server_lock: Optional[RunLock] = None
    mac_lock: Optional[MacLock] = None
    server_accounts = lock_accounts(steps, SERVER_LOCK_STEPS)
    mac_accounts = lock_accounts(steps, MAC_LOCK_STEPS)
    if server_accounts and not args.dry_run:
        try:
            server_lock = RunLock(server_accounts, "daily-logins")
        except LockBusy as error:
            run.record("run lock", "server", f"failed (another run is refreshing gcloud: {error})")
            return report(run, bot)
    if mac_accounts and not args.dry_run and run.mac("true", quiet=True) == 0:
        mac_lock = MacLock(run, mac_accounts)
    locks = Locks(server_lock, mac_lock, mac_accounts)
    try:
        return run_steps(run, bot, args, steps, logins, locks)
    finally:
        locks.release()


class Locks:
    def __init__(self, server: Optional[RunLock], mac: Optional[MacLock], mac_accounts: list[str]) -> None:
        self.server, self.mac, self.mac_accounts = server, mac, mac_accounts

    def release_server(self) -> None:
        if self.server is not None:
            self.server.release()

    def release_mac(self) -> None:
        if self.mac is not None:
            self.mac.release()

    def release(self) -> None:
        self.release_mac()
        self.release_server()


def run_steps(run: Run, bot: TelegramBot, args: argparse.Namespace, steps: list[str],
              logins: list[str], locks: Locks) -> int:
    active = subprocess.run(["gcloud", "config", "get-value", "account"],
                            capture_output=True, text=True).stdout.strip() or T0

    actions: dict[str, Callable[[], object]] = {
        "server-gcloud-t0": lambda: gcloud_login(run, T0, True, "server", False),
        "server-gcloud-s01": lambda: gcloud_login(run, S01, False, "server", False),
        "liquidity-production": lambda: ops_login(run, "liquidity", "production"),
        "liquidity-staging": lambda: ops_login(run, "liquidity", "staging"),
        "issuance": lambda: ops_login(run, "issuance", "production"),
        "server-copies": lambda: server_copies(run),
        "verify-server": lambda: verify_server(run),
        "mac-copies": lambda: mac_copies(run),
        "mac-gcloud": lambda: mac_gcloud(run),
        "verify-mac": lambda: verify_mac(run),
        "loopyloupe": lambda: loopyloupe(run),
    }
    mac_reachable = True
    last_login = next((s for s in reversed(steps) if s in LOGIN_NAMES), None)
    last_server_lock = last_lock_step(steps, SERVER_LOCK_STEPS)
    last_mac_lock = last_lock_step(steps, MAC_LOCK_STEPS)
    for step in steps:
        if step in MAC_STEPS:
            if mac_reachable and run.mac("true", quiet=True) != 0:
                mac_reachable = False
            if not mac_reachable:
                run.record(step, "mac", "skipped (Mac not reachable over SSH; asleep or offline)")
                continue
            if locks.mac is None and step in MAC_LOCK_STEPS and not run.dry_run:
                locks.mac = MacLock(run, locks.mac_accounts)  # the Mac woke up after the run started
        run.log(f"--- {step}")
        try:
            actions[step]()
        except Exception as error:  # report and continue with the next step
            run.record(step, "mac" if step in MAC_STEPS else "server", f"failed ({type(error).__name__})")
        if step == "server-gcloud-s01":
            subprocess.run(["gcloud", "config", "set", "account", active],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if step == last_server_lock:
            locks.release_server()
        if step == last_mac_lock:
            locks.release_mac()
        if logins and step == last_login and not args.dry_run:
            phone_done(run, bot, rest=steps[steps.index(step) + 1:])
    locks.release()
    return report(run, bot)


def phone_done(run: Run, bot: TelegramBot, rest: list[str]) -> None:
    """Tells Juan the phone part is over; the checks after it can take a long time."""
    signins = [(c, r) for c, h, r in run.results if c.startswith(("gcloud ", "liquidity ", "issuance "))
               and h == "server" and not c.startswith("check ")]
    failed = [c for c, r in signins if not is_ok(r)]
    lines = ["✅ <b>You're done with the phone part.</b>" if not failed else
             f"⚠️ <b>Phone part over.</b> {len(signins) - len(failed)}/{len(signins)} sign-ins worked; "
             f"failed: {html.escape(', '.join(failed))}."]
    if rest:
        lines.append("Checks on the server and Mac run now; the full report comes when they finish.")
    if "mac-gcloud" in rest:
        lines.append("One more request comes only if the gcloud copy to the Mac fails.")
    if "loopyloupe" in rest:
        lines.append("At the end, Loopyloupe opens in the Mac browser for a sign-in there.")
    try:
        bot.send_html("\n".join(lines))
    except TelegramError as error:
        run.log(f"could not send the phone-done message: {error}")


if __name__ == "__main__":
    sys.exit(main())
