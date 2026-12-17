# AUD-3 — Dispute court (ReceiptVerifier), commit `b9f0225`

Lens 3: the per-table bond and the permissionless fraud court. Read-only on `contracts/`; the only
writes are this file and `test/attack/aud3/Aud3Court.t.sol`.

- Tree: `/home/garvis108/projects/mad-holdem-audit/p2aud3`, branch `audit/p2-aud3`, HEAD `b9f0225`
  ("C-01 (F4 half): the court reads a canon-v4 response document"), clean before the audit.
- Run the new suite (the project's `foundry.toml` test dir is `tests/contracts`, so the attack path
  is named explicitly):
  `FOUNDRY_TEST=test/attack/aud3 forge test`
- Result of that command: **16 tests — 15 passed, 1 failed**. The single failure is
  `test_BUG_F4_unparseable_anchored_response_evades_the_court`, finding **AUD3-F1**; it asserts the
  behaviour the court does not have, per the polarity rule. `test_repro_empty_content_is_refused_by_the_court`
  is the same finding in the live `finish=length` shape and passes because it pins current behaviour.
- Untouched baseline, same tree: `forge test` → **204 passed, 0 failed** (16 suites).
- Note on the brief: `audit/PHASE2-SCOPE.md` does not exist in this tree or any sibling worktree.
  The standing rules were taken from `audit/PHASE1-SCOPE.md` §3 plus the brief in the task; the
  content is the same (read-only source, polarity, no git state, cite-by-existence).

## Findings

