from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple


VN_STOPWORDS = {
    "la", "cua", "va", "cac", "trong", "mot", "nhung", "duoc", "khong", "voi",
    "cho", "ve", "theo", "nao", "sau", "day", "chon", "phuong", "an", "dung",
    "sai", "cau", "hoi", "nay", "kia", "do", "tai", "tu", "den", "khi", "nhu",
    "hay", "hoac", "nhung", "ma", "thi", "de", "co", "da", "dang", "se", "bi",
    "boi", "tren", "duoi", "giua", "qua", "ra", "vao", "len", "xuong", "lai",
    "nhat", "hon", "rat", "cung", "chi", "moi", "tat", "ca", "duoi", "day",
    "dieu", "gi", "ai", "bao", "nhieu", "may", "vi", "sao", "the", "nao",
    "bang", "o", "va", "tu", "cac", "nham", "tren", "co", "ban",
}

CHAPTER_HEADING_RE = re.compile(
    r"^(?:CHƯƠNG|Chương|BÀI|Bài|PHẦN|Phần)\s+([0-9]+|[IVXLCDM]+)\b([^\n]{0,120})",
    re.UNICODE,
)
CHAPTER_NUM_RE = re.compile(
    r"(?:chương|chuong|bài|bai|phần|phan)\s*([0-9]+|[ivxlcdm]+)\b",
    re.IGNORECASE | re.UNICODE,
)
SUBHEADING_RE = re.compile(
    r"^(?:[IVX]+\.\s+|\d+\.\d*\.?\s+)[A-ZÀ-Ỹ][^\n]{3,120}$",
    re.UNICODE,
)

ROMAN_MAP = {
    "I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8,
    "IX": 9, "X": 10, "XI": 11, "XII": 12, "XIII": 13, "XIV": 14, "XV": 15,
}


@dataclass
class ReferencePassage:
    doc_title: str
    section_heading: str
    chapter_num: Optional[int]
    text: str
    tokens: set[str]
    folded_tokens: set[str]
    bigrams: set[str]


def _fold_vn(text: str) -> str:
    """Strip Vietnamese diacritics for resilient matching across OCR/spacing variations."""
    s = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return unicodedata.normalize("NFC", s)


def _extract_chapter_num(text: str) -> Optional[int]:
    if not text:
        return None
    m = CHAPTER_NUM_RE.search(text)
    if not m:
        return None
    raw = m.group(1).upper()
    if raw.isdigit():
        return int(raw)
    return ROMAN_MAP.get(raw)


def _tokenize(text: str) -> Tuple[set[str], set[str], set[str]]:
    raw_words = re.findall(r"[0-9a-zà-ỹ]{2,}", unicodedata.normalize("NFC", text.lower()))
    tokens: List[str] = []
    folded: List[str] = []
    for w in raw_words:
        fw = _fold_vn(w)
        if fw in VN_STOPWORDS or len(fw) < 2:
            continue
        tokens.append(w)
        folded.append(fw)
    bigrams = {f"{folded[i]}_{folded[i + 1]}" for i in range(len(folded) - 1)}
    return set(tokens), set(folded), bigrams


def chunk_reference_documents(
    docs: Sequence[Dict[str, Any]],
    chunk_size: int = 950,
    overlap: int = 140,
) -> List[ReferencePassage]:
    """Split one or more reference textbooks into chapter-aware overlapping passages."""
    passages: List[ReferencePassage] = []

    for doc in docs:
        doc_title = str(doc.get("document_title") or "Giáo trình tham khảo").strip()
        raw_text = str(doc.get("extracted_content") or "").strip()
        if not raw_text:
            continue

        lines = raw_text.splitlines()
        cur_chapter_heading = ""
        cur_chapter_num: Optional[int] = None
        cur_sub_heading = ""
        buf: List[str] = []
        buf_len = 0

        def flush_buf() -> None:
            nonlocal buf, buf_len
            joined = "\n".join(buf).strip()
            if len(joined) < 40:
                buf = []
                buf_len = 0
                return
            sec_label = cur_chapter_heading
            if cur_sub_heading and cur_sub_heading != cur_chapter_heading:
                sec_label = f"{sec_label} — {cur_sub_heading}".strip(" —")
            toks, folded, bigrams = _tokenize(f"{sec_label} {joined}")
            if folded:
                passages.append(
                    ReferencePassage(
                        doc_title=doc_title,
                        section_heading=sec_label or doc_title,
                        chapter_num=cur_chapter_num,
                        text=joined,
                        tokens=toks,
                        folded_tokens=folded,
                        bigrams=bigrams,
                    )
                )
            # Keep trailing overlap for boundary continuity
            if overlap > 0 and len(joined) > overlap:
                tail = joined[-overlap:]
                # Start overlap on a word boundary
                sp = tail.find(" ")
                tail = tail[sp + 1 :] if sp > 0 else tail
                buf = [tail] if tail.strip() else []
                buf_len = len(tail)
            else:
                buf = []
                buf_len = 0

        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                if buf_len >= chunk_size:
                    flush_buf()
                continue

            if line.startswith("=== ") and line.endswith(" ==="):
                continue

            m_ch = CHAPTER_HEADING_RE.match(line)
            if m_ch and len(line) <= 160 and "...." not in line and "…" not in line:
                if buf_len > 120:
                    flush_buf()
                cur_chapter_heading = line
                cur_chapter_num = _extract_chapter_num(line)
                cur_sub_heading = ""
                buf = [line]
                buf_len = len(line)
                continue

            if SUBHEADING_RE.match(line) and len(line) <= 130 and "...." not in line:
                if buf_len >= int(chunk_size * 0.65):
                    flush_buf()
                cur_sub_heading = line

            buf.append(line)
            buf_len += len(line) + 1
            if buf_len >= chunk_size:
                flush_buf()

        if buf_len > 0:
            flush_buf()

    return passages


