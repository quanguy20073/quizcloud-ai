from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from app.vietnamese_text import clean_vietnamese_text, join_wrapped_lines


# Patterns for Vietnamese academic documents & MCQ banks
TOC_LINE_RE = re.compile(r"(\.{4,}|…{2,})\s*\d+\s*$")
PAGE_NUM_RE = re.compile(r"^(?:[-–—]\s*)?(?:Trang\s*)?\d{1,4}(?:\s*/\s*\d{1,4})?(?:\s*[-–—])?$", re.IGNORECASE)

CHAPTER_RE = re.compile(
    r"^(?:CHƯƠNG|Chương|PHẦN|Phần|BÀI|Bài|UNIT|CHAPTER)\s+([0-9]+|[IVXLCDM]+)\s*[:\.\-–—]?\s*(.*)$"
)
ANSWER_SECTION_RE = re.compile(
    r"^(?:BẢNG\s+)?ĐÁP\s*ÁN(?:\s+(?:CHƯƠNG|PHẦN|BÀI|ĐỀ)\s*([0-9]+|[IVXLCDM]+))?\b.*$",
    re.IGNORECASE,
)
QUESTION_START_RE = re.compile(
    r"^(?:Câu(?:\s+hỏi)?)\s*(\d+)\s*[:\.\-\)\/]\s*(.*)$",
    re.IGNORECASE,
)
OPTION_LINE_RE = re.compile(r"^(\*)?\s*([A-D])\s*[\.\)\:\-]\s*(.+)$")
INLINE_OPTIONS_SPLIT_RE = re.compile(r"(?:^|\s{2,}|\t)(\*?[A-D])\s*[\.\)\:]\s+")
INLINE_ANSWER_RE = re.compile(
    r"^(?:Đáp\s*án(?:\s*đúng)?|Chọn|Key|Answer)\s*[:\-\=>]?\s*([A-D])\b(.*)$",
    re.IGNORECASE,
)

# Answer pair matching inside answer-key sections: "1.A", "1-B", "1: C", "1) D", "Câu 1: A"
ANSWER_PAIR_RE = re.compile(r"(?:Câu\s*)?(\d{1,4})\s*[\.\-\:\)\/]?\s*([A-D])(?![A-Za-zÀ-ỹ])")
ROMAN_MAP = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10}


@dataclass
class StyledLine:
    text: str
    is_highlighted: bool = False  # bold / red / underlined option hint from PDF/DOCX


@dataclass
class ParsedMcqBank:
    document_title: str
    chapters: List[Dict[str, Any]] = field(default_factory=list)
    questions: List[Dict[str, Any]] = field(default_factory=list)
    matched_answers_count: int = 0
    total_questions: int = 0
    is_mcq_bank: bool = False


