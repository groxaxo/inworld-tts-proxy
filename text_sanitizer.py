"""
text_sanitizer.py
-----------------
Text sanitization and normalization pipeline for TTS processing.

Based on strategies from: https://github.com/groxaxo/kokoro-fastapi/blob/master/docs/TEXT_SANITIZATION_GUIDE.md

Pipeline stages:
  1. Input guard (empty / too long)
  2. LLM artifact removal (<think>, <reasoning>, HTML tags)
  3. Markdown stripping (code blocks, headers, bold/italic, bullets, tables)
  4. Unicode normalization (NFKC + smart-quote → ASCII)
  5. CJK / special punctuation → Western equivalents
  6. URL normalization  → spoken form
  7. Email normalization → spoken form
  8. Phone number normalization → digit groups
  9. Title / abbreviation expansion
  10. Symbol replacement → words
  11. Whitespace normalization (collapse, strip control chars)
"""

import re
import unicodedata

# ── 1. Constants ───────────────────────────────────────────────────────────────

MAX_INPUT_CHARS = 50_000

# ── 2. LLM Artifact Patterns ──────────────────────────────────────────────────

# Remove LLM inner-monologue / chain-of-thought blocks entirely
_THINK_RE = re.compile(
    r"<(think|thinking|reasoning|reflection|scratchpad)>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)

# Strip remaining HTML / XML tags (after think blocks are removed)
_HTML_TAG_RE = re.compile(r"<[^>]{1,200}>", re.DOTALL)

# ── 3. Markdown Patterns ──────────────────────────────────────────────────────

# Fenced code blocks: ```lang\n...\n``` → keep just the code text
_FENCED_CODE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)

# Inline code: `code` → code
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")

# ATX headers: ### Title → Title
_HEADER_RE = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)

# Setext headers: Title\n=== or Title\n--- → Title
_SETEXT_H1_RE = re.compile(r"^(.+)\n={3,}\s*$", re.MULTILINE)
_SETEXT_H2_RE = re.compile(r"^(.+)\n-{3,}\s*$", re.MULTILINE)

# Horizontal rules: ---, ***, ___ on their own line → (period for natural pause)
_HR_RE = re.compile(r"^\s*([*\-_])\s*\1\s*\1[\s\1]*$", re.MULTILINE)

# Bold+italic: ***text*** or ___text___ → text
_BOLD_ITALIC_RE = re.compile(r"\*{3}(.+?)\*{3}|_{3}(.+?)_{3}", re.DOTALL)

# Bold: **text** or __text__ → text
_BOLD_RE = re.compile(r"\*{2}(.+?)\*{2}|_{2}(.+?)_{2}", re.DOTALL)

# Italic: *text* or _text_ → text  (single * not followed by another *)
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)|(?<!_)_(?!_)(.+?)(?<!_)_(?!_)")

# Strikethrough: ~~text~~ → text
_STRIKE_RE = re.compile(r"~~(.+?)~~", re.DOTALL)

# Blockquotes: > text → text (strip leading > characters)
_BLOCKQUOTE_RE = re.compile(r"^>+\s?", re.MULTILINE)

# Unordered list markers: - item, * item, + item → item
_UL_RE = re.compile(r"^[ \t]*[-*+]\s+", re.MULTILINE)

# Ordered list markers: 1. item, 2. item → item
_OL_RE = re.compile(r"^[ \t]*\d+\.\s+", re.MULTILINE)

# Markdown links: [text](url) → text
_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")

# Markdown images: ![alt](url) → alt text
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")

# Markdown reference links: [text][ref] → text
_REF_LINK_RE = re.compile(r"\[([^\]]*)\]\[[^\]]*\]")

# Markdown table rows: | col | col | → strip pipe separators
_TABLE_RE = re.compile(r"^\|.+\|$", re.MULTILINE)
_TABLE_SEP_RE = re.compile(r"^\|[\s\-:|]+\|$", re.MULTILINE)

# ── 4. Unicode / Smart-Quote Normalization ─────────────────────────────────────

