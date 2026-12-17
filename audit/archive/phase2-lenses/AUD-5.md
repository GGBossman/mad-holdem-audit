# AUD-5 — chain↔off-chain parity (canon-v5, the cards line)

Worktree `p2aud5`, branch `audit/p2b-aud5`, pinned at `5ffef79`. Read-only on everything outside
`test/attack/aud5/` and this file. No RPC, no network, no keys: every claim below is reproduced from
the 45 real hand bundles and the run summary already on disk, or from a Foundry test on a local
chain.

## 0. What was run

| Artifact | What it proves | Result |
|---|---|---|
| `test/attack/aud5/real_data_scan.py` | 45 hands / 434 real bodies: where the cards line lives, whether it equals the seed's deal | 434/434 in the system message, last line; 433 match the deal; the 1 mismatch is the e2e's planted F2 at hand 7 turn 1 |
| `test/attack/aud5/probes.py` | 18 variants of a real hand: cards-line placement, omitted fields, one corrupted `public_state` field at a time | 3 accepted frauds, all 12 state fields fire (11 under STATE alone), 2 field omissions accepted |
| `test/attack/aud5/probes2.py` | body-vs-view binding, prompt whitespace, signature skip, hand deletion, remaining fields | 3 accepted frauds, 1 false positive, 1 skipped check |
| `test/attack/aud5/test_parity_probes.py` | the same, as a suite: **30 tests** | **22 pass** (controls), **8 `test_BUG_` fail** = the findings |
| `test/attack/aud5/Aud5CardsScan.t.sol` | the court's `_parseCardsLine` on the same bodies: **4 tests** | 2 controls pass, **2 `test_BUG_` fail** (`NoViolation` where a slash is owed) |

The fixture harness (`fixture_from_real.py`) builds a `--fixture` record from one real hand: bodies,
responses, signatures and `public_state` are the TEE's real bytes; the per-hand root is folded from
the leaves with the `PromptTable._apply` recipe (the bundles do not publish the root). The clean
hand verifies with all twelve checks engaged and 5/5 signatures recovering the table's
`TEE_SIGNER 0x7099…79C8`. Probes that rewrite a body cannot present a signature for the new bytes,
so they drop `tee_signer` and SIGNER skips — which models the real attack exactly: the operator
composes the request and the enclave signs whatever it is asked to sign.

**Is the cards line genuinely attested?** Yes. In all 434 real bodies it is inside
`messages[0].content` as the last line, so it is inside `reqHash`, inside the leaf, and inside the
hand root `PromptTable` stores at `chainOf[hand]` (`PromptTable.sol:837`); 433/434 name the seat's two dealt cards and the 434th is the run's planted
F2, which SILO catches. **Is it genuinely compared?** Only positionally against the *first* marker
anywhere in the system and user contents joined by newlines, and only for the seat's own two cards.
The prose form is checked too, but only as a presence test (`spoken_card(card) in joined`,
`pp-verify:1281-1284`), and the line is checked against the recomputed deal. They are not two
independent guards: a body can satisfy both while the sentence that states the cards is false (the
true card names appear elsewhere, F1), and a body can satisfy the line check with a line that is not
in the system message at all. There is no path where the line check passes having examined *zero*
lines — a body with no marker fails SILO — but there is a path where it examines the wrong line.
Four ways to defeat the comparison are reproduced below, and the court has the same defect in
Solidity.

## 1. Table A — value → anchored on chain? → checked by pp-verify?

Counts are from the real hand‑1 fixture (5 turns) unless marked; “0” means the check does not exist.

