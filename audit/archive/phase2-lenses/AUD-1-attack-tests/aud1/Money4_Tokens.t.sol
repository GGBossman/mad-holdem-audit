// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {PromptVault} from "../../../contracts/PromptVault.sol";
import {Aud1Base} from "./Aud1Base.sol";

/// @dev A 1% fee-on-transfer token: every move delivers 99% and burns 1%. The vault credits the
///      nominal amount and never measures what arrived.
contract FeeToken {
    string public name = "Fee USD";
    string public symbol = "fUSD";
    uint8 public constant decimals = 6;
    uint256 public totalSupply;
    uint256 public burned;
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    error InsufficientBalance();
    error InsufficientAllowance();

    function mint(address to, uint256 amount) external {
        totalSupply += amount;
        balanceOf[to] += amount;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        _move(msg.sender, to, amount);
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        uint256 allowed = allowance[from][msg.sender];
        if (allowed != type(uint256).max) {
            if (allowed < amount) revert InsufficientAllowance();
            allowance[from][msg.sender] = allowed - amount;
        }
        _move(from, to, amount);
        return true;
    }

    function _move(address from, address to, uint256 amount) private {
        if (balanceOf[from] < amount) revert InsufficientBalance();
        uint256 fee = amount / 100;
        balanceOf[from] -= amount;
        balanceOf[to] += amount - fee;
        totalSupply -= fee;
        burned += fee;
    }
}

