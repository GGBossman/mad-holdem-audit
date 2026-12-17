// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../contracts/PromptTable.sol";
import {IPromptVault} from "../../contracts/interfaces/Types.sol";

/// @dev Minimal vault: escrow state + a refund counter. The abandon path only reads `state()` and
///      calls `refund()`, so nothing else is needed.
contract AbandonVault is IPromptVault {
    uint8 public escrowState;
    uint256 public refundCalls;
    uint256 public settleCalls;

    function setState(uint8 s) external {
        escrowState = s;
    }

    function open(address, uint96, uint8) external {}
    function deposit(address) external {}
    function settle(address[] calldata, uint16[] calldata) external { settleCalls++; }
    function release(address) external {}
    function confiscate(address) external {}
    function escape(address) external {}

    function refund(address) external {
        refundCalls++;
        escrowState = 4; // ESCROW_ESCAPED
    }

    function state(address) external view returns (uint8) {
        return escrowState;
    }
}

/// @dev The smallest referee that lets a PAID table seal: `seal()` requires a bond at or above
///      `REQUIRED_BOND_WEI`, so this answers `tableBondOf` with a number that clears it.
contract AbandonReferee {
    fallback(bytes calldata) external returns (bytes memory) {
        if (msg.sig != bytes4(keccak256("tableBondOf(address)"))) revert();
        return abi.encode(uint256(1 ether));
    }
}

/// @dev Exposes the private hand state so a hand can be "ended" without playing 40 turns, and the
///      hand counter so `anchorHand` has a hand to point at.
contract AbandonHarness is PromptTable {
    constructor(
        address token,
        address vault,
        address operator,
        address referee,
        uint96 entryFee,
        uint256 requiredBondWei,
        uint32 turnSeconds
    )
        PromptTable(
            token,
            vault,
            operator,
            referee,
            address(0x7EE),
            entryFee,
            requiredBondWei,
            turnSeconds,
            3600,
            keccak256("v2/model"),
            keccak256("{}"),
            keccak256("v2/canon"),
            keccak256("v2-salt")
        )
    {}

    function setHandCount(uint16 n) external {
        handCount = n;
    }

    function endHand() external {
        _h.inProgress = false;
    }

    function inProgressNow() external view returns (bool) {
        return _h.inProgress;
    }
}

