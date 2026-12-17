# ADR-0019 — The bundle is published, and the on-chain ref is checked against it

**Status:** accepted · 2026-12-15

## Context

`anchorHand(hand, bundleRef)` stores `keccak256` of the hand's bundle file, and `settle()` refuses a
hand with no ref, because "the bundle was never published" otherwise has no on-chain referent
(R-05). On 2026-12-15 we found that nothing had ever published the file the ref named, and nothing
had ever recomputed the ref:

- `publish.py` did not exist; the runner wrote `hand-NN.bundle.json` into the run's artifacts
  directory and stopped there.
- `pp-verify` never read `bundleRef`. It rebuilds each hand's chain from the bodies it is handed
  (a flattened `bodies.json`), which is not the file, so it could not check the ref even in
  principle.
- The indexer had a `bundles` table with a `cid` column and **no writer**, and served no route that
  mentioned a bundle.

The result: a stranger could read a 32-byte commitment on chain and had no way to obtain the bytes
it committed to. The product's central claim — *anyone can verify afterwards* — was unfulfillable
not because the cryptography was wrong but because nobody had built the post office.

A live check confirmed the refs themselves were fine: comparing all 45 anchored refs of the
2026-12-14 Galileo table against the files on disk returned **45/45 matching**, so the defect was
publication and verification, not anchoring.

## Decision

1. **`bundleRef` stays `keccak256(file bytes)`.** No contract change, no spec change, and the 45
   refs already anchored stay correct. The ref is a content address; the hash function was never
   the problem.
2. **`publish.py` publishes the files at settlement, one upload per hand, and writes a manifest.**
   Settlement rather than hand-end because prompts publish at settlement (decision 2026-12-12) and
   the bundle carries the prompts; publishing at hand end would publish every strategy mid-game.
   The prover's window is unaffected: the bond cannot leave before
   `max(DISPUTE_WINDOW, FRAUD_WINDOW)`, which is 7 days after settlement.
3. **The manifest is the mapping, and it is not trusted.** 0G Storage's id for a file is a merkle
   root, which is not derivable from keccak256, so the resolver needs a mapping. `publish.py
   verify` re-downloads every root and recomputes the ref, and the read API serves a *locator*, not
   bytes. Anyone who fetches the bytes can hash them against the chain's own ref, so a lying
   resolver, a corrupted replica or a substituted file is caught by the person asking — the resolver
   never has to be trusted, which is why anyone may run one.
4. **Storage is 0G Storage (v1, on-chain, paid in 0G gas), with the operator's disk as the permanent
   copy.** Measured: a 519 KB 45-hand table bundle uploaded in 7.2 s and downloaded byte-identically
   with every chunk validated; ~0.00165 0G (≈$0.00013) per table at 0G mainnet's 4 gwei median. 0G
   Storage has no expiry — durability comes from PoRA paying miners to keep replicas — so it is
   long-lived, but the *guarantee* is the dispute window, not permanence. Nothing on chain reads the
   ref after the bond is gone.
5. **A narrative mirror is unnecessary and was rejected.** IPFS pinning requires a signup with a
   500-file free cap (one 45-hand table is 45 files); a public GitHub mirror requires a second public
   repository. 0G Storage is public, already paid for, and the ecosystem we are on.

## Consequences

- **The failure mode is now visible instead of silent.** `publish.py refs` compares the chain to the
  files and fails closed; `publish.py verify` fails on stored bytes that do not hash to the anchor; a
  hand whose upload failed is recorded as an error and reported as NOT resolvable, so a gap in a
  paid table's record is a named number rather than a hope.
- **Publishing is resumable.** An existing manifest suppresses a hand whose recorded ref still
  matches, so a batch that died at hand 24 does not re-upload 23 files. This was exercised for real:
  a batch stopped at hand 24 when the testnet wallet ran out of gas, and the re-run skipped all 23.
- **Withholding remains an accepted limit, and the reason is in the incentive.** The operator is the
  party who could cheat and the party holding the bundle, so a dishonest operator can still withhold
  it and make a slash impossible. That is R-05, already accepted: the operator earns the same escrow
  whoever wins, so the best cheat (a cheaper model) saves under $0.09 of inference while a caught
  fault costs the bond plus the refunded escrow. Publication buys the *honest* operator's ability to
  prove the game, which is the product claim; it does not add on-chain enforcement against a
  dishonest one, and ADR-0017 forbids buying that with more contract code.
- **A table published after `settleAbandoned` publishes nothing**, because the payers were already
  refunded and there is no bond left to collect against. Stated here so it is not rediscovered.
- **The 12-14 Galileo table remains partly unpublished** (23 of 45 hands) because the testnet wallet
  held 0.1443 0G when the batch reached hand 24. Its manifest records the 22 failures explicitly.
  See `docs/0G-INFRA-ISSUES.md` #1.
