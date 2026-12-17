#!/usr/bin/env python3
"""GP-08 — deterministic timeout and round advance.

Proves: the timeout folds when facing a bet and checks when it is free, the same public state always
produces the same timeout action, nothing can time out before the deadline, an action after the
deadline is rejected, and the round only advances when the betting round is genuinely complete.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _forge import report, run  # noqa: E402

TESTS = (
    "testTimeoutChecksWhenFree"
    "|testTimeoutFoldsFacingABet"
    "|testTimeoutCannotBeCalledEarly"
    "|testActAfterDeadlineReverts"
    "|testBigBlindOption"
    "|testRaiseWithNoBetIsIllegal"
)


def main() -> int:
    code = run("tests/contracts/PromptTableRules.t.sol", TESTS)
    return report("GP-08 timeout", [code])


if __name__ == "__main__":
    sys.exit(main())
