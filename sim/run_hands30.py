"""Sweep 6: 45 hands (FORMAT v1 locked) vs 30 hands, at the locked 2,500 stack.

Two things this script does that the earlier sweeps did not:
  * honours `level_hands` (the engine hard-codes `h // 10`; a patched copy of play_game reads
    fmt["level_hands"], so the 45-hand cell really escalates at 15/30 as the concept table says)
  * counts decisions per game (= model calls = turns), which is what prices wall time.

    sim/.venv/bin/python sim/run_hands30.py sim/hands30.json 1200
"""
import inspect, json, os, random, statistics as st, sys
from multiprocessing import Pool
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poker_sim as S

_src = inspect.getsource(S.play_game).replace("h // 10", "h // fmt.get('level_hands', 10)")
assert "level_hands" in _src, "patch did not apply"
exec(_src, S.__dict__)  # replaces S.play_game in the engine's own namespace

_calls = [0]
_decide = S.decide
def _counting_decide(*a, **k):
    _calls[0] += 1
    return _decide(*a, **k)
S.decide = _counting_decide

L = S.FMT_V1_LOCKED
CELLS = {
    "h45_locked": dict(L),                                   # 3 levels x 15 hands
    "h30_lv10": dict(L, hands=30, level_hands=10),           # same 3 levels, 10 hands each
    "h30_lv10_s2000": dict(L, hands=30, level_hands=10, stack=2000),  # 30 hands, 40bb deep
    "h30_flat_lv15": dict(L, hands=30, level_hands=15),      # cut the last level instead
}
ARCH = ("balanced", "nit", "lag", "station", "exploiter", "icm")

def _init(): S.build_pre()

def job(a) -> dict:
    fmt, g = a
    lu = list(ARCH); random.Random(g).shuffle(lu)
    _calls[0] = 0
    r = S.play_game(lu, random.Random(2_500_000 + g), fmt)
    return dict(money=r["money"], lineup=lu, winner=lu[r["ranking"][0]], hands=r["m"]["hands"],
                alive=sum(1 for c in r["chips"] if c > 0), allin=r["m"]["allins"],
                showdown=r["m"]["showdowns"], leads=r["m"]["lead_changes"], calls=_calls[0])

def main():
    out = sys.argv[1]; G = int(sys.argv[2]) if len(sys.argv) > 2 else 1200
    R = {"G": G, "formats": {k: {kk: vv for kk, vv in v.items()} for k, v in CELLS.items()}}
    with Pool(8, initializer=_init) as pool:
        for label, fmt in CELLS.items():
            res: list[dict] = pool.map(job, [(fmt, g) for g in range(G)], chunksize=10)
            per = {}
            for a in ARCH:
                xs = [r["money"][r["lineup"].index(a)] for r in res]
                per[a] = dict(ev=st.mean(xs), sd=st.pstdev(xs), se=st.pstdev(xs) / len(xs) ** .5,
                              first=sum(r["winner"] == a for r in res) / len(res))
            H = sum(r["hands"] for r in res)
            calls = [r["calls"] for r in res]
            R[label] = dict(
                per_arch=per,
                spread=max(v["ev"] for v in per.values()) - min(v["ev"] for v in per.values()),
                hands=st.mean(r["hands"] for r in res),
                ended_early_pct=100 * sum(r["hands"] < fmt["hands"] for r in res) / len(res),
                alive_at_end=st.mean(r["alive"] for r in res),
                allin_pct=100 * sum(r["allin"] for r in res) / H,
                showdown_pct=100 * sum(r["showdown"] for r in res) / H,
                lead_changes=st.mean(r["leads"] for r in res),
                calls_mean=st.mean(calls), calls_p90=sorted(calls)[int(.9 * len(calls))],
                calls_max=max(calls))
            c = R[label]
            print(f"{label:16s} spread={c['spread']:.2f} hands={c['hands']:.1f} early={c['ended_early_pct']:.0f}% "
                  f"alive={c['alive_at_end']:.2f} allin={c['allin_pct']:.0f}% sd={c['showdown_pct']:.0f}% "
                  f"leads={c['lead_changes']:.1f} calls={c['calls_mean']:.0f}/p90 {c['calls_p90']}", flush=True)
            print("   " + "  ".join(f"{a} {v['ev']:+.2f}±{v['se']:.2f} ({100*v['first']:.0f}%)"
                                    for a, v in per.items()), flush=True)
            json.dump(R, open(out, "w"), indent=1, default=str)
    print("ALL DONE")

if __name__ == "__main__":
    main()