def _score_passage(
    passage: ReferencePassage,
    q_tokens: set[str],
    q_folded: set[str],
    q_bigrams: set[str],
    q_chapter: Optional[int],
    idf: Dict[str, float],
) -> float:
    if not q_folded:
        return 0.0

    folded_hits = passage.folded_tokens & q_folded
    if not folded_hits:
        return 0.0

    # Weighted TF-IDF-style token score + exact Vietnamese diacritic match + phrase bigram boost
    score = sum(idf.get(tok, 1.0) for tok in folded_hits)
    exact_hits = passage.tokens & q_tokens
    score += 0.45 * len(exact_hits)
    bigram_hits = passage.bigrams & q_bigrams
    score += 1.6 * len(bigram_hits)

    # Strong chapter alignment boost when both question topic & textbook passage identify the same chapter
    if q_chapter is not None and passage.chapter_num is not None:
        if q_chapter == passage.chapter_num:
            score *= 1.55
        else:
            score *= 0.85

    return score


def _build_idf(passages: Sequence[ReferencePassage]) -> Dict[str, float]:
    n = max(1, len(passages))
    df: Dict[str, int] = {}
    for p in passages:
        for tok in p.folded_tokens:
            df[tok] = df.get(tok, 0) + 1
    return {tok: math.log((n + 1) / (cnt + 1)) + 1.0 for tok, cnt in df.items()}


def format_reference_snippets(
    passages: Sequence[ReferencePassage],
    max_chars: int = 2400,
) -> str:
    """Format retrieved passages cleanly for injection into a Gemini prompt."""
    parts: List[str] = []
    used = 0
    for idx, p in enumerate(passages, start=1):
        header = f"[Trích đoạn {idx} | {p.doc_title} | {p.section_heading}]"
        body = p.text.strip()
        block = f"{header}\n{body}"
        if used + len(block) > max_chars and parts:
            remain = max_chars - used - len(header) - 10
            if remain > 180:
                parts.append(f"{header}\n{body[:remain].rstrip()}...")
            break
        parts.append(block)
        used += len(block) + 2
    return "\n\n".join(parts)


def retrieve_passages_for_question(
    passages: Sequence[ReferencePassage],
    question: Dict[str, Any],
    top_k: int = 3,
    max_chars: int = 2400,
    idf: Optional[Dict[str, float]] = None,
) -> str:
    """Retrieve the most relevant reference textbook passages for a single MCQ question."""
    if not passages:
        return ""
    idf_map = idf or _build_idf(passages)
    topic_title = str(question.get("topic_title") or "")
    q_text = str(question.get("question") or "")
    options = question.get("options") or []
    correct_idx = int(question.get("correct_index") or 0)
    correct_opt = str(options[correct_idx]) if 0 <= correct_idx < len(options) else ""

    # Emphasize question stem + correct answer + topic title (plus all options lightly)
    query_blob = f"{topic_title} {q_text} {q_text} {correct_opt} {correct_opt} {' '.join(str(o) for o in options)}"
    q_tokens, q_folded, q_bigrams = _tokenize(query_blob)
    q_chapter = _extract_chapter_num(topic_title) or _extract_chapter_num(str(question.get("source_excerpt") or ""))

    scored: List[Tuple[float, ReferencePassage]] = []
    for p in passages:
        sc = _score_passage(p, q_tokens, q_folded, q_bigrams, q_chapter, idf_map)
        if sc >= 1.5:
            scored.append((sc, p))

    if not scored:
        return ""

    scored.sort(key=lambda item: item[0], reverse=True)
    top_passages = [p for _, p in scored[:top_k]]
    return format_reference_snippets(top_passages, max_chars=max_chars)


def retrieve_passages_for_batch(
    passages: Sequence[ReferencePassage],
    questions: Sequence[Dict[str, Any]],
    per_question_k: int = 2,
    max_total_chars: int = 7000,
    idf: Optional[Dict[str, float]] = None,
) -> str:
    """Retrieve deduplicated relevant reference passages covering a batch of MCQ questions."""
    if not passages or not questions:
        return ""
    idf_map = idf or _build_idf(passages)

    best_by_passage_idx: Dict[int, float] = {}
    for q in questions:
        topic_title = str(q.get("topic_title") or "")
        q_text = str(q.get("question") or "")
        options = q.get("options") or []
        correct_idx = int(q.get("correct_index") or 0)
        correct_opt = str(options[correct_idx]) if 0 <= correct_idx < len(options) else ""

        query_blob = f"{topic_title} {q_text} {correct_opt} {' '.join(str(o) for o in options)}"
        q_tokens, q_folded, q_bigrams = _tokenize(query_blob)
        q_chapter = _extract_chapter_num(topic_title) or _extract_chapter_num(str(q.get("source_excerpt") or ""))

        local_scores: List[Tuple[float, int]] = []
        for idx, p in enumerate(passages):
            sc = _score_passage(p, q_tokens, q_folded, q_bigrams, q_chapter, idf_map)
            if sc >= 1.5:
                local_scores.append((sc, idx))
        local_scores.sort(key=lambda item: item[0], reverse=True)
        for sc, idx in local_scores[:per_question_k]:
            prev = best_by_passage_idx.get(idx, 0.0)
            if sc > prev:
                best_by_passage_idx[idx] = sc

    if not best_by_passage_idx:
        return ""

    ranked_indices = sorted(best_by_passage_idx.keys(), key=lambda i: best_by_passage_idx[i], reverse=True)
    selected = [passages[i] for i in ranked_indices[:10]]
    return format_reference_snippets(selected, max_chars=max_total_chars)
