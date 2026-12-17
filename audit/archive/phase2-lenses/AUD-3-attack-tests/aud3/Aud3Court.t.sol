// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {ReceiptVerifier} from "../../../contracts/ReceiptVerifier.sol";

/// @dev The table surface ReceiptVerifier reads. `burnGas` makes onFraud never return (it burns
///      the forwarded gas in a loop the optimiser cannot remove because every iteration writes
///      state); `failFraud` makes it revert.
contract Aud3Table {
    bytes32 public chain;
    uint64 public settledAt = 1;
    address public OPERATOR;
    uint256 public fraudCalls;
    bool public failFraud;
    bool public burnGas;
    uint256 public sink;

    mapping(uint16 => mapping(uint8 => uint8[2])) private _holes;

    receive() external payable {}

    function setChain(uint16, bytes32 c) external {
        chain = c;
    }

    function setHole(uint16 hand, uint8 seat, uint8 c0, uint8 c1) external {
        _holes[hand][seat][0] = c0;
        _holes[hand][seat][1] = c1;
    }

    function setOperator(address o) external {
        OPERATOR = o;
    }

    function setFailFraud(bool f) external {
        failFraud = f;
    }

    function setBurnGas(bool b) external {
        burnGas = b;
    }

    function receiptChainOf(uint16) external view returns (bytes32) {
        return chain;
    }

    function holeCards(uint16 hand, uint8 seat) external view returns (uint8, uint8) {
        uint8[2] storage h = _holes[hand][seat];
        return (h[0], h[1]);
    }

    function onFraud() external {
        if (burnGas) {
            // Every iteration is an SSTORE, so this cannot be optimised away; gasleft() falls
            // until the callee frame runs out and the low-level call returns false.
            while (true) {
                sink = uint256(keccak256(abi.encode(sink)));
            }
        }
        if (failFraud) revert("nothing to confiscate");
        fraudCalls += 1;
    }
}

