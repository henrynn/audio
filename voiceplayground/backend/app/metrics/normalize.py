"""Text normalization + tokenization for WER / CER / MER.

Tokenization rule (``auto``): characters from scripts written without spaces (Han, kana,
Hangul, Thai, ...) become one token each; everything else is split into words. So pure
English -> WER, pure Chinese -> CER, code-switched text -> MER (mixed error rate).
"""
from __future__ import annotations

import re
import unicodedata

from ..models import NormalizationOptions

# Scripts tokenized per character.
_CHAR_SCRIPT_RANGES = [
    (0x3040, 0x30FF),  # Hiragana + Katakana
    (0x3400, 0x4DBF),  # CJK Ext A
    (0x4E00, 0x9FFF),  # CJK Unified
    (0xF900, 0xFAFF),  # CJK Compatibility
    (0x20000, 0x2FA1F),  # CJK Ext B+ / compat supplement
    (0xAC00, 0xD7AF),  # Hangul syllables
    (0x1100, 0x11FF),  # Hangul Jamo
    (0x0E00, 0x0E7F),  # Thai
    (0x0E80, 0x0EFF),  # Lao
    (0x1000, 0x109F),  # Myanmar
    (0x1780, 0x17FF),  # Khmer
]

DEFAULT_FILLERS = {
    # English
    "um", "umm", "uh", "uhh", "er", "erm", "ah", "hmm", "mm", "mhm", "uh-huh",
    # Chinese (deliberately excludes 啊/哦/呀, which are often real particles)
    "嗯", "呃", "额", "唔",
}


def is_char_script(ch: str) -> bool:
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _CHAR_SCRIPT_RANGES)


def _is_punct(ch: str) -> bool:
    cat = unicodedata.category(ch)
    return cat.startswith("P") or cat.startswith("S")


def normalize_text(text: str, opts: NormalizationOptions) -> str:
    if opts.nfkc:
        text = unicodedata.normalize("NFKC", text)
    if opts.lowercase:
        text = text.lower()
    if opts.remove_punctuation:
        out = []
        for i, ch in enumerate(text):
            if _is_punct(ch):
                # keep intra-word apostrophes/hyphens: don't, uh-huh, e-mail
                if ch in "'’-" and 0 < i < len(text) - 1 and text[i - 1].isalnum() and text[i + 1].isalnum():
                    out.append("'" if ch == "’" else ch)
                else:
                    out.append(" ")
            else:
                out.append(ch)
        text = "".join(out)
    return re.sub(r"\s+", " ", text).strip()


def tokenize(text: str, mode: str = "auto") -> list[str]:
    if mode == "char":
        return [c for c in text if not c.isspace()]
    if mode == "word":
        return text.split()
    tokens: list[str] = []
    buf: list[str] = []
    for ch in text:
        if ch.isspace():
            if buf:
                tokens.append("".join(buf))
                buf = []
        elif is_char_script(ch):
            if buf:
                tokens.append("".join(buf))
                buf = []
            tokens.append(ch)
        else:
            buf.append(ch)
    if buf:
        tokens.append("".join(buf))
    return tokens


def remove_fillers(tokens: list[str], opts: NormalizationOptions) -> list[str]:
    fillers = DEFAULT_FILLERS | {f.lower() for f in opts.extra_fillers}
    return [t for t in tokens if t.lower() not in fillers]


def prepare(text: str, opts: NormalizationOptions) -> list[str]:
    tokens = tokenize(normalize_text(text, opts), opts.tokenizer)
    if opts.remove_fillers:
        tokens = remove_fillers(tokens, opts)
    return tokens


def metric_name(ref_tokens: list[str], tokenizer: str) -> str:
    """WER / CER / MER label based on what the reference contains."""
    if tokenizer == "char":
        return "CER"
    if tokenizer == "word":
        return "WER"
    has_char = any(len(t) == 1 and is_char_script(t) for t in ref_tokens)
    has_word = any(not (len(t) == 1 and is_char_script(t)) for t in ref_tokens)
    if has_char and has_word:
        return "MER"
    return "CER" if has_char else "WER"
