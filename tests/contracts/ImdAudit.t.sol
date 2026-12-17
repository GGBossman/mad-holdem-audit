// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../contracts/PromptTable.sol";
import {PromptVault} from "../../contracts/PromptVault.sol";
import {ReceiptVerifier, courtTryParseMove} from "../../contracts/ReceiptVerifier.sol";
import {MockERC20} from "../../contracts/mocks/MockERC20.sol";
import {MockTableBond} from "../../contracts/mocks/MockTableBond.sol";
import {IPromptVault} from "../../contracts/interfaces/Types.sol";
import {V2Harness, StateVault, BondReferee} from "./ContractV2.t.sol";

/// IMD swarm audit (imd.fun job 88614145, mirror 09d4210 = tag v0.9.0-audit). Seven findings, held
/// as properties: every test here fails on 5b9c12c and passes on the fix.

// ============================================================================= 1. gas-starved slash
// ReceiptVerifier._forfeit reports the fraud with an unchecked low-level call. A slash sent with
// just enough gas for the outer frame succeeded while onFraud() ran out of gas, so the escrow was
// never confiscated and the six entry fees were locked forever.
contract ImdGasStarvedSlashTest is Test {
    uint96 constant ENTRY = 1_000_000;
    uint256 constant BOND = 0.006 ether;
    bytes constant BODY = "the model's reply carried no MOVE line";

    MockERC20 token;
    PromptVault vault;
    ReceiptVerifier rv;
    PromptTable table;
    address operator = makeAddr("operator");
    address treasury = makeAddr("treasury");
    address tee = makeAddr("tee");
    address prover = makeAddr("prover");
    address[6] payers;
    bytes32[] leaves;

    function setUp() public {
        vm.warp(1_700_000_000);
        vm.roll(100);
        token = new MockERC20("Mock USD", "mUSD", 18);
        uint64 n = vm.getNonce(address(this));
        address rvAddr = vm.computeCreateAddress(address(this), n + 1);
        address tableAddr = vm.computeCreateAddress(address(this), n + 2);
        vault = new PromptVault(address(token), treasury, rvAddr, 500, 24 hours, 1 hours);
        rv = new ReceiptVerifier(tableAddr, treasury, tee, BOND, 7 days);
        table = new PromptTable(
            address(token), address(vault), operator, address(rv), tee, ENTRY, BOND, 90, 8 hours,
            bytes32("model"), bytes32("params"), bytes32("canon"), bytes32("salt")
        );
        assertEq(address(rv), rvAddr);
        assertEq(address(table), tableAddr);

        for (uint256 i; i < 6; ++i) {
            address p = makeAddr(string.concat("payer", vm.toString(i)));
            payers[i] = p;
            token.mint(p, ENTRY);
            vm.startPrank(p);
            token.approve(address(vault), ENTRY);
            vault.authorizeTable(address(table), ENTRY);
            table.register(keccak256(abi.encode("prompt", i)), 100);
            vm.stopPrank();
        }
        vm.deal(operator, BOND);
        vm.prank(operator);
        rv.depositBond{value: BOND}();
        table.seal();

        for (uint16 h = 1; h <= 45; ++h) {
            table.startHand();
            while (table.inProgress()) {
                uint8 seat = table.liveActor();
                bytes32 req = keccak256(abi.encode("req", h, seat));
                bytes32 sig = keccak256(abi.encode("sig", h, seat));
                bytes32 resp = sha256(BODY);
                vm.prank(operator);
                table.act(0, 15, req, resp, sig);
                if (h == 1) {
                    leaves.push(req);
                    leaves.push(resp);
                    leaves.push(bytes32("model"));
                    leaves.push(bytes32("params"));
                    leaves.push(bytes32(uint256(table.turnIndex())));
                    leaves.push(bytes32(uint256(seat)));
                    leaves.push(bytes32(uint256(0)));
                    leaves.push(bytes32(uint256(15)));
                    leaves.push(sig);
                }
            }
            vm.prank(operator);
            table.anchorHand(h, keccak256(abi.encode("bundle", h)));
        }
        table.settle();
        assertEq(vault.state(address(table)), 1, "escrow is SETTLED, named to the operator, unreleased");
    }

    function _slashCall() internal view returns (bytes memory) {
        return abi.encodeCall(rv.slash, (4, 1, abi.encode(leaves, uint256(0), BODY, bytes(""))));
    }

    /// Control: with ample gas the slash confiscates and every payer is refunded.
    function test_control_a_slash_with_ample_gas_refunds_the_payers() public {
        vm.prank(prover);
        (bool ok,) = address(rv).call(_slashCall());
        assertTrue(ok);
        assertEq(vault.state(address(table)), 3, "CONFISCATED");
        for (uint256 i; i < 6; ++i) {
            assertEq(vault.creditOf(address(table), payers[i]), ENTRY);
        }
    }

    /// A slash that succeeds refunds the payers at every gas limit.
    function test_a_slash_that_succeeds_refunds_the_payers_at_every_gas_limit() public {
        bytes memory data = _slashCall();
        uint256 snap = vm.snapshotState();
        uint256 starved;
        uint256 succeeded;
        for (uint256 g = 100_000; g <= 900_000; g += 4_000) {
            vm.cool(address(vault));
            vm.cool(address(table));
            vm.cool(address(rv));
            vm.prank(prover);
            (bool ok,) = address(rv).call{gas: g}(data);
            if (ok) {
                succeeded++;
                if (vault.state(address(table)) != 3) {
                    starved = g;
                    break;
                }
            }
            vm.revertToState(snap);
        }

        assertGt(succeeded, 0, "control: the sweep reaches a gas limit where the slash lands");
        assertEq(starved, 0, "slash() succeeded while onFraud() ran out of gas: escrow left unreleasable");
    }
}

