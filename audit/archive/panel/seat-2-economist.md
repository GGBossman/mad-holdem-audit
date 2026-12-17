# Seat 2 — Protocol economist: is on-chain-per-turn coherent at a $6 table?

**Verdict: ADOPT-WITH-CHANGE.** Keep the guarantee, drop the *eager* form of it. Per-turn
`ecrecover` is not economically incoherent because it costs more than $6 — it does not, and that
framing is wrong — it is incoherent because it is **dominated**: it buys one of the four fraud
classes at 461× the price of buying all four, and the cheaper instrument (bond + challenge) is
already in the contract.

---

## 0. The premise needs correcting before it can be answered

The question as posed is "is the escrow so small relative to the cost of proving it that the trust
model should change shape?" The arithmetic says no, and the panel should not argue from a number
that is false:

| | measured | at 0.009 gwei, $3,000 ETH |
|---|---|---|
| table gas | 84,681,244 (pack) | $2.29 |
| per-turn verification, 461 turns | 13,913,441–19,402,568 (pack) | $0.376–$0.524 |
| **proof as % of the $6 escrow** | — | **6.3%–8.7%** |

Proving every turn costs about **7% of the escrow**, not more than it. The two costs cross
(13.9M gas = $6) only at **0.103–0.144 gwei**, 11–16× the house assumption. So "the proof costs
more than the thing proved" is not the problem, and any answer resting on it is refutable.

What *is* true:

- It cannot fit. 6.3–8.8× the entire 2.2M-gas headroom; 16.4%–22.9% added to table gas.
- It does not fit in bytes either. **Measured today for this panel: patching `act()` to take
  `bytes sig` and recover against the real 0G digest (EIP-191 over `"<hex(req)>:<hex(resp)>"`,
  129 bytes) takes `PromptTable` from 23,704 to 24,506 runtime — +802 bytes, 70 bytes spare.**
  Probe: copy of `contracts/` at `/home/garvis108/.hermes/cache/scratch/byteprobe`, same
  `foundry.toml`, `forge inspect … deployedBytecode`. (ADR-0015's own estimate of "~180 gas/move,
  ~40k for 400 turns" is wrong by ~350× and its "recovery hash is keccak256(abi.encode(nine
  words))" contradicts `ReceiptVerifier._signedDigest` and ADR-0013; as written every honest
  signature would fail.)
- It closes two of four fraud classes, and not the one that matters.

The real mismatch is not **proof vs escrow**. It is **guarantee vs threat**: the contract is
priced to defend a pot that does not exist.

---

## 1. What is actually at stake (this is the number the design forgot)

From `docs/ECONOMICS.md` and `PromptTable.settle()`: *"The whole escrow goes to the operator."*
There is no pot and no player prize. Chips are score. So:

- **A player's loss from any fraud is $1**, refundable via `onFraud → PromptVault.confiscate`
  once a slash lands.
- **An operator's gain from fraud is one table's revenue**, not the escrow and not other players'
  money: $5.70 net of the 5% fee, minus the $2.29 of gas it must still burn to write leaves —
  **$3.41**, plus $0.78 of saved inference if it never called the model.
- **The bond is $18** (0.006 ETH at $3,000; it is $6 at $1,000 — the bond is ETH-denominated while
  the escrow is dollar-denominated, so coverage floats with ETH price, 1×–4× across $1k–$4k).

Consequences that drive everything below:

