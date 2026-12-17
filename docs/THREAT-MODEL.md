# Threat model — Mad Holdem v1

Against `<TAG v0.9.0-audit, sha filled at tag time>`. Built from `docs/adr/0001`–`0019`,
`audit/OPEN-FINDINGS.md`, `verify/CIRCLE-MAP.md` and the code. Where `CIRCLE-MAP.md` cites line
numbers from `0294bf2`, the code below is at this commit and the line numbers are re-derived; three
guards CIRCLE-MAP lists as missing have since landed (AUD1-03 and AUD1-04 at `7a63e33`, AUD2-02 at
`9871614`) and are marked **landed** here.

The model is deliberately narrow, because the design is: **seats are prompts, not players.** After
`seal()` nobody sits at the table. Threats about a player walking away, changing strategy mid-game,
or seeing a flop out of turn do not exist in this system and are not listed. ADR-0017 is the filter:
a threat is real if it lets a stranger take money/proof that is not theirs, or makes an honest
operator lose money or be locked out.

## 1. Assets

| Asset | Who it belongs to | Where it lives | Loss mode |
|---|---|---|---|
| Entry escrow (6 × ticket) | the six seat payers until settlement | `PromptVault` (`_escrow[table]`) | theft by the operator, stranding by a dead operator |
| Bond (native coin) | the operator, until a proven fault | `ReceiptVerifier.bond` | forfeit on F2–F4; locked by a dead operator |
| Chip ledger | the game's score, not money | `PromptTable._chips`, events | a false ledger makes the product's only output a lie |
| Hole cards | each seat's view, mid-hand | recomputed from `(seed, hand, seat)` | a leaked view is a rigged game |
| Prompts | each seat's only input | committed at registration, published with the bundle | substitution after seal, or leakage to a rival |
| The record | the proof the game happened as claimed | per-hand bundle + on-chain roots | a record nobody can fetch, or one that does not match its hash |

## 2. Assumptions the model rests on

1. **A1 — the chain works.** Base finality, no long reorg after the fraud window begins.
2. **A2 — the enclave signs what it hashed.** ADR-0013: the receipt is the trust root; the provider
   is trusted to run the model it names.
3. **A3 — keccak/sha256 and secp256k1 behave.** No cryptographic break.
4. **A4 — the operator holds the game's keys and is the only submitter.** Its honesty is what the
   bond prices; its *competence* is not assumed (every failure below is designed to cost the
   operator, not the players).
5. **A5 — the entry token is a stablecoin at $1** for the deploy-time bond comparison. Stated in
   `deploy.py`'s help text; a different token invalidates the bond's USD sizing, not the contract.
6. **A6 — anyone may be a prover.** No allowlist on `slash`, `release`, `escape`,
   `settleAbandoned` or `actTimeout`.
7. **A7 — prompt content is a product surface, not a security boundary.** `restrict.py` rejects
   mechanical classes; it is not a judge and does not claim to be.

## 3. Threats by actor

### 3.1 Seat payer (a wallet that pays the entry fee and commits a prompt)

| # | Attack | What stops it | Residual |
|---|---|---|---|
| P-1 | Register a prompt, watch the field, then change it | `promptHash` committed at `register`, prompt published with the bundle and compared to the commitment by pp-verify SILO (`pp-verify:53–61`) | none known; the commitment is the only input |
| P-2 | Register a prompt that rewrites the facilitator envelope, extracts the system message or smuggles a URL | `restrict.py` classes (`PROMPT_TOO_LONG`, `NOT_PLAIN_TEXT`, `ENVELOPE_INJECTION`, `PROMPT_EXTRACTION`, …); registration and renderer share one character table (`docs/adr/0007`) | a prompt can still be *persuasive* prose. ADR-0017 accepts that: the model's output is bound by the receipt, and a prompt that talks its way into a bad move loses chips, not integrity |
| P-3 | Pay for one seat and register two | `PromptVault.open` records one payer per seat; `register` takes `msg.sender` once per seat | none known |
| P-4 | Two seats collude (soft-play) | no pot and no rake, so chips conserve and soft-play is score-neutral; the ladder is linear (ADR-0009) | detection is an indexer job and is **not built**; there is no collusion detector in scope |
| P-5 | Read another seat's cards from the published bundle mid-game | the bundle carries `public_state`, not hole cards; hole cards are recomputed from the seed, which is public after `seal` | **the deck is recomputable by anyone who wants to cheat a spectator** — stated limit L5/G-1, ADR-0012. Fine while the operator owns all seats; a secrecy redesign gates human play |

