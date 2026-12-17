# 0G infrastructure issues — record for the 0G team

Kept so the issues can be handed to 0G with evidence rather than described from memory. Each entry
is what we ran, what came back, what it cost us, and the smallest change that would fix it.

Environment: Mad Holdem testnet work. Chain **0G Galileo, id 16602**, RPC
`https://evmrpc-testnet.0g.ai`, storage indexer `https://indexer-storage-testnet-turbo.0g.ai`,
storage Flow contract `0x22E03a6A89B950F1c82ec5e74F8eCa321a105296`, client
`0g-storage-client` v1.3.0 (`go install github.com/0gfoundation/0g-storage-client@latest`).

---

## 1. Testnet gas cannot fund one real game (blocking, open)

**What we ran.** A real 45-hand table with real TeeML receipts, then publication of its 45 hand
bundles to 0G Storage. Yesterday's balance was 90.22 0G. By the time publication reached hand 24 the
wallet held **0.1443 0G** and every further upload reverted.

**Costs measured.**

| Action | Gas | Paid at Galileo's quoted price |
|---|---|---|
| One storage upload of a 140 KB bundle | 395,717 | **0.79 0G** |
| One live 3-hand game (deploy + seats + play + slash) | 57.06M / 74 txs | ~5.8 0G at a 100 gwei tip |
| Publication of one table (45 uploads) | ~17.8M | **~35 0G** |

The live 45-hand game's own gas total was never recorded: that run errored at the slash step (the
prover wallet was funded 0 0G), so `run.json` has no gas fields. The 45-hand figure we do have is
**83,068,739 gas** for a mock 45-hand game (`docs/CHAIN-GAS-COMPARISON.md`), which at the quoted
price is ~66 0G.

**Why that is wrong.** The same upload on 0G mainnet at its 4 gwei median costs 0.0016 0G. Galileo
charges **500× more than mainnet for the same work**, because of the two issues below. The faucet
drips 0.1 0G/day, so a testnet table that costs 35 0G is not fundable from the faucet at all.

**Ask.** Either a testnet gas grant for contract+storage testing (we need ~50 0G per full-table
run), or fix #2 and #3 so the same run costs ~2 0G.

---

## 2. `eth_gasPrice` quotes 20× the enforced floor (open)

`eth_gasPrice` returns **2000 gwei** (`0x1d1a94a2007`). A transaction at 4 gwei is rejected
`-32003 priority fee below minimum 100000000000` — so the real floor is **100 gwei**, 20× below the
quote. Any client that trusts the standard quote overpays 20×, silently. This is the single largest
cost multiplier in #1.