| Value | Anchored on chain? (where) | Checked by pp-verify? |
|---|---|---|
| seed | yes — `Sealed` event, `seed()` | used for the deck; **provenance not recomputed** (blockhash + 6 secrets + salt absent from live reads). 1 check: `seed != 0` |
| button0 | yes — `Sealed(seed, button)` | `button0 == seed % 6` (1) — and only if the record carries it |
| button per hand | yes — `HandStarted(hand, button, …)` | **not recomputed**. Live: read from the event. Fixture: claimed, and used as the replay's input (0) |
| board (5 cards) | yes — `HandEnded`, `boardOf` | recomputed from `(seed, hand)` — 45/45 real hands |
| hole cards per seat | yes — `holeCards(hand, seat)` (derived from seed) | recomputed from the deck — 434/434 bodies; 6/6 seats per hand |
| hand root | yes — `receiptChainOf(hand)` | bundle leaves folded; the recorded live run's only failed check was MOVE (`12 checks, 1 failed`), so the bundle reproduced every hand's root. 1 root in my fixture; 45 recomputable from the artifacts |
| reqHash / respHash per turn | yes — `Acted`, folded into the root | `sha256(bytes)` — 5/5 |
| leaf (9 words) | yes — inside the root | recomputed; 434/434 equal the runner's own leaf field |
| kind / size | yes — `Acted`, inside the leaf | response prefix vs recorded — 5/5 |
| seat | yes — leaf word | leaf + bundle seat vs recorded — 5/5 |
| turn | yes — leaf word, ordering | leaf + sort — 5/5 |
| sigHash / sig | yes — leaf word / `Acted` | `keccak(sig)` + EIP-191 recovery — 5/5, **skippable** if `tee_signer` is omitted (F4) |
| modelId | yes — immutable + leaf word | `keccak(utf8(model))` — 5/5 |
| paramsHash | yes — immutable + leaf word | `keccak(canonical_json(params))` — 5/5 |
| canonVersion | yes — immutable, `ErrProfileMismatch` at registration | **never read** (`normalise` stores it; no consumer). pp-verify's own `CANON_ID` still says v4 |
| promptHash | yes — `commitOf(seat)` | keccak/sha of the published prompt — 5/5 |
| promptLen | yes — `commitOf(seat)` | compared to `len(prompt)` — 5/5 (chars, not bytes; the e2e registers `len()`) |
| teeSigner | yes — immutable | **fixture: claimed** (0 checks on the address); live: read from `TEE_SIGNER()` |
| handCount | yes — `handCount()` | live: set equality; **fixture: claimed** (0) |
| chips at hand end | yes — `HandEnded` | read as the next hand's starting stacks; not recomputed from the pot |
| `public_state` fields | **no** — bundle fact beside the body | replayed from the recorded moves: 10 fields + 6 seats × 6 fields per view |
| `public_state.board` | no | DECK's prefix test + STATE |
| body's rendered state prose | yes — inside `reqHash` | **only the substring `"The pot is N."`** (VIEW_ROOT). `to_call`, stacks, contribs, raise count, street text: 0 |
| body's `messages` shape (2 entries, system first) | yes — inside `reqHash` | **0** (`MESSAGE_ROLES` defined, never used) |
| table / verifier / chainId | deployment addresses | parsed, **never used in a check** |
| tier / settledAt | table | display only |

## 2. Table B — recomputed by pp-verify vs taken on faith

**Recomputed** (a lie must break a hash, a signature, or the replay):
deck/board/hole cards (from seed); leaf; chain fold; reqHash/respHash; the move from the response;
model string and params object against the anchored commitments; every `public_state` field against
a replay of the recorded moves; the prompt digest against `commitOf`; the cards line against the
recomputed deal.

**Taken on faith from the published bundle** (each line is a hole in the claim, ranked by what it buys):

1. **The body's rendered state, except one number.** The model read `It costs 900 to call` while the
   chain's state says 20, and pp-verify says VERIFIED (F3). This is the largest hole: `public_state`
   is bound to the replay, but the *attested text* is not bound to `public_state`.
2. **`messages` shape and roles.** Nothing enforces canon-v5 rule 2 (two entries, system first), so
   the "first `content` is the system message" premise is an assumption, not a check (F1).
3. **Every cards statement after the first.** The line is found by `find` over the joined text
   (pp-verify) and by an unbounded scan (court); a later, contradicting statement is never read (F1, F2).
4. **Absence of other seats' cards.** SILO tests that the seat's cards appear; it never tests that
   nobody else's do (F1).
5. **Seed provenance** — blockhash + six revealed secrets + salt. Only echoed; `read_chain` fetches
   none of them (and the blockhash expires after 256 blocks).
6. **canon_version** — compared to nothing; the manifest hash on chain proves which canonicaliser
   was committed to, and the verifier never re-hashes the published manifest.
7. **tee_signer** (fixture mode) — omit it and F3 becomes SKIPPED with exit 0 (F4).
8. **hand_count** (fixture mode) — a claimed number; delete a hand and edit it (F5).
9. **button per hand** (fixture mode; never recomputed even in live mode).
10. **chips at hand end** (fixture mode) — the replay's starting stacks are whatever the record says.
11. **table / verifier / chainId** — labels. The verifier never checks that the referee names the
    table or that the bundle's table is the one read.
12. **tier / settledAt** — echoed for display.

## 3. The twelve checks: what they examined, and when they pass with nothing to check

