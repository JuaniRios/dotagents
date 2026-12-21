---
name: gcloud-login
description: >
  Restore expired Google Cloud CLI and ADC user credentials through a
  phone-assisted, no-browser login coordinated over a private Juan-Bot Zulip
  DM. Use after gcloud reports expired credentials, reauthentication failure,
  or inability to prompt, and when asked to authenticate gcloud remotely.
  Handles both Google accounts: juan@t0trade.com (T0) and juan@s01issuer.com
  (S01). Also completes the one-time Google sign-in of st0x-liquidity-client and
  st0x-issuance-client the same way, on a host with no browser.
allowed-tools: Bash(gcloud:*), Bash(zulipctl:*), Bash(python3:*), Bash(test:*), Bash(set:*), Bash(nu:*)
---

# /gcloud-login

Restore `gcloud` authentication on either configured host without requiring a
browser on that host. A helper starts Google's browser-only-device flow, sends
the authorization link privately from Juan-Bot to Juan on Zulip, waits for the
correlated one-time authorization code, feeds it directly to the waiting
`gcloud` PTY, and verifies the result.

This is remote-assisted authentication, not unattended workload identity. The
user must complete Google authentication on their phone and reply to the bot.

After successful authentication, retry the original read-only command exactly
once. Never retry a mutation automatically.

## Fixed identities and prerequisites

- Google accounts, chosen by the project the failed command targeted:
  - `juan@t0trade.com` for T0 projects (`t0-*`). This is the default and
    the account gcloud should stay active on.
  - `juan@s01issuer.com` for S01 projects (`s01-*`, such as `s01-issuance`).
  If the target is ambiguous, ask which account before starting a login.
- Zulip actor: Juan-Bot via `~/.zuliprc-bot`
- Zulip recipient: `juan@rainlang.xyz`
- Zulip cleanup identity: Juan via `~/.zuliprc-personal`
- Helper: `~/Github/dotagents/skills/gcloud-login/scripts/zulip_remote_login.py`
- `gcloud`, `zulipctl`, and `python3` must be installed on the target host.
- Both Zulip credential files must exist with mode `0600`; Juan-Bot must be
  able to DM the recipient, and Juan must be allowed to delete his own and his
  owned bot's direct messages.

The shared nix-darwin/home-manager configuration installs `gcloud`,
`zulipctl`, and Python on both `juanrios-m2` and `juan-dev-server`. Zulip bot
credentials remain host-local and must never enter Nix, Git, or tool output.

## Never use IPv6

Never use IPv6. On this network IPv6 connections hang, and Python tools
(`gcloud`, `zulipctl`) try IPv6 first, so they stall until a timeout and
then report a vague error. Before any `gcloud` or Zulip call, turn IPv6
off on every network service:

```bash
networksetup -listallnetworkservices | tail -n +2 | sed 's/^\*//' |
  while IFS= read -r s; do networksetup -setv6off "$s"; done
```

This is macOS. On a Linux host, check `ip -6 addr show scope global`; if
it lists an address, report that IPv6 is on and stop. Do not turn IPv6
back on.

## Procedure

1. Disable shell tracing with `set +x` and never re-enable it.
   Then turn IPv6 off as described in "Never use IPv6".
2. If this follows another command, confirm its failure is authentication or
   reauthentication—not IAM, IAP, API enablement, networking, or quota.
   Read that command's full stderr, never a cut-off tail, and then run the
   preflight below. Do not start a login while it passes.

   ```bash
   gcloud auth print-access-token --account="$ACCOUNT" >/dev/null && echo CLI_OK
   gcloud auth application-default print-access-token >/dev/null && echo ADC_OK
   ```

   Run the ADC line only when the failed command uses ADC (a client library,
   not the `gcloud` CLI). If the token the command needs prints OK, the
   credentials are valid, and the daily logins usually keep them so. The
   failure has another cause: diagnose that error instead, for example a
   wrong `--account`, an unset active account, or the wrong project. Example
   of the miss (2026-11-11): a truncated `...to select an already authenticated
   account to use.` started a Zulip login hours after the daily logins had
   refreshed both T0 credentials.
3. Confirm the helper and `~/.zuliprc-bot` are readable. Do not print either
   credential file or any environment values.
4. Record the active account (`gcloud config get-value account`), then run
   the helper with the chosen `ACCOUNT`. The request stays open until the
   end of the local day (midnight on the host), so run the helper in the
   background and wait for it:

   ```bash
   set +x
   python3 "$HOME/Github/dotagents/skills/gcloud-login/scripts/zulip_remote_login.py" \
     --account "$ACCOUNT" \
     --recipient juan@rainlang.xyz \
     --zulip-config "$HOME/.zuliprc-bot" \
     --zulip-delete-config "$HOME/.zuliprc-personal" \
     --update-adc
   ```

   The helper uses `--force --no-launch-browser` deliberately. `--force`
   prevents an unattended local password prompt and guarantees the phone-link
   flow; `--no-launch-browser` prevents GUI use on the target host.

   Application Default Credentials hold one account at a time. Pass
   `--update-adc` for `juan@t0trade.com`. For `juan@s01issuer.com`, pass it
   only when the task needs S01 ADC (for example, a client library rather
   than the `gcloud` CLI), and say that this replaces the T0 ADC until the next
   T0 login.
