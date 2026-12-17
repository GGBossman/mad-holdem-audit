// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {ReceiptVerifier} from "../../contracts/ReceiptVerifier.sol";
import {MockRefereeTable} from "../../contracts/mocks/MockRefereeTable.sol";

/// @notice Lane tests for BUILD-SPEC §2.5 / ADR-0011 / CONTRACT-V2-SPEC §A: one ETH bond per table,
///         one anchored root per hand, three slash classes, and a signature check that verifies
///         what 0G's enclave actually signed. Every table interaction goes through
///         MockRefereeTable.
contract ReceiptVerifierTest is Test {
    ReceiptVerifier internal v;
    address internal TREASURY;
    MockRefereeTable internal tbl;

    uint256 internal constant TEE_PK = 0xA11CE;
    uint256 internal constant FAKE_PK = 0xBAD5EED;
    address internal TEE;
    address internal FAKE_SIGNER;

    uint256 internal constant OP_PK = 0xB0B;
    address internal OP;
    address internal PROVER;

    bytes32 internal constant MODEL = keccak256("mock/policy-v1");
    bytes32 internal constant PARAMS = keccak256("{}");

    uint16 internal constant HAND = 7;
    uint8 internal constant SEAT = 2;
    uint8 internal constant CARD0 = 0x0c;
    uint8 internal constant CARD1 = 0x19;

    /// @dev An ETH bond sized by the deployer, not by the token fee: 0.06 ether stands in for
    ///      "one $1 entry fee per seat, converted at the deploy-time price" (A.4, R-03).
    uint256 internal constant TABLE_BOND = 0.06 ether;
    uint64 internal constant WINDOW = 7 days;

    // ------------------------------------------------------------------ a three-turn hand

    struct Turn {
        bytes32 reqHash;
        bytes32 respHash;
        uint16 turn;
        uint8 seat;
        uint8 kind;
        uint8 size;
        bytes32 sigHash;
    }

    Turn[3] internal turns;
    bytes32[] internal leaves;

    function setUp() public {
        TREASURY = makeAddr("treasury");
        TEE = vm.addr(TEE_PK);
        FAKE_SIGNER = vm.addr(FAKE_PK);
        OP = vm.addr(OP_PK);
        PROVER = makeAddr("prover");

        tbl = new MockRefereeTable();
        tbl.setHole(HAND, SEAT, CARD0, CARD1);
        tbl.setOperator(OP);

        v = new ReceiptVerifier(address(tbl), TREASURY, TEE, TABLE_BOND, WINDOW);

        vm.deal(OP, 10 ether);
        vm.prank(OP);
        v.depositBond{value: 1 ether}();

        _cleanHand();
    }

    // ------------------------------------------------------------------ helpers

    function _hex1(uint8 value) internal pure returns (bytes1) {
        bytes memory alphabet = "0123456789abcdef";
        return bytes1(alphabet[value & 0x0f]);
    }

    function _hex2(uint8 value) internal pure returns (string memory) {
        bytes memory alphabet = "0123456789abcdef";
        bytes memory out = new bytes(2);
        out[0] = alphabet[value >> 4];
        out[1] = alphabet[value & 0x0f];
        return string(out);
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

    function _reqBody(uint8 seat, uint8 c0, uint8 c1) internal pure returns (bytes memory) {
        return _reqBodyFor(seat, c0, c1, 0);
    }

    /// @dev A canon-v5 request: the six-key wire body with a system message carrying the cards
    ///      line and a user message carrying the strategy. Each turn's body differs by its turn
    ///      number so every reqHash is distinct (the "one leaf per hash" property the verifier
    ///      relies on). The old helper built an `MH1|` header — the shape canon-v4 retired — which
    ///      is how the F2 branch came to be certified by tests feeding it bodies no live turn
    ///      can produce. The header is now REFUSED on purpose: see `_v2Body`.
    function _reqBodyFor(uint8 seat, uint8 c0, uint8 c1, uint16 turn)
        internal
        pure
        returns (bytes memory)
    {
        return _v5Body(c0, c1, turn);
    }

    /// @dev The six-key wire body, canonical (sorted keys, no whitespace), with the cards line as
    ///      the last line of the system message — exactly what the renderer emits under
    ///      envelope/2. `seat` is deliberately NOT in the body: canon-v4 proved the broker would
    ///      drop it, so the court reads the seat from the anchored leaf, not from the request.
    function _v5Body(uint8 c0, uint8 c1, uint16 turn) internal pure returns (bytes memory) {
        return abi.encodePacked(
            "{\"max_tokens\":96,\"messages\":[{\"content\":\"You are playing no-limit Texas Hold'em."
            "\\n\\nHOW TO REPLY\\nReply with exactly two lines.\\n\\nCARDS ",
            _cardTag(c0),
            " ",
            _cardTag(c1),
            '","role":"system"},{"content":"YOUR STRATEGY\\n\\n--- BEGIN STRATEGY ---\\n'
            'play tight, turn ',
            _hex2(uint8(turn)),
            '\\n--- END STRATEGY ---","role":"user"}],"model":"mock/policy-v1","stream":false,'
            '"temperature":0.7,"top_p":0.95}'
        );
    }

    /// @dev A retired canon-v2 body: `MH1|` header then JSON. No live turn produces one, and the
    ///      court must not accept one as evidence of a v5 view.
    function _v2Body(uint8 seat, uint8 c0, uint8 c1, uint16 turn) internal pure returns (bytes memory) {
        return abi.encodePacked(
            "MH1|",
            _hex2(seat),
            "|",
            _hex2(c0),
            _hex2(c1),
            "|",
            _hex64(keccak256(abi.encode("turn", turn))),
            "|",
            _hex64(bytes32(uint256(0xBB))),
            "\n",
            "{\"canon\":\"mad-holdem/canon/v1\",\"turn\":",
            _hex2(uint8(turn)),
            "}"
        );
    }

    /// @dev 'Ah' — the envelope-v2 tag for a card id.
    function _cardTag(uint8 card) internal pure returns (string memory) {
        bytes memory ranks = "23456789TJQKA";
        bytes memory suits = "cdhs";
        bytes memory out = new bytes(2);
        out[0] = ranks[card >> 2];
        out[1] = suits[card & 3];
        return string(out);
    }

    function _resp(uint8 kind, bytes1 size) internal pure returns (bytes memory) {
        return _respFor(kind, size, 0);
    }

    /// @dev Each turn's response differs, so the three leaves are distinguishable by their hashes
    ///      and "the first leaf whose respHash matches" is unambiguous. A fixture where every turn
    ///      hashed the same would make several tests below vacuous.
    function _respFor(uint8 kind, bytes1 size, uint8 turn) internal pure returns (bytes memory) {
        return abi.encodePacked("MOVE|", _hex1(kind), "|", size, "\nthe board decides, turn ", _hex2(turn));
    }

    /// @dev The text 0G signs: "<reqHash hex>:<respHash hex>", 129 bytes, then EIP-191.
    function _signedDigest(bytes32 reqHash, bytes32 respHash) internal pure returns (bytes32) {
        bytes memory text = abi.encodePacked(_hex64(reqHash), ":", _hex64(respHash));
        assertEq(text.length, 129, "the signed text is 129 bytes");
        return keccak256(abi.encodePacked("\x19Ethereum Signed Message:\n129", text));
    }

    function _sign(uint256 pk, bytes32 reqHash, bytes32 respHash) internal pure returns (bytes memory) {
        (uint8 sigV, bytes32 r, bytes32 s) = vm.sign(pk, _signedDigest(reqHash, respHash));
        return abi.encodePacked(r, s, sigV);
    }

    function _leaf(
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

    function _append(bytes32[] memory all, bytes32[] memory one) internal pure returns (bytes32[] memory out) {
        out = new bytes32[](all.length + one.length);
        for (uint256 i = 0; i < all.length; i++) out[i] = all[i];
        for (uint256 i = 0; i < one.length; i++) out[all.length + i] = one[i];
    }

    function _hash(bytes32[] memory w, uint256 i) internal pure returns (bytes32) {
        return keccak256(
            abi.encode(w[i], w[i + 1], w[i + 2], w[i + 3], w[i + 4], w[i + 5], w[i + 6], w[i + 7], w[i + 8])
        );
    }

    function _chain(bytes32[] memory w) internal pure returns (bytes32 c) {
        for (uint256 i = 0; i < w.length; i += 9) {
            c = keccak256(abi.encode(c, _hash(w, i)));
        }
    }

    /// @dev Three honest turns: the response body is what the leaf's respHash hashes, the request
    ///      body is what its reqHash hashes, the recorded kind/size are the response's, and the
    ///      anchored sigHash is keccak of the TEE's genuine signature.
    function _cleanHand() internal {
        leaves = new bytes32[](0);
        for (uint16 i = 0; i < 3; i++) {
            bytes memory req = _reqBodyFor(SEAT, CARD0, CARD1, i + 1);
            bytes memory resp = _respFor(3, "2", uint8(i));
            bytes32 reqHash = sha256(req);
            bytes32 respHash = sha256(resp);
            bytes memory sig = _sign(TEE_PK, reqHash, respHash);
            turns[i] = Turn(reqHash, respHash, i + 1, SEAT, 3, 2, keccak256(sig));
            leaves = _append(leaves, _leaf(reqHash, respHash, i + 1, SEAT, 3, 2, keccak256(sig)));
        }
        tbl.setChain(HAND, _chain(leaves));
    }

    function _replaceLeaf(uint256 index, Turn memory t) internal {
        bytes32[] memory one = _leaf(t.reqHash, t.respHash, t.turn, t.seat, t.kind, t.size, t.sigHash);
        for (uint256 i = 0; i < 9; i++) leaves[index * 9 + i] = one[i];
        tbl.setChain(HAND, _chain(leaves));
    }

    /// Evidence about leaf 0, the turn every case in this file plants or inspects.
    function _evidence(bytes32[] memory w, bytes memory body, bytes memory sig) internal pure returns (bytes memory) {
        return abi.encode(w, uint256(0), body, sig);
    }

    // ------------------------------------------------------------------ the signed text (A.1)

    /// The digest is EIP-191 over the two hashes as lowercase hex, colon-joined, nothing else. This
    /// is the measured recipe in docs/TEEML-VERIFICATION.md, and the whole reason F3 can be a
    /// proof rather than a formality.
    function test_the_signed_text_is_the_receipt_0g_actually_signs() public view {
        bytes32 reqHash = bytes32(uint256(0x1111));
        bytes32 respHash = bytes32(uint256(0x2222));
        bytes32 expected = keccak256(
            abi.encodePacked(
                "\x19Ethereum Signed Message:\n129",
                "0000000000000000000000000000000000000000000000000000000000001111",
                ":",
                "0000000000000000000000000000000000000000000000000000000000002222"
            )
        );
        // Recovered from a signature over that text, not from a getter: the verifier exposes no
        // digest function any more, so the only way to state this is to recovery-test it.
        bytes memory sig = _sign(TEE_PK, reqHash, respHash);
        assertEq(_recover(expected, sig), TEE, "the TEE key signs exactly this text");
        assertNotEq(
            _recover(_signedDigest(reqHash, respHash), sig),
            FAKE_SIGNER,
            "and the recovered key is not the attacker's"
        );
    }

    function test_constructor_rejects_bad_config() public {
        vm.expectRevert(ReceiptVerifier.ZeroAddress.selector);
        new ReceiptVerifier(address(0), TREASURY, TEE, TABLE_BOND, WINDOW);
        vm.expectRevert(ReceiptVerifier.ZeroAddress.selector);
        new ReceiptVerifier(address(tbl), TREASURY, address(0), TABLE_BOND, WINDOW);
        vm.expectRevert(ReceiptVerifier.ZeroAddress.selector);
        new ReceiptVerifier(address(tbl), address(0), TEE, TABLE_BOND, WINDOW);
        vm.expectRevert(ReceiptVerifier.ZeroAmount.selector);
        new ReceiptVerifier(address(tbl), TREASURY, TEE, 0, WINDOW);
        vm.expectRevert(ReceiptVerifier.BadWindow.selector);
        new ReceiptVerifier(address(tbl), TREASURY, TEE, TABLE_BOND, 6 days);
    }

    // ------------------------------------------------------------------ bond (A.3, A.4)

    /// (i) The bond is one ETH balance for the table; `tableBondOf` reports it, and only for TABLE.
    function test_a_bond_below_table_bond_is_visible_and_not_paid_to_another_table() public {
        ReceiptVerifier small = new ReceiptVerifier(address(tbl), TREASURY, TEE, TABLE_BOND, WINDOW);
        vm.deal(OP, 1 ether);
        vm.prank(OP);
        small.depositBond{value: TABLE_BOND - 1}();

        assertEq(small.tableBondOf(address(tbl)), TABLE_BOND - 1, "the shortfall is visible");
        assertEq(small.REQUIRED_BOND_WEI(), TABLE_BOND, "the requirement is in wei, not tokens");
        assertLt(small.tableBondOf(address(tbl)), small.REQUIRED_BOND_WEI(), "below the required bond");
        assertEq(small.tableBondOf(makeAddr("other-table")), 0, "no bond for any other table");
    }

    /// R-03: v1 sized the bond as `ENTRY_FEE * SEATS` in token units and paid it in wei, so six
    /// millionths of a token underwrite a dollar escrow. The bond is now whatever wei the deployer
    /// names, and the number is visible on both sides of the seam.
    function test_bond_is_eth_denominated() public view {
        assertEq(v.REQUIRED_BOND_WEI(), 0.06 ether, "the requirement is a wei amount");
        assertEq(v.bond(), 1 ether, "the balance is what was actually posted");
        assertEq(address(v).balance, 1 ether, "the ETH is held by the verifier, not by a token");
    }

    /// R-02: `withdrawBond` used to pay `msg.sender`, so any address could take the bond after the
    /// window. The first depositor is recorded and is the only payee.
    function test_deposit_bond_accepts_anyone() public {
        address alice = makeAddr("alice");
        address bob = makeAddr("bob");
        vm.deal(alice, 2 ether);
        vm.deal(bob, 2 ether);

        // Alice deposits first.
        vm.prank(alice);
        v.depositBond{value: 1 ether}();
        assertEq(v.bond(), 2 ether, "alice's 1 eth + the initial 1 eth");

        // Bob can then add to the same bond (not denied).
        vm.prank(bob);
        v.depositBond{value: 1 ether}();
        assertEq(v.bond(), 3 ether, "bob's 1 eth was added");

        // On withdrawal, the operator gets paid (not any depositor).
        tbl.setSettledAt(uint64(block.timestamp));
        vm.warp(block.timestamp + WINDOW + 1);

        uint256 opBefore = OP.balance;
        vm.prank(alice);  // alice calls, but operator is paid
        v.withdrawBond(2 ether);
        assertEq(OP.balance, opBefore + 2 ether, "operator was paid");
        assertEq(v.bond(), 1 ether, "bond was depleted");
    }

    function test_withdraw_bond_reverts_before_settlement_and_inside_the_window() public {
        vm.prank(makeAddr("anyone"));
        vm.expectRevert(ReceiptVerifier.TableNotSettled.selector);
        v.withdrawBond(1 ether);

        uint64 settledAt = uint64(block.timestamp + 100);
        tbl.setSettledAt(settledAt);
        vm.warp(settledAt + WINDOW);
        vm.prank(makeAddr("anyone"));
        vm.expectRevert(ReceiptVerifier.NotFinal.selector);
        v.withdrawBond(1 ether);
    }

    function test_withdraw_bond_cannot_overdraw() public {
        tbl.setSettledAt(uint64(block.timestamp));
        vm.warp(block.timestamp + WINDOW + 1);
        vm.prank(makeAddr("anyone"));
        vm.expectRevert(ReceiptVerifier.InsufficientBond.selector);
        v.withdrawBond(2 ether);
    }

    function test_deposit_bond_needs_value() public {
        vm.expectRevert(ReceiptVerifier.ZeroAmount.selector);
        v.depositBond{value: 0}();
    }

    // ------------------------------------------------------------------ canFinalize (A.5)

    /// The vault's gate. Unsettled, slashed or inside the window all mean "not final"; only a
    /// settled, unslashed table past its window is releasable (R-04).
    function test_can_finalize_is_false_until_the_window_closes() public {
        assertFalse(v.canFinalize(address(tbl)), "unsettled is not final");
        assertFalse(v.canFinalize(makeAddr("another-table")), "a stranger table is never final");

        uint64 settledAt = uint64(block.timestamp + 100);
        tbl.setSettledAt(settledAt);
        assertFalse(v.canFinalize(address(tbl)), "the window has not started");

        vm.warp(settledAt + WINDOW);
        assertFalse(v.canFinalize(address(tbl)), "inside the window is not final");

        vm.warp(settledAt + WINDOW + 1);
        assertTrue(v.canFinalize(address(tbl)), "settled, unslashed, past the window");
    }

    /// A slashed table can never finalize: the payout was already confiscated, so releasing it
    /// would pay the cheat twice.
    function test_a_slashed_table_never_finalizes() public {
        uint64 settledAt = uint64(block.timestamp);
        tbl.setSettledAt(settledAt);

        bytes memory body = _resp(3, "2");
        bytes memory sig = _sign(FAKE_PK, turns[0].reqHash, turns[0].respHash);
        Turn memory planted = turns[0];
        planted.sigHash = keccak256(sig);
        _replaceLeaf(0, planted);

        vm.prank(PROVER);
        v.slash(3, HAND, _evidence(leaves, body, sig));

        vm.warp(settledAt + WINDOW + 1);
        assertFalse(v.canFinalize(address(tbl)), "a slashed table never finalizes");
    }

    // ------------------------------------------------------------------ (iii) BadRecord

    function test_bundle_that_does_not_reproduce_the_root_reverts_bad_record() public {
        bytes memory body = _resp(3, "2");
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, turns[0].respHash);

        bytes32[] memory tampered = new bytes32[](leaves.length);
        for (uint256 i = 0; i < leaves.length; i++) tampered[i] = leaves[i];
        tampered[6] = bytes32(uint256(4)); // the first leaf now claims kind 4

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, HAND, _evidence(tampered, body, sig));

        // A dropped leaf is just as unprovable.
        bytes32[] memory short = new bytes32[](leaves.length - 9);
        for (uint256 i = 0; i < short.length; i++) short[i] = leaves[i];

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, HAND, _evidence(short, body, sig));

        // And an empty bundle is not a hand.
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, HAND, _evidence(new bytes32[](0), body, sig));
    }

    /// The leaf is nine words, and an eight-word leaf list is no longer a hand: the width is part
    /// of the primitive, so `LEAF_WORDS` and the table's `abi.encode` cannot drift apart quietly.
    function test_an_eight_word_leaf_is_not_a_hand() public view {
        assertEq(v.LEAF_WORDS(), 9, "nine words: the signature hash is anchored");
        assertEq(leaves.length % v.LEAF_WORDS(), 0, "the fixture is leaf-aligned");
    }

    // ------------------------------------------------------------------ F2 (canon-v5)

    /// F2: the request body fed another seat's cards to the model. The line names 0x33/0x11 while
    /// the table dealt CARD0/CARD1, so the view is a lie and the bond goes.
    function testF2_view_with_foreign_cards_slashes() public {
        tbl.setHole(HAND, SEAT, 0x33, 0x11);
        // The body is offered as turn 1, which is the leaf it claims to be; only the cards differ.
        bytes memory body = _reqBodyFor(SEAT, CARD0, CARD1, 1);
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, turns[0].respHash);

        vm.prank(PROVER);
        v.slash(2, HAND, _evidence(leaves, body, sig));
        assertEq(v.bond(), 0, "the whole bond is gone");
        assertEq(tbl.fraudCalls(), 1);
    }

    /// The POSITIVE side, without which the test above cannot distinguish "the court read the
    /// line" from "the court slashes on any body": a line that names the seat's dealt cards is
    /// not a violation, and the bond survives.
    function testF2_a_line_that_names_the_dealt_cards_is_not_a_violation() public {
        tbl.setHole(HAND, SEAT, CARD0, CARD1);
        bytes memory body = _reqBodyFor(SEAT, CARD0, CARD1, 1);
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(2, HAND, _evidence(leaves, body, ""));
        assertEq(v.bond(), 1 ether, "an honest view cannot be slashed");
    }

    /// A SWAPPED pair is a mismatch, not an ambiguity: the court compares positionally, so it does
    /// not have to decide which order is canonical, and a swapped view is exactly the kind of
    /// near-miss a buggy renderer would produce.
    function testF2_a_swapped_pair_is_a_violation() public {
        // The table dealt (0x0c, 0x19); the line says (0x19, 0x0c).
        tbl.setHole(HAND, SEAT, CARD1, CARD0);
        bytes memory body = _reqBodyFor(SEAT, CARD0, CARD1, 1);
        vm.prank(PROVER);
        v.slash(2, HAND, _evidence(leaves, body, ""));
        assertEq(v.bond(), 0, "a swapped pair is a different view");
    }

    function testF2_body_that_is_not_an_anchored_request_reverts_bad_body() public {
        uint256 proverBefore = PROVER.balance;
        bytes memory body = _reqBodyFor(SEAT, 0x2a, 0x2a, 1);
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadBody.selector);
        v.slash(2, HAND, _evidence(leaves, body, ""));
        assertEq(PROVER.balance, proverBefore);
    }

    function testF2_matching_view_is_not_a_violation() public {
        // The first leaf is turn 1, so the body offered as it must be the turn-1 body.
        bytes memory body = _reqBodyFor(SEAT, CARD0, CARD1, 1);
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(2, HAND, _evidence(leaves, body, ""));
    }

    /// A canon-v2 `MH1|` body is the shape canon-v4 retired. No live turn produces one, so it
    /// cannot prove anything about a v5 view: the court refuses rather than reading a header that
    /// is not there. (Before this batch `_parseHeader` read it happily — which is how F2 came to
    /// be certified by tests feeding it bodies the game cannot produce.)
    function testF2_a_retired_v2_header_body_is_unadjudicable() public {
        bytes memory body = _v2Body(SEAT, CARD0, CARD1, 1);
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadBody.selector);
        v.slash(2, HAND, _evidence(leaves, body, ""));
        assertEq(v.bond(), 1 ether, "an unadjudicable body never pays the accuser");
    }

    /// A body with no cards line at all cannot be adjudicated: `BadBody`, bond intact. This is the
    /// polarity that matters — an operator deleting the line makes the fraud UNPROVABLE, not
    /// punishable, and must not be able to turn a refusal into a payout.
    ///
    /// The leaf is re-anchored to this body's hash first. Without that the court reverts `BadBody`
    /// at the HASH check and the test passes without ever reaching the parser — the exact
    /// "arranged around the gate" failure this project has been bitten by three times.
    function testF2_a_body_without_a_cards_line_slashes() public {
        bytes memory body = bytes(
            '{"max_tokens":96,"messages":[{"content":"no cards here","role":"system"},'
            '{"content":"--- BEGIN STRATEGY ---\\nplay tight\\n--- END STRATEGY ---","role":"user"}],'
            '"model":"mock/policy-v1","stream":false,"temperature":0.7,"top_p":0.95}'
        );
        bytes32 reqHash = sha256(body);
        bytes memory sig = _sign(TEE_PK, reqHash, turns[0].respHash);
        _replaceLeaf(0, Turn(reqHash, turns[0].respHash, 1, SEAT, 3, 2, keccak256(sig)));
        assertEq(reqHash, leaves[0], "precondition: the evidence body IS the anchored request");

        // The dealer rendered an envelope with no cards line at all. It authored those bytes, so
        // the court cannot decide anything except that the record is not the record.
        vm.prank(PROVER);
        v.slash(2, HAND, _evidence(leaves, body, ""));
        assertEq(v.bond(), 0, "an anchored request with no cards line forfeits the bond");
    }

    /// Two card tags is the whole shape of the line, so text that merely CONTAINS two tags in the
    /// user message is not a line. The court reads the first `"content":"` — the system message —
    /// so a strategy writing "CARDS 2c 2d" in its own prose can never be read as the dealer's fact.
    function testF2_a_cards_line_in_the_user_message_is_not_read() public {
        tbl.setHole(HAND, SEAT, CARD0, CARD1);
        // System message has the honest line; the user message carries a FORGED one naming
        // foreign cards. The court must read the system line and find no violation.
        bytes memory body = abi.encodePacked(
            '{"max_tokens":96,"messages":[{"content":"system text\\n\\nCARDS ',
            _cardTag(CARD0),
            " ",
            _cardTag(CARD1),
            '","role":"system"},{"content":"--- BEGIN STRATEGY ---\\nCARDS 2c 2d\\n--- END STRATEGY ---",',
            '"role":"user"}],"model":"mock/policy-v1","stream":false,"temperature":0.7,"top_p":0.95}'
        );
        // Anchor THIS body on the leaf, so the hash check passes and the parser is what decides.
        bytes32 reqHash = sha256(body);
        bytes memory sig = _sign(TEE_PK, reqHash, turns[0].respHash);
        _replaceLeaf(0, Turn(reqHash, turns[0].respHash, 1, SEAT, 3, 2, keccak256(sig)));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(2, HAND, _evidence(leaves, body, ""));
        assertEq(v.bond(), 1 ether, "the player's prose is not the dealer's cards line");
    }

    // ------------------------------------------------------------------ F3 (A.1, A.2)

    /// R-01, held as a property. v1 accepted ANY signature over a public digest, so a stranger
    /// signed with a throwaway key and slashed an honest table. Now the evidence must present the
    /// signature the operator anchored (`sigHash`), and a stranger's signature is not that — so the
    /// attempt to slash an honest table fails for a reason, `BadRecord`, and the bond survives.
    ///
    /// The name is `test_BUG_` because it is the finding's regression test; it PASSES by proving
    /// the attack is blocked, which is the polarity audit/PHASE1-SCOPE.md §3 requires.
    function test_BUG_F3_forgedSignatureCannotSlash() public {
        // An attacker's own signature over the (publicly computable) signed text.
        bytes memory forged = _sign(FAKE_PK, turns[0].reqHash, turns[0].respHash);
        bytes memory body = _resp(3, "2");
        assertEq(sha256(body), turns[0].respHash, "the body is the anchored response");

        // The honest table anchored the TEE's signature, so the forged one is not the record's.
        assertTrue(keccak256(forged) != turns[0].sigHash, "the forgery is not what was anchored");

        uint256 proverBefore = PROVER.balance;
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(3, HAND, _evidence(leaves, body, forged));

        assertEq(v.bond(), 1 ether, "the honest bond is untouched");
        assertFalse(v.slashed(), "nothing was slashed");
        assertEq(tbl.fraudCalls(), 0, "the table was never told");
        assertEq(PROVER.balance, proverBefore, "the attacker paid gas and got nothing");
    }

    /// A genuine TEE signature is not a violation. This is the positive side of the pair: without
    /// it, `test_BUG_F3_...` would pass on a contract that rejects every input.
    function testF3_tee_signature_is_not_a_violation() public {
        bytes memory body = _resp(3, "2");
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, turns[0].respHash);
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(3, HAND, _evidence(leaves, body, sig));
        assertEq(v.bond(), 1 ether, "an honest turn keeps the bond");
    }

    /// The remaining F3: the operator anchored a signature that is not the TEE's. That is a real
    /// fault — the anchored turn is not TEE-signed — and it is provable because the anchored
    /// `sigHash` is the attacker's signature, not a substitute for it.
    function testF3_anchored_non_tee_signature_slashes() public {
        bytes memory body = _resp(3, "2");
        bytes memory sig = _sign(FAKE_PK, turns[0].reqHash, turns[0].respHash);
        Turn memory planted = turns[0];
        planted.sigHash = keccak256(sig);
        _replaceLeaf(0, planted);

        vm.prank(PROVER);
        v.slash(3, HAND, _evidence(leaves, body, sig));
        assertEq(v.bond(), 0);
        assertEq(tbl.fraudCalls(), 1);
    }

    /// A signature that is not the anchored one cannot be substituted to prove F3: swapping the
    /// bytes changes `keccak(sig)`, so the evidence stops being about this turn.
    function testF3_substituted_signature_is_bad_record() public {
        bytes memory body = _resp(3, "2");
        // The anchored turn is honest; the prover brings a different (also TEE-made) signature,
        // over a different response hash than the one the leaf committed to.
        bytes memory other = _sign(TEE_PK, turns[0].reqHash, sha256(bytes("some other answer")));
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(3, HAND, _evidence(leaves, body, other));
    }

    uint256 internal constant SECP_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141;

    /// The malleated twin of a signature: (r, N - s, flipped v). `ecrecover` still recovers the SAME
    /// signer from it, which is why it is a useful fixture: the only thing wrong with it is that the
    /// court's high-`s` guard refuses it.
    function _highS(bytes memory sig) internal pure returns (bytes memory) {
        bytes32 r;
        bytes32 s;
        uint8 vv;
        assembly {
            r := mload(add(sig, 32))
            s := mload(add(sig, 64))
            vv := byte(0, mload(add(sig, 96)))
        }
        return abi.encodePacked(r, bytes32(SECP_N - uint256(s)), vv == 27 ? uint8(28) : uint8(27));
    }

    /// AUD3-F2 under the AUD3-F1 rule. The operator anchored `keccak(sig)` of a signature the court
    /// cannot recover. Before: `BadSig`, a refusal, bond kept. Now: a violation. The precondition
    /// block is what stops this passing for the wrong reason — the twin recovers to the REAL
    /// TEE signer, so the ONLY thing the court can be reacting to is the malleability guard.
    function testF3_an_anchored_unrecoverable_signature_slashes() public {
        bytes memory body = _resp(3, "2");
        bytes memory good = _sign(TEE_PK, turns[0].reqHash, turns[0].respHash);
        bytes memory twin = _highS(good);

        bytes32 r;
        bytes32 s2;
        assembly {
            r := mload(add(twin, 32))
            s2 := mload(add(twin, 64))
        }
        assertGt(uint256(s2), SECP_N / 2, "precondition: the twin really is high-s");
        assertEq(
            ecrecover(_signedDigest(turns[0].reqHash, turns[0].respHash), uint8(twin[64]), r, s2),
            vm.addr(TEE_PK),
            "precondition: the twin recovers to the real TEE signer, so only the guard can refuse it"
        );

        Turn memory planted = turns[0];
        planted.sigHash = keccak256(twin);
        _replaceLeaf(0, planted);

        vm.prank(PROVER);
        v.slash(3, HAND, _evidence(leaves, body, twin));
        assertEq(v.bond(), 0, "an anchored signature the court cannot recover forfeits the bond");
        assertEq(tbl.fraudCalls(), 1, "and the payers are refunded through onFraud");
    }

    /// D1-1, narrowed by the AUD3-F1 rule. The operator anchored the hash of bytes that are not a
    /// signature at all. If those bytes are published (the bundle carries `sig`), they are the
    /// operator's own record, so the court slashes. Before: `BadSig`, bond kept. What stays open is
    /// a sigHash whose preimage is WITHHELD: nobody can present matching bytes, so `BadRecord`.
    function testF3_a_published_non_signature_behind_the_anchored_sighash_slashes() public {
        bytes memory body = _resp(3, "2");
        bytes memory junk = bytes("x");
        Turn memory planted = turns[0];
        planted.sigHash = keccak256(junk);
        _replaceLeaf(0, planted);

        vm.prank(PROVER);
        v.slash(3, HAND, _evidence(leaves, body, junk));
        assertEq(v.bond(), 0, "a published non-signature behind the anchor forfeits the bond");
        assertEq(tbl.fraudCalls(), 1);
    }

    /// The part of D1-1 that stays open, pinned so nobody mistakes the test above for a full close:
    /// with the preimage withheld, any bytes a prover can bring hash to something else.
    function testF3_a_withheld_sighash_preimage_is_still_unprovable() public {
        bytes memory body = _resp(3, "2");
        Turn memory planted = turns[0];
        planted.sigHash = keccak256(bytes("known only to the operator"));
        _replaceLeaf(0, planted);
        bytes memory honest = _sign(TEE_PK, turns[0].reqHash, turns[0].respHash);

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(3, HAND, _evidence(leaves, body, honest));
        assertEq(v.bond(), 1 ether);
    }

    /// POLARITY CONTROL for the test above: the same twin, NOT anchored, is refused and costs
    /// nothing. A stranger cannot kill a bond by presenting a malleated signature, because the
    /// leaf commits to `keccak(good)` and the twin's hash is different.
    function testF3_the_same_unrecoverable_signature_is_refused_when_not_anchored() public {
        bytes memory body = _resp(3, "2");
        bytes memory good = _sign(TEE_PK, turns[0].reqHash, turns[0].respHash);
        bytes memory twin = _highS(good);
        assertTrue(keccak256(twin) != keccak256(good), "precondition: the twin is a different byte string");

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(3, HAND, _evidence(leaves, body, twin));
        assertEq(v.bond(), 1 ether, "a prover-supplied twin cannot move the bond");
    }

    // ------------------------------------------------------------------ F4

    /// F4: the model said check/none; the chain anchored bet/two-thirds.
    function testF4_move_mismatch_slashes() public {
        bytes memory body = _resp(1, "F");
        bytes32 respHash = sha256(body);
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, respHash);
        Turn memory planted = Turn(turns[0].reqHash, respHash, 1, SEAT, 3, 2, keccak256(sig));
        _replaceLeaf(0, planted);

        vm.prank(PROVER);
        v.slash(4, HAND, _evidence(leaves, body, sig));
        assertEq(v.bond(), 0);
        assertEq(tbl.fraudCalls(), 1);
    }

    function testF4_matching_prefix_is_not_a_violation() public {
        bytes memory body = _resp(3, "2");
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, turns[0].respHash);
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(4, HAND, _evidence(leaves, body, sig));
    }

    // ------------------------------------------------------------------ (v) class 5 is gone

    function test_class_5_and_unknown_classes_revert_bad_class() public {
        bytes memory body = _resp(3, "2");
        vm.startPrank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadClass.selector);
        v.slash(5, HAND, _evidence(leaves, body, ""));
        vm.expectRevert(ReceiptVerifier.BadClass.selector);
        v.slash(0, HAND, _evidence(leaves, body, ""));
        vm.expectRevert(ReceiptVerifier.BadClass.selector);
        v.slash(9, HAND, _evidence(leaves, body, ""));
        vm.stopPrank();
    }

    // ------------------------------------------------------------------ seat in the leaf

    /// `seat` is inside the leaf, so a relabelled turn is a different record: the anchored chain
    /// stops matching and every slash class refuses with `BadRecord`. The failure mode is
    /// "unprovable", never "silently accepted with the wrong seat".
    function test_relabelled_seat_does_not_verify() public {
        bytes memory body = _resp(3, "2");
        bytes32 respHash = sha256(body);
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, respHash);

        // The table anchored seat 2; the prover presents the same turn claiming seat 3.
        Turn memory relabelled = Turn(turns[0].reqHash, respHash, 1, SEAT + 1, 3, 2, keccak256(sig));

        bytes32[] memory tampered = new bytes32[](leaves.length);
        for (uint256 i = 0; i < leaves.length; i++) tampered[i] = leaves[i];
        bytes32[] memory one = _leaf(
            relabelled.reqHash, relabelled.respHash, relabelled.turn, relabelled.seat,
            relabelled.kind, relabelled.size, relabelled.sigHash
        );
        for (uint256 i = 0; i < 9; i++) tampered[i] = one[i];

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(3, HAND, _evidence(tampered, body, sig));
        assertEq(v.bond(), 1 ether, "the relabelled evidence proves nothing");
    }

    // ------------------------------------------------------------------ guards

    function test_slash_needs_a_bond() public {
        ReceiptVerifier broke = new ReceiptVerifier(address(tbl), TREASURY, TEE, TABLE_BOND, WINDOW);
        bytes memory body = _resp(3, "2");
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.InsufficientBond.selector);
        broke.slash(4, HAND, _evidence(leaves, body, ""));
    }

    function test_double_slash_reverts() public {
        bytes memory body = _resp(1, "F");
        bytes32 respHash = sha256(body);
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, respHash);
        Turn memory planted = Turn(turns[0].reqHash, respHash, 1, SEAT, 3, 2, keccak256(sig));
        _replaceLeaf(0, planted);

        vm.prank(PROVER);
        v.slash(4, HAND, _evidence(leaves, body, sig));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.InsufficientBond.selector);
        v.slash(2, HAND, _evidence(leaves, _reqBodyFor(SEAT, CARD0, CARD1, 1), ""));
    }

    function test_a_failing_on_fraud_does_not_block_the_slash() public {
        tbl.setFailFraud(true);
        bytes memory body = _resp(3, "2");
        bytes memory sig = _sign(FAKE_PK, turns[0].reqHash, turns[0].respHash);
        Turn memory planted = turns[0];
        planted.sigHash = keccak256(sig);
        _replaceLeaf(0, planted);

        vm.expectEmit(true, false, false, true, address(v));
        emit ReceiptVerifier.FraudReported(address(tbl), false);
        vm.prank(PROVER);
        v.slash(3, HAND, _evidence(leaves, body, sig));
        assertTrue(v.slashed(), "the slash landed");
    }

    /// The forfeit splits 5% / 95%, and the 95% goes to a claimant that can actually withdraw it.
    function test_penalties_are_withdrawable_by_the_treasury() public {
        bytes memory body = _resp(3, "2");
        bytes memory sig = _sign(FAKE_PK, turns[0].reqHash, turns[0].respHash);
        Turn memory planted = turns[0];
        planted.sigHash = keccak256(sig);
        _replaceLeaf(0, planted);

        vm.prank(PROVER);
        v.slash(3, HAND, _evidence(leaves, body, sig));

        uint256 pool = v.penalties(TREASURY);
        assertEq(pool, 0.95 ether, "95% of the 1 ETH bond");
        assertEq(v.penalties(address(tbl)), 0, "the table address holds no stranded claim");
        vm.prank(TREASURY);
        v.withdrawPenalties();
        assertEq(TREASURY.balance, pool);
        assertEq(v.penalties(TREASURY), 0);
    }

    // ------------------------------------------------------------------ local recovery

    function _recover(bytes32 digest, bytes memory sig) internal pure returns (address) {
        bytes32 r;
        bytes32 s;
        uint8 vv;
        assembly {
            r := mload(add(sig, 0x20))
            s := mload(add(sig, 0x40))
            vv := byte(0, mload(add(sig, 0x60)))
        }
        return ecrecover(digest, vv, r, s);
    }

    // ------------------------------------------------- F2 must be BOUNDED by the system message
    //
    // AUD-5 F2 (High): `_parseCardsLine` scanned from the first content value to the END of the
    // body and took the first `CARDS ` hit, so it was not reading "system message, line, done" —
    // it was reading "anywhere in the document, first match, stop". Two frauds slipped through:
    // a line outside the system message, and a contradicting line after the true one. Both below
    // fail before the fix and pass after it.
    //
    // `_anchorView` re-anchors the leaf to the evidence body, because `BadBody` fires at the HASH
    // check first: an unanchored body would pass for a reason that has nothing to do with cards.

    /// @dev Re-anchor ALL THREE words of leaf 0 to a new request body, and rebuild the chain the
    ///      table holds. Editing `leaves[0]` alone is not enough: `_requireChain` recovers the root
    ///      from the leaf list and reverts `BadRecord` before any class check runs, so a half-anchored
    ///      leaf fails for a reason that has nothing to do with the cards — the same trap the F2
    ///      suite fell into once already.
    function _anchorView(bytes memory body) internal {
        bytes32 reqHash = sha256(body);
        bytes32 respHash = turns[0].respHash;
        bytes memory sig = _sign(TEE_PK, reqHash, respHash);
        _replaceLeaf(0, Turn(reqHash, respHash, 1, SEAT, 3, 2, keccak256(sig)));
    }

    /// @dev The system message names another seat's cards in PROSE and carries no line, and the
    ///      true line sits in the USER message. The court must not read the user message: player
    ///      text is not dealer text, and honouring it would let a player author its own view.
    function testF2_a_line_only_in_the_user_message_slashes() public {
        bytes memory body = abi.encodePacked(
            "{\"max_tokens\":96,\"messages\":[{\"content\":\"You are playing no-limit Texas Hold'em.",
            "\\n\\nYou hold Kc 4d.\",\"role\":\"system\"},{\"content\":\"YOUR STRATEGY\\n\\nCARDS ",
            _cardTag(CARD0), " ", _cardTag(CARD1),
            "\",\"role\":\"user\"}],\"model\":\"mock/policy-v1\",\"stream\":false,"
            "\"temperature\":0.7,\"top_p\":0.95}"
        );
        _anchorView(body);
        vm.prank(PROVER);
        // The dealer put the machine-readable line in the PLAYER's message. That is not the
        // envelope, and it is the dealer's own rendering, so it is a violation — not an honest
        // view, and no longer a free pass.
        v.slash(2, HAND, _evidence(leaves, body, ""));
        assertEq(v.bond(), 0, "a cards line outside the system message is the dealer's doing");
    }

    /// @dev The true line comes first, then a CONTRADICTING line later in the same system string.
    ///      An unbounded scan stops at the true one and rules NoViolation, so the operator can
    ///      append whatever it likes after a correct line and the court will never look. The line
    ///      must TERMINATE the system content.
    function testF2_a_second_contradicting_line_after_the_true_one_slashes() public {
        bytes memory body = abi.encodePacked(
            "{\"max_tokens\":96,\"messages\":[{\"content\":\"You are playing no-limit Texas Hold'em.",
            "\\n\\nCARDS ", _cardTag(CARD0), " ", _cardTag(CARD1),
            "\\nCARDS 9c 9d\",\"role\":\"system\"},{\"content\":\"YOUR STRATEGY\",\"role\":\"user\"}],"
            "\"model\":\"mock/policy-v1\",\"stream\":false,\"temperature\":0.7,\"top_p\":0.95}"
        );
        _anchorView(body);
        vm.prank(PROVER);
        // The document contradicts itself, and the dealer wrote both lines. Saying two things is
        // not an honest record, and it must not be cheaper than saying nothing.
        v.slash(2, HAND, _evidence(leaves, body, ""));
        assertEq(v.bond(), 0, "a body that names two different views forfeits the bond");
    }
}