| Check | Items on hand 1 | PASS-with-nothing condition | Reproduced? |
|---|---|---|---|
| SEED | 2 ticks, 0 provenance | omit `button0` → only `seed != 0` and “hand not duplicated”; exit 0 | yes (probe) |
| DECK | 1 board + 6 holes + 5 view prefixes | no zero path with a hand present; omit `hole_cards` and 6 comparisons vanish (format-legal) | count shown |
| HEADER | 5 bodies | tick happens before parsing, but an unparsable body FAILs — no PASS-on-zero | — |
| VIEW_ROOT | 5 ticks, **0 roots compared** | `public_state.pot` not an int → the only assertion (the pot substring) is skipped; PASS with 5 checked, 0 failures | yes (probe) |
| REQ_HASH | 5 sha256 | none | — |
| RESP_HASH | 5 sha256 | none | — |
| MOVE | 5 prefixes | no recorded action → FAIL | — |
| SILO | 5 ticks (5 prompts + 10 prose + 5 lines when `facts` present) | `facts is None` (bundle omits `prompt`) → cards and prompt checks skipped, tick stays, PASS with 5 checked | yes (probe; HEADER fails the record) |
| CHAIN | 1 root | no complete bundle → SKIP; a hand with no recorded turn → FAIL; completeness only when `hand_count` is carried | — |
| SIGNER | 5 recoveries | zero signed turns → FAIL; **no `tee_signer` → SKIP and VERIFIED** | yes (F4) |
| MODEL | 5×2 hashes | skip branch is unreachable (both commitments are required by `normalise`) | — |
| STATE | 5 replays | `facts is None` → no comparison, tick stays, PASS with 5 checked (HEADER fails) | yes (probe) |

D.20’s “no check may PASS on zero items” holds at the *verdict* level for HEADER/CHAIN/SIGNER, but
`Report.status` counts **ticks**, and three checks tick before they compare. The counts in the human
output are therefore upper bounds on work done, not evidence of work done. The one skip that changes
the verdict is SIGNER.

## 4. Findings, ranked

### F1 — HIGH — SILO is a presence/first-match test over system+user text, not a comparison against the system message (reproduced)

`pp-verify:610-624` (`parse_cards_line` searches the string it is given), `pp-verify:1211-1217` and
`1273-1298` (the system and user contents are joined with `"\n"` before the test), `pp-verify:152`
(`MESSAGE_ROLES` is defined and never used). canon-v5 §1 says the line is the last line of the
*system* message and §3 says the first `"content":"` is the system entry; neither property is
checked. Four bodies, each built from a real hand, all **VERIFIED**:

- `test_BUG_messages_shape_is_not_enforced` — the player's message is placed first with the true line
  appended; the system message (second) says “You hold King of hearts, King of diamonds.”
- `test_BUG_cards_line_outside_the_system_message_is_accepted` — no line in the system message; the
  true line is appended to the user message.
- `test_BUG_a_second_cards_line_is_ignored` — the true line stays, and a later line names another
  seat's cards. The model reads the later one; the verifier reads the first.
- `test_BUG_other_seats_cards_in_the_system_message_are_accepted` — the system message states seat
  3's real hole cards in prose. SILO passes: it never tests for the absence of other cards.

Violated invariant: “seeing only its own two cards” (BUILD-SPEC G-1) and canon-v5 rules 1-3. Value at
risk: the model can be shown another seat's hand and every hash, leaf, root, signature and state
check still agrees; pp-verify prints `SILO … 5 views carry only the seat's own cards` and VERIFIED.
Fix shape: parse the body structurally — exactly two messages, roles `system`/`user`, the line is
the last line of message 0, and no card tag/name outside that line and the board — then compare
`messages[0]`'s line to the recomputed deal.

### F2 — HIGH — the court reads the cards line from anywhere after the first content value, so the same frauds are unpunishable (reproduced)

`contracts/ReceiptVerifier.sol:479-494` (`_parseCardsLine` loops from `at` to `body.length`),
`578-590` (`_findContentValue` returns the first `"content":"`, with no role or message-boundary
check), `366-372` (`_checkView` compares only the first hit). Both `test_BUG_` cases in
`Aud5CardsScan.t.sol` revert `NoViolation()` — the court explicitly rules the view honest:

- `test_BUG_F2_cards_line_outside_the_system_message_is_unpunishable` — system prose names another
  seat's cards, no line there, the true line in the user message.
- `test_BUG_F2_second_contradicting_line_after_the_true_one_is_ignored` — the true line first, then
  `CARDS 9c 9d` at the end of the system message.

