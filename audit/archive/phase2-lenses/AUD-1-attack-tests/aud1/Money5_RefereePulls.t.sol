// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {PromptVault} from "../../../contracts/PromptVault.sol";
import {ReceiptVerifier} from "../../../contracts/ReceiptVerifier.sol";
import {Aud1Base} from "./Aud1Base.sol";

/// @dev A prover that is a contract: its 5% arrival is the verifier's one ETH callback, so it tries
///      to reenter both value-moving verbs from inside `receive`.
contract ReenteringProver {
    ReceiptVerifier public immutable V;

    uint256 public reentries;
    bool public slashRefused;
    bool public bondRefused;

    constructor(ReceiptVerifier v) {
        V = v;
    }

    function attack(bytes calldata evidence) external {
        V.slash(4, 7, evidence);
    }

    receive() external payable {
        reentries += 1;
        try V.slash(4, 7, bytes("")) {
            slashRefused = false;
        } catch {
            slashRefused = true;
        }
        try V.withdrawBond(1) {
            bondRefused = false;
        } catch {
            bondRefused = true;
        }
    }
}

/// @dev A table with a real vault, a settable chain and a payee: enough for the referee's
///      post-release report and a six-payer escrow.
contract SlashTable {
    PromptVault public immutable VAULT;
    uint64 public settledAt;
    bytes32 public chain;
    address public payee;
    address public OPERATOR;

    constructor(PromptVault v, uint96 fee) {
        VAULT = v;
        payee = address(this);
        OPERATOR = msg.sender;
        v.open(address(this), fee, 6);
    }

    function setChain(bytes32 c) external {
        chain = c;
    }

    function setOperator(address op) external {
        OPERATOR = op;
    }

    function deposit(address payer) external {
        VAULT.deposit(payer);
    }

    function settleNow() external {
        address[] memory w = new address[](1);
        w[0] = payee;
        uint16[] memory b = new uint16[](1);
        b[0] = 10_000;
        VAULT.settle(w, b);
        settledAt = uint64(block.timestamp);
    }

    function onFraud() external {
        VAULT.confiscate(address(this));
    }

    function receiptChainOf(uint16) external view returns (bytes32) {
        return chain;
    }

    function holeCards(uint16, uint8) external pure returns (uint8, uint8) {
        return (0, 0);
    }
}

/// @dev A table whose `onFraud` always reverts: the report must not undo the slash.
contract RefusingTable {
    uint64 public settledAt;
    bytes32 public chain;
    address public OPERATOR;
    uint256 public reports;

    function setChain(bytes32 c) external {
        chain = c;
    }

    function receiptChainOf(uint16) external view returns (bytes32) {
        return chain;
    }

    function holeCards(uint16, uint8) external pure returns (uint8, uint8) {
        return (0, 0);
    }

    function onFraud() external {
        revert("nothing to confiscate");
    }
}

