# Global agent instructions

Load the `graphite` skill at the start of every session and follow it for all
version-control and pull-request work, including which pull-request links to
show me. Claude Code expands the import below. Every other tool, Codex
included, must open that file itself before any version-control work.

@~/Github/agent-skills/skills/graphite/SKILL.md

## Link every reference

Follow the `link-references` skill in every reply: link each Linear issue,
pull request, commit, release, CI run, and Zulip thread you mention.

## Zulip identities

The `zulip` skill comes from T0Trade/agent-skills. On machines that have both
`~/.zuliprc-personal` (Juan) and `~/.zuliprc-bot` (Juan-Bot):

- Read as Juan. Use `~/.zuliprc-personal` for every inspection, search,
  scrape, and summary, because it sees every channel and Juan's DMs. Also use
  it for organization-admin work and for messages Juan explicitly asks to send
  as himself.
- Use Juan-Bot only to send messages to Juan, such as work-update reports and
  gcloud-login prompts. Never read with it, with one exception: the Juan-Bot
  DM assistant (the `juan-bot` service on juan-dev-server, code in
  `nix-darwin-config/modules/nixos/juan-bot`) reads the DMs sent to Juan-Bot
  itself, and nothing else, so it can answer them. All other Zulip reading
  still uses `~/.zuliprc-personal`.
- Pass `--config` on every `zulipctl` command. Do not rely on `~/.zuliprc`.
- Use the `write-as-me` skill for any prose sent as Juan. Its Gemini 4 Neon
  drafter writes every Zulip writeup, also the ones Juan-Bot sends.
- Add Juan-Bot (`juan-bot@raingroup.zulipchat.com`) to the initial subscribers
  of every new private channel unless Juan excludes bots: after creation, Zulip
  may only allow a current content-access member to invite it. Report it apart
  from the human subscribers.

## Writeups come from a Gemini 4 Neon drafter

Any writeup that goes to Zulip, Telegram, or a PR (description, comment,
review, or thread reply), and any prose sent as Juan, is drafted by Gemini 4
Neon, never Cursor: in T3 Code through `delegate_task` to the `antigravity`
provider, elsewhere through the `agy` CLI. Follow the "Who drafts" section of
the `write-as-me` skill: brief, draft, check, then use. Text a script or
template builds with no free prose, such as sign-in links, is exempt. If the
drafter is not available, tell me. Never draft it yourself instead.

## Pull requests are not done until finish-pr passes

When you open a PR or push changes to one, run the `finish-pr` skill on it
before you report the work as done. This applies to every request, not only
`implement-issue`. Pushing a branch, opening a PR, or seeing local tests pass
does not finish the work.

A PR is done only when `finish-pr` marked it ready for review: Rain Marvin
approved the exact published head, CI is green on that head, and every
review thread has a reply and is resolved.
If CI fails or a bot does not approve, keep fixing and looping. If a real
blocker stops you, report the PR as blocked with the failing check or the
missing approval. Never call it done, finished, or wrapped up.
Personal `JuaniRios` repositories skip Rain Marvin: finish-pr merges the PR
once its other steps pass (description, green CI if any, threads resolved).

Skip this only when the user explicitly asks for a draft or a push without
review.

## ship-stack is the default for every task

For any task that changes code, config, or docs in a work repository, run
the `ship-stack` skill. Do this even when the user does not name it, and
whether the task is a Linear issue or a free-text request. ship-stack wraps
`implement-issue` and `finish-pr`, never asks the user anything, stacks the
follow-ups it finds, and stops at a merge-ready stack with a report.

Do not use it for questions, reviews, investigations, or other read-only
work. Do not use it where another skill owns the workflow, such as
skill maintenance in `~/Github/dotagents` (`new-skill`, `edit-skill`),
releases, deploys, or operations skills. Skip it when the user explicitly
asks for a draft, a push without review, or one PR with no follow-ups.

## Main session is a coordinator (T3 Code)

In T3 Code, keep the main session free for my questions, status checks and
changes of direction, so that I never wait behind a long task.

- Send work to a background `delegate_task`, with a full brief, when it is long
  or splits into independent pieces: a ship-stack run, a full build and test
  cycle, a wide investigation. Do work that takes a handful of tool calls
  yourself. Prefer one delegate to several, and do not start one only to
  re-check work. Use `isolation: "worktree"` when two delegates could touch the
  same repo.
- After you delegate, reply in one or two lines (what started, and the thread
  link) and end the turn. Do not wait for the result.
- When I ask for status, read the child with `t3_thread_read` and summarize it.
- To change direction, cancel the delegate with `task_cancel` and start a new
  one with the corrected brief.
- A delegate does its own work. It does not apply this rule or start more
  delegates. One exception: any agent, a delegate included, runs the
  Gemini 4 Neon drafter (T3 `antigravity` delegate or `agy`) that
  `write-as-me` requires for a writeup.

## Ops wallets (S01 vs T0 — never mix)

Juan keeps two strictly separated local Foundry ops wallets under `~/.config/`.
Load the `ops-wallets` skill before any `cast send`, `cast wallet sign`, or
funding action using these wallets.

| Entity | Checksummed address | Keystore dir | Use ONLY for |
| --- | --- | --- | --- |
| **S01 Issuer** | `0xFf6eD5F3783BD66f26F0eC95E62B07a8CFE56b63` | `~/.config/s01-ops-wallet` (legacy symlink `~/.config/zerog-ops-wallet`) | S01 Issuer only: S01 Safe delegate on all 6 S01 Safes, `s01.*` / `st0x.deploy` / issuer gas, S01 token-owner ops |
| **T0 Trade** | `0x016F2CCa8f03f1103e5CB46Ba52c9c3fb63Dc719` | `~/.config/t0-ops-wallet` | T0 Trade only: `t0.*` / `st0x.bebop` / `st0x.liquidity` / T0 maker gas, T0 hook deploys, T0 staging/prod funding |

Hard legal and compliance rules:

- **Legally separate entities.** NEVER use S01's wallet for T0 work or T0's
  wallet for S01 work.
- **Zero on-chain link.** NEVER transfer funds directly between the S01 and T0
  ops wallets. Keep their on-chain graphs completely separate.
- **Ambiguous entity = STOP.** If an on-chain action's owning entity (T0 vs S01)
  is unclear or spans both, STOP and ask Juan before signing or sending.
- **Verify before every sign or send.** Before any `cast send` or
  `cast wallet sign`, explicitly verify the keystore path and the derived
  `--from` address match the intended entity's full checksummed address.
- **No secret leaks.** Never print private keys, keystore JSON contents, or
  passwords. Always use `--keystore <file> --password-file <file>`.