5. Tell the user only that a private Juan-Bot DM was sent and that the helper
   is waiting. Do not repeat the authorization URL in agent chat.
6. Wait for the helper to finish. It polls Zulip every 5 seconds, performs the
   connectivity gate, generates a unique request ID, accepts only a newer
   code-only private DM from Juan, and never writes the authorization code to
   stdout/stderr. When it finishes, on every outcome, it permanently deletes
   the exact request and every code-only reply by ID, and reports how many
   login messages it deleted.
7. On success, independently verify without printing tokens:

   ```bash
   gcloud auth print-access-token --account="$ACCOUNT" >/dev/null
   gcloud auth application-default print-access-token >/dev/null  # only with --update-adc
   ```

   `gcloud auth login` makes the new account active. After an S01 login,
   restore the account recorded in step 4 with
   `gcloud config set account <recorded account>`, so T0 commands keep
   working. Pass `--account=juan@s01issuer.com` on every S01 `gcloud` command.
8. Report the active account from `gcloud auth list`; do not report tokens,
   authorization codes, OAuth URLs, credential paths, or credential contents.
9. If invoked because a read-only operation failed, retry it exactly once. If
   it still fails, report the exact non-secret error and stop.

## Ops client sign-in (liquidity and issuance)

`st0x-liquidity-client` (T0) and `st0x-issuance-client` (S01), the nushell
wrappers from `nix-darwin-config`, each sign in once with Google, then cache a
refresh token in `~/.config/<client>/oauth-<env>.json`. They do not use the
gcloud flow. Each prints a Google sign-in URL and waits for the OAuth redirect
on a `127.0.0.1` port. A phone cannot reach that port, so the user copies the
failed `127.0.0.1` address from the phone's address bar and replies with it,
with or without `http://`. The helper accepts the reply only if its port and
`state` match the waiting client. It then replays only the query string to
that local port.

Use this when a client call fails because it needs a sign-in, or when the
user asks to sign a client in remotely. The client secrets must already be in
`~/.config/st0x/liquidity-client.nuon` or `~/.config/st0x/issuance-client.nuon`.

```bash
set +x
python3 "$HOME/Github/dotagents/skills/gcloud-login/scripts/zulip_ops_client_login.py" \
  --client liquidity \
  --env production \
  --recipient juan@rainlang.xyz \
  --zulip-config "$HOME/.zuliprc-bot" \
  --zulip-delete-config "$HOME/.zuliprc-personal"
```

- `--client liquidity` signs in with the T0 account (`@t0trade.com`) and
  checks with `read resource health`. `--client issuance` signs in with the
  S01 account (`@s01issuer.com`) and checks with `read orchestrator-health`.
  The DM names the account.
- The liquidity request stays open until the end of the local day
  (midnight on the host).
- The issuance client itself stops waiting 5 minutes after it prints its
  link. So the helper first sends a DM that asks the user to reply `ready`,
  open until the end of the day. Only then does it start the client and send
  the link, which works for 5 minutes. If the link runs out with no reply,
  the helper asks for `ready` again, until the end of the day. It deletes
  each ask and each `ready` reply.
- The helper runs the check through `nu -l`. It allows 20 minutes for the
  wrapper to fetch master and build before the URL appears.
- If a cached refresh token exists, the helper stops. Pass `--force` only when
  the cached token is known to be bad. `--force` deletes it first (for
  issuance, only after the `ready` reply).
- IAP admits the account by Workspace group. Exit 0 means the sign-in worked
  and the check passed. If the sign-in worked but the check failed, the
  helper says so. That is an IAP, group or bot problem, not authentication.
- Every rule in "Zulip exchange" and "Hard rules" applies. Treat the
  redirect reply like an authorization code: never fetch, quote, or display
  it. The helper deletes the request and every single-token reply on every
  outcome. The authorization code is single-use. PKCE binds it to the
  verifier that only the waiting client holds.
- Run the helper's own check with `--self-test`.

## Zulip exchange

The bot DM starts with which login code it needs, `T0 login code needed`
or `S01 login code needed`, so the user signs in with the right account.
It also contains the target hostname, Google account, unique request ID,
authorization link, the time until which the request stays open (the end
of the local day), and the reply format:

```text
AUTHORIZATION_CODE
```

The reply must be a private DM from `juan@rainlang.xyz` to Juan-Bot and must
contain only the copied Google authorization code. The helper only considers
messages newer than its bot request, extracts the code and reply message ID
inside its own process, disables PTY echo, and submits the code once. The bot
DM is the only message the helper sends (the issuance sign-in also sends its
`ready` ask): it sends no success, failure, or
timeout DM and reports the result on its own output instead.

When the helper finishes, on every outcome (success, rejected code, timeout,
error, Ctrl-C, or `SIGTERM`/`SIGHUP`), it permanently deletes these messages
by their exact IDs with the Juan identity:

