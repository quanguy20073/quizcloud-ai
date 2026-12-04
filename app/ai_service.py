from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import math
import random
import re
import unicodedata
from typing import Any, Dict, List, Optional

from google import genai

from app.config import Settings, get_settings
from app.document_parser import ParsedDocumentBundle
from app.vietnamese_text import clean_vietnamese_text


BLUEPRINT_TOPICS_SCHEMA: Dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "Mã ngắn không dấu như topic_1, topic_2"},
            "title": {"type": "string", "description": "Tên chủ đề/chương mục kiến thức"},
            "description": {"type": "string", "description": "Mô tả ngắn 1 câu về phạm vi kiến thức"},
            "key_concepts": {
                "type": "array",
                "items": {"type": "string"},
                "description": "3-5 khái niệm/ý trọng tâm ngắn gọn",
            },
            "question_count": {
                "type": "integer",
                "description": "Số câu hỏi trắc nghiệm gợi ý cho chủ đề này (từ 1 đến 15)",
            },
        },
        "required": ["id", "title", "description", "key_concepts", "question_count"],
    },
}

# Fast schema when PyMuPDF/python-docx already extracted clean UTF-8 text (~400 output tokens -> 2-5 seconds!)
BLUEPRINT_FAST_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "document_title": {"type": "string", "description": "Tiêu đề ngắn gọn, chuẩn tiếng Việt của tài liệu"},
        "summary": {"type": "string", "description": "Tóm tắt 2-3 câu về nội dung cốt lõi"},
        "reading_quality_note": {
            "type": "string",
            "description": "1 câu xác nhận chất lượng văn bản tiếng Việt",
        },
        "suggested_duration_minutes": {
            "type": "integer",
            "description": "Thời gian làm bài gợi ý tính bằng phút (ví dụ 10, 15, 20, 30)",
        },
        "topics": BLUEPRINT_TOPICS_SCHEMA,
    },
    "required": [
        "document_title",
        "summary",
        "reading_quality_note",
        "suggested_duration_minutes",
        "topics",
    ],
}

# Vision schema ONLY for scanned PDFs / photos where OCR distillation is needed
BLUEPRINT_VISION_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        **BLUEPRINT_FAST_SCHEMA["properties"],
        "extracted_content": {
            "type": "string",
            "description": "Tóm lược kiến thức cốt lõi bằng Markdown tiếng Việt sạch (định nghĩa, số liệu, công thức, ý chính theo từng mục — gọn trong tối đa 2500 từ để phản hồi nhanh)",
        },
    },
    "required": [*BLUEPRINT_FAST_SCHEMA["required"], "extracted_content"],
}


QUIZ_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "topic_id": {"type": "string", "description": "Đúng mã topic_id trong bố cục người dùng đã chọn"},
                    "topic_title": {"type": "string", "description": "Tên chủ đề tương ứng"},
                    "difficulty": {
                        "type": "string",
                        "enum": ["easy", "medium", "hard"],
                        "description": "easy = Nhận biết, medium = Thông hiểu, hard = Vận dụng",
                    },
                    "question": {"type": "string", "description": "Nội dung câu hỏi trắc nghiệm rõ ràng, chuẩn ngữ pháp tiếng Việt"},
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Đúng 4 phương án trả lời (không ghi tiền tố A./B./C./D.)",
                    },
                    "correct_index": {
                        "type": "integer",
                        "description": "Chỉ số đáp án đúng từ 0 đến 3",
                    },
                    "explanation": {
                        "type": "string",
                        "description": "Giải thích chi tiết, chính xác vì sao đáp án đúng là chính xác (chỉ giải thích đáp án đúng, không phân tích lan man các đáp án sai). Không gọi đáp án bằng chữ cái A/B/C/D.",
                    },
                    "source_excerpt": {
                        "type": "string",
                        "description": "Trích dẫn ngắn hoặc tên chương/mục kiến thức trong tài liệu làm căn cứ",
                    },
                },
                "required": [
                    "topic_id",
                    "topic_title",
                    "difficulty",
                    "question",
                    "options",
                    "correct_index",
                    "explanation",
                    "source_excerpt",
                ],
            },
        }
    },
    "required": ["questions"],
}


ANALYZE_SYSTEM_INSTRUCTION = """Bạn là chuyên gia giáo dục và xử lý tài liệu tiếng Việt với độ chính xác cực cao.
Nhiệm vụ của bạn là đọc thật kỹ tài liệu được cung cấp (PDF, ảnh chụp, Word hoặc văn bản) và tạo ra:
1. Bản trích xuất nội dung kiến thức SẠCH, ĐẦY ĐỦ và CHÍNH XÁC 100% dấu tiếng Việt (Unicode NFC), tuyệt đối không lỗi font, không dính chữ, không bỏ sót số liệu hay công thức. Nếu tài liệu có công thức toán/lý/hóa, viết gọn bằng LaTeX trong dấu `$ ... $`.
2. Gợi ý bố cục kiến thức (Knowledge Blueprint) chia thành 2 đến 7 chủ đề rõ ràng theo mạch tài liệu, kèm các khái niệm cốt lõi và số lượng câu hỏi đề xuất hợp lý (tổng khoảng 10–20 câu tùy độ dài tài liệu).
3. Nếu tài liệu viết bằng tiếng Anh hoặc ngôn ngữ khác, giữ nguyên thuật ngữ chuyên môn cần thiết nhưng trình bày bố cục rõ ràng bằng ngôn ngữ chính của tài liệu (ưu tiên tiếng Việt nếu tài liệu là tiếng Việt).
4. Tuyệt đối trung thực với nội dung tài liệu, không bịa đặt thêm kiến thức bên ngoài."""


GENERATE_SYSTEM_INSTRUCTION = """Bạn là chuyên gia ra đề thi trắc nghiệm tiếng Việt tốc độ cao, chuẩn sư phạm và học thuật.
Quy tắc BẮT BUỘC:
1. Bám sát 100% nội dung tài liệu nguồn, KHÔNG bịa thông tin sai lệch.
2. Sinh ĐÚNG SỐ LƯỢNG câu hỏi cho từng `topic_id` được yêu cầu.
3. Ngôn ngữ rõ ràng, chuẩn ngữ pháp tiếng Việt (Unicode NFC), KHÔNG ghi A./B./C./D. vào đầu phần tử trong `options`.
4. Mỗi câu có ĐÚNG 4 phương án riêng biệt, chỉ 1 đáp án đúng, phân bổ đều vị trí đúng (0, 1, 2, 3).
5. `explanation` CHỈ giải thích vì sao đáp án đúng là chính xác: viết rõ ràng, súc tích, chuẩn kiến thức trong 2–4 câu (in đậm từ khóa cốt lõi bằng **...**), TUYỆT ĐỐI KHÔNG giải thích các đáp án sai và KHÔNG ghi chữ cái A/B/C/D (vì đáp án có thể bị xáo trộn).
6. `source_excerpt` ghi rõ tên mục/chương hoặc trích dẫn ý căn cứ trong tài liệu (8–20 từ).
7. CHỐNG TRÙNG LẶP TUYỆT ĐỐI: Mọi câu hỏi trong đề phải hỏi về các ý/khía cạnh/tình huống KHÁC NHAU; TUYỆT ĐỐI KHÔNG lặp lại hoặc chỉ đổi cách diễn đạt các câu đã có trong danh sách câu hỏi cần tránh hay giữa các câu trong cùng một đề."""


_VI_STOPWORDS = {
    "là", "của", "và", "các", "một", "những", "trong", "được", "có", "nào",
    "sau", "đây", "khi", "về", "cho", "với", "theo", "tại", "như", "câu",
    "hỏi", "đáp", "án", "đúng", "sai", "không", "hay", "hoặc", "từ", "đến",
    "trên", "dưới", "này", "đó", "bằng", "nhất", "hãy", "chọn", "phát",
    "biểu", "nhận", "định", "khẳng", "nêu", "gì", "sao", "vì", "để", "mà",
    "cũng", "đã", "đang", "sẽ", "bị", "do", "bởi", "ra", "vào", "lên", "xuống",
}