// ============================================================================= 2. F2 message identity
contract ImdF2MockTable {
    bytes32 public chain;
    address public OPERATOR = address(0xBEEF);
    bool public fraud;
    function setChain(bytes32 c) external { chain = c; }
    function settledAt() external pure returns (uint64) { return 0; }
    function receiptChainOf(uint16) external view returns (bytes32) { return chain; }
    function holeCards(uint16, uint8 seat) external pure returns (uint8, uint8) {
        if (seat == 0) return (50, 12); // Ah 5c
        return (45, 46); // Kd Kh
    }
    function onFraud() external { fraud = true; }
}

contract ImdF2SystemMessageTest is Test {
    ImdF2MockTable table;
    ReceiptVerifier rv;

    function setUp() public {
        table = new ImdF2MockTable();
        rv = new ReceiptVerifier(address(table), address(0xA11CE), address(0x7EE), 0.006 ether, 7 days);
        rv.depositBond{value: 0.006 ether}();
    }

    function _anchor(bytes memory body) internal returns (bytes32[] memory w) {
        w = new bytes32[](9);
        w[0] = sha256(body);
        w[1] = keccak256("resp");
        w[2] = keccak256("model");
        w[3] = keccak256("params");
        w[4] = bytes32(uint256(1));
        w[5] = bytes32(uint256(0));
        w[6] = bytes32(uint256(2));
        w[7] = bytes32(uint256(15));
        w[8] = keccak256("sig");
        bytes32 leaf = keccak256(abi.encode(w[0], w[1], w[2], w[3], w[4], w[5], w[6], w[7], w[8]));
        table.setChain(keccak256(abi.encode(bytes32(0), leaf)));
    }

    /// Control: the same foreign cards in the (only) system message are slashed today.
    function test_control_foreign_cards_in_system_message_are_slashed() public {
        bytes memory body = bytes(
            '{"messages":[{"content":"You are one seat at a six-seat table.\\n\\nCARDS Kd Kh","role":"system"},'
            '{"content":"my strategy","role":"user"}],"model":"m"}'
        );
        rv.slash(2, 1, abi.encode(_anchor(body), uint256(0), body, bytes("")));
        assertTrue(rv.slashed());
    }

    /// Decoy first message (role user) carrying the true cards; the real system message tells the
    /// model it holds seat 1's Kd Kh.
    function test_decoy_first_message_hides_foreign_cards() public {
        bytes memory body = bytes(
            '{"messages":[{"content":"CARDS Ah 5c","role":"user"},'
            '{"content":"You are one seat at a six-seat table.\\n\\nCARDS Kd Kh","role":"system"},'
            '{"content":"my strategy","role":"user"}],"model":"m"}'
        );
        rv.slash(2, 1, abi.encode(_anchor(body), uint256(0), body, bytes("")));
        assertTrue(rv.slashed(), "anchored request feeding seat 0 another seat's cards must forfeit");
        assertTrue(table.fraud());
    }

    /// Honest system message first, then a second system message with seat 1's cards.
    function test_second_system_message_with_foreign_cards() public {
        bytes memory body = bytes(
            '{"messages":[{"content":"SYS\\n\\nCARDS Ah 5c","role":"system"},'
            '{"content":"CARDS Kd Kh","role":"system"},{"content":"my strategy","role":"user"}],"model":"m"}'
        );
        rv.slash(2, 1, abi.encode(_anchor(body), uint256(0), body, bytes("")));
        assertTrue(rv.slashed());
    }

    /// The honest body — one system message ending in the seat's own cards — is not a violation.
    function test_control_honest_body_is_not_a_violation() public {
        bytes memory body = bytes(
            '{"messages":[{"content":"SYS\\n\\nCARDS Ah 5c","role":"system"},'
            '{"content":"my strategy","role":"user"}],"model":"m"}'
        );
        bytes32[] memory w = _anchor(body);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        rv.slash(2, 1, abi.encode(w, uint256(0), body, bytes("")));
    }

    receive() external payable {}
}

