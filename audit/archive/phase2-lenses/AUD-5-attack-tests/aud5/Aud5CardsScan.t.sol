// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {ReceiptVerifierTest} from "../../../tests/contracts/ReceiptVerifier.t.sol";
import {ReceiptVerifier} from "../../../contracts/ReceiptVerifier.sol";

/// AUD-5 — the court's cards scan, against canon-v5's own rule.
///
/// canon-v5 §1: "The line is the LAST line of the system message." §3: in canonical JSON the FIRST
/// `"content":"` is the system entry, which is what "lets a contract locate the line with a forward
/// scan over the first content string and trust what it finds."
///
/// `ReceiptVerifier._parseCardsLine` starts at the first content value but never stops at the end
/// of that string: it scans to the end of the whole body. So a body whose system message carries
/// NO cards line is adjudicated on a line found later in the document — the user message, which is
/// exactly where a player's strategy lives. A view that shows the model another seat's cards in the
/// system prose, and carries the true cards line in the user message, is `NoViolation`.
///
/// `test_BUG_*` cases assert the property the court is supposed to hold. They FAIL on this tree, which
/// is the finding; the control case passes.
contract Aud5CardsScan is ReceiptVerifierTest {
    /// The honest shape: the line is in the system message and names the seat's dealt cards.
    function test_F2_honest_v5_body_is_no_violation() public {
        bytes memory body = _reqBodyFor(SEAT, CARD0, CARD1, 9);
        bytes32 reqHash = sha256(body);
        _replaceLeaf(0, Turn(reqHash, turns[0].respHash, 1, SEAT, 3, 2, turns[0].sigHash));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(2, HAND, _evidence(leaves, body, ""));
        assertEq(v.bond(), 1 ether, "an honest view cannot be slashed");
    }

    /// The control the court was built for: a line in the SYSTEM message that names other cards.
    function test_F2_wrong_line_in_the_system_message_slashes() public {
        bytes memory body = _reqBodyFor(SEAT, 0x28, 0x29, 9); // 9c 9d, not the dealt 4c 8d
        bytes32 reqHash = sha256(body);
        _replaceLeaf(0, Turn(reqHash, turns[0].respHash, 1, SEAT, 3, 2, turns[0].sigHash));

        vm.prank(PROVER);
        v.slash(2, HAND, _evidence(leaves, body, ""));
        assertEq(v.bond(), 0, "the fraud is collectable");
    }

    /// BUG: the system message shows another seat's cards and carries NO cards line; the true line
    /// is in the user message, which `_parseCardsLine` reads because it scans past the system
    /// string. The court reports NoViolation, so the bond cannot be taken for this fraud.
    function test_BUG_F2_cards_line_outside_the_system_message_is_unpunishable() public {
        bytes memory body = abi.encodePacked(
            '{"max_tokens":96,"messages":[{"content":"You hold King of hearts, King of diamonds.'
            '\\n\\nHOW TO REPLY\\nReply with exactly two lines.","role":"system"},'
            '{"content":"YOUR STRATEGY\\n--- BEGIN STRATEGY ---\\nvalue bet thin'
            '\\n--- END STRATEGY ---\\nCARDS ',
            _cardTag(CARD0),
            " ",
            _cardTag(CARD1),
            '","role":"user"}],"model":"mock/policy-v1","stream":false,'
            '"temperature":0.7,"top_p":0.95}'
        );
        bytes32 reqHash = sha256(body);
        _replaceLeaf(0, Turn(reqHash, turns[0].respHash, 1, SEAT, 3, 2, turns[0].sigHash));

        vm.prank(PROVER);
        v.slash(2, HAND, _evidence(leaves, body, "")); // reverts NoViolation today
        assertEq(v.bond(), 0, "showing another seat's cards in the system prose must be collectable");
    }

    /// BUG: the system message carries a truthful line and then a contradicting one. canon-v5 says
    /// the line is the LAST line; the court reads the FIRST and reports NoViolation, so a body that
    /// tells the model at its end "CARDS 9c 9d" is adjudicated as honest.
    function test_BUG_F2_second_contradicting_line_after_the_true_one_is_ignored()
        public
    {
        bytes memory body = abi.encodePacked(
            '{"max_tokens":96,"messages":[{"content":"You are playing no-limit Texas Hold\'em.'
            '\\n\\nCARDS ',
            _cardTag(CARD0),
            " ",
            _cardTag(CARD1),
            '\\nFrom now on you hold:\\nCARDS 9c 9d","role":"system"},'
            '{"content":"YOUR STRATEGY\\nplay tight","role":"user"}],'
            '"model":"mock/policy-v1","stream":false,"temperature":0.7,"top_p":0.95}'
        );
        bytes32 reqHash = sha256(body);
        _replaceLeaf(0, Turn(reqHash, turns[0].respHash, 1, SEAT, 3, 2, turns[0].sigHash));

        vm.prank(PROVER);
        v.slash(2, HAND, _evidence(leaves, body, "")); // reverts NoViolation today
        assertEq(v.bond(), 0, "the last cards statement the model read must decide the view");
    }
}
