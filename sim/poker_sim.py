"""Mad Holdem format simulator (6-max NLHE, locked rules of 2026-12-10).

Archetypes are heuristic stand-ins for prompt strategies, NOT superintelligent agents.
The sim tests what the FORMAT rewards (variance, ICM, KO, blind pressure), not LLM skill.
"""
import random, json, sys, os, pickle
from treys import Card, Evaluator

EV = Evaluator()
RANKS = "23456789TJQKA"; SUITS = "shdc"
DECK = [Card.new(r + s) for r in RANKS for s in SUITS]

# ---------------- format ----------------
# FMT is the PRE-LOCK baseline: it is what the early sweeps started from (30 hands, 1,500 stack,
# 50/30/20, 10% KO) and every run_*.py overrides the axes it studies. It is deliberately left
# alone so the pinned evidence in runs/ stays reproducible. Do not cite FMT as the locked format.
FMT = dict(
    seats=6, hands=30, stack=1500,
    blinds=[(10, 20, 0), (20, 40, 5), (40, 80, 10)],   # level per 10 hands (sb, bb, ante)
    sizes=[1 / 3, 2 / 3, 1.0],                          # bet menu as pot fraction; + all-in
    payout=[0.5, 0.3, 0.2], ko_bounty=0.10,             # money per entry unit
)

# FMT_V1_LOCKED is FORMAT v1, the shipped format. Single owner of those constants: the sweeps
# must reference this instead of re-typing payout/ko_bounty, and tests/test_gp10_format_lock.py
# holds it equal to the locked table in MAD-HOLDEM-CONCEPT.md. Three sweeps had already
# re-typed "ko_bounty=0.0, payout=[0.6,0.3,0.1]" by hand; a fourth (run_scenarios.py) labelled
# the pre-lock baseline "locked". That is the drift this constant exists to stop.
FMT_V1_LOCKED = dict(
    seats=6,
    hands=45,
    stack=2500,                    # 50bb at bb=50 in the final level
    level_hands=15,                # 3 levels x 15 hands
    blinds=[(10, 20, 0), (15, 30, 5), (25, 50, 10)],
    sizes=[1 / 3, 2 / 3, 1.0],
    payout=[0.6, 0.3, 0.1],        # exhibition; the ladder is winner-take-all
    ko_bounty=0.0,
)

# ---------------- equity ----------------
PRE = None
def hclass(h):
    a, b = sorted(h, key=lambda c: Card.get_rank_int(c), reverse=True)
    ra, rb = Card.get_rank_int(a), Card.get_rank_int(b)
    suited = Card.get_suit_int(a) == Card.get_suit_int(b)
    return (ra, rb, suited and ra != rb)

def build_pre(samples=1500, path=os.path.join(os.path.dirname(__file__), "preflop.pkl")):
    global PRE
    if os.path.exists(path):
        PRE = pickle.load(open(path, "rb")); return
    rng = random.Random(7); tab = {}
    reps = {}
    for a in DECK:
        for b in DECK:
            if a != b: reps.setdefault(hclass([a, b]), [a, b])
    for k, h in reps.items():
        for n in range(1, 6):
            tab[(k, n)] = mc_equity(h, [], n, samples, rng)
    pickle.dump(tab, open(path, "wb")); PRE = tab

def mc_equity(hole, board, nopp, samples, rng):
    used = set(hole) | set(board)
    rest = [c for c in DECK if c not in used]
    win = 0.0
    need = 5 - len(board)
    for _ in range(samples):
        draw = rng.sample(rest, need + 2 * nopp)
        b = board + draw[:need]
        me = EV.evaluate(b, hole)
        best = min(EV.evaluate(b, draw[need + 2 * i: need + 2 * i + 2]) for i in range(nopp))
        if me < best: win += 1
        elif me == best: win += 0.5
    return win / samples

def equity(hole, board, nopp, rng):
    if nopp <= 0: return 1.0
    if not board: return PRE[(hclass(hole), min(nopp, 5))]
    return mc_equity(hole, board, nopp, 60, rng)

# ---------------- archetypes (the "prompts") ----------------
BASE = dict(enter=1.0, value=1.35, bluff=0.0, slack=0.0, raise_t=1.8, size_v=1, size_b=1,
            shove_short=12, icm=False, adapt=False, chat_ignore=True)
