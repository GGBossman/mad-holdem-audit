# Build decisions

Decisions taken while moving Mad Holdem from the audited tree to a deployable testnet build.
Format: what was chosen, what else was viable, which goal it serves, and what it costs to undo.

---

## 2026-12-13 — D.18 is a check, not a comment

Chosen: a twelfth check, `MODEL`, hashing `body.model` to `keccak256(utf8(model))` and
`body.params` to `keccak256(canonical_json(params))`, compared against the anchored
`MODEL_ID` / `PARAMS_HASH`, with one planted lie per commitment. | Alternatives: leaving the
`HEADER` check's "model is a non-empty string" assertion, or folding it into `HEADER`. |
Why: the leaf commits to `MODEL_ID` and `PARAMS_HASH` but **nothing commits to the two body
fields they name** — so an operator can serve a cheaper model and publish a body claiming the
committed one, and the leaf, the hash pair, the root and the signature all still agree. That is
exactly the substitution the TEE receipt is sold as preventing, so the check is the product
claim, not a nicety. A separate code (rather than more `HEADER` findings) is deliberate: a
reader must be able to tell "this body is malformed" from "this body is a lie about the model".
Reversible: yes | Cost if wrong: one check removed, one fixture planter removed, spec item D.18
reopened — an hour, and a documented gap in the verifier.

---

## 2026-12-13 — Phase 2 services run on this box

Chosen: runner, indexer, Postgres and prover on the existing host, alongside the miner and
crons. | Alternatives: node2 (provisioned, SSH reachable), a paid VPS at ~$20–40/mo. |
Why: fastest to stand up and easiest to watch during the 20-concurrent-table test, which is a
load test of the *services*, not of the host. No new spend. | Reversible: yes — it is a compose
file and a directory, not a provisioned image. | Cost if wrong: the miner and the runner compete
for the same CPU during the load test, so a 20-table result may under-report headroom. If that
happens the fix is to re-run the same test on node2 and quote the second number, not to
re-engineer anything.

**Known risk accepted with it:** this box also runs the cron fleet. A runaway service can starve
the 06:30 pipeline or the position watchdog. Mitigation is `systemd` memory and CPU caps per
unit, plus the watchdog's own drift detection — not a separate host.

---

## 2026-12-13 — the testnet run uses the current 0G API key

Chosen: deploy and play on the real 0G TeeML path with the existing key, swapping in a different
key later if quota becomes a constraint. | Alternatives: a dedicated key for this work, a mock
receipt (rejected — Phase 3 requires a genuine one), or deferring the testnet run. |
Why: the Phase 3 exit criterion says "testnet deployment on the real 0G TeeML path", and a mock
does not satisfy it. The existing key is known-good against the listing that already reproduces
both hashes. | Reversible: yes — the key is configuration, not a deployment. | Cost if wrong:
quota exhaustion mid-run stalls the testnet table; the recovery is to pause and `escape` (which
refunds), then swap the key and re-run.

**Bounded by:** no mainnet, no real money, and any spend is the inference cost of a few testnet
tables. If the key's quota state is not free, stop and report before spending — do not absorb an
unexpected bill.

---

## 2026-12-13 — GP-09 is the read API, not a UI

Chosen: build the spectator read surface as `GET /state/:table` plus `SSE`, satisfing GP-09,
with no HTML. | Alternatives: leaving GP-09 to-build, or building a spectator page. |
Why: the brief excludes the frontend; the read API is server-side and is a prerequisite for the
prover and for any later frontend, so it belongs to Phase 2 regardless. It also keeps the gate
honest — a green gate with a to-build path is a claim nobody has tested. |
Reversible: no (the API is additive and the schema outlives the decision) | Cost if wrong: an
API nobody consumes yet, and a redundant implementation if a later frontend wants a different
shape. The schema follows the events, so a different shape is a new view, not a rewrite.

**The rule it preserves:** no unrevealed card is ever served. Settings hide cards until the hand
ends — that is how the API is built, not a filter applied afterwards.

---

## 2026-12-13 — testnet chain is Base Sepolia

Chosen: Base Sepolia. | Alternatives: 0G's own chain, if the TeeML listing is native there. |
Why: the e2e already forks Base Sepolia, so the deploy script, the fork and the testnet share one
config, and a discrepancy between "what the e2e proved" and "what was deployed" cannot hide in
chain-specific behaviour. | Reversible: no for a given table, trivially yes for the next one. |
Cost if wrong: re-deploy on another chain and re-point the registry — a config change plus one
testnet run, since nothing but the address registry is chain-bound.

---

## 2026-12-13 — C-01: F4 reads the document, the evidence format does not change

