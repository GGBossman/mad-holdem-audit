# pp-verify gap map — AUD-5 findings at `962b65c`

Baseline: **HEAD `962b65c`**, as named in the brief. Everything below was measured against
`git show 962b65c:pp-verify` (2,361 lines), executed as a standalone file, plus the fixture
generator's own builders (`tools/gen_verify_fixture.py`), which produce an internally consistent
record: bodies re-hashed, signatures re-made with the fixture signer, leaves and per-hand chains
rebuilt. A mutation that verifies is therefore not a broken fixture — it is the verifier accepting
a self-consistent lie.

The register (`audit/OPEN-FINDINGS.md`) says "current as of 2026-12-13, against `2265f8a`" and
"measured at `5ffef79`". Both are behind this baseline: `962b65c` includes `dad584b` (the ADR-0017
removals), which changed `pp-verify`'s SEED path and live seat reads. Re-measuring was necessary;
this document is that measurement.

Status values: **REAL** (the gap is present at `962b65c`), **REAL (partly moot)** (part of the
finding no longer exists), **FIXED**, **MOOT** (nothing left to fix).

## The map

| ID | Sev | Status | Evidence at `962b65c` | What a stranger loses if it is not fixed | Fixable without changing the anchored format? |
|---|---|---|---|---|---|
| **F1** | Medium | **REAL** | `pp-verify:1288-1309`: every message's content is joined and the card check is `spoken_card(card) not in joined` (a presence test). Nothing requires `len(messages) == 2` or `messages[0].role == "system"`; `:1294-1300` only disables the cards-line bound when a second `system` entry exists. `parse_cards_line` (`:622-652`) reads `msgs[0]` whatever its role. | Cannot prove a seat was shown another seat's cards — the F2 dispute class. A record whose state prose names seat+1's hand still returns VERIFIED (reproduced below). | **Yes.** Verifier-only: adopt the shape canon-v5 already fixes (`docs/canon-v5.txt:35-36`), fail on anything else, and compare per message instead of over the join. No anchored byte changes. |
| **F2** | High | **FIXED** | `parse_cards_line:622-652` bounds the read to `system_only` and requires the line to end that string; `:1294-1300` passes `msgs[0]`; court equivalent `contracts/ReceiptVerifier.sol:588-620` (`hits != 1` at `:619`). Fixed at `cf8e173`. | Nothing left **for this finding**; the remaining hole is F1 (a second `system` entry turns the bound off at `:1297-1300`). | n/a |
| **F3** | Medium | **REAL** | `pp-verify:1226-1232`: the only tie between the attested messages and `public_state` is the substring `f"The pot is {pot:,}."`. The state block (`prompt_template.render_state`, `prompt_template.py:133-192`) is never parsed and no other number is compared. Reproduced: "It costs 9,999 to call" against `public_state.to_call = 20` → VERIFIED. | Cannot prove the model acted on the table the bundle publishes. A wrong price, stack, contribution or raise count in the hashed words is unprovable, so "the move came from the prompt seeing this state" is false for that turn and nobody can show it. | **Yes.** Re-render from `public_state` inside the verifier (the same rule, not the same code — ADR-0002) and compare bytes, or parse the block as the WIP patch does. The anchored request does not change. |
| **F4** | Medium | **REAL** | `:905-907` makes `tee_signer` optional; `:1789-1792` turns its absence into `SKIPPED`; `:1023-1029` counts a skip as not-failed; `:2352-2357` exits 0. Reproduced: fixture minus `chain.tee_signer` → exit 0, `VERIFIED`, `SIGNER SKIPPED`. | A record can drop the enclave signer and still be pronounced verified. The signature is the only tie to 0G's TEE (ADR-0013); making it optional in the artifact a stranger is handed makes the trust root optional. | **Yes.** Fixture-mode requirement, or fail when any receipt carries a `sig` and no signer does. That is record schema, not the anchored request/response/leaf format. |
| **F5** | Medium | **REAL** (worse than stated) | Fixture path: `:900-904` reads `"hand_count"`; the documented fixture format (`:83-120`) does not list it. Live path: `read_chain` emits `"_hand_count"` (`:2183`) while `normalise` looks for `"hand_count"`, so live mode never sets it. `_check_chain` only runs the set comparison when the value is truthy (`:1432-1433`). Reproduced: delete hand 3 and set `hand_count: 2` → VERIFIED; delete it and omit the count → VERIFIED; keep `3` → CHAIN fails. | A hand can be deleted from the published record and the table verifies. The stranger cannot even enumerate that the hand existed, let alone prove its moves; the bond escapes on the omitted hand. In live mode the chain's `handCount()` is read and then ignored by the check it was written for. | **Yes.** One key name plus a required field; verifier and fixture only. |
| **F6** | (not stated) | **FIXED** | `clean_prompt` (`pp-verify:602-619`) normalises NFC, CRLF→LF, collapses whitespace and drops blank lines; `:1326-1334` compares that form to the attested messages while the digest and `prompt_len` stay on the raw committed bytes (`:1280-1287`). Fixed at `2265f8a`; pinned by `tests/test_pp_verify_prompt_clean.py`. | Nothing left on this finding. Before the fix, an honest prompt containing a double space or a CRLF produced a false FRAUD (`F-STRATEGY`) while the strategy was in fact played. | n/a |
| **F7** | Low | **REAL (partly moot)** | `:1208` ticks the check before any comparison; `:1213-1214` compute `expected_root` / `expected_nonce`, `:1217-1220` store them in `meta`, and nothing compares them; `:1229-1230` compares only the pot string and only when `pot` is an `int`; `:1357-1358` then reports "N published view(s) match the pot". Reproduced: `pot = "30"` → VIEW_ROOT **PASS** ("12 published view(s) match the pot"), while STATE fails on the same view. | A published report claims twelve views matched the pot when zero comparisons ran — the D-20 violation the register's standing rules forbid. A stranger citing the report cites a measurement that did not happen. The computed `view_root`/`turn_nonce` values are decoration. | **Partly.** The D-20 half is verifier-only (fail on non-int pot, count comparisons, fix the note). "Compare an anchored root" is **moot**: canon-v3 removed the header and the root is not in any anchored body (`docs/canon-v5.txt:64-70`); reintroducing one would change the request bytes. |
| **F8** | Low | **REAL (secret clause moot)** | `CANON_ID` is still `"mad-holdem/canon/v4"` and unused (`:146`); `canon_version` is read (`:891`, live `:2091`) and never compared to `keccak256(docs/canon-*.txt)`; `hand["button"]` is checked only against `public_state.button` (`:1108-1112`), not derived from the seed; `table`/`verifier`/`chainId` are echoed. Seed provenance is recomputed only when `seal_block_hash` and `seed_salt` are present (`:1050-1058`), and `read_chain` never fetches either (`:2087-2092`) although `SEED_SALT` is a public immutable (`contracts/PromptTable.sol:132`) and the `Sealed` log carries the block number. | Cannot tell which canon version the table committed to, which table the record describes, or which seat held the button. The verifier may be applying v5 rules to a v4 body (or the reverse) and call it honest. | **Partly.** `canon_version`, seed provenance and the button are verifier/live-read fixes; `table`/`verifier`/`chainId` cannot be recomputed from the record and need an external deploy record — still no change to the anchored bytes. |
| **F9** | Low | **REAL** | `docs/canon-v5.txt:31` says the `CARDS Ah 5c` line is "Sixteen characters"; it is **11** (`len("CARDS Ah 5c") == 11`). The same manifest at `:76` says `hole_cards` and the cards line "must agree, and pp-verify checks that they do"; `pp-verify:1319-1323` explicitly does not cross-check a published `hole_cards`. | The file a stranger hashes as the canon identity states a false byte length and a check that does not exist; an implementer who trusts it writes a parser for the wrong width. | **No.** The manifest's bytes *are* `canonicalizer_version`, and that hash is anchored as `CANON_VERSION`. Editing the file moves the identity: it must be a v6, as the register says. |
| **F10** | Low | **REAL** | The pin (`tests/test_cards_spelling.py`) covers `cards.py`, `pp-verify`, the fixture generator and the Solidity court. It does not touch `prompt_template._card` (`prompt_template.py:92-110`), a fifth spelling. It has no double-marker case: `pp-verify:636` uses `rfind`, so `"CARDS 2c 3d\nCARDS Ah 5c"` parses to `(50, 12)` (reproduced), while the court requires exactly one marker (`ReceiptVerifier.sol:619`). | A body the court calls unadjudicable is reported VERIFIED by the tool that is supposed to predict the court. A spelling drift in the renderer's words is caught by no test, so it surfaces as a false fraud on an honest operator. | **Yes.** Tests, plus making pp-verify's marker rule equal the court's (`hits == 1` and ends the string). No format change. |
| **F11** | Low | **REAL** (broader than stated) | Docstring `:37-40` still describes a "142-byte MH1 header" and "exactly the thirteen keys"; `:27-31` says SEED checks six revealed secrets (removed in `dad584b`); the fixture format documents `secret_commit`/`secret` (`:100-104`) and `body_hex` as a header followed by the canonical JSON (`:113`), though v3+ requests are the bare JSON (`:507-515`). `parse_header` (`:438-465`) and `HEADER_LEN` (`:147`) have no callers. | A stranger implementing from the docstring implements v2 and cannot verify a v5 record. In a verifier, wrong documentation is how the next audit misses a gap: the docstring is the review surface. | **Yes.** Comments and dead code only. |

