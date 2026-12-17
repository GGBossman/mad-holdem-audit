# TeeML receipt verification — measured, not assumed

Status: **verified live 2026-12-11** on 0G mainnet through the router. This is the recipe that makes
a Mad Holdem turn provable end to end without Direct mode, a ledger deposit or an `app-sk` session.

## The rule

| Step | Rule |
|---|---|
| Canonical request | `json.dumps(obj, sort_keys=True, separators=(",",":"), ensure_ascii=False)` → UTF-8 → `sha256` |
| Canonical response | drop the `x_0g_trace` key, then the same canonicalisation → `sha256` |
| Signed text | `"<sha256(request) hex>:<sha256(response) hex>"`, lowercase hex, no `0x`, colon-joined |
| Signature | EIP-191 `personal_sign` over that text |
| Expected signer | `teeSigner` from `InferenceServing.getService(provider)` on 0G mainnet `0x47340d90…8d84` |

The broker sorts keys and compacts before hashing, so the operator may send any key order; the hash
always matches the **sorted-compact** form. This was the missing piece — 0G does not document it.

## Evidence (this session)

Four calls against `glm-5.3-flash`, provider `0x2161583F7Ba3A01C011987e418f8cE957649348c`,
signer `0x878d588e92abedE728fE6E76dd46C4d7d1626c96`:

| Input shape | reqHash | respHash | signer in `getService` |
|---|---|---|---|
| simple, `max_tokens: 8` | match | match | yes |
| multi-turn, Japanese + emoji, temperature 0.9, top_p 0.8, both penalties | match | match | yes |
| `stop` list, `temperature: 0`, `seed: 123456` | match | match | yes |
| control: keys sent in scrambled order | signed hash == sorted-compact | — | yes |

EIP-191 recovery returns exactly the on-chain `teeSigner`, not merely the address the provider
reports about itself.

## It is per-listing, so a preflight is mandatory

The rule is **not universal**. Two other TeeML listings failed both hash checks in the same session:

- `0gm-1.0` and `0gm-1.0-35b-a3b-sia` — the router seals 0GM requests (`zg-sig-v1/e2ee-ct`), so the
  enclave signs ciphertext, not our JSON.
- `glm-5.3` on `0xD179F4…` — matched neither hash (listing also flagged `is_healthy = false`).

Consequence: **never assume a listing is verifiable.** The operator runs a preflight before a table
is sealed — one cheap call through the exact path the game will use, then both hash checks and the
signer check. A listing that fails is refused; the table does not open. Record the result per
listing in the table's `additionalInfo`.

## What this proves, and what it does not

Proves, per turn:

- the enclave that produced the response is the provider's registered TEE signer;
- the request body the enclave saw is our canonical body — **including `model` and every sampling
  parameter**, because they are inside the object that was hashed;
- the response bytes are exactly what the enclave signed;
- combined with the hand root, that this move happened at this turn in this hand.

Does not prove:

- that the request contained only that seat's cards — that is F2, comparing the request's cards to
  `holeCards(hand, seat)`;
- anything about receipt expiry or domain separation (the signed text carries neither);
- signer stability across a table's life — pin per table and treat a rotation as a dead table.

## Operational notes

- The signature is fetched **directly from the provider**, not through the router:
  `GET <provider_url>/v1/proxy/signature/<ZG-Res-Key>?model=<model>`. Provider URL and signer come
  from `getService`.
- `verify_tee: true` returns a router boolean and no signature. Never treat it as proof.
- Provider capacity is real: three consecutive calls to the chosen `glm-5.3-flash` listing returned
  `429 model_overloaded` before succeeding on retry. The turn clock must survive a retry, and the
  retry-then-timeout path is already a leaf.
- If any hash check fails at runtime, **refuse to act**. A mismatch means the body we think we sent
  is not the body that was signed, and anchoring it would poison the hand root.

## Signer rotation — yes, and it is a normal operational event

`InferenceServing` (implementation `0xF028c2dAD7CccD6c385b573602C6358afEA48Ad5` behind beacon
`0xe7e9e873371cb1b42ae9e8cb3aa646324932243a`) exposes `acknowledgeTEESigner`, 
`revokeTEESignerAcknowledgement`, `addOrUpdateService`, and a dedicated rotation path
`setSpmlSigner` / `_rotateSpmlSigner` / `isSpmlSignerRetired`. 0G's own announcement states the
signing key is **generated inside the enclave at provider startup**. Therefore any CVM restart,
redeploy or migration produces a new key and a registry update.

