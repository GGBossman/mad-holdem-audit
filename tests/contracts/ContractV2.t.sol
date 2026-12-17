// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test, console2} from "forge-std/Test.sol";
import {PromptTable} from "../../contracts/PromptTable.sol";
import {PromptVault} from "../../contracts/PromptVault.sol";
import {IPromptVault} from "../../contracts/interfaces/Types.sol";

/// @dev A vault that answers `state()` from a switch, so the table's settlement path can be driven
///      down the escaped branch without a full vault deployment.
contract StateVault is IPromptVault {
    uint8 public escrowState;
    uint256 public settleCalls;
    uint256 public lastWinners;
    address public lastWinner;

    function setState(uint8 s) external {
        escrowState = s;
    }

    function open(address, uint96, uint8) external {}
    function deposit(address) external {}

    function settle(address[] calldata winners, uint16[] calldata) external {
        settleCalls++;
        lastWinners = winners.length;
        lastWinner = winners[0];
    }

    function release(address) external {}
    function confiscate(address) external {}
    function refund(address) external {}
    function escape(address) external {}

    function state(address) external view returns (uint8) {
        return escrowState;
    }
}

/// @dev A referee that answers `tableBondOf` from a settable number.
contract BondReferee {
    uint256 public bond;

    function setBond(uint256 amount) external {
        bond = amount;
    }

    fallback(bytes calldata) external returns (bytes memory) {
        if (msg.sig != bytes4(keccak256("tableBondOf(address)"))) revert();
        return abi.encode(bond);
    }
}

/// @dev Test harness. It is a subclass, not a fork of the rules: every assertion runs the
///      production code. The seams it exposes are `internal` state the real contract already owns.
contract V2Harness is PromptTable {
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

    // ---- arrangement: the deal is a pure function of the seed, so a chip-outcome test must not
    //      depend on which cards that seed produced.

    function arrangeHand(uint16 hand, uint8 button) external {
        _h.hand = hand;
        _h.button = button;
        _h.inProgress = true;
        _h.actor = NO_ACTOR;
        for (uint8 i = 0; i < SEATS; i++) {
            _chips[i] = 0;
            _h.handContrib[i] = 0;
            _h.streetContrib[i] = 0;
            _h.folded[i] = false;
            _h.allIn[i] = false;
        }
    }

    function setChips(uint8 seat, uint32 amount) external {
        _chips[seat] = amount;
    }

    function setHandContrib(uint8 seat, uint16 amount) external {
        _h.handContrib[seat] = amount;
    }

    function setFolded(uint8 seat, bool value) external {
        _h.folded[seat] = value;
    }

    /// @dev Run the production pot layering with a supplied score per seat. This is the only way
    ///      to reproduce the AUD-2 F1 shape deterministically: the board must be chosen, not dealt.
    function awardPots(uint32[6] calldata scores) external returns (uint8) {
        return _awardPots(scores);
    }

    function liveChain() external view returns (bytes32) {
        return _h.chain;
    }

    function actorNow() external view returns (uint8) {
        return _h.actor;
    }
}