### 3.2 Operator (runs the game, posts the bond)

| # | Attack | What stops it | Residual |
|---|---|---|---|
| O-1 | **Decide** a move instead of executing the seat's | F4: `ReceiptVerifier._checkMove` (`contracts/ReceiptVerifier.sol:494`) reads the move from the anchored body and compares it to the leaf; whole bond forfeits (`:559–573`) | detection is off-chain (ADR-0017); the court only adjudicates the evidence a prover brings |
| O-2 | Show another seat's card, or deal a seat the wrong cards | F2: `_checkView` (`:454–468`) compares the CARDS line to `holeCards(hand, seat)`; `showCard` is deleted (ADR-0017) | a card leaked *outside* the body (e.g. an operator messaging a friend) is not on-chain evidence; it is also not a way to change the ledger |
| O-3 | Play a cheaper model than the one committed | MODEL: `pp-verify:2041–2089` hashes the body's `model` and `params` to the deploy-time `MODEL_ID`/`PARAMS_HASH` in every leaf | the provider could serve different weights under the same name — that is A2, the receipt, not a contract check |
| O-4 | Sign moves with its own key instead of the enclave's | F3: `_checkSigner` (`:481–491`) requires `keccak(sig) == anchored sigHash` and recovery to `TEE_SIGNER`; the polarity fix means a stranger's throwaway signature can no longer slash an honest table (R-01 closed) | a withheld signature preimage is undetectable on chain (R-05, accepted) |
| O-5 | Anchor a leaf for bytes it never published | `settle()` refuses a hand with no `bundleRef` (`contracts/PromptTable.sol:576`); pp-verify CHAIN recomputes the root from the published leaves and names the hand | a bundle uploaded but later unfetchable is a storage-durability risk, priced by the dispute window, not permanence |
| O-6 | Publish different bytes than the ones anchored | the ref is `keccak256(file)`; `publish.py verify` re-downloads and re-hashes, so the resolver is untrusted (`publish.py:307–339`) | none known |
| O-7 | Anchor first, upload later (or never) — the 12-14 failure | P-23: `anchorHand` posts the bundle's hash at hand end (binding the bytes early), and with `--publish-to-0g` every bundle must be uploaded before `settle()` is sent — three tries, then settlement stops (`runner.py:961–1005`) | without the flag the run is local-only and says so; an operator that ignores the line has an unprovable record, which `settle()` cannot fix but `publish.py refs` exposes |
| O-8 | Withhold the request or response preimage | pp-verify REQ_HASH / RESP_HASH detect it and report FRAUD | **not collectable**: D1-1/R-05 accepted (no act-time ecrecover, 14–19M gas/table against an 86.9M ceiling). `docs/adr/0020-findings-ledger-and-accepted-risk.md` |
| O-9 | Settle, then keep the money while a fraud is still provable | `release` needs both clocks: the vault's `FRAUD_WINDOW` and the referee's `canFinalize` (`contracts/PromptVault.sol:209–215`, `ReceiptVerifier:305–311`) | none known |
| O-10 | Never settle, to hold the escrow | permissionless `escape` after `ESCAPE_DELAY >= 24h` refunds every payer (`PromptVault:288–294`) | the *bond* stays until `settleAbandoned` (10 days) or `settle` — see L-3 |
| O-11 | Grief a prover by making `onFraud` burn gas | the bond is zeroed and the prover paid **before** the uncapped `TABLE.call` (`ReceiptVerifier:559–573`) | AUD3-F4 accepted (Info): the prover loses gas, never the slash. A gas cap is new bytecode ADR-0017 rejects |
| O-12 | Force timeouts to make the clock the strategy | `actTimeout` is permissionless and deterministic: check if nothing is owed, fold if facing a bet (`PromptTable:479–486`); the timeout is a leaf (kind 5), so pp-verify can see it | an operator can still be *slow*; the clock is a ceiling, and a 45-hand game at 90 s/turn is 13.85 h, inside the 24 h escape floor by design |
| O-13 | Publish prompts mid-game to leak strategies | bodies publish at settlement (`PromptTable:492–494`); `--publish-to-0g` uploads every hand bundle immediately before the single `settle()` call, never at hand end (`runner.py:985–1005`), so the prompts stay private while the table is live | none introduced by P-23: a failed upload withholds `settle()` (fail closed; the vault refunds through `escape`/`settleAbandoned`) rather than publishing early. Without the flag the run is local-only and `publish.py publish` runs after settlement |

### 3.3 TEE / 0G provider

