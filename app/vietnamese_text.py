from __future__ import annotations

import re
import unicodedata
from typing import Dict

# TCVN3 (ABC) -> Unicode mapping for legacy Vietnamese PDFs/Word (.VnTime, .VnArial)
_TCVN3_MAP: Dict[str, str] = {
    "\u00b8": "á", "\u00b5": "à", "\u00b6": "ả", "\u00b7": "ã", "\u00b9": "ạ",
    "\u00a8": "ă", "\u00be": "ắ", "\u00bb": "ằ", "\u00bc": "ẳ", "\u00bd": "ẵ", "\u00c6": "ặ",
    "\u00a9": "â", "\u00ca": "ấ", "\u00c7": "ầ", "\u00c8": "ẩ", "\u00c9": "ẫ", "\u00cb": "ậ",
    "\u00d0": "é", "\u00cc": "è", "\u00ce": "ẻ", "\u00cf": "ẽ", "\u00d1": "ẹ",
    "\u00aa": "ê", "\u00d5": "ế", "\u00d2": "ề", "\u00d3": "ể", "\u00d4": "ễ", "\u00d6": "ệ",
    "\u00dd": "í", "\u00d7": "ì", "\u00d8": "ỉ", "\u00dc": "ĩ", "\u00de": "ị",
    "\u00e3": "ó", "\u00df": "ò", "\u00e1": "ỏ", "\u00e2": "õ", "\u00e4": "ọ",
    "\u00ab": "ô", "\u00e8": "ố", "\u00e5": "ồ", "\u00e6": "ổ", "\u00e7": "ỗ", "\u00e9": "ộ",
    "\u00ac": "ơ", "\u00ed": "ớ", "\u00ea": "ờ", "\u00eb": "ở", "\u00ec": "ỡ", "\u00ee": "ợ",
    "\u00f3": "ú", "\u00ef": "ù", "\u00f1": "ủ", "\u00f2": "ũ", "\u00f4": "ụ",
    "\u00ad": "ư", "\u00f8": "ứ", "\u00f5": "ừ", "\u00f6": "ử", "\u00f7": "ữ", "\u00f9": "ự",
    "\u00fd": "ý", "\u00fa": "ỳ", "\u00fb": "ỷ", "\u00fc": "ỹ", "\u00fe": "ỵ",
    "\u00ae": "đ",
    "\u00a1": "Ă", "\u00a2": "Â", "\u00a3": "Ê", "\u00a4": "Ô", "\u00a5": "Ơ", "\u00a6": "Ư", "\u00a7": "Đ",
}

# Signature characters of TCVN3 that almost never appear in normal Vietnamese Unicode prose
_TCVN3_SIGNATURE = set("\u00a8\u00a9\u00aa\u00ab\u00ac\u00ad\u00ae\u00b5\u00b8\u00ca\u00d5\u00e8\u00ed\u00f8")

# Common Vietnamese Unicode characters (> 0x0100)
_VN_UNICODE_RE = re.compile(r"[ăâđêôơưĂÂĐÊÔƠƯảạấầẩẫậắằẳẵặẻẽẹếềểễệỉĩịỏọốồổỗộớờởỡợủũụứừửữựỷỹỵ]")


def maybe_convert_tcvn3(text: str) -> tuple[str, bool]:
    """Detect legacy TCVN3/ABC text and convert to clean Unicode NFC if detected."""
    if not text:
        return text, False
    # If text already has plenty of true Vietnamese Unicode chars, do not touch
    if len(_VN_UNICODE_RE.findall(text[:4000])) >= 10:
        return text, False
    sig_hits = sum(1 for ch in text[:4000] if ch in _TCVN3_SIGNATURE)
    if sig_hits >= 8:
        converted = "".join(_TCVN3_MAP.get(ch, ch) for ch in text)
        return unicodedata.normalize("NFC", converted), True
    return text, False


def clean_vietnamese_text(raw: str) -> str:
    """Normalize Vietnamese text to Unicode NFC, fix invisible PDF artifacts, and clean whitespace."""
    if not raw:
        return ""
    text = raw
    # Replace Wingdings/Symbol private-use bullet glyphs cleanly so they never look like font corruption
    text = (
        text.replace("\uf0d8", "→ ")
        .replace("\ufb01", "fi")
        .replace("\ufb02", "fl")
        .replace("\u00a0", " ")
        .replace("\ufeff", "")
        .replace("\u200b", "")
        .replace("\u200c", "")
        .replace("\u200d", "")
        .replace("\u00ad", "")
    )
    text = re.sub(r"[\uf000-\uf0ff]", "• ", text)
    text, _ = maybe_convert_tcvn3(text)
    text = unicodedata.normalize("NFC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Remove stray control chars except newline and tab
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    # Collapse excessive spaces on each line
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def join_wrapped_lines(lines: list[str]) -> str:
    """Join PDF hard-wrapped lines cleanly into fluent Vietnamese sentences."""
    if not lines:
        return ""
    result = ""
    for raw in lines:
        part = raw.strip()
        if not part:
            continue
        if not result:
            result = part
        elif result.endswith("-") and not result.endswith(" -") and len(result) > 2 and result[-2].isalpha():
            # Soft word-break hyphenation at line end
            result = result[:-1] + part
        else:
            result = result + " " + part
    # Fix awkward spaces before Vietnamese punctuation caused by PDF extraction
    result = re.sub(r"\s+([,\.\;\:\?\!\)])", r"\1", result)
    result = re.sub(r"(\()\s+", r"\1", result)
    result = re.sub(r"[ \t]{2,}", " ", result)
    return unicodedata.normalize("NFC", result.strip())


def has_severe_font_corruption(text: str) -> bool:
    """Detect whether extracted PDF text has broken font CMap (mojibake / replacement chars)."""
    sample = text[:5000]
    if not sample.strip():
        return True
    # Only count actual replacement chars (\ufffd) or non-Wingdings private-use glyphs
    bad_chars = sample.count("\ufffd") + sum(
        1 for ch in sample if 0xE000 <= ord(ch) <= 0xF8FF and not (0xF000 <= ord(ch) <= 0xF0FF)
    )
    ratio = bad_chars / max(1, len(sample))
    return ratio > 0.025
