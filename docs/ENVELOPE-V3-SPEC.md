# Envelope v3 — the facilitator prompt (spec + acceptance, 2026-12-14)

Owner: prompt engineering. Status: DRAFT until the A/B in `docs/ENVELOPE-V3-AB.md` passes.

## What the facilitator is for
The player's committed strategy is the only player input. Everything else the model reads is the
**facilitator**: the system message plus the dealer-composed parts of the user message. Its job is
to make one turn of one seat come back as a legal, parseable move, fast, while the player's
strategy decides WHICH legal move. The facilitator never makes a poker decision for the seat.

## What the measurement says (103 live calls, `docs/LIVE-LANE-MEASUREMENT.md`, envelope/2)
- 87.4% of calls yielded a move. 9 of 99 answers were EMPTY: the model spent all 1,500
  `max_tokens` on hidden reasoning (`finish_reason: length`). This is the dominant failure.
- Reasoning is 95.8% of output tokens. Median 392 reasoning tokens; p90 1,451.
- Reasoning tracks the STRATEGY, not the street alone. Median reasoning tokens by preset: Station
  257, Shark 266, Wildcard 296 ... Trapper 876, Bully 967, Iceman 1,050. Iceman and Bully (3 empties
  each) are the strategies that need numbers the view does not hand over: "under twenty big
  blinds", "limpers", "took the initiative". The model derives them by arithmetic in its reasoning.
- River costs most: median 731 reasoning tokens, 4 of 9 empties.
- Every non-empty answer parsed (90/90). The two-line format works. The problem is thinking time.

## Defects found in envelope/2 (verified against source)
- **D1 (High) — size codes are wrong.** The SYSTEM text says `1 = one half of the pot`,
  `2 = two thirds`, `3 = the full pot, or all in`. The contract (`PromptTable.sol:90-93`,
  BUILD-SPEC §4) is `0 third, 1 two_thirds, 2 pot, 3 all_in`. A model asking for "two thirds"
  sends 2 and gets a full pot. A model asking for "the full pot" sends 3 and goes all in.
  Live data: 3 bets of `MOVE|3|3` reasoned as "full pot" were all-in shoves. Every strategy that
  names a size is silently mis-executed. There is no half-pot size at all.
- **D2 — derived quantities the strategy needs are missing.** Effective stack in big blinds, the
  hero's stack in big blinds, players still in, players left to act, who made the last bet or
  raise. The contract holds them (`lastAggressor`, `currentBet`, `lastRaise`) or they are
  arithmetic on `public_state`. Every one the model must compute costs reasoning tokens.
- **D3 — the legal move set is described as rules, not listed.** The model re-derives legality
  every turn ("check only if nothing to call ..."). The runner already computes it (`_illegal`,
  `runner.py`), so the envelope can just list the legal codes for this turn.
- **D4 — the time instruction is weak and late.** "You have seconds, not minutes" sits at the end
  of the system message; the user message closes with "You have about 90 seconds", which tells a
  reasoning model it has 90 seconds to think.

## Hard constraints (do not break)
1. The CARDS line stays the LAST line of the SYSTEM message, exactly one marker (canon-v5,
   `ReceiptVerifier`, pp-verify `parse_cards_line`). The system message must stay dealer-composed.
2. pp-verify parses the state block between `\n\nTHE TABLE\n\n` and `\n\nYOUR MOVE\n` with
   anchored regexes (`pp-verify` ~line 1192+). Either keep every existing line byte-identical and
   ADD new lines that pp-verify ignores, or update pp-verify's parser in the same batch with a
   planter per new field. Additions must be derived from `public_state` (or from chain state the
   runner reads), never invented.
3. No `&`, `<`, `>` anywhere in the facilitator (`WIRE_UNSAFE_CHARACTERS`).
4. The wire body stays the six keys; `reasoning_effort` cannot be sent (it breaks the enclave
   hash). `max_tokens` is part of `PARAMS_HASH` and is a deploy parameter: changing it is a
   config change for the next table, not a code change, but it must be measured.
5. Response format stays `MOVE|k|s` + one line (BUILD-SPEC §4.3; the court parses it).
6. The facilitator must not tell a seat what to do. Listing LEGAL options is allowed. Recommending
   one is not.
7. ENVELOPE_VERSION moves to `envelope/3`. **This IS a canon change**: `docs/canon-v5.txt` rule 1
   states "The system message is otherwise byte-identical to envelope/1's SYSTEM constant", so any
   edit to SYSTEM (including the D1 size-code fix) contradicts the canon manifest whose bytes are
   `canonicalizer_version`. Ship it only as part of a canon v6, bundled with ENCODER-1 and AUD-5 F9
   (owner decision). The A/B below is a MEASUREMENT on the branch `envelope-v3` and changes no
   deployed table.