def _roman_or_int(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    s = raw.strip().upper()
    if s.isdigit():
        return str(int(s))
    if s in ROMAN_MAP:
        return str(ROMAN_MAP[s])
    return s


def _strip_toc_count(title: str) -> str:
    # Remove trailing "(170 câu)" or trailing dots
    cleaned = re.sub(r"\(\s*\d+\s*câu\s*\)\s*$", "", title, flags=re.IGNORECASE)
    cleaned = re.sub(r"[\.\s…]+$", "", cleaned)
    return clean_vietnamese_text(cleaned)


def _recover_merged_options(options_map: Dict[str, List[str]]) -> Dict[str, List[str]]:
    """
    Recover options merged onto the same line by 2-column or 4-column PDF layouts
    (e.g. row 1: 'A. ... C. ...', row 2: 'B. ... D. ...', or 'A. ... B. ...' / 'C. ... D. ...').
    Only splits out letters that are genuinely MISSING from options_map so initials like
    'A. Smith, D. Ricardo' inside a normal 4-option question are never touched!
    """
    all_letters = ("A", "B", "C", "D")
    if all(l in options_map for l in all_letters):
        return options_map

    # Work on joined strings for clean regex splitting
    texts: Dict[str, str] = {k: join_wrapped_lines(v) for k, v in options_map.items()}

    # Iterate multiple passes to handle 4-on-1-line (A -> B -> C -> D) as well as 2x2 grids (A/C, B/D)
    for _ in range(4):
        missing = [l for l in all_letters if l not in texts]
        if not missing:
            break
        changed = False
        # Try splitting each missing letter (from highest/rightmost to lowest or in order) out of an existing earlier option
        for target in missing:
            # Prefer splitting D out of C or B, C out of B or A, B out of A
            candidates = [l for l in reversed(all_letters) if l in texts and l < target]
            pattern = re.compile(rf"\s+(\*)?{target}\s*[\.\)\:]\s+")
            for src in candidates:
                m = pattern.search(texts[src])
                if m and m.start() >= 2:
                    left = texts[src][: m.start()].strip()
                    right = texts[src][m.end() :].strip()
                    if left and right:
                        texts[src] = left
                        texts[target] = right
                        changed = True
                        break
            if changed:
                break
        if not changed:
            break

    return {k: [v] for k, v in texts.items()}


def _split_inline_options(line: str) -> Optional[List[Tuple[str, str, bool]]]:
    """Handle single-line multi-option rows like: 'A. 4 tầng    B. 5 tầng    C. 7 tầng    D. 9 tầng'."""
    matches = list(re.finditer(r"(?:^|\s{2,}|\t)(\*)?([A-D])\s*[\.\)\:]\s+", line))
    if len(matches) < 2:
        return None
    # Verify letters appear in ascending order (A, B, ...)
    letters = [m.group(2) for m in matches]
    if letters[0] not in ("A", "B", "C") or len(set(letters)) != len(letters):
        return None
    out: List[Tuple[str, str, bool]] = []
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(line)
        body = line[start:end].strip()
        out.append((m.group(2), body, bool(m.group(1))))
    return out


def _parse_answer_block(lines: List[str]) -> Dict[int, int]:
    """Parse Vietnamese answer key blocks across pair format, multi-column grids, and parallel number/letter rows."""
    mapping: Dict[int, int] = {}
    if not lines:
        return mapping

    # Pass 1: Detect parallel rows (row of numbers followed by row of A-D letters, common in Word tables)
    i = 0
    used_indices = set()
    while i < len(lines) - 1:
        toks_num = re.findall(r"\b\d{1,4}\b", lines[i])
        letters_in_num_line = re.findall(r"[A-Za-zÀ-ỹ]+", lines[i])
        toks_let = re.findall(r"\b([A-D])\b", lines[i + 1].upper())
        other_in_let_line = re.findall(r"\b[E-Z0-9]+\b", lines[i + 1].upper())
        if (
            len(toks_num) >= 2
            and not letters_in_num_line
            and len(toks_let) == len(toks_num)
            and not other_in_let_line
        ):
            for n_str, l_str in zip(toks_num, toks_let):
                mapping[int(n_str)] = ord(l_str) - ord("A")
            used_indices.add(i)
            used_indices.add(i + 1)
            i += 2
            continue
        i += 1

    # Pass 2: Handle vertical cell-by-cell extraction where numbers and letters alternate
    # e.g. ["1", "A", "2", "C"] or chunks of N numbers followed by N letters
    remaining_lines = [lines[idx] for idx in range(len(lines)) if idx not in used_indices]

    # Try sequential run of pure-number lines followed by pure-letter lines (PyMuPDF table cell dump)
    idx = 0
    still_remaining: List[str] = []
    while idx < len(remaining_lines):
        # Check if a single pure-number line is followed by a single pure A-D line
        if (
            idx + 1 < len(remaining_lines)
            and re.fullmatch(r"(?:Câu\s*)?\d{1,4}[\.\:\-\)]?", remaining_lines[idx], re.IGNORECASE)
            and re.fullmatch(r"[A-D][\.\)]?", remaining_lines[idx + 1].upper())
        ):
            num = int(re.search(r"\d+", remaining_lines[idx]).group(0))
            let = remaining_lines[idx + 1].upper()[0]
            mapping[num] = ord(let) - ord("A")
            idx += 2
            continue

        # Check block of K pure-number lines followed immediately by K pure-letter lines (horizontal table dumped cell-by-cell)
        if re.fullmatch(r"\d{1,4}", remaining_lines[idx]):
            nums: List[int] = []
            j = idx
            while j < len(remaining_lines) and re.fullmatch(r"\d{1,4}", remaining_lines[j]):
                nums.append(int(remaining_lines[j]))
                j += 1
            lets: List[str] = []
            k = j
            while k < len(remaining_lines) and len(lets) < len(nums) and re.fullmatch(r"[A-D]", remaining_lines[k].upper()):
                lets.append(remaining_lines[k].upper())
                k += 1
            if len(nums) >= 2 and len(lets) == len(nums):
                for n_val, l_val in zip(nums, lets):
                    mapping[n_val] = ord(l_val) - ord("A")
                idx = k
                continue

        still_remaining.append(remaining_lines[idx])
        idx += 1

    # Pass 3: Inline pairs like "1.A  2.B  3.C" or "Câu 1: B"
    blob = " ".join(still_remaining)
    for m in ANSWER_PAIR_RE.finditer(blob):
        num = int(m.group(1))
        let = m.group(2).upper()
        if num not in mapping and 1 <= num <= 5000:
            mapping[num] = ord(let) - ord("A")

    return mapping


def parse_vietnamese_mcq_bank(
    styled_lines: List[StyledLine],
    fallback_title: str = "Ngân hàng câu hỏi trắc nghiệm",
) -> ParsedMcqBank:
    """
    Parse Vietnamese MCQ documents (PDF/DOCX/TXT) with Chapters, Questions (Câu 1..N),
    Options (A/B/C/D), and end-of-chapter/end-of-file Answer Key tables (ĐÁP ÁN CHƯƠNG X).
    """
    # Filter out TOC lines & standalone page numbers while keeping structure intact
    # Lines coming from document_parser are already Unicode-NFC cleaned, so avoid redundant regex passes per line
    cleaned: List[StyledLine] = []
    in_toc = False
    for sl in styled_lines:
        txt = sl.text.strip()
        if not txt:
            continue
        if PAGE_NUM_RE.match(txt):
            continue
        if re.fullmatch(r"MỤC\s+LỤC", txt, re.IGNORECASE):
            in_toc = True
            continue
        if TOC_LINE_RE.search(txt):
            in_toc = True
            continue
        if in_toc:
            # Exit TOC once we see the first real question or a non-TOC chapter followed by content
            if QUESTION_START_RE.match(txt):
                in_toc = False
            elif CHAPTER_RE.match(txt) and not TOC_LINE_RE.search(txt):
                # Could be a wrapped TOC line unless followed shortly by non-TOC text
                # We handle wrapped TOC lines below by checking if this chapter ends up having 0 questions
                in_toc = False
            else:
                continue
        cleaned.append(StyledLine(text=txt, is_highlighted=sl.is_highlighted))

    # Infer a clean document title from top lines before first chapter/question
    doc_title = fallback_title
    title_candidates: List[str] = []
    for sl in cleaned[:12]:
        if CHAPTER_RE.match(sl.text) or QUESTION_START_RE.match(sl.text) or ANSWER_SECTION_RE.match(sl.text):
            break
        if len(sl.text) >= 6 and not sl.text.startswith("•") and not re.match(r"^Năm\s+\d{4}$", sl.text, re.IGNORECASE):
            title_candidates.append(sl.text)
    if title_candidates:
        doc_title = join_wrapped_lines(title_candidates[:2])[:140]

    chapters: List[Dict[str, Any]] = []
    current_chapter: Optional[Dict[str, Any]] = None
    questions: List[Dict[str, Any]] = []

    # Active question builder state
    cur_q: Optional[Dict[str, Any]] = None
    cur_opt_letter: Optional[str] = None
    in_answer_section = False
    answer_section_chapter_key: Optional[str] = None
    answer_buffer: List[str] = []

    # Answer key maps: chapter_key (or "__last__") -> {q_num: correct_idx}
    chapter_answer_maps: List[Tuple[Optional[str], Optional[str], Dict[int, int]]] = []

    def ensure_chapter(ch_key: str = "1", title: str = "Nội dung trọng tâm") -> Dict[str, Any]:
        nonlocal current_chapter
        for ch in chapters:
            if ch["chapter_key"] == ch_key and ch["title"] == title:
                current_chapter = ch
                return ch
        ch_id = f"topic_{len(chapters) + 1}"
        ch = {
            "id": ch_id,
            "chapter_key": ch_key,
            "title": _strip_toc_count(title),
            "question_indices": [],
        }
        chapters.append(ch)
        current_chapter = ch
        return ch

    def flush_question() -> None:
        nonlocal cur_q, cur_opt_letter
        if cur_q is None:
            return
        # Recover options merged on 2-column (A/C, B/D or A/B, C/D) or 4-column rows
        cur_q["options_map"] = _recover_merged_options(cur_q["options_map"])
        # Build ordered options list A..D
        opt_letters = sorted(cur_q["options_map"].keys())
        if len(opt_letters) >= 2:
            opts = [join_wrapped_lines(cur_q["options_map"][l]) for l in opt_letters]
            q_text = join_wrapped_lines(cur_q["stem_lines"])
            if q_text and all(o for o in opts):
                correct_idx = cur_q["correct_index"]
                # If no explicit inline answer, check if exactly 1 option was highlighted (bold/red/underlined)
                if correct_idx is None and len(cur_q["highlighted_letters"]) == 1:
                    hl = next(iter(cur_q["highlighted_letters"]))
                    if hl in opt_letters:
                        correct_idx = opt_letters.index(hl)

                ch = cur_q["chapter"]
                q_obj = {
                    "q_num": cur_q["q_num"],
                    "chapter_id": ch["id"],
                    "chapter_key": ch["chapter_key"],
                    "topic_id": ch["id"],
                    "topic_title": ch["title"],
                    "question": q_text,
                    "options": opts[:4],
                    "option_letters": opt_letters[:4],
                    "correct_index": correct_idx,
                    "explanation": cur_q.get("explanation", ""),
                }
                q_idx = len(questions)
                questions.append(q_obj)
                ch["question_indices"].append(q_idx)
        cur_q = None
        cur_opt_letter = None

    def flush_answer_section() -> None:
        nonlocal in_answer_section, answer_section_chapter_key, answer_buffer
        if in_answer_section and answer_buffer:
            parsed_map = _parse_answer_block(answer_buffer)
            if parsed_map:
                target_ch_id = current_chapter["id"] if current_chapter else None
                chapter_answer_maps.append((answer_section_chapter_key, target_ch_id, parsed_map))
        in_answer_section = False
        answer_section_chapter_key = None
        answer_buffer = []

    idx = 0
    n = len(cleaned)
    while idx < n:
        sl = cleaned[idx]
        line = sl.text

        # 1. Check Answer Key Section Header (e.g. "ĐÁP ÁN CHƯƠNG 1")
        m_ans_sec = ANSWER_SECTION_RE.match(line)
        if m_ans_sec and len(line) <= 70:
            flush_question()
            flush_answer_section()
            in_answer_section = True
            answer_section_chapter_key = _roman_or_int(m_ans_sec.group(1))
            idx += 1
            continue

        # 2. Check Chapter Header (e.g. "Chương 1: NHẬP MÔN...")
        m_ch = CHAPTER_RE.match(line)
        if m_ch and not QUESTION_START_RE.match(line) and len(line) <= 180:
            # Make sure it's not inside an option body by checking that no open question lacks options
            flush_question()
            flush_answer_section()
            ch_key = _roman_or_int(m_ch.group(1)) or str(len(chapters) + 1)
            ch_title_parts = [line]
            # Merge wrapped continuation title line if ALL CAPS and short
            while idx + 1 < n:
                nxt = cleaned[idx + 1].text
                if (
                    len(nxt) <= 90
                    and nxt == nxt.upper()
                    and re.search(r"[A-ZÀ-Ỹ]", nxt)
                    and not CHAPTER_RE.match(nxt)
                    and not QUESTION_START_RE.match(nxt)
                    and not ANSWER_SECTION_RE.match(nxt)
                    and not re.match(r"^[IVX]+\.\s+", nxt)
                ):
                    ch_title_parts.append(nxt)
                    idx += 1
                else:
                    break
            ensure_chapter(ch_key, join_wrapped_lines(ch_title_parts))
            idx += 1
            continue

        # 3. Inside Answer Key Section -> collect lines until next Chapter / Question
        if in_answer_section:
            if QUESTION_START_RE.match(line):
                flush_answer_section()
                # fall through to question handler
            else:
                answer_buffer.append(line)
                idx += 1
                continue

        # 4. Check Question Start ("Câu 1: ...")
        m_q = QUESTION_START_RE.match(line)
        if m_q:
            flush_question()
            if current_chapter is None:
                ensure_chapter("1", "Nội dung trọng tâm")
            q_num = int(m_q.group(1))
            stem = m_q.group(2).strip()
            cur_q = {
                "q_num": q_num,
                "chapter": current_chapter,
                "stem_lines": [stem] if stem else [],
                "options_map": {},
                "highlighted_letters": set(),
                "correct_index": None,
                "explanation": "",
            }
            cur_opt_letter = None
            idx += 1
            continue

        # 5. Inside an active Question
        if cur_q is not None:
            # Check inline answer line ("Đáp án: B")
            m_inline_ans = INLINE_ANSWER_RE.match(line)
            if m_inline_ans and len(cur_q["options_map"]) >= 2:
                ans_letter = m_inline_ans.group(1).upper()
                cur_q["correct_index"] = ord(ans_letter) - ord("A")
                extra = (m_inline_ans.group(2) or "").strip(" :.-")
                if extra:
                    cur_q["explanation"] = extra
                idx += 1
                continue

            # Check multi-column inline options ("A. ...   B. ...   C. ...   D. ...")
            inline_opts = _split_inline_options(line)
            if inline_opts:
                for letter, body, starred in inline_opts:
                    cur_q["options_map"][letter] = [body]
                    cur_opt_letter = letter
                    if starred:
                        cur_q["correct_index"] = ord(letter) - ord("A")
                idx += 1
                continue

            # Check single option line ("A. ...")
            m_opt = OPTION_LINE_RE.match(line)
            if m_opt:
                starred = bool(m_opt.group(1))
                letter = m_opt.group(2).upper()
                body = m_opt.group(3).strip()
                # Avoid false-positive "A." inside a sentence before options started unless it's A or next letter
                expected_next = chr(ord("A") + len(cur_q["options_map"]))
                if letter == expected_next or letter in cur_q["options_map"] or (letter == "A" and not cur_q["options_map"]):
                    cur_q["options_map"][letter] = [body]
                    cur_opt_letter = letter
                    if starred:
                        cur_q["correct_index"] = ord(letter) - ord("A")
                    if sl.is_highlighted:
                        cur_q["highlighted_letters"].add(letter)
                    idx += 1
                    continue

            # Stop absorbing if a sub-heading appears AFTER all 4 options are already collected
            if len(cur_q["options_map"]) >= 4 and (
                re.match(r"^[IVX]+\.\s+[A-ZÀ-Ỹ]", line) or re.match(r"^\d+\.\s+[A-ZÀ-Ỹ]", line)
            ):
                flush_question()
                idx += 1
                continue

            # Otherwise continuation line of current option or stem
            if cur_opt_letter is not None:
                cur_q["options_map"][cur_opt_letter].append(line)
                if sl.is_highlighted:
                    cur_q["highlighted_letters"].add(cur_opt_letter)
            else:
                cur_q["stem_lines"].append(line)

        idx += 1

    flush_question()
    flush_answer_section()

    # Apply collected Answer Key tables to parsed questions
    by_chapter_key: Dict[str, List[Dict[str, Any]]] = {}
    by_chapter_id: Dict[str, List[Dict[str, Any]]] = {}
    for q in questions:
        by_chapter_key.setdefault(q["chapter_key"], []).append(q)
        by_chapter_id.setdefault(q["chapter_id"], []).append(q)

    for ch_key, target_ch_id, ans_map in chapter_answer_maps:
        target_qs: List[Dict[str, Any]] = []
        if ch_key and ch_key in by_chapter_key:
            target_qs = by_chapter_key[ch_key]
        elif target_ch_id and target_ch_id in by_chapter_id:
            target_qs = by_chapter_id[target_ch_id]
        else:
            target_qs = questions

        # Map by q_num within target_qs (also fallback to 1-based local index if chapter restarts at 1)
        num_lookup = {q["q_num"]: q for q in target_qs}
        for q_num, ans_idx in ans_map.items():
            q_obj = num_lookup.get(q_num)
            if q_obj is None and 1 <= q_num <= len(target_qs):
                q_obj = target_qs[q_num - 1]
            if q_obj is not None and 0 <= ans_idx < len(q_obj["options"]):
                q_obj["correct_index"] = ans_idx

    # Drop empty chapters (e.g., stray wrapped TOC headings)
    valid_chapters = [ch for ch in chapters if len(ch["question_indices"]) > 0]
    matched_count = sum(1 for q in questions if q["correct_index"] is not None)

    # Clean final question records
    final_questions: List[Dict[str, Any]] = []
    for idx_q, q in enumerate(questions, start=1):
        has_ans = q["correct_index"] is not None
        corr = int(q["correct_index"]) if has_ans else 0
        ans_letter = ["A", "B", "C", "D"][corr] if corr < 4 else "A"
        expl = q.get("explanation") or (
            f"Đáp án chính xác theo bảng đáp án của tài liệu là phương án {ans_letter}: \"{q['options'][corr]}\"."
            if has_ans
            else "Tài liệu gốc chưa đính kèm bảng đáp án cho câu hỏi này (đang tạm chọn phương án đầu tiên — hãy cấu hình Gemini AI để tự động giải đáp án)."
        )
        final_questions.append(
            {
                "id": f"bank_q_{idx_q}",
                "q_num": q["q_num"],
                "topic_id": q["topic_id"],
                "topic_title": q["topic_title"],
                "difficulty": "medium",
                "question": q["question"],
                "options": q["options"],
                "correct_index": corr,
                "has_verified_answer": has_ans,
                "explanation": expl,
                "source_excerpt": f"{q['topic_title']} — Câu {q['q_num']} trong tài liệu gốc",
            }
        )

    is_bank = len(final_questions) >= 5
    return ParsedMcqBank(
        document_title=doc_title,
        chapters=[
            {
                "id": ch["id"],
                "title": ch["title"],
                "available_count": len(ch["question_indices"]),
            }
            for ch in valid_chapters
        ],
        questions=final_questions,
        matched_answers_count=matched_count,
        total_questions=len(final_questions),
        is_mcq_bank=is_bank,
    )
