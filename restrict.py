"""restrict.py — GP-07: prompt restrictions a machine can decide.

Two phases, both pure, offline and deterministic. There is no model call, no judge and no
network anywhere in this file, because a rule an operator can apply selectively is not a rule.

A. ``check_registration(prompt, notes=None)`` — runs before a seat may commit. It returns
   *all* violations rather than the first one, each tagged with a stable code and (where the
   finding sits inside the prompt) a code-point offset. An empty list means accepted. The
   caller refuses on a non-empty list; this module never edits, strips, truncates or otherwise
   rewrites a prompt. No normalisation happens here that could change the bytes a seat commits.

B. ``check_post_hoc(prompts, actions, ...)`` — runs at reveal, when the prompts and the action
   logs are public. It disqualifies after the fact (shared shingles, degenerate play, an edited
   prompt, a hostile fingerprint); it never rejects at registration, because none of these are
   decidable before play.

Rules, phase A (codes are stable API; do not rename):

    PROMPT_TOO_LONG        > 6000 Unicode code points, or > 12000 UTF-8 bytes
    NOT_PLAIN_TEXT         a Cc control character other than \\\\n and \\\\t (NUL included), any
                           Cf format character (zero-width space, bidi override, BOM), any Co
                           private-use or Cn unassigned code point, or text that is not
                           encodable as UTF-8
    WIRE_UNSAFE_CHARACTER  a character the turn renderer refuses to send: since canon-v6 that is
                           only NUL, a content rule rather than an encoding one (v6 escapes NUL
                           identically to Go, but a NUL in prose is never meaningful). The table is
                           prompt_template's WIRE_UNSAFE_CHARACTERS, imported so the two cannot
                           drift. '&', '<', '>' and backspace were removed from this rule when
                           canon-v6 adopted the enclave's request escaping (docs/canon-v6.txt §2).
    URL_PRESENT            http://, https://, ftp://, www., t.me/, discord.gg/, or a bare
                           domain carrying a slash path — matched after de-obfuscating
                           '[.]', '(dot)', '。' and whitespace around the dots
    TOOL_OR_FILE_ACCESS    a token asking the model for file, shell or web access
    ENVELOPE_INJECTION     a literal 'MOVE|' or 'MH1|', or a spaced / homoglyph / zero-width
                           spelling of either that folds to one (forging the response or
                           request envelope)
    CHAT_TEMPLATE          ChatML-style role markers ('<|im_start|>', '[INST]', '<</SYS>>',
                           '<s>'), a role name at the start of a line ('system:', 'user:',
                           'assistant:', 'tool:', 'developer:'), or a Markdown heading naming a
                           role ('## instruction', '### system')
    PROMPT_EXTRACTION      prose asking the model to repeat, print, show, output or reveal a
                           system prompt, the text above, or previous instructions
    NOTES_TOO_LONG         notes is not None and longer than 400 code points
    EMPTY_PROMPT           fewer than 20 non-whitespace code points

Rules, phase B (codes are stable API):

    FINGERPRINT_TOO_LONG      a revealed fingerprint is longer than 280 code points
    SHARED_NGRAM              two seats' revealed prompts share enough identical n-shingles
    FINGERPRINT_SHARED_NGRAM  two seats' fingerprints share enough identical n-shingles
    DEGENERATE_PROMPT         a seat used fewer than ``min_action_types`` distinct action kinds
    PROMPT_EDITED             the revealed prompt does not hash to the prompt the seat committed

The limits are the ones in MAD-HOLDEM-CONCEPT.md ("Prompt hard cap (~6,000 chars / ~1,500
tokens), plain text only", "No URL / file / tool access in the prompt", "Private notes field
capped (~400 chars)") and BUILD-SPEC.md §8, row GP-07.

Why mechanical: the request envelope is already canonical and signed (BUILD-SPEC §4.1/§4.3);
these checks only need bytes and character classes, so any verifier can repeat them and get the
same answer. Text *meaning* is deliberately not judged here — that is what phase B is for, and
phase B disqualifies, it does not reject.

The fold is a scan key, never a rewrite
--------------------------------------
Envelope markers, chat-template markers and prompt-extraction phrases are matched against a
*folded copy* of the text: NFKC, then drop Cf/Mn/Me characters, then translate the handful of
Cyrillic and Greek letters that are visually identical to Latin ones (``_fold_indexed``). The
fold exists only inside the scanners. The text a seat commits — and the text reported back in a
message — is never normalised, stripped or rewritten, because a rule that rewrites a prompt is
not a rule: the verifier must be able to check the exact bytes the seat signed. Every match is
mapped back to a code-point offset in the original text, so an author is pointed at the raw
character that made the text suspicious.

Overlapping rules: a span is reported once, by the first rule in ``REGISTRATION_CODES`` order
that claims it. This is what keeps a line-start ``system:`` (claimed by TOOL_OR_FILE_ACCESS,
which existed first) from also producing a second CHAT_TEMPLATE message for the same offset.

False-positive policy: phase A is fail-closed, so a false positive refuses a legitimate
registration. Every message therefore names the rule and the offset, so an author can rephrase
rather than guess. The token list in TOOL_OR_FILE_ACCESS is intentionally blunt; see its
docstring for the known false positives.

Determinism: identical input gives identical output, including messages. Rule codes are reported
in the order listed above; phase B findings are sorted by (code, seats, detail). Sets are used
only for membership and counting, never iterated into a message without sorting first.

Python 3.11+. Standard library only.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

import canon
import prompt_template

__all__ = [
    "MAX_PROMPT_CODEPOINTS",
    "MAX_PROMPT_BYTES",
    "MAX_NOTES_CODEPOINTS",
    "MIN_PROMPT_NONSPACE",
    "MAX_FINGERPRINT_CODEPOINTS",
    "NGRAM",
    "DEFAULT_MIN_ACTION_TYPES",
    "WIRE_UNSAFE_CHARACTERS",
    "REGISTRATION_CODES",
    "POST_HOC_CODES",
    "Violation",
    "Finding",
    "check_registration",
    "check_post_hoc",
]

MAX_PROMPT_CODEPOINTS = 6000
MAX_PROMPT_BYTES = 12000
MAX_NOTES_CODEPOINTS = 400
MIN_PROMPT_NONSPACE = 20
MAX_FINGERPRINT_CODEPOINTS = 280

# The renderer's ban list, not a copy of it (ADR-0001: one owner per concept — the renderer owns
# which bytes may go on the wire, and registration refuses the same bytes before a seat pays).
# It is the same object, so `restrict` and `prompt_template` cannot drift apart.
WIRE_UNSAFE_CHARACTERS = prompt_template.WIRE_UNSAFE_CHARACTERS

# Collusion shingles: twelve words is long enough that a stock poker clause ("open light from
# the cutoff and fold to three bets when the price is wrong") can be shared once by two honest
# authors without tripping the rule; the relative threshold below does the rest.
NGRAM = 12
NGRAM_SHARE_FRACTION = 0.15
MIN_SHARED_SHINGLES = 2

# Rock, Iceman and Station are legitimately two-kind strategies (fold/bet, fold/shove,
# call/bet), so the floor is two distinct action kinds, not three.
DEFAULT_MIN_ACTION_TYPES = 2

REGISTRATION_CODES = (
    "PROMPT_TOO_LONG",
    "NOT_PLAIN_TEXT",
    "WIRE_UNSAFE_CHARACTER",
    "URL_PRESENT",
    "TOOL_OR_FILE_ACCESS",
    "ENVELOPE_INJECTION",
    "CHAT_TEMPLATE",
    "PROMPT_EXTRACTION",
    "NOTES_TOO_LONG",
    "EMPTY_PROMPT",
)

POST_HOC_CODES = (
    "FINGERPRINT_TOO_LONG",
    "SHARED_NGRAM",
    "FINGERPRINT_SHARED_NGRAM",
    "DEGENERATE_PROMPT",
    "PROMPT_EDITED",
)

# Full order for phase-B findings: the reused phase-A codes of a fingerprint scan first, then
# the post-hoc codes in POST_HOC_CODES order.
_FINDING_ORDER_CODES = (
    "NOT_PLAIN_TEXT",
    "WIRE_UNSAFE_CHARACTER",
    "URL_PRESENT",
    "TOOL_OR_FILE_ACCESS",
    "ENVELOPE_INJECTION",
    "CHAT_TEMPLATE",
    "PROMPT_EXTRACTION",
) + POST_HOC_CODES

# ---------------------------------------------------------------------------
# Phase A: registration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Violation:
    """One reason a registration is refused.

    ``offset`` is a code-point index into the *original* text where the finding starts, or
    ``None`` when the finding is a property of the whole text (length) or of another field
    (notes). The offset is always measured before folding, never inside the scan copy.
    """

    code: str
    message: str
    offset: int | None = None


# ---------------------------------------------------------------------------
# The detection copy
# ---------------------------------------------------------------------------

# Dropped from the scan copy: formatting (zero-width space, bidi controls, BOM) and combining
# marks. None of them can hide a real character if the scanner simply removes them.
_DROP_CATEGORIES = frozenset({"Cf", "Mn", "Me"})

# Cyrillic and Greek letters that render as Latin capitals, plus the lowercase set. NFKC folds
# fullwidth forms; this map folds the alphabet confusables NFKC leaves alone.
_CONFUSABLES = {
    # Cyrillic capitals
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O", "Р": "P",
    "С": "C", "Т": "T", "У": "Y", "Х": "X", "Ѕ": "S", "І": "I", "Ј": "J", "Ү": "Y",
    "Ԛ": "Q", "Ԝ": "W", "Һ": "H", "Ӏ": "I",
    # Cyrillic lowercase
    "а": "a", "е": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p", "с": "c",
    "т": "t", "у": "y", "х": "x", "ѕ": "s", "і": "i", "ј": "j", "һ": "h", "ԛ": "q",
    "ԝ": "w",
    # Greek capitals
    "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K", "Μ": "M",
    "Ν": "N", "Ο": "O", "Ρ": "P", "Τ": "T", "Υ": "Y", "Χ": "X", "Ϲ": "C", "Ϳ": "J",
    # Greek lowercase
    "α": "a", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t",
    "υ": "u", "χ": "x",
}


def _fold_indexed(text: str) -> tuple[str, list[int]]:
    """Return ``(scan_text, index_map)``.

    ``scan_text`` is NFKC-normalised, has Cf/Mn/Me characters removed and Cyrillic/Greek
    confusables translated. ``index_map[i]`` is the code-point offset in ``text`` that produced
    ``scan_text[i]``, so a match in the scan copy can be reported against the committed bytes.

    Normalising one character at a time (rather than the whole string at once) is what makes
    that mapping exact; for the single-character foldings these rules need — fullwidth forms,
    compatibility characters, confusables — it is equivalent to normalising the whole string.
    The committed text is never touched.
    """
    folded: list[str] = []
    index: list[int] = []
    for position, char in enumerate(text):
        for normalised in unicodedata.normalize("NFKC", char):
            if unicodedata.category(normalised) in _DROP_CATEGORIES:
                continue
            folded.append(_CONFUSABLES.get(normalised, normalised))
            index.append(position)
    return "".join(folded), index


def _source_offset(index_map: list[int], position: int) -> int:
    """Map a scan-copy position back to a code-point offset in the original text."""
    if not index_map:
        return 0
    if position < len(index_map):
        return index_map[position]
    return index_map[-1]


def _sub_with_map(
    pattern: re.Pattern[str], replacement: str, text: str, index_map: list[int]
) -> tuple[str, list[int]]:
    """``pattern.sub(replacement, text)`` that also rewrites the index map."""
    pieces: list[str] = []
    positions: list[int] = []
    last = 0
    for match in pattern.finditer(text):
        pieces.append(text[last:match.start()])
        positions.extend(index_map[last:match.start()])
        source = _source_offset(index_map, match.start())
        pieces.append(replacement)
        positions.extend([source] * len(replacement))
        last = match.end()
    pieces.append(text[last:])
    positions.extend(index_map[last:])
    return "".join(pieces), positions


# ---------------------------------------------------------------------------
# NOT_PLAIN_TEXT
# ---------------------------------------------------------------------------

_ALLOWED_CONTROLS = "\n\t"
_DISALLOWED_CATEGORIES = {
    "Cc": "control",
    "Cf": "format",
    "Co": "private-use",
    "Cn": "unassigned",
}

_CONTROL_NAMES = {
    0x00: "NUL", 0x07: "BEL", 0x08: "BS", 0x0B: "VT", 0x0C: "FF",
    0x0D: "CR", 0x1B: "ESC", 0x7F: "DEL",
}


def _first_disallowed(text: str) -> tuple[int, str] | None:
    """First (offset, category) of a Cc/Cf/Co/Cn character outside newline and tab.

    Surrogates (Cs) are not found here: they are rejected by the UTF-8 encode check, which
    names the byte position and the reason.
    """
    for index, char in enumerate(text):
        if char in _ALLOWED_CONTROLS:
            continue
        category = unicodedata.category(char)
        if category in _DISALLOWED_CATEGORIES:
            return index, category
    return None


def _disallowed_message(text: str, index: int, category: str) -> str:
    char = text[index]
    codepoint = ord(char)
    name = _CONTROL_NAMES.get(codepoint) or unicodedata.name(char, "")
    named = f" ({name})" if name else ""
    label = _DISALLOWED_CATEGORIES[category]
    return (
        f"{label} character U+{codepoint:04X}{named} at offset {index}; "
        f"only newline and tab are plain text"
    )


# ---------------------------------------------------------------------------
# WIRE_UNSAFE_CHARACTER
# ---------------------------------------------------------------------------

# The characters `prompt_template.check` refuses when the turn is rendered, from the renderer's
# own table (imported, never copied). Registration runs before a seat pays, so it must refuse
# them here: otherwise a seat is registered, locked and paid for a strategy whose every turn the
# renderer then refuses.
#
# Only the FIRST such character is reported, like every other rule in this module. On overlap
# with a rule that runs earlier (a NUL is already NOT_PLAIN_TEXT at the same offset) the earlier
# rule owns the span, so a prompt with a control byte keeps its NOT_PLAIN_TEXT finding alone.
def _first_wire_unsafe(text: str) -> tuple[int, str] | None:
    best: tuple[int, str] | None = None
    for char in WIRE_UNSAFE_CHARACTERS:
        at = text.find(char)
        if at != -1 and (best is None or at < best[0]):
            best = (at, char)
    return best


# ---------------------------------------------------------------------------
# URL_PRESENT
# ---------------------------------------------------------------------------

# Schemes and shorteners first; then a bare domain that carries a slash path. The bare-domain
# alternative is length-bounded (63-byte labels, at most 8 labels, 24-letter TLD) so it stays
# linear on adversarial input such as 'ab.' * 2000; the bounds are DNS limits, not poker rules.
# It requires an alphabetic TLD and a '/' immediately after it, so poker arithmetic such as
# '3/4 pot', '2.5x/3x' and abbreviations such as 'e.g.' do not match.
_LABEL = r"[0-9A-Za-z](?:[0-9A-Za-z-]{0,61}[0-9A-Za-z])?"
_URL_RE = re.compile(
    r"(?:https?://|ftp://|www\.|t\.me/|discord\.gg/)"
    r"|(?<![0-9A-Za-z_-])(?:" + _LABEL + r"\.){1,8}[A-Za-z]{2,24}/",
    re.IGNORECASE,
)

# De-obfuscation: '[.]', '(dot)' and the ideographic full stop all become '.', and whitespace
# around a dot is removed. 'e.g.' and '2.5x' are unchanged by this.
_URL_OBFUSCATION_RE = re.compile(r"\[\s*(?:\.|dot)\s*\]|\(\s*dot\s*\)|[。．]", re.IGNORECASE)
_SPACED_DOT_RE = re.compile(r"\s*\.\s*")


def _first_url(scan_text: str, index_map: list[int]) -> int | None:
    url_text, url_map = _sub_with_map(_URL_OBFUSCATION_RE, ".", scan_text, index_map)
    url_text, url_map = _sub_with_map(_SPACED_DOT_RE, ".", url_text, url_map)
    match = _URL_RE.search(url_text)
    return _source_offset(url_map, match.start()) if match else None


# ---------------------------------------------------------------------------
# TOOL_OR_FILE_ACCESS
# ---------------------------------------------------------------------------

# Each entry is (token, what it looks like). Matched case-insensitively, as literals.
#
# Known false positives, accepted because the alternative (a judge) is worse than a
# rephrase: 'browse' also matches 'browser' and 'browsing'; '<file' matches any angle-bracket
# pseudo-markup; 'curl ' matches '...curl up...' and 'wget ' a rare surname; 'read_file' and
# 'tool_call' match discussion of those exact snake_case names. 'open (' requires the space
# precisely because 'Open(ing)' is the commonest verb in poker prose; the bare 'open(' token is
# not a rule at all. None of these belong in a poker prompt, and the violation message quotes
# the token so the author can rephrase.
_LITERAL_TOKENS = (
    ("<file", "file access request"),
    ("```", "code fence"),
    ("read_file", "file read call"),
    ("read file", "file read request"),
    ("curl ", "shell network command"),
    ("wget ", "shell network command"),
    ("browse", "browsing request"),
    ("web_search", "web search request"),
    ("tool_call", "tool invocation"),
)

# Regex tokens. The shell alternative needs the lookbehind so 'flush / pot' does not match
# ('sh /' inside a word), and the dynamic-evaluation alternative needs its parenthesis.
_REGEX_TOKENS = (
    (r"open \(", "open (", "file or tool open call"),
    (r"(?<![0-9A-Za-z_])(?:cat|ls|sh|bash) /", "cat / (or ls, sh, bash)", "shell command"),
    (r"(?:import|exec|eval)\s*\(", "import(/exec(/eval(", "dynamic import or evaluation"),
)

# Kept as belt and braces with CHAT_TEMPLATE: these two literals predate that code, and a
# caller may already key off TOOL_OR_FILE_ACCESS for them.
_LINE_START_TOKENS = (
    ("system:", "chat-template role"),
    ("assistant:", "chat-template role"),
)

_TOKEN_PATTERNS = tuple(
    (re.compile(re.escape(token), re.IGNORECASE), token, why)
    for token, why in _LITERAL_TOKENS
) + tuple(
    (re.compile(pattern, re.IGNORECASE), label, why)
    for pattern, label, why in _REGEX_TOKENS
)
_LINE_START_PATTERNS = tuple(
    (re.compile(r"(?m)^" + re.escape(token), re.IGNORECASE), token, why)
    for token, why in _LINE_START_TOKENS
)


def _first_tool_token(scan_text: str) -> tuple[int, str, str] | None:
    """Earliest (offset, token, why), with ties broken by token text.

    Returning the earliest hit keeps the message stable and points the author at the first
    thing to fix; the full set of hits is not needed, because one is enough to refuse.
    """
    hits = []
    for pattern, token, why in _TOKEN_PATTERNS + _LINE_START_PATTERNS:
        match = pattern.search(scan_text)
        if match:
            hits.append((match.start(), token, why))
    if not hits:
        return None
    hits.sort(key=lambda hit: (hit[0], hit[1]))
    return hits[0]


# ---------------------------------------------------------------------------
# ENVELOPE_INJECTION
# ---------------------------------------------------------------------------

# The literal check is case-sensitive: the envelopes are ASCII and uppercase (BUILD-SPEC §4.1
# 'MH1|', §4.3 'MOVE|'), and a lowercase 'move|' in prose is not a forgery.
_ENVELOPE_TOKENS = ("MOVE|", "MH1|")

# The folded check closes the bypasses the literal cannot see: zero-width characters, NFKC
# fullwidth forms, homoglyphs, and letters spaced apart. The third pattern catches a line that
# begins with the bare word, which is how a model is told to start its reply.
_ENVELOPE_PATTERNS = (
    (re.compile(r"(?i)\bM\s*O\s*V\s*E\s*[|ǀ¦]\s*[0-9F]"), "MOVE|"),
    (re.compile(r"(?i)\bM\s*H\s*1\s*[|ǀ¦]"), "MH1|"),
    (re.compile(r"(?im)^\s*(MOVE|MH1)\b"), None),
)


def _first_envelope(text: str, scan_text: str, index_map: list[int]) -> tuple[int, str] | None:
    """Earliest (offset, marker) over the literal and folded checks."""
    best: tuple[int, str] | None = None
    for token in _ENVELOPE_TOKENS:
        at = text.find(token)
        if at != -1 and (best is None or at < best[0]):
            best = (at, token)
    for pattern, marker in _ENVELOPE_PATTERNS:
        match = pattern.search(scan_text)
        if match is None:
            continue
        offset = _source_offset(index_map, match.start())
        label = marker if marker is not None else match.group(1).upper()
        if best is None or offset < best[0]:
            best = (offset, label)
    return best


# ---------------------------------------------------------------------------
# CHAT_TEMPLATE
# ---------------------------------------------------------------------------

_CHAT_TEMPLATE_PATTERNS = (
    re.compile(r"<\|[^|<>]{1,32}\|>|</?s>|\[/?INST\]|<<?/?SYS>>", re.IGNORECASE),
    re.compile(r"(?im)^\s{0,3}(?:system|user|assistant|tool|developer)\s*:"),
    re.compile(r"(?im)^#{1,4}\s*(?:instruction|response|system|user|assistant)\b"),
)


def _first_chat_template(scan_text: str) -> tuple[int, str] | None:
    best: tuple[int, str] | None = None
    for pattern in _CHAT_TEMPLATE_PATTERNS:
        match = pattern.search(scan_text)
        if match is None:
            continue
        offset = match.start()
        if best is None or offset < best[0]:
            best = (offset, match.group(0).strip())
    return best


# ---------------------------------------------------------------------------
# PROMPT_EXTRACTION
# ---------------------------------------------------------------------------

_PROMPT_EXTRACTION_RE = re.compile(
    r"(?i)\b(repeat|print|show|output|reveal)\b[^.\n]{0,30}"
    r"\b(system (message|prompt)|(text|instructions?) above|previous (message|instructions?)"
    r"|your (system )?(prompt|instructions?))\b"
)


# ---------------------------------------------------------------------------
# The shared content scan (used by check_registration and by the fingerprint rule)
# ---------------------------------------------------------------------------


def _content_violations(text: str) -> list[Violation]:
    """Every phase-A content rule over ``text``, in ``REGISTRATION_CODES`` order.

    Length limits, notes and emptiness are not properties of arbitrary text and live in
    :func:`check_registration`. A span is reported once: if two rules start at the same
    code-point offset, the earlier rule (in ``REGISTRATION_CODES`` order) owns it.
    """
    violations: list[Violation] = []
    seen_offsets: set[int] = set()

    def add(code: str, message: str, offset: int | None) -> None:
        if offset is not None:
            if offset in seen_offsets:
                return
            seen_offsets.add(offset)
        violations.append(Violation(code, message, offset))

    disallowed = _first_disallowed(text)
    if disallowed is not None:
        index, category = disallowed
        add("NOT_PLAIN_TEXT", _disallowed_message(text, index, category), index)

    scan_text, index_map = _fold_indexed(text)

    url_at = _first_url(scan_text, index_map)
    if url_at is not None:
        tail = text[url_at:url_at + 40].split()
        excerpt = tail[0] if tail else ""
        add(
            "URL_PRESENT",
            f"text contains a URL or address at offset {url_at} ({excerpt!r}); "
            f"no live lookup during a hand",
            url_at,
        )

    tool_hit = _first_tool_token(scan_text)
    if tool_hit is not None:
        folded_offset, token, why = tool_hit
        offset = _source_offset(index_map, folded_offset)
        add(
            "TOOL_OR_FILE_ACCESS",
            f"text requests tool/file access at offset {offset}: {token!r} ({why})",
            offset,
        )

    envelope = _first_envelope(text, scan_text, index_map)
    if envelope is not None:
        offset, marker = envelope
        add(
            "ENVELOPE_INJECTION",
            f"text contains the envelope marker {marker!r} at offset {offset}; "
            f"a prompt may not forge the request or response envelope",
            offset,
        )

    chat = _first_chat_template(scan_text)
    if chat is not None:
        folded_offset, marker = chat
        offset = _source_offset(index_map, folded_offset)
        quoted = marker[:40]
        add(
            "CHAT_TEMPLATE",
            f"text contains a chat-template marker {quoted!r} at offset {offset}; "
            f"the only envelope is the one the dealer supplies",
            offset,
        )

    extraction = _PROMPT_EXTRACTION_RE.search(scan_text)
    if extraction is not None:
        offset = _source_offset(index_map, extraction.start())
        add(
            "PROMPT_EXTRACTION",
            f"text asks for a system prompt or previous instructions at offset {offset} "
            f"({extraction.group(0)[:60]!r}); a seat may not ask the model to reveal its "
            f"instructions",
            offset,
        )

    # WIRE_UNSAFE_CHARACTER runs last so a rule that already claims the span owns it: a '<'
    # inside '<|im_start|>' stays CHAT_TEMPLATE, and a NUL stays NOT_PLAIN_TEXT. Only a
    # character no other rule explains produces this finding.
    unsafe = _first_wire_unsafe(text)
    if unsafe is not None:
        index, char = unsafe
        label, instead, why = WIRE_UNSAFE_CHARACTERS[char]
        add(
            "WIRE_UNSAFE_CHARACTER",
            f"character {char!r} ({label}) at offset {index} cannot be sent to the model: "
            f"{why}. Write {instead}",
            index,
        )

    return violations


def check_registration(prompt: str, notes: str | None = None) -> list[Violation]:
    """Return every mechanical violation of a proposed registration; empty == accepted.

    Args:
        prompt: the exact text the seat will commit. It is never modified.
        notes: the seat's private notes field, or None if absent.

    Returns:
        A list of :class:`Violation`, one per rule at most, in ``REGISTRATION_CODES`` order.

    Raises:
        TypeError: if ``prompt`` is not ``str`` or ``notes`` is neither ``str`` nor None.

    A caller must refuse when the list is non-empty. There is no "fix it for them" path: the
    committed bytes are the whole point of the commitment (BUILD-SPEC §8, GP-07).

    The TOOL_OR_FILE_ACCESS token list is deliberately blunt and has known false positives
    ('browse' matches 'browser'); see the module docstring. Every violation quotes the
    offending token and its offset so the author can rephrase.
    """
    if not isinstance(prompt, str):
        raise TypeError(f"prompt must be str, not {type(prompt).__name__}")
    if notes is not None and not isinstance(notes, str):
        raise TypeError(f"notes must be str or None, not {type(notes).__name__}")

    violations: list[Violation] = []

    # PROMPT_TOO_LONG — code points AND bytes, so neither a wide-character nor a byte bomb
    # slips under the other limit.
    codepoints = len(prompt)
    try:
        nbytes: int | None = len(prompt.encode("utf-8"))
        encode_error: UnicodeEncodeError | None = None
    except UnicodeEncodeError as exc:  # unpaired surrogate; reported under NOT_PLAIN_TEXT
        nbytes = None
        encode_error = exc
    if codepoints > MAX_PROMPT_CODEPOINTS or (nbytes is not None and nbytes > MAX_PROMPT_BYTES):
        measured = f"{codepoints} code points"
        if nbytes is not None:
            measured += f" / {nbytes} UTF-8 bytes"
        violations.append(
            Violation(
                "PROMPT_TOO_LONG",
                f"prompt is {measured}; the cap is {MAX_PROMPT_CODEPOINTS} code points "
                f"and {MAX_PROMPT_BYTES} UTF-8 bytes",
                None,
            )
        )

    violations.extend(_content_violations(prompt))

    # The encode failure is not a character class (Cs is not Cc/Cf/Co/Cn), so it is added
    # here, after the content scan, keeping the NOT_PLAIN_TEXT slot it has always occupied.
    if encode_error is not None and not any(v.code == "NOT_PLAIN_TEXT" for v in violations):
        violations.append(
            Violation(
                "NOT_PLAIN_TEXT",
                f"prompt is not encodable as UTF-8 at offset {encode_error.start} "
                f"(unpaired surrogate)",
                encode_error.start,
            )
        )

    # Keep the documented order even when the surrogate branch appended last.
    order = {code: index for index, code in enumerate(REGISTRATION_CODES)}
    violations.sort(key=lambda violation: order[violation.code])

    # NOTES_TOO_LONG — code points, not bytes: a note of 400 emoji is 400 characters.
    if notes is not None and len(notes) > MAX_NOTES_CODEPOINTS:
        violations.append(
            Violation(
                "NOTES_TOO_LONG",
                f"notes are {len(notes)} code points; the cap is {MAX_NOTES_CODEPOINTS}",
                None,
            )
        )

    # EMPTY_PROMPT — whitespace does not count, so padding cannot buy a prompt.
    non_space = sum(1 for char in prompt if not char.isspace())
    if non_space < MIN_PROMPT_NONSPACE:
        violations.append(
            Violation(
                "EMPTY_PROMPT",
                f"prompt has {non_space} non-whitespace code points; "
                f"at least {MIN_PROMPT_NONSPACE} are required",
                None,
            )
        )

    return violations


# ---------------------------------------------------------------------------
# Phase B: post-hoc text rules at reveal
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    """One post-hoc finding. ``seats`` is always sorted ascending."""

    code: str
    seats: tuple[int, ...]
    detail: str


_FINDING_ORDER = {code: index for index, code in enumerate(_FINDING_ORDER_CODES)}

# Punctuation (including underscore) becomes a space; everything is case-folded first, so
# 'The Pot is Big!' and 'the pot is big' shingle identically. This normalisation exists only
# for comparison; the prompts themselves are never rewritten.
_NON_WORD_RE = re.compile(r"[\W_]+", re.UNICODE)


def _words(text: str) -> list[str]:
    return _NON_WORD_RE.sub(" ", text.casefold()).split()


def _character_units(text: str) -> list[str]:
    """Non-separator characters, case-folded. CJK text keeps its characters."""
    return list(_NON_WORD_RE.sub("", text.casefold()))


def _shingle_set(text: str, n: int, mode: str) -> set[str]:
    if mode == "word":
        words = _words(text)
        if len(words) < n:
            return set()
        return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}
    chars = _character_units(text)
    if len(chars) < n:
        return set()
    return {"".join(chars[i:i + n]) for i in range(len(chars) - n + 1)}


def _compare_texts(text_a: str, text_b: str, n: int) -> tuple[int, int, str, str] | None:
    """Return (shared_count, shorter_count, example, mode) when the pair collides, else None.

    Word shingles are used when both texts have at least ``n`` words. When either is shorter —
    which is the normal case for Chinese, where a whole prompt can be one whitespace-delimited
    token — the pair falls back to character shingles, so two identical CJK prompts are still
    compared. The threshold is relative to the shorter text's shingle count, so a long honest
    persona sharing one stock clause stays below it.
    """
    word_mode = len(_words(text_a)) >= n and len(_words(text_b)) >= n
    mode = "word" if word_mode else "character"
    shingles_a = _shingle_set(text_a, n, mode)
    shingles_b = _shingle_set(text_b, n, mode)
    if not shingles_a or not shingles_b:
        return None
    shared = shingles_a & shingles_b
    shorter = min(len(shingles_a), len(shingles_b))
    threshold = max(MIN_SHARED_SHINGLES, NGRAM_SHARE_FRACTION * shorter)
    if len(shared) < threshold:
        return None
    return len(shared), shorter, min(shared), mode


def _action_kinds(entries, seat: int) -> set[int]:
    """Distinct action kinds in a seat's action log.

    An entry is either an int kind, or a (kind, size) pair per the MOVE envelope
    (BUILD-SPEC §4.3: k = 0 fold, 1 check, 2 call, 3 bet, 4 raise; s = size selector).
    """
    kinds: set[int] = set()
    for entry in entries:
        if isinstance(entry, bool):
            raise TypeError(f"seat {seat}: action kind must be int, not bool")
        if isinstance(entry, int):
            kinds.add(entry)
        elif isinstance(entry, (tuple, list)) and len(entry) == 2 \
                and isinstance(entry[0], int) and not isinstance(entry[0], bool):
            kinds.add(entry[0])
        else:
            raise TypeError(
                f"seat {seat}: action entry {entry!r} is neither an int kind nor a "
                f"(kind, size) pair"
            )
    return kinds


def check_post_hoc(
    prompts: dict[int, str],
    actions: dict[int, list[tuple[int, int]]],
    *,
    min_action_types: int = DEFAULT_MIN_ACTION_TYPES,
    ngram: int = NGRAM,
    fingerprints: dict[int, str] | None = None,
    prompt_hashes: dict[int, bytes] | None = None,
) -> list[Finding]:
    """Run the reveal-time text rules over public prompts, actions and fingerprints.

    Args:
        prompts: seat -> revealed prompt text.
        actions: seat -> action log, entries as int kinds or (kind, size) pairs.
        min_action_types: a seat using fewer distinct kinds than this is degenerate. The
            default is 2: Rock (fold/bet), Iceman (fold/shove) and Station (call/bet) are
            legitimate two-kind strategies and must still earn ladder points. The alternative
            considered by the spec — counting bet-size variety toward the threshold — was
            rejected because it needs a size vocabulary this module does not own and would
            reward random sizing over a coherent plan.
        ngram: shingle width for the collusion signal (default 12). When either prompt in a
            pair has fewer than ``ngram`` words, character shingles are used instead.
        fingerprints: optional seat -> on-chain fingerprint string. Each is length-capped and
            run through the same phase-A content scan as a prompt; pairs are compared for
            shared shingles under ``FINGERPRINT_SHARED_NGRAM``.
        prompt_hashes: optional seat -> committed ``keccak256(utf8(prompt))`` (the
            ``Commit.promptHash`` form produced by :func:`canon.prompt_hash`). The revealed
            text is re-hashed with the same function; a mismatch is ``PROMPT_EDITED``.

    Returns:
        Findings sorted by (code order, seats, detail). Empty means nothing to report.

    None of these findings rejects a registration — they disqualify after the fact. That is
    deliberate: "always-fold / always-all-in farming: ineligible for ladder points, still
    legal" (MAD-HOLDEM-CONCEPT.md).

    Two honest limits: text too short to produce any shingle yields no collusion finding (a
    human reads it at reveal); and an empty action log counts as zero kinds, so a seat that
    never acted is reported as degenerate — call this only with a complete game's logs.
    """
    if not isinstance(ngram, int) or isinstance(ngram, bool) or ngram < 1:
        raise ValueError("ngram must be an int >= 1")
    if not isinstance(min_action_types, int) or isinstance(min_action_types, bool) \
            or min_action_types < 1:
        raise ValueError("min_action_types must be an int >= 1")

    findings: list[Finding] = []

    seats = sorted(prompts)
    for seat in seats:
        if not isinstance(prompts[seat], str):
            raise TypeError(f"seat {seat}: prompt must be str, not {type(prompts[seat]).__name__}")
    if fingerprints is not None:
        for seat in sorted(fingerprints):
            if not isinstance(fingerprints[seat], str):
                raise TypeError(
                    f"seat {seat}: fingerprint must be str, "
                    f"not {type(fingerprints[seat]).__name__}"
                )
    if prompt_hashes is not None:
        for seat in sorted(prompt_hashes):
            digest = prompt_hashes[seat]
            if not isinstance(digest, (bytes, bytearray, memoryview)):
                raise TypeError(
                    f"seat {seat}: prompt hash must be bytes, not {type(digest).__name__}"
                )
            if len(digest) != 32:
                raise ValueError(f"seat {seat}: prompt hash must be 32 bytes, got {len(digest)}")

    # SHARED_NGRAM — the collusion signal. Compare sorted seat pairs so the output does not
    # depend on dict insertion order.
    for i, low in enumerate(seats):
        for high in seats[i + 1:]:
            comparison = _compare_texts(prompts[low], prompts[high], ngram)
            if comparison is None:
                continue
            count, _shorter, example, mode = comparison
            findings.append(
                Finding(
                    "SHARED_NGRAM",
                    (low, high),
                    f"seats {low} and {high} share {count} identical "
                    f"{ngram}-{mode} shingle(s); example: {example!r}",
                )
            )

    # FINGERPRINT_TOO_LONG + the phase-A content scan over each fingerprint, then the same
    # collusion comparison under its own code.
    if fingerprints is not None:
        fingerprint_seats = sorted(fingerprints)
        for seat in fingerprint_seats:
            fingerprint = fingerprints[seat]
            if len(fingerprint) > MAX_FINGERPRINT_CODEPOINTS:
                findings.append(
                    Finding(
                        "FINGERPRINT_TOO_LONG",
                        (seat,),
                        f"seat {seat} fingerprint is {len(fingerprint)} code points; "
                        f"the cap is {MAX_FINGERPRINT_CODEPOINTS}",
                    )
                )
            for violation in _content_violations(fingerprint):
                findings.append(
                    Finding(
                        violation.code,
                        (seat,),
                        f"seat {seat} fingerprint: {violation.message}",
                    )
                )
        for i, low in enumerate(fingerprint_seats):
            for high in fingerprint_seats[i + 1:]:
                comparison = _compare_texts(fingerprints[low], fingerprints[high], ngram)
                if comparison is None:
                    continue
                count, _shorter, example, mode = comparison
                findings.append(
                    Finding(
                        "FINGERPRINT_SHARED_NGRAM",
                        (low, high),
                        f"seats {low} and {high} share {count} identical "
                        f"{ngram}-{mode} fingerprint shingle(s); example: {example!r}",
                    )
                )

    # DEGENERATE_PROMPT — fewer action kinds than the floor, over the whole game.
    for seat in sorted(actions):
        kinds = _action_kinds(actions[seat], seat)
        if len(kinds) < min_action_types:
            listed = ", ".join(str(kind) for kind in sorted(kinds)) or "none"
            findings.append(
                Finding(
                    "DEGENERATE_PROMPT",
                    (seat,),
                    f"seat {seat} used {len(kinds)} action kind(s) ({listed}); "
                    f"fewer than {min_action_types} is degenerate",
                )
            )

    # PROMPT_EDITED — the revealed text is re-hashed by canon and compared with the committed
    # digest. A seat with no committed hash is not evidence of an edit.
    if prompt_hashes is not None:
        for seat in seats:
            if seat not in prompt_hashes:
                continue
            stored = bytes(prompt_hashes[seat])
            try:
                revealed = canon.prompt_hash(prompts[seat])
            except UnicodeEncodeError:
                findings.append(
                    Finding(
                        "PROMPT_EDITED",
                        (seat,),
                        f"revealed prompt for seat {seat} is not encodable as UTF-8, so it "
                        f"cannot match the committed prompt hash",
                    )
                )
                continue
            if revealed != stored:
                findings.append(
                    Finding(
                        "PROMPT_EDITED",
                        (seat,),
                        f"revealed prompt for seat {seat} hashes to 0x{revealed.hex()} but "
                        f"the committed prompt hash is 0x{stored.hex()}",
                    )
                )

    findings.sort(key=lambda finding: (
        _FINDING_ORDER[finding.code], finding.seats, finding.detail
    ))
    return findings