def normalize_question_key(text: str) -> str:
    """Normalize a question stem or answer text for reliable Vietnamese duplicate detection."""
    cleaned = unicodedata.normalize("NFC", str(text or "")).lower().strip()
    cleaned = re.sub(r"^(?:câu|bài|question)\s*\d+\s*[\.\:\)\-]?\s*", "", cleaned)
    cleaned = re.sub(r"^\d+\s*[\.\:\)\-]\s*", "", cleaned)
    cleaned = re.sub(r"[^\w\s]", " ", cleaned, flags=re.UNICODE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _question_tokens(text: str) -> set[str]:
    norm = normalize_question_key(text)
    if not norm:
        return set()
    return {tok for tok in norm.split(" ") if len(tok) >= 2 and tok not in _VI_STOPWORDS}


def _extract_correct_answer_text(q: Dict[str, Any]) -> str:
    opts = q.get("options") or []
    try:
        idx = int(q.get("correct_index", -1))
    except (TypeError, ValueError):
        idx = -1
    if 0 <= idx < len(opts):
        return str(opts[idx] or "")
    return ""


class QuestionDeduplicator:
    """Detects exact duplicates, near-duplicates, and same-answer paraphrased duplicates."""

    def __init__(self, initial_questions: Optional[List[Dict[str, Any]]] = None) -> None:
        self.exact_keys: set[str] = set()
        self.entries: List[tuple[set[str], str]] = []
        self.avoid_by_topic: Dict[str, List[str]] = {}
        self.avoid_all: List[str] = []
        if initial_questions:
            for item in initial_questions:
                self.add_question_dict(item)

    def is_duplicate(self, question_text: str, correct_answer: str = "") -> bool:
        key = normalize_question_key(question_text)
        if not key:
            return True
        if key in self.exact_keys:
            return True

        tokens = _question_tokens(question_text)
        ans_key = normalize_question_key(correct_answer)
        if not tokens:
            return False

        for prev_tokens, prev_ans in self.entries:
            if not prev_tokens:
                continue
            inter = len(tokens & prev_tokens)
            if inter == 0:
                continue
            union = len(tokens | prev_tokens)
            jaccard = inter / union if union else 0.0
            min_len = min(len(tokens), len(prev_tokens))
            overlap = inter / min_len if min_len else 0.0

            # Direct near-duplicate wording
            if jaccard >= 0.68:
                return True
            if min_len >= 5 and overlap >= 0.80 and jaccard >= 0.55:
                return True
            # Paraphrased question asking for the exact same answer
            if ans_key and len(ans_key) >= 4 and ans_key == prev_ans and (jaccard >= 0.48 or (min_len >= 4 and overlap >= 0.65)):
                return True
        return False

    def add(self, question_text: str, correct_answer: str = "", topic_id: str = "") -> None:
        key = normalize_question_key(question_text)
        if not key:
            return
        self.exact_keys.add(key)
        tokens = _question_tokens(question_text)
        ans_key = normalize_question_key(correct_answer)
        self.entries.append((tokens, ans_key))

        short_stem = clean_vietnamese_text(str(question_text or "")).strip()
        if len(short_stem) > 110:
            short_stem = short_stem[:107].rstrip() + "…"
        if short_stem:
            self.avoid_all.append(short_stem)
            if topic_id:
                self.avoid_by_topic.setdefault(topic_id, []).append(short_stem)

    def add_question_dict(self, q: Dict[str, Any]) -> None:
        self.add(
            question_text=str(q.get("question") or ""),
            correct_answer=_extract_correct_answer_text(q),
            topic_id=str(q.get("topic_id") or ""),
        )

    def format_avoid_list(self, topic_ids: Optional[List[str]] = None, max_items: int = 60) -> List[str]:
        selected: List[str] = []
        seen_local: set[str] = set()

        def _push(items: List[str]) -> None:
            # Prefer most recent items first while keeping chronological readability
            for s in reversed(items):
                if len(selected) >= max_items:
                    break
                if s not in seen_local:
                    seen_local.add(s)
                    selected.append(s)

        if topic_ids:
            for tid in topic_ids:
                _push(self.avoid_by_topic.get(tid, []))
        if len(selected) < max_items:
            _push(self.avoid_all)
        selected.reverse()
        return selected


def _parse_json_output(raw_text: Optional[str]) -> Dict[str, Any]:
    if not raw_text:
        raise ValueError("AI không trả về dữ liệu. Vui lòng thử lại.")
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def _strip_option_prefix(opt: str) -> str:
    text = clean_vietnamese_text(opt)
    return re.sub(r"^[A-Da-d][\.\)\:\-]\s+", "", text).strip()


def _smart_sample_for_outline(full_text: str, max_chars: int = 24000, window_shift: int = 0) -> str:
    """Sample beginning, shifted middle window, and end so AI explores the full document across sets."""
    if len(full_text) <= max_chars:
        return full_text
    head_len = int(max_chars * 0.36)
    mid_len = int(max_chars * 0.38)
    tail_len = max_chars - head_len - mid_len

    head = full_text[:head_len]
    avail_mid = max(1, len(full_text) - head_len - tail_len - mid_len)
    if window_shift <= 0:
        mid_start = head_len + avail_mid // 2
    else:
        # Cycle middle window cleanly through different slices of long documents
        slot = (window_shift % 5) / 4.0
        mid_start = head_len + int(avail_mid * slot)
    mid = full_text[mid_start : mid_start + mid_len]
    tail = full_text[-tail_len:]
    return f"{head}\n\n[... phần giữa tài liệu ...]\n\n{mid}\n\n[... phần cuối tài liệu ...]\n\n{tail}"


def analyze_document_with_ai(
    bundle: ParsedDocumentBundle,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    cfg = settings or get_settings()
    if not cfg.is_ai_configured:
        raise RuntimeError("Chưa cấu hình GEMINI_API_KEY.")

    client = genai.Client(api_key=cfg.effective_gemini_key)
    needs_vision = bundle.needs_vision_ai or not bundle.local_text_preview.strip()

    if needs_vision:
        prompt_text = (
            "Hãy đọc trực quan tài liệu/ảnh đính kèm và trả về JSON ngắn gọn theo schema:\n"
            "- `document_title`: Tên môn học/tài liệu súc tích.\n"
            "- `summary`: Tóm tắt 2-3 câu mạch lạc.\n"
            "- `reading_quality_note`: 1 câu xác nhận độ rõ nét của chữ/dấu tiếng Việt.\n"
            "- `extracted_content`: Tóm lược kiến thức quan trọng theo từng mục (Markdown sạch, định nghĩa, số liệu, công thức — súc tích dưới 2500 từ).\n"
            "- `topics`: 2 đến 7 chủ đề kiến thức cùng `key_concepts` và `question_count` gợi ý.\n"
            "- `suggested_duration_minutes`: Thời gian làm bài hợp lý (phút)."
        )
        input_parts: Any = list(bundle.input_blocks) + [{"type": "text", "text": prompt_text}]
        schema = BLUEPRINT_VISION_SCHEMA
        model_name = cfg.gemini_vision_model
        timeout_sec = 90.0
    else:
        # Fast path: text is ALREADY extracted cleanly in UTF-8 NFC!
        # Ask fast model ONLY for the ~400-token Knowledge Blueprint (finishes in 2-5 seconds instead of 5 minutes!).
        sampled_text = _smart_sample_for_outline(bundle.local_text_preview, max_chars=24000)
        input_parts = (
            "Hãy đọc nhanh nội dung tài liệu sau và lập Bố cục kiến thức (Knowledge Blueprint) để ra đề trắc nghiệm.\n"
            "Trả về JSON theo đúng schema (KHÔNG cần chép lại toàn bộ văn bản):\n"
            "- `document_title`: Tên tài liệu ngắn gọn, chuẩn tiếng Việt.\n"
            "- `summary`: Tóm tắt 2-3 câu.\n"
            "- `reading_quality_note`: 1 câu xác nhận văn bản rõ ràng.\n"
            "- `topics`: 2 đến 7 chủ đề/chương mục logic kèm `key_concepts` và `question_count` gợi ý.\n"
            "- `suggested_duration_minutes`: Thời gian thi gợi ý (phút).\n\n"
            f"=== TÀI LIỆU ({', '.join(bundle.file_names)}) ===\n{sampled_text}"
        )
        schema = BLUEPRINT_FAST_SCHEMA
        model_name = "gemini-3.5-flash-lite"
        timeout_sec = 45.0

    interaction = client.interactions.create(
        model=model_name,
        input=input_parts,
        system_instruction=ANALYZE_SYSTEM_INSTRUCTION,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": schema,
        },
        store=False,
        timeout=timeout_sec,
    )

    parsed = _parse_json_output(interaction.output_text)
    topics = []
    for idx, t in enumerate(parsed.get("topics") or [], start=1):
        topics.append(
            {
                "id": str(t.get("id") or f"topic_{idx}"),
                "title": clean_vietnamese_text(str(t.get("title") or f"Chủ đề {idx}")),
                "description": clean_vietnamese_text(str(t.get("description") or "")),
                "key_concepts": [clean_vietnamese_text(str(c)) for c in (t.get("key_concepts") or []) if str(c).strip()],
                "question_count": max(1, min(50, int(t.get("question_count") or 3))),
                "enabled": True,
            }
        )

    if not topics:
        topics = [
            {
                "id": "topic_1",
                "title": "Nội dung trọng tâm của tài liệu",
                "description": "Tổng hợp các kiến thức chính trong tài liệu đã tải lên",
                "key_concepts": ["Khái niệm cốt lõi", "Nguyên lý chính", "Ứng dụng"],
                "question_count": 10,
                "enabled": True,
            }
        ]

    quality_notes = list(bundle.quality_notes)
    ai_note = clean_vietnamese_text(str(parsed.get("reading_quality_note") or ""))
    if ai_note:
        quality_notes.append(ai_note)

    total_q = sum(t["question_count"] for t in topics)
    suggested_duration = int(parsed.get("suggested_duration_minutes") or max(10, round(total_q * 1.2)))
    suggested_duration = max(5, min(180, suggested_duration))

    extracted_content = (
        clean_vietnamese_text(str(parsed.get("extracted_content") or ""))
        if needs_vision
        else bundle.local_text_preview[:80000]
    ) or bundle.local_text_preview[:80000]

    return {
        "document_title": clean_vietnamese_text(str(parsed.get("document_title") or bundle.file_names[0])),
        "summary": clean_vietnamese_text(str(parsed.get("summary") or "")),
        "extracted_content": extracted_content,
        "reading_quality_note": " ".join(quality_notes),
        "topics": topics,
        "question_bank": [],
        "suggested_duration_minutes": suggested_duration,
        "source_mode": "ai",
        "is_demo": False,
    }


# ==============================================================================
# STRUCTURED MCQ BANK ENGINE (Ngân hàng câu hỏi trắc nghiệm tiếng Việt có sẵn)
# ==============================================================================

def build_blueprint_from_mcq_bank(bundle: ParsedDocumentBundle) -> Dict[str, Any]:
    """Build a crisp, chapter-accurate Knowledge Blueprint directly from a parsed Vietnamese MCQ bank."""
    bank = bundle.mcq_bank
    assert bank is not None and bank.is_mcq_bank

    chapters = bank.chapters
    total_avail = bank.total_questions
    # Pick a sensible default total exam size (~20-30 questions distributed proportionally by chapter)
    default_total = min(total_avail, 30 if total_avail >= 60 else max(10, min(20, total_avail)))

    topics: List[Dict[str, Any]] = []
    assigned = 0
    for idx, ch in enumerate(chapters):
        avail = int(ch["available_count"])
        if idx == len(chapters) - 1:
            suggested = max(1, min(avail, default_total - assigned))
        else:
            raw_share = round((avail / max(1, total_avail)) * default_total)
            suggested = max(1, min(avail, raw_share))
        assigned += suggested

        # Grab 3 sample question snippets from this chapter as key_concepts preview
        ch_qs = [q for q in bank.questions if q["topic_id"] == ch["id"]]
        sample_concepts = [
            (q["question"][:62] + ("…" if len(q["question"]) > 62 else ""))
            for q in ch_qs[:3]
        ]
        matched_ch = sum(1 for q in ch_qs if q.get("has_verified_answer"))
        topics.append(
            {
                "id": ch["id"],
                "title": ch["title"],
                "description": f"Có sẵn {avail} câu hỏi chuẩn từ tài liệu (đã khớp {matched_ch}/{avail} đáp án).",
                "key_concepts": sample_concepts,
                "question_count": suggested,
                "available_count": avail,
                "enabled": True,
            }
        )

    # Build a clean, readable UTF-8 preview of sample parsed questions so user can verify zero font corruption
    preview_lines = [
        f"=== TỔNG QUAN NGÂN HÀNG CÂU HỎI ĐÃ NHẬN DIỆN ===",
        f"Tổng số câu hỏi tách được: {bank.total_questions} câu ({len(chapters)} chương/phần)",
        f"Số câu đã khớp tự động đáp án từ bảng đáp án: {bank.matched_answers_count}/{bank.total_questions} câu",
        "",
        "--- Một số câu hỏi trích xuất mẫu (kiểm tra chuẩn dấu tiếng Việt) ---",
    ]
    letters = ["A", "B", "C", "D"]
    for ch in chapters[:4]:
        preview_lines.append(f"\n[{ch['title']}] ({ch['available_count']} câu)")
        ch_qs = [q for q in bank.questions if q["topic_id"] == ch["id"]][:2]
        for q in ch_qs:
            ans_str = letters[q["correct_index"]] if q.get("has_verified_answer") and q["correct_index"] < 4 else "Chưa rõ"
            preview_lines.append(f"• Câu {q['q_num']}: {q['question']}")
            for oi, opt in enumerate(q["options"]):
                preview_lines.append(f"   {letters[oi]}. {opt}")
            preview_lines.append(f"   → Đáp án khớp: {ans_str}")

    total_suggested = sum(t["question_count"] for t in topics)
    suggested_duration = max(10, min(180, round(total_suggested * 1.0)))

    return {
        "document_title": bank.document_title,
        "summary": (
            f"Đã phân tích trọn vẹn ngân hàng {bank.total_questions} câu hỏi trắc nghiệm chia thành {len(chapters)} chương/phần "
            f"(đã khớp {bank.matched_answers_count}/{bank.total_questions} đáp án chính xác). "
            "Bạn chỉ cần chọn số câu mong muốn cho từng chương và thời gian thi — hệ thống sẽ bốc câu hỏi chuẩn tiếng Việt ngay lập tức."
        ),
        "extracted_content": "\n".join(preview_lines),
        "reading_quality_note": " ".join(bundle.quality_notes),
        "topics": topics,
        "question_bank": bank.questions,
        "suggested_duration_minutes": suggested_duration,
        "source_mode": "mcq_bank",
        "is_demo": False,
    }


def _deduplicate_bank_questions(question_bank: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Collapse duplicate stems inside an uploaded MCQ bank, preferring verified-answer entries."""
    by_key: Dict[str, Dict[str, Any]] = {}
    ordered_keys: List[str] = []
    for q in question_bank:
        key = normalize_question_key(str(q.get("question") or ""))
        if not key:
            continue
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = q
            ordered_keys.append(key)
        elif not existing.get("has_verified_answer") and q.get("has_verified_answer"):
            by_key[key] = q
    return [by_key[k] for k in ordered_keys]


def sample_batch_quizzes_from_mcq_bank(
    question_bank: List[Dict[str, Any]],
    topics: List[Dict[str, Any]],
    num_sets: int = 1,
    exclude_questions: Optional[List[Dict[str, Any]]] = None,
) -> tuple[List[List[Dict[str, Any]]], str]:
    """
    Create `num_sets` completely non-overlapping (0% duplicate) quizzes from the parsed MCQ bank,
    matching the user's per-topic question counts as closely as mathematically possible and
    strictly prioritizing questions not yet used in existing folder quizzes.
    """
    active_topics = [t for t in topics if t.get("enabled", True) and int(t.get("question_count", 0)) > 0]
    if not active_topics:
        raise ValueError("Cần chọn ít nhất 1 chủ đề/chương có số lượng câu hỏi lớn hơn 0.")

    per_set_total = sum(int(t["question_count"]) for t in active_topics)
    total_needed = per_set_total * num_sets

    # Deduplicate source bank itself so repeated questions in the uploaded file never enter twice
    clean_bank = _deduplicate_bank_questions(question_bank)
    excluded_keys = {
        normalize_question_key(str(item.get("question") or ""))
        for item in (exclude_questions or [])
        if item.get("question")
    }
    excluded_keys.discard("")

    # Pool from enabled topics first; also track full bank fallback
    enabled_ids = {t["id"] for t in active_topics}
    enabled_pool = [q for q in clean_bank if q["topic_id"] in enabled_ids]
    usable_pool = enabled_pool if len(enabled_pool) >= total_needed else list(clean_bank)

    if total_needed > len(usable_pool):
        max_sets = max(1, len(usable_pool) // max(1, per_set_total))
        max_per_set = max(1, len(usable_pool) // max(1, num_sets))
        raise ValueError(
            f"Tài liệu hiện có {len(usable_pool)} câu hỏi duy nhất (sau khi loại câu trùng trong file), không đủ để tạo "
            f"{num_sets} đề × {per_set_total} câu = {total_needed} câu hoàn toàn không trùng lặp. "
            f"Bạn có thể tạo tối đa {max_sets} đề (mỗi đề {per_set_total} câu), hoặc giảm xuống tối đa {max_per_set} câu/đề."
        )

    def _prioritize_pool(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Order: unseen+verified -> unseen+unverified -> previously-used+verified -> previously-used+unverified."""
        fresh_ver = [q for q in items if normalize_question_key(q.get("question", "")) not in excluded_keys and q.get("has_verified_answer")]
        fresh_unv = [q for q in items if normalize_question_key(q.get("question", "")) not in excluded_keys and not q.get("has_verified_answer")]
        used_ver = [q for q in items if normalize_question_key(q.get("question", "")) in excluded_keys and q.get("has_verified_answer")]
        used_unv = [q for q in items if normalize_question_key(q.get("question", "")) in excluded_keys and not q.get("has_verified_answer")]
        random.shuffle(fresh_ver)
        random.shuffle(fresh_unv)
        random.shuffle(used_ver)
        random.shuffle(used_unv)
        return fresh_ver + fresh_unv + used_ver + used_unv

    # Pre-shuffle each topic's pool (prefer unseen + verified answers first)
    topic_pools: Dict[str, List[Dict[str, Any]]] = {}
    for q in clean_bank:
        topic_pools.setdefault(q["topic_id"], []).append(q)
    for tid, items in topic_pools.items():
        topic_pools[tid] = _prioritize_pool(items)

    # Prepare N empty sets
    sets_raw: List[List[tuple[Dict[str, Any], str]]] = [[] for _ in range(num_sets)]
    used_ids: set[str] = set()
    used_stem_keys: set[str] = set()
    shortfall_notes: List[str] = []
    reused_from_folder_count = 0

    def _take_if_unique(item: Dict[str, Any]) -> bool:
        nonlocal reused_from_folder_count
        stem_key = normalize_question_key(str(item.get("question") or ""))
        if item["id"] in used_ids or (stem_key and stem_key in used_stem_keys):
            return False
        used_ids.add(item["id"])
        if stem_key:
            used_stem_keys.add(stem_key)
            if stem_key in excluded_keys:
                reused_from_folder_count += 1
        return True

    # Round-robin draw per topic so every set receives an even share without any overlap
    for t in active_topics:
        tid = t["id"]
        need_per_set = int(t["question_count"])
        pool = [q for q in topic_pools.get(tid, []) if q["id"] not in used_ids]
        total_t_need = need_per_set * num_sets
        if len(pool) < total_t_need:
            shortfall_notes.append(f"{t['title']} (có {len(pool)}/{total_t_need} câu)")
        cursor = 0
        for _round_idx in range(need_per_set):
            for s_idx in range(num_sets):
                while cursor < len(pool):
                    item = pool[cursor]
                    cursor += 1
                    if _take_if_unique(item):
                        sets_raw[s_idx].append((item, clean_vietnamese_text(t["title"])))
                        break

    # Top up any set that fell short from unused questions (preferring enabled chapters + unseen first, zero overlap!)
    remaining_enabled = _prioritize_pool([q for q in enabled_pool if q["id"] not in used_ids])
    remaining_other = _prioritize_pool([q for q in clean_bank if q["id"] not in used_ids and q["topic_id"] not in enabled_ids])
    leftover = remaining_enabled + remaining_other
    left_cursor = 0

    for s_idx in range(num_sets):
        while len(sets_raw[s_idx]) < per_set_total and left_cursor < len(leftover):
            item = leftover[left_cursor]
            left_cursor += 1
            if _take_if_unique(item):
                sets_raw[s_idx].append((item, clean_vietnamese_text(item.get("topic_title", "Kiến thức chung"))))

    # Convert to clean QuizQuestion lists
    final_sets: List[List[Dict[str, Any]]] = []
    for s_items in sets_raw:
        q_list: List[Dict[str, Any]] = []
        for idx_q, (item, display_topic) in enumerate(s_items, start=1):
            q_list.append(
                {
                    "id": f"q_{idx_q}",
                    "topic_id": item["topic_id"],
                    "topic_title": display_topic,
                    "difficulty": item.get("difficulty", "medium"),
                    "question": clean_vietnamese_text(item["question"]),
                    "options": [clean_vietnamese_text(o) for o in item["options"][:4]],
                    "correct_index": int(item.get("correct_index", 0)),
                    "explanation": clean_vietnamese_text(item.get("explanation", "")),
                    "source_excerpt": clean_vietnamese_text(item.get("source_excerpt", display_topic)),
                }
            )
        final_sets.append(q_list)

    notes: List[str] = []
    if shortfall_notes:
        notes.append(
            "Một số chương có ít câu hơn tổng nhu cầu của tất cả các đề ("
            + ", ".join(shortfall_notes[:3])
            + ") nên hệ thống đã bù bằng các câu chưa dùng ở chương khác để đảm bảo 100% không trùng lặp."
        )
    if reused_from_folder_count > 0:
        notes.append(
            f"Lưu ý: Ngân hàng câu hỏi đã dùng hết câu mới chưa xuất hiện trong thư mục nên có {reused_from_folder_count} câu phải lấy lại từ đề cũ trong cùng thư mục (nhưng vẫn 0% trùng giữa các đề mới tạo lần này)."
        )
    return final_sets, " ".join(notes)


def sample_quiz_from_mcq_bank(
    question_bank: List[Dict[str, Any]],
    topics: List[Dict[str, Any]],
    exclude_questions: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Sample exact, non-duplicate, font-clean Vietnamese questions from the parsed MCQ bank per chapter."""
    sets, _ = sample_batch_quizzes_from_mcq_bank(
        question_bank,
        topics,
        num_sets=1,
        exclude_questions=exclude_questions,
    )
    return sets[0]


def sample_per_topic_quizzes_from_mcq_bank(
    question_bank: List[Dict[str, Any]],
    topics: List[Dict[str, Any]],
    exclude_questions: Optional[List[Dict[str, Any]]] = None,
) -> tuple[List[Dict[str, Any]], str]:
    """
    Create 1 dedicated quiz per enabled topic/chapter strictly from THAT chapter's own questions
    (0% cross-chapter mixing, 0% duplicates, prioritizing unseen questions over existing folder quizzes).
    Returns list of {"topic": topic_dict, "questions": [...]} and an optional note.
    """
    active_topics = [t for t in topics if t.get("enabled", True) and int(t.get("question_count", 0)) > 0]
    if not active_topics:
        raise ValueError("Cần bật ít nhất 1 chương/chủ đề có số lượng câu hỏi lớn hơn 0.")

    clean_bank = _deduplicate_bank_questions(question_bank)
    excluded_keys = {
        normalize_question_key(str(item.get("question") or ""))
        for item in (exclude_questions or [])
        if item.get("question")
    }
    excluded_keys.discard("")

    by_topic: Dict[str, List[Dict[str, Any]]] = {}
    for q in clean_bank:
        by_topic.setdefault(str(q.get("topic_id") or ""), []).append(q)

    def _order_chapter_pool(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        fresh_ver = [q for q in items if normalize_question_key(q.get("question", "")) not in excluded_keys and q.get("has_verified_answer")]
        fresh_unv = [q for q in items if normalize_question_key(q.get("question", "")) not in excluded_keys and not q.get("has_verified_answer")]
        used_ver = [q for q in items if normalize_question_key(q.get("question", "")) in excluded_keys and q.get("has_verified_answer")]
        used_unv = [q for q in items if normalize_question_key(q.get("question", "")) in excluded_keys and not q.get("has_verified_answer")]
        random.shuffle(fresh_ver)
        random.shuffle(fresh_unv)
        random.shuffle(used_ver)
        random.shuffle(used_unv)
        return fresh_ver + fresh_unv + used_ver + used_unv

    results: List[Dict[str, Any]] = []
    shortfall_notes: List[str] = []
    reused_count = 0
    used_stems: set[str] = set()

    for t in active_topics:
        tid = str(t["id"])
        display_topic = clean_vietnamese_text(str(t.get("title") or tid))
        need = int(t["question_count"])
        pool = _order_chapter_pool(by_topic.get(tid, []))
        picked: List[Dict[str, Any]] = []
        for item in pool:
            if len(picked) >= need:
                break
            stem_key = normalize_question_key(str(item.get("question") or ""))
            if not stem_key or stem_key in used_stems:
                continue
            used_stems.add(stem_key)
            if stem_key in excluded_keys:
                reused_count += 1
            picked.append(
                {
                    "id": f"q_{len(picked) + 1}",
                    "topic_id": tid,
                    "topic_title": display_topic,
                    "difficulty": item.get("difficulty", "medium"),
                    "question": clean_vietnamese_text(item["question"]),
                    "options": [clean_vietnamese_text(o) for o in item["options"][:4]],
                    "correct_index": int(item.get("correct_index", 0)),
                    "explanation": clean_vietnamese_text(item.get("explanation", "")),
                    "source_excerpt": clean_vietnamese_text(item.get("source_excerpt", display_topic)),
                }
            )
        if not picked:
            shortfall_notes.append(f"{display_topic} (không có câu sẵn)")
            continue
        if len(picked) < need:
            shortfall_notes.append(f"{display_topic} (lấy tối đa {len(picked)}/{need} câu có sẵn)")
        results.append({"topic": t, "questions": picked})

    if not results:
        raise ValueError("Không tìm thấy câu hỏi phù hợp trong các chương đã chọn.")

    notes: List[str] = []
    if shortfall_notes:
        notes.append("Một số chương có ít câu sẵn hơn mức đặt: " + ", ".join(shortfall_notes[:4]) + ".")
    if reused_count > 0:
        notes.append(f"Có {reused_count} câu phải lấy lại từ đề cũ trong cùng thư mục vì chương đã hết câu chưa dùng.")
    return results, " ".join(notes)


def _generate_chunk_with_ai(
    client: genai.Client,
    model_name: str,
    context_text: str,
    title: str,
    chunk_topics: List[Dict[str, Any]],
    difficulty_mix: Dict[str, int],
    custom_instructions: str = "",
    avoid_questions: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    total_q = sum(int(t["question_count"]) for t in chunk_topics)
    easy_n = round(total_q * (difficulty_mix.get("easy", 30) / 100.0))
    hard_n = round(total_q * (difficulty_mix.get("hard", 20) / 100.0))
    medium_n = max(0, total_q - easy_n - hard_n)

    blueprint_lines = []
    for t in chunk_topics:
        concepts = ", ".join((t.get("key_concepts") or [])[:5])
        blueprint_lines.append(
            f"- topic_id: `{t['id']}` | Chủ đề: \"{t['title']}\" | Đúng **{t['question_count']} câu** | Trọng tâm: {concepts}"
        )

    prompt = (
        f"Tên đề: {title}\n"
        f"Tổng số câu BẮT BUỘC: đúng {total_q} câu.\n"
        f"Phân bổ theo chủ đề:\n" + "\n".join(blueprint_lines)
        + f"\nĐộ khó: Nhận biết ~{easy_n}, Thông hiểu ~{medium_n}, Vận dụng ~{hard_n}.\n"
    )
    if custom_instructions.strip():
        prompt += f"Yêu cầu thêm: {clean_vietnamese_text(custom_instructions)}\n"

    if avoid_questions:
        avoid_lines = [f"{i}. {stem}" for i, stem in enumerate(avoid_questions[:70], start=1)]
        prompt += (
            "\n=== CÁC CÂU HỎI ĐÃ TỒN TẠI (TUYỆT ĐỐI KHÔNG TẠO TRÙNG, KHÔNG ĐỔI TỪ NGỮ HỎI LẠI CÙNG Ý) ===\n"
            + "\n".join(avoid_lines)
            + "\nHãy khai thác những chi tiết, ví dụ, so sánh, điều kiện hoặc khía cạnh KHÁC trong tài liệu nguồn.\n"
        )

    prompt += "\n=== TÀI LIỆU NGUỒN ===\n" + context_text

    interaction = client.interactions.create(
        model=model_name,
        input=prompt,
        system_instruction=GENERATE_SYSTEM_INSTRUCTION,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": QUIZ_JSON_SCHEMA,
        },
        store=False,
        timeout=60.0,
    )
    parsed = _parse_json_output(interaction.output_text)
    raw_questions = parsed.get("questions") or []
    topic_map = {t["id"]: t["title"] for t in chunk_topics}
    default_topic = chunk_topics[0]

    normalized: List[Dict[str, Any]] = []
    for idx, q in enumerate(raw_questions, start=1):
        opts = [_strip_option_prefix(str(o)) for o in (q.get("options") or []) if str(o).strip()]
        while len(opts) < 4:
            opts.append(f"Phương án bổ sung {len(opts) + 1}")
        opts = opts[:4]

        correct_idx = int(q.get("correct_index", 0))
        if correct_idx < 0 or correct_idx >= len(opts):
            correct_idx = 0

        tid = str(q.get("topic_id") or default_topic["id"])
        if tid not in topic_map:
            tid = default_topic["id"]

        diff = str(q.get("difficulty") or "medium").lower()
        if diff not in {"easy", "medium", "hard"}:
            diff = "medium"

        normalized.append(
            {
                "id": f"q_{idx}",
                "topic_id": tid,
                "topic_title": clean_vietnamese_text(str(q.get("topic_title") or topic_map[tid])),
                "difficulty": diff,
                "question": clean_vietnamese_text(str(q.get("question") or f"Câu hỏi {idx}")),
                "options": opts,
                "correct_index": correct_idx,
                "explanation": clean_vietnamese_text(str(q.get("explanation") or "")),
                "source_excerpt": clean_vietnamese_text(str(q.get("source_excerpt") or "")),
            }
        )
    return normalized


def _split_topics_into_fast_chunks(active_topics: List[Dict[str, Any]], max_per_chunk: int = 18) -> List[List[Dict[str, Any]]]:
    """Split larger quizzes into balanced ~15-18 question chunks."""
    total_q = sum(int(t["question_count"]) for t in active_topics)
    if total_q <= max_per_chunk:
        return [active_topics]

    chunks: List[List[Dict[str, Any]]] = []
    cur_chunk: List[Dict[str, Any]] = []
    cur_sum = 0

    for t in active_topics:
        rem = int(t["question_count"])
        while rem > 0:
            space = max_per_chunk - cur_sum
            if space <= 0:
                chunks.append(cur_chunk)
                cur_chunk = []
                cur_sum = 0
                space = max_per_chunk
            take = min(rem, space)
            cur_chunk.append({**t, "question_count": take})
            cur_sum += take
            rem -= take
    if cur_chunk:
        chunks.append(cur_chunk)
    return chunks


def _group_chunks_into_disjoint_waves(chunks: List[List[Dict[str, Any]]]) -> List[List[List[Dict[str, Any]]]]:
    """
    Pack chunks into waves where NO two chunks in the same wave share a `topic_id`.
    Different topics still run in parallel for speed, while chunks of the SAME topic
    always run sequentially so later chunks explicitly avoid earlier chunks' questions.
    """
    waves: List[List[List[Dict[str, Any]]]] = []
    wave_topics: List[set[str]] = []
    for chunk in chunks:
        c_tids = {t["id"] for t in chunk}
        placed = False
        for w_idx, used_tids in enumerate(wave_topics):
            if not (c_tids & used_tids):
                waves[w_idx].append(chunk)
                used_tids.update(c_tids)
                placed = True
                break
        if not placed:
            waves.append([chunk])
            wave_topics.append(set(c_tids))
    return waves


def generate_quiz_with_ai(
    extracted_content: str,
    title: str,
    topics: List[Dict[str, Any]],
    difficulty_mix: Dict[str, int],
    custom_instructions: str = "",
    settings: Optional[Settings] = None,
    avoid_questions: Optional[List[Dict[str, Any]]] = None,
    deduplicator: Optional[QuestionDeduplicator] = None,
    window_shift: int = 0,
    max_topup_rounds: int = 2,
) -> List[Dict[str, Any]]:
    cfg = settings or get_settings()
    if not cfg.is_ai_configured:
        raise RuntimeError("Chưa cấu hình GEMINI_API_KEY.")

    active_topics = [t for t in topics if t.get("enabled", True) and int(t.get("question_count", 0)) > 0]
    if not active_topics:
        raise ValueError("Cần chọn ít nhất 1 chủ đề với số lượng câu hỏi lớn hơn 0.")

    total_questions = sum(int(t["question_count"]) for t in active_topics)
    if total_questions > 100:
        raise ValueError("Mỗi lần tạo đề bằng AI tối đa 100 câu hỏi để đảm bảo chất lượng và tốc độ tốt nhất.")

    dedup = deduplicator if deduplicator is not None else QuestionDeduplicator(avoid_questions)
    fast_model = "gemini-3.5-flash-lite"
    context_text = _smart_sample_for_outline(extracted_content, max_chars=28000, window_shift=window_shift)
    chunks = _split_topics_into_fast_chunks(active_topics, max_per_chunk=18)
    waves = _group_chunks_into_disjoint_waves(chunks)

    client = genai.Client(api_key=cfg.effective_gemini_key)
    accepted: List[Dict[str, Any]] = []
    accepted_per_topic: Dict[str, int] = {t["id"]: 0 for t in active_topics}
    target_per_topic: Dict[str, int] = {t["id"]: int(t["question_count"]) for t in active_topics}

    def _absorb(candidates: List[Dict[str, Any]], strict_caps: bool = True) -> int:
        added = 0
        for q in candidates:
            tid = q["topic_id"]
            if strict_caps and tid in target_per_topic and accepted_per_topic[tid] >= target_per_topic[tid]:
                continue
            ans_text = _extract_correct_answer_text(q)
            if dedup.is_duplicate(q["question"], ans_text):
                continue
            dedup.add_question_dict(q)
            accepted.append(q)
            if tid in accepted_per_topic:
                accepted_per_topic[tid] += 1
            added += 1
            if len(accepted) >= total_questions:
                break
        return added

    for w_idx, wave in enumerate(waves):
        if len(wave) == 1:
            c_topics = wave[0]
            avoid_list = dedup.format_avoid_list([t["id"] for t in c_topics], max_items=65)
            c_note = custom_instructions
            if len(waves) > 1:
                c_note = f"{custom_instructions} (Đợt {w_idx + 1}/{len(waves)} — tạo câu hỏi hoàn toàn mới, không trùng ý đợt trước)".strip()
            part = _generate_chunk_with_ai(
                client, fast_model, context_text, title, c_topics, difficulty_mix, c_note, avoid_questions=avoid_list
            )
            _absorb(part, strict_caps=True)
        else:
            # Disjoint topics in this wave can run safely in parallel while avoiding all prior stems
            wave_avoid_snapshots = [
                dedup.format_avoid_list([t["id"] for t in c_topics], max_items=60)
                for c_topics in wave
            ]

            def _run_wave_chunk(item: tuple[int, List[Dict[str, Any]], List[str]]) -> List[Dict[str, Any]]:
                c_idx, c_topics, avoid_snap = item
                c_note = f"{custom_instructions} (Nhóm chủ đề riêng phần {c_idx + 1}/{len(wave)}, không trùng lặp ý)".strip()
                return _generate_chunk_with_ai(
                    client, fast_model, context_text, title, c_topics, difficulty_mix, c_note, avoid_questions=avoid_snap
                )

            with ThreadPoolExecutor(max_workers=min(4, len(wave))) as pool:
                wave_results = list(
                    pool.map(
                        _run_wave_chunk,
                        [(i, wave[i], wave_avoid_snapshots[i]) for i in range(len(wave))],
                    )
                )
            for part in wave_results:
                _absorb(part, strict_caps=True)

    # Targeted deficit top-up: if any duplicates were filtered out, request ONLY the missing count
    for retry_idx in range(max_topup_rounds):
        deficit_topics = [
            {**t, "question_count": target_per_topic[t["id"]] - accepted_per_topic[t["id"]]}
            for t in active_topics
            if target_per_topic[t["id"]] - accepted_per_topic[t["id"]] > 0
        ]
        if not deficit_topics:
            break
        deficit_chunks = _split_topics_into_fast_chunks(deficit_topics, max_per_chunk=18)
        gained_this_round = 0
        for d_chunk in deficit_chunks:
            avoid_list = dedup.format_avoid_list([t["id"] for t in d_chunk], max_items=70)
            retry_note = (
                f"{custom_instructions}\n"
                f"[BỔ SUNG CÂU MỚI LẦN {retry_idx + 1}]: Các câu trùng đã bị loại. Hãy khai thác chi tiết sâu hơn, ví dụ thực tế, tình huống hoặc so sánh CHƯA từng xuất hiện trong danh sách tránh."
            ).strip()
            part = _generate_chunk_with_ai(
                client, fast_model, context_text, title, d_chunk, difficulty_mix, retry_note, avoid_questions=avoid_list
            )
            gained_this_round += _absorb(part, strict_caps=True)
        if gained_this_round == 0:
            break

    # Re-index cleanly q_1..q_N
    for idx, q in enumerate(accepted, start=1):
        q["id"] = f"q_{idx}"

    if not accepted:
        raise ValueError("AI không sinh được câu hỏi mới (không trùng lặp) từ tài liệu. Hãy thử bổ sung thêm nội dung tài liệu hoặc giảm số lượng đề.")

    return accepted


def generate_batch_quizzes_with_ai(
    extracted_content: str,
    title: str,
    topics: List[Dict[str, Any]],
    difficulty_mix: Dict[str, int],
    num_sets: int,
    custom_instructions: str = "",
    settings: Optional[Settings] = None,
    avoid_questions: Optional[List[Dict[str, Any]]] = None,
) -> tuple[List[List[Dict[str, Any]]], str]:
    """
    Generate `num_sets` genuinely distinct AI exam sets sequentially with a shared
    QuestionDeduplicator so Set k explicitly avoids every question from Sets 1..k-1
    and any existing quizzes in the target folder.
    """
    angles = [
        "tập trung vào định nghĩa cốt lõi, bản chất khái niệm và thuật ngữ nền tảng",
        "tập trung vào mối quan hệ nguyên nhân–kết quả, so sánh điểm giống và khác nhau",
        "tập trung vào tình huống vận dụng thực tế, ví dụ minh họa và xử lý bài toán cụ thể",
        "tập trung vào điều kiện áp dụng, quy luật, nguyên tắc và hệ quả quan trọng",
        "tập trung vào câu hỏi phủ định (KHÔNG đúng / ngoại trừ) và nhận diện nhận định sai lệch",
        "tập trung vào phân loại, cấu trúc thành phần, thứ tự quy trình và vai trò từng bước",
        "tập trung vào chi tiết đặc thù, ngoại lệ, giới hạn và mốc/thông số trong tài liệu",
        "tập trung vào liên kết tổng hợp giữa nhiều ý/phần kiến thức trong cùng chủ đề",
        "tập trung vào ý nghĩa, tác động, ưu điểm – hạn chế và tiêu chí đánh giá",
        "tập trung vào các lỗi sai thường gặp, sắc thái phân biệt giữa hai khái niệm dễ nhầm lẫn",
    ]

    active_topics = [t for t in topics if t.get("enabled", True) and int(t.get("question_count", 0)) > 0]
    expected_per_set = sum(int(t["question_count"]) for t in active_topics)

    shared_dedup = QuestionDeduplicator(avoid_questions)
    sets: List[List[Dict[str, Any]]] = []
    shortfall_sets = 0

    for s_idx in range(num_sets):
        angle = angles[s_idx % len(angles)]
        extra = (
            f"{custom_instructions}\n"
            f"[BỘ ĐỀ SỐ {s_idx + 1}/{num_sets}]: Hãy ra các câu hỏi MỚI HOÀN TOÀN theo hướng {angle}. Tuyệt đối không lặp lại câu hỏi hay ý hỏi của các đề trước."
        ).strip()
        qs = generate_quiz_with_ai(
            extracted_content=extracted_content,
            title=f"{title} — Đề số {s_idx + 1:02d}" if num_sets > 1 else title,
            topics=topics,
            difficulty_mix=difficulty_mix,
            custom_instructions=extra,
            settings=settings,
            deduplicator=shared_dedup,
            window_shift=s_idx,
            max_topup_rounds=2,
        )
        if len(qs) < expected_per_set:
            shortfall_sets += 1
        sets.append(qs)

    note = ""
    if shortfall_sets > 0:
        note = (
            f"Hệ thống đã tự động lọc bỏ toàn bộ câu trùng lặp giữa {num_sets} đề; "
            f"do dung lượng tài liệu nguồn có hạn nên có {shortfall_sets} đề ít câu hơn mức yêu cầu để giữ nguyên tắc 0% trùng lặp."
        )
    return sets, note


def _slice_context_for_topic(extracted_content: str, topic: Dict[str, Any], max_chars: int = 24000) -> str:
    """Extract the most relevant section of a long textbook for a specific chapter/topic."""
    if len(extracted_content) <= max_chars:
        return extracted_content
    title = clean_vietnamese_text(str(topic.get("title") or "")).strip()
    low_text = extracted_content.lower()
    anchors: List[str] = []
    if title:
        anchors.append(title.lower())
        # Also try chapter prefix like "chương 3" or "phần 2"
        m_ch = re.match(r"^(chương|phần|bài)\s*\d+", title.lower())
        if m_ch:
            anchors.append(m_ch.group(0))
    for kw in (topic.get("key_concepts") or [])[:4]:
        k = clean_vietnamese_text(str(kw)).strip().lower()
        if len(k) >= 4:
            anchors.append(k)

    for anchor in anchors:
        pos = low_text.find(anchor)
        if pos >= 0:
            start = max(0, pos - 1800)
            end = min(len(extracted_content), start + max_chars)
            return extracted_content[start:end]
    return _smart_sample_for_outline(extracted_content, max_chars=max_chars)


def generate_per_topic_quizzes_with_ai(
    extracted_content: str,
    title: str,
    topics: List[Dict[str, Any]],
    difficulty_mix: Dict[str, int],
    custom_instructions: str = "",
    settings: Optional[Settings] = None,
    avoid_questions: Optional[List[Dict[str, Any]]] = None,
) -> tuple[List[Dict[str, Any]], str]:
    """
    Create 1 dedicated AI quiz per enabled chapter/topic (e.g. 7 chapters -> 7 separate quizzes).
    Each quiz focuses 100% on its assigned chapter while sharing a QuestionDeduplicator to guarantee 0% overlap.
    Returns list of {"topic": topic_dict, "questions": [...]} and an optional note.
    """
    active_topics = [t for t in topics if t.get("enabled", True) and int(t.get("question_count", 0)) > 0]
    if not active_topics:
        raise ValueError("Cần bật ít nhất 1 chương/chủ đề có số lượng câu hỏi lớn hơn 0.")
    if len(active_topics) > 15:
        raise ValueError("Chế độ AI tạo từng đề theo chương hỗ trợ tối đa 15 chương/lần để đảm bảo tốc độ và chất lượng.")

    shared_dedup = QuestionDeduplicator(avoid_questions)
    results: List[Dict[str, Any]] = []
    shortfall_topics: List[str] = []

    for idx, t in enumerate(active_topics):
        t_title = clean_vietnamese_text(str(t.get("title") or f"Chương {idx + 1}")).strip()
        need = int(t["question_count"])
        topic_context = _slice_context_for_topic(extracted_content, t, max_chars=26000)
        extra = (
            f"{custom_instructions}\n"
            f"[ĐỀ RIÊNG CHƯƠNG/CHỦ ĐỀ {idx + 1}/{len(active_topics)} — \"{t_title}\"]: "
            f"TẤT CẢ {need} câu hỏi trong đề này PHẢI tập trung 100% vào kiến thức của chủ đề \"{t_title}\", "
            "KHÔNG lấy câu hỏi từ các chương/chủ đề khác."
        ).strip()
        qs = generate_quiz_with_ai(
            extracted_content=topic_context,
            title=f"{title} — {t_title}" if title and title.lower() not in t_title.lower() else t_title,
            topics=[t],
            difficulty_mix=difficulty_mix,
            custom_instructions=extra,
            settings=settings,
            deduplicator=shared_dedup,
            window_shift=idx,
            max_topup_rounds=2,
        )
        if len(qs) < need:
            shortfall_topics.append(f"{t_title} ({len(qs)}/{need} câu)")
        results.append({"topic": t, "questions": qs})

    note = ""
    if shortfall_topics:
        note = (
            "Một số chương có nội dung ngắn nên AI tạo ít câu hơn mức yêu cầu để đảm bảo 0% trùng lặp: "
            + ", ".join(shortfall_topics[:4])
            + "."
        )
    return results, note


# ==============================================================================
# DEMO MODE (Cho phép trải nghiệm toàn bộ web ngay cả khi chưa nhập GEMINI_API_KEY)
# ==============================================================================

SAMPLE_DOCUMENT_TITLE = "Tổng quan Trí tuệ Nhân tạo & Mạng Máy tính (Tài liệu mẫu)"
SAMPLE_DOCUMENT_CONTENT = """# Phần 1: Cơ sở Trí tuệ Nhân tạo & Học máy
- Trí tuệ Nhân tạo (AI) là lĩnh vực khoa học máy tính tập trung xây dựng hệ thống có khả năng thực hiện các tác vụ đòi hỏi trí thông minh con người như nhận diện ngôn ngữ, hình ảnh và ra quyết định.
- Học có giám sát (Supervised Learning) huấn luyện mô hình trên tập dữ liệu đã được gắn nhãn sẵn đầu ra (ví dụ: phân loại thư rác, dự đoán giá nhà).
- Học không giám sát (Unsupervised Learning) tìm cấu trúc ẩn trong dữ liệu chưa gắn nhãn (ví dụ: phân cụm khách hàng bằng K-Means, giảm chiều dữ liệu bằng PCA).
- Quá khớp (Overfitting) xảy ra khi mô hình học thuộc nhiễu trong tập huấn luyện khiến độ chính xác trên tập huấn luyện rất cao nhưng kém trên dữ liệu mới.

# Phần 2: Kiến trúc Mạng Máy tính & Giao thức Internet
- Mô hình OSI gồm 7 tầng: Vật lý (Physical), Liên kết dữ liệu (Data Link), Mạng (Network), Giao vận (Transport), Phiên (Session), Trình diễn (Presentation) và Ứng dụng (Application).
- Giao thức TCP đảm bảo truyền dữ liệu tin cậy, đúng thứ tự nhờ cơ chế bắt tay 3 bước (3-way handshake) và gửi lại gói tin bị mất; trong khi UDP truyền nhanh không kết nối, phù hợp cho phát video trực tiếp và gọi thoại.
- Giao thức HTTPS sử dụng mã hóa TLS/SSL bên trên HTTP nhằm bảo vệ tính bí mật và toàn vẹn của dữ liệu giữa trình duyệt và máy chủ.
- Hệ thống tên miền DNS chuyển đổi tên miền dễ nhớ (như `example.com`) sang địa chỉ IP mà máy tính dùng để định tuyến.

# Phần 3: Bảo mật Web & Cơ sở dữ liệu Đám mây
- SQL Injection là lỗ hổng bảo mật khi dữ liệu đầu vào từ người dùng bị nối trực tiếp vào câu truy vấn SQL; cách phòng chống chuẩn là dùng Prepared Statements (truy vấn tham số hóa).
- Nguyên tắc lưu trữ đám mây giúp dữ liệu được đồng bộ hóa tập trung trên máy chủ từ xa, đảm bảo người dùng làm mới trang (F5) hoặc đổi thiết bị vẫn không bị mất tiến độ.
- Cơ chế định danh kết hợp Token trình duyệt + địa chỉ IP + mã khôi phục cá nhân giúp tránh nhầm lẫn khi nhiều người dùng chung một mạng Wi-Fi (NAT)."""


DEMO_QUESTION_BANK: List[Dict[str, Any]] = [
    {
        "topic_id": "topic_1",
        "topic_title": "Cơ sở Trí tuệ Nhân tạo & Học máy",
        "difficulty": "easy",
        "question": "Đặc điểm cốt lõi của Học có giám sát (Supervised Learning) là gì?",
        "options": [
            "Huấn luyện mô hình trên tập dữ liệu đã được gắn nhãn sẵn đầu ra",
            "Chỉ sử dụng dữ liệu chưa gắn nhãn để tự phân cụm",
            "Không cần dữ liệu huấn luyện mà chỉ dùng luật cứng",
            "Tối ưu hóa phần thưởng thông qua thử và sai mà không có nhãn",
        ],
        "correct_index": 0,
        "explanation": "Theo tài liệu, Học có giám sát huấn luyện mô hình dựa trên tập dữ liệu đã được gắn nhãn sẵn đầu ra, ví dụ phân loại thư rác hoặc dự đoán giá nhà.",
        "source_excerpt": "Phần 1: Học có giám sát (Supervised Learning)",
    },
    {
        "topic_id": "topic_1",
        "topic_title": "Cơ sở Trí tuệ Nhân tạo & Học máy",
        "difficulty": "medium",
        "question": "Hiện tượng Quá khớp (Overfitting) trong học máy biểu hiện như thế nào?",
        "options": [
            "Mô hình có độ chính xác thấp trên cả tập huấn luyện lẫn tập kiểm thử",
            "Mô hình học thuộc cả nhiễu trong tập huấn luyện nên dự đoán rất tốt trên tập train nhưng kém trên dữ liệu mới",
            "Mô hình huấn luyện quá nhanh và không hội tụ",
            "Dữ liệu đầu vào bị thiếu nhãn nên không thể phân cụm",
        ],
        "correct_index": 1,
        "explanation": "Overfitting xảy ra khi mô hình học quá khớp vào nhiễu của tập huấn luyện, dẫn đến khả năng tổng quát hóa kém trên dữ liệu mới.",
        "source_excerpt": "Phần 1: Quá khớp (Overfitting)",
    },
    {
        "topic_id": "topic_1",
        "topic_title": "Cơ sở Trí tuệ Nhân tạo & Học máy",
        "difficulty": "medium",
        "question": "Thuật toán nào sau đây thuộc nhóm Học không giám sát (Unsupervised Learning) được nhắc tới trong tài liệu?",
        "options": [
            "Hồi quy tuyến tính dự đoán giá nhà",
            "Phân loại thư rác có gắn nhãn",
            "Phân cụm khách hàng bằng K-Means và giảm chiều bằng PCA",
            "Bắt tay 3 bước TCP",
        ],
        "correct_index": 2,
        "explanation": "Tài liệu nêu rõ K-Means (phân cụm khách hàng) và PCA (giảm chiều dữ liệu) là ví dụ điển hình của Học không giám sát.",
        "source_excerpt": "Phần 1: Học không giám sát (Unsupervised Learning)",
    },
    {
        "topic_id": "topic_1",
        "topic_title": "Cơ sở Trí tuệ Nhân tạo & Học máy",
        "difficulty": "hard",
        "question": "Một hệ thống dự đoán điểm thi đạt 99% độ chính xác trên bộ dữ liệu cũ nhưng chỉ đạt 54% khi gặp đề mới. Vấn đề nào nhiều khả năng đang xảy ra nhất?",
        "options": [
            "Thiếu mã hóa TLS/SSL",
            "Phân giải tên miền DNS bị chậm",
            "Mô hình bị Quá khớp (Overfitting)",
            "Chuyển đổi từ học có giám sát sang UDP",
        ],
        "correct_index": 2,
        "explanation": "Chênh lệch lớn giữa kết quả rất cao trên dữ liệu huấn luyện (99%) và kết quả kém trên dữ liệu mới (54%) là dấu hiệu kinh điển của Overfitting.",
        "source_excerpt": "Phần 1: Quá khớp (Overfitting)",
    },
    {
        "topic_id": "topic_2",
        "topic_title": "Kiến trúc Mạng Máy tính & Giao thức Internet",
        "difficulty": "easy",
        "question": "Mô hình tham chiếu OSI bao gồm bao nhiêu tầng?",
        "options": ["4 tầng", "5 tầng", "7 tầng", "9 tầng"],
        "correct_index": 2,
        "explanation": "Mô hình OSI gồm 7 tầng từ Vật lý (Physical) đến Ứng dụng (Application).",
        "source_excerpt": "Phần 2: Mô hình OSI",
    },
    {
        "topic_id": "topic_2",
        "topic_title": "Kiến trúc Mạng Máy tính & Giao thức Internet",
        "difficulty": "medium",
        "question": "Vì sao phát video trực tiếp hoặc gọi thoại thường ưu tiên giao thức UDP thay vì TCP?",
        "options": [
            "UDP có cơ chế bắt tay 3 bước an toàn hơn TCP",
            "UDP truyền nhanh, không cần thiết lập kết nối và không bị trễ do gửi lại gói tin như TCP",
            "UDP tự động mã hóa dữ liệu bằng TLS/SSL",
            "UDP có thể thay thế hoàn toàn hệ thống DNS",
        ],
        "correct_index": 1,
        "explanation": "UDP truyền nhanh không kết nối nên giảm độ trễ, phù hợp cho ứng dụng thời gian thực như phát video trực tiếp và gọi thoại.",
        "source_excerpt": "Phần 2: So sánh TCP và UDP",
    },
    {
        "topic_id": "topic_2",
        "topic_title": "Kiến trúc Mạng Máy tính & Giao thức Internet",
        "difficulty": "easy",
        "question": "Chức năng chính của hệ thống tên miền DNS là gì?",
        "options": [
            "Mã hóa mật khẩu người dùng trước khi lưu vào cơ sở dữ liệu",
            "Chuyển đổi tên miền dễ nhớ thành địa chỉ IP để máy tính định tuyến",
            "Nén hình ảnh trước khi gửi qua trình duyệt",
            "Tạo câu hỏi trắc nghiệm từ file PDF",
        ],
        "correct_index": 1,
        "explanation": "DNS ánh xạ tên miền thân thiện với con người (như example.com) sang địa chỉ IP mà hệ thống mạng sử dụng để định tuyến.",
        "source_excerpt": "Phần 2: Hệ thống tên miền DNS",
    },
    {
        "topic_id": "topic_2",
        "topic_title": "Kiến trúc Mạng Máy tính & Giao thức Internet",
        "difficulty": "hard",
        "question": "Giao thức HTTPS giúp bảo vệ dữ liệu truyền giữa trình duyệt và máy chủ nhờ lớp công nghệ nào?",
        "options": [
            "Mã hóa TLS/SSL đặt bên trên giao thức HTTP",
            "Cơ chế phân cụm K-Means trên gói tin",
            "Tầng Vật lý của mô hình OSI tự ẩn địa chỉ IP",
            "Lưu trữ tạm thời trong bộ nhớ đệm trình duyệt",
        ],
        "correct_index": 0,
        "explanation": "HTTPS kết hợp HTTP với lớp mã hóa TLS/SSL để đảm bảo tính bí mật và tính toàn vẹn của dữ liệu truyền trên mạng.",
        "source_excerpt": "Phần 2: Giao thức HTTPS",
    },
    {
        "topic_id": "topic_3",
        "topic_title": "Bảo mật Web & Cơ sở dữ liệu Đám mây",
        "difficulty": "medium",
        "question": "Biện pháp chuẩn để phòng chống lỗ hổng SQL Injection được nêu trong tài liệu là gì?",
        "options": [
            "Tắt kết nối HTTPS khi truy vấn",
            "Sử dụng Prepared Statements (truy vấn tham số hóa) thay vì nối chuỗi đầu vào trực tiếp",
            "Chỉ cho phép truy cập từ một địa chỉ IP duy nhất",
            "Chuyển toàn bộ dữ liệu sang file văn bản thuần",
        ],
        "correct_index": 1,
        "explanation": "Prepared Statements tách biệt hoàn toàn cấu trúc câu lệnh SQL với dữ liệu người dùng nhập vào, ngăn chặn tấn công SQL Injection.",
        "source_excerpt": "Phần 3: Phòng chống SQL Injection",
    },
    {
        "topic_id": "topic_3",
        "topic_title": "Bảo mật Web & Cơ sở dữ liệu Đám mây",
        "difficulty": "medium",
        "question": "Vì sao cơ chế định danh kết hợp Token trình duyệt + IP + Mã khôi phục ưu việt hơn việc chỉ dùng địa chỉ IP?",
        "options": [
            "Vì giúp tránh nhận nhầm nhiều người dùng chung một mạng Wi-Fi (NAT) và vẫn khôi phục được dữ liệu khi đổi mạng",
            "Vì địa chỉ IP không bao giờ thay đổi trên mạng di động 4G/5G",
            "Vì không cần lưu dữ liệu trên máy chủ đám mây",
            "Vì tự động tăng tốc độ truyền tải UDP",
        ],
        "correct_index": 0,
        "explanation": "Khi nhiều người dùng chung một Wi-Fi (NAT), họ có cùng IP công cộng; kết hợp Token trình duyệt và Mã khôi phục giúp tách biệt từng người và lấy lại dữ liệu khi đổi mạng.",
        "source_excerpt": "Phần 3: Cơ chế định danh kết hợp",
    },
    {
        "topic_id": "topic_3",
        "topic_title": "Bảo mật Web & Cơ sở dữ liệu Đám mây",
        "difficulty": "easy",
        "question": "Lợi ích trực tiếp của việc tự động lưu tiến độ làm bài lên cơ sở dữ liệu đám mây là gì?",
        "options": [
            "Làm giảm độ phân giải của tài liệu PDF",
            "Người dùng làm mới trang (F5) hoặc đổi thiết bị vẫn không bị mất đáp án và dữ liệu",
            "Loại bỏ nhu cầu sử dụng giao thức mạng",
            "Tự động đổi tên miền DNS sau mỗi phút",
        ],
        "correct_index": 1,
        "explanation": "Đồng bộ dữ liệu lên đám mây giúp mọi thư mục, bộ đề và tiến độ làm bài được bảo toàn ngay cả khi refresh trang hoặc chuyển thiết bị.",
        "source_excerpt": "Phần 3: Nguyên tắc lưu trữ đám mây",
    },
    {
        "topic_id": "topic_3",
        "topic_title": "Bảo mật Web & Cơ sở dữ liệu Đám mây",
        "difficulty": "hard",
        "question": "Hai sinh viên ngồi chung thư viện dùng cùng mạng Wi-Fi truy cập một ứng dụng web học tập. Cơ chế nào giúp thư mục đề thi của hai bạn không bị trộn lẫn?",
        "options": [
            "Chỉ kiểm tra địa chỉ IP công cộng giống nhau",
            "Cấp Token trình duyệt riêng cho từng máy kết hợp Mã khôi phục cá nhân trên đám mây",
            "Lưu toàn bộ câu hỏi vào file ảnh PNG",
            "Chuyển từ giao thức TCP sang mô hình 4 tầng",
        ],
        "correct_index": 1,
        "explanation": "Token riêng trên từng trình duyệt kết hợp Mã khôi phục cá nhân giúp phân biệt chính xác từng người dù họ chia sẻ chung một địa chỉ IP Wi-Fi.",
        "source_excerpt": "Phần 3: Cơ chế định danh kết hợp",
    },
]


def demo_analyze_sample() -> Dict[str, Any]:
    return {
        "document_title": SAMPLE_DOCUMENT_TITLE,
        "summary": (
            "Tài liệu mẫu tổng hợp 3 mảng kiến thức trọng tâm: Cơ sở Trí tuệ Nhân tạo & Học máy, "
            "Kiến trúc Mạng Máy tính & Giao thức Internet, và Bảo mật Web cùng Lưu trữ Đám mây."
        ),
        "extracted_content": SAMPLE_DOCUMENT_CONTENT,
        "reading_quality_note": (
            "Chế độ dùng thử (Demo): Đã tải tài liệu mẫu tiếng Việt chuẩn UTF-8 NFC. "
            "Hãy thêm GEMINI_API_KEY trong file .env để AI đọc trực tiếp mọi file PDF, ảnh chụp và Word của bạn."
        ),
        "topics": [
            {
                "id": "topic_1",
                "title": "Cơ sở Trí tuệ Nhân tạo & Học máy",
                "description": "Khái niệm AI, Học có giám sát, Học không giám sát và hiện tượng Overfitting",
                "key_concepts": ["Supervised Learning", "Unsupervised Learning", "K-Means & PCA", "Overfitting"],
                "question_count": 4,
                "enabled": True,
            },
            {
                "id": "topic_2",
                "title": "Kiến trúc Mạng Máy tính & Giao thức Internet",
                "description": "Mô hình OSI 7 tầng, so sánh TCP/UDP, HTTPS và hệ thống tên miền DNS",
                "key_concepts": ["Mô hình OSI", "TCP vs UDP", "HTTPS / TLS", "DNS"],
                "question_count": 4,
                "enabled": True,
            },
            {
                "id": "topic_3",
                "title": "Bảo mật Web & Cơ sở dữ liệu Đám mây",
                "description": "Phòng chống SQL Injection, đồng bộ đám mây và định danh đa thiết bị chống trùng IP",
                "key_concepts": ["SQL Injection", "Prepared Statements", "Cloud Sync", "Token + IP + Mã khôi phục"],
                "question_count": 4,
                "enabled": True,
            },
        ],
        "question_bank": [],
        "suggested_duration_minutes": 15,
        "source_mode": "demo",
        "is_demo": True,
    }


def demo_analyze_uploaded_bundle(bundle: ParsedDocumentBundle) -> Dict[str, Any]:
    """Fallback analyzer when user uploads a real file without GEMINI_API_KEY configured yet."""
    text = bundle.local_text_preview.strip()
    if not text:
        # Scanned PDF or image requires real Gemini Vision API
        return {
            "document_title": bundle.file_names[0],
            "summary": (
                "File bạn tải lên là ảnh chụp hoặc PDF dạng scan. Để AI nhìn và nhận diện chính xác từng dòng chữ "
                "không lỗi font, hãy cấu hình GEMINI_API_KEY miễn phí (chỉ mất 1 phút). "
                "Hiện tại hệ thống đang tạo bố cục mẫu để bạn xem trước giao diện."
            ),
            "extracted_content": SAMPLE_DOCUMENT_CONTENT,
            "reading_quality_note": (
                "Chế độ dùng thử (chưa có GEMINI_API_KEY): File ảnh/PDF scan cần Gemini AI để đọc trực quan. "
                + " ".join(bundle.quality_notes)
            ),
            "topics": demo_analyze_sample()["topics"],
            "suggested_duration_minutes": 15,
            "is_demo": True,
        }

    # Split real uploaded text into clean sections by headings or chunks
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    sections: List[Dict[str, Any]] = []
    current_title = f"Phần 1: {lines[0][:60]}" if lines else "Nội dung chính"
    current_lines: List[str] = []

    for ln in lines:
        is_heading = (
            ln.startswith("#")
            or re.match(r"^(Chương|Phần|Bài|Mục|CHƯƠNG|PHẦN|BÀI|[IVX]+\.|[0-9]+\.)\s+", ln)
        ) and len(ln) <= 95
        if is_heading and current_lines:
            sections.append({"title": re.sub(r"^#+\s*", "", current_title).strip(), "lines": current_lines})
            current_title = re.sub(r"^#+\s*", "", ln).strip()
            current_lines = []
        else:
            current_lines.append(ln)
    if current_lines:
        sections.append({"title": re.sub(r"^#+\s*", "", current_title).strip(), "lines": current_lines})

    # Ensure 2-5 nice topics
    if len(sections) == 1 and len(lines) >= 6:
        chunk_size = max(3, math.ceil(len(lines) / 3))
        sections = [
            {"title": f"Phần {i + 1}: Kiến thức trọng tâm", "lines": lines[i * chunk_size : (i + 1) * chunk_size]}
            for i in range(math.ceil(len(lines) / chunk_size))
        ][:4]

    topics = []
    for idx, sec in enumerate(sections[:6], start=1):
        sec_text = " ".join(sec["lines"])
        sentences = [s.strip() for s in re.split(r"(?<=[\.\!\?])\s+", sec_text) if len(s.strip()) > 20]
        concepts = [s[:48] + ("…" if len(s) > 48 else "") for s in sentences[:4]] or [sec["title"]]
        topics.append(
            {
                "id": f"topic_{idx}",
                "title": sec["title"] or f"Chủ đề {idx}",
                "description": (sentences[0][:120] if sentences else sec_text[:120]),
                "key_concepts": concepts,
                "question_count": 3,
                "enabled": True,
            }
        )

    total_q = sum(t["question_count"] for t in topics)
    return {
        "document_title": clean_vietnamese_text(bundle.file_names[0].rsplit(".", 1)[0]),
        "summary": f"Đã trích xuất {len(lines)} dòng văn bản chuẩn UTF-8 NFC từ {', '.join(bundle.file_names)} và chia thành {len(topics)} phần kiến thức.",
        "extracted_content": text[:30000],
        "reading_quality_note": (
            "Chế độ dùng thử (chưa cấu hình GEMINI_API_KEY): Văn bản từ file đã được đọc sạch chuẩn UTF-8 NFC. "
            "Thêm GEMINI_API_KEY để AI sinh câu hỏi trắc nghiệm chuyên sâu theo đúng nội dung của bạn. "
            + " ".join(bundle.quality_notes)
        ),
        "topics": topics,
        "suggested_duration_minutes": max(10, total_q),
        "is_demo": True,
    }


def demo_generate_quiz(
    extracted_content: str,
    topics: List[Dict[str, Any]],
    set_offset: int = 0,
) -> List[Dict[str, Any]]:
    """Generate clean Vietnamese demo questions strictly respecting user's topic counts."""
    active_topics = [t for t in topics if t.get("enabled", True) and int(t.get("question_count", 0)) > 0]
    if not active_topics:
        raise ValueError("Cần chọn ít nhất 1 chủ đề có số câu hỏi lớn hơn 0.")

    # Check if this is the built-in sample document
    is_builtin_sample = "Học có giám sát (Supervised Learning)" in extracted_content and "Mô hình OSI gồm 7 tầng" in extracted_content
    results: List[Dict[str, Any]] = []
    q_counter = 1

    if is_builtin_sample:
        by_topic: Dict[str, List[Dict[str, Any]]] = {}
        for item in DEMO_QUESTION_BANK:
            by_topic.setdefault(item["topic_id"], []).append(item)

        for t in active_topics:
            need = int(t["question_count"])
            pool = by_topic.get(t["id"]) or DEMO_QUESTION_BANK
            start_pos = (set_offset * need) % max(1, len(pool))
            for i in range(need):
                abs_idx = set_offset * need + i
                base = dict(pool[(start_pos + i) % len(pool)])
                suffix = f" (Biến thể #{abs_idx // len(pool) + 1})" if abs_idx >= len(pool) else ""
                results.append(
                    {
                        "id": f"q_{q_counter}",
                        "topic_id": t["id"],
                        "topic_title": t["title"],
                        "difficulty": base["difficulty"],
                        "question": base["question"] + suffix,
                        "options": list(base["options"]),
                        "correct_index": base["correct_index"],
                        "explanation": base["explanation"],
                        "source_excerpt": base["source_excerpt"],
                    }
                )
                q_counter += 1
        return results

    # Build text-grounded demo questions from user's uploaded document sentences
    raw_sentences = [
        clean_vietnamese_text(s)
        for s in re.split(r"(?<=[\.\!\?\n])\s+", extracted_content)
        if 25 <= len(s.strip()) <= 240 and not s.strip().startswith("#") and not s.strip().startswith("|")
    ]
    if not raw_sentences:
        raw_sentences = [
            "Nội dung tài liệu trình bày các khái niệm nền tảng và nguyên lý cốt lõi của môn học.",
            "Việc tổ chức kiến thức theo bố cục giúp ôn tập hiệu quả và bám sát trọng tâm.",
            "Kiểm tra trắc nghiệm định kỳ giúp ghi nhớ sâu và phát hiện sớm phần kiến thức còn hổng.",
        ]

    diffs = ["easy", "medium", "hard"]
    total_per_set = sum(int(t["question_count"]) for t in active_topics)
    sent_idx = set_offset * total_per_set
    for t in active_topics:
        need = int(t["question_count"])
        for i in range(need):
            fact = raw_sentences[sent_idx % len(raw_sentences)]
            sent_idx += 1
            distractors = [
                f"Nhận định trái ngược với nội dung đã trình bày trong mục {t['title']}",
                "Khái niệm này hoàn toàn không được đề cập và không liên quan đến tài liệu nguồn",
                "Chỉ áp dụng khi bỏ qua toàn bộ điều kiện cơ bản của chủ đề này",
            ]
            correct_pos = (q_counter - 1) % 4
            options = distractors[:]
            options.insert(correct_pos, fact)
            results.append(
                {
                    "id": f"q_{q_counter}",
                    "topic_id": t["id"],
                    "topic_title": t["title"],
                    "difficulty": diffs[i % 3],
                    "question": f"[Chế độ dùng thử] Theo tài liệu trong phần \"{t['title']}\", phát biểu nào sau đây là chính xác? (Ý #{sent_idx})",
                    "options": options,
                    "correct_index": correct_pos,
                    "explanation": f"Tài liệu gốc nêu rõ: \"{fact}\". (Hãy thêm GEMINI_API_KEY vào .env để AI tạo câu hỏi trắc nghiệm chuyên sâu hơn.)",
                    "source_excerpt": t["title"],
                }
            )
            q_counter += 1
    return results


# ==============================================================================
# AI EXPLANATION ENGINE (Giải thích chi tiết từng câu & hàng loạt + RAG giáo trình)
# ==============================================================================

EXPLAIN_SINGLE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "explanation": {
            "type": "string",
            "description": "Lời giải thích chi tiết, chính xác vì sao đáp án đúng là chính xác (CHỈ giải thích đáp án đúng, không phân tích các phương án sai)",
        },
        "source_excerpt": {
            "type": "string",
            "description": "Căn cứ tài liệu/giáo trình cụ thể (tên chương, mục hoặc luận điểm trích dẫn ngắn)",
        },
    },
    "required": ["explanation", "source_excerpt"],
}

EXPLAIN_BATCH_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Đúng mã id của câu hỏi được cung cấp"},
                    "explanation": {
                        "type": "string",
                        "description": "Lời giải thích chi tiết, chính xác CHỈ dành cho đáp án đúng (không phân tích các phương án sai)",
                    },
                    "source_excerpt": {
                        "type": "string",
                        "description": "Căn cứ tài liệu/giáo trình cụ thể",
                    },
                },
                "required": ["id", "explanation", "source_excerpt"],
            },
        }
    },
    "required": ["items"],
}

