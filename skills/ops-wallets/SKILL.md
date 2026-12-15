---
name: ops-wallets
description: >
  Use Juan's strictly separated local Foundry ops wallets for S01 Issuer
  (~/.config/s01-ops-wallet) and T0 Trade (~/.config/t0-ops-wallet). Load
  before any cast send, cast wallet sign, deploy broadcast, Safe delegate
  proposal, or gas funding from a local ops wallet, or whenever checking
  which wallet belongs to S01 vs T0.
---

# Ops wallets (S01 vs T0 — never mix)

Juan maintains two strictly separated encrypted Foundry keystores under
`~/.config/` — one for **S01 Issuer** and one for **T0 Trade**. They belong to
legally separate entities and must never share keys, transactions, or funds.

## The wallets

| Entity | Checksummed address | Directory | Legacy alias | Use ONLY for |
| --- | --- | --- | --- | --- |
| **S01 Issuer** | `0xFf6eD5F3783BD66f26F0eC95E62B07a8CFE56b63` | `~/.config/s01-ops-wallet` | `~/.config/zerog-ops-wallet` (symlink) | S01 Safe delegate on all 6 S01 Safes, `s01.*` / `st0x.deploy` / issuer gas, S01 token-owner ops |
| **T0 Trade** | `0x016F2CCa8f03f1103e5CB46Ba52c9c3fb63Dc719` | `~/.config/t0-ops-wallet` | none | `t0.*` / `st0x.bebop` / `st0x.liquidity` / T0 maker gas, T0 hook deploys, T0 staging/prod funding |

Both directories share the same layout and strict permissions:

```text
~/.config/<entity>-ops-wallet/        # mode 700
├── address                           # mode 600, checksummed EIP-55 address
├── password                          # mode 600, keystore passphrase
└── keystore/                         # mode 700
    └── <uuid>                        # mode 600, encrypted Web3 keystore JSON
```

## Hard legal and operational rules

1. **Never cross entities.** S01 Issuer and T0 Trade are legally separate
   entities. Never use the S01 wallet for T0 work, and never use the T0 wallet
   for S01 work.
2. **Never link the wallets on-chain.** Never transfer ETH, gas, or tokens
   directly between `0xFf6eD5F3783BD66f26F0eC95E62B07a8CFE56b63` (S01) and
   `0x016F2CCa8f03f1103e5CB46Ba52c9c3fb63Dc719` (T0). Fund each wallet only
   from its own entity's funding source.
3. **Stop on ambiguity.** If an action's owning entity (S01 vs T0) is unclear,
   borderline, or touches both entities, stop and ask the user before signing
   or sending anything.
4. **Verify before every sign or send.** Before running `cast send`,
   `cast wallet sign`, or `forge script --broadcast`, confirm both the keystore
   path and the derived sender address match the intended entity's exact
   checksummed address.
5. **Never print secrets.** Never print private keys, mnemonics, keystore JSON
   contents, or password file contents to stdout, logs, chat, PRs, or files.
   Never pass `--private-key` on a command line.
6. **Check full addresses (address-poisoning hygiene).** Always compare the
   entire 42-character EIP-55 checksummed address character for character —
   never just the first and last 4 hex characters. Never copy a recipient or
   sender address from block-explorer token-transfer history lists; read it
   from the authoritative config, `address` file, or contract registry.

## Entity routing checklist

Determine the owning entity first, then pick the matching wallet directory.

### S01 Issuer → `~/.config/s01-ops-wallet` (`0xFf6eD5F3783BD66f26F0eC95E62B07a8CFE56b63`)

- **Repositories:** `S01-Issuer/*` (`st0x.deploy`, `s01.*`, `st0x.issuance` /
  issuer services, S01 token-owner scripts and configs).
- **Safes (delegate on all 6 S01 token-owner Safes):**
  - Base: `0xe70d821f3462a074e63b42d0AaC6523faAe1d611`
  - Ethereum, BSC, HyperEVM, Robinhood, 0G:
    `0x3840aeDaEc8e82f79d8F6a8F6ADCa271E13E0329`
- **Operations:** proposing S01 `st0x.deploy` migration bundles (see the
  `propose-safe-migrations` skill), S01 timelock executions (`execute` /
  `executeBatch`), issuer gas top-ups, and S01 token-owner on-chain ops.

### T0 Trade → `~/.config/t0-ops-wallet` (`0x016F2CCa8f03f1103e5CB46Ba52c9c3fb63Dc719`)

- **Repositories:** `T0Trade/*` (`t0.*`, `t0.tokens`, `t0.devops`),
  `ST0x-Technology/*` trading/liquidity repos (`st0x.bebop`, `st0x.liquidity`,
  `amm-pool-ops`, `st0x.incentives`, T0 hooks).
- **Safes / treasury context:** T0 liquidity Safe
  (`0x71b94911FD1CE621FC40970450004c544e5287a8` on Base, Ethereum, Robinhood)
  and T0 treasury Safe (`0xa60e6be3c96f6293010eeae69372f01b411ace65` on Base).
  (Note: the T0 ops wallet is a local EOA, not a Safe owner; confirm whether a
  T0 action needs this EOA or a Safe proposal.)
- **Operations:** T0 maker gas funding, T0 hook or helper contract deploys,
  T0 staging/prod funding, and T0 trading/liquidity on-chain ops.

### When to stop and ask the user

- Shared `rainlanguage/*` infrastructure or `ST0x-Technology/*` repos where it
  is not obvious whether S01 or T0 pays gas or owns the deployment.
- Any request that mentions funding one ops wallet from the other.
- Any contract or Safe address not listed above whose entity ownership cannot
  be proven from the repo or chain.

## Safe signing and sending with Foundry `cast`

Always resolve the single keystore file inside `$W/keystore/` (Foundry's
`--keystore` expects the keystore file path, not the directory) and pass
`--password-file "$W/password"`. Use the `onchain` skill for RPC calls so
private RPC URLs stay out of logs and commands.

### 1. Select and verify the wallet

```bash
# Pick ONE — never guess:
# S01 Issuer:
W=~/.config/s01-ops-wallet
EXPECTED=0xFf6eD5F3783BD66f26F0eC95E62B07a8CFE56b63

# OR T0 Trade:
# W=~/.config/t0-ops-wallet
# EXPECTED=0x016F2CCa8f03f1103e5CB46Ba52c9c3fb63Dc719

KS="$(find "$W/keystore" -maxdepth 1 -type f)"
test "$(printf '%s\n' "$KS" | wc -l)" -eq 1
ACTUAL="$(cast wallet address --keystore "$KS" --password-file "$W/password")"
test "$ACTUAL" = "$EXPECTED"
test "$ACTUAL" = "$(cat "$W/address")"
```

Abort immediately if any check fails.

### 2. Sign a message or Safe transaction hash

```bash
SIG="$(cast wallet sign --no-hash --keystore "$KS" --password-file "$W/password" "$HASH")"
cast wallet verify --no-hash --address "$EXPECTED" "$HASH" "$SIG"
```

### 3. Send a transaction (only after confirming entity, chain, target, value, and calldata)

Simulate first (e.g., `cast call` or dry-run), verify the full recipient
address against address poisoning, and pass `--from "$EXPECTED"` alongside
`--keystore "$KS" --password-file "$W/password"`:

```bash
cast send "$TO" "$SIG_OR_EMPTY" ... \
  --from "$EXPECTED" \
  --keystore "$KS" \
  --password-file "$W/password" \
  --rpc-url "$RPC_URL"
```

Never expose `$RPC_URL` in replies or logs; source private RPCs through the
`onchain` skill's configuration.