**Ask.** Either quote the floor, or document that clients must cap the tip on Galileo. (We cap it
for our own transactions; `0g-storage-client` has `--max-gas-price`, but it prints
`gasPrice="<nil>"` and appears not to apply the cap — see #4.)

---

## 3. Gas is billed on the LIMIT, not the amount used (open)

Recorded by the 12-14 live Galileo run: every receipt in that game shows
`gasUsed / gasLimit == 0.800` exactly. A flat 3,000,000-gas limit on a seat transaction was billed
2,400,000 gas; with estimated limits the same live 3-hand game's setup dropped from **52.4M to 11.2M
gas**.

**Evidence.** `measurements/galileo-live-2026-12-14/` (README "Gas finding", and
`setup-txs-flat-3M-limit.json` — rows of `[block, sender, purpose, gasUsed, fee]`).

**Ask.** Bill `gasUsed` as every other EVM chain does, or document the 80%-of-limit rule — it is
invisible in `eth_estimateGas` and costs 2.5× on any over-estimate.

---

## 4. Insufficient balance is reported as `execution reverted` (open, cost us a wrong diagnosis)

With 0.1443 0G in the wallet, an upload needing ~0.79 0G returns:

```
Failed to submit log entry: Failed to send transaction to append log entry:
failed to send transaction: execution reverted
```

`execution reverted` is the message for a *contract* rejection. A balance problem should say
`insufficient funds`. We spent time auditing the Flow contract and the fee calculation before
checking the balance, because the error pointed at the contract and not at the wallet.

Related: `eth_estimateGas` with `{"from": <funded account>, "to": <contract>, "value": 0x0}` also
returns `{"code":3,"message":"execution reverted"}` — correct in principle (empty calldata hits the
fallback) but indistinguishable from the balance case above.

**Ask.** Return `-32000 insufficient funds` (or include the wallet balance and the required amount)
when the account cannot pay; keep `execution reverted` for actual contract reverts.

---

## 5. Intermittent `502 backend unavailable` on the testnet RPC (open, transient)

Two consecutive calls failed at 18:39 HKT on 2026-12-15, ~25 s apart:

```
eth_getBalance            -> backend unavailable   (HTTP 502)
0g-storage-client chainId  -> Failed to get chain ID from blockchain node:
                              failed after 5 retries: 502 backend unavailable
```

The same calls succeeded ~5 minutes later, and `eth_blockNumber` was healthy throughout the
following probe (6/6 at 200). It is a real, recurring flap rather than a one-off, and it silently
fails a whole batch job.

**Ask.** If the public testnet RPC is best-effort, say so and publish a recommended endpoint; we
would use a third-party RPC for anything longer than a smoke test.

---

## 6. `0g-storage-client` ignores `--max-gas-price` (open, low)

```
--max-gas-price 100000000000
...
Set tx params   gasPrice="<nil>"
```

The flag is accepted and the transaction still goes out at the node's quoted price. Impact is the
20× overpayment in #2 on every upload.

**Ask.** Honour the flag, or fail loudly when it cannot be applied.

---

## 7. `0g-storage-client` has no published release binaries (open, low)

`https://api.github.com/repos/0gfoundation/0g-storage-client/releases/latest` reports `v1.3.0` with
an **empty asset list**, and the documented asset names
(`0g-storage-client-linux-amd64`, `..._v1.3.0_linux_amd64.tar.gz`) all 404. `go install` works, but
it needs a Go toolchain on the box — a bare Python environment cannot publish at all.

**Ask.** Attach the linux/amd64 binary to the release.

---

## 8. The Python storage SDK is an incomplete port (open, low)

`pip install 0g-storage-sdk` (0.4.0) installs top-level modules named `core`, `contracts`, `utils`,
`models` — they collide with any project that has those names. `ZgFile.from_file_path()` returns a
`ZgFile` while the TS SDK returns a tuple, `ZgFile` has **no `merkle_root()` method at all**, and
`Uploader.new_uploader_from_indexer_nodes` is marked "Phase 7 / placeholder". We could not upload
with it and used the Go client.

**Ask.** Publish the port as `0g_storage_sdk`, or state that it is unfinished and point users at the
Go client / TS SDK.

---

## 9. 0G Storage v2 accounts are not self-serve (open, informational)

`@0glabs/0g-storage-v2-ts-sdk` bills a registered account in USD, requires a bound email, and on
testnet "0G funds the account: send your 0G contact the `accountId`". There is no self-serve top-up.
For a project that already pays for inference through the router, a storage key cannot be issued
without a human on the 0G side.

**Ask.** Self-serve testnet funding for a v2 account, or document that v1 (on-chain, pay your own
gas) is the supported route for teams.

---

## What working well, so it is not lost in the list

- The v1 upload/download path is correct and fast: a 519 KB table bundle uploaded in **7.2 s**,
  downloaded byte-identically, with every chunk validated. A 140 KB bundle round-tripped in 5.5 s.
- Cost on 0G **mainnet** is excellent: ~0.00165 0G (≈$0.00013) per 45-hand table at the 4 gwei
  median, i.e. ~$0.13 per 1,000 tables. Nothing about the economics is a problem except Galileo's
  testnet pricing.
- The storage indexer and node set were reliable; every failure we saw was gas price, billing or
  error reporting — not data loss or a missing file.