// ============================================================================= 3. cancel after escape
contract ImdCancelAfterEscapeTest is Test {
    uint96 constant ENTRY = 1_000_000;
    uint256 constant BOND = 0.006 ether;
    MockERC20 token;
    PromptVault vault;
    ReceiptVerifier rv;
    PromptTable table;
    address operator = makeAddr("operator");
    address treasury = makeAddr("treasury");
    address tee = makeAddr("tee");

    function setUp() public {
        vm.warp(1_700_000_000);
        token = new MockERC20("Mock USD", "mUSD", 18);
        uint64 n = vm.getNonce(address(this));
        address rvAddr = vm.computeCreateAddress(address(this), n + 1);
        address tableAddr = vm.computeCreateAddress(address(this), n + 2);
        vault = new PromptVault(address(token), treasury, rvAddr, 500, 24 hours, 1 hours);
        rv = new ReceiptVerifier(tableAddr, treasury, tee, BOND, 7 days);
        table = new PromptTable(
            address(token), address(vault), operator, address(rv), tee, ENTRY, BOND, 90, 8 hours,
            bytes32("model"), bytes32("params"), bytes32("canon"), bytes32("salt")
        );
        for (uint256 i; i < 3; ++i) {
            address p = makeAddr(string.concat("payer", vm.toString(i)));
            token.mint(p, ENTRY);
            vm.startPrank(p);
            token.approve(address(vault), ENTRY);
            vault.authorizeTable(address(table), ENTRY);
            table.register(keccak256(abi.encode("prompt", i)), 100);
            vm.stopPrank();
        }
        vm.deal(operator, BOND);
        vm.prank(operator);
        rv.depositBond{value: BOND}();
    }

    function test_cancel_still_works_after_escape_and_the_bond_comes_back() public {
        vm.warp(table.OPENED_AT() + 24 hours);
        vm.prank(makeAddr("anyone"));
        vault.escape(address(table));

        table.cancel();
        assertGt(table.settledAt(), 0, "terminal state writes settledAt");

        vm.warp(block.timestamp + 7 days + 1 hours + 1);
        uint256 before = operator.balance;
        vm.prank(operator);
        rv.withdrawBond(BOND);
        assertEq(operator.balance - before, BOND, "bond returned to the operator");
    }
}

// ============================================================================= 4. court grammar
contract ImdGrammarMockTable {
    bytes32 public chain;
    address public OPERATOR = address(0xBEEF);
    bool public fraud;
    function setChain(bytes32 c) external { chain = c; }
    function settledAt() external pure returns (uint64) { return 0; }
    function receiptChainOf(uint16) external view returns (bytes32) { return chain; }
    function holeCards(uint16, uint8) external pure returns (uint8, uint8) { return (50, 12); }
    function onFraud() external { fraud = true; }
}

