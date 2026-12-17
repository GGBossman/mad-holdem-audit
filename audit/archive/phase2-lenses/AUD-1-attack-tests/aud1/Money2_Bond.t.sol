// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {PromptVault} from "../../../contracts/PromptVault.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {ReceiptVerifier} from "../../../contracts/ReceiptVerifier.sol";
import {MockERC20} from "../../../contracts/mocks/MockERC20.sol";
import {Aud1Base} from "./Aud1Base.sol";

/// @dev The table shape the referee reads: VAULT() (hop one), settledAt, a chain, OPERATOR, and
///      the two verdict reads a slash needs. This is the collaborator `_escrowWindowEnds` was
///      written for.
contract BondTable {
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

/// @dev Two escrows in one vault: the F-4 topology, with a per-table view of settle.
contract BondActor {
    PromptVault public immutable vault;
    uint64 public settledAt;

    constructor(PromptVault v, uint96 fee) {
        vault = v;
        v.open(address(this), fee, 6);
    }

    function deposit(address payer) external {
        vault.deposit(payer);
    }

    function settleNow() external {
        address[] memory w = new address[](1);
        w[0] = address(this);
        uint16[] memory b = new uint16[](1);
        b[0] = 10_000;
        vault.settle(w, b);
        settledAt = uint64(block.timestamp);
    }
}

/// @notice AUD-1 lens: the ETH bond, the two clocks it must outlive, the floor it is allowed to sit
///         on, and the one deploy topology that strands an escrow.
contract Money2Bond is Aud1Base {
    uint256 internal constant ONE = 1 ether;

    function setUp() public {
        _baseSetUp();
    }

    // ------------------------------------------------------------- (c) the two clocks

    /// @notice The vault's window is the longer one; the bond must wait for it even after the
    ///         referee already agrees the payout is final.
    function test_bond_waits_for_the_longer_of_the_two_windows() public {
        (ReceiptVerifier v, PromptVault vlt, BondTable t) = _wired(14 days);
        t.settleNow();
        vm.deal(operatorAddr, ONE);
        vm.prank(operatorAddr);
        v.depositBond{value: ONE}();

        vm.warp(T0 + 7 days + 1);
        assertTrue(v.canFinalize(address(t)), "the referee calls it final");
        vm.expectRevert(PromptVault.NotYet.selector);
        vlt.release(address(t));
        vm.prank(operatorAddr);
        vm.expectRevert(ReceiptVerifier.NotFinal.selector);
        v.withdrawBond(ONE);

        vm.warp(T0 + 14 days + 1);
        vlt.release(address(t));
        vm.prank(operatorAddr);
        v.withdrawBond(ONE);
        assertEq(operatorAddr.balance, ONE, "the bond goes home after the longer window");
    }

    /// @notice Boundary, equal windows: at exactly settled + window the payout is still disputed
    ///         and the bond still locked; one second later both doors open.
    function test_at_the_exact_boundary_both_doors_stay_shut() public {
        (ReceiptVerifier v, PromptVault vlt, BondTable t) = _wired(7 days);
        t.settleNow();
        vm.deal(operatorAddr, ONE);
        vm.prank(operatorAddr);
        v.depositBond{value: ONE}();

        vm.warp(T0 + 7 days); // exactly, not one second past
        vm.expectRevert(PromptVault.NotFinal.selector);
        vlt.release(address(t));
        vm.prank(operatorAddr);
        vm.expectRevert(ReceiptVerifier.NotFinal.selector);
        v.withdrawBond(ONE);
    }

    function test_one_second_past_the_boundary_both_doors_open() public {
        (ReceiptVerifier v, PromptVault vlt, BondTable t) = _wired(7 days);
        t.settleNow();
        vm.deal(operatorAddr, ONE);
        vm.prank(operatorAddr);
        v.depositBond{value: ONE}();

        vm.warp(T0 + 7 days + 1);
        vlt.release(address(t));
        assertEq(vlt.state(address(t)), 2, "released at the same second");
        vm.prank(operatorAddr);
        v.withdrawBond(ONE);
    }

    /// @notice The bond pays the table's OPERATOR, whoever calls. A stranger calling only moves the
    ///         money to the operator.
    function test_withdrawBond_pays_the_operator_not_the_caller() public {
        (ReceiptVerifier v, PromptVault vlt, BondTable t) = _wired(7 days);
        t.settleNow();
        vm.deal(operatorAddr, ONE);
        vm.prank(operatorAddr);
        v.depositBond{value: ONE}();

        address stranger = makeAddr("bond-stranger");
        vm.warp(T0 + 7 days + 1);
        vm.prank(stranger);
        v.withdrawBond(ONE);
        assertEq(operatorAddr.balance, ONE, "operator paid");
        assertEq(stranger.balance, 0, "caller paid nothing");
    }

    /// @notice The two hops `_escrowWindowEnds` depends on resolve on the real table, so the floor
    ///         is not silently DISPUTE_WINDOW on this tree. Count: hop 1 (VAULT) and hop 2
    ///         (FRAUD_WINDOW), both 32-byte non-empty answers.
    function test_real_prompt_table_answers_both_hops() public {
        PromptTable t = _deployTable(3600, ENTRY, BOND);
        assertEq(address(t.VAULT()), address(vault), "hop 1: VAULT()");
        assertEq(vault.FRAUD_WINDOW(), FRAUD, "hop 2: FRAUD_WINDOW()");

        // The same calls the referee makes, asserted to return a full word each.
        (bool ok1, bytes memory d1) = address(t).staticcall(abi.encodeWithSignature("VAULT()"));
        (bool ok2, bytes memory d2) = address(vault).staticcall(abi.encodeWithSignature("FRAUD_WINDOW()"));
        assertTrue(ok1 && d1.length >= 32, "hop 1 is not empty");
        assertTrue(ok2 && d2.length >= 32, "hop 2 is not empty");
    }

    // ------------------------------------------------------------------- (f) economics

    /// @notice **AUD1-03** — `MIN_BOND_WEI` is 0.001 ETH. Six $1 seats are $6; 0.001 ETH is $2 at
    ///         the $2,000/ETH the e2e itself uses (e2e/run_e2e.py:344), and only reaches $6 at
    ///         $6,000/ETH. B.7's rule is one entry fee per seat at the deploy price; the floor is
    ///         the only on-chain rule and it is a third of the escrow at the repo's own price.
    function test_BUG_bond_floor_under_covers_the_escrow() public {
        uint256 floorWei = 0.001 ether; // MIN_BOND_WEI, asserted against the getter below
        bondStub.setBond(floorWei);
        PromptTable t = _deployTable(3600, ENTRY, floorWei);
        _seatAndRegister(t, ENTRY);
        _revealAndSeal(t); // the floor is enough to open play
        assertEq(t.MIN_BOND_WEI(), floorWei, "the constant under test");

        uint256 escrowUsd = 6 * 1; // six seats at $1
        uint256 ethUsd = 2_000; // e2e/run_e2e.py:344: "$6 escrow at ~$2,000/ETH"
        uint256 bondUsd = t.MIN_BOND_WEI() * ethUsd / 1e18;
        assertGe(bondUsd, escrowUsd, "AUD1-03: the floor must cover one entry fee per seat");
    }

    // ------------------------------------------------------- F-4 / D3-03, re-derived

    /// @notice **AUD1-02** — a second table in the same vault can never release: the vault's one
    ///         REFEREE answers `canFinalize` for one TABLE. After settlement `escape` and `refund`
    ///         are closed, so the escrow has no exit at all (only a proven fraud could confiscate
    ///         it). Reachable at b9f0225: `PromptVault.open` has no second-table guard
    ///         (PromptVault.sol:111-123) and `canFinalize` returns false for any other table
    ///         (ReceiptVerifier.sol:219-225).
    function test_BUG_shared_vault_strands_the_second_tables_escrow() public {
        uint256 n = vm.getNonce(address(this));
        address aAddr = vm.computeCreateAddress(address(this), n + 2);
        ReceiptVerifier ref = new ReceiptVerifier(aAddr, treasury, teeAddr, BOND, 7 days);
        PromptVault vlt = new PromptVault(address(token), treasury, address(ref), FEE_BPS, ESCAPE, 7 days);
        BondActor a = new BondActor(vlt, ENTRY);
        require(address(a) == aAddr, "table A address prediction drifted");
        BondActor b = new BondActor(vlt, ENTRY);

        for (uint8 i; i < 6; i++) {
            token.mint(seat[i], 100_000e6);
            vm.startPrank(seat[i]);
            token.approve(address(vlt), type(uint256).max);
            vlt.authorizeTable(address(a), ENTRY);
            vlt.authorizeTable(address(b), ENTRY);
            vm.stopPrank();
            a.deposit(seat[i]);
            b.deposit(seat[i]);
        }
        a.settleNow();
        b.settleNow();
        assertEq(token.balanceOf(address(vlt)), 12 * uint256(ENTRY), "two escrows in one vault");

        vm.warp(T0 + 7 days + 1);
        vlt.release(address(a)); // A's referee is the vault's referee
        assertEq(vlt.creditOf(address(a), address(a)), 5_700_000, "A releases");

        vm.warp(T0 + 372 days);
        try vlt.release(address(b)) {
            assertEq(vlt.creditOf(address(b), address(b)), 5_700_000, "B releases");
        } catch {
            fail("AUD1-02: table B's escrow (6_000_000 units) has no release path, ever");
        }
    }

    // ------------------------------------------------------------- ETH conservation

    function test_eth_conservation_after_a_slash() public {
        (ReceiptVerifier v, PromptVault vlt, BondTable t) = _wired(7 days);
        t.settleNow();
        vm.deal(operatorAddr, ONE);
        vm.prank(operatorAddr);
        v.depositBond{value: ONE}();

        (bytes32[] memory leaves, bytes memory body) = _fraudHand(t);
        address prover = makeAddr("prover");
        vm.prank(prover);
        v.slash(4, 7, abi.encode(leaves, uint256(0), body, bytes("")));

        uint256 proverPaid = ONE * 500 / 10_000;
        uint256 treasuryClaim = ONE - proverPaid;
        assertEq(prover.balance, proverPaid, "5% to the prover");
        assertEq(v.penalties(treasury), treasuryClaim, "95% is a claim");
        assertEq(v.bond(), 0, "bond gone");
        assertEq(address(v).balance, treasuryClaim, "the held ETH is exactly the treasury claim");
        assertEq(address(v).balance + prover.balance, ONE, "ETH out + ETH held == ETH deposit");

        vm.prank(treasury);
        v.withdrawPenalties();
        assertEq(address(v).balance, 0, "the verifier holds nothing after both pulls");
        assertEq(treasury.balance, treasuryClaim);
        assertEq(treasury.balance + prover.balance, ONE, "one bond paid out exactly once");
    }

    /// @notice Partial withdrawal then a slash: the two payers never exceed the deposit.
    function test_partial_withdraw_then_slash_never_pays_twice() public {
        (ReceiptVerifier v, PromptVault vlt, BondTable t) = _wired(7 days);
        t.settleNow();
        vm.deal(operatorAddr, ONE);
        vm.prank(operatorAddr);
        v.depositBond{value: ONE}();
        vm.warp(T0 + 7 days + 1);

        vm.prank(operatorAddr);
        v.withdrawBond(0.4 ether);
        assertEq(v.bond(), 0.6 ether, "partial withdrawal leaves the rest underwriting");

        (bytes32[] memory leaves, bytes memory body) = _fraudHand(t);
        address prover = makeAddr("prover2");
        vm.prank(prover);
        v.slash(4, 7, abi.encode(leaves, uint256(0), body, bytes("")));

        assertEq(prover.balance, 0.03 ether, "5% of what remained");
        assertEq(v.penalties(treasury), 0.57 ether, "95% of what remained");
        assertEq(operatorAddr.balance + prover.balance + v.penalties(treasury), ONE, "exactly one bond");
    }

    function test_withdrawPenalties_is_treasury_only() public {
        (ReceiptVerifier v,, BondTable t) = _wired(7 days);
        t.settleNow();
        vm.deal(operatorAddr, ONE);
        vm.prank(operatorAddr);
        v.depositBond{value: ONE}();
        (bytes32[] memory leaves, bytes memory body) = _fraudHand(t);
        vm.prank(makeAddr("prover3"));
        v.slash(4, 7, abi.encode(leaves, uint256(0), body, bytes("")));

        vm.prank(makeAddr("not-treasury"));
        vm.expectRevert(ReceiptVerifier.ZeroAddress.selector);
        v.withdrawPenalties();
    }

    // ------------------------------------------------------------------- helpers

    /// @dev Deploy referee + vault + table with `fraudWindow` on the vault and a 7-day dispute
    ///      window, in the one order that lets the referee name the table.
    function _wired(uint64 fraudWindow) internal returns (ReceiptVerifier v, PromptVault vlt, BondTable t) {
        uint256 n = vm.getNonce(address(this));
        address tableAddr = vm.computeCreateAddress(address(this), n + 2);
        v = new ReceiptVerifier(tableAddr, treasury, teeAddr, BOND, 7 days);
        vlt = new PromptVault(address(token), treasury, address(v), FEE_BPS, ESCAPE, fraudWindow);
        t = new BondTable(vlt, ENTRY);
        require(address(t) == tableAddr, "table address prediction drifted");
        t.setOperator(operatorAddr);
    }

    /// @dev One anchored leaf whose response says "fold" while the leaf records a bet: an F4 the
    ///      court can read in the bare MOVE| shape.
    function _fraudHand(BondTable t) internal returns (bytes32[] memory leaves, bytes memory body) {
        body = bytes("MOVE|0|F\nthe model folded");
        bytes32 respHash = sha256(body);
        bytes32 reqHash = sha256("aud1-request-7");

        bytes32[] memory w = new bytes32[](9);
        w[0] = reqHash;
        w[1] = respHash;
        w[2] = MODEL;
        w[3] = PARAMS;
        w[4] = bytes32(uint256(1));
        w[5] = bytes32(uint256(2));
        w[6] = bytes32(uint256(3)); // recorded: bet, size two-thirds
        w[7] = bytes32(uint256(2));
        w[8] = bytes32(0);

        bytes32 leaf = keccak256(abi.encode(w[0], w[1], w[2], w[3], w[4], w[5], w[6], w[7], w[8]));
        t.setChain(keccak256(abi.encode(bytes32(0), leaf)));
        leaves = w;
    }
}