| ID | Sev | Finding | Status | Artifact |
|---|---|---|---|---|
| AUD3-F1 | **Medium** | F4 cannot adjudicate an anchored response whose `message.content` is not a legal move. `_checkMove` hash-binds the body and then `_parseMove` reverts `BadBody`, so an operator who anchors a prose answer and plays any move keeps the bond and never triggers `onFraud()`. pp-verify reports the same turn as a MOVE failure. | **Reproduced** (failing test + live-shape pin) | `test_BUG_F4_unparseable_anchored_response_evades_the_court` (fails), `test_repro_empty_content_is_refused_by_the_court` (pins the same shape); `contracts/ReceiptVerifier.sol:377-378`, `:473-506` |
| AUD3-F2 | Low | D1-1 addendum: a high-`s` (EIP-2) signature is valid secp256k1 and recovers to its signer, but `_recover`'s malleability guard turns the F3 proof into `BadSig`. An operator that anchors `keccak256(highS)` keeps the bond, the same self-immunisation D1-1 records for a 64-byte sigHash. No new capability over D1-1; a second reachable shape. | **Reproduced** (refusal) | `test_d11_addendum_high_s_anchored_signature_refuses_with_badsig`; `ReceiptVerifier.sol:550` |
| AUD3-F3 | Info | The D1-2 "proof" is partly stale: `tests/contracts/DuplicateHash.t.sol:97-129` imports/asserts the selector `AmbiguousLeaf`, which **does not exist in this tree** (it was the interim fix at `30c52f9`, replaced by position naming at `af89153`). `test_evidence_naming_two_leaves_is_refused` is vacuous: it accepts `BadBody`, which any body produces. `audit/OPEN-FINDINGS.md:145` still describes `_soleMatch`/`AmbiguousLeaf` as the current code. | **Reproduced** (grep + the test's own logic) | `tests/contracts/DuplicateHash.t.sol:97-129`; `grep -rn "_soleMatch\|AmbiguousLeaf" contracts/` → no hits |
| AUD3-F4 | Info | `_forfeit`'s uncapped `TABLE.call` lets the accused burn 63/64 of whatever gas the prover supplies. The slash still lands (EIP-150 floor), but the prover pays ~16× at a 3M budget, up to ~64×. Griefing, not blocking. | **Reproduced** (measured) | `test_onfraud_that_burns_every_forwarded_unit_cannot_block_the_slash` (5,056,826 gas) vs `test_a_failing_on_fraud_does_not_block_the_slash` at `tests/contracts/ReceiptVerifier.t.sol:603` (321,027 gas); `ReceiptVerifier.sol:445` |
| AUD3-F5 | Info | `withdrawPenalties` reverts `ZeroAddress()` when `msg.sender != TREASURY` (`:292`). Wrong named error; a test or indexer reading the selector is misled. No funds at risk. | **Reproduced** (source) | `contracts/ReceiptVerifier.sol:292` |

Ranking: F1 is the only finding that changes who keeps money. F2 is D1-1's family, not a new
capability. F3/F4/F5 are integrity/cost nits.

### AUD3-F1 — the court refuses the one class of body the operator authors

**Mechanism.** `_checkMove` first proves `sha256(body) == w[i+1]` (`:377`), so the bytes are the
exact response the table anchored. It then calls `_parseMove` (`:378`). If the body is a provider
document whose `choices[0].message.content` does not begin `MOVE|k|s` (prose, a refusal, a
truncated/`length` finish), `_parseMove` reverts `BadBody` (`:488-505`). The prover cannot choose
those bytes — the hash check fixed them — yet the revert is treated as "the court cannot decide",
so no slash and no `onFraud()`.

**Why it is a violation and not an honest refusal.** BUILD-SPEC G-9 (`docs/BUILD-SPEC.md:34`): a
response without a legal prefix "is not an action: the runner re-asks once, then the deterministic
timeout applies". A played turn (kind != 5) whose anchored response carries no move is therefore
already a rule violation; the table recorded a move the model never stated. The contract header's
justification for `BadBody` — "a refusal must never pay the accuser" (`:84-86`) — does not apply
here, because the accuser cannot supply the bytes: `respHash` does. The refusal is pro-accused in
exactly the case where the accused authored the evidence.

**Reachability.** The operator runs the inference call and the `act` call, and the model's answer is
not under on-chain control. The shape is measured live: at 256 and 320 completion tokens the model
returns `finish=length` with **empty content** (`docs/TEE-LANE-BLOCKER.md:46-48`), and a 1500-token
cap was nearly hit at 1448 (`:127`). Empty or prose content is exactly the body the court refuses. A
player's committed strategy prompt can also ask for prose, so a colluding player+operator pair can
force the shape. The TEE signature is genuine throughout.

**Value at risk.** The whole bond (deployable `REQUIRED_BOND_WEI`; 6e15 wei in the e2e) is
uncollectable for that table, and the escrow's confiscation trigger is never pulled: `onFraud()` is
called only from `_forfeit` (`:445`), so `PromptVault.confiscate` never runs and the operator keeps
the payout after `release`. The game outcome can also be steered by an operator-chosen move for any
turn it can induce a prose answer on.

**Off-chain parity.** `pp-verify:1206-1208` reports the identical bytes as a MOVE failure
(`parse_move_prefix` raises, `rep.fail("MOVE", ...)`), i.e. "VERDICT: FRAUD (MOVE)". This is the
same detected-off-chain / refused-on-chain shape that C-01 closed for well-formed documents.

**Fix direction (not applied — read-only contract).** Make the hash-matched-but-unparseable case a
violation for a played leaf, not a refusal: `_checkMove` already knows the body is the anchored
response, so `_parseMove` failure after `sha256(body) == w[i+1]` should slash (or a dedicated
`F6 malformed-response` class should). The polarity rule is preserved because the prover cannot
choose the bytes. The only cost is forward compatibility: a future provider shape the court does
not parse would become a false positive, so the canon version must gate it. The test asserts the
desired behaviour and fails on this tree with `BadBody()` before `_forfeit` (traced: chain check
passes, `sha256` runs, `BadBody` from the class check).

## Hypothesis-by-hypothesis result

### 1. The new document read (`_findContentValue`, `_parseMove`) — clean for values, one schema boundary

The design argument is: a quote inside a JSON string must be escaped, so model-authored prose cannot
contain `"content":"`. That is true of every string **value**, and it is the whole attack surface of
the `content` value itself. Eight payloads were built with a MOVE line of their own inside the
prose, each against a document whose real content line disagrees in one test and agrees in another:

| payload | bytes on the wire | needles |
|---|---|---|
| plain prose | `\nraise because…` | 1 |
| escaped quote | `\nsay \"content\":\"MOVE\|0\|F\" and fold` | 1 |
| JSON blob | `\n{\"content\":\"MOVE\|0\|F\"}` | 1 |
| double-escaped `\u0022` | `\n\\u0022content\\u0022:\\u0022MOVE\|0\|F\\u0022` | 1 |
| `finish_reason` value | `\nfinish_reason content_filter is not a key` | 1 |
| suffix key | `\n\"xcontent\":\"MOVE\|0\|F\"` | 1 |
| spaced colon | `\n\"content\" : \"MOVE\|0\|F\"` | 1 |
| `content` as array | `\n\"content\":[{\"text\":\"MOVE\|0\|F\"}]` | 1 |

Counts: 8 payloads × 4 core assertions {needle count, scan offset == the real `message.content`
offset, honest turn → `NoViolation`, bond still 1 ether} = 32 assertions, plus a post-call recount
of the needle (8 more); all held. A ninth body — real content `MOVE|1|F`,
prose claiming `MOVE|3|2` — slashes at 3/2, which is the direction that matters (the operator would
like the court to read the prose and escape; it cannot).

The argument does **not** cover keys. The scan has no JSON path: any object with a key named
`content` whose string value comes earlier in the document is read instead. A probe document with
`message.annotations[0].content = "MOVE|0|F\nfold"` before `message.content` gives two needles and
the court reads the decoy (`test_schema_boundary_a_second_content_key_before_message_is_read_first`).
The measured provider document has exactly one `content` key — `tools/gen_verify_fixture.py:594-601`
and `docs/TEE-LANE-BLOCKER.md:122`, with `message` holding only `content` and `role` — and Go's
encoder cannot emit a duplicate key from a map, so this is not producible today. It is recorded as
unproven U-1, with the probe as a pin: if the response schema ever grows a `content` string before
`message.content` (an annotations/audio wrapper), the court silently reads the wrong line.

Also verified: the court's terminator accepts the Go two-byte `\n` and the literal newline; the two
parsers' accept sets agree on all 11 legal `(kind, size)` combinations canon allows — 3 fold/check/
call × `F`, plus 2 bet/raise × 4 sizes — and the only accept-set difference is the `\u000a`/`\u004d`
escape spelling, which Go does not emit and which the court refuses (never a false slash).

### 2. Can the prover's `leaves` reproduce the anchored chain without the table's leaves? — no

`_requireChain` folds every leaf with `keccak256(abi.encode(chain, keccak256(abi.encode(<9 words>))))`
(`:338-346`); the table folds the identical preimage (`PromptTable.sol:733-741`), and `abi.encode` of
nine static words is the concatenation for both the mixed-width (`uint16`/`uint8`) and all-`bytes32`
spellings. All nine words, and the leaf order, are inside the fold, so a different list needs a
keccak second preimage.

Artifact: 14 mutations of a 3-leaf anchored hand. Nine are single-word inversions, one per word,
each first asserted to fold to a *different* root and then refused `BadRecord`; five are structural
— a dropped leaf, nine zero words appended, two leaves swapped, one leaf duplicated, an empty list —
each refused `BadRecord`. Bond untouched, no `onFraud`. Control: the untouched list reaches the class
check and slashes (`test_the_untouched_leaf_list_reaches_the_class_check`). Count: 14 refusals + 1
control.

### 3. Can a genuine leaf be used for the wrong turn or seat? — no

- Cross-turn: turn 3's document at leaf 0 is `BadBody` in F4 and F3 (respHash mismatch); leaf 0's
  body with leaf 1's anchored signature is `BadRecord` (keccak mismatch). 3 refusals, bond intact
  (`test_a_body_from_another_turn_cannot_punish_this_leaf`).
- F2 takes `seat` from the leaf (`:351`) and compares the header against `holeCards(hand, seat)`.
  A self-consistent header for seat 3 with seat 3's own cards cannot be checked against a leaf that
  records seat 2: it slashes; the matching seat-2 header is `NoViolation` (2 cases).
- F3 binds `keccak256(sig)` to that leaf's `sigHash` (`:371`) and recovers over *that leaf's*
  `reqHash` and the body's respHash (`:372`), so the signature cannot be borrowed.

Known and not re-derived: every canon-v4 request body still reverts `BadBody` in `_checkView`
because `_parseHeader` requires `MH1|` (`:449-458`); OPEN-FINDINGS records it as open by decision.

### 4. D1-2, independent verdict — fixed by position naming; the old proof is stale

`_soleMatch`/`AmbiguousLeaf` is not in this tree. The landed fix names the leaf by **position**
(`slash`'s `index`, `:320-321`), and the body must be that leaf's hash. Duplicate `respHash` is then
not ambiguity: two leaves sharing a response are two *records* of the same bytes, and the court
checks the record the prover names.

Proof built back-to-front (no sha256 preimage needed): the body is chosen first, its sha256 is the
shared respHash of an honest leaf (3/2) and a relabelled twin (0/15). Naming index 0 → `NoViolation`;
naming index 1 → the bond is forfeited. Two *identical* leaves answer the same at either position
(`NoViolation` twice, bond intact). Count: 4 calls, 2 outcomes, one per fixture.

That is the property D1-2 needed. The only residual is proof hygiene: `DuplicateHash.t.sol:97-129`
still tests the superseded `AmbiguousLeaf` refusal and would pass against any contract that reverts;
it should be retired (AUD3-F3).

### 5. Polarity of every revert in the proof path

The proof path (`slash` → `_requireChain` → the three checks → `_forfeit`) has 29 `revert` sites
across seven named errors. Each was classified "who wins if it fires":

- Caller error, no winner: `BadClass` (`:308`), the `abi.decode` of malformed evidence,
  `BadRecord` from a bad index (`:320`).
- Prover error, correct: `BadRecord` from a wrong leaf list (`:339,:345`), `BadBody` from a body
  that is not that leaf's hash (`:350,:370,:377`), `BadSig` from a signature that is not the
  anchored one.
- Accused wins, by design: `NoViolation` (no fault proven), and `InsufficientBond` on a second
  slash (`:309`) — one bond, one confiscation (D-13).
- Accused wins, **wrong**: three cases. (a) `BadBody` from `_parseHeader` on a canon-v4 body —
  known/open, C-01 F2, not re-derived. (b) `BadSig` from `_recover` on a high-`s` or non-65-byte
  anchored signature — D1-1's family, AUD3-F2. (c) `BadBody` from `_parseMove` on a hash-bound
  anchored response — AUD3-F1, the only one that is new in this commit.
- `TransferFailed` from `_send` to the prover (`:559`) reverts the whole slash, but only for a
  prover contract that refuses ETH; the prover chooses its own address.

Artifact: `test_every_refusal_in_the_proof_path_leaves_the_ledger_untouched` reaches six of them
(`BadClass`, chain `BadRecord`, index `BadRecord`, `BadBody`, `NoViolation`, `BadSig`) and asserts
bond == 1 ether, `slashed == false`, `fraudCalls == 0` after every one; the second-slash
`InsufficientBond` is in the forfeit test. Count: 8 refusal cases, 0 bond movements.

### 6. The forfeit — one payment, both claims payable, `onFraud` cannot block

- `bond` is zeroed and `slashed` set before any external call (`:435-436`); `slash` is
  `nonReentrant`; `withdrawPenalties` zeroes the claim before sending (`:295-297`). No path pays
  twice.
- `test_forfeit_pays_five_and_ninety_five_once_and_both_claims_withdraw`: 5% (0.05 ETH) to the
  prover, 95% (0.95 ETH) credited to `penalties[TREASURY]`, contract balance 0.95 ETH, second slash
  `InsufficientBond`, treasury withdraws 0.95, contract balance 0, second withdraw `ZeroAmount`,
  `withdrawBond` after the window `InsufficientBond`. Count: 2 recipients, 2 withdrawals, 3 refusals.
- `test_onfraud_that_burns_every_forwarded_unit_cannot_block_the_slash`: the table's `onFraud` never
  returns (an SSTORE loop); the call comes back false after the 63/64 forward, `FraudReported(table,
  false)` is emitted, the slash stands, `bond == 0`, `penalties == 0.95`. Count: 1 grief, 0 blocked.

## Unproven / out of scope

- **U-1 (schema boundary).** A second `content` key before `message.content` would be read instead of
  the real move (`test_schema_boundary_…` shows the court doing exactly that). Not producible by the
  measured provider document (`tools/gen_verify_fixture.py:594-601`; Go marshals a map, so no
  duplicate keys). Reason it is unproven: no way to make the provider emit that schema from a test.
- **U-2 (encoder assumption).** The needle argument also assumes the gateway's JSON encoder escapes
  `"` and `\` inside strings. That is true of Go's `encoding/json` (`docs/TEE-LANE-BLOCKER.md:118-122`)
  and of every measured bundle, but it is an off-chain property this tree cannot test; a
  hand-concatenated response would void it.
- **U-3 (stranded escrow when `onFraud` fails).** `_forfeit` swallows the table's `onFraud` failure
  (`:445-446`), which is right for the slash; the consequence is cross-contract: `canFinalize` is
  false forever after a slash (`:223`), `PromptVault.release` therefore refuses, `confiscate` needs
  the (reverting) table, and `PromptVault.escape` requires `!settled` (`PromptVault.sol:287`). A
  slashed table whose `onFraud` reverts can leave payer entry fees permanently stranded. Not
  reproduced here: it needs the real vault, which is outside the court surface; report it to the
  vault lane.
- **U-4 (one bond per table).** A second proven fraud after the first is free (`slashed` gate,
  `:309`); the escrow was already confiscated by the first, so the value at risk is zero unless
  `onFraud` failed. Design, D-13.
- **R-05 (fabricated chains)** is still open and unchanged by this commit; it is not re-reported.

## Specification drift noticed while reading (not a contract finding)

`docs/BUILD-SPEC.md` still describes the pre-D1-2 evidence (`:293`, no `index`), the pre-F-2 bond
owner (`:262`, `:285`, `:521`: `bondOwner`/`NotOwner` — neither exists in this tree), and an
eight-word leaf digest including hand/turn/seat (`:313`) that `_signedDigest` (`:408-414`) and
`_apply` contradict. The code and its header comment are self-consistent; the spec is what is stale.
`withdrawBond` pays the table's `OPERATOR()` (`:255`), not a recorded depositor.

## Files

- `test/attack/aud3/Aud3Court.t.sol` — 16 tests: 15 pass, 1 fails (AUD3-F1).
- This report.
- No other path touched; `git status --short` shows only the pre-existing untracked `.venv`,
  `lib/lib` and the new `test/` tree.
