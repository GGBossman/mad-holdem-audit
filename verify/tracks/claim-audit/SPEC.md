# claim-audit SPEC

Goal: one CLAIM-MATRIX.tsv row per closure claim in every register; each reproduced on HEAD or demoted.

## Step A: inventory (read-only, no runs)
Output: `tracks/claim-audit/evidence/claims-inventory.tsv`, tab-separated, header:
`claim_id	finding_id	register	locator	severity	claim_kind	claim	commit_claimed	named_proof	pre_fix_commit`
- claim_id CA-0001.. ; register = repo-relative path ; locator = L<line>
- severity as the register states it: Critical|High|Medium|Low|Info|unstated (never infer upward)
- claim_kind: FIXED | CLOSED | REMOVED | ACCEPTED (closed by decision, e.g. ADR-0017) | OPEN-RESIDUAL | GUARD-EXISTS (ADR/BUILD-SPEC asserts a guard or test exists)
- named_proof: the test file / test name / command the text cites, else `none`
- one row per (finding, register occurrence); the same finding in 2 registers = 2 rows

## Step B: reproduce, severity band at a time (Critical -> Info), max 2 children
Append CLAIM-MATRIX.tsv: finding_id register severity claim commit_claimed verified_on result reproduce_cmd evidence_path reopened_by note
- result in HOLDS | HOLDS-WEAK | OPEN | CANNOT-TEST | REMOVED
- evidence under tracks/claim-audit/evidence/<finding_id>/ (HEAD run + pre-fix run)
- pre-fix: `git worktree add ~/.hermes/cache/scratch/mh-wt-<sha> <pre-fix-sha>`, run the same test there (copy the HEAD test in if newer than the fix). Passes on both -> HOLDS-WEAK.
- read the test SETUP: state-manufacturing tests and test_repro_* / test_BUG_* never count as proof
- ACCEPTED rows: verify the stated premise against HEAD source (grep/forge evidence); true -> HOLDS, false -> OPEN

## Gate G1
Every inventory row has a matrix row; every non-CANNOT-TEST row has an existing evidence_path containing its command; parent re-runs 5 random HOLDS rows.
