# Open findings — delta audit 2026-12-13

Nine findings from three read-only lenses at `96984f6`. Two are closed with positive proof.
The rest are recorded here with what blocks each one, so none is quietly forgotten and none is
mistaken for fixed.

## Closed

| ID | Sev | Fix | Proof |
|---|---|---|---|
| DELTA-2 F-1 | Medium | bond waits for the later of `DISPUTE_WINDOW` and the vault's `FRAUD_WINDOW` | `tests/contracts/BondWindow.t.sol` — fails at `47611e4`, passes now, with a control that the bond still leaves once both windows close |
| DELTA-2 F-3 | Low | `MIN_BOND_WEI` = 0.001 ether (B.7's "documented floor", which only ever existed in the spec) | `tests/contracts/BondFloor.t.sol` — 5 cases |

## Addressed by ADR-0015: D1-1 and R-05

**ADR-0015 (accepted 2026-12-13):** `act()` accepts the full signature and verifies recovery on-chain.

**Why this closes both:**

- **D1-1** — An operator can no longer anchor a garbage `sigHash` because the signature must recover
  to `TEE_SIGNER` before the leaf is written. F3 ("that signature isn't the TEE's") is now provable.
- **R-05** — A fabricated leaf is impossible because every leaf's nine words are signed by the TEE,
  and the operator cannot forge that signature. The transcript is self-proving.

**Assumption:** The TEEML is genuinely independent of the operator (verified at deployment, stated
in PRODUCTION-PLAN). If not, the binding proves consistency, not honesty.

**Trade-off:** Calldata per move increases ~2.3x (~180 gas vs ~80 today). For a 400-turn game: ~40k
additional gas, acceptable within the 86M ceiling.

**Reproduced defects remain visible for testing:**
- `tests/contracts/R05Fabricated.t.sol` — anchoring a fabricated chain now fails at `act()`, not later
  at `slash()`.
- D1-1 tests in `tests/audit/delta1/` will flip from "F3 inert" to "F3 provable."

## Open — half-closed 2026-12-13 (F4 fixed, F2 blocked on a decision)

### C-01 (High) — the on-chain court cannot adjudicate a canon-v4 turn

`ReceiptVerifier._checkView` (F2) parsed a 142-byte `MH1|seat|cards|…` header from the request body,
and `_checkMove` (F4) required the response body to START with `MOVE|k|s\n`. canon-v4 removed the
header (the request is the six-key provider JSON) and respHash covers the whole provider response
document, where the MOVE line sits inside `choices[0].message.content`. So for every genuine v4 turn
both classes reverted `BadBody` before they looked at the evidence.

**F4 — CLOSED, fails-before/passes-after.** `_parseMove` now reads either body shape: the bare
`MOVE|` prefix at byte 0, or the response document, located by the structural needle `"content":"`.
The needle cannot appear inside a JSON string value (a quote there must be escaped), so a model's own
prose cannot manufacture one — held as `test_F4_a_spoofed_content_key_inside_the_prose_cannot_slash`.
No evidence-format change: the body is hashed whole, so an offset would have been a claim by the
accuser about the accused's bytes. The terminator is accepted as `0a` or Go's `5c 6e`, because the
provider re-serialises and emits `\n` — measured on a real bundle; a court accepting only `0a` would
have refused every live document.

- Proof of the hole: `test_repro_F4_with_a_v4_response_document` (deleted with the fix, at `321c5d2`
  it asserted `BadBody` and that the bond survived). Proof of the fix:
  `test_F4_with_a_v4_response_document_slashes` plus three controls (agreeing document → no
  violation; spoofed key → no violation; malformed move → `BadBody`, bond intact).
- End-to-end: **45-hand run executes the slash** — tx `18cd7a3c…5e8`, 6e15 wei forfeited, 95% to the
  treasury claim, payers refunded, pp-verify `12 checks, 1 failed`, `VERDICT: FRAUD (MOVE)`. Gas
  85,498,537 over 721 txs / 468 turns.
- `e2e/run_e2e.py:530` fixed: it sliced `resp_bytes[5:6]` and `int(…, 16)`, which is a character
  inside `"choices"` on a v4 document; it now reads the move with `canon.parse_response`.

**F2 — STILL OPEN, blocked on an owner decision (asked 2026-12-13).** Under canon-v4 the cards reach
the model only as English prose (`Your hole cards: Five of hearts, Seven of clubs.`), so there is no
machine-readable field for the court to compare against `holeCards(hand, seat)`. Options, each
mechanically possible (checked against the seam's actual inputs):

- **(c) A machine-readable cards line in the hashed user message** — `envelope-v2` + a `canon-v5`
  manifest; the court scans for the marker and compares both cards. Strongest, and the same move
  already made when action history entered `public_state`. Cost: a canon bump, so all four writers
  and the pin move together, and the envelope version is not itself attested (it is a bundle fact),
  so the manifest is what pins the bytes.
- **(a) Evidence names an offset to a card phrase** — no canon bump, but the court sees ONE card
  (the format carries one offset), and a phrase scan can hit prose the strategy itself contains:
  measured, a string of card names in a player's prompt would appear in the hashed body. Weaker, and
  it puts a search problem in front of every prover.
- **(b) Retire F2 on chain** — pp-verify keeps the SILO check; the bond stops punishing a view fraud.
  Free, and honest if stated, but it narrows the claim: F2 becomes detectable, not collectable.

**Recommendation: (c).** It is the only one where the court's check is a comparison rather than a
search, and the precedent (action history) already landed once.

### Re-checked while fixing C-01, not a new finding

`_parseHeader` (F2) still parses `MH1|` and is now dead for every live turn. It goes with F2's fix,
whichever option is chosen — do not delete it before, because `testF2_*` in `ReceiptVerifier.t.sol`
is the only thing asserting the F2 branch exists at all.

## Closed 2026-12-13 (both halves of C-01, `5ffef79`)

**C-01 F4** — `_parseMove` reads either body shape: the bare `MOVE|` prefix, or the provider
response document located by the structural needle `"content":"` (which a model's prose cannot
forge — a quote inside a JSON string must be escaped). Terminator accepted as `0a` or Go's `5c 6e`.
No evidence-format change. Proof: `tests/contracts/V4CourtGap.t.sol` (5 tests + 2 controls), the
45-hand e2e slash at tx `18cd7a3c…5e8`.

**C-01 F2** — canon-v5 (`docs/canon-v5.txt`) adds `CARDS Ah 5c` to the attested SYSTEM message;
`_checkView` compares both tags positionally to `holeCards`. Proof: 7 `testF2_*` cases
(`tests/contracts/ReceiptVerifier.t.sol`) and a real 45-hand game with `--fraud-class view` where
class 2 slash executed (tx `b10a42f3…b216`), bond forfeited, `VERDICT: FRAUD (SILO)`.

Two earlier designs died on measurement and are recorded so nobody rebuilds them: an evidence
offset (a claim the accuser makes about the accused's bytes) and a prompt filter banning card tags
(rejected "call 5c 7c in position"). Reasons in `docs/BUILD-DECISIONS.md`.

## Open — found by the Phase-2 lens round at `b9f0225`, verified by the orchestrator

Both were re-derived from source by the orchestrator, not taken on the lens's word.

### AUD3-F1 (Medium) — FIXED (this commit): an anchored response with no legal move is unadjudicable, so the operator keeps the bond

**Closed by one rule, applied to F2, F3 and F4 together (owner: "go with recommended"):** once
`sha256(body) == respHash` (or `== reqHash`, or `keccak(sig) == sigHash`) proves the bytes are the
OPERATOR's, no refusal may favour it. The three parsers now return a success flag instead of
reverting, and every class check treats a failed parse of anchored bytes as the violation. Before
the anchor, a refusal is unchanged — there the prover chose the bytes.

No canon bump: the wire format, hashes, leaf and evidence encoding are unchanged; only the court's
remedy moved, so it is GP-06 `spec_version` 10 → 11. Why it is safe for an honest operator: the
runner parses every reply before anchoring (one re-ask, then a legal timeout), and `ReceiptTee`
now refuses a signature the court would not recover (`tests/test_receipt_tee_guard.py`). The two
grammars are pinned by `tests/test_court_conformance.py` + the generated
`tests/contracts/CourtConformance.t.sol` (all 11 legal moves, mock-lane document shape).

Fails-before / passes-after, each run against `HEAD`'s court: six tests FAIL there
(`BadBody` ×5, `BadSig` ×1) and PASS here; the two polarity controls
(`test_F4_the_same_unreadable_body_is_refused_when_the_operator_did_not_anchor_it`,
`testF3_the_same_unrecoverable_signature_is_refused_when_not_anchored`) PASS on both.
45-hand F4 e2e on the final tree: class 4 slash executed (tx `84883952…cb1c0`), bond 6e15 wei forfeited, treasury claim 5.7e15 (95%), 84,390,040 gas, 457 turns, exit 0.
45-hand F2 e2e (`--fraud-class view`) on the final tree: seat 3 shown seat 4's cards, class 2 slash executed (tx `bcb790d9…c084`), same 6e15 / 5.7e15 split, `VERDICT: FRAUD (SILO)`, 84,194,324 gas, 451 turns, exit 0.

**Residual, not closed:** no live 0G response document is committed, so the conformance corpus is
the mock lane's rendering of the provider shape. If the live provider's bytes differ (a key order,
an escape), the pin cannot see it. Capture one real document into `tests/fixtures/` before mainnet.

The text below is the finding as registered.


`_checkMove` proves `sha256(body) == respHash` — the bytes ARE what the table anchored — and then
reverts `BadBody` when the move cannot be parsed. But the prover cannot choose those bytes: the hash
bound them. So an operator that anchors a prose or EMPTY reply (measured live: `finish=length`
returns empty content at 256 and 320 tokens — `docs/TEE-LANE-BLOCKER.md`) and records any move it
likes keeps the whole bond, and `onFraud` never fires, so the escrow is never confiscated.

The polarity argument in the contract header ("a refusal must never pay the accuser") does not
apply: the accuser supplies no bytes here, `respHash` does. This is the same
detected-off-chain/refused-on-chain shape C-01 closed for well-formed documents.

Fix direction (NOT applied): after the hash check succeeds, an unparseable move on a PLAYED leaf is
a violation, not a refusal. Cost: a future provider shape the court cannot parse becomes a false
positive, so the canon version has to gate it — which is why it wants a `canon-v6` decision rather
than a patch. Reproducer: `test_BUG_F4_unparseable_anchored_response_evades_the_court` in
`audit-lens worktree p2aud3, test/attack/aud3/Aud3Court.t.sol`.

### AUD1-01 (Medium) — the escape clock starts at deploy, so a long registration window makes a live game escapable

`PromptVault._openedAt` is stamped by `open`, which `PromptTable`'s **constructor** calls
(`PromptTable.sol:317`). `ESCAPE_DELAY` is 24h and `REG_SECONDS` has no upper bound (only non-zero
is rejected). Worst game is 554 × 90s = 13.85h, so any registration window above **10.15h** leaves
a game that can be escaped mid-hand: a losing payer calls permissionless `escape()`, every payer is
refunded, `settle` then skips the payout and the operator's fee is never paid.

Verified by the orchestrator from source plus the arithmetic above. The e2e uses a 1h window, so it
is safe by luck rather than by rule. Fix is a decision, not a patch: anchor the clock at `seal`, or
bound `REG_SECONDS` so `REG_SECONDS + worst_game <= ESCAPE_DELAY`, or derive the delay from the
window. Reproducer: `test_BUG_escape_is_available_mid_hand_when_registration_runs_long`
(worktree p2aud1, `test/attack/aud1/Money1_VaultPaths.t.sol`).

## Open — blocked on a decision, not on effort

### D1-1 (High) — `sigHash` is anchored unvalidated, so F3 is unprovable when the operator wants it to be

**Narrowed by the AUD3-F1 rule, still open.** If the operator PUBLISHES the bytes behind a bogus
sigHash (as the bundle normally does), F3 now slashes
(`testF3_a_published_non_signature_behind_the_anchored_sighash_slashes`, `BadSig` at `HEAD`). If it
WITHHOLDS them, nothing a prover can bring matches the anchor, so `BadRecord`
(`testF3_a_withheld_sighash_preimage_is_still_unprovable`, pinned on purpose). Option 1 below is
still the only full close.


`act(kind, size, reqHash, respHash, sigHash)` receives the **hash** of the signature, never the
signature. `_apply` writes that word into the leaf. `ReceiptVerifier._checkSigner` then requires
`keccak256(sig) == w[i+8]` **before** it recovers. So an operator that anchors `keccak256("x")`
makes F3 unprovable for ever: every honest signature fails the first comparison (`BadRecord`), and
the bogus hash has no signer to check.

**Why this cannot be fixed at the anchor as the code stands:** the three candidate fixes are not
all available.

1. *Anchor-time recovery* — requires the signature at `act`, which requires changing `act`'s
   signature and the runner that calls it. A seam change (ADR-0001), so it is yours to approve.
2. *Anchor-time shape check* — impossible: keccak is not invertible, so the table cannot tell a
   signature hash from a random hash. This option does not exist.
3. *Document it as accepted* — the bond and escrow are the only value at stake, and a cheat voids
   its own payout, so the operator's incentive is to anchor honest hashes. Cheap, but it means the
   "the record is bound to the TEE" claim is a behaviour, not a proof.

**What it costs to leave open:** the TEE binding is only as good as the operator's own choice. A
third party verifying a bundle can still detect it (`pp-verify` reports the bad record as a
finding), but cannot *punish* it. The bond is the punishment, and F3 is how it is collected.

**Recommendation:** option 1, as a spec change (`act` gains `bytes sig`, `sigHash` derived on
chain). It is the only one that turns the claim into a proof. It touches `PromptTable.act`,
`_apply`, `runner.py` and the e2e — a real batch, not a patch.

### D3-01 / D3-02 (Medium) — the B.10 escape fix is dead code for the case it exists for

`settle()` gates on `handCount < HANDS && alive > 1` **at line 561**, before the `escrowLive`
branch at 574 that B.10 added. A mid-game escape therefore still leaves `settledAt == 0` and the
bond locked, which is the exact defect the branch was written to prevent. `ContractV2.t.sol:318`
zeroes five stacks to get past the gate, so the project's own regression test arranges around the
defect it is meant to prove fixed. D3-02 is the same lock from the other side: `anchorHand` is
`ErrNotOperator` for everyone but the operator, so a departed operator's missing `bundleRef`
blocks `settle` permanently.

**Blocked on:** who may settle once the operator is gone. Moving the `escrowLive` branch above the
gate fixes D3-01 for the escaped-escrow case, but a table with a live escrow still needs every
hand anchored *by the operator*. Options: (a) reorder the branch and accept that a departed
operator with a live escrow still locks (narrow but honest); (b) allow any address to `anchorHand`
a bundle that `pp-verify` accepts; (c) let `settle` complete without bundle refs and let the
absence be a public fact instead of a revert.

**Recommendation:** (a) plus (c) — reorder, and make an unanchored bundle a recorded fact
(`SettledWithoutBundle`) rather than a lock. (b) hands a permissionless caller the ability to name
a bundle, which is a different trust question.

## Open — mechanical, not blocked

| ID | Sev | What it is |
|---|---|---|
| DELTA-1 D1-2 | Medium | **code fixed, proof weak.** The leaf chosen for a body was the first hash match and the loop returned, so a second leaf sharing that hash was never examined. Now `_soleMatch` scans every leaf and reverts `AmbiguousLeaf` on two matches. Caveat: `tests/contracts/DuplicateHash.t.sol` passes against the UNFIXED contract as well, because it cannot construct a body whose sha256 equals a chosen hash — so it demonstrates the refusal path, not the closed hole. A real proof needs a body the test can hash, i.e. a fixture built back-to-front from a chosen body. |
| DELTA-2 F-2 | Medium | a stranger's 1 wei deposit sets `bondOwner`, so the operator can never top the bond up and `seal()` reverts for ever. Fix: let the operator deposit regardless of owner, or refund-and-reassign. |
| DELTA-2 F-4 / D3-03 | Low | a shared vault strands a second table's escrow (`canFinalize` answers for one `TABLE`). Fix: bind `PromptVault.REFEREE` per table, or refuse a second `open` on a vault that already has one. |

## Open — found 2026-12-13 after canon-v4 (`0a6128c`), not yet fixed

### C-01 (High) — the on-chain court cannot adjudicate a canon-v4 turn, so F2 and F4 are unpunishable

`ReceiptVerifier._checkView` (F2) parses a 142-byte `MH1|seat|cards|…` header from the request
body, and `_checkMove` (F4) requires the response body to START with `MOVE|k|s\n`. canon-v4
removed the header (the request is the six-key provider JSON) and respHash now covers the whole
provider response document, where the MOVE line sits inside `choices[0].message.content`.

So for every genuine v4 turn both classes revert `BadBody` before they look at the evidence. A
proven-off-chain F4 (pp-verify catches it) can no longer be collected from the bond. F3 is
unaffected: `_checkSigner` only hashes the body.

- **Reproduction:** `tests/contracts/V4CourtGap.t.sol` — both `test_repro_` cases PASS while the bug
  exists (they expect `BadBody` and assert the bond is untouched). Flip them after the fix.
- **Also hit by:** `e2e/run_e2e.py:530` crashes on a 45-hand run (`int(resp_bytes[5:6], 16)` on
  a JSON document). Fixing that parse alone would only move the failure to the slash preflight.
- **Why the 2-hand live run passed:** short runs stop before settlement, so the slash is skipped
  by design (`F4 slash skipped: --hands 2`). Only a 45-hand run reaches the court.
- **Fix shape (decision needed, contract change → audit pin moves):**
  - F4: extract `choices[0].message.content` on chain. The document is canonical (sorted keys, Go
    escaping), so the content offset can be located by a fixed key scan, or the evidence can carry
    the content offset and the court checks the bytes at that offset begin with
    `"content":"MOVE|` and lie inside the hashed body. The second is cheaper and still sound,
    because the bytes are hashed.
  - F2: the cards now appear only as English text in `messages` (e.g. "Ace of spades"). Options:
    (a) evidence names an offset where a card phrase appears and the court checks it is not the
    seat's dealt card; (b) retire F2 on chain and rely on pp-verify SILO (weakens the bond claim);
    (c) add a machine-readable cards line to the user message the enclave hashes.

## The methodological finding

This is the third instance in this project of a regression test that passes because it arranges
around the gate it exists to test:

- `ContractV2.t.sol:318` zeroes five stacks so `settle()` reaches the branch B.10 added.
- `Delta2Value.t.sol:352` asserts the *bug* succeeds (`assertTrue(ok, "the bond leaves…")`) and is
  therefore unable to pass after a fix; it is a reproduction wearing a regression test's name.

A "does not brick X" test should have to reach the claimed branch **without** mutating state to get
there, and a bug reproduction should be named `test_repro_`, not `test_BUG_` alongside tests whose
passing means fixed. Adopting both conventions would have caught D3-01 the day it landed.

## Open — lens round details worth a register entry (verified by the orchestrator)

### AUD3-F2 (Low) — FIXED (this commit, same rule as AUD3-F1): a high-`s` signature is valid secp256k1 but the court refuses it, so F3 cannot collect

`testF3_an_anchored_unrecoverable_signature_slashes` FAILS `BadSig` at `HEAD`, PASSES here; its
precondition asserts the twin recovers to the real TEE signer, so only the guard can be refusing.


`_recover`'s malleability guard turns an anchored high-`s` signature into `BadSig`. An operator that
anchors `keccak256(highS)` keeps the bond — the same self-immunisation D1-1 records for a 64-byte
sigHash, a second reachable shape of the same family. Not a new capability: the operator must find a
signer whose output it controls, which is the D1-1 assumption. Verified at
`contracts/ReceiptVerifier.sol:550`; reproducer in the p2aud3 worktree.

### AUD3-F4 (Info) — `_forfeit`'s uncapped `TABLE.call` lets the accused burn the prover's gas

The slash still lands (EIP-150 keeps a 1/64 floor), but the prover pays ~16x at a 3M budget and up
to ~64x. Measured 5,056,826 gas against 321,027 for the ordinary failing-`onFraud` case. Griefing,
not blocking. `contracts/ReceiptVerifier.sol:445`.

### AUD3-F3 (Info) — FIXED in this commit: a test that certified the empty set

`tests/contracts/DuplicateHash.t.sol` imported nothing but asserted either `BadBody` or a
hand-computed `AmbiguousLeaf()` selector. `grep -rn AmbiguousLeaf contracts/` → **0**: the error was
an interim shape replaced at `af89153`. The test therefore passed on any body at all, and
`test_the_ambiguous_leaf_error_is_distinct` asserted properties of a selector nothing can revert
with. Renamed to `test_a_body_matching_no_leaf_is_refused_and_moves_no_bond` and tightened to
`vm.expectRevert(BadBody)`; the duplicate-leaf property is proved by the two position tests, which
build real twins.

### AUD1-02/03/04 (Low) — carried forward

- **AUD1-02** a second table in one vault can never `release` (known F-4/D3-03); its escrow has no
  exit after settlement. Deployer-created, since the e2e makes one vault per table.
- **AUD1-03** `MIN_BOND_WEI` 0.001 ETH is $2 at the repo's own $2,000/ETH against a $6 escrow;
  break-even detection 75%. The floor's existence was closed as F-3; its ADEQUACY is still a
  convention, not a rule.
- **AUD1-04** a fee-on-transfer token breaks the conservation equality at deposit (6,000,000
  credited, 5,940,000 held) and the last withdrawer's claim is unbacked. `TOKEN` is immutable, so
  it is a deploy-time token-selection assumption the vault does not state.

### Deleted: `e2e/probe_f2_slash.py` (superseded by `--fraud-class view`)

It was committed while F2 had no end-to-end path, and it could never have worked: it drives
`run_e2e.py --fraud-hand 0`, which the e2e hard-asserts against (line 511 requires a planted fraud,
and that assertion is worth keeping). All three attempts exited 1 for infrastructure reasons, never
for a court reason — so it proved nothing and could not be made to. `run_e2e.py --fraud-class view`
plants F2 inside the real game instead and is what produced the class-2 slash at `b10a42f3…b216`.
A committed script whose only possible verdict is a failure is a false report waiting to be cited.

## Round 2 (lenses 2 and 5, at `5ffef79`) — verified by the orchestrator

### AUD-5 F2 (High) — FIXED at `cf8e173`: the cards read was not bounded to the system message

Reported as "the court reads the cards line from anywhere after the first content value", and it
was true of the code I landed at `5ffef79`. `_parseCardsLine` scanned to `body.length` and returned
the first hit, so two frauds were ruled `NoViolation` against real bodies: a line written only in
the **user** message (player text the court must never honour), and a **second contradicting line**
after a correct one. The read now requires exactly one marker inside the system string, ending it.
Measured on the artifacts: **434/434** honest bodies still accept, which is why the stricter rule
carries no false-positive risk. Same fix applied to pp-verify, which had the identical unbounded
`find` over the joined system+user text.

**The lesson, and it is the same one three times now**: "the first occurrence is dealer-composed"
is true of the *first* content value and says nothing about where the scan STOPS. C-01 assumed
provenance; it needed a bound as well.

### AUD2-01 (Medium) — `cancel()` permanently strands the operator's bond, and it is permissionless

`PromptTable.cancel():413` sets `state = Cancelled` without writing `settledAtTimestamp`; the only
writers are `settle():610` and `settleAbandoned():651`, both gated on Sealed/Playing. So
`ReceiptVerifier.withdrawBond():243` reverts `TableNotSettled` **for ever**. `cancel()` requires
only `state == Open` and the registration window to have passed (`:409-412`), so **anyone** can end
a table that did not fill and lock the operator's ETH with no recovery path.

Worth noting the direction: this is the mirror of AUD3-F1. There, a refusal paid the accused; here,
a terminal state the normal path cannot satisfy makes an honest operator's capital unrecoverable.
Both come from a gate that reads a field only some paths write.

### AUD2-02 (Low) — a Finished table still accepts turns

`settleAbandoned()` never clears `_h.inProgress`, so `act`/`actTimeout`/`showdown` still succeed on
a table that has settled and refunded (observed: a timeout accepted at turn 2). The chips cannot
move — the vault is already settled — but the chain keeps growing after the record was closed,
which makes the bundle and the root disagree about how long the hand was.

### AUD2-P1 (High, process) — the brief described an `act()` signature check that does not exist

`act()` takes five hashes and does **not** verify a signature (`PromptTable.sol:488-494`, confirmed
by reading it). No spec change introduced one. My lens-2 brief asserted otherwise and so does
`audit/PHASE2-SCOPE.md:59`; both are wrong. Consequence: **D1-1 / R-05 stay open**, and the "signer
is bound at act time" premise in some notes is not established.

## Economics — recorded, not a finding (owner question 2026-12-13)

On a slash the WHOLE bond goes: `PROVER_BPS = 500` (5%) to the prover by immediate transfer, 95% to
`penalties[TREASURY]` as a pull-payment claim. Separately, `onFraud` → `confiscate` refunds every
payer their entry from the escrow; the operator receives nothing. At the e2e's numbers (0.006 ETH
bond, $2,000/ETH, $1 × 6): prover $0.60, treasury $11.40, players $6.00 back, operator −$12.

The 5% is inherited from `madb-verifier` (D-5), not derived for Mad Holdem. Open question for the
owner: the prover's $0.60 covers gas many times over on Base but may be too small for anyone to
run a watcher. The lever is the bond size relative to the escrow (AUD1-03), not the split: a large
prover share turns permissionless policing into a bounty race. ADR-0011 said "95% to the players'
pool"; it now says treasury, which is what the contract does.
