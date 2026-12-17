// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {D3Fixture, D3Table, D3TableStub} from "./D3Base.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {PromptVault} from "../../../contracts/PromptVault.sol";
import {ReceiptVerifier} from "../../../contracts/ReceiptVerifier.sol";
import {MockERC20} from "../../../contracts/mocks/MockERC20.sol";
import {MockFinalityJudge} from "../../../contracts/mocks/MockFinalityJudge.sol";
import {Constants} from "../../../contracts/interfaces/Types.sol";

/// @notice Lens 3, areas 2/5/6/7: the turn clock at deploy and at the deadline, the fingerprint
///         cap, and the two release windows (vault FRAUD_WINDOW, referee DISPUTE_WINDOW).
contract D3ClockWindowsTest is D3Fixture {
    // =============================================================== area 5 — turn clock
    /// @dev R-06 / B.7: the cap is at deploy, not a comment. 0 is rejected, 1..30 deploy,
    ///      31 and above do not.
    function test_turn_seconds_cap_is_enforced_at_deploy() public {
        token = new MockERC20("USD Coin", "USDC", 6);
        // A table's constructor opens its vault escrow, so the deploy probe needs a real vault.
        PromptVault probeVault =
            new PromptVault(address(token), treasury, address(0x1234), 0, ESCAPE_DELAY, FRAUD_WINDOW);
        uint32[3] memory ok = [uint32(1), 29, 30];
        for (uint256 i = 0; i < ok.length; i++) {
            new D3Table(
                address(token), address(probeVault), address(this), address(0x1234), address(0x7EE), 0, 0, ok[i]
            );
        }

        uint32[4] memory bad = [uint32(0), 31, 86400, type(uint32).max];
        for (uint256 i = 0; i < bad.length; i++) {
            vm.expectRevert(PromptTable.ErrTurnClock.selector);
            new D3Table(
                address(token), address(probeVault), address(this), address(0x1234), address(0x7EE), 0, 0, bad[i]
            );
        }
    }

    /// @dev The deadline is inclusive for `act` (revert only when `>`) and exclusive for
    ///      `actTimeout` (revert when `<=`). At exactly the deadline the operator may still act,
    ///      and the timeout has not opened: no gap, no double-move.
    function test_deadline_boundary_act_inclusive_timeout_exclusive() public {
        _sealAndStart();
        uint64 d = table.liveDeadline();
        assertEq(d, uint64(block.timestamp) + TURN, "the clock is the deploy value");

        vm.warp(d);
        vm.expectRevert(PromptTable.ErrTurnExpired.selector);
        table.actTimeout(); // at equality: the timeout is not open yet
        table.act(CALL, SIZE_NONE, REQ, RESP, SIG); // at equality: the operator still owns it
        uint256 expected = block.timestamp + uint256(TURN);
        assertEq(uint256(table.liveDeadline()), expected, "the clock re-arms on the action");

        vm.warp(uint256(table.liveDeadline()) + 1);
        vm.expectRevert(PromptTable.ErrTurnExpired.selector);
        table.act(CALL, SIZE_NONE, REQ, RESP, SIG); // one second late: the operator has lost it
        table.actTimeout(); // and the chain takes it
    }

    // =============================================================== area 6 — fingerprint
    /// @dev F.25: the cap is `bytes(fingerprint).length`, which is bytes of UTF-8, so a multi-byte
    ///      prompt cannot smuggle characters past it.
    function test_fingerprint_cap_counts_bytes_not_characters() public {
        _deployStack();

        bytes memory ascii280 = new bytes(280);
        for (uint256 i = 0; i < 280; i++) ascii280[i] = "a";
        bytes memory ascii281 = new bytes(281);
        for (uint256 i = 0; i < 281; i++) ascii281[i] = "a";

        vm.prank(players[0]);
        table.register(_commit(0), string(ascii280)); // exactly the cap: accepted

        vm.prank(players[1]);
        vm.expectRevert(PromptTable.ErrFingerprintLength.selector);
        table.register(_commit(1), string(ascii281)); // one byte over

        // 140 two-byte UTF-8 codepoints = 280 bytes, 140 characters.
        bytes memory utf8 = new bytes(280);
        for (uint256 i = 0; i < 140; i++) {
            utf8[i * 2] = 0xC3;
            utf8[i * 2 + 1] = 0xA9;
        }
        vm.prank(players[1]);
        table.register(_commit(1), string(utf8)); // accepted: 280 bytes, 140 chars

        bytes memory utf8over = new bytes(282);
        for (uint256 i = 0; i < 141; i++) {
            utf8over[i * 2] = 0xC3;
            utf8over[i * 2 + 1] = 0xA9;
        }
        vm.prank(players[2]);
        vm.expectRevert(PromptTable.ErrFingerprintLength.selector);
        table.register(_commit(2), string(utf8over)); // 282 bytes, 141 chars: refused
    }

    // =============================================================== area 2/7 — windows
    /// @dev One real vault + one real referee + a table stub. `release` is gated by
    ///      `now >= settled + FRAUD_WINDOW` (vault) and `now > settled + DISPUTE_WINDOW` (referee).
    ///      With FRAUD=1h and DISPUTE=2h the referee's strict comparison is the binding one, and it
    ///      is strict at exact equality — the conservative direction, as A.5 specifies.
    function test_release_waits_for_the_longer_window_at_exact_equality() public {
        vm.warp(1_700_000_000);
        token = new MockERC20("USD Coin", "USDC", 6);
        address[6] memory payers;

        uint64 n = vm.getNonce(address(this));
        address pv = vm.computeCreateAddress(address(this), n);
        address ps = vm.computeCreateAddress(address(this), n + 1);
        address pref = vm.computeCreateAddress(address(this), n + 2);
        vault = new PromptVault(address(token), treasury, pref, 500, ESCAPE_DELAY, FRAUD_WINDOW);
        D3TableStub stub = new D3TableStub(PromptVault(pv), ENTRY);
        ReceiptVerifier ref = new ReceiptVerifier(ps, treasury, address(0x7EE), BOND, DISPUTE_WINDOW);
        assertEq(address(stub), ps, "stub prediction");
        assertEq(address(ref), pref, "referee prediction");

        for (uint8 i = 0; i < 6; i++) {
            payers[i] = makeAddr(string.concat("w-payer-", vm.toString(i)));
            token.mint(payers[i], 10 * uint256(ENTRY));
            vm.prank(payers[i]);
            token.approve(address(vault), type(uint256).max);
            vm.prank(payers[i]);
            vault.authorizeTable(address(stub), ENTRY);
            stub.pull(payers[i]);
        }

        stub.doSettle();
        uint64 settled = stub.settledAt();
        assertEq(uint256(settled), block.timestamp, "settled now");

        vm.warp(uint256(settled) + FRAUD_WINDOW); // exactly the vault's window
        assertFalse(ref.canFinalize(address(stub)), "the referee window is still open");
        vm.expectRevert(PromptVault.NotFinal.selector);
        vault.release(address(stub));

        vm.warp(uint256(settled) + DISPUTE_WINDOW); // exactly the referee's window
        assertFalse(ref.canFinalize(address(stub)), "strict > at the boundary");
        vm.expectRevert(PromptVault.NotFinal.selector);
        vault.release(address(stub));

        vm.warp(uint256(settled) - 1); // a clock that moves backwards cannot help either
        vm.expectRevert(PromptVault.NotYet.selector);
        vault.release(address(stub));
        vm.warp(uint256(settled) + DISPUTE_WINDOW);

        vm.warp(uint256(settled) + DISPUTE_WINDOW + 1);
        assertTrue(ref.canFinalize(address(stub)), "one second after the boundary");
        vault.release(address(stub));
        assertEq(vault.creditOf(address(stub), address(stub)), (uint256(6 * ENTRY) * 9500) / 10_000, "net to the payee");
        assertEq(vault.state(address(stub)), Constants.ESCROW_RELEASED, "released once");
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.release(address(stub));
    }

    /// @dev The bond has the same boundary: `now > settled + DISPUTE_WINDOW`, strict.
    function test_withdrawBond_boundary_is_strict() public {
        vm.warp(1_700_000_000);
        token = new MockERC20("USD Coin", "USDC", 6);
        // `withdrawBond` reads only the table's `settledAt`, so the vault's referee is irrelevant
        // here; the ordering that matters is that the verifier referees the stub.
        PromptVault v = new PromptVault(address(token), treasury, makeAddr("ref"), 500, ESCAPE_DELAY, FRAUD_WINDOW);
        D3TableStub s2 = new D3TableStub(v, ENTRY);
        ReceiptVerifier ref = new ReceiptVerifier(address(s2), treasury, address(0x7EE), BOND, DISPUTE_WINDOW);

        for (uint8 i = 0; i < 6; i++) {
            address p = makeAddr(string.concat("b-payer-", vm.toString(i)));
            token.mint(p, 10 * uint256(ENTRY));
            vm.prank(p);
            token.approve(address(v), type(uint256).max);
            vm.prank(p);
            v.authorizeTable(address(s2), ENTRY);
            s2.pull(p);
        }
        s2.doSettle();
        uint64 settled = s2.settledAt();

        // The verifier for s2 must referee s2, so rebuild it against s2 (the one above already is).
        address owner = makeAddr("bond-owner");
        vm.deal(owner, 1 ether);
        vm.prank(owner);
        ref.depositBond{value: BOND}();

        vm.warp(uint256(settled) + DISPUTE_WINDOW);
        vm.prank(owner);
        vm.expectRevert(ReceiptVerifier.NotFinal.selector);
        ref.withdrawBond(BOND);

        vm.warp(uint256(settled) + DISPUTE_WINDOW + 1);
        vm.prank(owner);
        ref.withdrawBond(BOND);
        assertEq(owner.balance, 1 ether, "the bond owner is paid, and only the owner");
    }

    /// @dev Area 7: the vault's referee is a deploy argument with no on-chain binding to the table.
    ///      An always-true judge therefore removes the referee window entirely. That is a visible
    ///      deploy choice (REFEREE is public and immutable, readable before any deposit), not an
    ///      accident — recorded here so the trust boundary is explicit, and it is NOT counted as a
    ///      finding. The production path wires the real ReceiptVerifier (test above).
    function test_an_always_true_judge_is_a_visible_deploy_choice() public {
        vm.warp(1_700_000_000);
        token = new MockERC20("USD Coin", "USDC", 6);
        MockFinalityJudge judge = new MockFinalityJudge();
        PromptVault v = new PromptVault(address(token), treasury, address(judge), 500, ESCAPE_DELAY, FRAUD_WINDOW);
        D3TableStub s = new D3TableStub(v, ENTRY);
        assertEq(v.REFEREE(), address(judge), "the judge is readable before anyone deposits");

        for (uint8 i = 0; i < 6; i++) {
            address p = makeAddr(string.concat("j-payer-", vm.toString(i)));
            token.mint(p, 10 * uint256(ENTRY));
            vm.prank(p);
            token.approve(address(v), type(uint256).max);
            vm.prank(p);
            v.authorizeTable(address(s), ENTRY);
            s.pull(p);
        }
        s.doSettle();
        vm.warp(block.timestamp + FRAUD_WINDOW); // the vault window only
        v.release(address(s)); // succeeds: the judge said true
        assertEq(v.state(address(s)), Constants.ESCROW_RELEASED, "the referee window was not consulted");
    }

    // =============================================================== FINDING 3
    /// @dev INVARIANT VIOLATED: one `PromptVault` accepts an escrow from any table (`open` is
    ///      permissionless to the table itself, and every escrow is keyed by table), but it has ONE
    ///      immutable REFEREE and `ReceiptVerifier.canFinalize` answers false for any table but its
    ///      own `TABLE`. A second table that settles on the same vault can therefore never call
    ///      `release`: the escrow is permanently stranded, and `escape` is closed by then. Value at
    ///      risk: the second table's whole escrow (6 x ENTRY = 6.00 tokens here).
    function test_BUG_second_table_on_a_shared_vault_locks_its_escrow() public {
        vm.warp(1_700_000_000);
        token = new MockERC20("USD Coin", "USDC", 6);
        uint64 n = vm.getNonce(address(this));
        address pv = vm.computeCreateAddress(address(this), n);
        address pa = vm.computeCreateAddress(address(this), n + 1);
        address pref = vm.computeCreateAddress(address(this), n + 2);

        PromptVault v = new PromptVault(address(token), treasury, pref, 500, ESCAPE_DELAY, FRAUD_WINDOW);
        D3TableStub a = new D3TableStub(PromptVault(pv), ENTRY);
        new ReceiptVerifier(pa, treasury, address(0x7EE), BOND, DISPUTE_WINDOW); // referees table A only
        D3TableStub b = new D3TableStub(PromptVault(pv), ENTRY); // same vault, second table
        assertEq(address(a), pa, "first table prediction");

        for (uint8 i = 0; i < 6; i++) {
            address p = makeAddr(string.concat("s-payer-", vm.toString(i)));
            token.mint(p, 10 * uint256(ENTRY));
            vm.prank(p);
            token.approve(address(v), type(uint256).max);
            vm.prank(p);
            v.authorizeTable(address(b), ENTRY);
            b.pull(p);
        }
        b.doSettle();
        vm.warp(block.timestamp + 3650 days);

        bool released = true;
        try v.release(address(b)) {} catch {
            released = false;
        }
        assertTrue(
            released,
            "INVARIANT: a vault that accepted the escrow must be able to release it; canFinalize(b) is false because b != TABLE, so 6.00 tokens are stranded for ever"
        );
    }
}