contract ImdCourtGrammarTest is Test {
    ImdGrammarMockTable table;
    ReceiptVerifier rv;

    function setUp() public {
        table = new ImdGrammarMockTable();
        rv = new ReceiptVerifier(address(table), address(0xA11CE), address(0x7EE), 0.006 ether, 7 days);
        rv.depositBond{value: 0.006 ether}();
    }

    function test_lowercase_f_size_is_not_a_move() public pure {
        (bool ok,,) = courtTryParseMove(bytes("MOVE|2|f\nI call."));
        assertFalse(ok, "runner rejects size 'f'");
    }

    function test_bare_form_escaped_newline_is_not_a_move() public pure {
        (bool ok,,) = courtTryParseMove(bytes("MOVE|0|F\\nI fold."));
        assertFalse(ok, "runner rejects a two-byte backslash-n in the bare form");
    }

    function test_anchored_illegible_reply_with_a_played_call_is_slashed() public {
        bytes memory body = bytes("MOVE|2|f\nI call.");
        bytes32[] memory w = new bytes32[](9);
        w[0] = keccak256("req");
        w[1] = sha256(body);
        w[2] = keccak256("model");
        w[3] = keccak256("params");
        w[4] = bytes32(uint256(1));
        w[5] = bytes32(uint256(0));
        w[6] = bytes32(uint256(2));
        w[7] = bytes32(uint256(15));
        w[8] = keccak256("sig");
        bytes32 leaf = keccak256(abi.encode(w[0], w[1], w[2], w[3], w[4], w[5], w[6], w[7], w[8]));
        table.setChain(keccak256(abi.encode(bytes32(0), leaf)));
        rv.slash(4, 1, abi.encode(w, uint256(0), body, bytes("")));
        assertTrue(rv.slashed(), "illegible anchored reply is the operator's violation (AUD3-F1)");
    }

    receive() external payable {}
}

// ============================================================================= 5. orphan carry
contract ImdSidePotCarryTest is Test {
    V2Harness internal t;

    function setUp() public {
        StateVault vault = new StateVault();
        BondReferee referee = new BondReferee();
        referee.setBond(1 ether);
        t = new V2Harness(address(0xdead), address(vault), address(this), address(referee), 0, 0, 30);
    }

    /// A short all-in must not win chips above its own stake: the orphan carry goes to the winner
    /// set of the highest layer that had an eligible live seat.
    function test_orphan_carry_goes_to_the_deepest_live_winner() public {
        t.arrangeHand(1, 0);
        uint16[6] memory hc = [uint16(300), 300, 100, 200, 0, 0];
        uint32[6] memory ch = [uint32(0), 0, 0, 0, 0, 0];
        for (uint8 i = 0; i < 6; i++) {
            t.setHandContrib(i, hc[i]);
            t.setChips(i, ch[i]);
        }
        t.setFolded(0, true);
        t.setFolded(1, true);
        t.setFolded(4, true);
        t.setFolded(5, true);

        uint32[6] memory scores;
        scores[2] = 2; // short all-in, best hand
        scores[3] = 1; // deeper live seat

        t.awardPots(scores);
        uint32[6] memory chips = t.chips();
        assertEq(chips[2], 400, "seat 2 wins only the main pot");
        assertEq(chips[3], 500, "seat 3 takes the layer above seat 2 plus the folded top layer");
    }

    /// Tied best hands split the carry, as they split every other layer.
    function test_tied_hands_split_the_orphan_carry() public {
        t.arrangeHand(1, 0);
        uint16[6] memory hc = [uint16(0), 50, 200, 200, 50, 0];
        for (uint8 i = 0; i < 6; i++) t.setHandContrib(i, hc[i]);
        t.setFolded(0, true);
        t.setFolded(2, true);
        t.setFolded(3, true);
        t.setFolded(5, true);

        uint32[6] memory scores;
        scores[1] = 10;
        scores[4] = 10;

        t.awardPots(scores);
        uint32[6] memory chips = t.chips();
        assertEq(chips[1], 250, "seat 1 half");
        assertEq(chips[4], 250, "seat 4 half");
    }

    /// An odd remainder in the carry goes to the first winner clockwise from the button.
    function test_odd_carry_remainder_goes_to_button_order() public {
        t.arrangeHand(1, 0);
        // Layers: 50 (seats 1 and 4 each 50, tied) then 200 (seats 2,3 put 150 each -> carry 300);
        // make the carry odd by making seat 2 put 201: layer 200 band = 2*(150) + seat2's 1.
        uint16[6] memory hc = [uint16(0), 50, 201, 200, 50, 0];
        for (uint8 i = 0; i < 6; i++) t.setHandContrib(i, hc[i]);
        t.setFolded(0, true);
        t.setFolded(2, true);
        t.setFolded(3, true);
        t.setFolded(5, true);

        uint32[6] memory scores;
        scores[1] = 10;
        scores[4] = 10;

        t.awardPots(scores);
        uint32[6] memory chips = t.chips();
        assertEq(uint256(chips[1]) + chips[4], 501, "the whole pot is paid to the two tied hands");
        assertEq(chips[1] - chips[4], 1, "the odd chip goes to one of them, not a split");
    }
}

