"""Sweep 3: de-confound horizon from blind escalation. Same blind ladder shape at every
horizon, and each horizon decomposed into (a) more hands, (b) more blind levels. 1200 games/cell."""
import json, sys, random, statistics as st, os
from multiprocessing import Pool
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poker_sim as S

def _init(): S.build_pre()

def job(a) -> dict:
    fmt, g = a
    lu = ["balanced", "nit", "lag", "station", "exploiter", "icm"][:]
    random.Random(g).shuffle(lu)
    r = S.play_game(lu, random.Random(1_500_000 + g), fmt)
    return dict(money=r["money"], lineup=lu, winner=lu[r["ranking"][0]],
                hands=r["m"]["hands"], busted=not all(True for _ in lu) or False,
                alive=sum(1 for c in r["chips"] if c > 0))

def ladder(h, levels=3):
    """3 equal-length blind levels whatever the horizon, 1.5x steps."""
    step = max(1, h // levels)
    lv = [(10, 20, 0), (15, 30, 5), (25, 50, 10)]
    return lv, step

def main():
    out = sys.argv[1]; G = int(sys.argv[2]) if len(sys.argv) > 2 else 1200
    cells = []
    for h, levels in ((20, 3), (20, 1), (30, 3), (30, 1), (45, 3), (45, 1), (60, 3), (90, 3)):
        lv, step = ladder(h, levels)
        # poker_sim levels by h//10, so build a blinds list of the right length
        blinds = [lv[min(i // step, len(lv) - 1)] for i in range((h // 10) + 1)] if levels > 1 else [lv[0]]
        cells.append((f"h{h}_L{levels}", dict(S.FMT, hands=h, blinds=blinds, ko_bounty=0.0, payout=[0.6, 0.3, 0.1])))
    R = {"G": G}
    with Pool(8, initializer=_init) as pool:
        for label, fmt in cells:
            res: list[dict] = pool.map(job, [(fmt, g) for g in range(G)], chunksize=10)
            per = {}
            for a in ("balanced", "nit", "lag", "station", "exploiter", "icm"):
                xs = [r["money"][r["lineup"].index(a)] for r in res]
                per[a] = dict(ev=st.mean(xs), sd=st.pstdev(xs),
                              first=sum(1 for r in res if r["winner"] == a) / len(res))
            R[label] = dict(per_arch=per,
                            spread=max(v["ev"] for v in per.values()) - min(v["ev"] for v in per.values()),
                            hands=st.mean(r["hands"] for r in res),
                            alive_at_end=st.mean(r["alive"] for r in res),
                            sd_mean=st.mean(v["sd"] for v in per.values()))
            print(label, f"spread={R[label]['spread']:.2f} hands={R[label]['hands']:.0f} "
                         f"alive={R[label]['alive_at_end']:.1f} sd={R[label]['sd_mean']:.2f}", flush=True)
            json.dump(R, open(out, "w"), indent=1, default=str)
    print("ALL DONE")

if __name__ == "__main__":
    main()