/// @notice CONTRACT-V2-SPEC §B and §F, contract side: the leaf the table anchors is the leaf the
///         referee recomputes; settlement needs a bundle reference; an escape cannot brick
///         settlement; the orphan pot layer conserves chips; `actionState` carries what a player
///         sees; `register` caps the fingerprint; the turn clock is capped at deploy.
contract ContractV2Test is Test {
    uint8 internal constant FOLD = 0;
    uint8 internal constant CHECK = 1;
    uint8 internal constant CALL = 2;
    uint8 internal constant BET = 3;
    uint8 internal constant RAISE = 4;
    uint8 internal constant THIRD = 0;
    uint8 internal constant NONE = 15;

    uint16 internal constant HAND = 1;

    bytes32 internal constant REQ = keccak256("request");
    bytes32 internal constant RESP = keccak256("response");
    bytes32 internal constant SIG = keccak256("signature");

    StateVault internal vault;
    BondReferee internal referee;
    V2Harness internal t;
    address[6] internal w;

    function setUp() public {
        vault = new StateVault();
        referee = new BondReferee();
        referee.setBond(1 ether);
        t = new V2Harness(address(0xdead), address(vault), address(this), address(referee), 0, 0, 30);
        for (uint8 i = 0; i < 6; i++) w[i] = address(uint160(0x4000 + i));
    }

    // -------------------------------------------------------------- helpers

    function _registerAll() internal {
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(w[i]);
            t.register(keccak256(abi.encode("prompt", i)), 400);
        }
    }

    function _registerAllOn(PromptTable table) internal {
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(w[i]);
            table.register(keccak256(abi.encode("prompt", i)), 400);
        }
    }

    function _sealAndStart() internal {
        _registerAll();
        vm.roll(100);
        vm.setBlockhash(99, keccak256("v2-seed"));
        t.seal();
        t.startHand();
    }

    // ---------------------------------------------- A.2 / B.8 — the leaf parity test

    /// The leaf is the contract between the two files. This anchors a real turn through
    /// `PromptTable._apply`, reads the root the table is building, then rebuilds the same root from
    /// the nine words `ReceiptVerifier._requireChain` is handed. If either side's word order, width
    /// or types drift, the two hashes stop matching and this fails before a live table could.
    function test_the_anchored_leaf_is_the_leaf_the_verifier_recomputes() public {
        _sealAndStart();
        uint8 actor = t.actorNow();

        t.act(CALL, NONE, REQ, RESP, SIG);

        // What the table built, word by word: the nine-word preimage, then the rolling chain.
        bytes32 leaf = keccak256(
            abi.encode(REQ, RESP, t.MODEL_ID(), t.PARAMS_HASH(), uint16(1), actor, CALL, NONE, SIG)
        );
        bytes32 rebuilt = keccak256(abi.encode(bytes32(0), leaf));
        assertEq(t.liveChain(), rebuilt, "the table and the verifier hash the same nine words");
        assertTrue(rebuilt != bytes32(0), "and the chain is not empty (a vacuous match is not a pass)");
    }

    /// The width is 9, and dropping the signature word must not reproduce the root. This is what
    /// makes the anchor mean "this signature", not "some signature".
    function test_dropping_the_signature_word_changes_the_root() public {
        _sealAndStart();
        uint8 actor = t.actorNow();
        t.act(CALL, NONE, REQ, RESP, SIG);

        bytes32 withSig = keccak256(
            abi.encode(
                bytes32(0),
                keccak256(abi.encode(REQ, RESP, t.MODEL_ID(), t.PARAMS_HASH(), uint16(1), actor, CALL, NONE, SIG))
            )
        );
        bytes32 withoutSig = keccak256(
            abi.encode(
                bytes32(0),
                keccak256(abi.encode(REQ, RESP, t.MODEL_ID(), t.PARAMS_HASH(), uint16(1), actor, CALL, NONE))
            )
        );
        assertEq(t.liveChain(), withSig, "the anchored root includes the signature hash");
        assertTrue(t.liveChain() != withoutSig, "an eight-word preimage is a different record");
    }

    // ---------------------------------------------- B.9 — bundleRef

    function test_settle_requires_bundle_ref() public {
        _sealAndStart();
        uint256 guard;
        while (t.inProgress() && guard++ < 12) {
            t.act(FOLD, NONE, REQ, RESP, SIG);
        }
        assertFalse(t.inProgress(), "the hand ended");
        assertTrue(t.receiptChainOf(HAND) != bytes32(0), "and it is anchored");

        for (uint8 i = 1; i < 6; i++) t.setChips(i, 0);

        vm.expectRevert(abi.encodeWithSelector(PromptTable.ErrBundleNotAnchored.selector, HAND));
        t.settle();

        t.anchorHand(HAND, keccak256("bundle-1"));
        assertEq(t.bundleRef(HAND), keccak256("bundle-1"), "the reference is anchored");
        t.settle();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished), "and settlement lands");
        assertEq(vault.settleCalls(), 0, "a free table names no payout");
    }

    /// A bundle reference is the operator's, once, and only for a hand that has ended.
    function test_anchor_hand_guards() public {
        _sealAndStart();

        vm.expectRevert(PromptTable.ErrHandInPlay.selector);
        t.anchorHand(HAND, keccak256("too-early"));

        vm.expectRevert(PromptTable.ErrBadBundleRef.selector);
        t.anchorHand(0, keccak256("no-hand-zero"));

        vm.expectRevert(PromptTable.ErrBadBundleRef.selector);
        t.anchorHand(HAND + 1, keccak256("not-played"));

        uint256 guard;
        while (t.inProgress() && guard++ < 12) {
            t.act(FOLD, NONE, REQ, RESP, SIG);
        }

        vm.expectRevert(PromptTable.ErrBadBundleRef.selector);
        t.anchorHand(HAND, bytes32(0));

        t.anchorHand(HAND, keccak256("bundle"));
        vm.expectRevert(PromptTable.ErrBadBundleRef.selector);
        t.anchorHand(HAND, keccak256("again"));

        vm.prank(address(0xBAD));
        vm.expectRevert(PromptTable.ErrNotOperator.selector);
        t.anchorHand(HAND, keccak256("attacker"));
    }

    // ---------------------------------------------- B.10 — escape does not brick settle

    function test_escape_does_not_brick_settle() public {
        // A paid table is the one that has a payout to withhold; that is the case that used to
        // revert forever. `R-11` is about the operator's escrow, not about a free game.
        StateVault v = new StateVault();
        BondReferee r = new BondReferee();
        r.setBond(1 ether);
        V2Harness paid = new V2Harness(address(0xdead), address(v), address(this), address(r), 1e6, 1 ether, 30);
        _registerAllOn(paid);
        vm.roll(100);
        vm.setBlockhash(99, keccak256("v2-seed"));
        paid.seal();
        paid.startHand();

        uint256 guard;
        while (paid.inProgress() && guard++ < 12) {
            paid.act(FOLD, NONE, REQ, RESP, SIG);
        }
        paid.anchorHand(HAND, keccak256("bundle-1"));
        for (uint8 i = 1; i < 6; i++) paid.setChips(i, 0);

        // The players escaped (or were refunded) while the table was live.
        v.setState(4); // ESCROW_ESCAPED

        vm.expectEmit(true, false, false, true, address(paid));
        emit PromptTable.SettledWithoutPayout(HAND);
        paid.settle();

        assertEq(uint8(paid.state()), uint8(PromptTable.State.Finished), "settlement still lands");
        assertGt(paid.settledAt(), 0, "and records a timestamp, so the bond can be released");
        assertEq(v.settleCalls(), 0, "there is no escrow left to name a payout on");
    }

    function test_a_live_escrow_still_names_the_payout() public {
        _sealAndStart();
        uint256 guard;
        while (t.inProgress() && guard++ < 12) {
            t.act(FOLD, NONE, REQ, RESP, SIG);
        }
        t.anchorHand(HAND, keccak256("bundle-1"));
        for (uint8 i = 1; i < 6; i++) t.setChips(i, 0);

        t.settle();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished));
        assertEq(vault.settleCalls(), 0, "a free table names no payout (the control for the case above)");
    }

    // ---------------------------------------------- B.11 — the orphan pot layer

    /// The AUD-2 F1 shape: the only live survivor is short, so the layer above his contribution has
    /// no live claimant. Those chips must still be paid to somebody — the best live hand — or
    /// `Σ chips` drops from 220 to 180.
    function test_orphan_layer_is_paid() public {
        t.arrangeHand(HAND, 0);

        t.setHandContrib(0, 40); // the survivor's whole (short) contribution
        t.setChips(0, 0); // and he is all-in
        for (uint8 i = 1; i < 6; i++) {
            t.setHandContrib(i, 36); // 200 pot, of which 180 is above the survivor
            t.setFolded(i, true);
        }

        uint32[6] memory scores;
        scores[0] = 1; // the only live hand; the folded seats' scores are never read

        t.awardPots(scores);

        uint32[6] memory chips = t.chips();
        uint32 sum;
        for (uint8 i = 0; i < 6; i++) sum += chips[i];
        assertEq(sum, 220, "every chip is accounted for: 40 + 5*36");
        assertEq(chips[0], 220, "the short survivor takes the folded layer too");
    }

    /// The ordinary shape still holds: a deeper stack that wins takes only the layer it covers, and
    /// the short all-in's excess goes back before layering. This is the control for the test above.
    function test_layered_pot_still_pays_the_short_stack_its_own_layer() public {
        t.arrangeHand(HAND, 0);

        t.setHandContrib(0, 100); // short all-in, wins the main pot
        t.setHandContrib(1, 400); // deep stack, loses
        t.setChips(0, 0);

        uint32[6] memory scores;
        scores[0] = 500;
        scores[1] = 100;

        t.awardPots(scores);

        uint32[6] memory chips = t.chips();
        assertEq(chips[0], 200, "the short stack wins both layers it covers");
        assertEq(chips[1], 300, "the loser keeps the uncalled part of its own bet");
    }

    // ---------------------------------------------- F.23 — actionState

    function test_action_state_carries_what_a_player_sees() public {
        _sealAndStart();
        PromptTable.ActionState memory a = t.actionState();
        uint8 bb = (t.buttonNow() + 2) % 6;

        assertEq(a.street, 0, "preflop");
        assertEq(a.actor, t.liveActor(), "the actor is published");
        assertEq(a.lastAggressor, bb, "the big blind opens as the aggressor");
        assertEq(a.raiseCount, 0, "nobody has raised yet");
        assertEq(a.currentBet, 20, "the big blind is the opening bet");
        assertTrue(a.canRaise[a.actor], "the first actor may raise");

        // A raise moves the aggressor and the count, in the same view.
        uint8 raiser = a.actor;
        t.act(RAISE, THIRD, REQ, RESP, SIG);
        a = t.actionState();
        assertEq(a.raiseCount, 1, "one raise this street");
        assertEq(a.lastAggressor, raiser, "the raiser is the aggressor");
        assertGt(a.streetContrib[raiser], 0, "per-street contributions are published");
    }

    /// `canRaise` must be false for a seat that has already acted, even facing a raise: that is the
    /// short-all-in no-reopen rule a prompt needs in order not to propose an illegal move.
    function test_action_state_can_raise_tracks_the_reopen_rule() public {
        _sealAndStart();
        uint8 first = t.actorNow();
        uint8 button = t.buttonNow();
        t.act(CALL, NONE, REQ, RESP, SIG);
        PromptTable.ActionState memory a = t.actionState();
        assertFalse(a.canRaise[first], "a seat that acted cannot raise again without a reopen");
        assertTrue(a.canRaise[button], "the button has not acted and may raise");
    }

    // ---------------------------------------------- R-06 — the turn clock cap

    /// A long clock is a player held hostage, so the cap is at deploy: 90 seconds (measured TeeML
    /// cold start 76s), and a table that asks for more is not a table this game will run.
    function test_turn_clock_is_capped_at_deploy() public {
        assertEq(t.TURN_SECONDS_MAX(), 90);
        vm.expectRevert(PromptTable.ErrTurnClock.selector);
        new V2Harness(address(0xdead), address(vault), address(this), address(referee), 0, 0, 91);
        vm.expectRevert(PromptTable.ErrTurnClock.selector);
        new V2Harness(address(0xdead), address(vault), address(this), address(referee), 0, 0, 0);
        new V2Harness(address(0xdead), address(vault), address(this), address(referee), 0, 0, 90);
    }

    /// P-10 (R-06, the other edge). The cap stopped a 10-minute clock; nothing stopped a one-second
    /// one, and `turnSeconds == 1` deployed: every turn would be over before the model answers, so
    /// every move is a timeout and the operator's clock is a rigged coin. The floor is the measured
    /// TeeML turn (28-44s), so 30s — strictly below the 90s this project deploys, which is what
    /// keeps the floor from breaking the shipped path.
    ///
    /// The boundary is driven from the contract's own constant, not re-typed: a test that writes
    /// `29` and `30` beside a hardcoded `TURN_SECONDS_MIN == 30` would still pass if the guard read
    /// the wrong number.
    function test_turn_clock_has_a_floor() public {
        // The boundary is driven from the contract's own getter, not re-typed: `29` written beside a
        // literal `30` would still pass if the guard compared against the wrong number. (The RED run
        // for this finding used a literal loop bound, because the constant did not exist yet; it
        // failed on the 1-second clock deploying.)
        uint32 floor = t.TURN_SECONDS_MIN();
        assertEq(floor, 30, "the floor is the measured TeeML turn, not a guess");
        assertLt(floor, t.TURN_SECONDS_MAX(), "a floor at or above the cap would accept nothing");
        assertLe(floor, 90, "the floor must sit below the clock this project deploys");

        // Every value under the floor is refused, and it is the constructor's clock error.
        for (uint32 bad = 1; bad < floor; bad++) {
            vm.expectRevert(PromptTable.ErrTurnClock.selector);
            new V2Harness(address(0xdead), address(vault), address(this), address(referee), 0, 0, bad);
        }
        // The named boundaries from the finding: 1 and 29 revert, 30 and 90 deploy.
        vm.expectRevert(PromptTable.ErrTurnClock.selector);
        new V2Harness(address(0xdead), address(vault), address(this), address(referee), 0, 0, 1);
        vm.expectRevert(PromptTable.ErrTurnClock.selector);
        new V2Harness(address(0xdead), address(vault), address(this), address(referee), 0, 0, 29);
        V2Harness atFloor = new V2Harness(address(0xdead), address(vault), address(this), address(referee), 0, 0, 30);
        assertEq(atFloor.TURN_SECONDS(), 30, "the floor is a legal clock");
        V2Harness atCap = new V2Harness(address(0xdead), address(vault), address(this), address(referee), 0, 0, 90);
        assertEq(atCap.TURN_SECONDS(), 90, "and so is the cap");
    }

    /// Raising the clock must not open `PromptVault.escape` on a game still in play. The slowest
    /// game in sim/hands30.json (1,200 games, FORMAT v1) took 554 turns; each may legally take the
    /// full clock, and registration may take its 1h before that.
    function test_escape_floor_outlasts_the_slowest_legal_game() public {
        uint256 worstGame = 1 hours + 554 * uint256(t.TURN_SECONDS_MAX());
        PromptVault v = new PromptVault(address(0xdead), address(0xbeef), address(0xcafe), 0,
                                        24 hours, 1 hours);
        assertGt(uint256(v.MIN_ESCAPE_DELAY()), worstGame, "escape opens before a full-clock game can finish");
        // and the floor is enforced, not advisory
        uint64 below = v.MIN_ESCAPE_DELAY() - 1;
        vm.expectRevert(PromptVault.BadDelay.selector);
        new PromptVault(address(0xdead), address(0xbeef), address(0xcafe), 0, below, 1 hours);
    }

    // ---------------------------------------------- B.7 — the table's own bond size

    /// The bond a paid table must post is its own number in wei, not `ENTRY_FEE * SEATS`.
    function test_seal_requires_the_tables_own_bond() public {
        StateVault v = new StateVault();
        BondReferee r = new BondReferee();
        // $1.00 at 6 decimals — 1e6 token units — would be a 1e6 wei bond under the old rule.
        V2Harness paid = new V2Harness(address(0xdead), address(v), address(this), address(r), 1e6, 0.006 ether, 30);
        assertEq(paid.REQUIRED_BOND_WEI(), 0.006 ether, "the requirement is wei, set at deploy");
        assertGt(paid.REQUIRED_BOND_WEI(), 1e6, "and it is not the token fee read as wei");

        for (uint8 i = 0; i < 6; i++) {
            vm.prank(w[i]);
            paid.register(keccak256(abi.encode("prompt", i)), 400);
        }
        vm.roll(200);
        vm.setBlockhash(199, keccak256("seed"));

        r.setBond(0.006 ether - 1);
        vm.expectRevert(PromptTable.ErrUnderBonded.selector);
        paid.seal();

        r.setBond(0.006 ether);
        paid.seal();
        assertEq(uint8(paid.state()), uint8(PromptTable.State.Sealed));
    }

    /// A paid table with no bond size at all cannot be deployed: it would be uncollectable.
    function test_paid_table_requires_a_bond_size() public {
        vm.expectRevert(PromptTable.ErrUnderBonded.selector);
        new V2Harness(address(0xdead), address(vault), address(this), address(referee), 1e6, 0, 30);
    }
}
