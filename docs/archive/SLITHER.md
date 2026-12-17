# Slither triage — Mad Holdem

## Run 2 — 2026-12-11, commit `7eeaa0d` (current contracts)

Command (run from the repo root; Foundry framework detected automatically):

```
slither . --json /tmp/slither-b2c.json --filter-paths "lib/|tests/|contracts/mocks/"
```

Scope check: the four remaining source files were analysed —
`contracts/PromptTable.sol`, `contracts/PromptVault.sol`, `contracts/ReceiptVerifier.sol`,
`contracts/interfaces/Types.sol`. `contracts/lib/*` is reached through them; mocks, tests and the
vendored `lib/` are filtered.

**Result: 70 findings — 0 High, 0 genuine Medium.** 3 are Medium/High `incorrect-equality`, 34 Low,
33 Informational. Nothing is disabled globally and there is no exclude list. Each suppression is an
inline `// slither-disable-next-line <detector> — <reason>` at the reported line, so the detector
stays active everywhere else.

### Triaged Mediums — false positives, with the reason

| Detector | Site | Why it is not a defect |
|---|---|---|
| `incorrect-equality` ×3 | `PromptTable._buttonOf` (`hand == _h.hand`), `act` and `actTimeout` (`_h.actor == NO_ACTOR`) | Strict equality on `uint8`/`uint16` sentinels, not on a balance. `NO_ACTOR` is 255 and no seat can hold it; `_h.hand` is written only by `startHand`. No rebasing or fee-on-transfer value is involved, so the comparison is exact. |
| `uninitialized-local` ×1 | `ReceiptVerifier._requireChain` — `bytes32 chain` | Zero-initialised by the language, and zero is the correct start of the hash chain (`keccak(0, leaf0)`). Suppressed inline on the line with that reason; the detector cleared on the rerun (71 → 70 findings). |

No `weak-prng`, `arbitrary-send-erc20`, `arbitrary-send-eth`, `divide-before-multiply` or
`locked-ether` remains: the functions that produced them (`_applySliceSlash`, the per-receipt bond,
`Timelock`, the mock's payable receiver) no longer exist, and the vault's `transferFrom` is now
guarded by a per-table payer consent (`authorizeTable`) that the detector cannot see but the tests
prove.

### Left open (Low, accepted)

| Detector | Count | Why accepted |
|---|---:|---|
| `timestamp` | 27 | The turn clock, registration window, fraud window, escape delay and dispute window are *time* rules. A validator's few-second drift cannot change an outcome governed by a 60-second clock or a one-hour window. |
| `reentrancy-events` | 6 | Events emitted after the call to the vault or the table. No funds move after that call in the same path, and every callee is a contract this deployment owns. `PromptVault.withdraw` zeroes the balance before transferring (CEI); `deposit` decrements the payer's consent before pulling, so a re-entrant token cannot draw twice. |
| `calls-loop` | 1 | `ReceiptVerifier._checkView` calls `holeCards` once per leaf, over a bundle the caller supplies and pays for. Unbounded work is the caller's gas, never a third party's. |

### Informational

`naming-convention` (23), `missing-inheritance` (4), `cyclomatic-complexity` (3),
`low-level-calls` (2, both deliberate and documented: `_send` and the `onFraud` report),
`assembly` (1, the nibble read in `_parseMove`). None is a security signal.

### What this run does not cover

Slither sees Solidity. It cannot see the property this product sells — that a published bundle
reproduces the hand root, that the TEE signature covers the intended digest, or that a payer's
consent cannot be spent twice. Those are covered by the Foundry suites and `pp-verify`, and by the
internal swarm audit recorded under `audit/`.

## Run 1 — historical (pre-`7eeaa0d`, kept for the record)

> This records the triage of the per-turn receipt design (`beginTurn` / `postReceipt` /
> `publishBody`, `SLICE` bonds, `Ladder`, `FreePlaySwitch`, `Timelock`). Those contracts and
> functions no longer exist; the run below is retained only so the history of each suppression stays
> auditable. Do not quote its counts.

Command:

```
slither . --filter-paths "lib/|tests/|contracts/mocks/" --json /tmp/slither.json --exclude-dependencies
```

Result after triage: **0 High, 0 Medium**, 38 Low, 39 informational (77 findings).

| Detector | Lines | Why it was not a defect |
|---|---|---|
| `weak-prng` (High ×7) | `PromptTable` seat-rotation helpers | The detector saw `% SEATS` on a seed-derived value and called it a PRNG. It was not randomness: it is the documented seat order (BUILD-SPEC 3.2). The seed is committed before any card exists and never picks a winner. |
| `arbitrary-send-erc20` (High ×1) | `PromptVault.deposit` | `transferFrom(payer, …)` where the payer approved the vault and only the table could call `deposit`. The vault tracked the payer and refunded exactly that payer. That model was replaced by `authorizeTable` after audit finding PV-1. |
| `arbitrary-send-eth` (High ×1) | `ReceiptVerifier._send` | Pull-payment credits paid to their owner. No recipient callback; the receiver is a plain address. |
| `divide-before-multiply` (Medium ×1) | `ReceiptVerifier._applySliceSlash` | Basis-point arithmetic; the rounding order was the documented rule and was tested. |
| `incorrect-equality` (Medium ×13) | `PromptTable` counters | `== 0` on internal counters and flags; no rebasing token or balance involved. |
| `uninitialized-local` (Medium ×18) | both contracts | Solidity zero-initialises every local; each flagged variable was read only after assignment or intentionally default-false. |

Older Low-accepted set: `timestamp` (31), `reentrancy-events` (6), `missing-zero-check` (1, on the
now-deleted `Timelock.execute`). Informational: `low-level-calls` (7), `naming-convention` (26),
`cyclomatic-complexity` (3), `assembly` (1), `missing-inheritance` (2).
