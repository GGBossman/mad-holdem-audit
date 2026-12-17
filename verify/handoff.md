# handoff (human-only, newest first)

## H-02 Redeploy the fixed contracts to Galileo (after the fix batch merges) — needs gas
CANRAISE-1, AUD2-02 and the turn-clock floor change PromptTable bytecode, so the live table
`0x73aAfAD03Ddc22eb904b9f472F75c2Fe1941e109` is the OLD code. A redeploy needs testnet 0G
(wallet held ~0.14 0G on 12-15). Top up the burner, then the exact deploy command will be written here
once the merge commit exists. Optional for the audit itself: the auditor reviews source at the tag.

## H-01 Freeze: tag the audit commit (after fixes + docs land)
Will be filled with the exact `git tag -a v0.9.0-audit <sha> -m ...` command once the merged tree is
green on all three commands. Nothing to do yet.

## Decided (no action)
- D1-1 / R-05 accepted permanently (2026-12-15T15:22Z, decisions.md D-V02). Do not re-raise.