EXPLAIN_SYSTEM_INSTRUCTION = """Bạn là giảng viên đại học và chuyên gia luyện thi trắc nghiệm tiếng Việt có độ chính xác học thuật cực cao.
Nhiệm vụ: Viết lời giải thích CHI TIẾT, CHÍNH XÁC, DỄ HIỂU cho **ĐÁP ÁN ĐÚNG** của câu hỏi trắc nghiệm.

QUY TẮC BẮT BUỘC:
1. CHỈ giải thích **đáp án đúng** — làm rõ cơ sở lý luận, bản chất kiến thức, quy định hoặc khái niệm cốt lõi chứng minh đáp án này chính xác (in đậm các từ khóa trọng tâm bằng **...**).
2. TUYỆT ĐỐI KHÔNG giải thích hay liệt kê phân tích các phương án sai/nhiễu. Viết tập trung, mạch lạc trong 2–4 câu (có thể kèm 1 dòng ngắn **Mẹo ghi nhớ:** nếu hữu ích).
3. Nếu có <GIAO_TRINH_THAM_KHAO>, BẮT BUỘC ưu tiên đối chiếu, bám sát thuật ngữ và trích dẫn chính xác luận điểm/mục kiến thức từ giáo trình tham khảo đó. Không bịa số liệu hay trích dẫn giả.
4. KHÔNG gọi đáp án bằng chữ cái A/B/C/D (vì thứ tự đáp án có thể bị xáo trộn khi thi) — hãy diễn đạt trực tiếp theo nội dung kiến thức của đáp án đúng.
5. Dùng tiếng Việt chuẩn Unicode NFC. `source_excerpt` ghi rõ tên giáo trình + chương/mục nếu đối chiếu từ giáo trình, hoặc giữ/làm rõ căn cứ chương mục gốc của câu hỏi."""


