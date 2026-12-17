"""Scenario runner. Usage: python run_scenarios.py OUT.json [games_per_cell]
Scenarios:
  A  each archetype (hero) vs 5x field archetype -> 7x7 payoff matrix (money per game, entry=1)
  B  format ablations on a mixed 'realistic' lineup -> action metrics + exploiter signal
  C  duplicate dealing: same deal seeds, hero rotated through all 6 seats -> variance reduction
"""
import json, sys, random, statistics as st, os, copy
from multiprocessing import Pool
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poker_sim as S

def _init(): S.build_pre()

def job(args):
    kind, lineup, seed, fmt, hero = args
    rng = random.Random(seed)
    if kind == "dup":
        out = []
        for rot in range(6):
            lu = lineup[rot:] + lineup[:rot]
            r = S.play_game(lu, random.Random(seed * 7 + rot), fmt, deal_seed=seed)
            out.append(r["money"][(0 - rot) % 6])  # hero sits at index 0 of base lineup
        return out
    r = S.play_game(lineup, rng, fmt)
    return dict(money=r["money"], ranking=r["ranking"], kos=r["kos"], m=r["m"], lineup=lineup)

def summarize_hero(res, hero_idx=0):
    xs = [r["money"][hero_idx] for r in res]
    first = sum(1 for r in res if r["ranking"][0] == hero_idx) / len(res)
    itm = sum(1 for r in res if hero_idx in r["ranking"][:3]) / len(res)
    return dict(ev=st.mean(xs), sd=st.pstdev(xs), se=st.pstdev(xs) / len(xs) ** .5, first=first, itm=itm, n=len(xs))

def metrics(res):
    ms = [r["m"] for r in res]
    H = sum(m["hands"] for m in ms)
    return dict(
        hands_per_game=H / len(ms),
        preflop_end_pct=100 * sum(m["preflop_end"] for m in ms) / H,
        showdown_pct=100 * sum(m["showdowns"] for m in ms) / H,
        allin_pct=100 * sum(m["allins"] for m in ms) / H,
        avg_pot_bb=st.mean(p for m in ms for p in m["pots"]),
        lead_changes=st.mean(m["lead_changes"] for m in ms),
        bluffs_won_per_game=st.mean(m["bluffs_won"] for m in ms),
        busts_per_game=st.mean(sum(r["kos"]) for r in res),
    )

def main():
    out = sys.argv[1]; G = int(sys.argv[2]) if len(sys.argv) > 2 else 400
    names = list(S.ARCH)
    R = {"G": G, "fmt": S.FMT}
    with Pool(8, initializer=_init) as pool:
        # A: payoff matrix
        A = {}
        jobs = []
        for hero in names:
            for field in names:
                for g in range(G):
                    jobs.append(("g", [hero] + [field] * 5, hash((hero, field, g)) & 0xffffffff, S.FMT, 0))
        res = pool.map(job, jobs, chunksize=8)
        k = 0
        for hero in names:
            A[hero] = {}
            for field in names:
                A[hero][field] = summarize_hero(res[k:k + G]); k += G
        R["A_matrix"] = A
        json.dump(R, open(out, "w"), indent=1, default=str); print("A done", flush=True)

        # B: ablations on a mixed lineup
        mix = ["balanced", "nit", "lag", "station", "exploiter", "icm"]
        variants = {
            "locked": S.FMT,
            "no_ko": dict(S.FMT, ko_bounty=0.0),
            "flat_blinds": dict(S.FMT, blinds=[(10, 20, 0)] * 3),
            "winner_take_all": dict(S.FMT, payout=[1.0]),
            "100_hands": dict(S.FMT, hands=100, blinds=[(10, 20, 0), (20, 40, 5), (40, 80, 10), (75, 150, 20), (100, 200, 25),
                                                         (150, 300, 40), (200, 400, 50), (300, 600, 75), (400, 800, 100), (500, 1000, 125)]),
        }
        B = {}
        for vn, fmt in variants.items():
            jobs = []
            for g in range(G * 2):
                lu = mix[:]; random.Random(g).shuffle(lu)
                jobs.append(("g", lu, 10_000 + g, fmt, 0))
            res = pool.map(job, jobs, chunksize=8)
            per = {}
            for a in mix:
                xs = [r["money"][r["lineup"].index(a)] for r in res]
                fs = sum(1 for r in res if r["lineup"][r["ranking"][0]] == a) / len(res)
                per[a] = dict(ev=st.mean(xs), sd=st.pstdev(xs), first=fs)
            B[vn] = dict(metrics=metrics(res), per_arch=per)
            print("B", vn, "done", flush=True)
        R["B_ablations"] = B
        json.dump(R, open(out, "w"), indent=1, default=str)

        # C: duplicate dealing variance reduction (hero=exploiter vs mixed field)
        base = ["exploiter", "balanced", "nit", "lag", "station", "icm"]
        jobs = [("dup", base, 50_000 + g, S.FMT, 0) for g in range(G // 2)]
        res = pool.map(job, jobs, chunksize=4)
        single = [x[0] for x in res]
        dup = [st.mean(x) for x in res]
        R["C_duplicate"] = dict(single_sd=st.pstdev(single), single_ev=st.mean(single),
                                dup_sd=st.pstdev(dup), dup_ev=st.mean(dup), n=len(res))
        json.dump(R, open(out, "w"), indent=1, default=str); print("C done", flush=True)

if __name__ == "__main__":
    main()
