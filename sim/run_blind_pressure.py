"""Sweep 4: blind pressure vs horizon, done properly.
Bug in run_horizon.py: `step = h // levels` then indexing by `i // step` over a list of length
h//10 kept picking level 0 forever, so every arm ran flat blinds. Here the level for hand h is
computed directly: level = h * levels // hands.
"""
import json, sys, random, statistics as st, os
from multiprocessing import Pool
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poker_sim as S

LV = [(10, 20, 0), (15, 30, 5), (25, 50, 10), (40, 80, 20), (60, 120, 30), (90, 180, 50)]

def _init(): S.build_pre()

def schedule(hands: int, levels: int) -> list:
    """poker_sim picks blinds[h//10]; give it one entry per 10 hands with the right level."""
    out = []
    for ten in range(hands // 10 + 1):
        idx = min((ten * 10) * levels // max(hands, 1), levels - 1)
        out.append(LV[idx])
    return out

def job(a) -> dict:
    fmt, g = a
    lu = ["balanced", "nit", "lag", "station", "exploiter", "icm"][:]
    random.Random(g).shuffle(lu)
    r = S.play_game(lu, random.Random(2_500_000 + g), fmt)
    return dict(money=r["money"], lineup=lu, winner=lu[r["ranking"][0]],
                hands=r["m"]["hands"], alive=sum(1 for c in r["chips"] if c > 0),
                allin=r["m"]["allins"], showdown=r["m"]["showdowns"])

def main():
    out = sys.argv[1]; G = int(sys.argv[2]) if len(sys.argv) > 2 else 1200
    cells = []
    for hands in (20, 30, 45):
        for levels in (1, 3, 6):
            if levels == 6 and hands < 30:
                continue
            cells.append((f"h{hands}_L{levels}",
                          dict(S.FMT, hands=hands, blinds=schedule(hands, levels),
                               ko_bounty=0.0, payout=[0.6, 0.3, 0.1])))
    R = {"G": G, "schedules": {c[0]: c[1]["blinds"] for c in cells}}
    with Pool(8, initializer=_init) as pool:
        for label, fmt in cells:
            res: list[dict] = pool.map(job, [(fmt, g) for g in range(G)], chunksize=10)
            per = {}
            for a in ("balanced", "nit", "lag", "station", "exploiter", "icm"):
                xs = [r["money"][r["lineup"].index(a)] for r in res]
                per[a] = dict(ev=st.mean(xs), sd=st.pstdev(xs),
                              first=sum(1 for r in res if r["winner"] == a) / len(res))
            H = sum(r["hands"] for r in res)
            R[label] = dict(per_arch=per,
                            spread=max(v["ev"] for v in per.values()) - min(v["ev"] for v in per.values()),
                            hands=st.mean(r["hands"] for r in res),
                            alive_at_end=st.mean(r["alive"] for r in res),
                            allin_pct=100 * sum(r["allin"] for r in res) / H,
                            showdown_pct=100 * sum(r["showdown"] for r in res) / H)
            print(f"{label} spread={R[label]['spread']:.2f} allin={R[label]['allin_pct']:.0f}% "
                  f"showdown={R[label]['showdown_pct']:.0f}% alive={R[label]['alive_at_end']:.1f}", flush=True)
            json.dump(R, open(out, "w"), indent=1, default=str)
    print("ALL DONE")

if __name__ == "__main__":
    main()