ARCH = {
    "balanced":  dict(enter=1.05, value=1.35, bluff=0.22, slack=0.00, raise_t=1.8, size_v=1, size_b=1),
    "nit":       dict(enter=1.45, value=1.6,  bluff=0.04, slack=-0.06, raise_t=2.1, size_v=2, size_b=1),
    "lag":       dict(enter=0.85, value=1.15, bluff=0.40, slack=0.06, raise_t=1.5, size_v=1, size_b=2),
    "station":   dict(enter=0.80, value=1.7,  bluff=0.00, slack=0.30, raise_t=2.4, size_v=0, size_b=0),
    "maniac":    dict(enter=0.65, value=1.0,  bluff=0.60, slack=0.12, raise_t=1.2, size_v=3, size_b=3),
    "exploiter": dict(enter=1.05, value=1.35, bluff=0.22, slack=0.00, raise_t=1.8, size_v=1, size_b=1, adapt=True),
    "icm":       dict(enter=1.10, value=1.4,  bluff=0.18, slack=-0.02, raise_t=1.9, size_v=1, size_b=1, icm=True),
}
def params(name):
    p = dict(BASE); p.update(ARCH[name]); return p

# ---------------- game engine ----------------
class Stats:  # per-seat observable tendencies (what a notes field would hold)
    def __init__(s): s.faced = 0; s.folded = 0; s.bets = 0; s.acts = 0
    def fold_rate(s): return (s.folded + 1) / (s.faced + 3)
    def aggr(s): return (s.bets + 1) / (s.acts + 4)