/// @dev A token that reenters `withdraw()` from inside its own `transfer`, the exact moment the
///      vault's credit has been zeroed but the tokens are still in flight.
contract ReentrantToken {
    string public name = "Re USD";
    string public symbol = "rUSD";
    uint8 public constant decimals = 6;
    uint256 public totalSupply;
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    PromptVault public target;
    bool public armed;
    uint256 public reentries;
    bool public nestedReverted;

    function mint(address to, uint256 amount) external {
        totalSupply += amount;
        balanceOf[to] += amount;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function setTarget(PromptVault v) external {
        target = v;
    }

    function approveVault(PromptVault v) external {
        allowance[address(this)][address(v)] = type(uint256).max;
    }

    function arm() external {
        armed = true;
    }

    function authorize(PromptVault v, address table, uint96 amount) external {
        v.authorizeTable(table, amount);
    }

    function withdrawFrom(PromptVault v) external {
        v.withdraw();
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        require(balanceOf[msg.sender] >= amount, "balance");
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        if (armed && address(target) != address(0)) {
            armed = false;
            reentries += 1;
            try target.withdraw() {
                nestedReverted = false;
            } catch {
                nestedReverted = true;
            }
        }
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        uint256 allowed = allowance[from][msg.sender];
        if (allowed != type(uint256).max) {
            require(allowed >= amount, "allowance");
            allowance[from][msg.sender] = allowed - amount;
        }
        require(balanceOf[from] >= amount, "balance");
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
        return true;
    }
}

contract TokenTable {
    PromptVault public immutable vault;

    constructor(PromptVault v, uint96 fee) {
        vault = v;
        v.open(address(this), fee, 6);
    }

    function deposit(address payer) external {
        vault.deposit(payer);
    }
}

/// @notice AUD-1 lens (e): what a hostile or lossy token can do to every pull, and whether the
///         payer list can be grown past the six seats the loops were sized for.
contract Money4Tokens is Aud1Base {
    function setUp() public {
        _baseSetUp();
        _fundSeats(address(vault), address(token));
    }

    /// @notice **AUD1-04** — a fee-on-transfer token breaks the conservation equality at deposit
    ///         time: the vault credits 6 x 1e6 but holds 6 x 990_000. The sixth withdrawer's claim
    ///         is not backed. No `balanceOf` delta is measured at PromptVault.sol:165.
    function test_BUG_fee_on_transfer_breaks_the_conservation_equality() public {
        FeeToken feeToken = new FeeToken();
        PromptVault v = new PromptVault(address(feeToken), treasury, address(finality), FEE_BPS, ESCAPE, FRAUD);
        TokenTable t = new TokenTable(v, ENTRY);

        for (uint8 i; i < 6; i++) {
            feeToken.mint(seat[i], 100_000e6);
            vm.startPrank(seat[i]);
            feeToken.approve(address(v), type(uint256).max);
            v.authorizeTable(address(t), ENTRY);
            vm.stopPrank();
            t.deposit(seat[i]);
        }

        uint256 gross = 6 * uint256(ENTRY); // escrowed / credited
        uint256 held = feeToken.balanceOf(address(v));
        assertEq(v.escrowOf(address(t)).total, gross, "the escrow records the nominal fee");
        assertEq(held, 5_940_000, "but only 99% of each fee arrived");
        assertLe(gross, held, "AUD1-04: I1 -- every credit must be backed by a token in the vault");

        // The shortfall is real: five withdrawals succeed, the sixth has nothing to pay with.
        vm.warp(T0 + ESCAPE);
        v.escape(address(t));
        for (uint8 i; i < 5; i++) {
            vm.prank(seat[i]);
            v.withdraw();
        }
        assertEq(feeToken.balanceOf(address(v)), 990_000, "five 1% burns later, the sixth claim is short");
        vm.prank(seat[5]);
        vm.expectRevert(FeeToken.InsufficientBalance.selector);
        v.withdraw();
    }

    /// @notice A token that reenters `withdraw` from its own transfer gets `NothingToWithdraw`: the
    ///         credit is zeroed before the external call (CEI). One credit, one payout.
    function test_reentrant_token_cannot_withdraw_twice() public {
        ReentrantToken rt = new ReentrantToken();
        PromptVault v = new PromptVault(address(rt), treasury, address(finality), FEE_BPS, ESCAPE, FRAUD);
        TokenTable t = new TokenTable(v, ENTRY);
        rt.setTarget(v);

        rt.mint(address(rt), ENTRY);
        rt.approveVault(v);
        rt.authorize(v, address(t), ENTRY);
        t.deposit(address(rt)); // the token itself is the payer

        vm.warp(T0 + ESCAPE);
        v.escape(address(t));
        assertEq(v.creditOf(address(t), address(rt)), ENTRY);

        rt.arm();
        rt.withdrawFrom(v);

        assertEq(rt.reentries(), 1, "the transfer did reenter");
        assertTrue(rt.nestedReverted(), "and the nested withdraw was refused");
        assertEq(rt.balanceOf(address(rt)), ENTRY, "exactly one fee, once");
        assertEq(rt.balanceOf(address(v)), 0, "the vault is empty");
    }

    /// @notice The payer list is capped by the escrow's seat count, so the refund and release loops
    ///         are bounded at six even for a table that pulls for the same wallet repeatedly.
    function test_payer_list_is_bounded_by_the_six_seats() public {
        TokenTable t = new TokenTable(vault, ENTRY);
        for (uint8 i; i < 6; i++) {
            vm.startPrank(seat[i]);
            vault.authorizeTable(address(t), ENTRY);
            vm.stopPrank();
            t.deposit(seat[i]);
        }
        assertEq(vault.escrowOf(address(t)).seatsPaid, 6);

        address late = makeAddr("seventh");
        token.mint(late, ENTRY);
        vm.startPrank(late);
        token.approve(address(vault), type(uint256).max);
        vault.authorizeTable(address(t), ENTRY);
        vm.stopPrank();

        // A seventh consent is granted but the escrow is full: no seventh entry in _payers, so
        // neither the refund loop nor the confiscate loop can grow.
        vm.expectRevert(PromptVault.BadSeats.selector);
        t.deposit(late);
    }

    /// @notice One payee in, one payee out: PromptTable always names a single winner
    ///         (PromptTable.sol:617-621), so `release`'s loop is one iteration on every real path.
    function test_release_loop_sees_the_single_payee_the_table_names() public {
        TokenTable t = new TokenTable(vault, ENTRY);
        for (uint8 i; i < 6; i++) {
            vm.startPrank(seat[i]);
            vault.authorizeTable(address(t), ENTRY);
            vm.stopPrank();
            t.deposit(seat[i]);
        }
        address[] memory w = new address[](1);
        w[0] = operatorAddr;
        uint16[] memory b = new uint16[](1);
        b[0] = 10_000;
        vm.prank(address(t));
        vault.settle(w, b);

        PromptVault.Escrow memory e = vault.escrowOf(address(t));
        assertEq(e.payoutTo.length, 1, "one payee");
        assertEq(e.payoutBps.length, 1, "one share");
    }
}