1. Cheating at *cards* steals nothing. F2 (the request held another seat's hole cards) changes who
   wins chips that are not money. It is a fairness/integrity claim, not a theft.
2. The only monetisable fraud is "sell a table, do not run it". Its one-shot value is **$3.41**.
3. An operator doing 100 tables/week at $2.63 net margin has a franchise worth **~$13,700/year**.
   The fraud it could commit is worth **0.025% of one year of honest revenue**. Cheating is
   already irrational at two tables of repeat business, with no contract at all. The bond is
   belt; the franchise is braces.

Fee assumption, stated as an assumption: **0.009 gwei L2 execution gas, ETH $3,000, USD** — the
project's own gate figure (`docs/ECONOMICS.md`, `tools/fee_model.py`), not a market observation.
The mainnet-equivalent is **hypothetical**: the deploy target is Base Sepolia, which has no fee
market worth the name, and I ignore the L1 data-availability component entirely (unmeasured here;
second-order against 84M gas of execution). Sensitivity is given rather than a spot price, because
a spot price I cannot verify is worse than a range I can.

| gas price (gwei) | table today | + per-turn (lo–hi) | added, per seat |
|---|---|---|---|
| 0.005 | $1.27 | $1.48–$1.56 | $0.035–$0.049 |
| **0.009 (assumed)** | **$2.29** | **$2.66–$2.81** | **$0.063–$0.087** |
| 0.020 | $5.08 | $5.92–$6.25 | $0.14–$0.19 |
| 0.050 | $12.70 | $14.79–$15.61 | $0.35–$0.49 |

Other useful ratios, all from measured gas: the table burns **0.000762 ETH**, 12.7% of its own
bond; the bond is worth **~8 tables of compute**; each $1 of escrow carries **14.1M gas** of
bookkeeping; per-turn verification adds 2.3–3.2M gas per escrow dollar.

---

## 2. Three trust models, costed

**Value at risk, all models:** player $1/seat (refundable on proof); operator $3.41/table of
fraudulent gain; bond $18 at risk if a slash lands. Nothing else is at stake.

### (i) Verify every turn on-chain

- **Cost:** 13.9–19.4M gas/table = $0.376–$0.524 at assumption, **$0.06–$0.09 per seat**, plus 802
  bytes. Paid by the operator, passed through in the $1 ticket, i.e. **paid by players**.
- **Prevents:** a garbage `sigHash`; a fabricated leaf. Nothing else.
- **Does not prevent:** F2. The contract never sees the request body; only the bundle does. F2 is
  the only class that changes who wins a hand.
- **Attacker can still steal:** $3.41/table by sending the model a request that contained foreign
  cards and getting it signed. The signature is valid; the leaf is honest; the game is rigged.
- **Who pays to prevent what it does prevent:** players, $0.06–0.09 each, to make a $1 loss
  *impossible* rather than *punishable*.

### (ii) Verify once per hand from the published bundle, with a challenge window

- **Cost:** zero added gas on the honest path (the per-hand root and the bundle anchor are already
  inside the 84.68M). Cost of a dispute: ~30–42k to recover + ~78k to slash (**measured**, pack and
  ECONOMICS) ≈ **$0.003**, paid by the challenger, who keeps 5% of the bond ($0.90) **and** gets
  their $1 refunded through `confiscate`. Individually rational for a player who detects.
- **Prevents:** the same set as (i), *given a challenger*. Turns "the signature is the TEE's" from
  an eager fact into a lazily-provable one.
- **Attacker can steal:** $3.41 × (1 − q) per table, where q is the probability a challenge lands
  inside the window. With q = 0.95 the expected take is $0.17.
- **Who pays:** the challenger pays gas and attention; the bond pays the challenger. The
  externality is *monitoring*, and it is the only thing anyone should be buying here.
- **Two defects in the current implementation, both cheap to fix and both economic:**
  1. `_checkSigner` requires `keccak256(sig) == w[i+8]` *before* recovering, and a mismatch is
     `BadRecord` — the **prover's** evidence is rejected instead of the **operator** being
     slashed. That inverts the burden of proof. On mismatch, or on failure to produce any
     signature for an anchored leaf within the window, slash. That single change is what makes
     (ii) equivalent to (i) in remedy. It belongs in `ReceiptVerifier` (7,138 runtime, 17,438
     spare — measured), so it costs the table nothing.
  2. `FRAUD_WINDOW = DISPUTE_WINDOW = 3600` (measured in `e2e/run_e2e.py`). At t = 3600 the
     operator can land `release()` and `withdrawBond()` in one block; a challenger in the next
     block finds `InsufficientBond` and the escrow already gone. **One hour is not a window, it is
     a race the operator times.** Extending to 7 days costs **$0.036/table** in capital carry
     ($23.70 × 8% × 7/365) and converts the guarantee from bot-only to human-scale. This is the
     highest-value change in the whole review and it costs zero gas and zero bytes.

### (iii) Verify nothing on-chain; TEE signs; disputes are reputation only

- **Cost:** zero.
- **Prevents:** nothing. Deters via franchise value, which — see §1 — is already the dominant
  deterrent for an operator with repeat business.
- **Attacker can steal:** all $3.41 per table, unboundedly and repeatably; the bond is not at
  risk because there is no on-chain slash; players have no remedy and no proof (the hand root
  still exists, but no court).
- **Who pays:** nobody. That is the problem: a third party cannot distinguish a real table from a
  fabricated one, so the "verifiable" claim is false and the ranking has no integrity.

**Model (ii) is the only one whose cost is proportional to the harm and whose remedy is
proportional to the proof.** (iii) is fine for the free tier (ADR-0007/0010: `entryFee = 0`, no
value at stake, nothing to slash). (i) is the right instrument only where the bond cannot cover the
theft.

### Why (i) is dominated, stated as a formula

Per-turn verification is insurance against **watcher failure**, not against fraud. It is worth its
gas iff the cheaper mechanism misses more fraud than it costs:

> **q\* = 1 − C_v / (0.95 · E)**, where C_v = $0.376–$0.524 and E = escrow.

| escrow E | q\* (lo variant) | q\* (hi variant) |
|---|---|---|
| $6 (today) | 93.4% | 90.8% |
| $60 ($10/seat) | 99.34% | 99.08% |
| $600 ($100/seat) | 99.93% | 99.91% |

At $6 an automated watcher running `pp-verify` over 45 bundles must be **worse than 91–93%
reliable** before per-turn verification pays. A cron job that reads every settled table is not
91% reliable; it is ~100%, for ~$0.001/table. So at $6 the eager form loses, and it loses *harder*
as stakes rise, because q\* → 1 faster than any watcher degrades. Eager verification is only
rational where **no watcher can exist** (a permissionless deployment with no service behind it) —
and this product has a service behind it by construction, because the operator runs the inference.

That is the economist's answer: on-chain-per-turn is not too expensive, it is **strictly
dominated**, and the dominated instrument is the one that has consumed the entire byte and gas
budget.

---

## 3. "Am I over-engineering the contracts?" — yes, in exactly one place

Measured first, then judged. Of the six open items, **only two touch `PromptTable`**, the contract
with 872 spare bytes. `ReceiptVerifier` has 17,438 spare and `PromptVault` 17,673, so four of the
six are byte-free. The byte crisis is not "six fixes fighting for 872 bytes"; it is **one fix
eating 802 of them**.

| # | item | where | bytes | gas | verdict |
|---|---|---|---|---|---|
| 1 | D1-1 / R-05 sig binding | `act()` + verifier | **+802 measured** | **+13.9–19.4M** | **REJECT as written.** Keep the binding, move it to the verifier as a challenge ("produce the signature or forfeit"). Zero table bytes, zero per-turn gas, same remedy. |
| 2 | D1-2 ambiguous leaf | `ReceiptVerifier` | free | 0 happy-path | **KEEP.** Cheapest fix in the set and the only one that stops the operator *manufacturing* unprovability. |
| 3 | D3-01 settle ordering | `PromptTable` | small (unmeasured, tens of bytes) | 0 | **KEEP.** Reorder + "do not name a payout once the escrow is gone". Prevents double refund and a permanently locked bond. |
| 4 | D3-02 abandoned table | `PromptTable` | moderate (timestamp + door) | 0 on happy path | **SPLIT.** Keep the cheap half (settle completes without `bundleRef`, recorded as `SettledWithoutBundle`). **Defer** the 10-day permissionless anchor door: the loss it prevents is the *operator's* capital, not a player's, and `PromptVault.escape` already protects the escrow. |
| 5 | F-2 bond squat | `ReceiptVerifier` | free | 0 | **KEEP.** The only *external* attack on the list: 1 wei from a stranger bricks `seal()` and strands six paid registrations. Insurance against a public griefer, for bytes you have. |
| 6 | F-4 / D3-03 shared vault | `PromptVault` | free | 0 | **KEEP.** A deploy-time `require` that the vault has no table bound. Free in the contract that has 17.6KB spare. |

If item 1 is dropped, the table-side fixes (3 and half of 4) fit in 872 bytes with room. If it is
kept, they do not, and the 70 bytes left by ADR-0015 are not enough for a single further change.
That is the whole "over-engineering" answer: **you are not over-engineering the contracts in
general; you are over-engineering one mechanism, and it is crowding out the five that are cheap.**

---

## 4. The tier proposal: keep the guarantee where it is worth paying for

ADR-0010 says tier is a deploy parameter. It already is, structurally: `REFEREE` is an address, so
**verification strength can be a deploy parameter too, with no new concept** — two implementations
of the same interface.

- **Tier A — $6 (today).** `PromptTable` unchanged in shape; `ReceiptVerifier` (bonded optimistic)
  as referee; one `ecrecover` per *disputed* leaf. Bond 0.006 ETH is adequate (3× escrow at $3k;
  one-shot fraud EV-negative at q > 19%, measured against the $3.41 gain). Window 7 days, not 1
  hour. Added cost of the whole proof: ~$0.001/table of watcher + $0.036 of capital carry. This
  keeps **every** guarantee the product advertises — every turn's signature is checkable, a
  challenge forces its production, failure forfeits the bond and refunds the players — and it
  keeps it *at 7% of escrow instead of 6–9% of escrow plus the entire gas budget*.
- **Tier B — high stakes ($10–25/seat, escrow $60–150).** Same table, `StrictVerifier` referee.
  Here per-turn verification is 0.6–0.9% of revenue at $60 and q\* = 99.3%, so it is worth buying.
  Build it as a **per-hand aggregate** signature (one recovery per hand, 45/table, 1.35M gas) rather
  than 461: 10× cheaper in gas, ~2.5× cheaper in bytes, and it is blocked on 0G signing a hand
  root, not on our contract. Until 0G ships that, Tier B runs the same optimistic model with a
  bigger bond and a longer window.
- **Tier C — free play.** Model (iii). No escrow, no bond, no slash. Reputation only. Correct by
  construction: there is nothing to steal.

The switch point is not a taste. It is **escrow ≈ bond**: below it the bond makes the victim whole
and punishability is sufficient; above it the bond cannot cover a single theft and prevention
starts to be worth its fixed $0.38–$0.52. Today the ratio is 0.33. It reaches 1 at a $3 seat and
3.3 at a $10 seat.

---

## 5. What becomes unpreventable if we descope, and is that acceptable

Descoping the eager form converts exactly **two** classes from *impossible* to *punishable*:

- **F3** (the signature is not the TEE's) — the operator can anchor a garbage `sigHash` and settle.
- **R-05** (a fabricated transcript) — the operator can anchor hashes of moves that never happened.

Both remain **detectable and punishable** for as long as the bond is locked: a challenger presents
the bundle, the operator either produces a TEE signature that matches the anchored hash — in which
case there was no fraud — or it cannot, and the bond forfeits and the escrow refunds. There is no
third state. What is lost is *eagerness*, not *provability*.

What does **not** change, and this is the part the panel should be blunt about:

- **F2 is exactly as (un)prevented as it is today.** Eager verification never saw a request body.
  Every dollar spent on 461 recoveries buys nothing against the only fraud that changes who wins.
- **The remedy horizon does not move at all.** A fraud discovered after `DISPUTE_WINDOW` and the
  vault's `FRAUD_WINDOW` is uncollectable under *both* models, because the bond is gone. Eager
  verification does not make the bond last longer; only the window does. So the honest comparison
  is not "impossible vs possible" — it is "punishable within W vs punishable within W", and the
  only thing that W depends on is a constructor argument.
- **Theft is unchanged for the class that costs money:** $3.41/table whether or not the signature
  was verified eagerly, because a valid signature over an unfair request is still a valid
  signature.

Unpreventable, in the strict sense (no remedy even with a perfect challenger):

- A fraud committed **after both windows close**. Identical under both models; not caused by the
  descope.
- A fraud by an operator whose **bond was never funded** — `seal()` already blocks that.
- Nothing else. In particular, a challenger cannot be blocked by ambiguity once D1-2 is fixed, and
  cannot be blocked by a missing bundle once `SettleWithoutBundle`-style recording plus a
  "no bundle, no signature, forfeit" class is in the verifier.

**Acceptable for the actual users?** Yes, for this product, for three reasons that are specific to
it and not general hand-waving:

1. The per-player loss is **$1**, and the remedy is a refund plus a $0.90 challenger reward. The
   player's cost to challenge is ~$0.003 of gas. The incentive to police is *positive and
   personal*, which is the one condition under which optimistic systems work.
2. There is **no pot**. Nobody can win money by cheating at cards; the only monetisable fraud is
   selling a table that was not run, worth $3.41 against a franchise worth ~$13,700/year.
3. The users are buying **entertainment with a verifiable receipt**, not staking a bankroll. A
   receipt that is checkable on demand and punishable on challenge is the product; a receipt that
   is checked 461 times whether or not anyone asks is a cost the product cannot carry.

It would **not** be acceptable at a $100 seat without the Tier B changes: there the bond no longer
covers one theft, the fraud gain is 30× larger, and a 7-day window on a $600 escrow is a real
capital cost. That is what the tier parameter is for.

---

## 6. Limits of this analysis

- Gas in USD is an assumption, not a measurement; the ratios (%, multiples of headroom) are
  assumption-free and are what the verdict rests on.
- The +802-byte figure is measured on the *loop-hex* variant (the 42,088-gas one). The nibble-table
  variant trades bytes for the 30,181-gas figure; I did not measure its size, and the direction
  (more bytes, less gas) only strengthens the argument against fitting it.
- I did not measure the byte cost of items 3 and 4; "small" is an inference from their shape, not
  a number, and a seat with the build should measure them before locking the registry.
- The watcher cost (~$0.001/table) is an assumption about a cron job's amortised compute. It would
  have to be 380× more expensive than I assume before the conclusion flips.

## 7. One-line verdict

**ADOPT-WITH-CHANGE** — keep the per-turn proof as a *lazy, bonded, challengeable* fact in
`ReceiptVerifier` (zero table bytes, zero per-turn gas, 7-day window), drop ADR-0015's eager
`act(bytes sig)` (+802 bytes, +13.9–19.4M gas, closes two of four classes), and reserve eager
verification for a Tier B whose escrow is at least the bond.