def is_generic_explanation(explanation: Optional[str]) -> bool:
    """Detect whether an explanation is still a default MCQ-bank placeholder rather than detailed AI analysis."""
    text = (explanation or "").strip()
    if len(text) < 35:
        return True
    low = text.lower()
    if low.startswith("đáp án chính xác theo bảng đáp án của tài liệu"):
        return True
    if low.startswith("tài liệu gốc chưa đính kèm bảng đáp án"):
        return True
    if "[chế độ dùng thử]" in low or "hãy thêm gemini_api_key" in low:
        return True
    return False


def _format_question_for_explain(q: Dict[str, Any]) -> str:
    options = q.get("options") or []
    corr = int(q.get("correct_index") or 0)
    correct_text = options[corr] if 0 <= corr < len(options) else ""
    lines = [
        f"ID: {q.get('id', '')}",
        f"Chủ đề/Chương: {q.get('topic_title', '')}",
        f"Câu hỏi: {q.get('question', '')}",
        f"Đáp án ĐÚNG (chỉ giải thích đáp án này): {correct_text}",
    ]
    if q.get("source_excerpt"):
        lines.append(f"Căn cứ gốc: {q['source_excerpt']}")
    return "\n".join(lines)


def explain_single_question_with_ai(
    question: Dict[str, Any],
    reference_docs: Optional[List[Dict[str, Any]]] = None,
    quiz_title: str = "",
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Generate a rich, structured, textbook-grounded explanation for a single question."""
    from app.reference_rag import chunk_reference_documents, retrieve_passages_for_question

    cfg = settings or get_settings()
    if not cfg.is_ai_configured:
        raise RuntimeError("Chưa cấu hình GEMINI_API_KEY. Hãy gắn API Key để sử dụng giải thích AI.")

    ref_docs = reference_docs or []
    ref_snippets = ""
    used_ref_titles: List[str] = []
    if ref_docs:
        passages = chunk_reference_documents(ref_docs)
        ref_snippets = retrieve_passages_for_question(passages, question, top_k=3, max_chars=2600)
        if ref_snippets:
            used_ref_titles = [str(d.get("document_title") or "Giáo trình tham khảo") for d in ref_docs]

    prompt_parts = [
        f"Môn / Bộ đề: {quiz_title}" if quiz_title else "",
        "Hãy viết lời giải thích thật chi tiết, chính xác và dễ hiểu cho câu hỏi trắc nghiệm dưới đây:",
        "",
        _format_question_for_explain(question),
    ]
    if ref_snippets:
        prompt_parts.extend(
            [
                "",
                "<GIAO_TRINH_THAM_KHAO>",
                ref_snippets,
                "</GIAO_TRINH_THAM_KHAO>",
                "Hãy đối chiếu trực tiếp với <GIAO_TRINH_THAM_KHAO> ở trên để trích dẫn đúng khái niệm, luận điểm và tên mục/chương.",
            ]
        )

    client = genai.Client(api_key=cfg.effective_gemini_key)
    interaction = client.interactions.create(
        model="gemini-3.5-flash-lite",
        input="\n".join(p for p in prompt_parts if p is not None),
        system_instruction=EXPLAIN_SYSTEM_INSTRUCTION,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": EXPLAIN_SINGLE_SCHEMA,
        },
        store=False,
        timeout=45.0,
    )
    parsed = _parse_json_output(interaction.output_text)
    explanation = clean_vietnamese_text(str(parsed.get("explanation") or "")).strip()
    source_excerpt = clean_vietnamese_text(
        str(parsed.get("source_excerpt") or question.get("source_excerpt") or question.get("topic_title") or "")
    ).strip()

    if not explanation:
        raise RuntimeError("AI không trả về nội dung giải thích. Vui lòng thử lại.")

    return {
        "explanation": explanation,
        "source_excerpt": source_excerpt,
        "used_reference_titles": used_ref_titles,
    }


def explain_quiz_batch_with_ai(
    questions: List[Dict[str, Any]],
    only_missing: bool = True,
    reference_docs: Optional[List[Dict[str, Any]]] = None,
    quiz_title: str = "",
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Generate detailed AI explanations for all (or unexplained) questions in a quiz in parallel batches."""
    from app.reference_rag import _build_idf, chunk_reference_documents, retrieve_passages_for_batch

    cfg = settings or get_settings()
    if not cfg.is_ai_configured:
        raise RuntimeError("Chưa cấu hình GEMINI_API_KEY. Hãy gắn API Key để tạo lời giải hàng loạt.")

    target_indices: List[int] = []
    for idx, q in enumerate(questions):
        if only_missing and not is_generic_explanation(q.get("explanation")):
            continue
        target_indices.append(idx)

    if not target_indices:
        return {
            "questions": [dict(q) for q in questions],
            "explained_count": 0,
            "skipped_count": len(questions),
            "used_reference_titles": [],
        }

    ref_docs = reference_docs or []
    passages = chunk_reference_documents(ref_docs) if ref_docs else []
    idf_map = _build_idf(passages) if passages else {}
    all_ref_titles = [str(d.get("document_title") or "Giáo trình tham khảo") for d in ref_docs]

    # Batch size of 12 finishes 80 questions in ~2 parallel waves (~6-9s) since explanations focus strictly on the correct answer
    batch_size = 12
    batches: List[List[int]] = [
        target_indices[i : i + batch_size] for i in range(0, len(target_indices), batch_size)
    ]

    api_key = cfg.effective_gemini_key
    used_any_ref = False

    def _run_batch(idxs: List[int]) -> Dict[str, Dict[str, str]]:
        nonlocal used_any_ref
        batch_qs = [questions[i] for i in idxs]
        ref_snippets = (
            retrieve_passages_for_batch(passages, batch_qs, per_question_k=2, max_total_chars=6500, idf=idf_map)
            if passages
            else ""
        )
        if ref_snippets:
            used_any_ref = True

        blocks = [_format_question_for_explain(q) for q in batch_qs]
        prompt_parts = [
            f"Môn / Bộ đề: {quiz_title}" if quiz_title else "",
            f"Hãy viết lời giải thích chi tiết, chính xác cho ĐÚNG {len(batch_qs)} câu hỏi sau và trả về đủ `items` theo đúng từng `id`:",
            "",
            "\n\n---\n\n".join(blocks),
        ]
        if ref_snippets:
            prompt_parts.extend(
                [
                    "",
                    "<GIAO_TRINH_THAM_KHAO>",
                    ref_snippets,
                    "</GIAO_TRINH_THAM_KHAO>",
                    "Hãy đối chiếu trực tiếp với <GIAO_TRINH_THAM_KHAO> ở trên khi giải thích và trích dẫn tên mục/chương chính xác.",
                ]
            )

        last_err: Optional[Exception] = None
        for _attempt in range(2):
            try:
                client = genai.Client(api_key=api_key)
                interaction = client.interactions.create(
                    model="gemini-3.5-flash-lite",
                    input="\n".join(p for p in prompt_parts if p is not None),
                    system_instruction=EXPLAIN_SYSTEM_INSTRUCTION,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": EXPLAIN_BATCH_SCHEMA,
                    },
                    store=False,
                    timeout=65.0,
                )
                parsed = _parse_json_output(interaction.output_text)
                out: Dict[str, Dict[str, str]] = {}
                for item in parsed.get("items") or []:
                    qid = str(item.get("id") or "").strip()
                    expl = clean_vietnamese_text(str(item.get("explanation") or "")).strip()
                    src = clean_vietnamese_text(str(item.get("source_excerpt") or "")).strip()
                    if qid and expl:
                        out[qid] = {"explanation": expl, "source_excerpt": src}
                return out
            except Exception as exc:
                last_err = exc
        if last_err:
            raise last_err
        return {}

    merged_results: Dict[str, Dict[str, str]] = {}
    errors: List[Exception] = []
    max_workers = min(4, len(batches))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_run_batch, b) for b in batches]
        for fut in futures:
            try:
                merged_results.update(fut.result())
            except Exception as exc:
                errors.append(exc)

    if not merged_results and errors:
        raise RuntimeError(f"Không thể tạo lời giải AI: {errors[0]}")

    updated_questions: List[Dict[str, Any]] = []
    explained_count = 0
    for idx, q in enumerate(questions):
        q_copy = dict(q)
        qid = str(q_copy.get("id") or "")
        if qid in merged_results:
            q_copy["explanation"] = merged_results[qid]["explanation"]
            if merged_results[qid].get("source_excerpt"):
                q_copy["source_excerpt"] = merged_results[qid]["source_excerpt"]
            explained_count += 1
        updated_questions.append(q_copy)

    return {
        "questions": updated_questions,
        "explained_count": explained_count,
        "skipped_count": len(questions) - len(target_indices),
        "used_reference_titles": all_ref_titles if used_any_ref else [],
    }