Controls that pass: an honest body is `NoViolation`; a wrong line in the system message slashes.
Violated invariant: canon-v5 §1 (“the LAST line of the system message”) and §3 (“scan over the first
content string and trust what it finds” — the scan is not bounded by that string). Value at risk: the
bond is decoration for the F2 class, which is the exact reason canon-v5 exists (canon-v5 lines 15-22).
Fix shape: bound the scan to the system string (stop at the first unescaped `"`), require the line to
end the string, and require `messages` shape (or at minimum that the found line is preceded only by
bytes of `messages[0].content`).

### F3 — HIGH — the attested state prose is not bound to the published view except the pot (reproduced)

`pp-verify:1192-1219` computes `psr`, `rnd`, `view_root` and `turn_nonce`, stores them at `1202`, and
**compares none of them to anything**; the only assertion in the block is
`f"The pot is {pot:,}." in text` at `1215`. The `view_roots` entry written at `1202` has no reader
(one occurrence in the file).

`test_BUG_a_lie_about_the_price_in_the_attested_body_is_accepted`: hand 1 turn 2 says “It costs 900
to call.” while the chain's state says 20; the published `public_state` is honest; VERIFIED. The model
that acted on that body did not see the public state, and nothing in pp-verify or the court notices
(the court has no class for a state lie at all). Violated invariant: the docstring's own question —
“did every recorded move come from … seeing only … the public state?” Value at risk: a wrong price,
stack, contribution or raise count fed to the model is unpunishable and undetected. Fix shape:
re-render the messages from `(prompt, public_state, seat, hole, turn)` per the envelope spec and
compare bytes (or at least every numeric sentence), which also subsumes F1.

### F4 — MEDIUM — omitting `tee_signer` turns F3 into a SKIP and the verdict into VERIFIED (reproduced; fixture mode only)

`pp-verify:1760-1763`, and `Report.status` treats SKIPPED as not-failed (`997-1003`). A record whose
every signature is from another key, with `tee_signer` removed, prints `SIGNER SKIPPED` and
`VERIFIED` (`test_BUG_signer_check_is_skipped_when_the_record_omits_tee_signer`; control with the
signer present fails SIGNER). Live mode reads `TEE_SIGNER()` from the table (`2063`), so this is a
`--fixture` hole. Value at risk: F3, the only check that ties a response to the enclave, can be
switched off by the publisher of the record. Fix: require `tee_signer` in fixture mode (InputError),
or fail rather than skip when signatures are present but the signer is not.

### F5 — MEDIUM — a deleted hand verifies because `hand_count` is a record field in fixture mode (reproduced)

`pp-verify:1403-1413` compares the hands present to `_hand_count`, which `read_chain` takes from
`handCount()` (live, sound) and `normalise` takes from the record (`874-878`). Deleting hand 2 of a
two-hand fixture and setting `hand_count` to 1 verifies
(`test_BUG_a_deleted_hand_verifies_when_hand_count_is_edited`); dropping the key entirely does too.
Value at risk: a bundle can omit the hand it cheated on. Fix: require `hand_count` in fixture mode
and state that the fixture is only as complete as the record, or publish the anchored count with the
bundles and bind it.

### F6 — MEDIUM — an honest render of a committed prompt with collapsed whitespace is reported FRAUD (reproduced)

`pp-verify:1301-1305` requires the **raw** committed prompt as a substring. The renderer normalises
it first (`prompt_template.py:210`, `_clean` at `81-89`: NFC, CRLF→LF, whitespace runs collapsed,
blank lines dropped). A committed prompt containing a double space is rendered cleaned, so
`prompt not in joined` fires “the strategy was registered but never played”
(`test_BUG_an_honest_prompt_with_a_double_space_is_reported_as_fraud`). The digest and length checks
still pass (they are over the raw prompt, which is right). Value at risk: an honest table is flagged
as fraud; the verifier's error is in the direction that destroys the product claim. Fix: compare the
cleaned prompt (spelled in the verifier per the spec), or hash the cleaned form at registration.

### F7 — LOW — VIEW_ROOT compares no root (reproduced)

The check named VIEW_ROOT computes the view root and the turn nonce and drops them. Its only
assertion is one pot substring, and when `public_state.pot` is not an integer the assertion is
skipped and VIEW_ROOT prints PASS after 5 “checks” with zero comparisons (probe: pot as a string →
`VIEW_ROOT PASS, checked 5, 0 failures`; STATE catches the value). On 434 real turns: 434 ticks, 0
root comparisons. Either compare the recomputed root to something anchored (it is not in the
canon-v4 body any more) or rename the check to what it does.