_SMART_QUOTES = str.maketrans(
    {
        "\u2018": "'",   # '
        "\u2019": "'",   # '
        "\u201C": '"',   # "
        "\u201D": '"',   # "
        "\u00AB": '"',   # «
        "\u00BB": '"',   # »
        "\u2039": "'",   # ‹
        "\u203A": "'",   # ›
        "\u2013": "-",   # –  en-dash
        "\u2014": " - ", # —  em-dash
        "\u2026": "...", # … ellipsis
        "\u00A0": " ",   # non-breaking space
        "\u00AD": "",    # soft hyphen (invisible)
    }
)

_CJK_PUNCT = str.maketrans(
    {
        "\u3001": ", ",   # 、 enumeration comma
        "\u3002": ". ",   # 。 full stop
        "\uff01": "! ",   # ！
        "\uff0c": ", ",   # ，
        "\uff1a": ": ",   # ：
        "\uff1b": "; ",   # ；
        "\uff1f": "? ",   # ？
        "\u300c": '"',    # 「
        "\u300d": '"',    # 」
        "\u300e": '"',    # 『
        "\u300f": '"',    # 』
    }
)

# ── 5. Regex Patterns ──────────────────────────────────────────────────────────

_URL_RE = re.compile(
    r"(?:https?://|www\.)\S+",
    re.IGNORECASE,
)

_EMAIL_RE = re.compile(
    r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\b",
    re.IGNORECASE,
)

# E.g. +1 (800) 555-1234  /  555.123.4567  /  (800)555-1234
_PHONE_RE = re.compile(
    r"(\+?\d{1,2}[\s.\-]?)?"
    r"(\(?\d{3}\)?)"
    r"[\s.\-]"
    r"(\d{3})"
    r"[\s.\-]"
    r"(\d{4})",
)

# ── 6. Symbol Replacement Map ─────────────────────────────────────────────────

_SYMBOLS = [
    ("&",  " and "),
    ("%",  " percent "),
    ("+",  " plus "),
    ("=",  " equals "),
    ("@",  " at "),
    ("#",  " number "),
    ("$",  " dollar "),
    ("€",  " euro "),
    ("£",  " pound "),
    ("¥",  " yen "),
    ("©",  " copyright "),
    ("®",  " registered "),
    ("™",  " trademark "),
    ("°",  " degrees "),
    ("~",  " "),
    ("^",  " "),
    ("|",  " "),
    ("\\", " "),
    ("_",  " "),
    ("*",  " "),
    ("`",  "'"),
]

# ── 7. Title / Abbreviation Expansions ────────────────────────────────────────

_TITLES = [
    (re.compile(r"\bDr\.(?= [A-Z])", re.IGNORECASE), "Doctor"),
    (re.compile(r"\bMr\.(?= [A-Z])", re.IGNORECASE), "Mister"),
    (re.compile(r"\bMs\.(?= [A-Z])", re.IGNORECASE), "Miss"),
    (re.compile(r"\bMrs\.(?= [A-Z])", re.IGNORECASE), "Misses"),
    (re.compile(r"\betc\.(?! [A-Z])", re.IGNORECASE), "et cetera"),
    (re.compile(r"\bvs\."), "versus"),
    (re.compile(r"\bapprox\."), "approximately"),
]

# ── 8. Handlers ──────────────────────────────────────────────────────────────────

def _handle_url(m: re.Match) -> str:
    url = m.group(0)
    url = re.sub(r"^https?://", "", url, flags=re.IGNORECASE)
    url = re.sub(r"^www\.", "www dot ", url, flags=re.IGNORECASE)
    parts = url.split("/", 1)
    domain = parts[0].replace(".", " dot ")
    if len(parts) > 1 and parts[1]:
        path = parts[1].rstrip("?&#")
        url = f"{domain} slash {path}" if path else domain
    else:
        url = domain
    url = (
        url.replace("?", " question mark ")
           .replace("=", " equals ")
           .replace("&", " and ")
           .replace("-", " dash ")
           .replace("_", " underscore ")
    )
    url = re.sub(r"\s+", " ", url).strip()
    return url


def _handle_email(m: re.Match) -> str:
    email = m.group(0)
    parts = email.split("@", 1)
    user = parts[0].replace(".", " dot ")
    domain = parts[1].replace(".", " dot ")
    return f"{user} at {domain}"