# ==============================================================================
# INTERACTIVE AI BLUEPRINT CO-PILOT CHAT (Chat với AI để tinh chỉnh yêu cầu tạo đề)
# ==============================================================================

BLUEPRINT_CHAT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "reply": {
            "type": "string",
            "description": "Câu trả lời thân thiện, súc tích (1-4 câu) bằng tiếng Việt xác nhận đã hiểu yêu cầu, giải thích ngắn gọn thay đổi đã áp dụng hoặc tư vấn cấu trúc đề thi.",
        },
        "changes_summary": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Danh sách 0-6 nhãn ngắn gọn mô tả chính xác các thay đổi đã áp dụng (ví dụ: 'Tổng câu: 40 câu', 'Tắt Chương 4', 'Vận dụng: 40%', '+ Yêu cầu câu tình huống'). Để rỗng nếu chỉ tư vấn.",
        },
        "apply_title": {"type": "boolean", "description": "true nếu người dùng yêu cầu đổi tên bộ đề"},
        "updated_title": {"type": "string", "description": "Tên đề mới (khi apply_title=true)"},
        "apply_duration": {"type": "boolean", "description": "true nếu người dùng yêu cầu đổi thời gian làm bài"},
        "updated_duration_minutes": {"type": "integer", "description": "Số phút mới (1-240, khi apply_duration=true)"},
        "apply_num_sets": {"type": "boolean", "description": "true nếu người dùng yêu cầu đổi số bộ đề muốn tạo"},
        "updated_num_sets": {"type": "integer", "description": "Số bộ đề mới (khi apply_num_sets=true)"},
        "apply_batch_mode": {
            "type": "boolean",
            "description": "true nếu người dùng yêu cầu tách MỖI CHƯƠNG/CHỦ ĐỀ thành 1 ĐỀ RIÊNG ('per_topic') hoặc trộn đều các chương vào từng đề ('mixed')",
        },
        "updated_batch_mode": {
            "type": "string",
            "enum": ["mixed", "per_topic"],
            "description": "'per_topic' = mỗi chương đang bật thành 1 đề riêng biệt; 'mixed' = trộn đều các chương vào mỗi đề.",
        },
        "apply_difficulty_mix": {"type": "boolean", "description": "true nếu người dùng yêu cầu đổi tỷ lệ độ khó"},
        "difficulty_easy": {"type": "integer", "description": "% Nhận biết (0-100)"},
        "difficulty_medium": {"type": "integer", "description": "% Thông hiểu (0-100)"},
        "difficulty_hard": {"type": "integer", "description": "% Vận dụng (0-100)"},
        "apply_topics": {
            "type": "boolean",
            "description": "true nếu người dùng yêu cầu đổi số lượng câu, bật/tắt chủ đề, đổi tên hoặc thêm chủ đề mới",
        },
        "updated_topics": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "question_count": {"type": "integer"},
                    "enabled": {"type": "boolean"},
                },
                "required": ["id", "title", "question_count", "enabled"],
            },
            "description": "Toàn bộ danh sách chủ đề sau khi chỉnh (giữ đúng id cũ cho các chủ đề có sẵn, chỉ dùng id mới như topic_chat_1 nếu thêm chủ đề mới trong chế độ AI).",
        },
        "updated_custom_instructions": {
            "type": "string",
            "description": "Bản ghi chú yêu cầu tổng hợp SẠCH và NGẮN GỌN sẽ gửi thẳng cho AI khi sinh đề (gộp yêu cầu cũ còn phù hợp + yêu cầu mới từ tin nhắn chat này, dạng gạch đầu dòng súc tích; giữ nguyên nếu không có yêu cầu nội dung mới).",
        },
    },
    "required": [
        "reply",
        "changes_summary",
        "apply_title",
        "apply_duration",
        "apply_num_sets",
        "apply_batch_mode",
        "apply_difficulty_mix",
        "apply_topics",
        "updated_custom_instructions",
    ],
}

