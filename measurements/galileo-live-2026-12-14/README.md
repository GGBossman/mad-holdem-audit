# Live 45-hand game on 0G Galileo (chain 16602), 2026-12-14

All in 0G, no USD: entry fee 1 0G/seat in W0G, bond 6 0G native (= the six deposits).
Subsidised testnet ticket (--allow-subsidised-table); real cost is ~3.85 0G/seat.

- Table  0x73aAfAD03Ddc22eb904b9f472F75c2Fe1941e109 (first code at block 70919997)
- Verifier 0x14a9999C9d10c861c48BD160d52cA175c1E007Fe, vault 0xc12AF7818dA00379904615e6781685fcC89Baa21
- Model: real 0G TeeML receipts, provider 0x2161583F7Ba3A01C011987e418f8cE957649348c, max_tokens 2500
- 45 hands, 399 turns with a body; fraud planted at hand 7 turn 1 (F4)

## Results
- pp-verify against live Galileo (`pp-verify.log`): 11 PASS, 1 FAIL MOVE = the planted fraud only.
  VIEW_ROOT 16,204 field comparisons; SIGNER 399 receipts recover TEE_SIGNER 0x878d…6c96.
- game.log ends in a Traceback AFTER `runner: done`: the prover burner was funded 0 0G under
  `--seat-eth 0`. Fixed in run_e2e.py; the slash was then run by `slash_live.py` (the same code path),
  from a freshly created stranger wallet: tx 53be7ad794f9cecdd05af672cbd2fcb521af7b29bc94a870b71f5437f58f5c1f,
  571,543 gas. Bond 6.0 0G forfeited, `slashed()` true.
- Vault escrow after the slash: confiscated=true, total=0, released=false. Each of the 6 seats then
  called `withdraw()` and unwrapped W0G: 6.00 0G of entry fees refunded.

## Gas finding
0G Galileo bills 80% of the gas LIMIT, not the gas used: every receipt in this game shows
gasUsed/gasLimit = 0.800 (setup-txs-flat-3M-limit.json). The flat 3M limit on seat txs cost 2.4M gas
each, 43.2M of a 56.7M setup. With estimated limits, a live Galileo 3-hand game's setup dropped
from 52.4M to 11.2M gas (in line with the local fork's 10.8M).
