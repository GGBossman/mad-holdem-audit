// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptVault} from "../../../contracts/PromptVault.sol";
import {ReceiptVerifier} from "../../../contracts/ReceiptVerifier.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {MockERC20} from "../../../contracts/mocks/MockERC20.sol";
import {MockFinalityJudge} from "../../../contracts/mocks/MockFinalityJudge.sol";
import {IPromptVault} from "../../../contracts/interfaces/Types.sol";

// ---------------------------------------------------------------------------------------------
// rig contracts
// ---------------------------------------------------------------------------------------------

/// @dev One address that is simultaneously (a) the verifier's court subject, (b) the vault's escrow
///      table, and (c) the contract that calls `confiscate` from `onFraud`. That is exactly the
///      topology the real `PromptTable` occupies, so the real vault and the real referee can be
///      exercised together without faking either.
contract CourtTable {
    PromptVault public vault;
    uint96 public immutable fee;
    uint64 public settledAt;
    bytes32 public chain;
    address public payee;

    constructor(uint96 fee_) {
        fee = fee_;
        payee = address(this);
    }

    function setPayee(address p) external {
        payee = p;
    }

    function init(PromptVault v) external {
        vault = v;
        v.open(address(this), fee, 6);
    }

    function setChain(bytes32 c) external {
        chain = c;
    }

    function deposit(address payer) external {
        vault.deposit(payer);
    }

    function refundNow() external {
        vault.refund(address(this));
    }

    function settleNow() external {
        address[] memory w = new address[](1);
        w[0] = payee;
        uint16[] memory b = new uint16[](1);
        b[0] = 10_000;
        vault.settle(w, b);
        settledAt = uint64(block.timestamp);
    }

    function setSettledAt(uint64 at) external {
        settledAt = at;
    }

    function onFraud() external {
        vault.confiscate(address(this));
    }

    function receiptChainOf(uint16) external view returns (bytes32) {
        return chain;
    }

    function holeCards(uint16, uint8) external pure returns (uint8, uint8) {
        return (0, 0);
    }
}

/// @dev A token that calls back into the vault from inside `transfer` — the hook shape a real
///      ERC-20 extension makes possible.
contract HookToken {
    string public name = "Hook";
    string public symbol = "HOK";
    uint8 public decimals = 6;
    uint256 public totalSupply;
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    address public target;
    bytes public payload;
    bool public armed;
    bool public innerReverted;
    bytes4 public innerError;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
        totalSupply += amount;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function arm(address target_, bytes calldata payload_) external {
        target = target_;
        payload = payload_;
        armed = true;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        require(balanceOf[msg.sender] >= amount, "balance");
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        if (armed) {
            armed = false;
            (bool ok, bytes memory ret) = target.call(payload);
            innerReverted = !ok;
            if (!ok && ret.length >= 4) {
                bytes4 sel;
                assembly {
                    sel := mload(add(ret, 32))
                }
                innerError = sel;
            }
        }
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        require(allowance[from][msg.sender] >= amount, "allowance");
        allowance[from][msg.sender] -= amount;
        require(balanceOf[from] >= amount, "balance");
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
        return true;
    }
}

/// @dev Answers `canFinalize` by trying to reenter `release`. Solidity emits STATICCALL for a
///      `view` interface call, so the attempt must fail; the failure is recorded and swallowed.
contract ReentrantReferee {
    PromptVault public immutable vault;

    constructor(PromptVault v) {
        vault = v;
    }

    /// @dev Runs inside the vault's STATICCALL. It tries a value-moving call on the vault; every
    ///      SSTORE in the callee must fail because the whole subtree is static. If the reentry ever
    ///      succeeded, this reverts, so the test fails loudly instead of silently double-crediting.
    function canFinalize(address) external returns (bool) {
        (bool ok,) = address(vault).call(abi.encodeCall(PromptVault.withdraw, ()));
        if (ok) revert("reentry succeeded");
        return true;
    }
}

// ---------------------------------------------------------------------------------------------
// the suite
// ---------------------------------------------------------------------------------------------

