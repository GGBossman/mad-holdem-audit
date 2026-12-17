"""Sanity checks: chip conservation, money zero-sum, no crashes across random lineups."""
import random, sys
sys.path.insert(0, __file__.rsplit("/", 1)[0])
import poker_sim as S

S.build_pre()
rng = random.Random(1)
names = list(S.ARCH)
for g in range(300):
    lineup = [rng.choice(names) for _ in range(6)]
    r = S.play_game(lineup, rng)
    assert sum(r["chips"]) == 6 * S.FMT["stack"], (g, sum(r["chips"]))
    assert abs(sum(r["money"])) < 1e-9, sum(r["money"])
    assert sorted(r["ranking"]) == list(range(6))
print("300 games OK: chips conserved, money zero-sum, rankings complete")