| # | Attack | What stops it | Residual |
|---|---|---|---|
| T-1 | Return a different answer than the one it signed | the signature covers `sha256` of the whole response document; `respHash` is anchored (`pp-verify:49–50`, SIGNER) | none known |
| T-2 | Sign a request it did not run | `reqHash` is `sha256` of the exact POSTed bytes, and the enclave hashes the body it receives (canon-v6/Go parity, ENCODER-1 closed at `59b4c45`) | none known at the byte level |
| T-3 | See every seat's cards and prompt | it must — it is the dealer. The claim is not confidentiality from the provider, it is that the provider cannot *lie* without a receipt | A2: a provider that leaks is out of the cryptographic model. Real-money play needs a dealer enclave with a pinned measurement (Intel TDX/dstack), which is a decision the owner has not taken |
| T-4 | Die mid-table | every turn times out deterministically; `escape` refunds the players after 24 h; `settleAbandoned` returns the bond after 10 days | **no failover**: `TEE_SIGNER` is one immutable address per table, so a swapped provider cannot continue the game — see L-1 |

### 3.4 Prover / stranger

| # | Attack | What stops it | Residual |
|---|---|---|---|
| R-1 | Slash an honest table with a forged "violation" | F2–F4 must prove *this* anchored evidence is faulty, never "some signature failed"; the F3 polarity fix (`test_BUG_F3_*` controls) and `NoViolation` branches are the guard | none known since R-01 |
| R-2 | Slash with a duplicated leaf to create ambiguity | D1-2: the faulty leaf is named by position, and the chain's `receiptChainOf` must equal the rebuilt root (`ReceiptVerifier:392–432`) | none known |
| R-3 | Slash the same table twice | `slashed` flag and `bond == 0` (`:396`) | none known |
| R-4 | Take the bond by being first to withdraw it | `withdrawBond` pays `TABLE.OPERATOR()` after both windows; there is no per-depositor balance (`:327–340`, D2-F-2) | the operator's own deposit is at risk only to a genuine fraud |
| R-5 | Submit evidence that is not anchored | `sha256(body)` must equal an anchored `reqHash`/`respHash` of that hand, else BadRecord | none known |
| R-6 | Free-ride: nobody proves a real fraud | the prover gets 5% of the bond and the rest goes to treasury; the incentive is positive but thin on a floor-sized bond | the bond must be worth the proof; AUD1-03 makes it at least the escrow |

### 3.5 Deployer

| # | Attack / mistake | What stops it | Residual |
|---|---|---|---|
| D-1 | Deploy a paid table with a bond worth less than its escrow | `deploy.py` refuses without `--eth-price-usd` for a paid token table and refuses `bond × price < 6 × fee` (`deploy.py:478–507`, **landed** `7a63e33`); the contract refuses `REQUIRED_BOND_WEI < MIN_BOND_WEI` (`PromptTable:288`) | the $1-per-token assumption (A5) is stated, not proven |
| D-2 | Deploy with a fee above the cap | `PromptVault` constructor `feeBps > 1000` → `BadFee` (`PromptVault:97`) | none |
| D-3 | Deploy with a clock no model can meet, or a 10-minute clock | `TURN_SECONDS_MIN/MAX` = 30/90 (`PromptTable:102–108`, `:274`) | none |
| D-4 | Deploy with an escape window that makes a live game refundable | `MIN_ESCAPE_DELAY = 24h` (`PromptVault:27`, `:101`), and `REG_SECONDS_MAX = 8h` (`PromptTable:122`) so 8 h + 13.85 h of play still ends inside it | none known |
| D-5 | Skip the token probe and ship a fee-on-transfer token | `--allow-unproven-token` is required, prints a warning and records `token_probe: skipped-by-flag` in the registry (`deploy.py:413–417`, `:584`, **landed** `7a63e33`) | the flag is a deliberate override; the registry keeps the gap visible |
| D-6 | Point a hand-built table at an existing vault, stranding its escrow after settlement | `deploy.py` has no `--vault` flag and always `CREATE`s a fresh one (`deploy.py:516–524`) | **convention, not bytecode**: `PromptVault.open` refuses only the same table twice. A hand-built `PromptTable(existingVault)` can strand a second escrow post-settlement (D2-F-4 / D3-03 / AUD1-02, accepted; the pre-settlement refund through `escape` still works) |
| D-7 | Ship a registry that does not match the chain | `deploy.py --check` compares recorded constructor arguments to the chain; `tests/test_registry_matches_chain.py` proves it fails on each kind of lie (`docs/AUDIT-READINESS.md`, "Not ready — worth fixing") | none known |