## Notes on the three rows that needed a second look

**F5 is not just an optional field — the guard is unreachable in both modes.** In fixture mode the
count is optional and the shipped generator writes it; in live mode `read_chain` writes
`_hand_count` and `normalise` reads `hand_count`, so the D.19 guard (`:1431-1442`) never runs on a
chain read. The guard exists, is covered by the two F5 tests in the worktree (both fail against
HEAD), and is dead on both paths.

**F7's PASS is real even though the overall verdict can still be FRAUD.** With `pot` as a string,
`STATE` catches the published view (it compares `public_state.pot` to the replay) and the verdict is
FRAUD. But `VIEW_ROOT` alone reports PASS with `checked = 12` and the sentence "12 published
view(s) match the pot". A reader of `--json` sees a passing check that compared nothing.

**F8's first clause is the only part ADR-0017 moots.** "Secrets absent from live reads" no longer
matters: `dad584b` deleted the commit-reveal ceremony, and the seed is now
`keccak256(blockhash(seal-1), SEED_SALT)`. The seal block hash and salt are still absent from live
reads, so the recomputation still cannot run against a chain. No AUD-5 finding concerns
`secret_commit` or show-a-card, so none of F1–F11 is moot by those removals; what the removals did
strand is documentation (F11) and the fixture format's `secret_commit`/`secret` fields; the
format's `body_hex` is also described as a header followed by the canonical JSON (`:113`), but v3+
requests are the bare JSON (`:507-515`).

