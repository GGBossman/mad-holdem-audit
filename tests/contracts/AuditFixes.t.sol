// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptVault} from "../../contracts/PromptVault.sol";
import {ReceiptVerifier} from "../../contracts/ReceiptVerifier.sol";
import {MockERC20} from "../../contracts/mocks/MockERC20.sol";
import {MockRefereeTable} from "../../contracts/mocks/MockRefereeTable.sol";
import {MockFinalityJudge} from "../../contracts/mocks/MockFinalityJudge.sol";

/// @dev PV-1's attack shape: a contract that calls `open` about itself and then pulls a victim's
///      vault-wide ERC-20 allowance. Twelve lines, no seat, no game.
contract FakeTable {
    PromptVault private immutable _v;

    address[] private _w;
    uint16[] private _b;

    constructor(PromptVault v_, uint96 fee) {
        _v = v_;
        v_.open(address(this), fee, 6);
    }

    function pull(address payer) external {
        _v.deposit(payer);
    }

    function cashOut(address to) external {
        _w = new address[](1);
        _w[0] = to;
        _b = new uint16[](1);
        _b[0] = 10_000;
        _v.settle(_w, _b);
    }
}

/// @notice The audit's Critical/High findings, held as properties rather than as prose.
///         Each test is the exploit the auditors executed, rewritten so that PASSING means the
///         exploit no longer works.
contract AuditFixes is Test {
    uint256 internal constant TEE_PK = 0xA11CE;
    bytes32 internal constant MODEL = keccak256("mock/policy-v1");
    bytes32 internal constant PARAMS = keccak256("{}");

    uint16 internal constant HAND = 7;
    uint8 internal constant SEAT = 2;

    MockERC20 internal token;
    PromptVault internal vault;
    MockFinalityJudge internal finality;
    address internal treasury;
    address internal victim;

    uint96 internal constant ENTRY = 10 ether;

    function setUp() public {
        token = new MockERC20("Mock USD", "mUSD", 18);
        treasury = makeAddr("treasury");
        finality = new MockFinalityJudge();
        vault = new PromptVault(address(token), treasury, address(finality), 500, 24 hours, 1 hours);

        victim = makeAddr("victim");
        token.mint(victim, 100 ether);
        vm.prank(victim);
        token.approve(address(vault), type(uint256).max); // the player approves the real game's vault
    }

    // --------------------------------------------------------------- PV-1 (Critical)

    /// The vault used to treat an ERC-20 allowance as consent for any contract that called
    /// `open` about itself, so a fake table could pull the whole approval and settle to itself.
    function test_pv1_a_fake_table_cannot_pull_an_approval() public {
        FakeTable fake = new FakeTable(vault, ENTRY);
        address attacker = makeAddr("attacker");

        vm.expectRevert(PromptVault.NotAuthorized.selector);
        fake.pull(victim);

        assertEq(token.balanceOf(victim), 100 ether, "the victim's balance is untouched");
        assertEq(vault.creditOf(address(fake), attacker), 0, "nothing reached the attacker");
    }

    /// ... and the same holds after the fake table has settled and its (empty) payout has been
    /// released: settlement moves only money that was actually paid into ITS escrow, which is
    /// nothing.
    function test_pv1_a_fake_table_settles_to_zero() public {
        FakeTable fake = new FakeTable(vault, ENTRY);
        address attacker = makeAddr("attacker");

        fake.cashOut(attacker);
        assertEq(vault.creditOf(address(fake), attacker), 0, "settle credits nothing");
        vm.warp(block.timestamp + vault.FRAUD_WINDOW());
        vault.release(address(fake));
        assertEq(vault.creditOf(address(fake), attacker), 0, "no escrow, no payout");
        assertEq(token.balanceOf(address(vault)), 0);
    }

    /// Consent is per table and per seat: authorising table A spends nothing at table B.
    function test_pv1_consent_is_per_table_and_is_consumed() public {
        FakeTable a = new FakeTable(vault, ENTRY);
        FakeTable b = new FakeTable(vault, ENTRY);

        vm.prank(victim);
        vault.authorizeTable(address(a), ENTRY);
        assertEq(vault.authorizationOf(victim, address(a)), ENTRY);

        vm.expectRevert(PromptVault.NotAuthorized.selector);
        b.pull(victim);

        a.pull(victim);
        assertEq(token.balanceOf(victim), 100 ether - ENTRY, "the authorised table was paid");
        assertEq(vault.authorizationOf(victim, address(a)), 0, "the grant is spent");

        vm.expectRevert(PromptVault.NotAuthorized.selector);
        a.pull(victim); // a table cannot draw twice from one grant
    }

    function test_pv1_revoking_consent_blocks_the_pull() public {
        FakeTable a = new FakeTable(vault, ENTRY);

        vm.prank(victim);
        vault.authorizeTable(address(a), ENTRY);
        vm.prank(victim);
        vault.authorizeTable(address(a), 0);

        vm.expectRevert(PromptVault.NotAuthorized.selector);
        a.pull(victim);
    }

    function test_pv1_zero_table_is_rejected() public {
        vm.prank(victim);
        vm.expectRevert(PromptVault.ZeroAddress.selector);
        vault.authorizeTable(address(0), ENTRY);
    }

    /// Consent is one seat at one table, for that table's own fee: a larger grant would let a table
    /// pull several fees from one wallet.
    function test_pv1_consent_is_exactly_one_entry_fee() public {
        FakeTable a = new FakeTable(vault, ENTRY);

        vm.startPrank(victim);
        vm.expectRevert(PromptVault.BadAuthorization.selector);
        vault.authorizeTable(address(a), ENTRY * 3);
        vm.expectRevert(PromptVault.BadAuthorization.selector);
        vault.authorizeTable(address(a), ENTRY - 1);
        vault.authorizeTable(address(a), ENTRY); // the one legal grant
        vault.authorizeTable(address(a), 0); // and revoking is always legal
        vm.stopPrank();
    }

    /// Consent can only name a table whose escrow exists, so it can never be pre-granted to an
    /// address that later becomes something else.
    function test_pv1_consent_requires_an_open_escrow() public {
        vm.prank(victim);
        vm.expectRevert(PromptVault.UnknownTable.selector);
        vault.authorizeTable(makeAddr("notATable"), ENTRY);
    }

    // ------------------------------------------------- fraud reaches the table

    /// A proven F4 slash must reach the table so the held payout can be confiscated: the referee
    /// calls `onFraud()` exactly once and emits `FraudReported(table, true)` (D-13).
    function test_a_proven_fraud_calls_on_fraud_once() public {
        (ReceiptVerifier v, MockRefereeTable tbl, bytes32[] memory leaves, bytes memory body, bytes memory sig) =
            _postF4Receipt();
        vm.prank(makeAddr("prover"));
        v.slash(4, HAND, abi.encode(leaves, uint256(0), body, sig));

        assertEq(tbl.fraudCalls(), 1, "the table was told once");
        assertEq(v.bond(), 0, "the whole bond was forfeited");
    }

    /// ... and a table that cannot confiscate (unsettled, or already released) is reported, never
    /// allowed to revert the slash the prover paid for.
    function test_a_failed_on_fraud_does_not_block_the_slash() public {
        (ReceiptVerifier v, MockRefereeTable tbl, bytes32[] memory leaves, bytes memory body, bytes memory sig) =
            _postF4Receipt();
        tbl.setFailFraud(true);

        vm.expectEmit(true, false, false, true, address(v));
        emit ReceiptVerifier.FraudReported(address(tbl), false);
        vm.prank(makeAddr("prover"));
        v.slash(4, HAND, abi.encode(leaves, uint256(0), body, sig));

        assertTrue(v.slashed(), "the slash landed");
    }

    // ------------------------------------------------------------------ helpers

    function _sign(uint256 pk, bytes32 digest) internal pure returns (bytes memory) {
        (uint8 sigV, bytes32 r, bytes32 s) = vm.sign(pk, digest);
        return abi.encodePacked(r, s, sigV);
    }

    /// @dev One hand, one turn: the anchored move says bet/two-thirds, the signed body says
    ///      check/none, so class 4 is provable from the bundle and the root.
    function _postF4Receipt()
        internal
        returns (
            ReceiptVerifier v,
            MockRefereeTable tbl,
            bytes32[] memory leaves,
            bytes memory body,
            bytes memory sig
        )
    {
        tbl = new MockRefereeTable();
        v = new ReceiptVerifier(address(tbl), makeAddr("treasury"), vm.addr(TEE_PK), 0.06 ether, 7 days);
        address op = makeAddr("operator");
        vm.deal(op, 1 ether);
        vm.prank(op);
        v.depositBond{value: 1 ether}();

        body = bytes("MOVE|1|F\ncheck");
        bytes32 reqHash = sha256("req");
        bytes32 respHash = sha256(body);

        // The leaf is nine words now, `sigHash` last: the F4 evidence still needs a signature the
        // operator committed to, or the class is not about this record at all (A.2).
        sig = _sign(TEE_PK, _signedDigest(reqHash, respHash));
        bytes32 sigHash = keccak256(sig);

        leaves = new bytes32[](9);
        leaves[0] = reqHash;
        leaves[1] = respHash;
        leaves[2] = MODEL;
        leaves[3] = PARAMS;
        leaves[4] = bytes32(uint256(1));
        leaves[5] = bytes32(uint256(SEAT));
        leaves[6] = bytes32(uint256(3)); // bet
        leaves[7] = bytes32(uint256(2)); // two-thirds
        leaves[8] = sigHash;

        bytes32 leaf = keccak256(
            abi.encode(reqHash, respHash, MODEL, PARAMS, uint16(1), SEAT, uint8(3), uint8(2), sigHash)
        );
        tbl.setChain(HAND, keccak256(abi.encode(bytes32(0), leaf)));
    }

    /// @dev The 129-byte text 0G's enclave signs, under the EIP-191 personal-sign prefix.
    function _signedDigest(bytes32 reqHash, bytes32 respHash) internal pure returns (bytes32) {
        bytes memory text = abi.encodePacked(_hex(reqHash), ":", _hex(respHash));
        return keccak256(abi.encodePacked("\x19Ethereum Signed Message:\n129", text));
    }

    function _hex(bytes32 value) internal pure returns (bytes memory out) {
        bytes memory alphabet = "0123456789abcdef";
        out = new bytes(64);
        for (uint256 i = 0; i < 32; i++) {
            uint8 b = uint8(value[i]);
            out[i * 2] = alphabet[b >> 4];
            out[i * 2 + 1] = alphabet[b & 0x0f];
        }
    }
}
