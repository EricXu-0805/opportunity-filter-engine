"""Positive public-data projection helpers shared by API response routes."""

from __future__ import annotations

import html
import re
import unicodedata
from html.parser import HTMLParser
from typing import TypeVar
from urllib.parse import unquote, urlsplit

# Module import: opportunity_detail imports this module back.
from backend.lib import opportunity_detail
from src.evidence import (
    configured_note_window_passed,
    configured_value_unstated,
    faculty_safe_eligibility,
    faculty_verification_scope,
    is_inferred,
    is_read_off_the_page,
    page_states_applications_open,
    record_kind,
    target_truth,
)
from src.faculty_page_link import ROSTER_LINKS_MARKER, faculty_page
from src.lab_context import lab_context_for
from src.normalizers import bu_stars, host_program_terms
from src.program_windows import (
    BERKELEY_2027_IDS,
    DSI_IDS,
    DSI_WINDOW,
    SURF_DISCOVERY_ID,
    public_opening,
    read_before_opening,
    reviewed_program_cutoff,
    reviewed_window,
)
from src.research_context import research_context_for

_EMAIL_IN_TEXT_RE = re.compile(
    r"(?<![\w.+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\."
    r"(?:[A-Z]{2,63}|XN--[A-Z0-9-]{2,59})(?![\w-])",
    flags=re.IGNORECASE,
)
_UNICODE_EMAIL_IN_TEXT_RE = re.compile(
    r"(?<![\w.+-])[\w.!#$%&'*+/=?^`{|}~-]+@"
    r"(?:[^\W_](?:[^\W_]|-){0,62}\.)+"
    r"[^\W_](?:[^\W_]|-){1,62}(?![\w-])",
    flags=re.UNICODE,
)
_EMAIL_ADDRESS_LITERAL_RE = re.compile(
    r"(?<![\w.+-])[A-Z0-9._%+-]+@"
    r"\[(?:IPV6:)?[0-9A-F:.]{2,128}\](?![\w-])",
    flags=re.IGNORECASE,
)
_CONTACT_AT_DELIMITER_RE = re.compile(
    r"(?<=\w)(?:\s*@\s*|\s*(?:\[|\(|\{)\s*at\s*(?:\]|\)|\})\s*|"
    r"\s*/\s*at\s*/\s*|\s*艾特\s*)(?=\w)",
    flags=re.IGNORECASE,
)
_CONTACT_DOT_DELIMITER_RE = re.compile(
    r"(?<=\w)(?:\s*(?:\[|\(|\{)\s*(?:dot|\.)\s*(?:\]|\)|\})\s*|"
    r"\s*/\s*(?:dot|\.)\s*/\s*|\s*(?:点|。)\s*)(?=\w)",
    flags=re.IGNORECASE,
)
# An ``at`` or ``dot`` wrapped in angle brackets is a delimiter like the
# wrappings above ("jane <dot> 12 <at> osu <dot> edu" on an Ohio State
# directory). The HTML parser drops ``<at>``/``<dot>`` as unknown tags, so the
# text is also checked with them read as ``[at]``/``[dot]``.
_CONTACT_ANGLE_DELIMITER_RE = re.compile(r"<\s*(at|dot)\s*>", flags=re.IGNORECASE)
# Hyphens wrap ``at`` and ``dot`` only as a whole address, an ``-at-`` followed
# by a host with a ``-dot-`` ("jane-at-usc-dot-edu" on a USC profile), and
# only in free text: a link or path ("https://x.edu/look-at-the-dot-plot", a
# word with a ``/``) is read as it stands, and so is a value that is one word
# with ``://``, the shape of every URL field.
_CONTACT_HYPHEN_ADDRESS_RE = re.compile(
    r"(?<=\w)-at-(?=[A-Z0-9-]{0,63}?-dot-\w)[A-Z0-9-]+",
    flags=re.IGNORECASE,
)
_CONTACT_HYPHEN_DOT_RE = re.compile(r"-dot-(?=\w)", flags=re.IGNORECASE)
_CONTACT_HYPHEN_WORD_RE = re.compile(r"[^\s<>\"']+")
_ONE_WORD_RE = re.compile(r"\S+")
_PLAIN_WORD_DOT_EMAIL_RE = re.compile(
    r"(?<![\w.+-])(?P<local>[A-Z0-9._%+-]+)\s+at\s+"
    r"(?P<first_domain>[A-Z0-9-]+)\s+dot\s+"
    r"(?:[A-Z0-9-]+\s+dot\s+)*"
    r"(?P<tld>(?:[A-Z]{2,63}|XN--[A-Z0-9-]{2,59}))(?![\w-])",
    flags=re.IGNORECASE,
)
_PLAIN_WORD_POINT_EMAIL_RE = re.compile(
    r"(?<![\w.+-])(?P<local>[A-Z0-9._%+-]+)\s+at\s+"
    r"(?P<first_domain>[A-Z0-9-]+)\s+point\s+"
    r"(?:[A-Z0-9-]+\s+point\s+)*"
    r"(?P<tld>(?:[A-Z]{2,63}|XN--[A-Z0-9-]{2,59}))(?![\w-])",
    flags=re.IGNORECASE,
)
_AT_SIGN_WORD_DOT_EMAIL_RE = re.compile(
    r"(?<![\w.+-])[A-Z0-9._%+-]+\s*@\s*"
    r"(?:[A-Z0-9-]+\s+(?:dot|point)\s+)+"
    r"(?P<tld>(?:[A-Z]{2,63}|XN--[A-Z0-9-]{2,59}))(?![\w-])",
    flags=re.IGNORECASE,
)
_AT_SIGN_SPACED_DOT_EMAIL_RE = re.compile(
    r"(?<![\w.+-])[A-Z0-9._%+-]+\s*@\s*"
    r"(?:[A-Z0-9-]+\s+\.\s+)+"
    r"(?P<tld>(?:[A-Z]{2,63}|XN--[A-Z0-9-]{2,59}))(?![\w-])",
    flags=re.IGNORECASE,
)
_PLAIN_AT_STRONG_DOT_EMAIL_RE = re.compile(
    r"(?<![\w.+-])[A-Z0-9._%+-]+\s+at\s+"
    r"(?:[A-Z0-9-]+\s*(?:"
    r"(?:\[|\(|\{)\s*(?:dot|\.)\s*(?:\]|\)|\})|"
    r"/\s*(?:dot|\.)\s*/|点|。"
    r")\s*)+"
    r"(?P<tld>(?:[A-Z]{2,63}|XN--[A-Z0-9-]{2,59}))(?![\w-])",
    flags=re.IGNORECASE,
)
_PLAIN_AT_SPACED_DOT_EMAIL_RE = re.compile(
    r"(?<![\w.+-])(?P<local>[A-Z0-9._%+-]+)\s+at\s+"
    r"(?:[A-Z0-9-]+\s+\.\s+)+"
    r"(?P<tld>(?:[A-Z]{2,63}|XN--[A-Z0-9-]{2,59}))(?![\w-])",
    flags=re.IGNORECASE,
)
_PLAIN_AT_LITERAL_DOT_EMAIL_RE = re.compile(
    r"(?<![\w.+-])(?P<local>[A-Z0-9._%+-]+)\s+at\s+"
    r"(?:[A-Z0-9-]+\.)+"
    r"(?P<tld>(?:[A-Z]{2,63}|XN--[A-Z0-9-]{2,59}))(?![\w-])",
    flags=re.IGNORECASE,
)
_PLAIN_AT_SENTENCE_WORDS = frozenset({
    "apply", "browse", "check", "contact", "data", "find", "go", "learn",
    "look", "meet", "read", "research", "search", "see", "student", "study",
    "visit", "work",
})
_PLAIN_DOMAIN_ARTICLES = frozenset({
    "a",
    "an",
    "any",
    "some",
    "that",
    "the",
    "this",
})
_CONTACT_CUE_RE = re.compile(r"\b(?:contact|email|e-mail|reach|write)\s+$", re.IGNORECASE)
_NESTED_CONTACT_ESCAPE_RE = re.compile(
    r"%(?:25|40|2e|5b|5d|28|29|7b|7d|2f)",
    flags=re.IGNORECASE,
)
_PERCENT_U_ESCAPE_RE = re.compile(r"%u([0-9A-F]{4})", flags=re.IGNORECASE)
# Every supported hidden-address form must carry an at-sign, an encoded
# delimiter, a standalone ``at`` token, the Chinese delimiter, or a format
# control that can hide that token. Strings without any such marker cannot
# become an email under the bounded decoder, so they are a safe O(1 regex)
# negative path for matcher-wide corpus scans.
_RAW_CONTACT_MARKER_RE = re.compile(
    r"@|%|&|<|艾特|[＠﹫]|(?:ａ|Ａ)(?:ｔ|Ｔ)|"
    r"[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]",
    flags=re.IGNORECASE,
)
_RAW_PLAIN_AT_RE = re.compile(r"\bat\b", flags=re.IGNORECASE)
_RAW_PLAIN_DOT_RE = re.compile(
    r"\b(?:dot|point)\b|"
    r"\.(?:[A-Z]{2,63}|XN--[A-Z0-9-]{2,59})(?![\w-])|"
    r"\s\.\s|\+\.\+|[。．﹒․]",
    flags=re.IGNORECASE,
)
_MAX_CONTACT_SCAN_CHARS = 20_000
_MAX_CONTACT_DECODE_ROUNDS = 24
_T = TypeVar("_T")
_PUBLIC_URL_FIELDS = frozenset({
    "application_url",
    "contact_source_url",
    "href",
    "link",
    "official_url",
    "source_url",
    "url",
})

