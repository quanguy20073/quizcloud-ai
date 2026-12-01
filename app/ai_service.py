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
                        "description": "Giải thích chi tiết, chuẩn học thuật bằng Markdown (3 ý: **Vì sao đúng:** ..., **Phân tích phương án nhiễu:** ..., **Mẹo ghi nhớ:** ...). Không chỉ gọi tên chữ cái A/B/C/D mà nêu cụm từ khóa đặc trưng của từng phương án để đúng cả khi xáo trộn đáp án.",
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
5. `explanation` viết chi tiết, súc tích theo đúng 3 ý (xuống dòng bằng \\n):
   - **Vì sao đúng:** Giải thích rõ bản chất/cơ sở kiến thức theo tài liệu (in đậm từ khóa chính).
   - **Phân tích phương án nhiễu:** Chỉ rõ điểm sai/thiếu của các phương án còn lại (gọi bằng cụm từ khóa ngắn trong ngoặc kép, KHÔNG chỉ ghi chữ cái A/B/C/D vì đáp án có thể bị xáo trộn).
   - **Mẹo ghi nhớ:** 1 câu chốt ngắn giúp nhớ lâu.
6. `source_excerpt` ghi rõ tên mục/chương hoặc trích dẫn ý căn cứ trong tài liệu (8–20 từ)."""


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


def _smart_sample_for_outline(full_text: str, max_chars: int = 24000) -> str:
    """Sample beginning, headings/middle, and end so AI sees the entire structure fast without huge token bloat."""
    if len(full_text) <= max_chars:
        return full_text
    head = full_text[:10000]
    mid_start = len(full_text) // 2 - 4000
    mid = full_text[max(10000, mid_start) : max(10000, mid_start) + 8000]
    tail = full_text[-6000:]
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


def sample_batch_quizzes_from_mcq_bank(
    question_bank: List[Dict[str, Any]],
    topics: List[Dict[str, Any]],
    num_sets: int = 1,
) -> tuple[List[List[Dict[str, Any]]], str]:
    """
    Create `num_sets` completely non-overlapping (0% duplicate) quizzes from the parsed MCQ bank,
    matching the user's per-topic question counts as closely as mathematically possible.
    """
    active_topics = [t for t in topics if t.get("enabled", True) and int(t.get("question_count", 0)) > 0]
    if not active_topics:
        raise ValueError("Cần chọn ít nhất 1 chủ đề/chương có số lượng câu hỏi lớn hơn 0.")

    per_set_total = sum(int(t["question_count"]) for t in active_topics)
    total_needed = per_set_total * num_sets

    # Pool from enabled topics first; also track full bank fallback
    enabled_ids = {t["id"] for t in active_topics}
    enabled_pool = [q for q in question_bank if q["topic_id"] in enabled_ids]
    usable_pool = enabled_pool if len(enabled_pool) >= total_needed else list(question_bank)

    if total_needed > len(usable_pool):
        max_sets = max(1, len(usable_pool) // max(1, per_set_total))
        max_per_set = max(1, len(usable_pool) // max(1, num_sets))
        raise ValueError(
            f"Tài liệu hiện có {len(usable_pool)} câu hỏi hợp lệ, không đủ để tạo {num_sets} đề × {per_set_total} câu "
            f"= {total_needed} câu hoàn toàn không trùng lặp. Bạn có thể tạo tối đa {max_sets} đề "
            f"(mỗi đề {per_set_total} câu), hoặc giảm xuống tối đa {max_per_set} câu/đề."
        )

    # Pre-shuffle each topic's pool (prefer verified answers first)
    topic_pools: Dict[str, List[Dict[str, Any]]] = {}
    for q in question_bank:
        topic_pools.setdefault(q["topic_id"], []).append(q)

    for tid, items in topic_pools.items():
        verified = [q for q in items if q.get("has_verified_answer")]
        unverified = [q for q in items if not q.get("has_verified_answer")]
        random.shuffle(verified)
        random.shuffle(unverified)
        topic_pools[tid] = verified + unverified

    # Prepare N empty sets
    sets_raw: List[List[tuple[Dict[str, Any], str]]] = [[] for _ in range(num_sets)]
    used_ids: set[str] = set()
    shortfall_notes: List[str] = []

    # Round-robin draw per topic so every set receives an even share without any overlap
    for t in active_topics:
        tid = t["id"]
        need_per_set = int(t["question_count"])
        pool = [q for q in topic_pools.get(tid, []) if q["id"] not in used_ids]
        total_t_need = need_per_set * num_sets
        if len(pool) < total_t_need:
            shortfall_notes.append(f"{t['title']} (có {len(pool)}/{total_t_need} câu)")
        cursor = 0
        for round_idx in range(need_per_set):
            for s_idx in range(num_sets):
                if cursor < len(pool):
                    item = pool[cursor]
                    cursor += 1
                    used_ids.add(item["id"])
                    sets_raw[s_idx].append((item, clean_vietnamese_text(t["title"])))

    # Top up any set that fell short from unused questions (preferring enabled chapters first, zero overlap!)
    remaining_enabled = [q for q in enabled_pool if q["id"] not in used_ids]
    remaining_other = [q for q in question_bank if q["id"] not in used_ids and q["topic_id"] not in enabled_ids]
    random.shuffle(remaining_enabled)
    random.shuffle(remaining_other)
    leftover = remaining_enabled + remaining_other
    left_cursor = 0

    for s_idx in range(num_sets):
        while len(sets_raw[s_idx]) < per_set_total and left_cursor < len(leftover):
            item = leftover[left_cursor]
            left_cursor += 1
            used_ids.add(item["id"])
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

    note = ""
    if shortfall_notes:
        note = (
            "Một số chương có ít câu hơn tổng nhu cầu của tất cả các đề ("
            + ", ".join(shortfall_notes[:3])
            + ") nên hệ thống đã bù bằng các câu chưa dùng ở chương khác để đảm bảo 100% không trùng lặp."
        )
    return final_sets, note


def sample_quiz_from_mcq_bank(
    question_bank: List[Dict[str, Any]],
    topics: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Sample exact, non-duplicate, font-clean Vietnamese questions from the parsed MCQ bank per chapter."""
    sets, _ = sample_batch_quizzes_from_mcq_bank(question_bank, topics, num_sets=1)
    return sets[0]