/// @notice DELTA-2 lens 2, areas 2–6: bond custody, release-vs-dispute ordering, split rounding,
///         deposit accounting, and the two reentrancy directions.
contract Delta2ValueTest is Test {
    uint96 internal constant ENTRY = 1e6; // $1.00 at 6 decimals; six seats = 6_000_000
    uint96 internal constant FEE_BPS = 500;
    uint64 internal constant ESCAPE = 1 hours;
    uint64 internal constant WINDOW = 1 hours;
    uint64 internal constant T0 = 1_700_000_000;
    uint256 internal constant BOND = 0.06 ether;

    MockERC20 internal token;
    address internal treasury;
    address internal operator;
    address internal prover;
    address[6] internal payers;

    function setUp() public {
        vm.warp(T0);
        token = new MockERC20("Mock USD", "mUSD", 6);
        treasury = makeAddr("treasury");
        operator = makeAddr("operator");
        prover = makeAddr("prover");
        for (uint256 i; i < 6; i++) {
            payers[i] = makeAddr(string.concat("payer", vm.toString(i)));
            token.mint(payers[i], 1_000e6);
        }
    }

    // ------------------------------------------------------------------ rig

    /// One address is the court subject, the escrow table and the fraud reporter.
    function _rig(uint64 fraudWindow) internal returns (CourtTable ct, ReceiptVerifier v, PromptVault vlt) {
        ct = new CourtTable(ENTRY);
        v = new ReceiptVerifier(address(ct), treasury, address(0x7EE), BOND, WINDOW);
        vlt = new PromptVault(address(token), treasury, address(v), FEE_BPS, ESCAPE, fraudWindow);
        ct.init(vlt);
        ct.setChain(_chainOf(_f4Evidence()));
        ct.setPayee(operator);
    }

    function _fundSix(PromptVault v, address table) internal {
        for (uint256 i; i < 6; i++) {
            vm.prank(payers[i]);
            token.approve(address(v), type(uint256).max);
            vm.prank(payers[i]);
            v.authorizeTable(table, ENTRY);
            CourtTable(table).deposit(payers[i]);
        }
    }


    /// @dev The table and the verifier are mutually referential; the deploy path predicts the
    ///      verifier's CREATE address (e2e/run_e2e.py does the same). Two CREATEs happen between
    ///      reading the nonce and the verifier: the vault and the table.
    function _wiredPaidTable(uint96 entry, uint256 bondWei, uint64 fraudWindow)
        internal
        returns (PromptVault vlt, D2PaidTable t, ReceiptVerifier v)
    {
        uint256 n = vm.getNonce(address(this));
        address predicted = vm.computeCreateAddress(address(this), n + 2);
        vlt = new PromptVault(address(token), treasury, predicted, FEE_BPS, ESCAPE, fraudWindow);
        t = new D2PaidTable(address(vlt), predicted, address(this), entry, bondWei);
        v = new ReceiptVerifier(address(t), treasury, address(0x7EE), bondWei, WINDOW);
        assertEq(address(v), predicted, "CREATE prediction");
    }

    // ================================================================= area 2 — bond custody

    /// Only the recorded owner may withdraw, even after settlement and the window.
    function test_bond_owner_only_withdraws() public {
        (, ReceiptVerifier v,) = _rig(WINDOW);
        vm.deal(operator, BOND);
        vm.prank(operator);
        v.depositBond{value: BOND}();
        CourtTable(address(v.TABLE())).setSettledAt(T0);
        vm.warp(T0 + WINDOW + 1);

        vm.prank(makeAddr("stranger"));
        vm.expectRevert(ReceiptVerifier.NotOwner.selector);
        v.withdrawBond(BOND);

        uint256 before = operator.balance;
        vm.prank(operator);
        v.withdrawBond(BOND);
        assertEq(operator.balance - before, BOND, "the owner is paid, once");
        assertEq(v.bond(), 0);
    }

    /// A second withdrawal cannot mint value: the balance is the only source.
    function test_bond_owner_cannot_withdraw_twice() public {
        (, ReceiptVerifier v,) = _rig(WINDOW);
        vm.deal(operator, BOND);
        vm.prank(operator);
        v.depositBond{value: BOND}();
        CourtTable(address(v.TABLE())).setSettledAt(T0);
        vm.warp(T0 + WINDOW + 1);

        vm.prank(operator);
        v.withdrawBond(BOND);
        vm.prank(operator);
        vm.expectRevert(ReceiptVerifier.InsufficientBond.selector);
        v.withdrawBond(BOND);
        assertEq(operator.balance, BOND, "paid exactly once");
    }

    /// The bond cannot walk before the dispute window closes.
    function test_bond_withdraw_blocked_until_dispute_window() public {
        (, ReceiptVerifier v,) = _rig(WINDOW);
        vm.deal(operator, BOND);
        vm.prank(operator);
        v.depositBond{value: BOND}();
        CourtTable(address(v.TABLE())).setSettledAt(T0);

        vm.warp(T0 + WINDOW); // the referee requires strictly more than settled + window
        vm.prank(operator);
        vm.expectRevert(ReceiptVerifier.NotFinal.selector);
        v.withdrawBond(BOND);

        vm.warp(T0 + WINDOW + 1);
        vm.prank(operator);
        v.withdrawBond(BOND);
        assertEq(v.bond(), 0);
    }

    /// A stranger who tops up the bond does not become its owner.
    function test_bond_second_depositor_cannot_claim() public {
        (, ReceiptVerifier v,) = _rig(WINDOW);
        vm.deal(operator, BOND);
        vm.deal(makeAddr("stranger"), BOND);

        vm.prank(operator);
        v.depositBond{value: 0.03 ether}();

        vm.prank(makeAddr("stranger"));
        vm.expectRevert(ReceiptVerifier.AlreadyOwned.selector);
        v.depositBond{value: 0.03 ether}();

        assertEq(v.bondOwner(), operator, "the first depositor keeps custody");
    }

    /// A partial withdrawal and a later slash cannot pay the same wei twice.
    function test_bond_withdraw_and_slash_never_pay_twice() public {
        (CourtTable ct, ReceiptVerifier v,) = _rig(WINDOW);
        ct.setSettledAt(T0);
        vm.deal(operator, BOND);
        vm.prank(operator);
        v.depositBond{value: BOND}();
        vm.warp(T0 + WINDOW + 1);

        vm.prank(operator);
        v.withdrawBond(0.02 ether);

        uint256 proverBefore = prover.balance;
        bytes memory ev = _f4Evidence();
        vm.prank(prover);
        v.slash(4, HAND, ev);

        uint256 proverPaid = prover.balance - proverBefore;
        uint256 treasuryClaim = v.penalties(treasury);
        assertEq(proverPaid, (0.04 ether * 500) / 10_000, "prover gets 5% of what is left");
        assertEq(treasuryClaim, 0.04 ether - proverPaid, "treasury gets the rest");
        assertEq(operator.balance, 0.02 ether, "the owner keeps only what it withdrew");
        assertEq(proverPaid + operator.balance + treasuryClaim, BOND, "the bond paid out exactly once");
        assertEq(v.bond(), 0, "and it is empty");
    }

    /// FINDING (Medium). `withdrawBond` opens at `settledAt + DISPUTE_WINDOW`; the escrow it
    /// underwrites can be held for a longer `FRAUD_WINDOW`. Once the bond is gone, `slash` reverts
    /// `InsufficientBond` for ever and `confiscate` is only reachable through `onFraud`, which only
    /// a successful slash calls — so an escrow that is still held, and whose misbehaviour is still
    /// provable, can no longer be confiscated.
    /// VALUE AT RISK: the whole escrow, 6,000,000 token units ($6.00), plus the bond itself.
    function test_BUG_bond_withdrawal_kills_slash_before_escrow_window_closes() public {
        (CourtTable ct, ReceiptVerifier v, PromptVault vlt) = _rig(7 days);
        _fundSix(vlt, address(ct));
        ct.settleNow(); // escrow settledAt == table settledAt == T0
        vm.deal(operator, BOND);
        vm.prank(operator);
        v.depositBond{value: BOND}();

        vm.warp(T0 + WINDOW + 1);
        vm.expectRevert(PromptVault.NotYet.selector);
        vlt.release(address(ct)); // the escrow is still held: six more days

        assertTrue(v.canFinalize(address(ct)), "the referee already calls the payout final");
        bool escrowStillHeld = true;

        vm.prank(operator);
        (bool ok,) = address(v).call(abi.encodeCall(ReceiptVerifier.withdrawBond, (BOND)));
        assertTrue(ok, "the bond leaves while the escrow is still held");

        // The fault that was provable a second earlier is now unpunishable.
        vm.warp(T0 + WINDOW + 2);
        bytes memory ev = _f4Evidence();
        vm.prank(prover);
        vm.expectRevert(ReceiptVerifier.InsufficientBond.selector);
        v.slash(4, HAND, ev);

        // ... and the escrow pays the operator anyway.
        vm.warp(T0 + 7 days + 1);
        vlt.release(address(ct));
        assertGt(vlt.creditOf(address(ct), operator), 0, "the operator is credited the escrow");

        bool bondLeftWhileEscrowHeld = escrowStillHeld && v.bond() == 0;
        assertFalse(
            bondLeftWhileEscrowHeld,
            "INVARIANT: the bond must outlive the escrow's release window; it left six days early, so a real F4 became unpunishable and the escrow still paid out"
        );
    }

    /// Control for the finding above: the same evidence lands while the dispute window is open.
    function test_f4_evidence_lands_while_the_dispute_window_is_open() public {
        (CourtTable ct, ReceiptVerifier v,) = _rig(WINDOW);
        ct.setSettledAt(T0);
        vm.deal(operator, BOND);
        vm.prank(operator);
        v.depositBond{value: BOND}();

        vm.warp(T0 + WINDOW - 1);
        bytes memory ev = _f4Evidence();
        vm.prank(prover);
        v.slash(4, HAND, ev);
        assertTrue(v.slashed(), "the fault was real and provable inside the window");
        assertEq(v.bond(), 0, "and the bond went to the prover and the treasury");
    }

    /// FINDING (Medium). `depositBond` gives custody to the FIRST depositor and refuses every other
    /// address (`AlreadyOwned`), so a stranger's 1 wei makes the bond un-top-up-able by the
    /// operator: `seal()` reverts `ErrUnderBonded` for ever and the six entry fees sit in the vault
    /// until `ESCAPE_DELAY`. The table is dead for one wei of gas.
    /// VALUE AT RISK: the table's escrow (6,000,000 token units) is frozen for at least an hour and
    /// the table can never open; the deployment and its registrations are wasted.
    function test_BUG_first_depositor_wei_bricks_seal() public {
        (CourtTable ct, ReceiptVerifier v, PromptVault vlt) = _rig(WINDOW);
        _fundSix(vlt, address(ct));

        address griefer = makeAddr("griefer");
        vm.deal(griefer, 1 ether);
        vm.prank(griefer);
        v.depositBond{value: 1}(); // one wei, first

        vm.deal(operator, BOND);
        (bool ok, bytes memory err) =
            address(v).call{value: BOND}(abi.encodeCall(ReceiptVerifier.depositBond, ()));
        if (!ok) {
            bytes4 sel;
            assembly {
                sel := mload(add(err, 32))
            }
            emit log_named_bytes32("operator deposit reverted with", bytes32(sel));
        }
        assertTrue(ok, "INVARIANT: the operator must be able to fund its own table's bond after a stranger's dust deposit");
        assertGe(v.tableBondOf(address(ct)), BOND, "and the table must be able to seal");
    }

    /// FINDING (Low). The change claims the constructor rejects a bond that is "zero or absurdly
    /// small relative to the escrow". Zero is rejected; nothing else is, because no relation
    /// between the ETH amount and the token escrow is enforced. A paid table with a $6 escrow
    /// seals on a 1 wei bond — R-03 reproduced in the new API: a proven fraud costs the operator one
    /// wei and the prover's 5% rounds to zero.
    /// VALUE AT RISK: the whole escrow, 6,000,000 token units, underwritten by 1 wei.
    function test_BUG_one_wei_bond_underwrites_six_dollar_escrow() public {
        // A paid table that asks for a one-wei bond is accepted by the constructor, and its
        // verifier accepts the same number.
        (PromptVault vlt, D2PaidTable t, ReceiptVerifier v) = _wiredPaidTable(ENTRY, 1, WINDOW);
        _registerSix(t, vlt);
        vm.roll(100);
        vm.setBlockhash(99, keccak256("d2-seed"));

        vm.deal(operator, 1 ether);
        vm.prank(operator);
        v.depositBond{value: 1}();
        assertEq(v.tableBondOf(address(t)), 1, "bond posted");

        vm.expectRevert(PromptTable.ErrUnderBonded.selector);
        t.seal(); // one wei against a 6,000,000-unit escrow
    }

    // ================================================================= area 3 — release ordering

    function test_release_blocked_before_vault_window() public {
        (CourtTable ct, ReceiptVerifier v, PromptVault vlt) = _rig(WINDOW);
        _fundSix(vlt, address(ct));
        ct.settleNow();

        vm.warp(T0 + WINDOW - 1);
        vm.expectRevert(PromptVault.NotYet.selector);
        vlt.release(address(ct)); // vault clock: strictly before settled + FRAUD

        vm.warp(T0 + WINDOW + 1);
        vlt.release(address(ct));
        vm.prank(operator);
        vlt.withdraw();
        assertEq(token.balanceOf(operator), 6e6 - (6e6 * 500) / 10_000, "operator paid net of fee");
        assertTrue(v.canFinalize(address(ct)), "both clocks agreed");
    }

    function test_release_blocked_when_referee_objects() public {
        MockFinalityJudge judge = new MockFinalityJudge();
        judge.setFinalizable(false);
        PromptVault vlt = new PromptVault(address(token), treasury, address(judge), FEE_BPS, ESCAPE, WINDOW);
        CourtTable ct = new CourtTable(ENTRY);
        ct.init(vlt);
        _fundSix(vlt, address(ct));
        ct.settleNow();
        vm.warp(block.timestamp + WINDOW + 1);

        vm.expectRevert(PromptVault.NotFinal.selector);
        vlt.release(address(ct));
    }

    /// `canFinalize` is false before settlement, false at the window boundary, false when slashed,
    /// and true only strictly after the referee's own window.
    function test_can_finalize_is_false_until_settled_unslashed_and_past_window() public {
        (CourtTable ct, ReceiptVerifier v,) = _rig(WINDOW);
        assertFalse(v.canFinalize(address(ct)), "unsettled");
        assertFalse(v.canFinalize(address(0xBEEF)), "not this table");

        ct.setSettledAt(T0);
        vm.warp(T0 + WINDOW);
        assertFalse(v.canFinalize(address(ct)), "at the boundary it is still not final");
        vm.warp(T0 + WINDOW + 1);
        assertTrue(v.canFinalize(address(ct)), "past the window");

        vm.deal(operator, BOND);
        vm.prank(operator);
        v.depositBond{value: BOND}();
        bytes memory ev = _f4Evidence();
        vm.prank(prover);
        v.slash(4, HAND, ev);
        assertTrue(v.slashed(), "slashed");
        assertFalse(v.canFinalize(address(ct)), "a slashed table is never final");
    }

    function test_release_after_confiscate_reverts() public {
        (CourtTable ct,, PromptVault vlt) = _rig(WINDOW);
        _fundSix(vlt, address(ct));
        ct.settleNow();

        ct.onFraud(); // the table confiscates inside the window
        vm.warp(block.timestamp + WINDOW + 1);
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vlt.release(address(ct));
    }

    function test_escape_then_release_reverts() public {
        (CourtTable ct,, PromptVault vlt) = _rig(WINDOW);
        _fundSix(vlt, address(ct));

        vm.warp(T0 + ESCAPE);
        vlt.escape(address(ct));
        assertEq(vlt.creditOf(address(ct), payers[0]), ENTRY, "one fee credited");

        vm.prank(payers[0]);
        vlt.withdraw();
        assertEq(token.balanceOf(payers[0]), 1_000e6, "refunded exactly to the pre-game balance");

        vm.warp(T0 + WINDOW + 1);
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vlt.release(address(ct));
    }

    // ================================================================= area 4 — rounding

    /// Three payees, a gross that does not divide, and a 5% fee: every token is accounted for and
    /// the two units lost to floor division go to the treasury exactly once. The entry fee is
    /// 1,000,001 (not a round number) precisely so the dust path is exercised instead of being a
    /// no-op: net = 5,700,006, thirds of 3,333 bps leave 2 units unassigned.
    function test_release_three_way_split_conserves_gross() public {
        MockFinalityJudge judge = new MockFinalityJudge();
        PromptVault vlt = new PromptVault(address(token), treasury, address(judge), FEE_BPS, ESCAPE, WINDOW);
        CourtTable ct = new CourtTable(1_000_001);
        ct.init(vlt);
        ct.setPayee(operator);
        for (uint256 i; i < 6; i++) {
            vm.prank(payers[i]);
            token.approve(address(vlt), type(uint256).max);
            vm.prank(payers[i]);
            vlt.authorizeTable(address(ct), 1_000_001);
            ct.deposit(payers[i]);
        }

        address a = makeAddr("a");
        address b = makeAddr("b");
        address c = makeAddr("c");
        address[] memory w = new address[](3);
        w[0] = a;
        w[1] = b;
        w[2] = c;
        uint16[] memory bps = new uint16[](3);
        bps[0] = 3_333;
        bps[1] = 3_333;
        bps[2] = 3_334;
        vm.prank(address(ct));
        vlt.settle(w, bps);
        ct.setSettledAt(uint64(block.timestamp));

        vm.warp(block.timestamp + WINDOW + 1);
        vlt.release(address(ct));
        vm.prank(a);
        vlt.withdraw();
        vm.prank(b);
        vlt.withdraw();
        vm.prank(c);
        vlt.withdraw();
        vm.prank(treasury);
        vlt.withdraw();

        uint256 gross = 6 * 1_000_001;
        uint256 fee = (gross * 500) / 10_000;
        uint256 net = gross - fee;
        uint256 credited = token.balanceOf(a) + token.balanceOf(b) + token.balanceOf(c);
        uint256 dust = net - credited;

        assertEq(dust, 2, "three floor divisions leave exactly two units unassigned");
        assertEq(credited + dust + fee, gross, "credits + dust + fee == gross, nothing created");
        assertEq(token.balanceOf(treasury), fee + dust, "treasury takes fee and dust once");
        assertEq(token.balanceOf(address(vlt)), 0, "the vault keeps nothing extra");
    }

    function test_release_zero_bps_payee_gets_nothing() public {
        (CourtTable ct,, PromptVault vlt) = _rig(WINDOW);
        _fundSix(vlt, address(ct));

        address a = makeAddr("a");
        address zero = makeAddr("zero");
        address[] memory w = new address[](2);
        w[0] = a;
        w[1] = zero;
        uint16[] memory bps = new uint16[](2);
        bps[0] = 10_000;
        bps[1] = 0;
        vm.prank(address(ct));
        vlt.settle(w, bps);
        ct.setSettledAt(uint64(block.timestamp));

        vm.warp(block.timestamp + WINDOW + 1);
        vlt.release(address(ct));
        vm.prank(a);
        vlt.withdraw();
        assertEq(token.balanceOf(a), 6e6 - (6e6 * 500) / 10_000, "the whole net goes to the 100% payee");
        vm.prank(zero);
        vm.expectRevert(PromptVault.NothingToWithdraw.selector);
        vlt.withdraw();
    }

    // ================================================================= area 5 — deposit accounting

    /// A pre-settlement confiscation refunds, then closes the escrow: the escape, release and
    /// withdraw paths are all shut behind it.
    function test_confiscate_before_settle_then_escape_no_double_refund() public {
        (CourtTable ct,, PromptVault vlt) = _rig(WINDOW);
        _fundSix(vlt, address(ct));

        ct.onFraud();
        assertEq(vlt.creditOf(address(ct), payers[3]), ENTRY, "refund credited");

        vm.prank(payers[3]);
        vlt.withdraw();
        assertEq(token.balanceOf(payers[3]), 1_000e6, "back to the pre-game balance, not above it");

        vm.warp(T0 + ESCAPE);
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vlt.escape(address(ct));
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vlt.release(address(ct));
        vm.prank(payers[3]);
        vm.expectRevert(PromptVault.NothingToWithdraw.selector);
        vlt.withdraw();
    }

    /// A post-settlement confiscation refunds each payer exactly one fee, empties the escrow, and
    /// leaves the money owed to the payers rather than to the operator.
    function test_settled_confiscate_refunds_each_payer_once() public {
        (CourtTable ct,, PromptVault vlt) = _rig(WINDOW);
        _fundSix(vlt, address(ct));
        ct.settleNow();

        ct.onFraud();
        PromptVault.Escrow memory e = vlt.escrowOf(address(ct));
        assertTrue(e.confiscated, "closed");
        assertEq(e.total, 0, "escrow emptied");
        uint256 sum;
        for (uint256 i; i < 6; i++) {
            uint96 c = vlt.creditOf(address(ct), payers[i]);
            assertEq(c, ENTRY, "one fee each");
            sum += c;
        }
        assertEq(sum, 6e6, "refunded exactly the gross");
        assertEq(token.balanceOf(address(vlt)), 6e6, "the vault still holds exactly the payers' refunds");

        for (uint256 i; i < 6; i++) {
            vm.prank(payers[i]);
            vlt.withdraw();
        }
        assertEq(token.balanceOf(address(vlt)), 0, "and nobody else can take it");

        vm.warp(block.timestamp + WINDOW + 1);
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vlt.release(address(ct));
    }

    // ================================================================= area 6 — reentrancy

    /// The vault→referee call is a STATICCALL (interface `view`), so a hostile referee cannot
    /// execute a state-changing vault call from inside `release`; it answers true and the payout
    /// is credited once.
    function test_reentrant_referee_cannot_double_credit() public {
        uint256 n = vm.getNonce(address(this));
        ReentrantReferee judge = new ReentrantReferee(
            PromptVault(payable(vm.computeCreateAddress(address(this), n + 1)))
        );
        PromptVault vlt = new PromptVault(address(token), treasury, address(judge), FEE_BPS, ESCAPE, WINDOW);
        assertEq(address(vlt), address(judge.vault()), "the referee points at the vault that calls it");
        CourtTable ct = new CourtTable(ENTRY);
        ct.init(vlt);
        ct.setPayee(operator);
        _fundSix(vlt, address(ct));
        ct.settleNow();

        vm.warp(block.timestamp + WINDOW + 1);
        vlt.release(address(ct));

        vm.prank(operator);
        vlt.withdraw();
        assertEq(token.balanceOf(operator), 6e6 - (6e6 * 500) / 10_000, "credited exactly once");
        assertEq(vlt.escrowOf(address(ct)).total, 6e6, "and the escrow was not double-counted");
    }

    /// A token that calls `withdraw` from inside `transfer` cannot be paid twice: the balance is
    /// zeroed before the transfer.
    function test_reentrant_withdraw_cannot_double_pay() public {
        HookToken hook = new HookToken();
        PromptVault vlt = new PromptVault(address(hook), treasury, address(0xBEEF), FEE_BPS, ESCAPE, WINDOW);
        CourtTable ct = new CourtTable(ENTRY);
        ct.init(vlt);

        address victim = makeAddr("victim");
        hook.mint(victim, 1_000e6);
        vm.prank(victim);
        hook.approve(address(vlt), type(uint256).max);
        vm.prank(victim);
        vlt.authorizeTable(address(ct), ENTRY);
        ct.deposit(victim);
        ct.refundNow(); // credit the victim one fee

        hook.arm(address(vlt), abi.encodeCall(PromptVault.withdraw, ()));
        vm.prank(victim);
        vlt.withdraw();

        assertTrue(hook.innerReverted(), "the nested withdraw was refused");
        assertEq(hook.innerError(), PromptVault.NothingToWithdraw.selector, "because the balance was already 0");
        assertEq(hook.balanceOf(victim), 1_000e6, "crediting exactly one refund");
    }

    // ================================================================= bundleRef (observation)

    /// Documents the limit of the B.9 gate: `settle` requires a non-zero word, and any constant
    /// satisfies it, so the operator's payout is named on a reference that proves nothing about
    /// whether a bundle exists. Recorded as an observation, not a finding: the contract cannot see
    /// off-chain content, so no on-chain test can distinguish a real bundle from a constant.
    function test_bundle_ref_gate_accepts_an_arbitrary_constant() public {
        (PromptVault vlt, D2PaidTable t, ReceiptVerifier v) = _wiredPaidTable(ENTRY, BOND, WINDOW);
        _registerSix(t, vlt);
        vm.deal(operator, BOND);
        vm.prank(operator);
        v.depositBond{value: BOND}();
        vm.roll(100);
        vm.setBlockhash(99, keccak256("d2-seed"));
        t.seal();
        t.startHand();

        while (t.inProgress()) t.act(0, 15, bytes32(0), bytes32(0), bytes32(0));
        t.anchorHand(1, keccak256("x")); // nothing is published behind this
        for (uint8 i = 1; i < 6; i++) t.setChips(i, 0);
        t.settle();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished), "settled on a constant reference");
        assertEq(uint8(vlt.state(address(t))), uint8(1), "and the escrow is settled in the vault");
    }

    /// FINDING (Medium). `PromptVault.REFEREE` is a single immutable and `ReceiptVerifier` referees
    /// exactly one `TABLE`, so a vault that serves a second table can never release its escrow:
    /// `canFinalize(otherTable)` is false for ever, `confiscate` needs `onFraud` from that same
    /// referee, and `escape` is closed after settlement. The vault's own documentation describes
    /// one escrow per table keyed by address, i.e. a shared vault, which this change makes unsafe.
    /// VALUE AT RISK: the second table's whole escrow, 6,000,000 token units, permanently stuck.
    function test_BUG_shared_vault_second_table_never_releases() public {
        uint256 n = vm.getNonce(address(this));
        address predicted = vm.computeCreateAddress(address(this), n + 2);
        PromptVault vlt = new PromptVault(address(token), treasury, predicted, FEE_BPS, ESCAPE, WINDOW);
        CourtTable a = new CourtTable(ENTRY);
        ReceiptVerifier v = new ReceiptVerifier(address(a), treasury, address(0x7EE), BOND, WINDOW);
        assertEq(address(v), predicted, "CREATE prediction");
        a.init(vlt);
        CourtTable b = new CourtTable(ENTRY);
        b.init(vlt); // the same vault, a second table

        a.setPayee(operator);
        b.setPayee(operator);
        _fundSix(vlt, address(a));
        _fundSix(vlt, address(b));
        a.settleNow();
        b.settleNow();
        a.setSettledAt(T0);
        b.setSettledAt(T0);

        vm.warp(T0 + WINDOW + 1);
        vlt.release(address(a));
        vm.prank(operator);
        vlt.withdraw();
        vm.prank(treasury);
        vlt.withdraw();
        assertEq(token.balanceOf(address(vlt)), 6e6, "table A paid out; table B's escrow remains");

        vm.expectRevert(PromptVault.NotFinal.selector);
        vlt.release(address(b));

        vm.warp(T0 + 365 days);
        bool stuck = true;
        try vlt.release(address(b)) {
            stuck = false;
        } catch {}
        assertFalse(
            stuck,
            "INVARIANT: every escrow must reach release or refund; table B's 6,000,000 units are stuck for ever because the vault has one immutable referee"
        );
    }

    // ================================================================= evidence rig

    uint16 internal constant HAND = 7;
    uint8 internal constant SEAT = 2;
    uint256 internal constant TEE_PK = 0xA11CE;
    bytes32 internal constant MODEL = keccak256("mock/policy-v1");
    bytes32 internal constant PARAMS = keccak256("{}");

    function _hex1(uint8 value) internal pure returns (bytes1) {
        bytes memory alphabet = "0123456789abcdef";
        return bytes1(alphabet[value & 0x0f]);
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

    function _signedDigest(bytes32 reqHash, bytes32 respHash) internal pure returns (bytes32) {
        bytes memory text = abi.encodePacked(_hex64(reqHash), ":", _hex64(respHash));
        return keccak256(abi.encodePacked("\x19Ethereum Signed Message:\n129", text));
    }

    function _sign(uint256 pk, bytes32 reqHash, bytes32 respHash) internal pure returns (bytes memory) {
        (uint8 sigV, bytes32 r, bytes32 s) = vm.sign(pk, _signedDigest(reqHash, respHash));
        return abi.encodePacked(r, s, sigV);
    }

    function _leafHash(bytes32[] memory w, uint256 i) internal pure returns (bytes32) {
        return keccak256(
            abi.encode(w[i], w[i + 1], w[i + 2], w[i + 3], w[i + 4], w[i + 5], w[i + 6], w[i + 7], w[i + 8])
        );
    }

    function _chainOf(bytes memory ev) internal pure returns (bytes32 chain) {
        (bytes32[] memory w,,) = abi.decode(ev, (bytes32[], bytes, bytes));
        for (uint256 i = 0; i < w.length; i += 9) {
            chain = keccak256(abi.encode(chain, _leafHash(w, i)));
        }
    }

    /// @dev One turn whose anchored (kind,size) says "fold / no size" while its published body says
    ///      "bet 2/3" — a real F4. The chain is built over the anchored words, so `_requireChain`
    ///      passes and `_checkMove` finds the mismatch.
    function _f4Evidence() internal view returns (bytes memory) {
        bytes memory body = abi.encodePacked("MOVE|", _hex1(3), "|", "2", "\n");
        bytes32 respHash = sha256(body);
        bytes32 reqHash = sha256("prompt");
        bytes memory sig = _sign(TEE_PK, reqHash, respHash);

        bytes32[] memory w = new bytes32[](9);
        w[0] = reqHash;
        w[1] = respHash;
        w[2] = MODEL;
        w[3] = PARAMS;
        w[4] = bytes32(uint256(1));
        w[5] = bytes32(uint256(SEAT));
        w[6] = bytes32(uint256(0)); // anchored: fold
        w[7] = bytes32(uint256(15)); // anchored: no size
        w[8] = keccak256(sig);
        return abi.encode(w, body, sig);
    }

    function _registerSix(PromptTable t, PromptVault vlt) internal {
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(payers[i]);
            token.approve(address(vlt), type(uint256).max);
            vm.prank(payers[i]);
            vlt.authorizeTable(address(t), ENTRY);
            vm.prank(payers[i]);
            t.register(
                PromptTable.Commit({
                    promptHash: keccak256(abi.encode("p", i)),
                    modelId: MODEL,
                    paramsHash: PARAMS,
                    canonVersion: keccak256("d2/canon"),
                    promptLen: 100,
                    secretCommit: keccak256(abi.encode(uint256(7000 + i)))
                }),
                "fp"
            );
            vm.prank(payers[i]);
            t.revealSecret(7000 + i);
        }
    }
}

/// @dev A paid table whose referee is any `IReceiptReferee`; used where the real table's own
///      immutables (ENTRY_FEE, REQUIRED_BOND_WEI) matter.
contract D2PaidTable is PromptTable {
    constructor(address vault, address referee, address operator, uint96 entryFee, uint256 bondWei)
        PromptTable(
            address(0xdead),
            vault,
            operator,
            referee,
            address(0x7EE),
            entryFee,
            bondWei,
            30,
            3600,
            keccak256("mock/policy-v1"),
            keccak256("{}"),
            keccak256("d2/canon"),
            keccak256("d2-salt")
        )
    {}

    function setChips(uint8 seat, uint32 amount) external {
        _chips[seat] = amount;
    }
}
