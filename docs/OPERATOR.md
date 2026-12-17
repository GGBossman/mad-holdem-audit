# Operator's guide — starting a run against a sealed table

`runner.py` is the play path. It points at a table that already exists and is sealed; it does
**not** deploy contracts, register seats, fund wallets or seal anything. Deploying is
`deploy.py` + the e2e harness; this entry point only plays.

## The command

Keys live in mode-600 files under `~/.secrets`, never in the config, never in shell history.

```bash
# one-time: create the files, then make them private
install -m 600 /dev/null ~/.secrets/mad-holdem-operator.env
$EDITOR ~/.secrets/mad-holdem-operator.env      # MADHOLDEM_OPERATOR_KEY=0x..., ZERO_G_API_KEY=...
chmod 600 ~/.secrets/mad-holdem-operator.env

# once: fill in the table, verifier, seed, prompts and params from the sealed table
cp configs/operator.example.json configs/operator.json

# every run: export the key file into the environment, then start
cd ~/projects/mad-holdem
set -a; . ~/.secrets/mad-holdem-operator.env; set +a
.venv/bin/python runner.py --config configs/operator.json
```

`set -a` exports what the file defines; the runner reads the variables the config *names*
(`operator_key_env`, and `tee_key_env` for a mock table). It never reads a key from the config
file and never prints one. A bad key is reported by variable name only.

`--plant-fraud N` exists for harness runs; leave it off in production. `--until-settled` is
accepted and the runner always plays until the table is done.

## What it prints first

One line, before any turn:

```
runner: tee=ReceiptTee model=ZeroGModel model_id='glm-5.3-flash' table=0x… chain=base-sepolia (84532)
```

The pair and the model id are the run's commitment. `tee=MockTee` on a real-model table is
impossible by construction: the runner refuses that config.

## Config schema

`configs/operator.example.json` is a complete, validated example. Every field is required
unless marked optional; `load_config()` names the file and the key on any error.

| key | type | rule |
|---|---|---|
| `rpc` | string | `http://` or `https://` JSON-RPC for the chain the table lives on |
| `chain` | string | chain name, for the log line (`base-sepolia`) |
| `chain_id` | int | must be the chain the RPC serves; a mismatch fails at the first read |
| `table` | address | the sealed `PromptTable`; its code, `sealedAt`, `MODEL_ID`, `PARAMS_HASH`, `seed` and per-seat `promptHashOf` are checked |
| `verifier` | address | the `ReceiptVerifier`; its `TABLE` must be this table, and its `TEE_SIGNER` is the signer the receipts must recover to |
| `model` | string | `"mock"` for the local policy bot, otherwise the exact model id the table committed (e.g. `glm-5.3-flash`) |
| `tee_mode` | `"mock"` \| `"receipt"` | must agree with `model`: mock ↔ mock, real model ↔ receipt |
| `provider_address` | address | required when `tee_mode` is `receipt`; sent as `X-0G-Provider-Address` so the call is pinned to the provider whose TEE signer the table sealed |
| `priority_fee_wei` | int ≥ 0, optional | fixed tip; omit to let `Chain` cap the tip at the base fee |
| `operator_key_env` | string | **name** of the env var holding the funded operator key |
| `tee_key_env` | string \| null | name of the env var holding the mock TEE signer key; required for `tee_mode: "mock"`, null for `receipt` |
| `artifacts_dir` | string | where hand bundles and `bad-responses.jsonl` are written (created if absent) |
| `max_hands` | int 1–45 | stop after this many hands; 45 is a full season table |
| `seed` | `0x` + 64 hex | the table's sealed `seed`; checked against the chain |
| `prompts` | object, seats `"0"`–`"5"` | the exact prompt text each seat registered; hashes are checked against `promptHashOf(seat)` |
| `params` | object | exactly `max_tokens`, `seed_policy`, `temperature`, `top_p`; `PARAMS_HASH` must match |

### Rehearsal (no 0G spend)

Copy the example and set `"model": "mock"`, `"tee_mode": "mock"`, `"tee_key_env":
"MADHOLDEM_TEE_KEY"`, and the `table`/`verifier`/`seed`/`prompts`/`params` of a mock table on
anvil. That pair is `MockTee` + `MockModel`: the chain, receipts and verification are real, the
model is the deterministic policy bot. It is the only lane that runs without a 0G key.

## Refusals (all before the first turn, all exit non-zero)

| condition | message names |
|---|---|
| real model, no `ZERO_G_API_KEY`/`0G_API_KEY` in the environment | the model id and both variable names |
| `tee_mode: "receipt"` without `provider_address` | `provider_address` |
| real model with `tee_mode: "mock"` (or mock model with `receipt`) | `tee_mode` and the required lane |
| table address has no code | the address and chain |
| table exists but `sealedAt == 0` | "not sealed" |
| config `model`/`params`/`seed`/`prompts` disagree with the sealed table | the field (`MODEL_ID`, `PARAMS_HASH`, `seed`, `promptHashOf(n)`) |
| verifier governs a different table | both addresses |
| any malformed config field | `<file>: <key>: <reason>` |

The last group is deliberate: a wrong seed or prompt would otherwise surface as a verifier
rejection mid-hand, with the operator's bond already at stake.
