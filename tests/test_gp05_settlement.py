#!/usr/bin/env python3
"""GP-05 — settlement, held operator payout and refunds.

Proves: a 45-hand game settles, the whole escrow is named to the operator (no player split), the
vault credits nothing until its fraud window has passed and then releases the gross less the fee, a
confiscation inside the window refunds the payers, settling twice reverts, settling early reverts, a
voided hand returns contributions, and the vault's own suite covers the fee split, pull payments,
the permissionless escape and refund paths, and the constructor guards.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _forge import report, run  # noqa: E402

TESTS = (
    "testFullGameReachesSettlement"
    "|testSettleBeforeHorizonReverts"
    "|testOnlyTheRefereeCanVoidAHandAndContributionsComeBack"
    "|testVoidOnAClosedHandReverts"
)


def main() -> int:
    codes = [
        run("tests/contracts/PromptTableFlow.t.sol", TESTS),
        run("tests/contracts/Vault.t.sol"),
        run("tests/contracts/HeldPayout.t.sol"),
    ]
    return report("GP-05 settlement", codes)


if __name__ == "__main__":
    sys.exit(main())