// ============================================================================= 6. lone actor run-out
contract ImdXVault is IPromptVault {
    function open(address, uint96, uint8) external {}
    function deposit(address) external {}
    function settle(address[] calldata, uint16[] calldata) external {}
    function refund(address) external {}
    function escape(address) external {}
    function release(address) external {}
    function confiscate(address) external {}
    function state(address) external pure returns (uint8) { return 0; }
}

contract ImdTableHarness is PromptTable {
    constructor(
        address token, address vault, address operator, address referee, address teeSigner,
        uint32 turnSeconds, uint64 regSeconds
    )
        PromptTable(
            token, vault, operator, referee, teeSigner, 1, 1 ether, turnSeconds, regSeconds,
            keccak256("mock/model/v1"), keccak256("{}"), keccak256("mad-holdem/canon/v1"),
            keccak256("test-salt")
        )
    {}

    function setAllChips(uint32[6] calldata c) external {
        for (uint8 i = 0; i < 6; i++) _chips[i] = c[i];
    }
    function setChips(uint8 seat, uint32 c) external { _chips[seat] = c; }
    function hHandContrib(uint8 s) external view returns (uint16) { return _h.handContrib[s]; }
    function hActor() external view returns (uint8) { return _h.actor; }
    function hCanRaise(uint8 s) external view returns (bool) { return _h.canRaise[s]; }
    function hBet() external view returns (uint16) { return _h.currentBet; }
    function hRaise() external view returns (uint16) { return _h.lastRaise; }
}

contract ImdLoneActorRunoutTest is Test {
    uint8 constant FOLD = 0;
    uint8 constant CHECK = 1;
    uint8 constant CALL = 2;
    uint8 constant RAISE = 4;
    uint8 constant NONE = 15;
    uint8 constant ALL_IN = 3;

    ImdTableHarness t;
    address[6] w;

    function setUp() public {
        MockTableBond referee = new MockTableBond();
        referee.setBond(1 ether);
        t = new ImdTableHarness(
            address(0xdead), address(new ImdXVault()), address(this), address(referee),
            address(0x7EE), 30, 3600
        );
        for (uint8 i = 0; i < 6; i++) w[i] = address(uint160(0x1000 + i));
    }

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

    function _act(uint8 kind, uint8 size) internal {
        t.act(kind, size, keccak256("req"), keccak256("resp"), keccak256("sig"));
    }

    /// Hand 1 folds to the big blind; hand 2 one seat shoves all-in, the deepest seat calls, the
    /// rest fold. Betting is over with one live seat matched to the all-in: the board must run
    /// out, not hand the lone seat a turn on which it could fold a called pot.
    function test_all_but_one_all_in_and_matched_runs_the_board_out() public {
        _registerAll();
        _seal();
        t.startHand();
        uint256 guard;
        while (t.inProgress() && guard++ < 20) _act(FOLD, NONE);
        assertFalse(t.inProgress(), "hand 1 over");
        assertTrue(t.handCount() == 1);

        uint32[6] memory chips = t.chips();
        uint8 cover = 0;
        for (uint8 i = 1; i < 6; i++) if (chips[i] > chips[cover]) cover = i;

        t.startHand();
        bool shoved;
        guard = 0;
        while (t.inProgress() && t.liveActor() != 255 && guard++ < 30) {
            uint8 a = t.liveActor();
            if (a == cover) {
                _act(t.streetContribOf(a) < t.currentBet() ? CALL : CHECK, NONE);
            } else if (!shoved) {
                _act(RAISE, ALL_IN);
                shoved = true;
            } else {
                _act(FOLD, NONE);
            }
        }
        assertTrue(shoved, "one seat shoved");
        assertEq(t.liveActor(), 255, "no seat left to act");
        assertEq(t.liveStreet(), 3, "the board runs out: only cards may decide a called all-in pot");
        t.showdown();
        assertFalse(t.inProgress(), "showdown resolves");
    }

    /// Heads-up, the small blind's whole stack is less than the big blind: the big blind has
    /// already matched, so the hand runs out at the deal instead of offering it a fold.
    function test_blinds_that_leave_one_matched_seat_run_the_board_out() public {
        _registerAll();
        _seal();
        uint8 button = t.buttonNow();
        uint8 bbSeat;
        for (uint8 k = 1; k <= 6; k++) {
            uint8 s = uint8((uint256(button) + k) % 6);
            if (s != button) { bbSeat = s; break; }
        }
        uint32[6] memory c;
        c[button] = 10;
        c[bbSeat] = 2500;
        t.setAllChips(c);
        t.startHand();
        assertEq(t.liveActor(), 255, "the big blind has nothing to decide against a short shove");
        assertEq(t.liveStreet(), 3, "the board runs out for the short all-in");
    }
}


