"""Sweep 5: stack depth. The tension the blind test exposed — more pressure buys prompt signal
but kills seats, and a six-prompt product cannot afford to have four prompts eliminated early.
Hands fixed at 45 with the 3-level ladder; vary starting stack."""
import json, sys, random, statistics as st, os
from multiprocessing import Pool
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poker_sim as S
from run_blind_pressure import schedule

def _init(): S.build_pre()

def job(a) -> dict:
    fmt, g = a
    lu = ["balanced", "nit", "lag", "station", "exploiter", "icm"][:]
    random.Random(g).shuffle(lu)
    r = S.play_game(lu, random.Random(3_100_000 + g), fmt)
    return dict(money=r["money"], lineup=lu, winner=lu[r["ranking"][0]],
                alive=sum(1 for c in r["chips"] if c > 0),
                allin=r["m"]["allins"], showdown=r["m"]["showdowns"], hands=r["m"]["hands"])

def main():
    out = sys.argv[1]; G = int(sys.argv[2]) if len(sys.argv) > 2 else 1200
    cells = []
    for stack in (1000, 1500, 2500, 4000):
        for hands in (30, 45):
            cells.append((f"s{stack}_h{hands}_L3",
                          dict(S.FMT, hands=hands, stack=stack, blinds=schedule(hands, 3),
                               ko_bounty=0.0, payout=[0.6, 0.3, 0.1])))
    R = {"G": G}
    with Pool(8, initializer=_init) as pool:
        for label, fmt in cells:
            res: list[dict] = pool.map(job, [(fmt, g) for g in range(G)], chunksize=10)
            per = {}
            for a in ("balanced", "nit", "lag", "station", "exploiter", "icm"):
                xs = [r["money"][r["lineup"].index(a)] for r in res]
                per[a] = dict(ev=st.mean(xs), sd=st.pstdev(xs),
                              first=sum(1 for r in res if r["winner"] == a) / len(res))
            H = sum(r["hands"] for r in res)
            spread = (max(v["ev"] for v in per.values()) - min(v["ev"] for v in per.values()))
            sd = st.mean(v["sd"] for v in per.values())
            R[label] = dict(per_arch=per, spread=spread, sd_mean=sd, signal=spread / sd,
                            alive_at_end=st.mean(r["alive"] for r in res),
                            allin_pct=100 * sum(r["allin"] for r in res) / H,
                            showdown_pct=100 * sum(r["showdown"] for r in res) / H,
                            hands=st.mean(r["hands"] for r in res))
            print(f"{label} spread={spread:.2f} sd={sd:.2f} signal={spread/sd:.2f} "
                  f"alive={R[label]['alive_at_end']:.1f} allin={R[label]['allin_pct']:.0f}% "
                  f"showdown={R[label]['showdown_pct']:.0f}%", flush=True)
            json.dump(R, open(out, "w"), indent=1, default=str)
    print("ALL DONE")

if __name__ == "__main__":
    main()
