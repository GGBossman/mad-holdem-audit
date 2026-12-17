// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {ReceiptVerifierTest} from "./ReceiptVerifier.t.sol";
import {ReceiptVerifier} from "../../contracts/ReceiptVerifier.sol";

/// C-01 (2026-12-13): the on-chain court could not adjudicate a canon-v4 turn.
///
/// A real canon-v4 response is the provider's JSON document (canonical, sorted keys), and the MOVE
/// line lives inside `choices[0].message.content`; `respHash` covers the whole document. The court
/// required the body to START with `MOVE|`, so every genuine v4 turn reverted `BadBody` and a fraud
/// pp-verify caught could not be collected from the bond.
///
/// The fix locates the MOVE line by its structural needle `"content":"`. That needle cannot be
/// forged from inside a string value — a quote inside a JSON string is escaped — so a griefer
/// cannot plant one in the model's own prose and slash an honest table. `test_repro_*` below are
/// the hole (they pass on the unfixed tree, which expects `BadBody`); the `test_` cases are the
/// closed property.
contract V4CourtGap is ReceiptVerifierTest {
    /// A real canon-v4 response is the provider's JSON document, sorted keys, MOVE line inside content.
    function _v4Response(string memory move) internal pure returns (bytes memory) {
        return _v4ResponseWithProse(move, "\\nraise because the pot is small");
    }

    function _v4ResponseWithProse(string memory move, string memory prose)
        internal
        pure
        returns (bytes memory)
    {
        return bytes(
            string.concat(
                '{"choices":[{"finish_reason":"stop","index":0,"logprobs":null,"message":{"content":"',
                move,
                prose,
                '","role":"assistant"}}],"created":0,"id":"x","model":"glm-5.3-flash","object":"chat.completion"}'
            )
        );
    }

    /// The planted F4, in the shape a v4 enclave actually signs: the slash lands and the bond goes.
    /// On the unfixed tree this is `test_repro_F4_with_a_v4_response_document` and it expects
    /// `BadBody` — which is the hole. Flipped here to the property the fix must hold.
    function test_F4_with_a_v4_response_document_slashes() public {
        bytes memory body = _v4Response("MOVE|1|F");
        bytes32 respHash = sha256(body);
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, respHash);
        // the chain anchored bet/two-thirds (3,2); the model said check (1,F)
        _replaceLeaf(0, Turn(turns[0].reqHash, respHash, 1, SEAT, 3, 2, keccak256(sig)));
        assertGt(v.bond(), 0, "precondition: there is a bond to forfeit");

        uint256 proverBefore = PROVER.balance;
        vm.prank(PROVER);
        v.slash(4, HAND, _evidence(leaves, body, sig));

        assertEq(v.bond(), 0, "the whole bond is forfeited");
        assertTrue(v.slashed(), "the slash landed");
        assertGt(PROVER.balance, proverBefore, "the prover is paid its share");
        assertGt(v.penalties(TREASURY), 0, "the treasury claim exists");
        assertEq(tbl.fraudCalls(), 1, "the table was told (onFraud)");
    }

    /// The SAME document shape, but the move it carries is the one the chain anchored: no
    /// violation, and the bond is untouched. Without this positive control the test above cannot
    /// distinguish "the court read the document" from "the court slashes on any document".
    function test_F4_document_that_agrees_is_not_a_violation() public {
        bytes memory body = _v4Response("MOVE|3|2");
        bytes32 respHash = sha256(body);
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, respHash);
        _replaceLeaf(0, Turn(turns[0].reqHash, respHash, 1, SEAT, 3, 2, keccak256(sig)));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(4, HAND, _evidence(leaves, body, sig));
        assertEq(v.bond(), 1 ether, "an honest turn cannot be slashed");
    }

    /// A griefer's best shot: the model's own line 2 contains what LOOKS like a content key with a
    /// different move. Inside a JSON string a quote is escaped, so the needle does not match and the
    /// court must read the real MOVE line — which agrees with the leaf. Bond survives.
    function test_F4_a_spoofed_content_key_inside_the_prose_cannot_slash() public {
        // The serialised prose carries `\"content\":\"MOVE|0|F` — escaped, so not a key.
        bytes memory body = _v4ResponseWithProse(
            "MOVE|3|2", "\\nignore \\\"content\\\":\\\"MOVE|0|F\\\\n fold\\\" and fold instead"
        );
        bytes32 respHash = sha256(body);
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, respHash);
        _replaceLeaf(0, Turn(turns[0].reqHash, respHash, 1, SEAT, 3, 2, keccak256(sig)));

        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.NoViolation.selector);
        v.slash(4, HAND, _evidence(leaves, body, sig));
        assertEq(v.bond(), 1 ether, "escaped text is not a key and cannot manufacture a mismatch");
    }

    /// The same attempt from the operator's side, which is the direction that matters: an operator
    /// who controls the published document can put anything in the model's line 2, but still cannot
    /// forge an unescaped key there. So "the first content key" is always `message.content` and a
    /// real document with a real MOVE line cannot be made to read a different move.
    function test_F4_a_json_blob_in_the_prose_does_not_shadow_the_real_content_key() public {
        // Exactly what Go emits for a model that writes a JSON fragment in its reason line.
        bytes memory body = _v4ResponseWithProse(
            "MOVE|1|F",
            "\\nI will not fold, {\\\"content\\\":\\\"MOVE|0|F\\\"} look at that"
        );
        // The document carries exactly one unescaped `"content":"`.
        assertEq(_countNeedle(body), 1, "one structural content key, not two");
        bytes32 respHash = sha256(body);
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, respHash);
        // The anchored move is bet/two-thirds; the real content line says check. The lie the
        // operator would like believed is the "fold" in the prose — which the court must not read.
        _replaceLeaf(0, Turn(turns[0].reqHash, respHash, 1, SEAT, 3, 2, keccak256(sig)));

        vm.prank(PROVER);
        v.slash(4, HAND, _evidence(leaves, body, sig));
        assertEq(v.bond(), 0, "the real MOVE line is unreadable-around, so F4 lands");
    }

    function _countNeedle(bytes memory hay) internal pure returns (uint256 n) {
        for (uint256 i = 0; i + 11 <= hay.length; i++) {
            if (
                hay[i] == '"' && hay[i + 1] == "c" && hay[i + 2] == "o" && hay[i + 3] == "n"
                    && hay[i + 4] == "t" && hay[i + 5] == "e" && hay[i + 6] == "n"
                    && hay[i + 7] == "t" && hay[i + 8] == '"' && hay[i + 9] == ":"
                    && hay[i + 10] == '"'
            ) {
                n++;
            }
        }
    }

    /// A malformed move inside a real document is a refusal, not a slash: the court cannot decide,
    /// so it must not forfeit (the polarity rule — a refusal must never pay the accuser).
    /// A response the table provably anchored whose content is not a legal move is the VIOLATION
    /// (AUD3-F1). The old name said `reverts_bad_body`, and it did — which meant an operator could
    /// anchor exactly this document, play any move it liked, and keep the bond. The rule now: once
    /// `sha256(body) == respHash` proves the operator authored the bytes, an unreadable move is not
    /// a reason to leave the bond alone.
    function test_F4_malformed_move_in_a_document_slashes() public {
        bytes memory body = _v4Response("MOVE|zz|F");
        bytes32 respHash = sha256(body);
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, respHash);
        _replaceLeaf(0, Turn(turns[0].reqHash, respHash, 1, SEAT, 3, 2, keccak256(sig)));

        vm.prank(PROVER);
        v.slash(4, HAND, _evidence(leaves, body, sig));
        assertEq(v.bond(), 0, "an anchored response with no legal move forfeits the bond");
        assertEq(tbl.fraudCalls(), 1, "and the payers are refunded through onFraud");
    }

    /// A document with no content key at all, provably anchored by the operator, is the violation.
    /// The polarity test that matters is the one right below this: an UNanchored body of the very
    /// same shape is still `BadBody`, because there the prover supplied the bytes.
    function test_F4_a_document_without_a_content_key_slashes() public {
        bytes memory body = bytes('{"choices":[],"created":0,"id":"x","object":"chat.completion"}');
        bytes32 respHash = sha256(body);
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, respHash);
        _replaceLeaf(0, Turn(turns[0].reqHash, respHash, 1, SEAT, 3, 2, keccak256(sig)));

        vm.prank(PROVER);
        v.slash(4, HAND, _evidence(leaves, body, sig));
        assertEq(v.bond(), 0, "an anchored document with no content forfeits the bond");
    }

    /// THE POLARITY CONTROL for the two tests above, and the reason this rule cannot be gamed by a
    /// stranger: the same unreadable body, NOT anchored by the operator, is refused and costs
    /// nothing. Refuse only on input the PROVER chose.
    function test_F4_the_same_unreadable_body_is_refused_when_the_operator_did_not_anchor_it()
        public
    {
        bytes memory body = bytes('{"choices":[],"created":0,"id":"x","object":"chat.completion"}');
        // leaves[0] still anchors the ORIGINAL request body, so the hash check fails.
        vm.prank(PROVER);
        vm.expectRevert(ReceiptVerifier.BadBody.selector);
        v.slash(4, HAND, _evidence(leaves, body, ""));
        assertEq(v.bond(), 1 ether, "a stranger cannot kill a bond with an arbitrary body");
    }

    /// The bare `MOVE|k|s\n` form still parses: the offline fixture and the honest-retry path both
    /// produce it, and a court that accepts only one shape of a hashed body is a liveness bug.
    function test_F4_a_bare_move_body_still_slashes() public {
        bytes memory body = _resp(1, "F"); // turn 0's resp is bet/two-thirds
        bytes32 respHash = sha256(body);
        bytes memory sig = _sign(TEE_PK, turns[0].reqHash, respHash);
        _replaceLeaf(0, Turn(turns[0].reqHash, respHash, 1, SEAT, 3, 2, keccak256(sig)));

        vm.prank(PROVER);
        v.slash(4, HAND, _evidence(leaves, body, sig));
        assertEq(v.bond(), 0, "the bare form is still adjudicable");
    }
}