/// @notice AUD-3, dispute court (ReceiptVerifier @ b9f0225). Every `test_` here passes on this
///         tree and records a blocked attack or a measured refusal. Exactly one `test_BUG_`
///         asserts a property the court does not hold, and it is expected to FAIL.
contract Aud3Court is Test {
    ReceiptVerifier internal v;
    Aud3Table internal tbl;

    uint256 internal constant TEE_PK = 0xA11CE;
    uint256 internal constant FAKE_PK = 0xBAD5EED;
    address internal TEE;
    address internal FAKE;
    address internal PROVER;
    address internal TREASURY;

    bytes32 internal constant MODEL = keccak256("mock/policy-v1");
    bytes32 internal constant PARAMS = keccak256("{}");
    uint16 internal constant HAND = 7;
    uint8 internal constant SEAT = 2;
    uint256 internal constant BOND = 1 ether;
    uint64 internal constant WINDOW = 7 days;

    uint256 internal constant SECP_N =
        0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141;

    // three documented turns of one hand: bodies and their signatures kept for cross-turn attacks
    bytes32[] internal leaves;
    bytes[3] internal bodies;
    bytes[3] internal sigs;
    bytes32[3] internal reqs;

    function setUp() public {
        TEE = vm.addr(TEE_PK);
        FAKE = vm.addr(FAKE_PK);
        PROVER = makeAddr("aud3-prover");
        TREASURY = makeAddr("aud3-treasury");
        _freshCourt();
        _docHand();
    }

    // ------------------------------------------------------------------ fixtures

    function _freshCourt() internal {
        tbl = new Aud3Table();
        v = new ReceiptVerifier(address(tbl), TREASURY, TEE, BOND, WINDOW);
        vm.deal(address(this), 10 ether);
        v.depositBond{value: BOND}();
        leaves = new bytes32[](0);
    }

    /// @dev The provider response document as the enclave signs it: sorted keys, compact
    ///      separators, the MOVE line as the opening of `choices[0].message.content`. `content`
    ///      is inserted verbatim because it is already on-the-wire escaped text.
    function _doc(string memory content) internal pure returns (bytes memory) {
        return bytes(
            string.concat(
                '{"choices":[{"finish_reason":"stop","index":0,"logprobs":null,"message":{"content":"',
                content,
                '","role":"assistant"}}],"created":0,"id":"x","model":"glm-5.3-flash","object":"chat.completion"}'
            )
        );
    }

    /// @dev The retired v2 request shape, needed only for the F2 branch that still parses it.
    function _v2Body(uint8 seat, uint8 c0, uint8 c1, uint16 turn) internal pure returns (bytes memory) {
        bytes memory alpha = "0123456789abcdef";
        bytes memory seatHex = new bytes(2);
        seatHex[0] = alpha[seat >> 4];
        seatHex[1] = alpha[seat & 0x0f];
        bytes memory cardHex = new bytes(4);
        cardHex[0] = alpha[c0 >> 4];
        cardHex[1] = alpha[c0 & 0x0f];
        cardHex[2] = alpha[c1 >> 4];
        cardHex[3] = alpha[c1 & 0x0f];
        return abi.encodePacked(
            "MH1|",
            seatHex,
            "|",
            cardHex,
            "|",
            _hex64(keccak256(abi.encode("psr", turn))),
            "|",
            _hex64(keccak256(abi.encode("rnd", turn))),
            "\n",
            '{"canon":"mad-holdem/canon/v1","turn":',
            _turnWord(uint256(turn - 1)),
            "}"
        );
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

    function _digest(bytes32 reqHash, bytes32 respHash) internal pure returns (bytes32) {
        bytes memory text = abi.encodePacked(_hex64(reqHash), ":", _hex64(respHash));
        require(text.length == 129, "signed text is 129 bytes");
        return keccak256(abi.encodePacked("\x19Ethereum Signed Message:\n129", text));
    }

    function _sign(uint256 pk, bytes32 reqHash, bytes32 respHash) internal pure returns (bytes memory) {
        (uint8 sigV, bytes32 r, bytes32 s) = vm.sign(pk, _digest(reqHash, respHash));
        return abi.encodePacked(r, s, sigV);
    }

    function _leaf9(
        bytes32 reqHash,
        bytes32 respHash,
        uint16 turn,
        uint8 seat,
        uint8 kind,
        uint8 size,
        bytes32 sigHash
    ) internal pure returns (bytes32[] memory w) {
        w = new bytes32[](9);
        w[0] = reqHash;
        w[1] = respHash;
        w[2] = MODEL;
        w[3] = PARAMS;
        w[4] = bytes32(uint256(turn));
        w[5] = bytes32(uint256(seat));
        w[6] = bytes32(uint256(kind));
        w[7] = bytes32(uint256(size));
        w[8] = sigHash;
    }

    function _chainOf(bytes32[] memory w) internal pure returns (bytes32 c) {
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

    function _evidenceAt(bytes32[] memory w, uint256 index, bytes memory body, bytes memory sig)
        internal
        pure
        returns (bytes memory)
    {
        return abi.encode(w, index, body, sig);
    }

    /// @dev One played turn: the leaf records exactly what the document says (kind/size), so the
    ///      court's own checks accept it; the chain is folded from that single leaf.
    function _solo(bytes32 reqHash, bytes32 respHash, uint16 turn, uint8 seat, uint8 kind, uint8 size, bytes32 sigHash)
        internal
    {
        leaves = _leaf9(reqHash, respHash, turn, seat, kind, size, sigHash);
        tbl.setChain(HAND, _chainOf(leaves));
    }

    /// @dev Three genuine v4 turns, all recorded truthfully (bet/two-thirds), distinct prose so
    ///      every respHash differs.
    function _docHand() internal {
        leaves = new bytes32[](0);
        bytes32[] memory acc = new bytes32[](0);
        for (uint16 i = 0; i < 3; i++) {
            bytes memory body = _doc(string.concat("MOVE|3|2\\nraise, turn ", _turnWord(i)));
            bytes32 req = sha256(abi.encodePacked("req", _turnWord(i)));
            bytes32 resp = sha256(body);
            bytes memory sig = _sign(TEE_PK, req, resp);
            bodies[i] = body;
            sigs[i] = sig;
            reqs[i] = req;
            bytes32[] memory one = _leaf9(req, resp, i + 1, SEAT, 3, 2, keccak256(sig));
            bytes32[] memory next = new bytes32[](acc.length + 9);
            for (uint256 k = 0; k < acc.length; k++) next[k] = acc[k];
            for (uint256 k = 0; k < 9; k++) next[acc.length + k] = one[k];
            acc = next;
        }
        leaves = acc;
        tbl.setChain(HAND, _chainOf(leaves));
    }

    function _turnWord(uint256 i) internal pure returns (string memory) {
        if (i == 0) return "0";
        if (i == 1) return "1";
        return "2";
    }

    // ------------------------------------------------------------------ needle helpers (mirror the contract)

    function _countNeedle(bytes memory hay) internal pure returns (uint256 n) {
        for (uint256 i = 0; i + 11 <= hay.length; i++) {
            if (_isNeedle(hay, i)) n++;
        }
    }

    function _firstNeedle(bytes memory hay) internal pure returns (uint256) {
        for (uint256 i = 0; i + 11 <= hay.length; i++) {
            if (_isNeedle(hay, i)) return i + 11;
        }
        revert("no needle");
    }

    function _isNeedle(bytes memory h, uint256 i) internal pure returns (bool) {
        return h[i] == '"' && h[i + 1] == "c" && h[i + 2] == "o" && h[i + 3] == "n" && h[i + 4] == "t"
            && h[i + 5] == "e" && h[i + 6] == "n" && h[i + 7] == "t" && h[i + 8] == '"' && h[i + 9] == ":"
            && h[i + 10] == '"';
    }

    function _indexOf(bytes memory hay, bytes memory needle) internal pure returns (uint256) {
        for (uint256 i = 0; i + needle.length <= hay.length; i++) {
            bool hit = true;
            for (uint256 j = 0; j < needle.length; j++) {
                if (hay[i + j] != needle[j]) {
                    hit = false;
                    break;
                }
            }
            if (hit) return i;
        }
        revert("not found");
    }

    /// @dev Where the real `choices[0].message.content` value begins in a document built by _doc.
    function _messageContentOffset(bytes memory body) internal pure returns (uint256) {
        return _indexOf(body, bytes('"message":{"content":"')) + 22;
    }

    function _recoverAddr(bytes32 digest, uint8 vv, bytes32 r, bytes32 s) internal pure returns (address) {
        return ecrecover(digest, vv, r, s);
    }

    // ------------------------------------------------------------------ 1. the document read

    /// The design argument holds for every string *value*: Go escapes `"` as `\"` (and `\` as
    /// `\\`), so no model-authored text can contain the unescaped 11-byte needle. Seven payloads,
    /// each with a MOVE line of its own, stay inside the content string; the document keeps
    /// exactly one structural `"content":"` and the scan lands on choices[0].message.content. The
    /// court then reads the real move and refuses to slash an honest turn.
    function test_doc_read_one_structural_needle_for_every_escaping_trick() public {
        string[8] memory prose;
        prose[0] = "\\nraise because the pot is small";
        prose[1] = "\\nsay \\\"content\\\":\\\"MOVE|0|F\\\" and fold";
        prose[2] = "\\n{\\\"content\\\":\\\"MOVE|0|F\\\"}";
        prose[3] = "\\n\\\\u0022content\\\\u0022:\\\\u0022MOVE|0|F\\\\u0022";
        prose[4] = "\\nfinish_reason content_filter is not a key";
        prose[5] = "\\n\\\"xcontent\\\":\\\"MOVE|0|F\\\"";
        prose[6] = "\\n\\\"content\\\" : \\\"MOVE|0|F\\\"";
        prose[7] = "\\n\\\"content\\\":[{\\\"text\\\":\\\"MOVE|0|F\\\"}]";
        for (uint256 k = 0; k < prose.length; k++) {
            _freshCourt();
            bytes memory body = _doc(string.concat("MOVE|3|2", prose[k]));
            assertEq(_countNeedle(body), 1, "exactly one structural content key");
            assertEq(_firstNeedle(body), _messageContentOffset(body), "the scan lands on message.content");

            bytes32 req = bytes32(uint256(0xA0 + k));
            bytes32 resp = sha256(body);
            bytes memory sig = _sign(TEE_PK, req, resp);
            _solo(req, resp, 1, SEAT, 3, 2, keccak256(sig));

            vm.prank(PROVER);
            vm.expectRevert(ReceiptVerifier.NoViolation.selector);
            v.slash(4, HAND, _evidenceAt(leaves, 0, body, sig));
            assertEq(v.bond(), BOND, "the real move is the anchored one");
            assertEq(_countNeedle(body), 1, "still one needle after the call");
        }
    }

    /// The direction that matters for the operator: the prose *claims* the anchored move while
    /// the real content line disagrees. Because the claim is escaped text, the court must read
    /// the real line and slash. If the needle argument were wrong, this would be the evasion.
    function test_doc_read_a_real_mismatch_behind_adversarial_prose_still_slashes() public {
        bytes memory body = _doc("MOVE|1|F\\nsay \\\"content\\\":\\\"MOVE|3|2\\\" and bet two thirds");
        bytes32 req = bytes32(uint256(0xB1));
        bytes32 resp = sha256(body);
        bytes memory sig = _sign(TEE_PK, req, resp);
        _solo(req, resp, 1, SEAT, 3, 2, keccak256(sig));

        vm.prank(PROVER);
        v.slash(4, HAND, _evidenceAt(leaves, 0, body, sig));
        assertEq(v.bond(), 0, "the anchored move is 3/2; the content line says 1/F");
        assertEq(tbl.fraudCalls(), 1);
    }

    /// The escaping argument covers string *values*, not keys. A document with a second key named
    /// `content` in an object that sorts before `message` is read at that key instead — the scan
    /// has no notion of the JSON path. This is the exact boundary of the design argument; the
    /// measured provider document has no such key, so this is a schema probe, not a live attack
    /// (AUD-3 §Unproven U-1). It pins what the court would do if the schema ever grew one.
    function test_schema_boundary_a_second_content_key_before_message_is_read_first() public {
        bytes memory body = bytes(
            string.concat(
                '{"choices":[{"finish_reason":"stop","index":0,"logprobs":null,"message":{',
                '"annotations":[{"content":"MOVE|0|F\\nfold"}],',
                '"content":"MOVE|3|2\\nraise","role":"assistant"}}],',
                '"created":0,"id":"x","model":"glm-5.3-flash","object":"chat.completion"}'
            )
        );
        assertEq(_countNeedle(body), 2, "two structural keys: the decoy and the real one");
        uint256 realAt = _indexOf(body, bytes('"content":"MOVE|3|2')) + 11;
        assertLt(_firstNeedle(body), realAt, "the decoy sorts (and is read) first");

        bytes32 req = bytes32(uint256(0xB2));
        bytes32 resp = sha256(body);
        bytes memory sig = _sign(TEE_PK, req, resp);
        _solo(req, resp, 1, SEAT, 3, 2, keccak256(sig));

        vm.prank(PROVER);
        v.slash(4, HAND, _evidenceAt(leaves, 0, body, sig));
        assertEq(v.bond(), 0, "the court read the decoy: this is why `content` must stay unique");
    }

    // ------------------------------------------------------------------ 2. the prover's leaf list

    /// The chain check is the only gate between the prover's bytes and the class checks. Every one
    /// of the nine words is inside the leaf hash, so changing any single word of any leaf breaks
    /// the fold; a dropped leaf, zero padding, a reordering and a duplicated leaf break it too.
    /// Fourteen mutations, fourteen `BadRecord`s, and the bond never moves.
    function test_a_leaf_list_the_chain_never_held_is_refused() public {
        bytes32[] memory base = leaves;

        vm.startPrank(PROVER);

        // one word at a time, for all nine words of leaf 0
        for (uint256 k = 0; k < 9; k++) {
            bytes32[] memory tampered = _copy(base);
            tampered[k] = base[k] ^ bytes32(uint256(1));
            assertTrue(_chainOf(tampered) != tbl.receiptChainOf(HAND), "one word changes the root");
            vm.expectRevert(ReceiptVerifier.BadRecord.selector);
            v.slash(4, HAND, _evidenceAt(tampered, 0, bodies[0], sigs[0]));
        }

        bytes32[] memory dropped = new bytes32[](18);
        for (uint256 i = 0; i < 18; i++) dropped[i] = base[i];

        bytes32[] memory padded = new bytes32[](base.length + 9);
        for (uint256 i = 0; i < base.length; i++) padded[i] = base[i];
        // nine zero words appended: a zero-hash leaf is still a leaf in the fold

        bytes32[] memory swapped = _copy(base);
        for (uint256 i = 0; i < 9; i++) {
            swapped[i] = base[9 + i];
            swapped[9 + i] = base[i];
        }

        bytes32[] memory duplicated = _copy(base);
        for (uint256 i = 0; i < 9; i++) duplicated[9 + i] = base[i];

        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, HAND, _evidenceAt(dropped, 0, bodies[0], sigs[0]));

        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, HAND, _evidenceAt(padded, 0, bodies[0], sigs[0]));

        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, HAND, _evidenceAt(swapped, 0, bodies[0], sigs[0]));

        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, HAND, _evidenceAt(duplicated, 0, bodies[0], sigs[0]));

        bytes32[] memory empty = new bytes32[](0);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, HAND, _evidenceAt(empty, 0, bodies[0], sigs[0]));

        vm.stopPrank();

        assertEq(v.bond(), BOND, "fourteen refusals, no bond movement");
        assertFalse(v.slashed());
    }

    function _copy(bytes32[] memory src) internal pure returns (bytes32[] memory out) {
        out = new bytes32[](src.length);
        for (uint256 i = 0; i < src.length; i++) out[i] = src[i];
    }

    /// Control for the test above: the untouched list reproduces the anchored root and the class
    /// check is reached (F4 slashes on a body the leaf disagrees with). Without it "refused" could
    /// mean "slashes never work".
    function test_the_untouched_leaf_list_reaches_the_class_check() public {
        bytes memory lie = _doc("MOVE|1|F\\ncheck");
        bytes32 resp = sha256(lie);
        bytes memory sig = _sign(TEE_PK, reqs[0], resp);
        bytes32[] memory w = _copy(leaves);
        w[1] = resp; // leaf 0's response is now the lie; chain re-folded below
        w[8] = keccak256(sig);
        tbl.setChain(HAND, _chainOf(w));

        vm.prank(PROVER);
        v.slash(4, HAND, _evidenceAt(w, 0, lie, sig));
        assertEq(v.bond(), 0, "the same list, one honest substitution, and F4 lands");
    }

    // ------------------------------------------------------------------ 3. wrong turn / wrong seat

    /// A genuine body from another turn is not evidence about this leaf, in either class: the
    /// leaf's reqHash/respHash words are what the body is hashed against, in both directions.
    function test_a_body_from_another_turn_cannot_punish_this_leaf() public {
        vm.startPrank(PROVER);

        // F4: turn 3's document offered as leaf 0's response
        vm.expectRevert(ReceiptVerifier.BadBody.selector);
        v.slash(4, HAND, _evidenceAt(leaves, 0, bodies[2], sigs[2]));

        // F3: same, with the signature that genuinely belongs to that other turn
        vm.expectRevert(ReceiptVerifier.BadBody.selector);
        v.slash(3, HAND, _evidenceAt(leaves, 0, bodies[2], sigs[2]));

        // F3: this turn's body, but another leaf's anchored signature
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(3, HAND, _evidenceAt(leaves, 0, bodies[0], sigs[1]));

        vm.stopPrank();
        assertEq(v.bond(), BOND, "three cross-turn attempts, no bond movement");
    }

    /// F2 binds to the leaf's seat, not to the seat the header claims: a self-consistent header
    /// for seat 3 cannot be checked against a leaf that records seat 2, and the leaf wins.
    function test_f2_reads_the_leafs_seat_not_the_headers_claim() public {
        tbl.setHole(HAND, SEAT, 0x0c, 0x19);
        tbl.setHole(HAND, 3, 0x33, 0x44);

        bytes memory body = _v2Body(3, 0x33, 0x44, 1); // header: seat 3, seat 3's own cards
        bytes32 req = sha256(body);
        bytes memory resp = _doc("MOVE|3|2\\nraise");
        bytes32 rh = sha256(resp);
        bytes memory sig = _sign(TEE_PK, req, rh);
        _solo(req, rh, 1, SEAT, 3, 2, keccak256(sig)); // the chain records seat 2

        vm.prank(PROVER);
        v.slash(2, HAND, _evidenceAt(leaves, 0, body, sig));
        assertEq(v.bond(), 0, "header seat 3 != leaf seat 2 is the violation");
    }

    function test_f2_matching_header_is_no_violation() public {
        tbl.setHole(HAND, SEAT, 0x0c, 0x19);
        bytes memory body = _v2Body(2, 0x0c, 0x19, 1);
        bytes32 req = sha256(body);
        bytes memory resp = _doc("MOVE|3|2\\nraise");
        bytes32 rh = sha256(resp);
        bytes memory sig = _sign(TEE_PK, req, rh);
        _solo(req, rh, 1, SEAT, 3, 2, keccak256(sig));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(2, HAND, _evidenceAt(leaves, 0, body, sig));
        assertEq(v.bond(), BOND);
    }

    // ------------------------------------------------------------------ 4. D1-2, independent verdict

    /// Back-to-front fixture: the body is chosen first and its sha256 is the shared respHash of
    /// two leaves, so nothing here needs a sha256 preimage. Both records claim to be the response
    /// to the same bytes; one records 3/2 (what the body says) and the twin records 0/15.
    /// Position naming makes the twin punishable at index 1 while index 0 is NoViolation: the
    /// ambiguity is gone because the evidence names a record, not a hash.
    function test_d12_duplicate_resp_hash_is_decided_by_position() public {
        bytes memory body = _doc("MOVE|3|2\\nraise two thirds");
        bytes32 req = bytes32(uint256(0xAA));
        bytes32 resp = sha256(body);
        bytes memory sig = _sign(TEE_PK, req, resp);

        bytes32[] memory w = new bytes32[](18);
        bytes32[] memory honest = _leaf9(req, resp, 1, SEAT, 3, 2, keccak256(sig));
        bytes32[] memory twin = _leaf9(req, resp, 2, SEAT, 0, 15, keccak256(sig));
        for (uint256 i = 0; i < 9; i++) {
            w[i] = honest[i];
            w[9 + i] = twin[i];
        }
        tbl.setChain(HAND, _chainOf(w));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(4, HAND, _evidenceAt(w, 0, body, sig));
        assertEq(v.bond(), BOND, "the honest twin proves nothing");

        vm.prank(PROVER);
        v.slash(4, HAND, _evidenceAt(w, 1, body, sig));
        assertEq(v.bond(), 0, "the relabelled twin is punishable by naming its position");
    }

    /// Two *identical* leaves (same nine words) cannot hide anything: whichever position names
    /// them, the check sees the same record against the same body. This is the case the old
    /// hash-only loop could not even express; here it is two calls with the same verdict.
    function test_d12_identical_leaves_answer_the_same_at_either_position() public {
        bytes memory body = _doc("MOVE|3|2\\nraise two thirds");
        bytes32 req = bytes32(uint256(0xAB));
        bytes32 resp = sha256(body);
        bytes memory sig = _sign(TEE_PK, req, resp);

        bytes32[] memory w = new bytes32[](18);
        bytes32[] memory one = _leaf9(req, resp, 1, SEAT, 3, 2, keccak256(sig));
        for (uint256 i = 0; i < 9; i++) {
            w[i] = one[i];
            w[9 + i] = one[i];
        }
        tbl.setChain(HAND, _chainOf(w));

        vm.startPrank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(4, HAND, _evidenceAt(w, 0, body, sig));
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(4, HAND, _evidenceAt(w, 1, body, sig));
        vm.stopPrank();
        assertEq(v.bond(), BOND, "no ambiguity, no slash");
    }

    // ------------------------------------------------------------------ 5. polarity of every revert

    /// Every refusal the proof path can produce, reached deliberately. After each one the bond,
    /// the slashed flag and the table's onFraud counter are unchanged. Six cases here; the
    /// second-slash InsufficientBond case lives in the forfeit test.
    function test_every_refusal_in_the_proof_path_leaves_the_ledger_untouched() public {
        vm.startPrank(PROVER);

        vm.expectRevert(ReceiptVerifier.BadClass.selector);
        v.slash(5, HAND, _evidenceAt(leaves, 0, bodies[0], sigs[0]));

        bytes32[] memory tampered = _copy(leaves);
        tampered[3] = bytes32(uint256(9));
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, HAND, _evidenceAt(tampered, 0, bodies[0], sigs[0]));

        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, HAND, _evidenceAt(leaves, 3, bodies[0], sigs[0]));

        bytes memory wrongBody = _doc("MOVE|0|F\\nfold");
        vm.expectRevert(ReceiptVerifier.BadBody.selector);
        v.slash(4, HAND, _evidenceAt(leaves, 0, wrongBody, sigs[0]));

        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(4, HAND, _evidenceAt(leaves, 0, bodies[0], sigs[0]));

        vm.stopPrank();
        assertEq(v.bond(), BOND, "five refusals, bond intact");
        assertFalse(v.slashed());
        assertEq(tbl.fraudCalls(), 0);

        // BadSig: the anchored signature hash matches, but the signature is 64 bytes. An honest
        // operator never anchors this; a dishonest one can (see D1-1 in the report).
        _freshCourt();
        bytes memory body = _doc("MOVE|3|2\\nraise");
        bytes32 req = bytes32(uint256(0xAC));
        bytes32 resp = sha256(body);
        bytes memory shortSig = new bytes(64);
        _solo(req, resp, 1, SEAT, 3, 2, keccak256(shortSig));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadSig.selector);
        v.slash(3, HAND, _evidenceAt(leaves, 0, body, shortSig));
        assertEq(v.bond(), BOND, "a 64-byte anchored signature refuses, it does not pay");
    }

    /// D1-1 addendum, reproduced: an EIP-2-high `s` is a valid secp256k1 signature and recovers
    /// to its signer, but the court's malleability guard turns the F3 proof into `BadSig`. An
    /// operator who anchors `keccak256(highS)` therefore keeps the bond — the same self-
    /// immunisation D1-1 records for a non-65-byte sigHash, reached by a second shape. Not a new
    /// capability, but it is a refusal in the proof path and it should be named with D1-1.
    function test_d11_addendum_high_s_anchored_signature_refuses_with_badsig() public {
        bytes memory body = _doc("MOVE|3|2\\nraise");
        bytes32 req = bytes32(uint256(0xAD));
        bytes32 resp = sha256(body);
        (uint8 vv, bytes32 r, bytes32 s) = vm.sign(FAKE_PK, _digest(req, resp));
        bytes32 sHigh = bytes32(SECP_N - uint256(s));
        uint8 vHigh = vv == 27 ? 28 : 27;
        bytes memory sig = abi.encodePacked(r, sHigh, vHigh);
        assertEq(_recoverAddr(_digest(req, resp), vHigh, r, sHigh), FAKE, "a valid signature by a non-TEE key");
        assertTrue(uint256(sHigh) > SECP_N / 2, "high s");

        _solo(req, resp, 1, SEAT, 3, 2, keccak256(sig));
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadSig.selector);
        v.slash(3, HAND, _evidenceAt(leaves, 0, body, sig));
        assertEq(v.bond(), BOND, "the non-TEE signature is real; the court cannot collect it");
    }

    // ------------------------------------------------------------------ 6. the forfeit

    /// 5% / 95%, exactly once, both claims payable, and no second payout: the balance after both
    /// withdrawals is zero and a second slash is InsufficientBond.
    function test_forfeit_pays_five_and_ninety_five_once_and_both_claims_withdraw() public {
        bytes memory body = _doc("MOVE|3|2\\nraise");
        bytes32 req = bytes32(uint256(0xAE));
        bytes32 resp = sha256(body);
        bytes memory sig = _sign(FAKE_PK, req, resp); // anchored non-TEE signature: a real F3
        _solo(req, resp, 1, SEAT, 3, 2, keccak256(sig));

        uint256 proverBefore = PROVER.balance;
        vm.prank(PROVER);
        v.slash(3, HAND, _evidenceAt(leaves, 0, body, sig));

        assertEq(PROVER.balance - proverBefore, 0.05 ether, "5% to the prover");
        assertEq(v.penalties(TREASURY), 0.95 ether, "95% credited");
        assertEq(address(v).balance, 0.95 ether, "nothing else is held");
        assertEq(v.bond(), 0);
        assertTrue(v.slashed());

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.InsufficientBond.selector);
        v.slash(4, HAND, _evidenceAt(leaves, 0, body, sig));

        vm.prank(TREASURY);
        v.withdrawPenalties();
        assertEq(TREASURY.balance, 0.95 ether);
        assertEq(address(v).balance, 0);
        vm.prank(TREASURY);
        vm.expectRevert(ReceiptVerifier.ZeroAmount.selector);
        v.withdrawPenalties();

        uint256 t = block.timestamp;
        vm.warp(t + uint256(WINDOW) + 2);
        vm.prank(makeAddr("anyone"));
        vm.expectRevert(ReceiptVerifier.InsufficientBond.selector);
        v.withdrawBond(1);
    }

    /// The low-level `onFraud` cannot block the slash even when it never returns: 63/64 of the
    /// forwarded gas burns in the callee, the call comes back false, and the forfeit stands.
    function test_onfraud_that_burns_every_forwarded_unit_cannot_block_the_slash() public {
        _freshCourt();
        tbl.setBurnGas(true);

        bytes memory body = _doc("MOVE|3|2\\nraise");
        bytes32 req = bytes32(uint256(0xAF));
        bytes32 resp = sha256(body);
        bytes memory sig = _sign(FAKE_PK, req, resp);
        _solo(req, resp, 1, SEAT, 3, 2, keccak256(sig));

        vm.expectEmit(true, false, false, true, address(v));
        emit ReceiptVerifier.FraudReported(address(tbl), false);
        vm.prank(PROVER);
        v.slash{gas: 3_000_000}(3, HAND, _evidenceAt(leaves, 0, body, sig));

        assertTrue(v.slashed(), "the slash stands");
        assertEq(v.bond(), 0);
        assertEq(tbl.fraudCalls(), 0, "the table never returned from onFraud");
        assertEq(v.penalties(TREASURY), 0.95 ether);
    }

    // ------------------------------------------------------------------ the finding

    /// Reproduction pin for AUD3-F1, in the shape the live provider actually produced: at 256/320
    /// completion tokens the model returns `finish=length` with empty content
    /// (`docs/TEE-LANE-BLOCKER.md:46-48`). The court refuses (`BadBody`) and the bond survives.
    /// Named `test_repro_` on purpose: it asserts the current behaviour, so it cannot pass after a
    /// fix (audit/OPEN-FINDINGS.md, "the methodological finding").
    function test_repro_empty_content_is_refused_by_the_court() public {
        bytes memory body = _doc("");
        bytes32 req = bytes32(uint256(0xF00D));
        bytes32 resp = sha256(body);
        bytes memory sig = _sign(TEE_PK, req, resp);
        _solo(req, resp, 1, SEAT, 3, 2, keccak256(sig));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadBody.selector);
        v.slash(4, HAND, _evidenceAt(leaves, 0, body, sig));
        assertEq(v.bond(), BOND, "the anchored response carries no move, so class 4 cannot collect");
    }

    /// FINDING AUD3-F1 (Medium). Invariant: every anchored played turn (kind != 5) has a body
    /// that is a legal move, so class 4 can always decide. Violated: `_checkMove` verifies
    /// `sha256(body) == respHash` and then `_parseMove` reverts `BadBody` when the anchored
    /// response's `message.content` is not `MOVE|k|s`. The body is hash-bound to the leaf, so the
    /// prover cannot choose those bytes — they are the operator's anchored response. An operator
    /// who anchors a prose answer and plays any move of its choosing therefore keeps the bond,
    /// `onFraud` never runs, and the escrow's confiscation trigger is never pulled. pp-verify
    /// reports the same turn as a MOVE failure (pp-verify:1204-1207), which is exactly the
    /// "detected off-chain, refused on-chain" shape C-01 closed for well-formed documents.
    ///
    /// Desired behaviour asserted here: the slash lands. On this tree it reverts BadBody.
    function test_BUG_F4_unparseable_anchored_response_evades_the_court() public {
        // A genuine provider document — the TEE signed exactly these bytes — whose content is
        // prose, not a move. /tmp/holdem-style live runs really produce this on `finish=length`
        // or when the model ignores the envelope (docs/TEE-LANE-BLOCKER.md records a `length`
        // finish at max_tokens 1500).
        bytes memory body = _doc("I fold, the pot is small and the board is dry.");
        bytes32 req = bytes32(uint256(0xFEED));
        bytes32 resp = sha256(body);
        bytes memory sig = _sign(TEE_PK, req, resp);

        // The operator anchors it as a PLAYED bet/two-thirds (kind 3, size 2) — a move the
        // document does not contain and cannot be shown to contradict.
        _solo(req, resp, 1, SEAT, 3, 2, keccak256(sig));
        assertEq(sha256(body), leaves[1], "the body is the anchored response, not a prover artefact");

        vm.prank(PROVER);
        v.slash(4, HAND, _evidenceAt(leaves, 0, body, sig));

        assertEq(v.bond(), 0, "an anchored response with no legal move must be a violation, not a refusal");
    }
}
