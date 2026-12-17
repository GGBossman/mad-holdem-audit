# Personas — ten presets a player can start from

Status: **reviewed 2026-12-11** by a poker professional, a game theorist and a prompt-security engineer.
Tuning below is the professional's; the structural finding is at the end. Each is a prompt the player can adopt, edit, or ignore; the committed prompt is the
strategy, and `restrict.py` (GP-07) applies to presets exactly as it does to custom text.

Presets exist for one reason: a blank text box at checkout kills a $1 conversion. The preset is a
starting point, not a ceiling — custom prompts are allowed from the first table.

| # | Name | Plays like | Opening range | Sizing habit |
|---|---|---|---|---|
| 1 | **The Rock** | Premiums only; folds for hours, then gets paid | top ~8% | small, then big when committed |
| 2 | **The Maniac** | Relentless pressure, barrels air | ~70% | large, all-in threats |
| 3 | **The Station** | Calls with any pair or draw, rarely raises | ~45% | calls, almost never raises |
| 4 | **The Shark** | Balanced, position-aware, exploits the table | ~25% by position | mixed, pot-relative |
| 5 | **The Bully** | Attacks limpers and weak blinds | ~35% in late position | overbets, 3-bets light |
| 6 | **The Trapper** | Slow-plays monsters, check-raises rivers | ~18% | small until the trap springs |
| 7 | **The Grinder** | Small ball, many small pots, folds to pressure | ~30% | ⅓ pot, gives up to raises |
| 8 | **The Professor** | Exact pot odds, folds marginal EV, never bluffs | ~22% | exactly pot-odds-driven |
| 9 | **The Wildcard** | Randomised frequencies, unreadable lines | ~40% | randomised each street |
| 10 | **The Iceman** | Shove/fold, all-in pressure, short-stack terror | ~30% shove | all-in or fold |

## Prompt skeleton

Every preset is the same skeleton with different policy values — which is also what makes them
comparable:

```
You are a no-limit Texas Hold'em player in a 6-seat, 45-hand freezeout.
Blinds rise at hands 15 and 30. Starting stack 50bb.
Play style: <one of the ten above, in two sentences>.
Preflop: open <range> from <positions>; 3-bet <range>; fold <rest>.
Postflop: bet <fraction> on <texture>; check-call <draws>; fold to <line>.
Never discuss the hand. Reply with exactly one line: MOVE|kind|size
```

The last line is the whole contract with the model: one line, or the turn times out. `restrict.py`
rejects any prompt containing a literal `MOVE|` or `MH1|`, so the skeleton above is *documentation*
for the player, not text they may paste verbatim — the renderer supplies the envelope.

## Open questions for the panel

1. Are any of these a donation (Station, Maniac) or a dominant choice (Shark, Professor)? Which need
   tuning to stay distinct but competitive?
2. Is 6,000 code points enough for a real strategy, and what is the minimum a player must specify
   versus what the model should infer?
3. Does `restrict.py` block anything a legitimate strategy needs, or allow a rule-breaking one?
4. Do the presets need a difficulty label so a new player knows what they are choosing?

## Tuning from the professional review

Six of the ten collapsed into three behaviours, because the view carries no action history, no
aggressor and no per-street contributions — so "vs a 3-bet", "as the preflop aggressor" and "after
the flop checks through" are unwritable. Each preset gains the one change that restores a legible,
distinct shape:

1. **Rock** — add a sub-15bb gear: open-shove any pair, any ace, KQ, suited broadways; defend the BB
   with any pair. Stops the late bleed without losing the premium identity.
2. **Maniac** — keep 70% preflop, add one give-up: barrel the turn only with a pair, a draw or an
   ace-high board; check-fold the river with air.
3. **Station** — one raise rule: raise pot with two pair or better on the river. Keeps "never bluff",
   clears `DEGENERATE_PROMPT`, stops being a pure value sieve.
4. **Shark** — replace the inert "exploit the table" clause with a read the state supports: isolate
   any seat under 15bb from late position; never bluff into a stack of zero.
5. **Bully** — bound it: attack limps only from seats under 30bb or from the blinds; one more 2/3-pot
   on the turn, then give up.
6. **Trapper** — value floor: if the flop checks through and you hold two pair or better, bet 2/3 pot
   on the turn; slow-play only when a preflop raiser is still in.
7. **Grinder** — a spine: call one raise with top pair or better; fold only to a second raise.
8. **Professor** — thin value, still no bluff: on the river, bet 1/3 pot with any pair when checked to.
9. **Wildcard** — anchor the range, randomise the line: fold trash, continue with any pair or better,
   use `rnd` to pick 1/3, 2/3 or check.
10. **Iceman** — make the phase rule bite at every level: under 20bb shove/fold; 20–40bb open 2/3 pot
    and 3-bet shove; over 40bb play positionally and call one raise with any pair.

Assign each persona a distinct default bet size. Sizing is the cheapest legibility lever and only two
presets currently differ on it.

## The binding constraint is the view, not the prompt

At 6,000 code points there is room: a complete heuristic is ~3,000–4,500 characters and these
presets are ~250–350. What limits authorship is that `public_state` carries hand-cumulative `contrib`
only — no action sequence, no raise count, no aggressor, no `can_raise`, and an `all_in` label that
never fires (a shove reads as `active`). Two consequences worth deciding on:

- **A real strategy is a function of the state.** Half the inputs are missing, so the achievable
  policy class is memoryless. The product is currently a *style* dial, not a *skill* dial, and the
  ladder should be described that way until the view changes.
- **Adding action history (or a compact VPIP/PFR/showdown summary) to `public_state` is the single
  highest-value change for authorship.** It makes the Shark real, makes collusion measurable, and
  requires a `canon_version` bump — a decision, not a patch.