BLUEPRINT_CHAT_SYSTEM_INSTRUCTION = """Bạn là Trợ lý AI thiết kế đề thi trắc nghiệm tiếng Việt trên QuizCloud AI.
Nhiệm vụ: Chat trực tiếp với người tạo đề để tiếp nhận thêm yêu cầu và tự động cập nhật bảng thiết lập đề (chế độ chia đề trộn hay tách từng chương, bố cục chủ đề, số câu, số bộ đề, thời gian, tỷ lệ độ khó và ghi chú hướng dẫn ra đề).

Quy tắc BẮT BUỘC:
1. Trả lời bằng tiếng Việt chuẩn (Unicode NFC), súc tích, thân thiện, thực tế (1–4 câu).
2. Chỉ đặt `apply_* = true` cho những thông số người dùng THỰC SỰ muốn thay đổi (hoặc đồng ý theo gợi ý). Không tự ý đổi phần người dùng không nhắc tới.
3. CHẾ ĐỘ CHIA ĐỀ THEO CHƯƠNG (`per_topic` vs `mixed`):
   - Khi người dùng yêu cầu chia đề tương ứng từng chương/chủ đề (ví dụ: "chia thành 7 đề tương ứng 7 chương", "tách mỗi chương 1 đề", "mỗi chủ đề thành 1 bài kiểm tra riêng"):
     * Đặt `apply_batch_mode = true`, `updated_batch_mode = "per_topic"`.
     * Đặt `apply_num_sets = true`, `updated_num_sets = <số chủ đề đang bật>`.
     * Đặt `apply_topics = true`: nếu người dùng nêu rõ số câu mỗi đề/chương (vd "mỗi đề 30 câu") thì gán `question_count` từng chương đúng con số đó (không vượt quá `available_count`); nếu người dùng KHÔNG nêu số câu cụ thể:
       - Ở chế độ `mcq_bank`: gán `question_count = min(500, available_count)` cho từng chương đang bật (lấy trọn bộ câu của từng chương!).
       - Ở chế độ `ai`: nếu chương đang có ít hơn 10 câu thì nâng lên mức hợp lý (~15–20 câu/chương) để mỗi đề chương đủ đầy đặn.
   - Khi người dùng muốn quay lại chế độ trộn đều các chương vào mỗi đề (vd: "trộn đều 7 chương vào 5 đề thi thử"):
     * Đặt `apply_batch_mode = true`, `updated_batch_mode = "mixed"`.
4. Nếu người dùng yêu cầu về phong cách/nội dung câu hỏi (ví dụ: thêm câu tình huống thực tế, câu bẫy phủ định KHÔNG đúng, tập trung công thức/bài tập tính toán, không ra câu học vẹt, giải thích ngắn gọn, chú trọng phần kiến thức cụ thể...), hãy GỘP mạch lạc vào `updated_custom_instructions` (giữ các yêu cầu cũ còn hợp lệ, thay thế yêu cầu cũ nếu bị mâu thuẫn).
5. Khi `apply_topics = true`: trả về ĐẦY ĐỦ các chủ đề hiện có với đúng `id` gốc (chỉ thay đổi `enabled`, `question_count` hoặc `title` theo yêu cầu). Ở chế độ `mixed`, nếu người dùng yêu cầu tổng số câu mới (vd: "tăng lên 40 câu"), phân bổ hợp lý sao cho tổng `question_count` các chủ đề đang bật khớp chính xác yêu cầu.
6. Nếu `source_mode == "mcq_bank"`:
   - KHÔNG được tạo thêm chủ đề mới ngoài ngân hàng có sẵn.
   - `question_count` của mỗi chủ đề KHÔNG được vượt quá `available_count` của chủ đề đó.
   - Nếu người dùng yêu cầu phong cách biên soạn câu mới (vd: "viết thêm câu tình huống"), hãy lịch sự lưu ý rằng tài liệu hiện đang ở chế độ bốc câu có sẵn từ Ngân hàng câu hỏi, đồng thời vẫn cập nhật các thông số số câu/chương/thời gian/chế độ chia đề nếu họ có yêu cầu.
7. Nếu `apply_difficulty_mix = true`: đảm bảo `difficulty_easy + difficulty_medium + difficulty_hard == 100`.
8. TRUNG THỰC TUYỆT ĐỐI: Không bao giờ hứa "bấm tạo là được" cho một yêu cầu cấu trúc mà bạn không thể cập nhật trực tiếp qua các trường `apply_*`."""


