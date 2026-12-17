// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {ReceiptVerifier} from "../../contracts/ReceiptVerifier.sol";

/// @dev The minimum a table must answer for the three slash classes to be attempted.
contract R05Table {
    bytes32 public chain;
    uint64 public settledAt = 1;
    uint256 public fraudCalls;

    function setChain(bytes32 c) external {
        chain = c;
    }

    function onFraud() external {
        fraudCalls += 1;
    }

    function receiptChainOf(uint16) external view returns (bytes32) {
        return chain;
    }

    function holeCards(uint16, uint8) external pure returns (uint8, uint8) {
        return (0, 0);
    }
}

/// @notice R-05 (PHASE1-REGISTER, High, still open): a table can settle on fabricated hashes.
///
///         The operator anchors a chain whose leaves were never produced by any model call, so
///         `reqHash` and `respHash` are hashes of text nobody ever sent or received. Detection
///         exists (`pp-verify` replays the body); no remedy does, because every slash class needs
///         evidence that reproduces a leaf the chain actually holds, and a fabricated leaf satisfies
///         that trivially — the hash was chosen to match.
///
///         This is NOT D1-1. D1-1 is about a bad `sigHash` making F3 inert; R-05 is about there
///         being nothing worth proving even when every check works. Both are open.
contract R05FabricatedHashes is Test {
    ReceiptVerifier internal v;
    R05Table internal tbl;

    address internal PROVER = address(0xBEEF);
    address internal TREASURY = address(0x7A5);
    address internal TEE = address(0x7EE);
    uint256 internal constant BOND = 1 ether;

    function setUp() public {
        tbl = new R05Table();
        v = new ReceiptVerifier(address(tbl), TREASURY, TEE, BOND, 7 days);
        vm.deal(address(this), BOND);
        v.depositBond{value: BOND}();
    }

    /// The shape R-05 describes: `reqHash = respHash = keccak256("never sent")`, anchored as a leaf
    /// the contract accepts, then every slash class attempted against it.
    function test_a_chain_of_fabricated_hashes_cannot_be_slashed() public {
        bytes32 fabricated = keccak256("never sent");

        bytes32[] memory w = new bytes32[](9);
        w[0] = fabricated; // reqHash
        w[1] = fabricated; // respHash
        w[2] = bytes32(uint256(0x11)); // model id
        w[3] = bytes32(uint256(0x22)); // params
        w[4] = bytes32(uint256(1)); // turn
        w[5] = bytes32(uint256(3)); // seat
        w[6] = bytes32(uint256(3)); // kind
        w[7] = bytes32(uint256(2)); // size
        w[8] = keccak256("never signed"); // sigHash

        // The table anchors the fabricated leaf as hand 1 and names a bundle. Nothing on chain can
        // tell it from a real one: the hashes are just words.
        tbl.setChain(keccak256(abi.encode(bytes32(0), fabricated)));

        // A body that hashes to the fabricated response cannot be produced (sha256 preimage), so
        // each class is attempted with a real body and fails to reproduce the anchored leaf. The
        // finding is that this is the ONLY outcome available: no evidence can ever match a hash
        // chosen at random, so the fabricated record is unpunishable by construction.
        bytes memory body = abi.encodePacked("MOVE|3|2\nthe board decides");

        for (uint8 class = 2; class <= 4; class++) {
            vm.prank(PROVER);
            try v.slash(class, 1, abi.encode(w, uint256(0), body, bytes(""))) {
                fail("a fabricated record was slashed");
            } catch (bytes memory err) {
                bytes4 sel = bytes4(err);
                assertTrue(
                    sel == ReceiptVerifier.BadBody.selector || sel == ReceiptVerifier.BadRecord.selector
                        || sel == ReceiptVerifier.NoViolation.selector,
                    "refused, but for a reason"
                );
            }
        }

        assertEq(v.bond(), BOND, "R-05: the bond survives a fabricated record");
        assertEq(tbl.fraudCalls(), 0, "R-05: fraud is never reported");
    }

    /// The part that matters for the register: this is not a bug in one check, it is the absence of
    /// a remedy. A leaf whose hash was CHOSEN has no preimage anyone can produce, so "reproduce the
    /// anchored root" — the guard every class relies on — is satisfiable by an attacker and
    /// unsatisfiable by an honest prover.
    function test_the_guard_is_satisfiable_by_the_attacker_alone() public pure {
        bytes32 fabricated = keccak256("never sent");
        bytes32 rebuilt = keccak256(abi.encode(bytes32(0), fabricated));
        assertTrue(rebuilt != bytes32(0), "the fabricated root is a well-formed root");
        // There is no constraint tying a leaf's hashes to anything the model produced; the only tie
        // is `sigHash`, which R-05's attacker also chooses.
    }
}
