# Findings register — narrative

Current as of `f049ca1` (IMD batch, 2026-12-17). Status is **not** decided here: `audit/FINDINGS.tsv` is the
single source (ADR-0020), one row per finding id, and `ci/gate.py` (GP-12, `ci/register_lint.py`)
fails any status its evidence cannot support — a `fixed` row needs a code commit and a test that
exists and is not skipped; an `accepted`/`property` row needs an ADR. This file explains each
finding and its history. The archived registers (`audit/archive/`) are provenance, not current.

ADR-0017 (`docs/adr/0017-minimal-enforcement.md`) decides what counts as a finding: a check on chain
must stop an honest operator being fined or locked out, or let a stranger prove **and collect** a
fault that changes the chip ledger, the cards a seat saw, or the model that answered. Detection
alone belongs in pp-verify.

## Open

None. Every id this register has ever named has a row in `audit/FINDINGS.tsv` with a status of
`fixed`, `accepted`, `deploy-guard`, `property`, `removed` or `superseded`.

## Accepted limits and properties (ADR-0017, ADR-0020)

- **D1-1** — accepted limit, gas: act-time signature recovery costs 30–42k per turn (14–19M per
  table) against 84.4M used of an 86.9M ceiling. Per-turn hashes are anchored on chain, the full
  bodies and signatures are published to 0G, `bundleRef` is anchored per hand, `settle()` refuses a
  hand with no `bundleRef`, and pp-verify SIGNER recovers every signature to `TEE_SIGNER`. What
  cannot be collected is a withheld preimage; pp-verify reports it. Owner decision 2026-12-15
  (`verify/decisions.md` D-V02), recorded in ADR-0017 and ADR-0020.
- **R-05** — the same accepted limit: a fabricated leaf is detectable by replay and not collectable,
  because the only close (signing at anchor) is the check ADR-0017 rejects on gas. ADR-0017,
  ADR-0020.
- **AUD2-P1** — premise void: `act()` never verified a signature and ADR-0017 forbids adding one.
- **AUD3-F4** — prover gas grief through the uncapped `onFraud` call is accepted: the slash still
  lands inside EIP-150's 1/64 floor, so it is not blocking. ADR-0017.
- **D3-01 / D3-02** — no change: with the 8 h registration cap and 24 h escape floor, `escape` is
  reachable only when the operator has stalled, and `settleAbandoned` returns its bond after
  `ABANDON_WINDOW`. ADR-0017.
- **AUD5-F8-RESIDUAL** — **accepted property** (ADR-0020). The `view_root`/`turn_nonce` anchors are
  gone from the wire body at **canon-v4** (the request became the wire body only), so VIEW_ROOT can
  only compare them when a record still carries them; it does, and fails when they disagree.
  Reintroducing an anchored root is a later canon version; v6 did not change the body's key set.
  VIEW_ROOT reports what it examined rather than passing on zero items (D-20).