def _sanitize_chat_topics(
    raw_topics: List[Dict[str, Any]],
    current_topics: List[Dict[str, Any]],
    is_bank: bool,
    max_per_topic_fallback: int = 100,
) -> List[Dict[str, Any]]:
    """Merge AI-returned topic updates safely onto original topics, preserving metadata & bank caps."""
    orig_by_id = {str(t["id"]): dict(t) for t in current_topics}
    result: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()

    for idx, item in enumerate(raw_topics or [], start=1):
        tid = str(item.get("id") or "").strip()
        if tid in orig_by_id:
            base = dict(orig_by_id[tid])
            cap = int(base["available_count"]) if base.get("available_count") is not None else max_per_topic_fallback
            enabled = bool(item.get("enabled", base.get("enabled", True)))
            q_count = max(0, min(cap, int(item.get("question_count", base.get("question_count", 0)))))
            if q_count == 0:
                enabled = False
            base["title"] = clean_vietnamese_text(str(item.get("title") or base["title"])).strip() or base["title"]
            base["question_count"] = q_count
            base["enabled"] = enabled
            result.append(base)
            seen_ids.add(tid)
        elif not is_bank:
            # Allow adding a brand-new custom topic in AI mode
            new_tid = tid if tid and tid not in seen_ids else f"topic_chat_{idx}"
            title = clean_vietnamese_text(str(item.get("title") or f"Chủ đề bổ sung {idx}")).strip()
            q_count = max(0, min(max_per_topic_fallback, int(item.get("question_count", 3))))
            enabled = bool(item.get("enabled", q_count > 0)) and q_count > 0
            result.append(
                {
                    "id": new_tid,
                    "title": title,
                    "description": "Chủ đề được thêm qua Trợ lý AI Chat",
                    "key_concepts": [],
                    "question_count": q_count,
                    "available_count": None,
                    "enabled": enabled,
                }
            )
            seen_ids.add(new_tid)

    # Preserve any original topics the model omitted (kept disabled or original if missing)
    for t in current_topics:
        tid = str(t["id"])
        if tid not in seen_ids:
            result.append(dict(t))

    return result or [dict(t) for t in current_topics]