class _DetectionHTMLTextParser(HTMLParser):
    """Extract browser-visible text without trusting markup-shaped regexes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _html_display_text(value: str) -> str | None:
    """Return parsed display text, or ``None`` if detection cannot be trusted."""

    parser = _DetectionHTMLTextParser()
    try:
        parser.feed(value)
        parser.close()
    except Exception:
        # Public projection is a safety boundary. A future parser exception
        # must redact the field rather than return uninspected markup.
        return None
    # HTMLParser treats the browser-tolerated ``--!>`` comment closer as data
    # rather than ``handle_comment``. Drop that exact comment-shaped fragment
    # too, otherwise ``jane<!-- guard --!>@example.edu`` stays split in the
    # detection view and can escape public redaction.
    return re.sub(r"<!--.*?--!?>", "", "".join(parser.parts), flags=re.DOTALL)


def _format_control_views(text: str) -> tuple[str, str]:
    """``text`` with each format control (Cf) as a space, and with it removed.

    No ASCII character is a format control, so an ASCII string is both of
    its views as it stands; only other strings pay for the per-character
    scan.
    """
    if text.isascii():
        return text, text
    return (
        "".join(
            " " if unicodedata.category(character) == "Cf" else character
            for character in text
        ),
        "".join(
            character
            for character in text
            if unicodedata.category(character) != "Cf"
        ),
    )


def _decoded_contact_text(value: str) -> tuple[str, bool]:
    """Return ``value`` decoded only to detect hidden emails, and whether the
    bounded decoding reached a fixed point.

    The original display value is never percent-decoded. This separate text
    closes common scraper evasions (HTML entities, repeated percent encoding
    and full-width forms) without rewriting ordinary public text that does not
    contain a contact.
    """

    text = value
    text = unicodedata.normalize("NFKC", text)
    reached_fixed_point = False
    for _ in range(_MAX_CONTACT_DECODE_ROUNDS):
        legacy_decoded = _PERCENT_U_ESCAPE_RE.sub(
            lambda match: chr(int(match.group(1), 16)),
            text,
        )
        percent_decoded = unquote(legacy_decoded)
        entity_decoded = html.unescape(percent_decoded)
        decoded = unicodedata.normalize("NFKC", entity_decoded)
        if decoded == text:
            reached_fixed_point = True
            break
        text = decoded
    return text, reached_fixed_point


def _contact_detection_view(
    text: str,
    reached_fixed_point: bool,
) -> tuple[str, str, str, str, str, str, bool]:
    """Return the views of decoded ``text`` used only to detect hidden emails.

    They close markup splits, zero-width controls and ``at``/``dot``
    delimiters on top of the decoding of ``_decoded_contact_text``.
    """

    # Some directory pages split an address across presentational tags or
    # comments (``jane<span>@</span>example<span>.</span>edu``). Keep both
    # views: the markup-bearing form catches addresses inside tag attributes,
    # while the display-text form joins characters separated only by markup.
    markup_text = text
    markup_parse_failed = False
    if "<" in text:
        parsed_text = _html_display_text(text)
        if parsed_text is None:
            markup_parse_failed = True
        else:
            text = parsed_text
    markup_format_separator_text, markup_text = _format_control_views(markup_text)
    format_separator_text, text = _format_control_views(text)
    explicit_marker_view = text
    text = _CONTACT_AT_DELIMITER_RE.sub("@", text)
    text = _CONTACT_DOT_DELIMITER_RE.sub(".", text)
    format_separator_marker_view = format_separator_text
    format_separator_text = _CONTACT_AT_DELIMITER_RE.sub(
        "@",
        format_separator_text,
    )
    format_separator_text = _CONTACT_DOT_DELIMITER_RE.sub(
        ".",
        format_separator_text,
    )
    unresolved_nested_escape = (
        markup_parse_failed
        or (
            not reached_fixed_point
            and (
                bool(_NESTED_CONTACT_ESCAPE_RE.search(text))
                or "&amp;" in text.casefold()
            )
        )
    )
    return (
        text,
        explicit_marker_view,
        format_separator_text,
        format_separator_marker_view,
        markup_text,
        markup_format_separator_text,
        unresolved_nested_escape,
    )


def contains_embedded_email(value: object) -> bool:
    """Whether a string contains a plain, encoded, or obfuscated email."""

    if not isinstance(value, str):
        return False
    # Never return an unscanned oversized field unchanged. Public projections
    # fail closed here; upstream renderers already impose much smaller limits.
    if len(value) > _MAX_CONTACT_SCAN_CHARS:
        return True
    # The committed corpus contains many long descriptions with an ordinary
    # visible address. Match analysis calls this boundary for every candidate;
    # decoding/NFKC-normalizing those already-obvious strings made a broad
    # profile spend tens of seconds before ranking. Preserve the full evasive
    # decoder for encoded/obfuscated forms, but let the exact same raw regular
    # expressions short-circuit the overwhelmingly common case.
    if (
        _EMAIL_IN_TEXT_RE.search(value)
        or _UNICODE_EMAIL_IN_TEXT_RE.search(value)
        or _EMAIL_ADDRESS_LITERAL_RE.search(value)
    ):
        return True
    if (
        _RAW_CONTACT_MARKER_RE.search(value) is None
        and not (
            _RAW_PLAIN_AT_RE.search(value)
            and _RAW_PLAIN_DOT_RE.search(value)
        )
    ):
        return False
    decoded_text, reached_fixed_point = _decoded_contact_text(value)
    # Check the text as the HTML parser reads it, where dropping a stray
    # ``<at>`` tag joins "jane<at>@example.edu", and also with ``<at>`` and
    # ``<dot>`` read as delimiters, and with a hyphen-written address in free
    # text read as one. Each extra reading only adds to the first.
    angle_text = _CONTACT_ANGLE_DELIMITER_RE.sub(r"[\1]", decoded_text)
    hyphen_text = (
        decoded_text
        if "://" in value and _ONE_WORD_RE.fullmatch(value)
        else _free_text_hyphen_addresses(decoded_text)
    )
    return (
        _decoded_text_has_contact(decoded_text, reached_fixed_point)
        or (
            angle_text != decoded_text
            and _decoded_text_has_contact(angle_text, reached_fixed_point)
        )
        or (
            hyphen_text != decoded_text
            and _decoded_text_has_contact(hyphen_text, reached_fixed_point)
        )
    )


def _free_text_hyphen_addresses(text: str) -> str:
    """``text`` with "jane-at-usc-dot-edu" read as "jane@usc.edu" in every
    word that is not a link or path."""

    if _CONTACT_HYPHEN_ADDRESS_RE.search(text) is None:
        return text

    def read_word(word: re.Match[str]) -> str:
        if "/" in word.group():
            return word.group()
        return _CONTACT_HYPHEN_ADDRESS_RE.sub(
            lambda match: "@" + _CONTACT_HYPHEN_DOT_RE.sub(".", match.group()[4:]),
            word.group(),
        )

    return _CONTACT_HYPHEN_WORD_RE.sub(read_word, text)


def _decoded_text_has_contact(text: str, reached_fixed_point: bool) -> bool:
    (
        detection_view,
        explicit_marker_view,
        format_separator_view,
        format_separator_marker_view,
        markup_view,
        markup_format_separator_view,
        unresolved_nested_escape,
    ) = (
        _contact_detection_view(text, reached_fixed_point)
    )
    if unresolved_nested_escape:
        return True

    def plain_match_is_contact(
        match: re.Match[str],
        view: str,
    ) -> bool:
        local = match.group("local").casefold()
        first_domain = (match.groupdict().get("first_domain") or "").casefold()
        prefix = view[max(0, match.start() - 32):match.start()]
        contact_cue = bool(_CONTACT_CUE_RE.search(prefix))
        return bool(
            contact_cue
            or (
                local not in _PLAIN_AT_SENTENCE_WORDS
                and first_domain not in _PLAIN_DOMAIN_ARTICLES
            )
        )

    def view_has_contact(view: str, marker_view: str) -> bool:
        if (
            _EMAIL_IN_TEXT_RE.search(view)
            or _UNICODE_EMAIL_IN_TEXT_RE.search(view)
            or _EMAIL_ADDRESS_LITERAL_RE.search(view)
        ):
            return True
        if any(
            plain_match_is_contact(match, view)
            for match in _PLAIN_WORD_DOT_EMAIL_RE.finditer(view)
        ):
            return True
        # The first-domain article guard above excludes natural phrases such as
        # ``at the Point Reyes``; every other syntactically valid suffix must
        # fail closed instead of depending on an inevitably incomplete TLD list.
        if any(
            plain_match_is_contact(match, view)
            for match in _PLAIN_WORD_POINT_EMAIL_RE.finditer(view)
        ):
            return True
        if any(
            plain_match_is_contact(match, view)
            for match in _PLAIN_AT_LITERAL_DOT_EMAIL_RE.finditer(view)
        ):
            return True
        if any(
            plain_match_is_contact(match, view)
            for match in _PLAIN_AT_SPACED_DOT_EMAIL_RE.finditer(view)
        ):
            return True
        strong_or_mixed_matches = (
            *_AT_SIGN_WORD_DOT_EMAIL_RE.finditer(view),
            *_AT_SIGN_SPACED_DOT_EMAIL_RE.finditer(view),
            *_PLAIN_AT_STRONG_DOT_EMAIL_RE.finditer(marker_view),
        )
        return bool(strong_or_mixed_matches)

    # In query/form data, '+' may represent a space. Build a secondary bounded
    # detection-only view instead of using unquote_plus globally, which would
    # corrupt legitimate plus-address local parts in the display value.
    form_marker_view = explicit_marker_view.replace("+", " ")
    form_detection_view = _CONTACT_AT_DELIMITER_RE.sub("@", form_marker_view)
    form_detection_view = _CONTACT_DOT_DELIMITER_RE.sub(".", form_detection_view)
    # Most text has no format control, markup or plus sign, and then several
    # of these views are the same strings. view_has_contact is pure, so a
    # pair already answered "no" is not asked again.
    asked: set[tuple[str, str]] = set()
    for view, marker_view in (
        (detection_view, explicit_marker_view),
        (format_separator_view, format_separator_marker_view),
        (markup_view, markup_view),
        (markup_format_separator_view, markup_format_separator_view),
        (form_detection_view, form_marker_view),
    ):
        if (view, marker_view) in asked:
            continue
        if view_has_contact(view, marker_view):
            return True
        asked.add((view, marker_view))
    return False


def safe_public_http_url(value: object) -> str | None:
    """Return an absolute browser-safe public URL or ``None``.

    Opportunity links originate in scraped and imported records.  React does
    not neutralize a ``javascript:`` href, so the API projection must enforce
    the scheme boundary before any record reaches a browser.  Query strings and
    fragments are retained because some application portals require them;
    embedded credentials and malformed/whitespace-bearing URLs fail closed.
    """

    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or raw != value or any(character.isspace() for character in raw):
        return None
    try:
        parsed = urlsplit(raw)
        scheme = parsed.scheme.casefold()
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        return None
    if (
        scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or contains_embedded_email(raw)
    ):
        return None
    return raw

# Deliberately NOT rejected here: a nested absolute URL inside the path or
# query. `https://urldefense.com/v3/__https://profiles.ucsd.edu/...` is one
# real corpus record's only link — a single absolute URL to urldefense.com
# whose path happens to contain another. A rule that refused a second bare
# `http(s)://` would delete it, along with every other mail-gateway rewrite
# and every `?next=` return address. `urlsplit` already decides the one thing
# that matters: which host a click reaches. Two destinations in one field is a
# data-integrity concern, not a link-safety one, and it has no expression here
# that does not also destroy legitimate links.


def _is_public_url_field(key: object) -> bool:
    return bool(
        isinstance(key, str)
        and (
            key.casefold() in _PUBLIC_URL_FIELDS
            or key.casefold().endswith("_url")
        )
    )


def sanitize_public_urls(value: _T) -> _T:
    """Recursively enforce the public http(s)-only link contract."""

    if isinstance(value, list):
        return [sanitize_public_urls(item) for item in value]  # type: ignore[return-value]
    if isinstance(value, tuple):
        return tuple(sanitize_public_urls(item) for item in value)  # type: ignore[return-value]
    if isinstance(value, dict):
        projected = {}
        for key, item in value.items():
            if _is_public_url_field(key):
                safe_url = safe_public_http_url(item)
                if safe_url is not None:
                    projected[key] = safe_url
                continue
            projected[key] = sanitize_public_urls(item)
        return projected  # type: ignore[return-value]
    return value


def redact_embedded_emails(value: _T) -> _T:
    """Recursively remove email addresses hidden inside otherwise-public text.

    Dropping ``contact_email`` fields is insufficient when collectors copy the
    same address into a description, application note, keyword, or URL. The
    internal corpus remains untouched; only the response projection is copied.
    """

    if isinstance(value, str):
        # Span positions in the detection view do not map safely back to the
        # original after decoding and Unicode normalization. Fail closed for
        # the complete field instead of risking a partial contact leak.
        return (  # type: ignore[return-value]
            "[email redacted]" if contains_embedded_email(value) else value
        )
    if isinstance(value, list):
        return [redact_embedded_emails(item) for item in value]  # type: ignore[return-value]
    if isinstance(value, tuple):
        return tuple(redact_embedded_emails(item) for item in value)  # type: ignore[return-value]
    if isinstance(value, dict):
        return {
            key: redact_embedded_emails(item)
            for key, item in value.items()
            if not (isinstance(key, str) and contains_embedded_email(key))
        }  # type: ignore[return-value]
    return value


def safe_public_text(value: object) -> str:
    """One corpus text field, cleared for a message we send under our name.

    ``redact_embedded_emails`` already owns what counts as a hidden address —
    encoded, delimiter-obfuscated and split-across-markup shapes included.
    This adds only the coercion a renderer needs, so a title, source or
    organization read straight off a record cannot mail an address the API
    projection would have stripped from that same field. A recognised address
    becomes the shared placeholder rather than an empty string: the row still
    has to appear, and a blank line reads as a record with no title.
    """

    return redact_embedded_emails(str(value or ""))


# Exactly one claim, anchored to the very end of the string: a terminal
# parenthetical saying an application round is OPEN.
#
# Scoped to what this incident actually proved false. "(applications closed)"
# is not a false opening claim — it is the record agreeing with the truth
# envelope, and erasing it would delete a true statement. A standalone
# "(now open)" says nothing about applications. Neither belongs here.
#
# Anchored, so `CS DRP — Directed Reading Program (Computer Science, Winter
# Break) (applications open)` loses the last parenthetical and keeps the
# first. Ordinary parentheses and titles like "Open House" never match at all.
_TERMINAL_LIFECYCLE_SUFFIX_RE = re.compile(
    r"\s*\(\s*applications?\s+open\s*\)\s*$",
    flags=re.IGNORECASE,
)


def neutralize_lifecycle_title(title: object, canonical_record: dict) -> str:
    """Drop a title's "(applications open)" unless the record IS an open listing.

    A title is the one string that reaches a reader with no envelope attached —
    an inbox subject line, a card heading, a link preview. Two real corpus rows
    (`b27723bb1ca91202`, `a22e863a3bd7ce87`) carry no `source_type`, so the
    truth contract answers `record_kind_unverified`, and the very same payload
    then said "applications open" in its title. Both statements shipped
    together.

    The permission is the narrow half: a suffix survives only for a record we
    positively call a listing AND that the truth still calls actionable. Not
    the reason — a row can be unreviewed and separately closed, and the closure
    wins the reason while the kind is what says we never confirmed an
    application exists.

    Deliberately NOT `normalize_title`: that one is a dedupe key and lowercases,
    strips punctuation and collapses whitespace. This removes one bounded
    suffix and touches nothing else, so "Open House", ordinary parentheses and
    a live listing's own suffix all survive untouched.

    Nor does a configured program whose own deadline note mentions no opening
    or reopening (open, reopen, begin, launch, accept), rolling review, TBA,
    TBC or TBD, "until ... filled", "no ... deadline" or a recurring cycle
    (quarterly, monthly, annually, year-round, ongoing...), has every month name
    and digit inside a date written in full (month name, day, a year from 2000
    to 2099), a time of day or a year on its own, and gives no date later than
    two UTC days ago (M90, `configured_note_window_passed`). The page still
    read as open (USTAR keeps an "APPLY NOW!" button), but a suffix that
    outlives every date our own note gives is the claim this helper exists to
    remove. Only the claim goes: the row stays actionable.

    Nor does a program whose page was read before the opening its reviewed
    window states (`read_before_opening`): it cannot say this cycle opened.

    And the suffix stays only where the page, as the row's last refresh read
    it, says so itself (M90, `page_states_applications_open`). The collectors
    write it on an "Apply Now" link anywhere on the page and keep it through
    runs that fail to load the page: on 2026-11-16 that put the claim on 27
    served titles, and of their 26 pages that loaded none said it of the
    row's own program.
    """
    text = str(title or "")
    if (
        record_kind(canonical_record) == "listing"
        and target_truth(canonical_record).actionable
        and not configured_note_window_passed(canonical_record)
        and not read_before_opening(canonical_record)
        and page_states_applications_open(canonical_record)
    ):
        return text
    match = _TERMINAL_LIFECYCLE_SUFFIX_RE.search(text)
    # No suffix, no edit. Returned byte-for-byte, leading and trailing
    # whitespace included: an unconditional strip() would quietly rewrite
    # every title in the corpus that this helper has no business touching,
    # which is how a one-record truth fix becomes generic normalization.
    if match is None:
        return text
    # Whatever is left, including nothing. A title that is ONLY the suffix
    # strips to "", and falling back to the original there would hand the
    # reader back the exact claim this function exists to remove — the one
    # shape where a fallback is worst. Inventing a stand-in label ("Untitled
    # opportunity") is not the alternative either: that is a sentence the
    # source never wrote. No corpus row is this shape today.
    return text[:match.start()].rstrip()


def public_target_truth(canonical_record: dict) -> dict:
    """The decision fields a client needs, and nothing behind them.

    ``evidence_source``/``evidence_key``/``evidence_value`` stay server-side:
    they name internal metadata paths, and a browser that branched on
    ``metadata.urap_status`` would couple the UI to one collector's schema.
    The client needs to know *what* it may offer, not which field decided.

    ``verified_at``/``expires_at`` do ship. They are state a student can read
    ("checked three weeks ago") rather than a pointer into our storage, and
    they are the difference between "closed" and "closed, and we last looked in
    July". Either may be null; neither is ever synthesized.
    """
    truth = target_truth(canonical_record)
    return {
        "listing_state": truth.listing_state,
        "reference_only": truth.reference_only,
        "actionable": truth.actionable,
        "accepting_state": truth.accepting_state,
        "reason_code": truth.reason_code,
        "verified_at": truth.verified_at,
        "expires_at": truth.expires_at,
    }


# Metadata keys that fed the truth decision. Once `target_truth` is on the
# payload they are redundant at best and contradictory at worst: a client that
# branched on `metadata.urap_status` would couple itself to one collector's
# schema, and one that read `metadata.is_active` would disagree with the
# envelope the moment a record is closed-but-active — which is the exact shape
# of the 861 rows this contract exists for.
_EVIDENCE_ONLY_METADATA_KEYS = frozenset({
    "skill_mentions",
    "contact_instruction_sources",
    "contact_instruction_capture",
    "wp_backfill_blocked",
    "contact_instruction_pages",
    "research_snapshot",
    "research_refresh",
    "lab_snapshot",
    "lab_refresh",
    "is_active",
    "listing_status",
    "urap_status",
    "urap_window",
    "reference_only",
    # Superseded rather than secret: target_truth.verified_at / .expires_at
    # carry these, and two copies of a timestamp is two things to disagree.
    "last_verified",
    "expires_at",
    # A faculty detail's `last_seen_listed_at` carries its day. Left here it
    # would ship on every detail-shaped payload and move the writing target
    # version on each refresh that lists a person whose row was not re-read.
    "last_seen_at",
    "listing_seen_on_source",
    # The list that named the person on that day, and the day again.
    "listing_observation",
    # The neutralizer's own bookkeeping. `faculty_availability_status` here is
    # the internal marker the scan writes into metadata — not the top-level
    # field of the same name, which is a deliberate part of the payload and
    # stays. The scan version and the two boolean markers describe how we
    # reached the answer, and a client branching on them would be reading our
    # implementation rather than the contract.
    "faculty_availability_status",
    "faculty_availability_scan_version",
    "faculty_not_accepting_undergraduates_stated",
    "faculty_research_inactive_stated",
    # The publication remediation's own audit trail: which gate stamped this
    # record's papers, when we took the trust back, and the OpenAlex author id
    # the retired rule had resolved. All of it is internal bookkeeping about
    # our process, and one field of it — `prior_author_id` — is an identity
    # claim we have specifically stopped standing behind. The contract a
    # client reads is `publication_attribution_status`, which is already
    # stripped whenever it is not verified; this block must never become the
    # back door that re-publishes what that strip removed.
    "publication_remediation",
    # Which gate chose the papers. Real provenance, but a client cannot
    # re-derive or act on it, and branching on our internal rule version is
    # reading the implementation rather than the contract.
    "works_gate",
})

# Everything that only means something for a confirmed listing. On a record
# whose type nobody has reviewed, each of these is a term of an application we
# have no evidence exists — and a stale client that never learned about
# `record_kind_unverified` renders whichever of them it finds.
_LISTING_ONLY_FIELDS = (
    # When you could apply, and until when.
    "deadline",
    "deadline_is_estimate",
    "is_rolling",
    "posted_date",
    "start_date",
    # What you would get.
    "paid",
    "compensation_details",
    "duration",
    # What it claims to be, and where.
    "opportunity_type",
    "on_campus",
    "remote_option",
    "location",
    "audience",
    # The pitch. Scraped prose from an unreviewed page reads exactly like a
    # posting's — "apply by March 1", "we are recruiting two students" — and a
    # stale client renders it as the description of an opening.
    "description_clean",
    "description_raw",
    # The legacy top-level field, still present on all 26 unreviewed rows and
    # carrying the same pitch ("Open to all majors…", application steps,
    # deadlines). Clearing only the clean/raw pair left the prose reachable
    # through the one field an older client is most likely to render.
    "description",
    # The legacy top-level status. Two of the 26 unreviewed rows still say
    # "open" here, which is the single field an older client is most likely to
    # read as "you can apply" — no truth envelope required.
    "status",
    # The term an opening runs in. Consumers read it as when you would start,
    # which is a term of an application we have no evidence exists.
    "semester",
)
_LISTING_ONLY_METADATA = ("deadline_note",)

# The two fields whose value is an assertion about identity rather than
# display. They are re-bound from the canonical record instead of copied,
# because a payload that disagrees with the record it claims to describe is
# how one target's terms get served under another target's id.
_CANONICAL_IDENTITY_FIELDS = ("id", "source_type")


def project_public_opportunity_payload(payload: dict, canonical_record: dict) -> dict:
    """The single public projection for one opportunity. Nothing else stamps.

    Callers do their own route-specific preparation first — dropping redacted
    fields, choosing card columns, resolving an honest displayed title — and
    then hand the result here. Everything that must be true of EVERY public
    opportunity payload happens in this one function:

      1. a recursive copy-projection through the URL and contact boundaries,
      2. identity re-bound to the canonical record,
      3. the truth envelope and record kind, derived only from ``src.evidence``,
      4. evidence-only metadata removed,
      5. offer terms stripped from a record whose kind was never confirmed,
      6. the application URL cleared on anything non-actionable,
      7. a lifecycle suffix removed from the title unless it is an open listing.

    Copy-on-write is a property of THIS function, not a habit of its callers.
    The previous ``with_public_target_truth`` mutated the dict it was given and
    was safe only because every existing caller happened to pass a freshly
    built one — a precondition no signature stated and no test held anyone to.
    ``sanitize_public_urls``/``redact_embedded_emails`` rebuild every dict,
    list and tuple they walk, so the returned payload shares no mutable
    descendant with either input, and ``canonical_record`` is only ever read.
    """
    if not isinstance(payload, dict):
        # A non-dict payload has nowhere to carry a truth envelope, and
        # returning it unstamped would be a public opportunity with no
        # contract attached. Callers pass dicts; this is the fail-closed edge.
        raise TypeError("public opportunity payload must be a dict")

    # Identity comes from the record, never from the payload. A poisoned or
    # stale `id`/`source_type` would otherwise decide what the client thinks
    # it is looking at, while the truth beside it describes something else.
    # Absent on the canonical side means absent on the wire: 26 real rows
    # carry no `source_type` at all, and preserving a payload's invented one
    # would manufacture the very evidence the truth contract says we lack.
    #
    # Bound BEFORE the projection below, not after. Re-binding afterwards
    # would carry canonical values straight past the very contact and URL
    # boundary this function claims to have applied — and the corpus is
    # exactly where addresses turn up in fields nobody expects them in
    # (`stanford-f0a974ed2bd2` has one as its TITLE). Canonical does not mean
    # clean; it means authoritative about identity.
    prepared = dict(payload)
    condition_context = None
    if "target_conditions" in prepared:
        # Do not trust a caller/corpus-supplied public receipt. Raw retained
        # source blocks are still present here and are removed before serving.
        from backend.lib.email_target_conditions import (
            build_target_conditions,
            target_conditions_template_request,
        )

        condition_context = build_target_conditions(canonical_record)
        prepared["target_conditions"] = condition_context
    research = research_context_for(canonical_record)
    lab = lab_context_for(canonical_record)
    if "lab_context" in prepared:
        prepared["lab_context"] = lab
    if "research_context" in prepared:
        # Never accept a caller/corpus-supplied public snapshot.
        prepared["research_context"] = research
    if research["status"] == "available":
        works = research["snapshot"]["works"]
        if isinstance(prepared.get("recent_works"), list):
            # Preserve the existing card's bounded two-title shape, never add
            # abstracts to list payloads or trust a stale legacy title cache.
            prepared["recent_works"] = [
                {"title": work["title"][:110], "year": work["year"]}
                for work in works[:min(2, len(prepared["recent_works"]))]
            ]
        if isinstance(prepared.get("metadata"), dict) and "recent_works" in prepared["metadata"]:
            prepared["metadata"] = {**prepared["metadata"], "recent_works": [
                {"title": work["title"], "year": work["year"]} for work in works]}

    for field in _CANONICAL_IDENTITY_FIELDS:
        if field in canonical_record:
            prepared[field] = canonical_record[field]
        else:
            prepared.pop(field, None)

    # Rebuilds every dict, list and tuple it walks, so nothing mutable in the
    # result is shared with `payload` — the shallow `dict()` above is only a
    # scaffold for the identity edit and never reaches the caller.
    projected = redact_embedded_emails(sanitize_public_urls(prepared))
    if condition_context is not None:
        public_conditions = projected["target_conditions"]
        for original, visible in zip(condition_context["conditions"], public_conditions["conditions"], strict=True):
            if original != visible:
                # A changed source quote/URL/value no longer supports the
                # displayed assertion. Retire only this item, not unrelated
                # complete evidence; never re-sign redacted text as proof.
                visible.update(status="unknown", usage="excluded", value=None,
                               reason="source_not_public", sources=[])
        public_conditions["template_request"] = target_conditions_template_request(public_conditions)
    research_changed = redact_embedded_emails(sanitize_public_urls(research)) != research
    if "lab_context" in projected and redact_embedded_emails(sanitize_public_urls(lab)) != lab:
        # Do not re-sign source text changed by privacy/URL filtering.
        projected["lab_context"] = {"version": 1, "status": "unavailable", "snapshot": None}
    if research_changed and "research_context" in projected:
        # A source quote changed by privacy/URL projection cannot keep its source
        # hash. Preserve the raw private snapshot; do not re-sign edited text.
        projected["research_context"] = {"version": 1, "status": "unavailable", "snapshot": None}
    summary = prepared.get("faculty_profile_summary")
    if summary is not None and (
        projected.get("faculty_profile_summary") != summary
        or projected.get("description_clean") != prepared.get("description_clean")
    ):
        # The fields are the description in parts, and the client renders them
        # in its place. Once the privacy boundary has changed either, they
        # would say what it withheld, so the client gets the description alone.
        projected["faculty_profile_summary"] = None
    raw_metadata = canonical_record.get("metadata") or {}
    if isinstance(raw_metadata, dict) and "research_snapshot" in raw_metadata and (
        research["status"] != "available" or research_changed
    ):
        projected.pop("recent_works", None)
        if isinstance(projected.get("metadata"), dict):
            projected["metadata"].pop("recent_works", None)

    truth = public_target_truth(canonical_record)
    kind = record_kind(canonical_record)
    projected["target_truth"] = truth
    # Published so an old client can branch on it without re-deriving the
    # source-type table, and so "we could not confirm what this is" is a fact
    # on the wire rather than an inference from an absent field.
    projected["record_kind"] = kind
    # A faculty profile becomes an outreach lead only when the same evidence
    # used by the ranker and authenticated reveal allows a personal address.
    # Lists and caches get only the anonymous status. A detail request can
    # reveal the address later through its existing authenticated path.
    projected.pop("contact_email_status", None)
    projected.pop("archived_faculty_directory_url", None)
    projected.pop("faculty_page", None)
    projected.pop(ROSTER_LINKS_MARKER, None)
    if kind == "faculty_contact":
        from backend.lib.contact_visibility import STATUS_UNAVAILABLE, contact_email_status

        projected["contact_email_status"] = (
            contact_email_status(canonical_record, authenticated=False)[0]
            if truth["actionable"] else STATUS_UNAVAILABLE
        )
        if (isinstance(raw_metadata, dict) and raw_metadata.get("is_active") is False
                and raw_metadata.get("deactivation_reason") == "profile_identity_mismatch"):
            from src.collectors.ncsu_chass import reviewed_archive_directory

            # The old URL is evidence of the reassignment. Its current page
            # cannot support a personal link or any fact about this record.
            projected.pop("url", None)
            projected.pop("source_url", None)
            if isinstance(projected.get("metadata"), dict):
                projected["metadata"].pop("faculty_profile_review", None)
                projected["metadata"].pop("faculty_title_observation", None)
            if directory := reviewed_archive_directory(canonical_record):
                projected["archived_faculty_directory_url"] = directory
        # The link to offer, and whether it is the person's own page or a
        # roster: a card carries one of the two links and cannot tell.
        elif page := faculty_page(canonical_record, [url for url in (
                safe_public_http_url(canonical_record.get("source_url")),
                safe_public_http_url(canonical_record.get("url"))) if url]):
            projected["faculty_page"] = page
    # Where the keywords came from, on the wire, for the same reason
    # `publication_attribution_status` is: a client cannot re-derive it, and
    # without it a topic this pipeline INFERRED renders identically to one
    # scraped off the professor's own page. 5% of faculty carry keywords
    # derived from a matched OpenAlex author record, and that match is wrong
    # often enough — common surname, department field family too coarse to
    # separate two people — that presenting them as stated fact is a claim we
    # cannot support. Absent means stated. A listing's topics are ours too
    # unless it is an SRO row or a feed's own category labels
    # (`opportunity_detail.keywords_basis`, the rule the detail facts use):
    # keyword banks, category maps and config tags.
    if projected.get("keywords") and opportunity_detail.keywords_basis(canonical_record) is not None:
        projected["keywords_attribution"] = "inferred"
    # pi_name is the exception that gets removed rather than marked. It is
    # derived by taking the word before "Laboratory" or "Group" in the program
    # title, and on the served corpus it is wrong every time: all 36 distinct
    # derived names are institutions or plain nouns — Volkswagen, Cigna,
    # Expedia, Boston Consulting, Jackson, Spring Harbor, Analysis, Market.
    # The collector already guards with _is_person_name, and cannot win: Stone,
    # Lee and Jackson are perfectly good surnames, they are just not the PI
    # here. So there is no version of this the page can honestly show, and a
    # badge would only say we think the professor might be Volkswagen. The
    # cold-email builder already ignores it and addresses the Program
    # Coordinator instead; this gives every other reader of the wire the same
    # protection. The same goes for a name pi_enricher scraped onto a campus
    # program row, and for any name on an internship listing, stamped or not
    # (`pi_name_basis`).
    if opportunity_detail.pi_name_basis(canonical_record):
        projected.pop("pi_name", None)

    # Same rule for required skills, which have it worse: 2,767 of the 6,349
    # records carrying a list — 43.6% — were written by the LLM tagger from
    # page prose that names none, and the detail page printed them under
    # "REQUIRED SKILLS". A wet-lab biology REU "required" Python and MATLAB
    # (#859 stopped the matcher turning them into a shortfall; this stops the
    # page presenting them as the program's terms). Stamped or not: outside
    # hand-curated rows every skill list is our reading of prose
    # (`opportunity_detail.skills_basis`, the rule the detail facts use). One
    # flag covers both lists the saved résumé target shows.
    skills = projected.get("eligibility")
    if isinstance(skills, dict) and any(
        skills.get(field) and opportunity_detail.skills_basis(canonical_record, f"eligibility.{field}") is not None
        for field in ("skills_required", "skills_preferred")
    ):
        projected["skills_attribution"] = "inferred"

    # Same rule for the major list. #862 stamped the SRO lists as ours and
    # stopped the matcher calling them a stated preference; the detail page
    # still printed them under "MAJORS", so the student read our keyword-bank
    # guess as the program's own eligibility terms.
    # A campus program spec's majors are configuration too, unless the page
    # text the row carries states them: none of 12 such lists checked against
    # the live page on 2026-10-09 was stated there. Classified, not stamped —
    # a stamp would move the major score. Stamped or not, outside hand-curated
    # rows the list is ours (Simplify fills it from its category map on all
    # its internships): `opportunity_detail.majors_basis`, the rule the detail
    # facts use.
    majors = projected.get("eligibility")
    if isinstance(majors, dict) and majors.get("majors"):
        basis, _ = opportunity_detail.majors_basis(canonical_record)
        if basis is not None:
            projected["majors_attribution"] = "inferred"
            # The detail page's note names where the list came from: our
            # config for a program spec's, our pipeline for any other.
            if basis == opportunity_detail.BASIS_CONFIGURED:
                projected["majors_basis"] = "configured"

    # And for the deadline note a program spec typed into the config: the
    # detail facts call it configured unless the page text states it
    # (`opportunity_detail._timing`), and the saved résumé target that copies
    # the note needs the same answer to label it.
    metadata = projected.get("metadata")
    note = metadata.get("deadline_note") if isinstance(metadata, dict) else None
    if isinstance(note, str) and note.strip() and configured_value_unstated(canonical_record, "application_window"):
        projected["deadline_note_attribution"] = "inferred"

    # An eligibility restriction we read off the page, told to a student as the
    # program's own terms, is the most expensive guess here: they self-select
    # out and never apply. 32 live listings carry an international_friendly /
    # citizenship_required pair the tagger derived from a federal-organisation
    # or title substring, and 70 carry a class-year list it read out of prose
    # ("graduating HIGH SCHOOL seniors"). The 154 NSF Sites are excluded by the
    # same rule as the pay badge: `policy:` names a published requirement of
    # the funding program, and the REU solicitation really does restrict
    # eligibility to citizens and permanent residents.
    # isinstance, not `or {}`: a malformed record can carry eligibility as a
    # list or a string, and this projector is the boundary that has to survive
    # that (TestTheCentralProjector exercises both shapes).
    restricted = projected.get("eligibility")
    if isinstance(restricted, dict):
        for field, wire_key in (
            ("international_friendly", "international_attribution"),
            ("citizenship_required", "citizenship_attribution"),
            ("preferred_year", "preferred_year_attribution"),
        ):
            value = restricted.get(field)
            if value in (None, "", [], {}) or value == "unknown":
                continue
            if is_read_off_the_page(canonical_record, f"eligibility.{field}"):
                projected[wire_key] = "inferred"
            elif (
                # A configured program's class years, like its majors, are
                # classified rather than stamped; its intl and citizenship
                # values are stamped at load (`stamp_collector_templates`).
                field == "preferred_year" and configured_value_unstated(canonical_record, "class_year")
                and not bu_stars.quote(canonical_record, "class_year")
                and not opportunity_detail.class_years_are_template(value)
            ):
                projected[wire_key] = "inferred"
                projected["preferred_year_basis"] = "configured"
        # A Simplify listing whose one restriction is its label "Does Not
        # Offer Sponsorship" does not say "US only", and the ranker lists it
        # for an international student (M121). The card's badge names the
        # label; the ranker's own rule decides, so the two cannot disagree.
        if restricted.get("international_friendly") == "no" and opportunity_detail.simplify_no_sponsorship_only(
            canonical_record, faculty_safe_eligibility(canonical_record)
        ):
            projected["international_basis"] = "no_sponsorship"

    # A green "Paid" badge on "in many cases, funding or a stipend" is a
    # student planning a summer around money we guessed at: 220 records carry a
    # pay value _detect_paid_from_text read off prose. The NSF Sites are the
    # deliberate exception — `policy:` names a published requirement of the
    # funding program (the REU solicitation mandates a stipend), not a reading
    # of the page, and hedging those would hide real money.
    #
    # M03 widens the trigger from stamps to the collector-template registry:
    # Cards omit inference metadata. Keep the source date's evidence when
    # projecting it so a cached card cannot turn an estimate into a deadline.
    if projected.get("deadline") and is_inferred(canonical_record, "deadline"):
        projected["deadline_is_estimate"] = True
    # Simplify writes "stipend" on all 6,096 internships because its feed has
    # no pay field, and that green badge was the same guess without a stamp.
    # `paid_basis` is the one rule the detail facts use too, so the badge and
    # the "System inference" row cannot disagree. Policy stays unhedged here.
    paid = projected.get("paid")
    if opportunity_detail.pay_is_inferred(canonical_record, paid):
        projected["paid_attribution"] = "inferred"
    # The compensation prose a program spec typed into the config (a "$500"
    # that turned out to be an expense grant) is our listing's too, unless its
    # page text states it; the results card and the compare table print it
    # beside the pay badge. NSF's template prose is program policy, unhedged
    # like its pay.
    compensation = projected.get("compensation_details")
    if isinstance(compensation, str) and compensation.strip() and configured_value_unstated(
        canonical_record, "compensation"
    ) and not host_program_terms.quote(canonical_record, "compensation"):
        projected["compensation_attribution"] = "inferred"

    # The host school's city is not where the work happens. Six collectors
    # write their campus city into `location` on every record — all 130k
    # faculty rows and the campus-program listings — and the header printed it
    # beside a map pin as the opportunity's location. "institution" tells the
    # client the value locates the school; "inferred" that we read it off
    # another record (the NSF awardee). Absent means the posting stated it.
    location = projected.get("location")
    if isinstance(location, str) and location.strip():
        how = opportunity_detail.location_basis(canonical_record, location)
        if how == "institution":
            projected["location_attribution"] = "institution"
        elif how is not None:
            projected["location_attribution"] = "inferred"

    metadata = projected.get("metadata")
    if isinstance(metadata, dict):
        projected["metadata"] = {
            k: v for k, v in metadata.items() if k not in _EVIDENCE_ONLY_METADATA_KEYS
        }
        if metadata.get("verification_scope") == "directory" and faculty_verification_scope(canonical_record) == "curated":
            projected["metadata"]["verification_scope"] = "curated"

    if kind == "unknown":
        _neutralize_unverified_kind(projected)

    if not truth["actionable"]:
        application = projected.get("application")
        if isinstance(application, dict) and application.get("application_url") is not None:
            projected["application"] = {**application, "application_url": None}

    # The opening a program's reviewed window states, in the page's words. A
    # client shows it and withholds Apply until `at`; one that does not know
    # the field keeps showing Apply, as before.
    # A compact result omits collector metadata. Carry the verified closing-date
    # citation for paired programs that do not publish an opening date.
    projected.pop("application_closes_at", None)
    projected.pop("application_deadline_source_url", None)
    window = bu_stars.checked_window(canonical_record)
    if canonical_record.get("id") in (*BERKELEY_2027_IDS.values(), SURF_DISCOVERY_ID):
        window = reviewed_window(canonical_record)
        if window and canonical_record["metadata"].get("is_active") is False:
            window = None
    if canonical_record.get("id") in DSI_IDS:
        window = reviewed_window(canonical_record)
        if window and (window.page != DSI_WINDOW.page or canonical_record["metadata"].get("is_active") is False):
            window = None
    if window and projected.get("deadline") == window.closes_on.isoformat():
        projected["application_deadline_source_url"] = window.page
        cutoff = reviewed_program_cutoff(canonical_record)
        if cutoff is not None:
            projected["application_closes_at"] = cutoff.isoformat()
    projected.pop("application_opens", None)
    opening = public_opening(canonical_record)
    if opening is not None:
        projected["application_opens"] = {**opening, "source_url": safe_public_http_url(opening["source_url"])}

    if "title" in projected:
        projected["title"] = neutralize_lifecycle_title(
            projected["title"], canonical_record,
        )
    return projected


def _neutralize_unverified_kind(projected: dict) -> None:
    """Strip offer terms from a record whose type was never confirmed.

    Redaction rather than labelling, because the label is the part a stale
    bundle ignores. The identity of the record — title, organization, source,
    the URL to read it at — stays: this is still a page worth opening, it is
    just not a listing we will describe as one.

    Keyed on the record's KIND, never on the reason. A row can be both
    unreviewed and explicitly closed, and the closure is the more specific
    fact so it wins the reason — which would let exactly those rows keep their
    deadline, pay and eligibility fields if eligibility were read off the
    reason. The reason decides what we say; the kind decides what we send.
    """
    for field in _LISTING_ONLY_FIELDS:
        projected.pop(field, None)
    # Emptied wholesale rather than filtered key by key. Both objects exist to
    # describe an application — who may make one, what it demands — so on a
    # record that may not have one, every key is out of scope by construction.
    # A blacklist here would have to be extended each time a collector adds a
    # field, and the failure mode of forgetting is that the new field ships.
    #
    # Keyed on the KEY being present, not on the value being a dict: a
    # malformed `application: "apply now: https://…"` is a string that renders
    # as an instruction, and an isinstance guard would wave exactly that
    # through while catching only the well-formed case.
    for field in ("eligibility", "application"):
        if field in projected:
            projected[field] = {}
    metadata = projected.get("metadata")
    if isinstance(metadata, dict):
        projected["metadata"] = {
            k: v for k, v in metadata.items() if k not in _LISTING_ONLY_METADATA
        }