def _generate_chunk_with_ai(
    client: genai.Client,
    model_name: str,
    context_text: str,
    title: str,
    chunk_topics: List[Dict[str, Any]],
    difficulty_mix: Dict[str, int],
    custom_instructions: str = "",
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
    """Split larger quizzes into balanced ~15-18 question chunks to run in parallel (~3x faster)."""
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


def generate_quiz_with_ai(
    extracted_content: str,
    title: str,
    topics: List[Dict[str, Any]],
    difficulty_mix: Dict[str, int],
    custom_instructions: str = "",
    settings: Optional[Settings] = None,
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

    # Use ultra-fast gemini-3.5-flash-lite for structured MCQ generation (5-8x faster than frontier reasoning)
    fast_model = "gemini-3.5-flash-lite"
    context_text = _smart_sample_for_outline(extracted_content, max_chars=28000)
    chunks = _split_topics_into_fast_chunks(active_topics, max_per_chunk=18)

    client = genai.Client(api_key=cfg.effective_gemini_key)
    if len(chunks) == 1:
        combined = _generate_chunk_with_ai(
            client, fast_model, context_text, title, chunks[0], difficulty_mix, custom_instructions
        )
    else:
        # Run topic chunks in parallel so 40-60 questions finish in ~6-10 seconds instead of 40+ seconds!
        def _run_chunk(idx_and_chunk: tuple[int, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
            c_idx, c_topics = idx_and_chunk
            c_note = f"{custom_instructions} (Nhóm câu phần {c_idx + 1}/{len(chunks)}, không trùng lặp ý)".strip()
            return _generate_chunk_with_ai(
                client, fast_model, context_text, title, c_topics, difficulty_mix, c_note
            )

        with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as pool:
            chunk_results = list(pool.map(_run_chunk, enumerate(chunks)))
        combined = [q for part in chunk_results for q in part]

    # Re-index cleanly q_1..q_N
    for idx, q in enumerate(combined, start=1):
        q["id"] = f"q_{idx}"

    if not combined:
        raise ValueError("AI không sinh được câu hỏi nào từ tài liệu. Vui lòng thử lại với nội dung rõ hơn.")

    return combined


def generate_batch_quizzes_with_ai(
    extracted_content: str,
    title: str,
    topics: List[Dict[str, Any]],
    difficulty_mix: Dict[str, int],
    num_sets: int,
    custom_instructions: str = "",
    settings: Optional[Settings] = None,
) -> List[List[Dict[str, Any]]]:
    """Generate multiple distinct AI exam sets in parallel using distinct pedagogical angles per set."""
    angles = [
        "tập trung vào định nghĩa cốt lõi, bản chất khái niệm và phân loại cơ bản",
        "tập trung vào mối quan hệ nguyên nhân–kết quả, so sánh điểm giống/khác nhau",
        "tập trung vào tình huống vận dụng thực tế, ví dụ minh họa và nhận diện nhận định sai",
        "tập trung vào các chi tiết quan trọng, điều kiện áp dụng, quy luật và hệ quả",
        "tập trung vào tổng hợp liên hệ giữa các ý chính và câu hỏi phủ định (KHÔNG đúng / ngoại trừ)",
    ]

    def _make_set(s_idx: int) -> List[Dict[str, Any]]:
        angle = angles[s_idx % len(angles)]
        extra = (
            f"{custom_instructions}\n"
            f"[BỘ ĐỀ SỐ {s_idx + 1}/{num_sets}]: Hãy ra các câu hỏi MỚI HOÀN TOÀN theo hướng {angle}."
        ).strip()
        return generate_quiz_with_ai(
            extracted_content=extracted_content,
            title=f"{title} — Đề số {s_idx + 1:02d}" if num_sets > 1 else title,
            topics=topics,
            difficulty_mix=difficulty_mix,
            custom_instructions=extra,
            settings=settings,
        )

    with ThreadPoolExecutor(max_workers=min(4, num_sets)) as pool:
        return list(pool.map(_make_set, range(num_sets)))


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
            for i in range(need):
                base = dict(pool[i % len(pool)])
                suffix = f" (Biến thể #{i // len(pool) + 1})" if i >= len(pool) else ""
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
    sent_idx = 0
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
                    "question": f"[Chế độ dùng thử] Theo tài liệu trong phần \"{t['title']}\", phát biểu nào sau đây là chính xác?",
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
            "description": "Lời giải thích chi tiết bằng tiếng Việt chuẩn Markdown gồm 3 phần: **Vì sao đúng:**, **Phân tích các phương án sai:**, **Mẹo ghi nhớ:**",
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
                        "description": "Lời giải thích chi tiết gồm **Vì sao đúng:**, **Phân tích các phương án sai:**, **Mẹo ghi nhớ:**",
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
Nhiệm vụ: Viết lời giải thích CHI TIẾT, CHÍNH XÁC, DỄ HIỂU cho các câu hỏi trắc nghiệm đã có đáp án đúng.

QUY TẮC BẮT BUỘC:
1. Bám sát đáp án đúng được cung cấp. Nếu có <GIAO_TRINH_THAM_KHAO>, BẮT BUỘC ưu tiên đối chiếu, bám sát thuật ngữ và trích dẫn luận điểm/mục kiến thức từ giáo trình tham khảo đó. Không bịa số liệu hay trích dẫn giả.
2. Trình bày `explanation` bằng tiếng Việt chuẩn Unicode NFC theo đúng 3 phần rõ ràng (phân tách bằng xuống dòng \\n):
   **Vì sao đúng:** Giải thích mạch lạc cơ sở lý luận/khái niệm/luật/quy tắc khiến phương án đúng chính xác (in đậm các từ khóa trọng tâm bằng **...**).
   **Phân tích các phương án sai:** Dùng gạch đầu dòng ngắn (`- `) chỉ rõ từng phương án nhiễu sai ở chỗ nào (sai bản chất, đánh tráo khái niệm, thiếu ý, hay thừa/thu hẹp phạm vi).
   **Mẹo ghi nhớ:** 1 câu chốt súc tích (10–25 từ) giúp người học nhớ ngay khi gặp lại.
3. QUAN TRỌNG VỀ XÁO TRỘN ĐÁP ÁN: Khi thi, thứ tự A/B/C/D sẽ bị xáo trộn! Vì vậy TUYỆT ĐỐI KHÔNG chỉ viết "Phương án A đúng, B/C/D sai". Luôn gọi phương án bằng cụm từ khóa ngắn gọn đặc trưng trong ngoặc kép (ví dụ: `"Phát triển toàn diện..."`, `"Tập trung hạ tầng giao thông..."`).
4. `source_excerpt`: Nếu tìm thấy trong giáo trình tham khảo, ghi rõ tên giáo trình + chương/mục/luận điểm ngắn gọn; nếu không, giữ/làm rõ căn cứ chương mục gốc của câu hỏi."""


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
    wrong_lines = []
    for i, opt in enumerate(options):
        if i != corr:
            wrong_lines.append(f"  - Phương án nhiễu: {opt}")
    lines = [
        f"ID: {q.get('id', '')}",
        f"Chủ đề/Chương: {q.get('topic_title', '')}",
        f"Câu hỏi: {q.get('question', '')}",
        f"Đáp án ĐÚNG (đã xác minh): {correct_text}",
        *wrong_lines,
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

    # Batch size of 8 keeps every explanation rich & detailed while finishing 80 questions in ~10-15s
    batch_size = 8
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