Consequences for a table (15–30 minutes long):

- **Pin per table, never per season.** The signer is read from `getService` immediately before
  `seal`; a table never outlives the key it was sealed against.
- **A rotation mid-table cannot be followed.** There is no cryptographic continuity from an old
  enclave key to a new one — the old key is gone, so it cannot sign a handoff. The sound response is
  **abandon and refund** (`escape`), not signer substitution.
- **The operator chooses; the operator cannot substitute.** It picks the provider and signer at seal,
  and both are visible on chain, so a player can check them against 0G's registry. It must not be
  able to change the expectation after the fact, or "the operator says so" replaces the proof.
- If 0G exposes a validity window (`isSpmlSignerRetired` suggests historical signers are tracked),
  the contract could accept a retired-but-valid-at-block-N signer. That is the primitive worth asking
  for; today it is not needed because tables are short.

## Backup listings — measured

| Listing | reqHash | respHash | Verdict |
|---|---|---|---|
| `glm-5.3-flash` @ `0x2161…348c` | match | match | **primary** |
| `glm-5.3` @ `0xD179F4…e503` (TeeML, healthy) | **miss** | **miss** | **not a backup** — signature verifies to its registered signer, but the request hash does not reproduce, so content cannot be proven |
| `0gm-1.0`, `0gm-1.0-35b-a3b-sia` | miss | miss | router-sealed (`zg-sig-v1/e2ee-ct`); attributable, not reproducible |

There is currently **one** listable model that satisfies the rule. A second must be found by
preflight before it can be called a backup; until then an outage means pause → timeout leaves →
`escape`, not failover.

## The broker's float rewrite (measured 2026-12-13 — the last missing piece)

Re-checking the canonicalisation rule against a fresh receipt reproduced the response hash but
**missed the request hash**, and the difference is one character per number:

    we send      "temperature": 0.0        hash aaa72cce…
    it signs     "temperature": 0         hash 96e02684…   ← the receipt's text

The router re-marshals the body in Go before hashing it, and Go writes a float with no
fractional part as an integer. So **`0.0` → `0` and `1.0` → `1`**, shortening the body and
changing its sha256. Nothing else changed: 64 key subsets and every format variant (ASCII
escaping, separators, key order, extra provider keys, messages-only, wrapped) were tried first
and none matched until the float rule was applied.

Rule for the canonical request hash, complete:

1. take the body as a JSON object;
2. rewrite every float whose value is an integer as that integer (recursively, inside messages
   too);
3. `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` → UTF-8 → sha256.

Simplest way to avoid the rewrite entirely: **send integers.** A game's sampling parameters are
whole numbers anyway (`temperature: 0, top_p: 1, max_tokens: 1500`), and then the bytes we hash
are the bytes the broker hashes, with no rule to remember.

The response side is unchanged (`x_0g_trace` dropped, then the same canonicalisation).

## Runtime hazards, measured while proving a live receipt (2026-12-13)

Three things broke a real game lane that the format rules alone do not cover. All were found
by trying to prove an actual receipt, not by reading.

**1. `<angle-bracket>` tokens in a prompt break the hash.** A prompt containing
`MOVE|<kind>|<size>` produced a receipt whose request hash matched nothing we could construct;
the same prompt written `MOVE|k|s` matched byte-for-byte, twice, deterministically. The router
rewrites bracketed tokens before forwarding, so the enclave hashes a body we never sent. Any
prompt sent through this path must be plain text — no `<…>`.

**2. Floats with no fraction are rewritten** (`0.0` → `0`), per the section above. Send integers.

**3. Rate limits and cold starts are normal, not errors.** Measured on one pinned listing in
one session: `429 model_overloaded` ("retry in 30 seconds"), a 60s read timeout, then 41s and
23s successes for the same body. A turn-based game cannot treat these as model failures — a
retried turn is fine, a turn recorded as timed-out is a lost action. `ZeroGModel` now retries
8 times with 3–45s backoff, covering 429/5xx *and* transport timeouts.

Worst observed cost of one honest turn: ~41s wall. A 30-second turn clock (the contract cap)
would time that turn out; the deploy must either raise `turnSeconds` or accept that a slow
provider turn becomes a check/fold. That is a product decision, not a bug — but it must be
made with these numbers, not the 2.4s median the earlier probes reported.