### F8 — LOW — the echoed values (reproduced by reading and by the probes)

The project's own list of “echoed, not recomputed” values includes `params_hash` and the
model-string→modelId hash; **those two are no longer echoed on this tree.** `_check_model`
(`pp-verify:1615-1622`) recomputes `keccak(utf8(model)) == MODEL_ID` and
`keccak(canonical_json(params)) == PARAMS_HASH` on every body (5/5 on the real hand, and the planted
model and params lies both fail — `test_a_wrong_model_is_caught`). The values that are still merely
echoed are:

- **seed provenance**: `pp-verify:1026-1049` recomputes only when `seal_block_hash` + `seed_salt` +
  six secrets are all present; `read_chain` (`2058-2063`) fetches none of them. `SEED_SALT` is a
  public immutable; the secrets exist only in `revealSecret` calldata; `blockhash(sealBlock-1)`
  expires after 256 blocks. A real check needs the record to carry all three (or the verifier to read
  the seal transaction) and would still only work within the blockhash window.
- **canon_version**: parsed at `865`, never used; `CANON_ID = "mad-holdem/canon/v4"` at `142`,
  never used, stale on a v5 tree. A real check is `keccak256(bytes(published manifest)) ==
  CANON_VERSION()` — the manifest is published, so this is cheap.
- **table/verifier/chainId**: parsed into the record at `pp-verify:857-859` and printed at `2169`,
  never used in a comparison; the referee's `TABLE` is never checked against the bundle's table.
- **per-hand button**: `PromptTable.sol:438-439` derives it as `first_active((button0 + hand - 1) % 6)`;
  pp-verify never recomputes that — live it comes
  from `HandStarted`, in a fixture it is whatever the record says and the replay follows it.
- **`params`**: the object is from the bundle, but its hash is compared to the anchored
  `PARAMS_HASH`, so it is bound — listed here only because the object itself is not anchored.

### F9 — LOW — the manifest states the wrong fixed width for the line (reproduced)

`docs/canon-v5.txt:31` says “Sixteen characters, ASCII, no other form”; `cards.py:103` repeats “The
line costs 16 characters”. `CARDS As 2c` is **11** bytes; the court's comment
(`ReceiptVerifier.sol:482`) says 11. A reimplementation that trusts the manifest's width would
misparse the line it is the identity for (and `canon_version` is the hash of that file, so the error
is committed). Fix: 11 in both documents; the canonicaliser identity changes, so it is a v6.

### F10 — LOW — the four-spellings pin covers less than its name (reproduced by reading)

`tests/test_cards_spelling.py` pins: `cards.text/spoken` (7 rows + 52 round-trip), `pp.card_tag/
spoken_card` (7 rows), `gen._tag`/`gen._cards_line` (7 rows + one pair), and the court by **grepping
source strings**, never by execution (`129-140`). Gaps:
- `prompt_template._card` — the **live renderer's** prose table (`prompt_template.py:104-110`) — is
  not pinned at all. It agrees with `cards.spoken` on 52/52 today; a drift would flag every honest
  turn and no test would catch it (F6 is that failure mode reached another way).
- `gen._cards_line` is called only by the fraud planter (`tools/gen_verify_fixture.py:808-809`);
  honest fixture bodies are rendered by `prompt_template` (`build_request`, `566-582`), so the
  “fourth independent spelling” pinned is not the one that writes honest bytes.
- Nothing pins the *semantics* that differ: `cards.parse_cards_line` requires the string to start
  with the marker; `pp.parse_cards_line` searches anywhere in a joined document; the court scans to
  the end of the body. F1/F2 live exactly in that difference.
The pin's own table also has no case where the marker appears twice, which is what F1/F2 exploit.

### F11 — LOW — the verifier's documentation describes a format it no longer verifies (reproduced by reading)

`pp-verify:37-41` still documents HEADER as “a 142-byte MH1 header” and “thirteen keys”; the code
checks a six-key wire body and no header (`1138-1187`). `docs/BUILD-SPEC.md:369-377` — the only
document pp-verify may implement from (`docs/BUILD-SPEC.md:10`, ADR-0002) — still normatively specifies
`MH1|SS|C0C1|PSR|RND\n` plus a thirteen-key JSON body, i.e. canon-v2. The canon-v5 manifest is not
BUILD-SPEC. A third party told to reimplement from the published spec cannot produce this verifier,
which weakens “a spectator trusts the published verifier” more than any single check.

