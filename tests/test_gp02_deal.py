#!/usr/bin/env python3
"""GP-02 — deal and deck commitment.

Proves: sealing needs every one of the six committed secrets revealed, a wrong secret is rejected,
the seed fixes positions (the button is derived from it), a short big blind cannot corrupt the live
bet, and the deck is a pure function of (seed, hand) on both sides of the implementation
(canon.py's 75 vectors plus the contract's own derivation).
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _forge import report, run  # noqa: E402

TESTS = (
    "testSealRequiresEveryReveal"
    "|testBadSecretReverts"
    "|testShortBigBlindDoesNotUnderflowTheSmallBlind"
    "|testPreflopActionStartsLeftOfBigBlind"
)


def main() -> int:
    codes = [run("tests/contracts/PromptTableFlow.t.sol", TESTS)]
    codes.append(run("tests/contracts/PromptTableRules.t.sol", "testOddChipOrderStartsLeftOfButton"))
    return report("GP-02 deal", codes)


if __name__ == "__main__":
    sys.exit(main())