Separately, ADR-0017's own text still says "**`showCard` stays**" and "commit-reveal … stays"
(`docs/adr/0017-minimal-enforcement.md`, "Not removed by this rule"), while `dad584b` deleted both
and did not amend the ADR — a doc/code contradiction on the baseline, not an AUD-5 item.

## Reproductions (all against the `962b65c` blob)

Method: `tools/gen_verify_fixture.build_game()` builds a clean, signed, chained record (baseline
VERIFIED, exit 0). Each mutation rewrites one body, then `gen_verify_fixture.recompute(...)`
re-hashes, re-signs, and rebuilds the leaf and per-hand chain. `pp-verify --fixture <mutant>
--json` was run on the HEAD blob extracted with `git show 962b65c:pp-verify`.

| # | Mutation | Observed |
|---|---|---|
| F1 | In one turn's user message, replace `Your hole cards: Queen of clubs, King of spades.` (the dealt cards) with seat+1's `Nine of diamonds, Jack of hearts.`; append the true card names to that seat's committed strategy (registered, so `prompt_hash`/`prompt_len` agree), leaving the system `CARDS Qc Ks` line intact. | `VERDICT: VERIFIED`, exit 0. The model read a foreign pair as its own; the substring test was satisfied by the player's own strategy text. |
| F3 | In one attested user message, `It costs 20 to call` → `It costs 9,999 to call`; `public_state.to_call` unchanged at 20. | `VERDICT: VERIFIED`, exit 0. |
| F4 | Delete `chain.tee_signer` from the clean record. | `VERDICT: VERIFIED`, exit 0, `SIGNER SKIPPED`. |
| F5 | Delete hand 3 (and its `recorded` entries); `hand_count: 2`. | `VERDICT: VERIFIED`, exit 0. Same with `hand_count` removed. With `hand_count: 3` left in place, `CHAIN` fails with "the table played 3 hand(s) but the record has no entry for [3]". |
| F7 | `public_state.pot = "30"` (string) in one receipt. | `VIEW_ROOT: PASS`, detail "12 published view(s) match the pot…", `checked = 12`; `STATE: FAIL` on the same view; overall FRAUD. |
| F10 | `parse_cards_line("CARDS 2c 3d\nCARDS Ah 5c", …, system_only=<same>)`. | Returns `(50, 12)`; the court's rule (`hits != 1`) returns `ok = false` for the same string. |

