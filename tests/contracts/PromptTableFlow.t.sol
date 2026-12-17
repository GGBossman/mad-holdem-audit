// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../contracts/PromptTable.sol";
import {MockTableBond} from "../../contracts/mocks/MockTableBond.sol";
import {IPromptVault} from "../../contracts/interfaces/Types.sol";

contract FVault is IPromptVault {
    uint256 public opens;
    uint256 public deposits;
    bool public settled;
    bool public refunded;
    address public winner;
    uint16 public winnerBps;

    function open(address, uint96, uint8) external {
        opens++;
    }

    function deposit(address) external {
        deposits++;
    }

    function settle(address[] calldata winners, uint16[] calldata bps) external {
        settled = true;
        winner = winners[0];
        winnerBps = bps[0];
    }

    function release(address) external {}

    function confiscate(address) external {}

    function refund(address) external {
        refunded = true;
    }

    function escape(address) external {
        refunded = true;
    }

    /// @dev The escrow is live until a test says otherwise (CONTRACT-V2-SPEC B.10).
    function state(address) external pure returns (uint8) {
        return 0; // ESCROW_OPEN
    }
}

contract PromptTableFlowTest is Test {
    uint8 internal constant FOLD = 0;
    uint8 internal constant CHECK = 1;
    uint8 internal constant CALL = 2;
    uint8 internal constant NONE = 15;

    FVault internal vault;
    PromptTable internal t;
    address internal referee;
    address[6] internal w;

    bytes32 internal constant MODEL = keccak256("mock/model/v1");
    bytes32 internal constant PARAMS = keccak256("{}");
    bytes32 internal constant CANON = keccak256("mad-holdem/canon/v1");

    function setUp() public {
        vault = new FVault();
        referee = address(new MockTableBond());
        MockTableBond(referee).setBond(1 ether);
        for (uint8 i = 0; i < 6; i++) {
            w[i] = address(uint160(0x2000 + i));
        }
    }

    /// @dev `free` is now the deploy price, not a switch: entryFee 0 escrows nothing (ADR-0010).
    function _deploy(bool free) internal {
        t = new PromptTable(
            address(0xdead),
            address(vault),
            address(this),
            referee,
            address(0x7EE),
            free ? 0 : 10e6,
            free ? 0 : 1 ether,
            30,
            3600,
            MODEL,
            PARAMS,
            CANON,
            keccak256("salt")
        );
    }

    /// @dev The prompt digest is the whole registration: the profile is the table's, fixed at
    ///      deploy, and the seat secret ceremony is gone (ADR-0017).
    function _registerAll() internal {
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(w[i]);
            t.register(keccak256(abi.encode("prompt", i)), 400);
        }
    }

    function _seal() internal {
        vm.roll(100);
        vm.setBlockhash(99, keccak256("seed-v1"));
        t.seal();
    }

    // ------------------------------------------------------------ registration

    function testRegistrationRecordsTheWalletInSeatOrder() public {
        _deploy(false);
        _registerAll();
        assertEq(t.seatCount(), 6);
        address[6] memory s = t.seats();
        for (uint8 i = 0; i < 6; i++) assertEq(s[i], w[i], "seats are in registration order");
        assertEq(vault.deposits(), 6, "a paid table escrows six entry fees");
    }

    /// The prompt digest and its length are the seat's public commitment, carried by the event
    /// (the struct itself is private, and there is no commit-reveal opening to check).
    function testRegistrationEmitsThePromptDigestAndLength() public {
        _deploy(false);
        bytes32 ph = keccak256(abi.encode("prompt", 0));
        vm.expectEmit(true, true, false, true, address(t));
        emit PromptTable.Registered(0, w[0], ph, 400);
        vm.prank(w[0]);
        t.register(ph, 400);
        assertEq(t.seatCount(), 1);
    }

    function testSeventhSeatReverts() public {
        _deploy(false);
        _registerAll();
        vm.prank(address(0x9999));
        vm.expectRevert(PromptTable.ErrFull.selector);
        t.register(keccak256(abi.encode("prompt", 9)), 400);
    }

    function testDuplicateWalletReverts() public {
        _deploy(false);
        vm.prank(w[0]);
        t.register(keccak256(abi.encode("prompt", 0)), 400);
        vm.prank(w[0]);
        vm.expectRevert(PromptTable.ErrAlreadySeated.selector);
        t.register(keccak256(abi.encode("prompt", 10)), 400);
    }

    /// A paid table may not open play until its bond covers one entry fee per seat (ADR-0011).
    function testSealRequiresTheTableBondOnAPaidTable() public {
        _deploy(false);
        _registerAll();
        vm.roll(100);
        vm.setBlockhash(99, keccak256("seed-v1"));

        MockTableBond(referee).setBond(t.REQUIRED_BOND_WEI() - 1);
        vm.expectRevert(PromptTable.ErrUnderBonded.selector);
        t.seal();

        MockTableBond(referee).setBond(t.REQUIRED_BOND_WEI());
        t.seal();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Sealed), "exactly the required bond");
    }

    /// A free table escrows nothing, so there is no bond to require.
    function testFreeTableSealSkipsTheBond() public {
        _deploy(true);
        _registerAll();
        MockTableBond(referee).setBond(0);
        _seal();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Sealed));
    }

    // --------------------------------------------------------------- free tier

    /// The tier is the deploy price now: a table opened with `entryFee = 0` escrows nothing and
    /// there is no switch or governor that can change that (ADR-0010).
    function testFreeTableEscrowsNothingAndStaysFree() public {
        _deploy(true);
        assertEq(t.tier(), 0, "free tier is fixed at construction");
        assertEq(t.ENTRY_FEE(), 0);
        _registerAll();
        assertEq(vault.deposits(), 0, "a free table escrows nothing");
        assertEq(t.seatCount(), 6, "and still seats six");
    }

    // ------------------------------------------------------------ full game

    /// 45 hands, everyone folds to the big blind: the cheapest way to exercise the whole state
    /// machine (blinds, positions, hand chaining, elimination tracking, settlement).
    function testFullGameReachesSettlement() public {
        _deploy(false);
        _registerAll();
        _seal();

        uint256 totalTx;
        for (uint16 hand = 1; hand <= 45; hand++) {
            t.startHand();
            uint256 guard;
            while (guard++ < 12) {
                uint8 actor = t.liveActor();
                if (actor == 255) break;
                // Everyone folds: the big blind takes the pot without a showdown.
                t.act(FOLD, NONE, bytes32(0), bytes32(0), bytes32(0));
                totalTx++;
            }
            // Settlement now requires each hand to name its published bundle (B.9).
            t.anchorHand(hand, keccak256(abi.encode("bundle", hand)));
        }

        assertEq(t.handCount(), 45);
        assertEq(uint8(t.state()), uint8(PromptTable.State.Playing));

        t.settle();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished));
        assertTrue(t.settledAt() > 0);
        assertTrue(vault.settled(), "the vault records the operator's payout");
        assertEq(vault.winner(), address(this), "the whole escrow is named to the operator");
        assertEq(vault.winnerBps(), 10_000, "one payee, no split");

        vm.expectRevert(PromptTable.ErrNotSealed.selector);
        t.settle();

        uint32[6] memory c = t.chips();
        uint32 sum;
        for (uint8 i = 0; i < 6; i++) {
            sum += c[i];
        }
        assertEq(sum, 15000, "chips conserved over the whole game");
        assertGt(totalTx, 200, "the game actually played");
    }

    /// Settlement before the horizon reverts while two or more seats still have chips.
    function testSettleBeforeHorizonReverts() public {
        _deploy(false);
        _registerAll();
        _seal();
        vm.expectRevert(PromptTable.ErrNothingToSettle.selector);
        t.settle();
    }
    // ------------------------------------------------------- referee surface

    /// There is no governor and no second admin door: only the referee may report fraud, and no
    /// external caller can settle early or move the escrow.
    function testOnlyTheRefereeCanReportFraud() public {
        _deploy(false);
        _registerAll();
        _seal();

        vm.prank(address(0xBAD));
        vm.expectRevert(PromptTable.ErrNotReferee.selector);
        t.onFraud();

        vm.prank(address(0xBAD));
        vm.expectRevert(PromptTable.ErrNothingToSettle.selector);
        t.settle();
    }
}
