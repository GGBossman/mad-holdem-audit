#!/usr/bin/env python3
"""GP-01 — seat registration and commitment lock.

Proves: six seats each commit prompt_hash, model_id, sampling params and canonicalizer_version;
the profile is identical across seats or registration reverts; a seat cannot register twice; the
prompt cap is exactly 6,000 characters; and a paid table escrows one entry fee per seat.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _forge import report, run  # noqa: E402

TESTS = (
    "testRegistrationCommitsAllFiveFields"
    "|testSeventhSeatReverts"
    "|testDuplicateWalletReverts"
    "|testProfileMismatchReverts"
    "|testPromptAtTheCapIsAcceptedAndOneOverReverts"
    "|testDuplicateSecretCommitmentReverts"
)


def main() -> int:
    code = run("tests/contracts/PromptTableFlow.t.sol", TESTS)
    return report("GP-01 registration", [code])


if __name__ == "__main__":
    sys.exit(main())