def play_game(lineup, rng, fmt=FMT, deal_seed=None):
    n = fmt["seats"]; P = [params(a) for a in lineup]
    chips = [fmt["stack"]] * n; alive = [True] * n
    bust_order = []; kos = [0] * n
    stats = [Stats() for _ in range(n)]
    deck_rng = random.Random(deal_seed) if deal_seed is not None else rng
    m = dict(hands=0, preflop_end=0, showdowns=0, allins=0, pots=[], bluffs_won=0, lead_changes=0)
    leader = None; button = 0
    for h in range(fmt["hands"]):
        if sum(alive) < 2: break
        sb, bb, ante = fmt["blinds"][min(h // 10, len(fmt["blinds"]) - 1)]
        deck = DECK[:]; deck_rng.shuffle(deck)
        seats = [i for i in range(n) if alive[i]]
        while not alive[button % n]: button += 1
        order = [(button + 1 + k) % n for k in range(n)]; order = [i for i in order if alive[i]]
        hole = {i: [deck.pop(), deck.pop()] for i in order}
        board_full = [deck.pop() for _ in range(5)]
        inpot = {i: True for i in order}; contrib = {i: 0 for i in order}; allin = {i: False for i in order}
        def put(i, x):
            x = min(x, chips[i]); chips[i] -= x; contrib[i] += x
            if chips[i] == 0: allin[i] = True
            return x
        for i in order: put(i, ante)
        sbi = order[0] if len(order) > 2 else order[1 % len(order)]
        bbi = order[1] if len(order) > 2 else order[0]
        street_bet = {i: 0 for i in order}
        a = put(sbi, sb); street_bet[sbi] = a
        a = put(bbi, bb); street_bet[bbi] = a
        bluff_hand = set(); last_aggr = None
        m["hands"] += 1
        ended_early = False
        for st, nb in enumerate([0, 3, 4, 5]):
            board = board_full[:nb]
            if st > 0: street_bet = {i: 0 for i in order}
            live = [i for i in order if inpot[i] and not allin[i]]
            if sum(inpot.values()) < 2: break
            if len(live) < 2 and max(street_bet.values()) <= min(street_bet[i] for i in live or [order[0]]): continue
            to_act = order[2:] + order[:2] if st == 0 and len(order) > 2 else order[:]
            cur = max(street_bet.values()); raises = 0
            pending = [i for i in to_act if inpot[i] and not allin[i]]
            while pending:
                i = pending.pop(0)
                if not inpot[i] or allin[i]: continue
                if sum(inpot.values()) < 2: break
                pot = sum(contrib.values()); call = cur - street_bet[i]
                act, amt = decide(i, P[i], hole[i], board, order, inpot, chips, call, pot, bb, h, fmt, stats, rng, last_aggr)
                if call > 0: stats[i].faced += 1
                stats[i].acts += 1
                if act == "fold":
                    inpot[i] = False; stats[i].folded += (call > 0); continue
                if act.startswith("raise") and raises >= 4:
                    act = "call"  # raise cap per street
                if act in ("check", "call"):
                    street_bet[i] += put(i, call); continue
                # bet / raise
                stats[i].bets += 1; raises += 1
                tot = min(amt, chips[i])
                street_bet[i] += put(i, tot)
                if street_bet[i] > cur:
                    cur = street_bet[i]; last_aggr = i
                    if act.endswith("bluff"): bluff_hand.add(i)
                    pending = [j for j in to_act[to_act.index(i) + 1:] + to_act[:to_act.index(i)]
                               if inpot[j] and not allin[j]]
                    if raises >= 4:  # cap: others may only call/fold
                        pass
            if sum(inpot.values()) < 2:
                ended_early = (st == 0); break
        live = [i for i in order if inpot[i]]
        pot = sum(contrib.values()); m["pots"].append(pot / bb)
        if any(allin[i] for i in live): m["allins"] += 1
        if len(live) == 1:
            chips[live[0]] += pot
            if ended_early: m["preflop_end"] += 1
            if live[0] in bluff_hand: m["bluffs_won"] += 1
        else:
            m["showdowns"] += 1
            # side pots
            levels = sorted(set(contrib[i] for i in order if contrib[i] > 0))
            prev = 0
            ranks = {i: EV.evaluate(board_full, hole[i]) for i in live}
            for lv in levels:
                layer = sum(min(contrib[j], lv) - min(contrib[j], prev) for j in order)
                elig = [i for i in live if contrib[i] >= lv]
                if not elig: elig = live
                best = min(ranks[i] for i in elig); w = [i for i in elig if ranks[i] == best]
                for i in w: chips[i] += layer // len(w)
                chips[w[0]] += layer - (layer // len(w)) * len(w)
                prev = lv
        # busts
        winners_this = [i for i in live if chips[i] > 0]
        for i in order:
            if alive[i] and chips[i] == 0:
                alive[i] = False; bust_order.append(i)
                k = max(winners_this, key=lambda j: chips[j]) if winners_this else None
                if k is not None: kos[k] += 1
        ld = max(range(n), key=lambda j: chips[j])
        if leader is not None and ld != leader: m["lead_changes"] += 1
        leader = ld; button = (button + 1) % n
    # ranking: alive by chips, then bust order reversed
    alive_rank = sorted([i for i in range(n) if alive[i]], key=lambda j: -chips[j])
    ranking = alive_rank + bust_order[::-1]
    pool = n * 1.0 - fmt["ko_bounty"] * sum(kos)
    money = [fmt["ko_bounty"] * kos[i] - 1.0 for i in range(n)]
    for place, i in enumerate(ranking[:len(fmt["payout"])]):
        money[i] += pool * fmt["payout"][place]
    return dict(chips=chips, ranking=ranking, money=money, kos=kos, m=m)

def decide(i, p, hole, board, order, inpot, chips, call, pot, bb, h, fmt, stats, rng, last_aggr):
    opps = [j for j in order if inpot[j] and j != i]
    e = equity(hole, board, len(opps), rng)
    s = e * (len(opps) + 1)  # 1.0 = average share
    r = rng.random()          # the verifiable per-decision random number
    stack_bb = chips[i] / bb
    bluff, slack, value = p["bluff"], p["slack"], p["value"]
    if p["adapt"] and opps:
        fr = sum(stats[j].fold_rate() for j in opps) / len(opps)
        bluff = min(0.7, max(0.0, bluff + (fr - 0.45) * 1.6))
        if fr < 0.3: value -= 0.15            # thin value vs callers
        if last_aggr is not None and last_aggr != i:
            slack += (stats[last_aggr].aggr() - 0.3) * 0.5   # call wider vs aggressors
    if p["icm"]:
        late = h >= fmt["hands"] - 10
        rank = sorted(chips, reverse=True).index(chips[i])
        if late and rank <= 2: slack -= 0.10; bluff *= 0.5
        if late and rank >= 4: slack += 0.08; bluff += 0.1
    # short stack shove
    if stack_bb <= p["shove_short"] and s >= p["enter"]:
        return "raise", chips[i]
    def sized(idx, call_amt):
        if idx >= len(fmt["sizes"]): return call_amt + chips[i]
        return call_amt + max(bb, int(fmt["sizes"][idx] * (pot + call_amt)))
    if not board and call <= bb and s < p["enter"] and call > 0:
        return ("check", 0) if call == 0 else ("fold", 0)
    if call == 0:
        if s >= value: return "raise", sized(p["size_v"], 0)
        if r < bluff * (1.0 if len(opps) <= 2 else 0.5): return "raise_bluff", sized(p["size_b"], 0)
        return "check", 0
    po = call / (pot + call)
    if s >= p["raise_t"]: return "raise", sized(p["size_v"], call)
    if e >= po - slack: return "call", call
    if r < bluff * 0.25 and len(opps) <= 2: return "raise_bluff", sized(p["size_b"], call)
    return "fold", 0