def _fallback_chat_refine_blueprint(
    message: str,
    current_title: str,
    current_duration: int,
    current_num_sets: int,
    current_batch_mode: str,
    current_topics: List[Dict[str, Any]],
    current_difficulty_mix: Dict[str, int],
    current_instructions: str,
    is_bank: bool,
    bank_count: int,
) -> Dict[str, Any]:
    """Deterministic Vietnamese fallback when GEMINI_API_KEY is not set (demo/offline mode)."""
    msg = clean_vietnamese_text(message).strip()
    low = msg.lower()
    changes: List[str] = []

    updated_duration: Optional[int] = None
    updated_num_sets: Optional[int] = None
    updated_batch_mode: Optional[str] = None
    updated_diff: Optional[Dict[str, int]] = None
    updated_topics: Optional[List[Dict[str, Any]]] = None

    topics_copy = [dict(t) for t in current_topics]
    topics_changed = False

    # Detect per-chapter split intent ("tương ứng 7 chương", "mỗi chương 1 đề", "theo từng chương")
    wants_per_topic = bool(
        re.search(
            r"(tương\s*ứng\s*(?:với\s*)?\d*\s*(?:chương|phần|chủ\s*đề)|mỗi\s*(?:chương|phần|chủ\s*đề)\s*(?:là\s*)?(?:1|một)\s*đề|tách\s*(?:riêng\s*)?(?:theo\s*)?(?:từng\s*)?(?:chương|phần|chủ\s*đề)|đề\s*riêng\s*(?:cho\s*)?(?:từng\s*)?(?:chương|phần|chủ\s*đề))",
            low,
        )
    )
    wants_mixed = bool(re.search(r"(trộn\s*đều|trộn\s*(?:các|tất\s*cả)\s*chương|đề\s*tổng\s*hợp)", low))

    # Parse duration ("45 phút" / "30p")
    m_dur = re.search(r"(\d{1,3})\s*(?:phút|phut|p\b)", low)
    if m_dur:
        d_val = max(1, min(240, int(m_dur.group(1))))
        updated_duration = d_val
        changes.append(f"Thời gian: {d_val} phút")

    # Parse disable chapter ("tắt chương 2" / "bỏ phần 3")
    for m_off in re.finditer(r"(?:tắt|bỏ|không\s*lấy|loại)\s*(?:chương|phần|chủ\s*đề)\s*(\d+)", low):
        ch_idx = int(m_off.group(1)) - 1
        if 0 <= ch_idx < len(topics_copy):
            topics_copy[ch_idx]["enabled"] = False
            topics_copy[ch_idx]["question_count"] = 0
            topics_changed = True
            changes.append(f"Tắt {topics_copy[ch_idx]['title'][:28]}")

    m_total = re.search(r"(\d{1,3})\s*câu\b", low)

    if wants_per_topic:
        updated_batch_mode = "per_topic"
        active_now = [t for t in topics_copy if t.get("enabled", True)]
        if not active_now and topics_copy:
            for t in topics_copy:
                t["enabled"] = True
            active_now = topics_copy
        updated_num_sets = len(active_now)
        changes.append(f"Chế độ: Mỗi chương 1 đề ({len(active_now)} đề)")
        per_ch_req = int(m_total.group(1)) if m_total else None
        for t in active_now:
            cap = int(t["available_count"]) if t.get("available_count") is not None else 100
            if per_ch_req is not None:
                t["question_count"] = max(1, min(cap, per_ch_req))
            elif is_bank and t.get("available_count") is not None:
                t["question_count"] = max(1, min(500, cap))
            elif int(t.get("question_count") or 0) < 10:
                t["question_count"] = min(cap, 15)
        topics_changed = True
        total_sum = sum(int(t["question_count"]) for t in active_now)
        changes.append(f"Tổng {total_sum} câu chia riêng {len(active_now)} chương")
    else:
        if wants_mixed:
            updated_batch_mode = "mixed"
            changes.append("Chế độ: Trộn đều các chương")
        # Parse num_sets ("3 bộ đề" / "5 đề")
        m_sets = re.search(r"(\d{1,2})\s*(?:bộ\s*đề|bo\s*de|đề\b|de\b)", low)
        if m_sets:
            max_sets = 30 if is_bank else 10
            s_val = max(1, min(max_sets, int(m_sets.group(1))))
            updated_num_sets = s_val
            changes.append(f"Số bộ đề: {s_val} đề")

        if m_total:
            max_allowed = min(500, bank_count) if is_bank and bank_count > 0 else 100
            target_q = max(1, min(max_allowed, int(m_total.group(1))))
            active = [t for t in topics_copy if t.get("enabled", True)]
            if not active and topics_copy:
                topics_copy[0]["enabled"] = True
                active = [topics_copy[0]]
            if active:
                per = max(1, target_q // len(active))
                rem = target_q
                for i, t in enumerate(active):
                    cap = int(t["available_count"]) if t.get("available_count") is not None else max_allowed
                    val = min(cap, rem if i == len(active) - 1 else per)
                    t["question_count"] = max(0, val)
                    rem = max(0, rem - t["question_count"])
                topics_changed = True
                actual_sum = sum(int(t["question_count"]) for t in topics_copy if t.get("enabled", True))
                changes.append(f"Tổng câu: {actual_sum} câu")

    if topics_changed:
        updated_topics = topics_copy

    # Parse difficulty focus hints
    if any(k in low for k in ("khó hơn", "tăng vận dụng", "nhiều vận dụng", "nâng cao")):
        updated_diff = {"easy": 15, "medium": 45, "hard": 40}
        changes.append("Độ khó: 15% dễ · 45% TB · 40% vận dụng")
    elif any(k in low for k in ("dễ hơn", "cơ bản", "nhận biết")):
        updated_diff = {"easy": 50, "medium": 35, "hard": 15}
        changes.append("Độ khó: 50% dễ · 35% TB · 15% vận dụng")

    # Merge into custom instructions cleanly
    existing_lines = [ln.strip() for ln in (current_instructions or "").splitlines() if ln.strip()]
    new_line = f"- {msg}"
    if msg and new_line not in existing_lines and msg not in (current_instructions or ""):
        existing_lines.append(new_line)
        changes.append("+ Đã thêm yêu cầu vào ghi chú AI")
    merged_instructions = "\n".join(existing_lines)[:2400]

    reply = (
        f"Đã cập nhật thiết lập theo yêu cầu của bạn ({', '.join(changes[:4])}). "
        "Bạn kiểm tra lại danh sách chương và bấm nút Tạo đề bên phải nhé!"
        if changes
        else "Đã ghi nhận trao đổi của bạn. Bạn muốn chỉnh thêm số câu, tách đề theo từng chương hay phong cách câu hỏi nào nữa không?"
    )
    return {
        "reply": reply,
        "changes_summary": changes[:6],
        "updated_title": None,
        "updated_duration_minutes": updated_duration,
        "updated_num_sets": updated_num_sets,
        "updated_batch_mode": updated_batch_mode,
        "updated_difficulty_mix": updated_diff,
        "updated_topics": updated_topics,
        "updated_custom_instructions": merged_instructions,
        "used_ai": False,
    }


def chat_refine_blueprint_with_ai(
    bp: Dict[str, Any],
    message: str,
    history: List[Dict[str, str]],
    current_title: str,
    current_duration: int,
    current_num_sets: int,
    current_topics: List[Dict[str, Any]],
    current_difficulty_mix: Dict[str, int],
    current_instructions: str,
    current_batch_mode: str = "mixed",
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Chat interactively with Gemini to refine blueprint settings & custom quiz instructions."""
    cfg = settings or get_settings()
    question_bank = bp.get("question_bank") or []
    is_bank = len(question_bank) > 0 or bp.get("source_mode") == "mcq_bank"
    bank_count = len(question_bank)

    if not cfg.is_ai_configured:
        return _fallback_chat_refine_blueprint(
            message=message,
            current_title=current_title,
            current_duration=current_duration,
            current_num_sets=current_num_sets,
            current_batch_mode=current_batch_mode,
            current_topics=current_topics,
            current_difficulty_mix=current_difficulty_mix,
            current_instructions=current_instructions,
            is_bank=is_bank,
            bank_count=bank_count,
        )

    max_sets_allowed = 30 if is_bank else 15
    max_total_allowed = min(500, bank_count) if is_bank and bank_count > 0 else 100

    topics_summary = []
    for idx, t in enumerate(current_topics, start=1):
        avail_str = f" | sẵn có tối đa: {t['available_count']}" if t.get("available_count") is not None else ""
        status_str = "ĐANG BẬT" if t.get("enabled", True) else "ĐANG TẮT"
        topics_summary.append(
            f"{idx}. id=`{t['id']}` | \"{t['title']}\" | {status_str} | số câu={t.get('question_count', 0)}{avail_str}"
        )

    history_lines = []
    for h in (history or [])[-8:]:
        role_label = "Người dùng" if h.get("role") == "user" else "Trợ lý AI"
        history_lines.append(f"{role_label}: {clean_vietnamese_text(str(h.get('content') or ''))[:450]}")

    mode_label = (
        "per_topic (Mỗi chương đang bật thành 1 đề riêng)"
        if current_batch_mode == "per_topic"
        else "mixed (Trộn đều các chương vào từng đề)"
    )

    doc_excerpt = _smart_sample_for_outline(str(bp.get("extracted_content") or ""), max_chars=7500)
    prompt = (
        f"=== THÔNG TIN TÀI LIỆU ===\n"
        f"Tên tài liệu: {bp.get('document_title', '')}\n"
        f"Chế độ nguồn: {'mcq_bank (ngân hàng ' + str(bank_count) + ' câu có sẵn)' if is_bank else 'ai (AI tự biên soạn từ giáo trình)'}\n"
        f"Giới hạn: tối đa {max_total_allowed} câu/đề, tối đa {max_sets_allowed} bộ đề.\n"
        f"Tóm tắt: {bp.get('summary', '')}\n\n"
        f"=== THIẾT LẬP ĐỀ HIỆN TẠI ===\n"
        f"- Tên đề: {current_title}\n"
        f"- Chế độ chia đề hiện tại: {mode_label}\n"
        f"- Thời gian: {current_duration} phút\n"
        f"- Số bộ đề: {current_num_sets}\n"
        f"- Tỷ lệ độ khó: Nhận biết {current_difficulty_mix.get('easy', 30)}% | Thông hiểu {current_difficulty_mix.get('medium', 50)}% | Vận dụng {current_difficulty_mix.get('hard', 20)}%\n"
        f"- Ghi chú yêu cầu AI hiện tại:\n{current_instructions or '(Chưa có)'}\n"
        f"- Danh sách chủ đề hiện tại:\n" + "\n".join(topics_summary) + "\n\n"
        + (f"=== LỊCH SỬ CHAT GẦN ĐÂY ===\n" + "\n".join(history_lines) + "\n\n" if history_lines else "")
        + f"=== TIN NHẮN MỚI CỦA NGƯỜI DÙNG ===\n{clean_vietnamese_text(message)}\n\n"
        + f"=== TRÍCH ĐOẠN TÀI LIỆU THAM KHẢO ===\n{doc_excerpt}"
    )

    client = genai.Client(api_key=cfg.effective_gemini_key)
    interaction = client.interactions.create(
        model="gemini-3.5-flash-lite",
        input=prompt,
        system_instruction=BLUEPRINT_CHAT_SYSTEM_INSTRUCTION,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": BLUEPRINT_CHAT_SCHEMA,
        },
        store=False,
        timeout=40.0,
    )
    parsed = _parse_json_output(interaction.output_text)

    reply = clean_vietnamese_text(str(parsed.get("reply") or "Đã cập nhật yêu cầu của bạn.")).strip()
    changes_summary = [
        clean_vietnamese_text(str(c)).strip()
        for c in (parsed.get("changes_summary") or [])
        if str(c).strip()
    ][:6]

    updated_title: Optional[str] = None
    if parsed.get("apply_title") and str(parsed.get("updated_title") or "").strip():
        updated_title = clean_vietnamese_text(str(parsed["updated_title"])).strip()[:160]

    updated_duration: Optional[int] = None
    if parsed.get("apply_duration") and parsed.get("updated_duration_minutes") is not None:
        updated_duration = max(1, min(240, int(parsed["updated_duration_minutes"])))

    updated_batch_mode: Optional[str] = None
    if parsed.get("apply_batch_mode") and parsed.get("updated_batch_mode") in {"mixed", "per_topic"}:
        updated_batch_mode = str(parsed["updated_batch_mode"])

    updated_num_sets: Optional[int] = None
    if parsed.get("apply_num_sets") and parsed.get("updated_num_sets") is not None:
        updated_num_sets = max(1, min(max_sets_allowed, int(parsed["updated_num_sets"])))

    updated_diff: Optional[Dict[str, int]] = None
    if parsed.get("apply_difficulty_mix"):
        e = max(0, min(100, int(parsed.get("difficulty_easy", current_difficulty_mix.get("easy", 30)))))
        m = max(0, min(100, int(parsed.get("difficulty_medium", current_difficulty_mix.get("medium", 50)))))
        h = max(0, min(100, int(parsed.get("difficulty_hard", current_difficulty_mix.get("hard", 20)))))
        total_d = e + m + h
        if total_d > 0 and total_d != 100:
            e = round(e * 100 / total_d)
            h = round(h * 100 / total_d)
            m = max(0, 100 - e - h)
        elif total_d == 0:
            e, m, h = 30, 50, 20
        updated_diff = {"easy": e, "medium": m, "hard": h}

    updated_topics: Optional[List[Dict[str, Any]]] = None
    if parsed.get("apply_topics") and isinstance(parsed.get("updated_topics"), list) and parsed.get("updated_topics"):
        updated_topics = _sanitize_chat_topics(
            parsed["updated_topics"],
            current_topics=current_topics,
            is_bank=is_bank,
            max_per_topic_fallback=max_total_allowed,
        )

    # Keep num_sets cleanly synced with active chapters when switching to per_topic
    effective_mode = updated_batch_mode or current_batch_mode
    if effective_mode == "per_topic":
        effective_topics = updated_topics if updated_topics is not None else current_topics
        active_len = sum(1 for t in effective_topics if t.get("enabled", True) and int(t.get("question_count", 0)) > 0)
        if active_len > 0:
            updated_num_sets = active_len

    updated_instructions = clean_vietnamese_text(
        str(parsed.get("updated_custom_instructions") if parsed.get("updated_custom_instructions") is not None else current_instructions)
    ).strip()[:2400]

    return {
        "reply": reply,
        "changes_summary": changes_summary,
        "updated_title": updated_title,
        "updated_duration_minutes": updated_duration,
        "updated_num_sets": updated_num_sets,
        "updated_batch_mode": updated_batch_mode,
        "updated_difficulty_mix": updated_diff,
        "updated_topics": updated_topics,
        "updated_custom_instructions": updated_instructions,
        "used_ai": True,
    }