- the bot request;
- the reply it submitted;
- every other code-only reply from Juan after the request, including a late
  or rejected code.

It ignores further interrupts until cleanup is done, then discards the code
from memory. It never deletes by search or by a broader target. The agent
must never fetch, quote, summarize, or display that Zulip message. Run at most
one gcloud login request at a time across the two hosts so a code-only reply is
unambiguous. Never use a public or private channel topic for this exchange.

## Telegram transport

Both helpers take `--transport telegram` (default `zulip`). They then use the
bot in `~/.config/telegram-bot.env` (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`,
mode 600) through `scripts/telegram_bot.py`, in place of `zulipctl` and both
Zulip configs. `daily-logins` uses this; for a one-off login, use Zulip unless
the user asks for Telegram.

- The helper checks that the chat is a private chat with one person and reads
  only that person's text messages newer than its request.
- Juan-Bot (the `juan-bot` service on juan-dev-server) is the only program
  that reads this bot with `getUpdates`. The helper gets Juan's replies from
  Juan-Bot's inbox socket (`/var/lib/juan-bot/run/inbox.sock`): Juan-Bot
  routes to it the replies to its own messages, and a code-shaped message
  while it waits for one. It still sends and deletes its own messages. On the
  Mac it uses `$JB_INBOX_SOCKET` (daily-logins forwards the socket over its
  SSH session) or an `ssh -L` forward to `juan-dev-server`.
- If the inbox does not answer, the helper prints "Juan-Bot's inbox is not
  reachable … reading Telegram directly" and reads the bot itself, as before.
  Juan-Bot then treats that time as blind (no PAM votes, a script's words and
  codes left for it), so a reply can still reach only one of the two. Report
  that line if it appears.
- If Juan-Bot asks "could be for more than one thing", Juan replies to the
  sign-in message itself; a Telegram reply to a helper's message always goes
  to that helper.
- Live check of the inbox, no login: `python3 scripts/telegram_bot.py
  inbox-test [seconds]` sends "🧪 Juan-Bot inbox test: reply `ok`" and waits
  (default 900 s) for Juan-Bot to route the reply.
- The request is the same message, sent with link previews off, so Telegram
  never fetches the sign-in URL.
- Cleanup deletes the same message IDs as on Zulip with the bot token. A bot
  can delete incoming messages in a private chat for 48 hours.
- Telegram bot chats are not end-to-end encrypted, the same as Zulip. The
  protection is the same too: single-use, PKCE-bound codes, redeemed at once
  and deleted afterwards.
- Never put the bot token in argv, output, or logs; the module sends it only
  in the HTTPS request.

## Failure handling

- Missing helper, `gcloud`, Python, `zulipctl`, or bot credentials: report the
  missing prerequisite without inspecting credential material.
- `Zulip command failed` or a hang: check IPv6 first (see "Never use
  IPv6"), turn it off, and run the helper again.
- Zulip connectivity or recipient mismatch: stop before starting Google login.
- No Google URL, gcloud exits early, or Google rejects the code: delete the
  login messages, report the sanitized error, and stop. Send no failure DM.
- Timeout or interrupt: terminate only the helper-owned gcloud child, delete
  the login messages, and report the sanitized error. Send no timeout DM.
  Start a new request on the next invocation. Never reuse a request ID or code.
- A code-only reply that arrives after cleanup ends is not deleted; a manual
  sweep of the DM by exact ID must remove it.
- Cleanup failure: the helper exits non-zero and reports how many messages it
  could not delete, and whether it could not list later replies or got no
  request message ID. After successful Google authentication, report that
  login succeeded but cleanup failed. Do not claim cleanup succeeded or retry
  deletion against broader targets.
- If gcloud refreshes both requested credential stores but its macOS process
  does not finish exiting within 30 seconds, verify both token commands,
  terminate only that helper-owned process, and continue cleanup. Require both
  credential mtimes to have changed so an older valid token cannot be mistaken
  for this login succeeding.
- Wrong sender, public/channel message, non-code content, or reply predating
  the bot request: ignore it.
- IAM, permission, IAP, API enablement, network, or quota failure after login:
  authentication succeeded; report the separate authorization/runtime error.
- Never fall back to asking for a Google password or authorization code in
  agent chat.

## Hard rules

1. Never enable shell tracing.
2. Never print or expose OAuth URLs, access tokens, refresh tokens, passwords,
   authorization codes, Zulip API keys, or credential-file contents in agent
   chat or tool output.
3. Never pass secrets directly on a command line or store them in a file,
   environment variable, Nix store path, Git repository, or shell history.
4. Only the helper process may read the newer code-only authorization DM, and
   it may only feed that value to the helper-owned gcloud PTY once. Only the
   helper may delete the exact request and reply message IDs, and it must do
   so on every outcome.
7. The helper sends only the bot request DM. It never sends a status,
   failure, or timeout DM.
5. Never use this skill to bypass 2FA, organization session controls, or other
   access policies. The user completes Google authentication themselves.
6. Authentication recovery does not authorize a previously failed mutation to
   be retried.