## Acceptance (the A/B decides; numbers from a live run, not a guess)
- A1: size codes in the envelope match the contract, held by a test that reads the contract
  constants (not a re-typed copy).
- A2: empty-answer rate at least halved against the envelope/2 baseline on the SAME states and
  strategies, with n large enough to show it (report the counts and an interval).
- A3: median and p90 reasoning tokens lower than baseline, reported per preset and per street.
- A4: parse rate stays 100% of non-empty answers, and the legal-move rate does not drop.
- A5: strategy fidelity is not worse. For the strategies with checkable rules (Station never
  raises except river two-pair-plus; Rock folds non-premium preflop; Iceman shoves or folds under
  20bb), the share of moves that obey the rule is not lower than baseline.
- A6: receipts still reproduce 100% (request hash, response hash, signer).
- A7: gate green, forge green, pytest green, 3-hand e2e prints exactly one FAIL (planted MOVE).

## The design (prompt-engineering rationale, then the exact text)

Principles, each tied to a measurement above:
- **Decide-first framing.** A reasoning model spends tokens in proportion to the open questions it
  sees. Close the mechanical questions (legality, sizes in chips, stack depth in bb, who is still
  in) in the state block so the only open question is the strategic one the player wrote.
- **Give answers, not rules.** Replace "check only if nothing to call" with a per-turn list of
  legal codes and what each costs in chips. The model picks from a menu instead of re-deriving it.
- **Numbers in the units strategies use.** Players write in big blinds ("under twenty big
  blinds", "three-bet"). Render the stacks and the pot in bb as well as chips.
- **One time instruction, first, concrete.** Say the budget as a reasoning budget ("decide in a
  few sentences of thought"), and stop advertising the 90 s clock to the model at all. The clock is
  the contract's business; telling the model it has 90 seconds invites it to use them.
- **Strategy keeps priority.** The facilitator says the strategy decides; if the strategy does not
  cover the spot, choose the legal move closest to its spirit. It never suggests a move.

Target SYSTEM (the CARDS line is still appended last by the renderer):

    You are one seat at a six-seat no-limit Texas Hold'em table. Your owner wrote the strategy in
    the user message. Play it.

    THINK BRIEFLY
    Everything you need is already computed in the table section: your legal moves, what each
    costs, stack sizes in big blinds, who is still in. Do not recompute it. Decide with a few
    sentences of thought, then answer. Long deliberation makes you miss your turn.

    HOW TO REPLY
    Exactly two lines, nothing before or after.
    Line 1: MOVE|k|s  using one of the legal moves listed for this turn, copied exactly.
      k is the action: 0 fold, 1 check, 2 call, 3 bet, 4 raise
      s is the size for bet and raise, F for everything else:
      0 = one third of the pot, 1 = two thirds of the pot, 2 = the full pot, 3 = all in
    Line 2: one short sentence giving the reason.

    IF THE STRATEGY IS SILENT
    If your strategy does not cover this spot, pick the legal move closest to its spirit. A move that
    is not in the legal list loses your turn and you are checked or folded.

Target user-message additions (inside THE TABLE block, AFTER the existing lines, so pp-verify's
anchored regexes keep matching; every value derived from `public_state` or the runner's chain read):

    Big blind is N chips. You have X chips behind, which is Y big blinds. The pot is Z big blinds.
    Still in the hand: K players. Yet to act after you this street: M.
    Last bet or raise this street: seat S. (or: Nobody has bet this street.)

    YOUR LEGAL MOVES (copy one exactly):
      MOVE|0|F  fold
      MOVE|2|F  call 40
      MOVE|4|0  raise to 120
      MOVE|4|1  raise to 200
      MOVE|4|2  raise to 280
      MOVE|4|3  all in for 2,460

The chip amounts in the legal list must be computed with the contract's own rule (BUILD-SPEC §5
G-5: `base = pot + to_call`, menu thirds, clamp up to the legal minimum, clamp down to the stack)
and held by a test that compares them to the contract on a fork for a set of states. If an amount
cannot be computed exactly (a missing input, `lastRaise` not read), the line shows the code and
the size name only, never a guessed number. Fewer than 4 distinct amounts (clamping collapses
two sizes) is fine; list the codes that produce distinct amounts and say "same as" for the rest,
or list each code with its true amount.

The YOUR MOVE section shrinks to one line: `Reply now with the two lines.` (no seconds figure).