def _handle_phone(m: re.Match) -> str:
    groups = [g for g in m.groups() if g]
    cleaned = [re.sub(r"[\s.()\-+]", "", g) for g in groups if g]
    return " ".join(" ".join(c) for c in cleaned)


def _strip_markdown(text: str) -> str:
    """Remove markdown formatting, keeping the readable content."""
    # Setext headers (must come before HR rule)
    text = _SETEXT_H1_RE.sub(r"\1", text)
    text = _SETEXT_H2_RE.sub(r"\1", text)

    # Horizontal rules → empty line
    text = _HR_RE.sub("", text)

    # Fenced code blocks → keep the code text
    text = _FENCED_CODE_RE.sub(lambda m: m.group(1).strip(), text)

    # Inline code → bare text
    text = _INLINE_CODE_RE.sub(r"\1", text)

    # Images before links (images have !)
    text = _IMAGE_RE.sub(r"\1", text)

    # Links: [text](url) → text
    text = _LINK_RE.sub(r"\1", text)

    # Reference links: [text][ref] → text
    text = _REF_LINK_RE.sub(r"\1", text)

    # ATX headers: ## Title → Title
    text = _HEADER_RE.sub(r"\1", text)

    # Markdown table separator rows (|---|---|) → remove
    text = _TABLE_SEP_RE.sub("", text)

    # Markdown table rows: | col | col | → col  col
    text = _TABLE_RE.sub(
        lambda m: re.sub(r"\|", " ", m.group(0)).strip(), text
    )

    # Bold+italic before bold before italic
    text = _BOLD_ITALIC_RE.sub(lambda m: m.group(1) or m.group(2) or "", text)
    text = _BOLD_RE.sub(lambda m: m.group(1) or m.group(2) or "", text)
    text = _ITALIC_RE.sub(lambda m: m.group(1) or m.group(2) or "", text)

    # Strikethrough
    text = _STRIKE_RE.sub(r"\1", text)

    # Blockquotes: strip leading >
    text = _BLOCKQUOTE_RE.sub("", text)

    # List items: strip leading markers
    text = _UL_RE.sub("", text)
    text = _OL_RE.sub("", text)

    return text


# ── 9. Main sanitize function ─────────────────────────────────────────────────

def sanitize_text(text: str) -> str:
    """
    Clean and normalize input text for TTS processing.

    Removes LLM artifacts (think/reasoning tags), markdown formatting,
    and normalizes URLs, emails, phones, and special characters into
    speakable equivalents.

    Returns the sanitized string ready to be sent to the synthesis engine.
    """
    if not isinstance(text, str):
        text = str(text)

    text = text.strip()

    if not text:
        return text

    # Hard limit (prevents OOM / runaway jobs)
    if len(text) > MAX_INPUT_CHARS:
        text = text[:MAX_INPUT_CHARS]

    # 2. Remove LLM inner-monologue blocks entirely
    text = _THINK_RE.sub(" ", text)

    # Strip remaining HTML / XML tags
    text = _HTML_TAG_RE.sub(" ", text)

    # 3. Strip markdown formatting
    text = _strip_markdown(text)

    # 4a. NFKC normalization (decomposes ligatures, normalizes width, etc.)
    text = unicodedata.normalize("NFKC", text)

    # 4b. Smart quotes → ASCII
    text = text.translate(_SMART_QUOTES)

    # 5. CJK punctuation → Western
    text = text.translate(_CJK_PUNCT)

    # Strip control characters (except newline / carriage return / tab)
    text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]", "", text)

    # 6. URLs (before emails — emails can live inside URLs)
    text = _URL_RE.sub(_handle_url, text)

    # 7. Emails
    text = _EMAIL_RE.sub(_handle_email, text)

    # 8. Phone numbers
    text = _PHONE_RE.sub(_handle_phone, text)

    # 9. Title / abbreviation expansion
    for pattern, replacement in _TITLES:
        text = pattern.sub(replacement, text)

    # 10. Symbol replacement (order matters: longer / more specific first)
    for sym, word in _SYMBOLS:
        text = text.replace(sym, word)

    # 11. Whitespace normalization
    #     - Collapse runs of spaces/tabs to a single space per line
    #     - Collapse more than 2 consecutive newlines to 2
    lines = text.split("\n")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in lines]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = text.strip()

    return text