/// @notice D3-02: a table whose operator has stopped working can be closed by anyone after ten
///         days, refunding the payers, so the bond is not locked for ever.
///
///         The clock is written once per HAND (`anchorHand`), not per turn: a per-turn write would
///         cost ~5,000 gas × 461 turns and consume the whole e2e gas budget.
contract AbandonedTableTest is Test {
    uint96 internal constant ENTRY = 1e6; // a paid table: 6 seats × 1 unit
    uint64 internal constant WINDOW = 10 days;

    AbandonVault internal vault;
    AbandonReferee internal referee;
    AbandonHarness internal t;
    address[6] internal w;

    function setUp() public {
        vault = new AbandonVault();
        referee = new AbandonReferee();
        // Anyone may call `anchorHand`, but only the OPERATOR address, so the operator must be
        // this test contract to drive the clock.
        t = new AbandonHarness(address(0xdead), address(vault), address(this), address(referee), ENTRY, 0.001 ether, 30);
        for (uint8 i = 0; i < 6; i++) w[i] = address(uint160(0x4000 + i));
        _registerAndSeal();
    }

    function _registerAndSeal() internal {
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(w[i]);
            t.register(keccak256(abi.encode("prompt", i)), 400);
        }
        vm.roll(100);
        vm.setBlockhash(99, keccak256("seed"));
        t.seal();
    }

    /// The clock starts at seal, so a table that never gets its first hand is abandonable too.
    function test_abandon_clock_starts_at_seal() public {
        assertEq(t.operatorSeenAt(), block.timestamp, "seal is the first operator sighting");
    }

    function test_settle_abandoned_reverts_before_ten_days() public {
        vm.warp(block.timestamp + WINDOW - 1);
        vm.expectRevert(PromptTable.ErrNotAbandoned.selector);
        t.settleAbandoned();
    }

    /// The whole point: at the window it lands, finishes the table, and refunds the payers.
    function test_settle_abandoned_refunds_and_finishes_after_ten_days() public {
        vm.warp(block.timestamp + WINDOW + 1);

        vm.expectEmit(true, false, false, true, address(t));
        emit PromptTable.TableAbandoned(0);
        t.settleAbandoned();

        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished), "the table is finished");
        assertGt(t.settledAt(), 0, "and stamped, so the bond can be released");
        assertEq(vault.refundCalls(), 1, "the payers were refunded, not paid a winner");
        assertEq(vault.settleCalls(), 0, "no payout was named");
    }

    /// P-03 (AUD2-02). A hand left IN PROGRESS when the table is abandoned must stop being
    /// actionable: `settleAbandoned` refunds the escrow and finishes the table, so a later `act`,
    /// `actTimeout` or `showdown` would move chips on a table whose money is already back with the
    /// payers. `settleAbandoned` set `state = Finished` but left `_h.inProgress` true, so all three
    /// still ran (act only stopped at the stale deadline, and a timeout — which is permissionless —
    /// actually folded the seat after the refund).
    function test_act_after_settle_abandoned_reverts() public {
        // A REAL live hand: no endHand() here, or the test would arrange around the finding the
        // way test_settle_abandoned_closes_a_hand_left_in_progress does.
        t.startHand();
        assertTrue(t.inProgressNow(), "the hand really is in progress");

        vm.warp(block.timestamp + WINDOW + 1);
        t.settleAbandoned();

        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished), "the table is finished");
        assertFalse(t.inProgressNow(), "P-03: no hand survives the refund");

        vm.expectRevert(PromptTable.ErrNotPlaying.selector);
        t.act(1, 15, bytes32(0), bytes32(0), bytes32(0)); // check
        vm.expectRevert(PromptTable.ErrNotPlaying.selector);
        t.actTimeout();
        vm.expectRevert(PromptTable.ErrNotPlaying.selector);
        t.showdown();

        // And a refunded table cannot deal again: startHand needs Sealed or Playing.
        vm.expectRevert(PromptTable.ErrNotSealed.selector);
        t.startHand();
    }

    /// Copying the entry fees is the abuse this hatch enables, so it must return them.
    function test_settle_abandoned_never_names_a_winner() public {
        vm.warp(block.timestamp + WINDOW + 1);
        t.settleAbandoned();
        assertEq(vault.settleCalls(), 0);
        assertEq(vault.refundCalls(), 1);
    }

    /// A hand left in progress must not stop the hatch, or an operator who vanishes mid-hand
    /// would still lock the bond for ever (the escape cannot be closed without `showdown`).
    function test_settle_abandoned_closes_a_hand_left_in_progress() public {
        t.setHandCount(1);
        t.endHand(); // the hand ended, but no bundle was ever anchored
        vm.warp(block.timestamp + WINDOW + 1);
        t.settleAbandoned();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished));
    }

    /// Anchoring a hand proves the operator is alive, so the clock restarts from that anchor.
    function test_anchor_resets_the_abandon_clock() public {
        t.setHandCount(1);
        t.endHand();
        vm.warp(block.timestamp + 5 days);
        t.anchorHand(1, keccak256("bundle-1"));

        assertEq(t.operatorSeenAt(), block.timestamp, "the anchor is the newest sighting");

        // 10 days from SEAL but only 5 from the anchor: not abandoned yet.
        vm.warp(block.timestamp + WINDOW - 1);
        vm.expectRevert(PromptTable.ErrNotAbandoned.selector);
        t.settleAbandoned();

        // 10 days from the anchor: abandoned.
        vm.warp(block.timestamp + 1);
        t.settleAbandoned();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished));
    }

    /// An unsealed table has no escrow to refund and no operator work to time out.
    function test_settle_abandoned_needs_a_sealed_table() public {
        AbandonHarness fresh =
            new AbandonHarness(address(0xdead), address(vault), address(this), address(referee), ENTRY, 0.001 ether, 30);
        vm.warp(block.timestamp + WINDOW + 1);
        vm.expectRevert(PromptTable.ErrNotSealed.selector);
        fresh.settleAbandoned();
    }

    /// A second call must not refund twice; the table is already finished.
    function test_settle_abandoned_is_once() public {
        vm.warp(block.timestamp + WINDOW + 1);
        t.settleAbandoned();
        uint256 refunds = vault.refundCalls();
        vm.expectRevert(PromptTable.ErrNotSealed.selector);
        t.settleAbandoned();
        assertEq(vault.refundCalls(), refunds, "no second refund");
    }

    /// An escrow that already escaped has nothing to refund, and `refund()` reverts
    /// `EscrowClosed`. The hatch must still close the table, or a departed operator after an
    /// escape would lock the bond a second way.
    function test_settle_abandoned_survives_an_already_escaped_escrow() public {
        vault.setState(4); // ESCROW_ESCAPED
        vm.warp(block.timestamp + WINDOW + 1);
        t.settleAbandoned();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished), "the table still finished");
        assertEq(vault.refundCalls(), 0, "there was nothing left to refund");
    }

    /// The bond must outlive the hatch: the referee's window is what gates withdrawal, and a
    /// 10-day silence is far inside it only if the window is short — so the hatch must record a
    /// timestamp the referee can read (that is what `settledAt` above proves).
    function test_abandon_records_settledat_for_the_referee() public {
        vm.warp(block.timestamp + WINDOW + 1);
        uint64 before = uint64(block.timestamp);
        t.settleAbandoned();
        assertEq(t.settledAt(), before);
    }
}
