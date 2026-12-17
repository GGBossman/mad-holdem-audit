// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test, console2} from "forge-std/Test.sol";
import {ReceiptVerifier} from "../../../contracts/ReceiptVerifier.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {MockRefereeTable} from "../../../contracts/mocks/MockRefereeTable.sol";
import {IPromptVault} from "../../../contracts/interfaces/Types.sol";

/// @dev A vault that does nothing. The parity test needs a real `PromptTable`, and the table's
///      constructor calls `VAULT.open`; the escrow is not under test here.
contract FlatVault is IPromptVault {
    function open(address, uint96, uint8) external {}
    function deposit(address) external {}
    function settle(address[] calldata, uint16[] calldata) external {}
    function release(address) external {}
    function confiscate(address) external {}
    function refund(address) external {}
    function escape(address) external {}
    function state(address) external pure returns (uint8) {
        return 0;
    }
}

/// @notice DELTA-1, lens 1: the signature scheme and the leaf preimage, `7eeaa0d..96984f6`.
///
///         Polarity (audit/PHASE1-SCOPE.md §3): every blocked attack is written with
///         `vm.expectRevert(<named error>)` and PASSES. The only tests allowed to fail are
///         `test_BUG_*`, and each one asserts the behaviour the invariant requires — so a failure
///         is the finding, and a pass would refute it.
///
///         Frame of reference: the verifier in every test is the production contract; the table is
///         `MockRefereeTable` (a chain-holder) except in the parity tests, which deploy the real
///         `PromptTable` and anchor a real hand through `act`.
contract Delta1Test is Test {
    // ---------------------------------------------------------------- actors and keys

    uint256 internal constant TEE_PK = 0xA11CE;
    uint256 internal constant FAKE_PK = 0xBAD5EED;
    address internal TEE;
    address internal FAKE;
    address internal OP = address(0xB0B);
    address internal PROVER = address(0x9A0B);
    address internal TREASURY = address(0x7EA5);

    // ---------------------------------------------------------------- fixed values

    bytes32 internal constant MODEL = keccak256("mock/policy-v1");
    bytes32 internal constant PARAMS = keccak256("{}");
    bytes32 internal constant SIG0 = keccak256("signature");

    uint16 internal constant HAND = 7;
    uint8 internal constant SEAT = 2;

    /// The Python construction (tests/audit/delta1/gen_vectors.py, which imports `pp-verify`):
    ///   reqHash = 0x1111..11, body = "MOVE|1|F\nparity", respHash = sha256(body)
    ///   digest  = 0x188c8df6a79f3efd509d107a9940c629b0b29227965a736e0c1ffd7381519035
    bytes32 internal constant PY_REQ =
        bytes32(0x1111111111111111111111111111111111111111111111111111111111111111);
    bytes internal constant PY_BODY = "MOVE|1|F\nparity";
    bytes32 internal constant PY_DIGEST =
        0x188c8df6a79f3efd509d107a9940c629b0b29227965a736e0c1ffd7381519035;

    /// `cast wallet sign --private-key 0x…A11CE "<reqHash>:<respHash>"` — alloy's EIP-191
    /// implementation, independent of both this test and the contract.
    bytes internal constant CAST_SIG =
        hex"07dbc5b15425c3ba6375af5bf8aef1a8a3c31d98ec4b623add19084aa330dc51181ea51d0a556352cc8f9e16d3e1d9954cbe0275c355663e70de22526c0f936c1c";

    uint256 internal constant SECP_N =
        0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141;

    // ---------------------------------------------------------------- fixtures

    ReceiptVerifier internal v;
    MockRefereeTable internal tbl;

    struct Turn {
        bytes32 reqHash;
        bytes32 respHash;
        uint16 turn;
        uint8 seat;
        uint8 kind;
        uint8 size;
        bytes32 sigHash;
    }

    function setUp() public {
        TEE = vm.addr(TEE_PK);
        FAKE = vm.addr(FAKE_PK);
        vm.deal(OP, 100 ether);
    }

    // ---------------------------------------------------------------- helpers

    function _fresh() internal {
        tbl = new MockRefereeTable();
        v = new ReceiptVerifier(address(tbl), TREASURY, TEE, 1 ether, 1 hours);
        vm.prank(OP);
        v.depositBond{value: 1 ether}();
    }

    function _hex64(bytes32 value) internal pure returns (string memory) {
        bytes memory alphabet = "0123456789abcdef";
        bytes memory out = new bytes(64);
        for (uint256 i = 0; i < 32; i++) {
            uint8 b = uint8(value[i]);
            out[i * 2] = alphabet[b >> 4];
            out[i * 2 + 1] = alphabet[b & 0x0f];
        }
        return string(out);
    }

    /// The contract's construction, re-implemented here only so a test can build the *wrong*
    /// variants (uppercase hex) that the contract must not accept.
    function _digestOfText(bytes memory text) internal pure returns (bytes32) {
        return keccak256(abi.encodePacked("\x19Ethereum Signed Message:\n129", text));
    }

    function _signedDigest(bytes32 reqHash, bytes32 respHash) internal pure returns (bytes32) {
        return _digestOfText(abi.encodePacked(_hex64(reqHash), ":", _hex64(respHash)));
    }

    function _sign(uint256 pk, bytes32 reqHash, bytes32 respHash) internal pure returns (bytes memory) {
        (uint8 sigV, bytes32 r, bytes32 s) = vm.sign(pk, _signedDigest(reqHash, respHash));
        return abi.encodePacked(r, s, sigV);
    }

    function _leaf(Turn memory t) internal pure returns (bytes32[] memory w) {
        w = new bytes32[](9);
        w[0] = t.reqHash;
        w[1] = t.respHash;
        w[2] = MODEL;
        w[3] = PARAMS;
        w[4] = bytes32(uint256(t.turn));
        w[5] = bytes32(uint256(t.seat));
        w[6] = bytes32(uint256(t.kind));
        w[7] = bytes32(uint256(t.size));
        w[8] = t.sigHash;
    }

    function _chain(bytes32[] memory w) internal pure returns (bytes32 c) {
        for (uint256 i = 0; i < w.length; i += 9) {
            c = keccak256(
                abi.encode(
                    c,
                    keccak256(
                        abi.encode(w[i], w[i + 1], w[i + 2], w[i + 3], w[i + 4], w[i + 5], w[i + 6], w[i + 7], w[i + 8])
                    )
                )
            );
        }
    }

    function _leaves(Turn[] memory ts) internal pure returns (bytes32[] memory out) {
        out = new bytes32[](ts.length * 9);
        for (uint256 i = 0; i < ts.length; i++) {
            bytes32[] memory one = _leaf(ts[i]);
            for (uint256 k = 0; k < 9; k++) out[i * 9 + k] = one[k];
        }
    }

    function _ev(bytes32[] memory w, bytes memory body, bytes memory sig) internal pure returns (bytes memory) {
        return abi.encode(w, body, sig);
    }

    /// Three honest turns whose response bodies all differ, so "the first leaf whose respHash
    /// matches" is unambiguous — the shape the production bundle has when the model varies its
    /// answer (and the shape the house tests use).
    function _honestHand() internal returns (Turn[] memory ts, bytes memory last) {
        ts = new Turn[](3);
        for (uint16 i = 0; i < 3; i++) {
            bytes memory body = abi.encodePacked("MOVE|3|2\nanswer-", vm.toString(uint256(i)));
            bytes32 resp = sha256(body);
            bytes32 req = bytes32(uint256(0xAA00 + i));
            bytes memory sig = _sign(TEE_PK, req, resp);
            ts[i] = Turn(req, resp, i + 1, SEAT, 3, 2, keccak256(sig));
            last = body;
        }
        tbl.setChain(HAND, _chain(_leaves(ts)));
    }

    // ================================================================================
    // 1. A stranger cannot slash an honest table (the retired F3 defect, R-01)
    // ================================================================================

    function test_01_strangerCannotSlashAnHonestTable() public {
        _fresh();
        (Turn[] memory ts, bytes memory body) = _honestHand();

        // The attacker signs the public 129-byte text with its own key: exactly what v1 accepted.
        bytes memory forged = _sign(FAKE_PK, ts[0].reqHash, ts[0].respHash);
        assertTrue(keccak256(forged) != ts[0].sigHash, "the forgery is not the anchored record");

        uint256 before = PROVER.balance;
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(3, HAND, _ev(_leaves(ts), body, forged));

        assertEq(v.bond(), 1 ether, "the honest bond is untouched");
        assertFalse(v.slashed(), "nothing was slashed");
        assertEq(tbl.fraudCalls(), 0, "the table was never told");
        assertEq(PROVER.balance, before, "the attacker paid gas and got nothing");
    }

    // ================================================================================
    // 2. The EIP-191 text is identical on both sides of the seam
    // ================================================================================

    /// The Python verifier's digest for ("0x1111…11", sha256("MOVE|1|F\nparity")) is embedded as a
    /// constant. Signing *that* digest and requiring the contract to accept the signature as the
    /// TEE's receipt proves the contract rebuilt the same 158 bytes: any divergence in case,
    /// `0x`, separator or length changes the digest, recovery returns a different address, and the
    /// slash succeeds instead of reverting `NoViolation`.
    function test_02_signedTextIsByteIdenticalToThePythonVerifier() public {
        _fresh();
        bytes32 resp = sha256(PY_BODY);
        (uint8 sigV, bytes32 r, bytes32 s) = vm.sign(TEE_PK, PY_DIGEST);
        bytes memory sig = abi.encodePacked(r, s, sigV);

        Turn[] memory ts = new Turn[](1);
        ts[0] = Turn(PY_REQ, resp, 1, SEAT, 1, 15, keccak256(sig));
        tbl.setChain(HAND, _chain(_leaves(ts)));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(3, HAND, _ev(_leaves(ts), PY_BODY, sig));
        assertEq(v.bond(), 1 ether, "the Python digest is the contract's digest");
    }

    /// The same receipt signed by alloy (`cast wallet sign`), not by this test's `vm.sign`. This is
    /// the third independent implementation in the chain (contract, Python, alloy).
    function test_03_alloySignedReceiptIsAccepted() public {
        _fresh();
        bytes32 resp = sha256(PY_BODY);
        Turn[] memory ts = new Turn[](1);
        ts[0] = Turn(PY_REQ, resp, 1, SEAT, 1, 15, keccak256(CAST_SIG));
        tbl.setChain(HAND, _chain(_leaves(ts)));

        assertEq(_recover(_signedDigest(PY_REQ, resp), CAST_SIG), TEE, "alloy's sig recovers to the TEE key");

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(3, HAND, _ev(_leaves(ts), PY_BODY, CAST_SIG));
    }

    /// A text that differs by case alone is not the receipt: the format is pinned, not "roughly
    /// the two hashes". (If the contract accepted either case, this signature would recover to the
    /// TEE and the slash would revert `NoViolation`.)
    function test_04_oneByteDivergenceInTheTextIsNotTheReceipt() public {
        _fresh();
        bytes32 resp = sha256(PY_BODY);
        bytes32 altReq = bytes32(0xABABABABABABABABABABABABABABABABABABABABABABABABABABABABABABABAB);
        bytes memory upper = bytes(_upperHex(altReq));
        bytes32 altDigest = _digestOfText(abi.encodePacked(upper, ":", _hex64(resp)));
        assertTrue(altDigest != _signedDigest(altReq, resp), "the uppercase text is a different digest");

        (uint8 sigV, bytes32 r, bytes32 s) = vm.sign(TEE_PK, altDigest);
        bytes memory sig = abi.encodePacked(r, s, sigV);

        Turn[] memory ts = new Turn[](1);
        ts[0] = Turn(altReq, resp, 1, SEAT, 1, 15, keccak256(sig));
        tbl.setChain(HAND, _chain(_leaves(ts)));

        vm.prank(PROVER);
        v.slash(3, HAND, _ev(_leaves(ts), PY_BODY, sig));
        assertEq(v.bond(), 0, "a signature over a one-byte-different text is not the TEE's receipt");
    }

    function _upperHex(bytes32 value) internal pure returns (string memory) {
        bytes memory lower = bytes(_hex64(value));
        for (uint256 i = 0; i < 64; i++) {
            if (lower[i] >= "a" && lower[i] <= "f") lower[i] = bytes1(uint8(lower[i]) - 32);
        }
        return string(lower);
    }

    // ================================================================================
    // 3. Malleability and signature-shape guards
    // ================================================================================

    function _oneLeafWith(bytes32 sigHash) internal returns (Turn[] memory ts, bytes memory body) {
        body = PY_BODY;
        ts = new Turn[](1);
        ts[0] = Turn(PY_REQ, sha256(body), 1, SEAT, 1, 15, sigHash);
        tbl.setChain(HAND, _chain(_leaves(ts)));
    }

    /// The malleable twin of a genuine receipt: `(r, N-s, 55-v)`. The anchored sigHash is the
    /// twin's, so the hash gate passes and the low-s guard is what has to catch it.
    function test_05_highSIsRejected() public {
        _fresh();
        bytes memory good = _sign(TEE_PK, PY_REQ, sha256(PY_BODY));
        (bytes32 r, bytes32 s, uint8 vv) = _split(good);
        bytes memory twin = abi.encodePacked(r, bytes32(SECP_N - uint256(s)), vv == 27 ? uint8(28) : uint8(27));

        (Turn[] memory ts, bytes memory body) = _oneLeafWith(keccak256(twin));
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadSig.selector);
        v.slash(3, HAND, _ev(_leaves(ts), body, twin));
        assertEq(v.bond(), 1 ether, "a high-s twin proves nothing");
    }

    function test_06_vOutside27And28IsRejected() public {
        _fresh();
        bytes memory good = _sign(TEE_PK, PY_REQ, sha256(PY_BODY));

        bytes memory v29 = good;
        v29[64] = bytes1(uint8(29));
        (Turn[] memory ts, bytes memory body) = _oneLeafWith(keccak256(v29));
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadSig.selector);
        v.slash(3, HAND, _ev(_leaves(ts), body, v29));

        // 2 is inside the `< 27` branch and normalises to 29, so it must still be refused.
        _fresh();
        bytes memory v2 = good;
        v2[64] = bytes1(uint8(2));
        (ts, body) = _oneLeafWith(keccak256(v2));
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadSig.selector);
        v.slash(3, HAND, _ev(_leaves(ts), body, v2));
    }

    function test_07_shortAndEmptySignaturesAreRejected() public {
        _fresh();
        bytes memory good = _sign(TEE_PK, PY_REQ, sha256(PY_BODY));
        bytes memory short = new bytes(64);
        for (uint256 i = 0; i < 64; i++) short[i] = good[i];

        (Turn[] memory ts, bytes memory body) = _oneLeafWith(keccak256(short));
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadSig.selector);
        v.slash(3, HAND, _ev(_leaves(ts), body, short));

        _fresh();
        (ts, body) = _oneLeafWith(keccak256(bytes("")));
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadSig.selector);
        v.slash(3, HAND, _ev(_leaves(ts), body, ""));
    }

    /// `v` of 0/1 is accepted and normalised to 27/28 (documented in `_recover`). This is not a
    /// malleability hole because `v` is not secret and the digest binds the content; the test pins
    /// the documented behaviour so a silent change is visible.
    function test_08_vOfZeroIsNormalisedNotRejected() public {
        _fresh();
        bytes memory good = _sign(TEE_PK, PY_REQ, sha256(PY_BODY));
        (bytes32 r, bytes32 s, uint8 vv) = _split(good);
        bytes memory bare = abi.encodePacked(r, s, uint8(vv - 27));

        Turn[] memory ts = new Turn[](1);
        ts[0] = Turn(PY_REQ, sha256(PY_BODY), 1, SEAT, 1, 15, keccak256(bare));
        tbl.setChain(HAND, _chain(_leaves(ts)));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(3, HAND, _ev(_leaves(ts), PY_BODY, bare));
    }

    /// The verifier is ECDSA-only: no EIP-1271. A signature "from a contract account" is just a
    /// signature that recovers to an EOA (or to nothing). With `TEE_SIGNER` set to an address that
    /// has code, no signature can ever be the TEE's — the deployment is dead, not exploitable by a
    /// stranger. Pinned here because the constructor does not reject it.
    function test_09_contractTeeSignerCannotBeSatisfied() public {
        tbl = new MockRefereeTable();
        address codeSigner = address(new FlatVault());
        assertGt(codeSigner.code.length, 0, "the signer has code");
        ReceiptVerifier c = new ReceiptVerifier(address(tbl), TREASURY, codeSigner, 1 ether, 1 hours);
        vm.prank(OP);
        c.depositBond{value: 1 ether}();

        bytes memory sig = _sign(TEE_PK, PY_REQ, sha256(PY_BODY));
        Turn[] memory ts = new Turn[](1);
        ts[0] = Turn(PY_REQ, sha256(PY_BODY), 1, SEAT, 1, 15, keccak256(sig));
        tbl.setChain(HAND, _chain(_leaves(ts)));

        vm.prank(PROVER);
        c.slash(3, HAND, _ev(_leaves(ts), PY_BODY, sig));
        assertEq(c.bond(), 0, "ecrecover can never return an address with code");
    }

    // ================================================================================
    // 4. Can one turn's signature be presented against another turn's leaf?
    // ================================================================================

    function test_10_signatureOverTurnACannotBeAnchoredToTurnB() public {
        _fresh();
        (Turn[] memory ts, bytes memory body) = _honestHand();
        // Turn 1's genuine receipt, offered as evidence about turn 2's leaf.
        bytes memory sig1 = _sign(TEE_PK, ts[0].reqHash, ts[0].respHash);

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(3, HAND, _ev(_leaves(ts), body, sig1));
        assertEq(v.bond(), 1 ether, "the sigHash word is what stops the substitution");
    }

    // ================================================================================
    // 5. Timeout leaves (kind 5, size 15, zero hashes, zero sigHash)
    // ================================================================================

    function _timeoutHand() internal returns (Turn[] memory ts) {
        ts = new Turn[](3);
        ts[0] = Turn(bytes32(uint256(0xA1)), sha256("MOVE|2|2\nplay-0"), 1, 2, 2, 2, SIG0);
        ts[1] = Turn(bytes32(0), bytes32(0), 2, 3, 5, 15, bytes32(0)); // a real timeout leaf
        ts[2] = Turn(bytes32(uint256(0xA2)), sha256("MOVE|1|1\nplay-2"), 3, 4, 1, 1, SIG0);
        tbl.setChain(HAND, _chain(_leaves(ts)));
    }

    function test_11_aTimeoutLeafCannotBecomeAPlayedTurn() public {
        _fresh();
        Turn[] memory ts = _timeoutHand();

        // Evidence that pretends a timeout was a played move: no leaf has the body's respHash (a
        // timeout anchored zero), so class 4 has nothing to compare and class 3 has no signature.
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadBody.selector);
        v.slash(4, HAND, _ev(_leaves(ts), "MOVE|3|1\nnot-in-the-record", ""));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(3, HAND, _ev(_leaves(ts), "MOVE|3|1\nnot-in-the-record", ""));
        assertEq(v.bond(), 1 ether, "a timeout is not a signable turn");
    }

    /// The other direction: a played turn relabelled as a timeout in the leaf, to dodge the MOVE
    /// comparison. The response body is still the played one, so F4 compares the body's prefix to
    /// the leaf's recorded (5, 15) and the relabel is itself the violation.
    function test_12_playedTurnRelabelledAsTimeoutStillSlashes() public {
        _fresh();
        bytes memory body = "MOVE|4|3\nraise-all-in";
        bytes32 resp = sha256(body);
        bytes memory sig = _sign(TEE_PK, PY_REQ, resp);
        Turn[] memory ts = new Turn[](2);
        ts[0] = Turn(PY_REQ, resp, 1, SEAT, 5, 15, bytes32(0)); // claims "timed out"
        ts[1] = Turn(bytes32(uint256(0xB0)), sha256("MOVE|1|F\ncheck"), 2, SEAT + 1, 1, 15, SIG0);
        tbl.setChain(HAND, _chain(_leaves(ts)));

        vm.prank(PROVER);
        v.slash(4, HAND, _ev(_leaves(ts), body, sig));
        assertEq(v.bond(), 0, "the leaf says timeout, the response says raise: F4 fires");
    }

    // ================================================================================
    // 6. Leaf parity: the real table's `_apply` vs the real verifier's `_requireChain`
    // ================================================================================

    /// No mock table, no hand-written leaf: a real `PromptTable` deals hand 1 and six turns are
    /// anchored through `act`; the verifier is deployed against that table and handed the nine
    /// words rebuilt from the same `(reqHash, respHash, kind, size, sigHash)` with `uint16 turn`
    /// and `uint8 seat/kind/size`. If any width or the word order differed, `_requireChain` would
    /// revert `BadRecord`; a `NoViolation` means the chain matched and the class check ran.
    function test_13_leafParityBetweenTheRealTableAndTheRealVerifier() public {
        FlatVault vault = new FlatVault();
        PromptTable t = new PromptTable(
            address(0xdead),
            address(vault),
            address(this),
            address(0xBEEF),
            TEE,
            0, // free table: `seal()` skips the bond read
            0,
            30,
            3600,
            keccak256("model"),
            keccak256("{}"),
            keccak256("canon"),
            keccak256("salt")
        );

        bytes32 model = keccak256("model");
        for (uint8 i = 0; i < 6; i++) {
            address w = address(uint160(0x4000 + i));
            uint256 secret = 2000 + i;
            vm.prank(w);
            t.register(
                PromptTable.Commit({
                    promptHash: keccak256(abi.encode("prompt", i)),
                    modelId: model,
                    paramsHash: keccak256("{}"),
                    canonVersion: keccak256("canon"),
                    promptLen: 400,
                    secretCommit: keccak256(abi.encode(secret))
                }),
                "fp"
            );
            vm.prank(w);
            t.revealSecret(secret);
        }
        vm.setBlockhash(block.number - 1, keccak256("seed"));
        vm.roll(block.number + 1);
        vm.setBlockhash(block.number - 1, keccak256("seed"));
        t.seal();
        t.startHand();

        bytes32[] memory words = new bytes32[](6 * 9);
        uint8[] memory seats = new uint8[](6);
        bytes[] memory bodies = new bytes[](6);
        uint256 n;
        while (t.inProgress() && n < 10) {
            uint8 actor = t.liveActor();
            bytes memory body = n == 0 ? bytes("MOVE|2|F\nfirst") : abi.encodePacked("MOVE|0|F\nfold-", vm.toString(n));
            uint8 kind = n == 0 ? uint8(2) : uint8(0);
            // The table's own turn counter, read before the act: `_apply` records turn+1.
            uint16 turn = t.turnIndex() + 1;
            t.act(kind, 15, bytes32(uint256(0xC0 + n)), sha256(body), bytes32(uint256(0x5E6 + n)));
            seats[n] = actor;
            bodies[n] = body;

            bytes32[] memory one = new bytes32[](9);
            one[0] = bytes32(uint256(0xC0 + n));
            one[1] = sha256(body);
            one[2] = t.MODEL_ID();
            one[3] = t.PARAMS_HASH();
            one[4] = bytes32(uint256(turn));
            one[5] = bytes32(uint256(actor));
            one[6] = bytes32(uint256(kind));
            one[7] = bytes32(uint256(15));
            one[8] = bytes32(uint256(0x5E6 + n));
            for (uint256 k = 0; k < 9; k++) words[n * 9 + k] = one[k];
            n++;
        }
        assertGt(n, 4, "the hand produced several turns");
        assertFalse(t.inProgress(), "the hand ended (all but one seat folded)");

        bytes32 anchored = t.receiptChainOf(1);
        assertTrue(anchored != bytes32(0), "hand 1 is anchored");
        assertEq(_chain(words), anchored, "the rebuilt nine-word chain is the anchored root");

        ReceiptVerifier rv = new ReceiptVerifier(address(t), TREASURY, TEE, 1 ether, 1 hours);
        vm.prank(OP);
        rv.depositBond{value: 1 ether}();

        // Turn 1's body identifies turn 1's leaf: kind 2 / size 15 in both. A width or order
        // mismatch upstream of the class check would surface as BadRecord instead.
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        rv.slash(4, 1, _ev(words, bodies[0], ""));
        assertEq(rv.bond(), 1 ether, "the production pair agrees on the preimage");
    }

    /// The zero-padding is load-bearing: the turn word with a dirty high bit is a different leaf,
    /// and the honest root (built by the table from a canonical `uint16`) cannot be reproduced.
    function test_14_dirtyHighBitsInTheTurnWordBreakTheRoot() public {
        _fresh();
        (Turn[] memory ts,) = _honestHand();
        bytes32[] memory w = _leaves(ts);
        bytes32 honest = tbl.receiptChainOf(HAND);

        w[4] = bytes32(uint256(1) | (uint256(1) << 64));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, HAND, _ev(w, "MOVE|3|2\nanswer-0", ""));
        assertEq(tbl.receiptChainOf(HAND), honest, "the root did not move");
    }

    function test_15_relabelledSeatIsADifferentRecord() public {
        _fresh();
        (Turn[] memory ts,) = _honestHand();
        bytes32[] memory w = _leaves(ts);
        w[5] = bytes32(uint256(SEAT + 1));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(2, HAND, _ev(w, "MOVE|3|2\nanswer-0", ""));
    }

    // ================================================================================
    // FINDINGS — each asserts the invariant; a failure is the finding
    // ================================================================================

    /// D1-1 (High). Invariant violated: *a non-timeout leaf can only be anchored by an operator
    /// that can be slashed for a response the TEE never signed.* `act` accepts any `sigHash`, and
    /// `_checkSigner` requires `keccak256(sig) == sigHash` **before** it checks that `sig` is a
    /// signature at all. An operator that anchors `keccak256("x")` (a one-byte preimage) makes F3
    /// permanently unprovable: the only `sig` that passes the hash gate is 1 byte, so `_recover`
    /// reverts `BadSig` and the bond survives. Because the operator also authors the response
    /// body, F4's prefix comparison is self-consistent. Value at risk: the table bond
    /// (REQUIRED_BOND_WEI, 0.006 ETH in the shipped deploy) and the escrow it underwrites
    /// (ENTRY_FEE × 6 = $6). Same root cause as register row R-05.
    function test_BUG_unanchoredSigHashMakesF3Inert() public {
        _fresh();
        bytes32 resp = sha256(PY_BODY);
        bytes memory junk = "x";
        Turn[] memory ts = new Turn[](1);
        // Body and move agree (kind 1 / size 15 is exactly "MOVE|1|F"), so F4 has nothing to see.
        ts[0] = Turn(PY_REQ, resp, 1, SEAT, 1, 15, keccak256(junk));
        tbl.setChain(HAND, _chain(_leaves(ts)));

        (bool ok, bytes memory ret) = address(v).call(
            abi.encodeWithSignature("slash(uint8,uint16,bytes)", uint8(3), HAND, _ev(_leaves(ts), PY_BODY, junk))
        );
        if (!ok) console2.logBytes(ret);

        assertEq(
            v.bond(),
            0,
            "F3 must be provable for a leaf whose sigHash is not a signature: otherwise the anchor proves nothing"
        );
    }

    /// D1-2 (Medium). Invariant violated: *a leaf's anchored signature and recorded move can be
    /// checked against the body they claim.* `_checkSigner` and `_checkMove` pick "the leaf the
    /// body identifies" by `respHash` alone and return at the **first** match. Two leaves in one
    /// hand can share a `respHash` — the table accepts any pair the operator gives it, and the
    /// signed text has no hand/turn/seat, so one genuine receipt may be anchored twice. The second
    /// leaf then carries a signature over a different digest and a move that disagrees with the
    /// body, and both classes return `NoViolation` on the honest first leaf.
    /// Value at risk: the bond (an F3/F4 fraud becomes unprovable and `settle()` still pays).
    function test_BUG_duplicateResponseHashHidesTheSecondLeaf() public {
        _fresh();
        bytes memory body = "MOVE|1|F\nsame answer twice";
        bytes32 resp = sha256(body);
        bytes32 req1 = bytes32(uint256(0xD1));
        bytes32 req2 = bytes32(uint256(0xD2));
        bytes memory sig = _sign(TEE_PK, req1, resp); // a genuine receipt for turn 1 only

        Turn[] memory ts = new Turn[](2);
        ts[0] = Turn(req1, resp, 1, SEAT, 1, 15, keccak256(sig)); // honest: check/15
        ts[1] = Turn(req2, resp, 2, SEAT + 1, 4, 3, keccak256(sig)); // reused sig, raise/third
        tbl.setChain(HAND, _chain(_leaves(ts)));

        // Class 4: turn 2's recorded (4,3) contradicts the body's "MOVE|1|F".
        (bool ok4, bytes memory ret4) = address(v).call(
            abi.encodeWithSignature("slash(uint8,uint16,bytes)", uint8(4), HAND, _ev(_leaves(ts), body, sig))
        );
        if (!ok4) console2.logBytes(ret4);

        // Class 3: turn 2's signature was made over (req1, resp), not (req2, resp).
        (bool ok3, bytes memory ret3) = address(v).call(
            abi.encodeWithSignature("slash(uint8,uint16,bytes)", uint8(3), HAND, _ev(_leaves(ts), body, sig))
        );
        if (!ok3) console2.logBytes(ret3);

        assertEq(v.bond(), 0, "the second leaf's relabelled move and borrowed signature must be provable");
    }

    // ---------------------------------------------------------------- local recovery

    function _split(bytes memory sig) internal pure returns (bytes32 r, bytes32 s, uint8 vv) {
        assembly {
            r := mload(add(sig, 0x20))
            s := mload(add(sig, 0x40))
            vv := byte(0, mload(add(sig, 0x60)))
        }
    }

    function _recover(bytes32 digest, bytes memory sig) internal pure returns (address) {
        (bytes32 r, bytes32 s, uint8 vv) = _split(sig);
        return ecrecover(digest, vv, r, s);
    }
}