/// @notice AUD-1 lens: the referee's ETH pulls — the 5% `_send` to an arbitrary caller, the 95%
///         pull-payment claim, and the low-level `onFraud` report that must never undo a slash.
contract Money5RefereePulls is Aud1Base {
    uint256 internal constant ONE = 1 ether;

    function setUp() public {
        _baseSetUp();
    }

    function test_prover_receive_cannot_reenter_the_verifier() public {
        (ReceiptVerifier v, PromptVault vlt, SlashTable t) = _wired();
        t.settleNow();
        vm.deal(operatorAddr, ONE);
        vm.prank(operatorAddr);
        v.depositBond{value: ONE}();

        ReenteringProver p = new ReenteringProver(v);
        (bytes32[] memory leaves, bytes memory body) = _fraudHand(t);
        p.attack(abi.encode(leaves, uint256(0), body, bytes("")));

        assertEq(p.reentries(), 1, "the 5% payment did call back");
        assertTrue(p.slashRefused(), "a second slash is Reentrant");
        assertTrue(p.bondRefused(), "a bond withdrawal from the callback is Reentrant");
        assertEq(v.bond(), 0, "the bond was forfeited exactly once");
        assertEq(address(p).balance, ONE * 500 / 10_000, "one 5% payment");
        assertEq(v.penalties(treasury), ONE * 9_500 / 10_000, "one 95% claim");
    }

    /// @notice The boundary, stated honestly: after `release` the escrow's refund remedy is gone
    ///         (`onFraud` reverts inside the low-level call) but the bond still forfeits. The
    ///         payers keep nothing and the operator keeps the released payout — the bond, not the
    ///         escrow, is the only thing left to take.
    function test_slash_after_release_takes_only_the_bond() public {
        (ReceiptVerifier v, PromptVault vlt, SlashTable t) = _wired();
        _fundSeats(address(vlt), address(token));
        for (uint8 i; i < 6; i++) {
            vm.startPrank(seat[i]);
            vlt.authorizeTable(address(t), ENTRY);
            vm.stopPrank();
            t.deposit(seat[i]);
        }
        t.settleNow();
        vm.deal(operatorAddr, ONE);
        vm.prank(operatorAddr);
        v.depositBond{value: ONE}();

        vm.warp(T0 + 7 days + 1);
        vlt.release(address(t));
        assertEq(vlt.creditOf(address(t), address(t)), 5_700_000, "operator credited");

        (bytes32[] memory leaves, bytes memory body) = _fraudHand(t);
        vm.prank(makeAddr("late-prover"));
        v.slash(4, 7, abi.encode(leaves, uint256(0), body, bytes("")));

        assertTrue(v.slashed(), "the slash stands");
        assertEq(v.bond(), 0, "the bond is gone");
        for (uint8 i; i < 6; i++) {
            assertEq(vlt.creditOf(address(t), seat[i]), 0, "the payers were not refunded");
        }
        assertEq(vlt.creditOf(address(t), address(t)), 5_700_000, "the released payout was not clawed back");
    }

    function test_a_reverting_onfraud_does_not_undo_the_slash() public {
        RefusingTable t = new RefusingTable();
        ReceiptVerifier v = new ReceiptVerifier(address(t), treasury, teeAddr, BOND, 7 days);
        vm.deal(operatorAddr, ONE);
        vm.prank(operatorAddr);
        v.depositBond{value: ONE}();

        (bytes32[] memory leaves, bytes memory body) = _fraudHandFor(address(t));
        address prover = makeAddr("prover-refused");
        vm.prank(prover);
        v.slash(4, 7, abi.encode(leaves, uint256(0), body, bytes("")));

        assertTrue(v.slashed(), "the slash stands even though the table refused the report");
        assertEq(prover.balance, ONE * 500 / 10_000, "the prover was still paid");
        assertEq(v.penalties(treasury), ONE * 9_500 / 10_000);
    }

    function test_slash_with_no_bond_reverts() public {
        (ReceiptVerifier v,, SlashTable t) = _wired();
        (bytes32[] memory leaves, bytes memory body) = _fraudHand(t);
        vm.expectRevert(ReceiptVerifier.InsufficientBond.selector);
        v.slash(4, 7, abi.encode(leaves, uint256(0), body, bytes("")));
    }

    function test_slash_on_a_chain_the_table_never_anchored_reverts() public {
        (ReceiptVerifier v,, SlashTable t) = _wired();
        vm.deal(operatorAddr, ONE);
        vm.prank(operatorAddr);
        v.depositBond{value: ONE}();

        (bytes32[] memory leaves, bytes memory body) = _fraudHand(t);
        leaves[0] = keccak256("tampered"); // the leaf no longer hashes to the anchored root
        vm.expectRevert(ReceiptVerifier.BadRecord.selector);
        v.slash(4, 7, abi.encode(leaves, uint256(0), body, bytes("")));
        assertEq(v.bond(), ONE, "no bond moved");
    }

    // ------------------------------------------------------------------- helpers

    function _wired() internal returns (ReceiptVerifier v, PromptVault vlt, SlashTable t) {
        uint256 n = vm.getNonce(address(this));
        address tableAddr = vm.computeCreateAddress(address(this), n + 2);
        v = new ReceiptVerifier(tableAddr, treasury, teeAddr, BOND, 7 days);
        vlt = new PromptVault(address(token), treasury, address(v), FEE_BPS, ESCAPE, 7 days);
        t = new SlashTable(vlt, ENTRY);
        require(address(t) == tableAddr, "table address prediction drifted");
        t.setOperator(operatorAddr);
    }

    function _fraudHand(SlashTable t) internal returns (bytes32[] memory leaves, bytes memory body) {
        (leaves, body) = _buildFraud();
        t.setChain(_root(leaves));
    }

    function _fraudHandFor(address t) internal returns (bytes32[] memory leaves, bytes memory body) {
        (leaves, body) = _buildFraud();
        RefusingTable(t).setChain(_root(leaves));
    }

    function _buildFraud() internal pure returns (bytes32[] memory leaves, bytes memory body) {
        body = bytes("MOVE|0|F\nthe model folded");
        bytes32 respHash = sha256(body);
        bytes32[] memory w = new bytes32[](9);
        w[0] = sha256("aud1-request-7");
        w[1] = respHash;
        w[2] = keccak256("aud1/model");
        w[3] = keccak256("{}");
        w[4] = bytes32(uint256(1));
        w[5] = bytes32(uint256(2));
        w[6] = bytes32(uint256(3));
        w[7] = bytes32(uint256(2));
        w[8] = bytes32(0);
        leaves = w;
    }

    function _root(bytes32[] memory w) internal pure returns (bytes32) {
        bytes32 leaf = keccak256(abi.encode(w[0], w[1], w[2], w[3], w[4], w[5], w[6], w[7], w[8]));
        return keccak256(abi.encode(bytes32(0), leaf));
    }
}
