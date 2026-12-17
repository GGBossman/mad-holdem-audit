"""Sweep 2: settle the three format numbers the first sweep called into question.
KO bounty size x payout curve x horizon, mixed field, 900 games each."""
import json, sys, random, statistics as st, os
from multiprocessing import Pool
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poker_sim as S

def _init(): S.build_pre()

def job(a) -> dict:
    fmt, g = a
    lu = ["balanced", "nit", "lag", "station", "exploiter", "icm"][:]
    random.Random(g).shuffle(lu)
    r = S.play_game(lu, random.Random(900_000 + g), fmt)
    return dict(money=r["money"], lineup=lu, winner=lu[r["ranking"][0]], m=r["m"],
                pending=sum(1 for i in range(6) if r["ranking"][0] != r["ranking"][i] and False))

def main():
    out = sys.argv[1]; G = int(sys.argv[2]) if len(sys.argv) > 2 else 900
    base = S.FMT
    grid = []
    for ko in (0.0, 0.10, 0.30):
        for name, pay in (("50/30/20", [0.5, 0.3, 0.2]), ("60/30/10", [0.6, 0.3, 0.1]), ("WTA", [1.0])):
            for hands in (20, 30, 45):
                lv = [(10, 20, 0)] * 3
                if hands != 30:
                    step = hands // 3
                    lv = [(10, 20, 0), (20, 40, 5), (40, 80, 10)]
                grid.append((f"ko{ko}_p{name}_h{hands}", dict(base, ko_bounty=ko, payout=pay, hands=hands, blinds=lv)))
    R = {"G": G}
    with Pool(8, initializer=_init) as pool:
        for label, fmt in grid:
            res: list[dict] = pool.map(job, [(fmt, g) for g in range(G)], chunksize=10)
            per = {}
            for a in set(sum((r["lineup"] for r in res), [])):
                xs = [r["money"][r["lineup"].index(a)] for r in res]
                per[a] = dict(ev=st.mean(xs), sd=st.pstdev(xs),
                              first=sum(1 for r in res if r["winner"] == a) / len(res))
            ms = [r["m"] for r in res]
            H = sum(m["hands"] for m in ms)
            R[label] = dict(per_arch=per,
                            hands=H / len(ms),
                            showdown=100 * sum(m["showdowns"] for m in ms) / H,
                            allin=100 * sum(m["allins"] for m in ms) / H)
            print("done", label, flush=True)
            json.dump(R, open(out, "w"), indent=1, default=str)
    print("ALL DONE")

if __name__ == "__main__":
    main()
