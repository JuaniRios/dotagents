---
name: council-eval
description: >
  One unbiased review from the latest flagship model of each provider
  (Fable 5.2, GPT-6.3-Astra, Kimi K3.1 Pro, Cursor Grok 4.7,
  composer 2.5, Gemini 4 Neon) of a plan, document, diff, or question.
  Use when
  the user says council-eval, council, multi-model review, or wants
  each model to look at the same artifact once. Not the full review-loop.
argument-hint: "<path-or-prompt>"
allowed-tools: Bash(*), Read, Write
---

# council-eval

One generalist lane per **model**. No specialists. No fix loop. The
host harness assembles; it does not add a seventh opinion.

**Lanes:** one per provider, each on that provider's latest flagship.
The exact ids, the latest-flagship rule, the per-run drift check, and
the refresh steps are in `panel-runtime.md` under **Council lanes**
(Council model table). Council does not use the review panel's pinned
catalogue ids. CLI recipes, Max preflight, and native-vs-foreign rules
are also in `panel-runtime.md`. Do not restate or fork them here.

## 1. Resolve the target

The user's request is the target. If they passed a file path, that file
is the artifact. If they passed prose (or "review this plan" in the
conversation), write the artifact to `$out_dir/target.md` so every lane
reads the same bytes.

If the target is empty, ask once what to review and stop until they answer.

## 2. Workspace and preflight

```bash
repo_root=$(git rev-parse --show-toplevel 2>/dev/null || pwd)
ts=$(date +%Y-%m-%d_%H-%M-%S)
out_dir="$repo_root/.tmp/council-eval/$ts"
mkdir -p "$out_dir"
schema="$HOME/Github/dotagents/skills/council-eval/schema.json"
```

If this is inside a git repo and `.tmp/` is not gitignored, ask before
adding it. Do not silently edit `.gitignore`.

```bash
command -v claude
command -v codex
command -v cursor-agent
command -v agy
command -v kimi
```

Drop any lane whose **model** CLI is missing, unless that model is
native on this harness. Say which models dropped.

Run the availability checks and the Max preflight from panel-runtime,
then the council drift check (Council lanes). An unavailable model, or
a table id its CLI no longer lists, drops that lane; say why. A newer
listed flagship does not change the lane: it adds a `Stale pin:` line
to the report.

## 3. Shared prompt

Write `$out_dir/prompt.txt`:

```
You are a senior staff engineer reviewing an artifact. Be rigorous but
not pedantic. Care about correctness, completeness, feasibility, and
hidden cost — not style.

The artifact is at: {TARGET_PATH}

Read that file fully. Review only what is in it. Do not invent
requirements the artifact does not claim.

Priorities:
1. Does the plan actually achieve what it says it will?
2. Contradictions, missing cases, or steps that cannot be executed.
3. Cost or operational risk the author underweighted.
4. A smaller plan that still meets the stated goal.

Do not flag wording nits, formatting, or "I would have written it
differently" unless a reader would do the wrong thing.

Output JSON matching the schema you were given: an array of findings
(title, severity critical|high|medium|low|nit, category consistency|goal|
completeness|feasibility|scope|cost, finding, why_it_matters,
recommended_fix, confidence 0-100), plus clean_reason and
reviewer_error, which are null unless used. If nothing is worth raising,
return {"findings": [], "clean_reason": "<one sentence>",
"reviewer_error": null}.
```

Do not add a markdown fallback. Panel-runtime injects the schema into the
prompt for Cursor Agent, whose CLI has no schema flag, and validates the
returned JSON after extracting its envelope.

`schema.json` is Codex-strict: `"additionalProperties": false` on every
object, every property in `required`, optional fields nullable. Keep it
strict when editing it, or the OpenAI lane fails and retries.
The OpenAI lane's read-only sandbox has no network. If the review needs
live data (RPC reads, URLs), put that data into the artifact.

## 4. Run one wrapper per model

Fan out in one parallel batch with this host harness's parallel
primitive. Each wrapper is a host child. It either *is* the table's
model or it pipes to that model's CLI (see panel-runtime).

Run the **Council lanes** from panel-runtime, each with its exact
table id, with
`promptPath=$out_dir/prompt.txt`, `targetPath`, `repoRoot=$repo_root`, and
`schemaPath=$schema`. Cursor Grok and composer always run as separate
Cursor-Agent processes. Preserve panel-runtime's retry, timeout, envelope
extraction, schema validation, and no-impersonation behavior.

## 5. Normalize, dedup, report

Parse each lane into the schema. A dead, empty, or invalid lane is
`reviewer_error`, not a clean pass.

Dedup by overlapping title/claim. Keep `found_by` as model ids.

Write `$out_dir/findings.json` and assemble `$out_dir/council.md`
deterministically (no synthesis agent):

```
# Council — <target one-liner>
Lanes: <lane: exact model id, one per lane that ran>  (dropped: <lane: reason>)
Stale pin: <lane: table id → newer listed id>  (only when the drift check found one)

## Findings
### [SEVERITY] <title>
- Found by: …
- Category / confidence
- Issue / Why / Fix

## Clean lanes
- <lane>: <clean_reason>

## Lane errors
- <lane>: <error>
```

Print a two-line-per-finding summary in the chat. Point at `council.md`.
Do not auto-fix. Do not start review-loop.

## Hard rules

1. Six generalists only, one per provider, each on the exact id in
   panel-runtime's Council model table. No inspectors. No re-review
   loop. Never pick a model from memory or switch ids mid-run.
2. Use panel-runtime's native/foreign routing. Cursor Grok and composer are
   always distinct Cursor-Agent processes.
3. `claude -p` is Max-plan usage. Unset `ANTHROPIC_API_KEY`. If Max is
   already thin, drop `council-anthropic` and say so.
4. A missing or failed CLI drops that lane. Do not impersonate it.
5. Read-only. Do not mutate git, Linear, or the artifact.
6. The host does not add findings of its own except to record lane errors.

## Failure modes

- All six lanes error: stop. Do not invent a review.
- Artifact path does not exist: stop and tell the user.
- `agy -p` hangs: stdin was not detached, or `-p` was not last. Kill and retry.
- A lane fails with an unknown or unsupported model: its table id is
  stale. Drop the lane, report it, and refresh the table per
  panel-runtime (Council lanes) through `edit-skill`.
- A lane fails with an auth error although its status command says
  logged in: report the login as broken. Do not try to log in.
- Claude-lane output lands on Console billing: `ANTHROPIC_API_KEY` was set. Unset and rerun only if the user asks.