## 5. Clean results, with counts

- **Leaf parity: 434/434.** `pp-verify.leaf_for` reproduces the runner's leaf field byte for byte on
  every real turn (9 words, `uint16 turn`, `uint8 seat/kind/size`, `sigHash` last). The chain fold
  (`chain_step`) matches `PromptTable._apply:728-741` by construction; the live e2e recorded in
  `audit/OPEN-FINDINGS.md` printed `12 checks, 1 failed` with the only failure MOVE, so the bundle
  reproduced every hand's anchored root — the on-chain half of this claim.
- **Deck parity: 45/45** hands' published boards equal `deck_for(seed, hand)[12:17]`; 433/434 bodies'
  cards lines equal `hole_for(deck, seat)`; the one that does not is the planted fraud. No duplicate
  cards in 45 hands.
- **STATE is a real check**: 11 of the 12 single-field corruptions fire STATE alone (`to_call`,
  `raise_count`, `bb`, `ante`, `level`, `street`, `street_contrib`, `chips`, `contrib`, `folded`,
  `can_raise`); `pot` fires VIEW_ROOT + STATE; `button` fires HEADER + STATE; a reversed anchored
  board fires DECK; a wrong seed fires SEED + DECK + SILO. **0 corruptions stayed VERIFIED.**
- **SIGNER/MODEL/REQ/RESP/MOVE** each fire on their own planted fault (5 tests), and the clean hand
  recovers `TEE_SIGNER` on 5/5 turns with `keccak(sig)` equal to the anchored word.
- **The e2e's own F2 plant** (hand 7 turn 1, seat 1 shown seat 2's cards) is caught by SILO on the
  real bytes — the check works in the shape it was designed for (one line, in the system message).
- **Blocked vacuity**: HEADER, REQ_HASH, RESP_HASH, MOVE and CHAIN fail closed on empty/unparsable
  input; SIGNER fails on zero signed turns; DECK always compares at least the board. The zero-item
  paths that remain are listed in §3 and are F4/F7 plus the count inflation.

## 6. Unproven / limits of this lens

- **Live CHAIN after `5ffef79`.** No RPC is allowed in this worktree. The 45-hand run's `pp-verify`
  exit (1, MOVE) is recorded in `audit/OPEN-FINDINGS.md`; I reproduced leaf parity for all 434 turns
  but not the root comparison against `receiptChainOf` (the bundles do not publish the root).
- **Zero timeout leaves in the artifacts** (434 entries, kinds 0-4). The timeout leaf
  (`(0,0,modelId,paramsHash,turn,seat,5,15,0)`) was checked by reading `PromptTable._apply:722-741`
  against `pp-verify:1357-1361`; there is no live artifact for it, and the pin has no cross-language
  vector for it.
- **Whether a provider accepts a body with `messages` reordered.** The probes prove pp-verify and the
  court accept it; I did not exercise a live 0G/provider lane (no network). The runner never checks
  the order either, so an operator that composes bodies directly can produce one.
- **The re-render fix (F3/F1)** is a new verifier implementation of the envelope. Its cost is not
  estimated here.
- **`promptLen` units.** The e2e registers `len(prompt)` (characters). A client registering
  `bytes(prompt).length` would make pp-verify's `len(prompt)` a false failure for any non-ASCII
  prompt; the unit is a convention in `e2e/run_e2e.py:425`, not in BUILD-SPEC. Not reproduced with a
  real registration.

## 7. What to fix, in order

1. **Bind the body to the view (F3, F1).** Re-render the messages from `(prompt, public_state, seat,
   hole, turn)` and compare the whole string to the attested body. Everything else in this report is
   a symptom of checking fragments of an attested document instead of reproducing it.
2. **Bound the court's scan (F2).** Stop at the end of `messages[0].content`; require the line to be
   its last line; refuse (BadBody) if the body is not the two-message shape.
3. **Fail closed on missing record fields (F4, F5).** `tee_signer` and `hand_count` are required in
   fixture mode; a signature present without a signer is a SIGNER failure, not a skip.
4. **Compare the cleaned prompt (F6).**
5. **Hash the manifest and compare to `CANON_VERSION()` (F8);** drop or rename VIEW_ROOT (F7); fix
   the 16→11 error with a v6 manifest (F9); pin `prompt_template._card` and the parser semantics
   (F10); bring BUILD-SPEC to canon-v5 or state that the manifest is the normative document (F11).