Chosen: `ReceiptVerifier._parseMove` accepts both body shapes an honest turn can produce — the bare
`MOVE|k|s\n` prefix at byte 0, and the MOVE line inside the provider's response document — and finds
the latter by scanning the hashed bytes for the 11-byte structural needle `"content":"`. The slash
evidence stays `abi.encode(leaves, index, body, sig)`. | Alternatives: (i) the handoff's lean, have
the evidence carry the content offset; (ii) parse the whole document as JSON on chain; (iii) keep
`BadBody` and accept that a canon-v4 F4 is unpunishable. | Why: an offset in the evidence is a claim
the accuser makes about the accused's bytes, and a wrong offset is indistinguishable from a
malformed one — the prover would have to hunt for a number that makes the court agree, and a guilty
operator's defence becomes "he named the wrong offset". Scanning needs no new evidence field, so
every existing proof still verifies and the format does not move again. JSON parsing on chain is a
parser to attack for no gain: `respHash` already covers the whole document, so no byte is taken on
trust either way. | Reversible: yes — it is one function, and the bare form keeps working. | Cost if
wrong: a document whose key spelling differs (whitespace after the colon, a `content` nested in a
different object) reads `BadBody` rather than slashing. That is the safe direction: the refusal is
visible to the prover and cannot pay an accuser. Canonical JSON forbids the whitespace, and the
provider re-marshals with Go's encoder, which emits none.

**Why the needle cannot be forged from the model's own prose.** A `"` inside a JSON string must be
escaped, so a model replying `content":"MOVE|0|F` produces `\"content\":\"MOVE|0|F` in the document
and the unescaped needle does not appear. Held as a regression test
(`test_F4_a_spoofed_content_key_inside_the_prose_cannot_slash`).

**The newline is Go-escaped on this lane.** Measured on a real bundle: the move's terminator is
`5c 6e` (`\` `n`), not `0a`, because the provider re-serialises the content. The court accepts both
spellings; a court that accepted only `0a` would have refused every live document — the same class of
bug as C-01 itself, one byte further in.

**Verified:** `test_F4_with_a_v4_response_document_slashes` and its four companions flip red→green
on this batch; 45-hand e2e at `--fraud-hand 7` executes the slash (tx `18cd7a3c…5e8`), forfeits
6,000,000,000,000,000 wei, credits the treasury 95%, refunds the payers, and pp-verify reports
exactly one finding, `VERDICT: FRAUD (MOVE)`. Gas 85,498,537 over 721 txs / 468 turns: +536k (+0.6%)
against the 84,962,667 baseline, which is the scan.

**F2 is NOT closed by this batch.** It is a separate mechanism (the cards are prose in `messages`,
so there is no machine-readable field for the court to compare) and it needs the owner's call
between a canon bump and a weaker on-chain check. Asked 2026-12-13, no answer yet; recorded in
`audit/OPEN-FINDINGS.md` as the remaining half of C-01.

---

## 2026-12-13 — C-01 F2: canon-v5 adds a cards line to the attested system message

Chosen (owner, "go with recommended"): envelope-v2 adds one line to the SYSTEM message —
`CARDS Ah 5c`, the seat's two hole cards in dealt order — and the court's F2 check reads it and
compares both tags positionally to `holeCards(hand, seat)`. `docs/canon-v5.txt` is the new
canonicaliser identity, so `CANON_VERSION` moves with it. |
Alternatives: (a) evidence names an offset to a card phrase — no canon bump, but the court sees
one card and a strategy containing card phrases can be the match; (b) retire F2 on chain —
pp-verify keeps the check, the bond stops punishing a view fraud. |
Why (c): it is the only option where the court compares rather than searches, and it is the same
move already made when action history entered `public_state`. A machine-readable fact in the
attested text is what makes the class adjudicable at all. |
Reversible: no (a committed table pins its `canonVersion`; the next table may use another). |
Cost if wrong: a canon bump, which is cheap here because everything re-renders from
`public_state` — one renderer, one fixture generator, one verifier, one contract scan.

**Why the SYSTEM message and not the user message.** Every byte a player authors — the strategy
— is in the user message. The system message is composed entirely by the dealer. In canonical
JSON `messages[0]` is the system entry, so the FIRST `"content":"` in the hashed request is
unconditionally system content and player text can only appear after it. The court therefore
reads the first occurrence and stops, with no prompt filter needed to protect it.

**A rule was built and withdrawn, and the reason matters.** The first design put the line in the
user message and refused strategies containing the marker or two card tags in a row. Measured
against ordinary poker prose it rejected "call 5c 7c in position" and "Fold 5c 8d preflop" —
the commonest way an author writes a hand. A filter that blocks honest players is worse than the
gap it closes, and this project has already been bitten by a ban that rejected "Open(ing) range".
The system message removes the need for any ban; the measurement is why the design changed.

**Measured, not assumed.** On a real bundle the line lands inside the system block
(`"content":"` at byte 30, `CARDS ` at 1259, the user message at 1290), the strategy contains no
`CARDS` substring, and the line survives re-serialisation because it is inside `messages`.

**Proof.** `testF2_*` in `tests/contracts/ReceiptVerifier.t.sol` — foreign cards slash, the dealt
cards do not, a swapped pair DOES (positional comparison), a v2 `MH1|` body is unadjudicable, a
body with no line is unadjudicable, and a forged line in the USER message is never read. Two of
those were passing for the wrong reason until fixed: `BadBody` fired at the hash check before the
parser ran, so the leaf is now re-anchored to the evidence body first
(`assertEq(reqHash, leaves[0])` states the precondition).