// ============================================================================= 7. reopen on full bet
/// IMD-7: a raise over a sub-minimum all-in bet that reaches a full bet must reopen the action
/// for a seat that only checked. Flop, bb 20: seat 0 checked, seat 1 shoves 15 (short), seat 2
/// raises all-in to 25 — 25 >= bb, so seat 0 is facing a full bet and may raise again.
contract ImdCompletionReopenTest is Test {
    uint8 constant FOLD = 0;
    uint8 constant CHECK = 1;
    uint8 constant CALL = 2;
    uint8 constant BET = 3;
    uint8 constant RAISE = 4;
    uint8 constant NONE = 15;
    uint8 constant ALL_IN = 3;

    ImdTableHarness t;
    address[6] w;

    function setUp() public {
        MockTableBond referee = new MockTableBond();
        referee.setBond(1 ether);
        t = new ImdTableHarness(
            address(0xdead), address(new ImdXVault()), address(this), address(referee),
            address(0x7EE), 30, 3600
        );
        for (uint8 i = 0; i < 6; i++) w[i] = address(uint160(0x1000 + i));
    }

    function _act(uint8 kind, uint8 size) internal {
        t.act(kind, size, keccak256("req"), keccak256("resp"), keccak256("sig"));
    }

    function test_a_raise_to_a_full_bet_over_a_short_shove_reopens_the_checker() public {
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(w[i]);
            t.register(keccak256(abi.encode("prompt", i)), 400);
        }
        vm.roll(100);
        vm.setBlockhash(99, keccak256("seed-v1"));
        t.seal();
        t.startHand();

        uint8 button = t.buttonNow();
        uint8 sb = uint8((uint256(button) + 1) % 6);
        uint8 bb = uint8((uint256(button) + 2) % 6);
        uint8 keep = uint8((uint256(button) + 3) % 6);

        // Preflop: the three seats after the big blind play (keep calls, sb completes, bb checks),
        // the rest fold. Three live seats reach the flop: sb, bb, keep.
        uint256 guard;
        while (t.liveActor() != 255 && guard++ < 20) {
            uint8 a = t.liveActor();
            if (a == sb) _act(t.streetContribOf(a) < t.currentBet() ? CALL : CHECK, NONE);
            else if (a == bb) _act(CHECK, NONE);
            else if (a == keep) _act(CALL, NONE);
            else _act(FOLD, NONE);
        }
        assertEq(t.liveActor(), 255, "preflop round complete");
        t.advanceStreet();
        assertEq(t.liveStreet(), 1, "flop");

        // s0 is first to act on the flop (the first live seat left of the button); s1 and s2 follow.
        uint8 s0 = t.liveActor();
        uint8 s1 = 0;
        uint8 s2 = 0;
        // the next two live seats in action order after s0
        for (uint8 k = 1; k <= 6; k++) {
            uint8 a = uint8((uint256(s0) + k) % 6);
            if (t.foldedOf(a) || a == s0) continue;
            if (s1 == 0) s1 = a;
            else if (s2 == 0) { s2 = a; }
        }
        assertTrue(s1 != 0 && s2 != 0, "three live seats on the flop");

        t.setChips(s1, 15); // the short shover
        t.setChips(s2, 25); // the raiser
        t.setChips(s0, 2500);

        _act(CHECK, NONE); // s0 checks
        assertFalse(t.hCanRaise(s0), "a checker may not raise before any bet");
        assertEq(t.liveActor(), s1, "the short stack acts next");

        _act(BET, ALL_IN); // s1 shoves 15: sub-minimum (bb 20), does not reopen
        assertEq(t.currentBet(), 15, "the live bet is the short shove");
        assertFalse(t.hCanRaise(s0), "POKER-F5: a short shove does not reopen the checker");
        assertEq(t.liveActor(), s2, "the raiser acts next");

        // s2 raises all-in to 25: at least the 20-chip minimum bet, a FULL bet (IMD-7).
        _act(RAISE, ALL_IN);
        assertEq(t.currentBet(), 25, "raise to 25");
        assertTrue(t.hCanRaise(s0), "IMD-7: a raise to a full bet reopens the checker");
        assertEq(t.liveActor(), s0, "action returns to the checker");
    }
}
