# Gas cost per table: 0G vs Base (measured 2026-12-14, 22:30 HKT)

Gas units are identical on both chains (same EVM bytecode, `evm_version = cancun`). A 45-hand
table is **83,068,739 gas over 702 transactions** (mock 45-hand e2e at 789bdd2, deploy + seats +
runner). So cost = gas x gas price x token price.

## Inputs (all read live today)

| Chain | Chain id | Gas price actually paid | Source |
|---|---|---|---|
| Base mainnet | 8453 | median 0.0123 gwei (15 txs, latest block); quoted 0.0060 | `eth_getTransactionReceipt.effectiveGasPrice` |
| Base Sepolia | 84532 | quoted 0.006 gwei; L1 data fee ~6e-12 ETH per tx | `GasPriceOracle.getL1Fee` |
| 0G mainnet | 16661 | p10/p50/p90 **4 / 4 / 5 gwei** (30 txs over 222 blocks, 1.7 s blocks) | `tx.gasPrice` |
| 0G Galileo testnet | 16602 | **100 gwei minimum tip enforced** (`eth_gasPrice` says 2000) | a 4-gwei tx was rejected `-32003 priority fee below minimum 100000000000`; a 100-gwei tx mined, fee 0.0021 0G |

Prices (CoinGecko, same minute): ETH $1,454.47; 0G $0.0787 (market cap $49.4M, all-time high $7.05).

## Cost of one 45-hand table

| Chain | Native per table | USD per table | USD per seat |
|---|---|---|---|
| Base mainnet (paid median) | 0.00102 ETH | **$1.49** | $0.25 |
| Base mainnet (quoted) | 0.00050 ETH | $0.73 | $0.12 |
| 0G mainnet (paid median, 4 gwei) | 0.332 0G | **$0.026** | $0.004 |
| 0G mainnet (p90, 5 gwei) | 0.415 0G | $0.033 | $0.005 |
| 0G Galileo testnet (100 gwei floor) | 8.31 0G | (testnet) | |

At today's prices 0G mainnet gas is **~28-57x cheaper per table than Base**. Break-even: 0G would
have to trade at **~$4.47** (at 4 gwei) to cost what Base costs today. At its all-time high ($7.05)
a table would be ~$2.34.

## What the price does not settle

- **Gas price is set by token holders on 0G, by demand on Base.** The 4-gwei floor on 0G mainnet is
  a validator minimum; if it rises with the token, the advantage shrinks. Base's fee rises with
  congestion, not token price.
- **Escrow token.** The vault escrows an ERC-20 (USDC on Base). Whether a liquid, canonical USDC
  exists on 0G mainnet is not checked here; without one, entry fees need a bridge or a different
  asset.
- **The bond is in the native token.** `REQUIRED_BOND_WEI` is wei of the chain's coin, so on 0G the
  operator's bond moves with 0G's price, and the floor (`MIN_BOND_WEI = 0.001`) is 0.001 0G
  (~$0.00008) unless redeployed with a different constant.
- **Inference already runs on 0G**, so an all-0G deployment removes one chain from the operator's
  stack; that is an operations argument, not a gas one.

## Testnet compatibility (checked, not yet deployed)

- 0G Galileo executes Cancun opcodes PUSH0, TSTORE/TLOAD, MCOPY and BLOBBASEFEE (`eth_call` probes).
- Runtime sizes fit the 24,576-byte limit: PromptTable 20,864, ReceiptVerifier 8,677,
  PromptVault 7,200, HandEval 2,662. Block gas limit 36M.
- A full 45-hand game at the 100-gwei floor needs ~8.3 0G; the testnet wallet holds 90.2 0G.
- `e2e/run_e2e.py` sets `maxPriorityFeePerGas = min(max_priority_fee, gas_price)` = 2000 gwei on
  Galileo, i.e. ~166 0G per game, more than the wallet holds. A live 0G run needs a priority-fee
  flag first.
