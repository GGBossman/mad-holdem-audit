#!/usr/bin/env python3
"""Protected paths: a change to a guard needs an ADR in the same change (ADR-0005).

    python3 ci/protected.py <base-ref>

The cheapest way to turn a red gate green is to edit the gate. This refuses that move unless the
same change adds or edits an ADR explaining it — so weakening a guard is always a visible,
reviewable decision with a written reason, never a quiet side effect of making CI pass.
"""
import subprocess
import sys

PROTECTED = (
    "ci/gate.py",
    "ci/protected.py",
    "ci/spec-lock.json",
    ".github/workflows/",
    "tests/test_gate_catches_bugs.py",
    "docs/adr/",
)
ADR_DIR = "docs/adr/"


def changed(base):
    out = subprocess.run(["git", "diff", "--name-only", f"{base}...HEAD"],
                         capture_output=True, text=True, check=True).stdout
    return [line for line in out.splitlines() if line]


def main(argv):
    if len(argv) != 2:
        print("usage: ci/protected.py <base-ref>", file=sys.stderr)
        return 2
    files = changed(argv[1])
    touched = [f for f in files if f.startswith(PROTECTED) and not f.startswith(ADR_DIR)]
    adrs = [f for f in files if f.startswith(ADR_DIR) and f.endswith(".md")]
    if touched and not adrs:
        print("PROTECTED PATHS CHANGED WITHOUT AN ADR\n")
        for f in touched:
            print(f"  {f}")
        print("\n→ add or update an ADR under docs/adr/ saying why the guard changed.")
        print("  Changing a guard to make a red build pass is the move ADR-0005 forbids;")
        print("  if the guard was wrong, the ADR is where that is recorded.")
        return 1
    if touched:
        print(f"protected paths changed with ADR(s): {', '.join(adrs)}")
    else:
        print("no protected paths changed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