## The AUD-5 regression tests exist only in the working tree, and 10 of 11 fail against HEAD

`tests/test_gp06_verify.py::TestAud5Detection` encodes the intended fixes, but it is **not in
`962b65c`** — the class is part of the uncommitted WIP that was in the tree during this analysis.
Pointed at the HEAD blob (by overriding the module's `PP` path, no file edits), it is **10 failed,
1 passed**:

- fails: all three F1 cases (`test_f1_messages_must_be_exactly_system_then_user`,
  `test_f1_a_strategy_in_the_system_message_does_not_count`,
  `test_f1_a_second_cards_marker_in_the_system_message_fails`), all three F3 cases
  (`…a_wrong_price…`, `…a_wrong_stack…`, `…an_invented_raise_count…`), both F5 cases
  (`…a_deleted_hand_with_an_edited_count…`, `…an_absent_hand_count…`) and both F7 cases
  (`…a_non_integer_pot…`, `…an_anchored_view_root_that_disagrees…`);
- passes: `test_f7_a_matching_anchored_view_root_is_compared_and_passes` — the polarity control,
  which cannot fail because nothing is compared.

So the tests are a specification of the fix, not evidence that HEAD is green. Nothing in the
committed tree asserts any of these behaviours.

## The 0G response document a fixture must reproduce

This is the AUD3-F1 residual: the court-conformance corpus is `MockModel._fmt`'s rendering
(`tests/test_court_conformance.py:1-19` says so itself), so any key-order, key-set or escape
difference in real provider bytes is invisible to the pin.

### What is actually hashed

On the 0G lane the anchored `respHash` is **not** the provider's raw HTTP body. `ZeroGModel.respond`
(`runner.py:382-398`) parses the JSON, drops `x_0g_trace`, and re-serialises:

```python
clean = {k: v for k, v in body.items() if k != "x_0g_trace"}
return json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
```

so the document is the adapter's canonical rendering of the provider's JSON. `pp-verify` hashes the
stored bytes directly (`pp-verify:1243`). The signed text is
`"<reqHash hex>:<respHash hex>"`, lowercase, no `0x` (`docs/TEEML-VERIFICATION.md:12-16`;
`pp-verify:710-723`).

A real capture now present in the tree (`tests/fixtures/0g_document.json`, untracked at the time of
writing, captured 2026-12-13T16:17:21Z from `glm-5.3-flash`) has `response_raw` **byte-identical**
to `response_canonical`: for that listing the broker already returns the sorted-compact form, and
the adapter's re-render was a no-op. That is one sample, not a rule.

### Shape (real bytes, 2,339 bytes for this turn)

One line, no whitespace, no trailing newline. Key order is Unicode code-point ascending, which for
ASCII is byte order:

```
{"choices":[{"finish_reason":"stop","index":0,"logprobs":null,"matched_stop":154827,
 "message":{"content":"MOVE|4|2\nTop set on a dry board, …","reasoning_content":"…","role":"assistant"}}],
 "created":1797178640,"id":"chatcmpl-598c3774-…","metadata":{"weight_version":"default",
 "weight_versions":[{"end":480,"start":0,"version":"default"}]},"model":"glm-5.3-flash",
 "object":"chat.completion","usage":{"completion_tokens":480,
 "completion_tokens_details":{"reasoning_tokens":450},"prompt_tokens":771,
 "prompt_tokens_details":null,"reasoning_tokens":450,"total_tokens":1251}}
```

(Line breaks above are for reading only.)

- Top level, in order: `choices`, `created`, `id`, `metadata`, `model`, `object`, `usage`.
- `choices[0]`: `finish_reason`, `index`, `logprobs`, `matched_stop`, `message`.
- `message`: `content`, `reasoning_content`, `role`.
- `usage`: `completion_tokens`, `completion_tokens_details`, `prompt_tokens`,
  `prompt_tokens_details`, `reasoning_tokens`, `total_tokens`; nested
  `completion_tokens_details.reasoning_tokens`.
- Value types seen: `logprobs` and `prompt_tokens_details` are `null`; `matched_stop`, `created`,
  `index` and every token count are bare integers; `metadata.weight_versions` is an array of
  `{end, start, version}` objects.

### Content path

`choices[0].message.content` — `pp-verify:544-553` and `canon.py:995-1004` read exactly that path.
The value is a JSON string whose first nine bytes are `MOVE|k|s\n`; everything after byte 9 is the
model's freeform note and is inside the hash. In this capture `content` starts `MOVE|4|2\n`.

Byte view: the court finds the value by scanning for the 11-byte needle `"content":"`
(`contracts/ReceiptVerifier.sol:691-720`). In the real document the needle occurs **once**, and the
envelope's LF is the two bytes `\n` (backslash, `n`), never a literal `0x0a`.

### Escape rules

Canonicaliser statement (`canon.py:30-37`), measured against the broker: keys sorted by UTF-8 byte
value; `,` and `:` only, nothing between tokens; UTF-8; `"` → `\"`, `\` → `\\`, newline / CR / tab as
`\n` / `\r` / `\t`, every other U+0000–U+001F as `\u00xx` with **lowercase** hex, and no other
escape — `é` and the em dash in this capture stay literal UTF-8. Lone surrogates are rejected.

Consequences for a fixture:

- the newline that ends the MOVE line is `5c 6e` inside the string, so the whole document contains
  no literal `0x0a` (the conformance test asserts this for the mock: `tests/test_court_conformance.py:62-70`);
- a note containing `"` or `\` exercises the escape path; a note with `—` exercises
  `ensure_ascii=False` (this capture does);
- **untested by any committed fixture:** Python's `json.dumps` emits `\b` and `\f` for backspace and
  form feed where Go's `encoding/json` emits `\u0008` / `\u000c`, and Go HTML-escapes `<`, `>`, `&`
  by default where Python does not. `canon.py:36` claims byte-for-byte agreement "once
  `ensure_ascii=False`"; that claim is true for the measured alphabet and false for those five
  characters. The mock lane never emits them, so the pin cannot see the difference. A capture whose
  note contains one of them is the test that settles it.

### Byte-level facts a fixture must reproduce

1. **The exact bytes.** `sha256(document) == resp_hash` (`pp-verify:1243`); for the capture,
   2,339 bytes and `4251b117…`. A fixture that re-renders the same JSON differently is a different
   turn.
2. **One line, no trailing newline, no `x_0g_trace`.**
3. **The full key set**, not a convenient subset. The mock document (`runner.py:262-277`;
   `tools/gen_verify_fixture.py:584-603`) is missing five keys the real one carries:
   `metadata`, `choices[0].matched_stop`, `choices[0].message.reasoning_content`,
   `usage.prompt_tokens_details`, `usage.reasoning_tokens`. A fixture built from the mock cannot
   collide with a real `respHash`, and no conformance test built on it says anything about real
   bytes.
4. **Real identity fields**: `id` (`chatcmpl-…`), `created` (Unix seconds), `model` (the requested
   listing, e.g. `glm-5.3-flash`), real `usage` counts. The mock's `"id":"mock"`,
   `"model":"mock/policy-v1"`, `"created":0`, all-zero usage are placeholders, not a shape.
5. **The whole content string**, including the freeform note — the note is hashed even though the
   verifier reads only its first nine bytes.
6. **The envelope**: exactly 9 bytes `MOVE|k|s\n`, `k` one lowercase hex digit 0–4, `s` in `0,1,2,3,F`,
   fold/check/call carrying `F` (`pp-verify:537-576`).
7. **The signature chain**: `keccak256(sig)` is the leaf's `sigHash` word; the EIP-191 recovery of
   the 129-byte text is `TEE_SIGNER` (`pp-verify:1787-1836`). A fixture that stores `response_hex`
   must also store the `sig` and the anchored `sig_hash` for that turn, or CHAIN/SIGNER fail closed.

### Parser tolerance is not fixture licence

`pp-verify` parses the document as JSON and reads the path, so it tolerates any key order and any
JSON-legal escaping. The court does **not**: it needs the unescaped needle `"content":"` (a space
after the colon is unreadable to it) and it accepts the terminator as either a literal LF or the
two-byte escape. Both accept the current document (`parse_move_prefix` → `(4, 2)`,
`canon.parse_response` → `(4, 2)`), but a fixture that only proves "pp-verify can read it" proves
nothing about the court's byte scan. The conformance corpus must be byte-shaped like the provider,
not merely parseable.

For F4 specifically the parser obligation is tiny: read `choices[0].message.content` and check the
first nine bytes (`pp-verify:1248-1269`). Every other byte in the document matters only because
`respHash` covers it — so the fixture's job is to reproduce the whole document, not the move.

### Provenance of the capture used above

`tests/fixtures/0g_document.json` appeared in the working tree during this analysis and is **not
committed at `962b65c`**; the tool that writes it (`tools/capture_0g_document.py`) landed later, in
`2b06be7`. Its own label says `envelope_version: "envelope-v1"` while the tree's renderer stamps
`"envelope/2"` (`prompt_template.py:36`), so treat the request side of that file as
provenance-uncertain; the response side is internally consistent (its hashes cover its bytes, its
signature covers its hashes) and carries provider-shaped fields (`chatcmpl-…` id, `matched_stop`,
`reasoning_content`, `metadata.weight_versions`). It is sufficient to measure the shape above and
sufficient to show the mock differs; it should be committed with its capture command and provider
evidence, or replaced by a fresh capture, before it is cited as the pin.

## Appendix — what changed in the working tree while this was written

The tree advanced to `2b06be7` and then carried uncommitted edits (`pp-verify` grew from 2,361 to
2,703+ lines; `tests/test_gp06_verify.py`, `tests/test_0g_document_binding.py`,
`tools/capture_0g_document.py`, `docs/BUILD-SPEC.md`, `audit/OPEN-FINDINGS.md` all modified). The
in-flight verifier patch adds `message_regions` (F1), `parse_state_block`/`compare_state_block`
(F3) and optional `view_root`/`turn_nonce` comparison (F7); at the time of writing it did not touch
F4, F5, F8, F9, F10 or F11. None of that is in `962b65c`, so no row above credits it. If it lands,
re-run the six reproductions in the table above; F1, F3 and F7 are the rows whose verdicts will
change.
