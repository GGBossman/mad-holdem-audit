// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {ReceiptVerifier} from "../../contracts/ReceiptVerifier.sol";

/// @dev Enough of a table for the referee to read: a chain, a settled time, and hole cards.
contract D12Table {
    bytes32 public chain;
    uint64 public settledAt = 1;
    mapping(uint16 => mapping(uint8 => uint256)) internal hole;
    uint256 public fraudCalls;

    function setChain(bytes32 c) external {
        chain = c;
    }

    function setHole(uint16 hand, uint8 seat, uint8 c0, uint8 c1) external {
        hole[hand][seat] = (uint256(c0) << 8) | c1;
    }

    function onFraud() external {
        fraudCalls += 1;
    }

    function receiptChainOf(uint16) external view returns (bytes32) {
        return chain;
    }

    function holeCards(uint16 hand, uint8 seat) external view returns (uint8, uint8) {
        uint256 packed = hole[hand][seat];
        return (uint8(packed >> 8), uint8(packed));
    }
}

/// @notice DELTA-1 D1-2: the leaf a body identifies was chosen by its hash alone and the loop
///         returned at the first match, so two leaves sharing a response hash meant the second was
///         never examined — an operator anchors an honest leaf first and a relabelled one behind
///         it, and neither F3 nor F4 ever sees the second. Evidence that identifies two records
///         must now be refused rather than resolved in the operator's favour.
contract D12DuplicateHash is Test {
    ReceiptVerifier internal v;
    D12Table internal tbl;

    address internal PROVER = address(0xBEEF);
    address internal TREASURY = address(0x7A5);
    address internal TEE = address(0x7EE);
    uint256 internal constant BOND = 1 ether;

    function setUp() public {
        tbl = new D12Table();
        v = new ReceiptVerifier(address(tbl), TREASURY, TEE, BOND, 7 days);
        vm.deal(address(this), BOND);
        v.depositBond{value: BOND}();
    }

    function _leaf(bytes32 reqHash, bytes32 respHash, uint16 turn, uint8 seat, uint8 kind, uint8 size)
        private
        pure
        returns (bytes32[] memory w)
    {
        w = new bytes32[](9);
        w[0] = reqHash;
        w[1] = respHash;
        w[2] = bytes32(uint256(0x11));
        w[3] = bytes32(uint256(0x22));
        w[4] = bytes32(uint256(turn));
        w[5] = bytes32(uint256(seat));
        w[6] = bytes32(uint256(kind));
        w[7] = bytes32(uint256(size));
        w[8] = bytes32(uint256(0x33));
    }

    function _chain(bytes32[] memory w) private pure returns (bytes32 chain) {
        for (uint256 i = 0; i < w.length; i += 9) {
            bytes32 leaf;
            assembly {
                // keccak over the nine words in place, matching _leafHash's preimage
                leaf := keccak256(add(add(w, 0x20), mul(i, 0x20)), mul(9, 0x20))
            }
            chain = keccak256(abi.encode(chain, leaf));
        }
    }

    function _twoLeavesOneRespHash() private pure returns (bytes32[] memory w) {
        bytes32 req = bytes32(uint256(0xAA));
        bytes32 resp = bytes32(uint256(0xBB));
        w = new bytes32[](18);
        bytes32[] memory a = _leaf(req, resp, 1, 3, 3, 2); // an honest-looking leaf
        bytes32[] memory b = _leaf(req, resp, 2, 3, 0, 15); // a relabelled one, same response
        for (uint256 i = 0; i < 9; i++) {
            w[i] = a[i];
            w[9 + i] = b[i];
        }
    }

    /// A body that matches NO leaf in the hand is refused, and the bond does not move.
    ///
    /// This test was previously named `test_evidence_naming_two_leaves_is_refused` and accepted
    /// either `BadBody()` or a hand-computed `AmbiguousLeaf()` selector — an error that does not
    /// exist anywhere in `contracts/` (`grep -rn AmbiguousLeaf contracts/` → 0). It therefore
    /// passed on any body at all and certified nothing: the D1-2 fix is position naming, and the
    /// `AmbiguousLeaf` error it appeared to test was an interim shape replaced at `af89153`.
    /// A test that accepts a selector nothing can revert with is a test of the empty set.
    ///
    /// What IS provable here: an arbitrary body has no matching leaf, so it is `BadBody`. The
    /// duplicate-leaf property itself is proved by the position tests below, which construct real
    /// twins instead of asserting a refactor's error name.
    function test_a_body_matching_no_leaf_is_refused_and_moves_no_bond() public {
        bytes32[] memory w = _twoLeavesOneRespHash();
        tbl.setChain(_chain(w));

        bytes memory body = abi.encodePacked("MOVE|3|2\nthe board decides");
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadBody.selector);
        v.slash(4, 1, abi.encode(w, uint256(0), body, bytes("")));
        assertEq(v.bond(), BOND, "no bond moved on evidence that matches nothing");
    }

    // ---------------------------------------------------------------- D1-2, closed by position

    /// The attack D1-2 names, made real: an honest leaf and a RELABELLED twin share one response.
    /// The response genuinely says `MOVE|3|2` (bet two-thirds); the honest leaf records 3/2 and the
    /// relabelled one records 0/15 (fold). With hash-only matching the second leaf is either never
    /// examined (v1) or makes the evidence ambiguous so nothing can be proven (AmbiguousLeaf).
    ///
    /// Naming the leaf by its POSITION in the hand removes the ambiguity: the prover points at the
    /// relabelled turn, the verifier checks that one leaf's respHash against the body, and the
    /// mismatch between the body and the leaf's recorded move is slashable.
    function test_a_relabelled_twin_is_slashable_when_named_by_position() public {
        bytes memory body = abi.encodePacked("MOVE|3|2\nthe board decides");
        bytes32 resp = sha256(body);
        bytes32 req = bytes32(uint256(0xAA));
        bytes32[] memory w = new bytes32[](18);
        bytes32[] memory honest = _leaf(req, resp, 1, 3, 3, 2);
        bytes32[] memory relabelled = _leaf(req, resp, 2, 3, 0, 15);
        for (uint256 i = 0; i < 9; i++) {
            w[i] = honest[i];
            w[9 + i] = relabelled[i];
        }
        tbl.setChain(_chain(w));

        // Leaf index 1 = the relabelled turn.
        vm.prank(PROVER);
        v.slash(4, 1, abi.encode(w, uint256(1), body, bytes("")));

        assertEq(v.bond(), 0, "the relabelled twin was punished");
        assertEq(tbl.fraudCalls(), 1, "the table was told");
    }

    /// The control: pointing at the HONEST twin proves nothing, so a prover cannot slash a table
    /// by aiming at the leaf whose recorded move matches the signed response.
    function test_pointing_at_the_honest_twin_is_no_violation() public {
        bytes memory body = abi.encodePacked("MOVE|3|2\nthe board decides");
        bytes32 resp = sha256(body);
        bytes32 req = bytes32(uint256(0xAA));
        bytes32[] memory w = new bytes32[](18);
        bytes32[] memory honest = _leaf(req, resp, 1, 3, 3, 2);
        bytes32[] memory relabelled = _leaf(req, resp, 2, 3, 0, 15);
        for (uint256 i = 0; i < 9; i++) {
            w[i] = honest[i];
            w[9 + i] = relabelled[i];
        }
        tbl.setChain(_chain(w));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(4, 1, abi.encode(w, uint256(0), body, bytes("")));
        assertEq(v.bond(), BOND);
    }

    /// The position must exist, and the body must be THAT leaf's — pointing a body at a leaf it
    /// does not hash to is not evidence about that leaf.
    function test_a_position_outside_the_hand_or_a_mismatched_body_is_refused() public {
        bytes memory body = abi.encodePacked("MOVE|3|2\nthe board decides");
        bytes32[] memory w = _leaf(bytes32(uint256(0xAA)), sha256(body), 1, 3, 0, 15);
        tbl.setChain(_chain(w));

        vm.startPrank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, 1, abi.encode(w, uint256(1), body, bytes("")));

        bytes memory other = abi.encodePacked("MOVE|0|F\nsomething else");
        vm.expectRevert(ReceiptVerifier.BadBody.selector);
        v.slash(4, 1, abi.encode(w, uint256(0), other, bytes("")));
        vm.stopPrank();
        assertEq(v.bond(), BOND);
    }
}