- **ERASURE-RESIDUAL** — **accepted property** (ADR-0020). A fixture that deletes a hand *and* every
  `recorded` move for it is indistinguishable from a shorter game without an external anchor. CHAIN
  catches a deleted hand whenever its moves remain; it cannot catch a total erasure. That is a
  property of what the record is, not a bug to fix. `verify/CIRCLE-MAP.md` ("Accepted-risk
  cluster", verdict (c)) is the analysis.

## Fixed — IMD swarm audit batch (2026-12-17)

External audit (imd.fun job `88614145`, four specialists and a judge) of the public mirror of tag
`v0.9.0-audit` (`5b9c12c`). Seven new findings, all reproduced then fixed in `f049ca1`
(`tests/contracts/ImdAudit.t.sol`, red before the fix, green after); rulings in ADR-0021.

- **IMD-1** (High) — `_forfeit` reported with an unchecked `TABLE.call(onFraud())`: a slash could
  land while the confiscation inside it ran out of gas, leaving `slashed = true` and the escrow
  with no exit. `_forfeit` now reverts `InsufficientGas` below a 750k gas floor (measured need
  ~600k). This is where the accepted AUD3-F4 ends.
- **IMD-2** (High) — the F2 cards read trusted the first `"content":"` in the body; a decoy user
  message first, or a second system message, hid foreign cards (`NoViolation`). The content
  string must now close into `,"role":"system"}` and `"role":"system"` occur exactly once.
- **IMD-3** (Medium) — `cancel()` called `VAULT.refund` unguarded: after a permissionless
  `escape` it reverted `EscrowClosed` forever and the bond was locked. Now guarded by
  `VAULT.state == ESCROW_OPEN`, like `settle()` and `settleAbandoned()`.
- **IMD-4** (Medium) — the court's move grammar was wider than canon's: a lower-case size `f`
  read as 15, and a bare-form `\n` escape read as a terminator. Both are now unreadable, so the
  anchored illegible reply is a violation (AUD3-F1) rather than `NoViolation`.
- **IMD-5** (Low) — the orphan pot carry went to the best live hand overall. Now to the winner
  set of the highest layer that actually paid, split in button order; a short all-in no longer
  wins chips above its own stake.
- **IMD-6** (Low) — a lone seat that had matched an all-in was handed a turn on which it could
  fold a called pot. Betting is over when at most one non-folded seat is not all-in and it has
  matched: the board runs out (also at the deal).
- **IMD-7** (Low) — a raise to a full bet over a sub-minimum all-in bet did not reopen action for
  a seat that had checked. The street tracks `fullBet`; a raise is full when
  `to - fullBet >= lastRaise` (25 over a 15 shove, bb 20, reopens the checker).

## Fixed — merged fix batch (2026-12-16)

- **CANRAISE-1** — `b5bca2c`: `startHand` publishes `can_raise = !folded && !allIn` after the
  blinds, so a blind-emptied seat is no longer advertised as able to raise preflop;
  `tests/contracts/AuditRegressions.t.sol::test_a_blind_emptied_seat_is_published_cannot_raise`.
- **AUD2-02** — `eeeb6b7`: `settleAbandoned` clears the in-progress hand, so `act` after an
  abandoned settlement reverts; `tests/contracts/AbandonedTable.t.sol::test_act_after_settle_abandoned_reverts`.
- **R-06** — `fe13bcc`: the turn clock gets a 30 s floor (`TURN_SECONDS_MIN`), so a timeout is no
  longer an operator-chosen near-zero; `tests/contracts/ContractV2.t.sol::test_turn_clock_has_a_floor`.
- **R-09** — `668100c` (+`be235d9`): pp-verify calls the `--verifier` and refuses a court that does
  not govern the table, or answers no `TABLE()`/`TEE_SIGNER()`;
  `tests/test_gp06_verify.py::TestLiveChain::test_a_verifier_that_does_not_govern_the_table_is_refused`.
- **R-13** — deploy-guard (`962b65c`): `deploy.py --check` refuses a registry naming an address with
  no code, so a verifier built against a codeless table cannot pass as deployed;
  `tests/test_deploy_script.py::test_check_refuses_a_registry_pointing_at_nothing`.
- **AUD1-03** — deploy-guard (`7a63e33`): a paid table's bond must cover the escrow in USD;
  `tests/test_deploy_script.py::test_deploy_refuses_a_bond_below_the_escrow`.
- **AUD1-04** — deploy-guard (`0985bd7`): a skipped token probe is fatal for a named token, and
  `--allow-unproven-token` records the gap;
  `tests/test_deploy_script.py::test_token_probe_skip_is_fatal_for_a_real_token`.
- **D2-F-4 / D3-03 / AUD1-02 (shared vault)** — deploy-guard (`666c3a2`): `deploy.py --check
  --other-registry` refuses two registries that share a `PromptVault`;
  `tests/test_deploy_script.py::test_two_registries_may_not_share_a_vault`.
- **R-01, R-02, R-03, R-04, R-07, R-08, R-10, R-11, R-12** — `d730b94` (contract v2): F3 binds the
  TEE signer; the bond pays `TABLE.OPERATOR()` after both windows; the bond is in ETH with a floor;
  the windows are coupled; STATE compares every attested field; MODEL hashes the claimed model and
  params back to the anchored commitments; CHAIN compares the verified hand set to `handCount()`;
  `escape` does not brick `settle`; and a short all-in survivor is paid its own pot layer
  (`ContractV2.t.sol::test_escape_does_not_brick_settle`,
  `::test_orphan_layer_is_paid`; `ReceiptVerifier.t.sol`, `BondWindow.t.sol`, `BondFloor.t.sol`,
  `tests/test_gp06_verify.py`).

## Fixed — earlier batches

- **AUD1-01 / AUD2-01** — `f403854`: `REG_SECONDS <= 8 h`, seal refuses after the window, cancel
  accepts a full table and stamps `settledAt`; proof `tests/contracts/Adr0017Lifecycle.t.sol` fails
  before and passes after. 45-hand e2e on this tree: class-4 slash executed, bond forfeited, payers
  refunded, 82,811,372 gas / 447 turns.
- **POKER-F5 / F6** — `1ecdbcd`: a sub-minimum all-in BET no longer reopens betting for a seat that
  already acted, and a raise over a sub-minimum all-in bet completes to the minimum bet (BB) rather
  than `bet + bb`. Probes in `tests/contracts/PokerEdgeCases.t.sol` failed on the old code and pass
  now; BUILD-SPEC §5 was corrected in the same batch.
- **POKER-F4** — **REMOVED, not fixed** (`dad584b`): the owner ruled the house must never show a
  player's card, so `showCard` is deleted rather than made honest.
- **AUD3-F1 residual** — closed 2026-12-14 (`2780e6c`). One real 0G document is committed at
  `tests/fixtures/0g_document.json` (provider `0x2161…348c`, glm-5.3-flash, signer `0x878d…6c96`,
  118.5 s round trip, `MOVE|4|2` followed by prose). `tests/test_0g_document_binding.py` holds both
  parsers to it. It also confirms POKER-F3 was not hypothetical: the live model answered a raise
  with prose after the move.
- **AUD-5 F1** — `ae45922`: exactly two messages, roles system then user; the strategy is compared
  in the user message only, and message 0 must carry exactly one `CARDS` marker that ends it.
- **AUD-5 F3** — `ae45922`: the attested state block is parsed and every field it carries compared
  to `public_state`; the note names them, and fields the block does not carry are named as not
  carried.
- **AUD-5 F4** — `ae45922`: a fixture carrying signatures but no `tee_signer` FAILS; skipping is
  only allowed in live mode, where an unset signer is a deployment fact.
- **AUD-5 F5** — `ae45922`: `hand_count` is required in fixture mode, must equal the hand entries
  and cover 1..N once; `read_chain` now emits the key `normalise` reads.
- **AUD-5 F7** — `ae45922`: non-integer pot/to_call fail, comparisons are counted, VIEW_ROOT fails
  at zero (D-20), and an anchored `view_root`/`turn_nonce` is compared when a record carries one.
- **AUD-5 F8** — `583d017`: `CANON_ID` is v5 and `CANON_VERSION` is the manifest's hash, compared
  to the record; a record played under other rules fails SEED. The pin is held to the manifest file
  by `tests/test_gp06_verify.py::test_the_pinned_canon_version_is_the_manifest_hash`.
- **AUD-5 F10** — `583d017`: the generic cards parser requires exactly one marker (it used `rfind`,
  so a second line silently won); `prompt_template._card` is pinned to the same table.
- **AUD-5 F11** — `583d017`: the docstring's MH1 header and six-secret seed are corrected, the
  fixture format no longer documents `secret_commit`/`secret`, and the dead
  `parse_header`/`HEADER_LEN` are deleted.
- **AUD-5 F2** — `cf8e173`: exactly one `CARDS` marker inside the system string, and it must end
  that string; `ReceiptVerifier.t.sol` plus the matching pp-verify bound.
- **AUD-5 F6** — `2265f8a`: pp-verify compares the normalised strategy the model read; digest stays
  on raw bytes; `tests/test_pp_verify_prompt_clean.py` (2 failed before, 6 pass).
- **ENCODER-1 / AUD-5 F9 (canon v6)** — `59b4c45`, `f4aab03`: the enclave hashes the REQUEST with
  Go's default encoder, which writes `&` as `\u0026`; canon-v6 adopts the request rule as canon's
  own (Go `encoding/json` with `SetEscapeHTML(true)`), pinned by a 44-string corpus
  (`tests/test_canon_v6_go_parity.py`). Live proof: one v6 request carrying `&`, `<`, `>` and
  U+2028 through the production path to `0x2161…348c`, signed reqHash/respHash matching canon's
  local hashes (`tests/fixtures/canon_v6_live_probe.json`). `docs/canon-v6.txt` states the CARDS
  line is ELEVEN characters, its real width, pinned by
  `tests/test_cards_spelling.py::test_the_manifest_exists_and_is_named_v6`; the v5 manifest keeps
  its wrong "Sixteen characters" sentence byte-for-byte as a deployed historical record.
- **STATE-PARITY (R1-R6)** — `171fb37`: pp-verify's `_Replay` starts a busted seat folded/out,
  posts blinds and antes from live seats (heads-up: the button posts the SB), takes the ante as
  `min(ante, chips)`, completes a raise over a sub-minimum bet to `bb`, and reopens only on a bet of
  at least `bb`; `tests/test_state_replay_parity.py` (6 of 7 fail on `c6c19e5`), 45-hand e2e
  `STATE` 454/454 after 496 live false findings — see `docs/STATE-REPLAY-PARITY.md`.
- **POKER-F3** — `0b472c6`: deleted `_legalise`; an illegal parsed move now re-asks once then
  returns False so `actTimeout` submits the fold/check;
  `tests/test_runner_never_rewrites_a_move.py` (8 failed before).
- **POKER-F1** — `0b472c6`: button advances from `_h.button` (last deal), not an absolute formula;
  `tests/contracts/PokerRulesFix.t.sol::test_the_button_never_repeats_after_a_bust`.
- **POKER-F2** — `0b472c6`: when blinds make everyone all-in, `startHand` skips to street=3 with
  `actor=NO_ACTOR`; the renamed test asserts the fold cannot happen (`PokerRulesFix.t.sol`).
- **C-01** — `5ffef79`, `cf8e173`, `b9f0225`: the court reads both honest body shapes (F4,
  `V4CourtGap.t.sol`) and the canon-v5 cards line bounded to the system message (F2,
  `ReceiptVerifier.t.sol`).
- **AUD3-F1 / F2 / F3** — `4f081e2`: an anchored but unreadable body, signature or move is a
  violation, not a refusal; `CourtConformance.t.sol`, `ReceiptVerifier.t.sol`.
- **DELTA-1 D1-2** — `af89153`: the faulty leaf is named by position, not by hash;
  `tests/contracts/DuplicateHash.t.sol` builds real twins.
- **DELTA-2 F-1** — `115c53b`: the bond waits for the later of `DISPUTE_WINDOW` and the vault's
  `FRAUD_WINDOW`; `BondWindow.t.sol`.
- **DELTA-2 F-2** — `331c141`: no `bondOwner`; the bond pays `TABLE.OPERATOR()` after both windows;
  `BondWindow.t.sol`.
- **DELTA-2 F-3** — `6d05bff`: `MIN_BOND_WEI` = 0.001 ETH; `BondFloor.t.sol`.
- **G-01** — `d730b94`: `ci/spec-lock.json` records ADR filenames and `check_registry_set` fails
  unless a new ADR name exists (ADR-0014); `tests/test_gate_catches_bugs.py`.
- **Pre-settlement confiscate labelled `Escaped`** — `b3c6310`: `_refundEscrow` is split so the
  caller owns the label; `confiscate` stamps `confiscated` and emits `Confiscated`, escape keeps
  `Escaped`, and `escape`/`refund` refuse an already-confiscated escrow;
  `tests/contracts/HeldPayout.t.sol::test_confiscate_before_settlement_refunds_the_payers`.
- **Indexer decode** — `6adda39`: `uint8[5]` event fields read as five ABI words; tests encode
  logs with `eth_abi` from the compiled ABI (3 failed on the old decoder);
  `tests/test_indexer_decode.py`.
- **`e2e/probe_f2_slash.py`** — removed (`748ad14`): it proved nothing and could only exit 1,
  superseded by `--fraud-class view`.

## Standing rules

- A regression test must reach the claimed branch **without** mutating state to get there, and a
  bug reproduction is named `test_repro_`, never `test_BUG_` beside tests whose passing means fixed.
  Three instances: `ContractV2.t.sol:318`, `Delta2Value.t.sol:352`, and the D3-01 gate.
- A check may not PASS on zero items (D-20): fail closed or say what was not examined.
- A refusal must never pay the accuser: before the hash binds the bytes to the operator, an
  unreadable body is `BadBody`; after it, the same bytes are the operator's violation (AUD3-F1).
- A finding's status is a row in `audit/FINDINGS.tsv`, never a sentence only (ADR-0020, GP-12).