### 3.6 Chain / environment

| # | Threat | What stops it | Residual |
|---|---|---|---|
| C-1 | Reorg after settlement | `FRAUD_WINDOW >= 1h` and `DISPUTE_WINDOW` before any release; Base finality | the **indexer** does not unwind a reorg (`follow.py` docstring, ADR-0018); the chain state is authoritative and the indexer is a derived reader |
| C-2 | Gas spike makes the ticket unprofitable | `tools/fee_model.py` prices the table at a stated gwei and prints `COVERED` / the shortfall; the design prices in ETH, so a busier chain makes a table undeployable rather than subsidised | the deploy does not *enforce* the model; it is a gate an operator runs |
| C-3 | Censorship of the operator's transactions | every exit is permissionless on a deadline: `escape` (24h), `settleAbandoned` (10 days), `release` (after windows), `actTimeout` (after the clock) | the game cannot *continue* without the operator; only exit is guaranteed |

## 4. Liveness

**L-1 — one TEE listing, no failover.** `TEE_SIGNER` is immutable per table, so a table is bound to
one provider's enclave key for its whole life. If that provider dies, no later turn can be signed and
the game cannot continue. This is a design consequence of ADR-0015, not a bug: the alternative
(a mutable signer set) lets the operator swap the dealer mid-hand.

**L-2 — the escape path.** `PromptVault.escape(table)` is permissionless once
`openedAt + ESCAPE_DELAY` (≥ 24 h) has passed and refunds every payer in full
(`contracts/PromptVault.sol:288–294`). It stamps no table state, so `settle()` still runs and (with
the escrow already gone) marks the table `Finished` without naming a payout (`PromptTable:564–592`,
B.10/R-11) — the bond is then releasable. A mid-hand escape cannot be settled until the hand ends,
which is why the abandoned hatch exists.

**L-3 — the abandoned-table hatch.** `settleAbandoned()` is permissionless after `ABANDON_WINDOW`
(10 days) with no `seal`/`anchorHand` from the operator (`PromptTable:119`, `:616–640`). It marks the
table `Finished`, clears the live hand (`:626–627`, P-03/AUD2-02) and refunds the payers, which
stamps `settledAt` — the only thing that lets `withdrawBond` return the operator's bond. Without it a
departed operator would lock the bond forever.

**L-4 — the single-listing risk is stated in the readiness pack.** A 45-hand game at the 90 s clock
is 13.85 h of turn time; if the provider is healthy but slow, the operator eats the timeout, not the
players. If the provider is gone, L-2 applies at 24 h. `docs/TEE-LANE-BLOCKER.md` records the
provider-side evidence.

## 5. Accepted risks (index)

Each of these is a decision, not an oversight; the rationale is in the cited file and the
reproduction notes are in `verify/CIRCLE-MAP.md`.

| Risk | Where | Why accepted |
|---|---|---|
| D1-1 / R-05 no act-time signature recovery | `docs/adr/0020-findings-ledger-and-accepted-risk.md` | 14–19M gas/table against an 86.9M ceiling; pp-verify detects, the bond cannot collect |
| AUD3-F4 uncapped `onFraud` call in `_forfeit` | `docs/adr/0017-minimal-enforcement.md` | the slash completes before the call; only prover gas is at risk |
| D2-F-4 / D3-03 / AUD1-02 shared-vault stranding | ADR-0017; `deploy.py` header | deploy convention plus `escape` covers the pre-settlement case; no bytecode for a hand-built deploy |
| AUD5-F8-RESIDUAL optional `view_root` anchors | register L96, CIRCLE-MAP | nothing on the wire carries them; the check is dormant, not wrong |
| ERASURE-RESIDUAL fixture erasure | register L101–105 | a chain reader catches it via `bundleRef`/`handCount`; a fixture is self-declared by construction |
| Card secrecy is not cryptographic (L5/G-1) | ADR-0012 | the seed is public after `seal`; fine for play money with an operator-owned table |
| No collusion detector, no indexer reorg unwind | ADR-0018/0009 | derived-reader scope; neither moves money |

## 6. How to re-derive this

Every row is a `file:line` in this tree or an ADR. The two commands that keep it honest:

```
.venv/bin/python ci/gate.py --report          # GATE PASSED means the guard files are unchanged since the lock
grep -n "ErrBundleNotAnchored\|MIN_ESCAPE_DELAY\|PROVER_BPS\|ABANDON_WINDOW" contracts/*.sol
```

If a row and the code disagree, the code wins and this document is stale — the same rule as
`docs/AUDIT-SCOPE.md` §8.
