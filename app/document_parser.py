from __future__ import annotations

import base64
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pymupdf
from docx import Document as DocxDocument
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from PIL import Image, ImageOps

from app.mcq_parser import ParsedMcqBank, StyledLine, parse_vietnamese_mcq_bank
from app.vietnamese_text import clean_vietnamese_text, has_severe_font_corruption


ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".png", ".jpg", ".jpeg", ".webp"}
MAX_IMAGE_SIDE = 2200
MAX_DOCX_EMBEDDED_IMAGES = 10
MAX_PDF_PAGES = 500
# Above 14 MB inline base64 PDF gets heavy; prefer clean PyMuPDF text when text layer is crisp
MAX_INLINE_PDF_BYTES = 14 * 1024 * 1024


@dataclass
class ParsedDocumentBundle:
    file_names: List[str] = field(default_factory=list)
    input_blocks: List[Dict[str, Any]] = field(default_factory=list)
    local_text_preview: str = ""
    styled_lines: List[StyledLine] = field(default_factory=list)
    quality_notes: List[str] = field(default_factory=list)
    has_binary_media: bool = False
    needs_vision_ai: bool = False
    total_pages_estimate: int = 0
    mcq_bank: Optional[ParsedMcqBank] = None


def decode_text_bytes(data: bytes) -> Tuple[str, str]:
    """Decode plain text bytes reliably across UTF-8, UTF-16, and Vietnamese Windows encodings."""
    for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1258", "cp1252", "latin-1"):
        try:
            decoded = data.decode(enc)
            if "\ufffd" not in decoded:
                return clean_vietnamese_text(decoded), enc
        except UnicodeDecodeError:
            continue
    return clean_vietnamese_text(data.decode("utf-8", errors="replace")), "utf-8-replace"


def _optimize_image_bytes(data: bytes, ext: str) -> Tuple[bytes, str]:
    """Apply EXIF rotation and cap extreme dimensions so text stays crisp while payload stays fast."""
    with Image.open(io.BytesIO(data)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[-1])
            img = bg
        elif img.mode != "RGB":
            img = img.convert("RGB")

        w, h = img.size
        longest = max(w, h)
        if longest > MAX_IMAGE_SIDE:
            scale = MAX_IMAGE_SIDE / float(longest)
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        if ext == ".png" and longest <= 1600 and len(data) < 1_500_000:
            img.save(buf, format="PNG", optimize=True)
            return buf.getvalue(), "image/png"
        img.save(buf, format="JPEG", quality=88, optimize=True)
        return buf.getvalue(), "image/jpeg"


def _is_colored_or_bold_docx_paragraph(p: Paragraph) -> bool:
    """Detect if a DOCX option paragraph is styled bold, underlined, or red/blue (answer key mark)."""
    runs = [r for r in p.runs if r.text and r.text.strip()]
    if not runs:
        return False
    styled_chars = 0
    total_chars = 0
    for r in runs:
        n = len(r.text.strip())
        total_chars += n
        is_red_or_colored = False
        if r.font and r.font.color and r.font.color.rgb:
            rgb_hex = str(r.font.color.rgb).upper()
            if rgb_hex not in ("000000", "0F172A", "111111", "222222", "333333", "FFFFFF"):
                is_red_or_colored = True
        if r.bold or r.underline or is_red_or_colored:
            styled_chars += n
    return total_chars > 0 and (styled_chars / total_chars) >= 0.6


def _extract_docx_ordered(data: bytes) -> Tuple[str, List[StyledLine], List[Tuple[bytes, str]]]:
    """Extract paragraphs, headings, and tables from .docx in exact visual order + style hints."""
    doc = DocxDocument(io.BytesIO(data))
    parts: List[str] = []
    styled: List[StyledLine] = []

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            text = clean_vietnamese_text(p.text)
            if not text:
                continue
            hl = _is_colored_or_bold_docx_paragraph(p)
            styled.append(StyledLine(text=text, is_highlighted=hl))
            style_name = (p.style.name or "").lower() if p.style else ""
            if "heading 1" in style_name or "title" in style_name:
                parts.append(f"# {text}")
            elif "heading 2" in style_name:
                parts.append(f"## {text}")
            elif "heading 3" in style_name:
                parts.append(f"### {text}")
            else:
                parts.append(text)
        elif isinstance(child, CT_Tbl):
            table = Table(child, doc)
            rows_md: List[str] = []
            for r_idx, row in enumerate(table.rows):
                cells = [clean_vietnamese_text(c.text).replace("\n", " ") for c in row.cells]
                if any(cells):
                    # Feed clean space-separated row to MCQ/Answer table parser
                    styled.append(StyledLine(text="  ".join(c for c in cells if c), is_highlighted=False))
                    rows_md.append("| " + " | ".join(cells) + " |")
                    if r_idx == 0:
                        rows_md.append("| " + " | ".join(["---"] * len(cells)) + " |")
            if rows_md:
                parts.append("\n".join(rows_md))

    full_text = clean_vietnamese_text("\n\n".join(parts))

    embedded_images: List[Tuple[bytes, str]] = []
    if len(full_text) < 400:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                media_names = [
                    n for n in sorted(zf.namelist())
                    if n.startswith("word/media/") and Path(n).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
                ][:MAX_DOCX_EMBEDDED_IMAGES]
                for mname in media_names:
                    raw_img = zf.read(mname)
                    opt_bytes, mime = _optimize_image_bytes(raw_img, Path(mname).suffix.lower())
                    embedded_images.append((opt_bytes, mime))
        except Exception:
            pass

    return full_text, styled, embedded_images


def _is_colored_pdf_span(color_int: int) -> bool:
    """Detect non-black/non-dark-gray text color (e.g. red/blue/green answer highlights in PDF)."""
    r = (color_int >> 16) & 0xFF
    g = (color_int >> 8) & 0xFF
    b = color_int & 0xFF
    # Pure gray/black has r ~= g ~= b and dark; highlight colors have strong channel difference
    if max(r, g, b) - min(r, g, b) >= 60:
        return True
    return False


def _extract_pdf_with_pymupdf(data: bytes) -> Tuple[int, str, List[StyledLine], bool, bool]:
    """
    Extract ALL pages (up to MAX_PDF_PAGES) using PyMuPDF with accurate Vietnamese Unicode,
    style highlights (red/bold), and structured table extraction for Answer Keys.
    Returns: (num_pages, clean_text, styled_lines, is_scanned, has_font_corruption)
    """
    if not data.lstrip().startswith(b"%PDF"):
        raise ValueError("File PDF không hợp lệ hoặc bị hỏng.")

    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        num_pages = len(doc)
        pages_to_read = min(num_pages, MAX_PDF_PAGES)
        all_styled: List[StyledLine] = []
        page_texts: List[str] = []

        for page_idx in range(pages_to_read):
            page = doc.load_page(page_idx)
            raw_page_text = page.get_text("text", sort=True) or ""
            clean_page = clean_vietnamese_text(raw_page_text)
            if clean_page:
                page_texts.append(clean_page)

            # Check if this page contains an Answer Key table ("ĐÁP ÁN") -> extract table rows cleanly!
            is_answer_page = bool(re.search(r"ĐÁP\s*ÁN", clean_page, re.IGNORECASE))
            extracted_table_lines: List[StyledLine] = []
            if is_answer_page:
                try:
                    tabs = page.find_tables()
                    if tabs and tabs.tables:
                        # Keep headings before tables (like "ĐÁP ÁN CHƯƠNG 1")
                        for ln in clean_page.split("\n"):
                            if re.match(r"^(?:BẢNG\s+)?ĐÁP\s*ÁN", ln.strip(), re.IGNORECASE):
                                extracted_table_lines.append(StyledLine(text=ln.strip()))
                        for tbl in tabs.tables:
                            for row in tbl.extract() or []:
                                cells = [clean_vietnamese_text(str(c or "")).replace("\n", " ") for c in row]
                                row_line = "  ".join(c for c in cells if c)
                                if row_line:
                                    extracted_table_lines.append(StyledLine(text=row_line))
                except Exception:
                    extracted_table_lines = []

            if extracted_table_lines:
                all_styled.extend(extracted_table_lines)
                continue

            # Extract styled lines from dict spans so we preserve bold/colored option highlights
            page_dict = page.get_text("dict", sort=True)
            for block in page_dict.get("blocks", []):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    spans = line.get("spans", [])
                    if not spans:
                        continue
                    line_str = "".join(s.get("text", "") for s in spans)
                    line_clean = clean_vietnamese_text(line_str)
                    if not line_clean:
                        continue
                    total_chars = 0
                    colored_chars = 0
                    for s in spans:
                        st = (s.get("text") or "").strip()
                        if not st:
                            continue
                        total_chars += len(st)
                        if _is_colored_pdf_span(int(s.get("color", 0))):
                            colored_chars += len(st)
                    is_hl = total_chars > 0 and (colored_chars / total_chars) >= 0.5
                    all_styled.append(StyledLine(text=line_clean, is_highlighted=is_hl))

        full_text = "\n\n".join(page_texts)
        is_scanned = len(full_text.strip()) < max(40, pages_to_read * 15)
        corrupted = (not is_scanned) and has_severe_font_corruption(full_text)
        return num_pages, full_text, all_styled, is_scanned, corrupted
    finally:
        doc.close()


def parse_uploaded_files(files: List[Tuple[str, bytes]], max_total_mb: int = 20) -> ParsedDocumentBundle:
    """Validate and convert uploaded PDF/DOCX/TXT/Images into clean Vietnamese text, MCQ bank, and AI inputs."""
    if not files:
        raise ValueError("Vui lòng tải lên ít nhất 1 tài liệu (PDF, DOCX, TXT hoặc ảnh).")

    total_bytes = sum(len(b) for _, b in files)
    if total_bytes > max_total_mb * 1024 * 1024:
        raise ValueError(f"Tổng dung lượng file vượt quá giới hạn {max_total_mb} MB. Hãy nén bớt hoặc tách nhỏ tài liệu.")

    bundle = ParsedDocumentBundle()
    text_sections: List[str] = []

    for filename, data in files:
        safe_name = unicodedata.normalize("NFC", Path(filename or "tai-lieu").name)
        ext = Path(safe_name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise ValueError(
                f"Định dạng '{ext or 'không xác định'}' của file '{safe_name}' chưa được hỗ trợ. "
                "Hỗ trợ: PDF, DOCX, TXT, MD, PNG, JPG, WEBP."
            )
        if not data:
            raise ValueError(f"File '{safe_name}' rỗng.")

        bundle.file_names.append(safe_name)

        if ext == ".pdf":
            pages, pdf_text, styled_lines, is_scanned, corrupted = _extract_pdf_with_pymupdf(data)
            bundle.total_pages_estimate += pages
            bundle.styled_lines.extend(styled_lines)

            if pdf_text and not corrupted:
                text_sections.append(pdf_text)

            if is_scanned or corrupted:
                bundle.has_binary_media = True
                bundle.needs_vision_ai = True
                if len(data) <= MAX_INLINE_PDF_BYTES:
                    b64 = base64.b64encode(data).decode("ascii")
                    bundle.input_blocks.append(
                        {
                            "type": "text",
                            "text": f"[Tài liệu PDF: {safe_name} ({pages} trang) — Hãy đọc trực quan từng trang để đảm bảo đúng dấu tiếng Việt, bảng biểu và công thức]",
                        }
                    )
                    bundle.input_blocks.append(
                        {
                            "type": "document",
                            "data": b64,
                            "mime_type": "application/pdf",
                        }
                    )
                bundle.quality_notes.append(
                    f"'{safe_name}' ({pages} trang) là PDF dạng scan hoặc font nhúng lỗi — cần đọc trực quan bằng Gemini AI."
                )
            else:
                # Text layer is crisp Unicode! For small PDFs (<=25 pages & <=10MB) also attach visual PDF for Gemini;
                # for massive PDFs (e.g. 205 pages) send clean UTF-8 text so Gemini reads cleanly without payload bloat.
                if pages <= 25 and len(data) <= 10 * 1024 * 1024:
                    bundle.has_binary_media = True
                    b64 = base64.b64encode(data).decode("ascii")
                    bundle.input_blocks.append(
                        {
                            "type": "text",
                            "text": f"[Tài liệu PDF: {safe_name} ({pages} trang)]",
                        }
                    )
                    bundle.input_blocks.append(
                        {
                            "type": "document",
                            "data": b64,
                            "mime_type": "application/pdf",
                        }
                    )
                else:
                    bundle.input_blocks.append(
                        {
                            "type": "text",
                            "text": f"Nội dung tài liệu PDF '{safe_name}' ({pages} trang, chuẩn UTF-8 NFC):\n{pdf_text[:80000]}",
                        }
                    )
                bundle.quality_notes.append(
                    f"Đã đọc trọn vẹn {pages} trang của '{safe_name}' bằng PyMuPDF chuẩn Unicode NFC."
                )

        elif ext in {".png", ".jpg", ".jpeg", ".webp"}:
            opt_bytes, mime = _optimize_image_bytes(data, ext)
            bundle.total_pages_estimate += 1
            bundle.has_binary_media = True
            bundle.needs_vision_ai = True
            b64 = base64.b64encode(opt_bytes).decode("ascii")
            bundle.input_blocks.append(
                {
                    "type": "text",
                    "text": f"[Ảnh chụp tài liệu: {safe_name} — Hãy nhận diện chính xác từng dòng chữ tiếng Việt, tiêu đề và công thức trong ảnh]",
                }
            )
            bundle.input_blocks.append(
                {
                    "type": "image",
                    "data": b64,
                    "mime_type": mime,
                }
            )
            bundle.quality_notes.append(
                f"'{safe_name}' đã được tự động xoay thẳng theo EXIF và tối ưu độ nét để Gemini AI nhận diện chữ."
            )

        elif ext == ".docx":
            docx_text, styled_lines, embedded_imgs = _extract_docx_ordered(data)
            bundle.styled_lines.extend(styled_lines)
            if docx_text:
                bundle.input_blocks.append(
                    {
                        "type": "text",
                        "text": f"Nội dung tài liệu Word '{safe_name}':\n{docx_text[:80000]}",
                    }
                )
                text_sections.append(docx_text)
                bundle.total_pages_estimate += max(1, len(docx_text) // 1800)
                bundle.quality_notes.append(
                    f"'{safe_name}' đã được trích xuất chuẩn UTF-8 NFC (giữ nguyên tiêu đề và bảng biểu)."
                )
            if embedded_imgs:
                bundle.has_binary_media = True
                if len(docx_text) < 200:
                    bundle.needs_vision_ai = True
                for idx, (img_bytes, mime) in enumerate(embedded_imgs, start=1):
                    bundle.input_blocks.append({"type": "text", "text": f"[Ảnh nhúng #{idx} trong file Word {safe_name}]"})
                    bundle.input_blocks.append(
                        {
                            "type": "image",
                            "data": base64.b64encode(img_bytes).decode("ascii"),
                            "mime_type": mime,
                        }
                    )
                bundle.quality_notes.append(
                    f"'{safe_name}' chứa {len(embedded_imgs)} ảnh nhúng — đã gửi kèm AI đọc trực quan."
                )
            if not docx_text and not embedded_imgs:
                raise ValueError(f"Không tìm thấy văn bản hoặc ảnh nào trong file Word '{safe_name}'.")

        elif ext in {".txt", ".md"}:
            txt, enc = decode_text_bytes(data)
            if not txt:
                raise ValueError(f"File văn bản '{safe_name}' không có nội dung.")
            for ln in txt.split("\n"):
                if ln.strip():
                    bundle.styled_lines.append(StyledLine(text=ln))
            bundle.input_blocks.append(
                {
                    "type": "text",
                    "text": f"Nội dung tài liệu văn bản '{safe_name}':\n{txt[:80000]}",
                }
            )
            text_sections.append(txt)
            bundle.total_pages_estimate += max(1, len(txt) // 1800)
            bundle.quality_notes.append(
                f"'{safe_name}' đã được giải mã chuẩn ({enc} → UTF-8 NFC) đảm bảo đúng dấu tiếng Việt."
            )

    bundle.local_text_preview = "\n\n".join(text_sections)

    # Automatically detect if the uploaded document is a structured Vietnamese MCQ Question Bank!
    if bundle.styled_lines and not bundle.needs_vision_ai:
        fallback_title = Path(bundle.file_names[0]).stem
        mcq_bank = parse_vietnamese_mcq_bank(bundle.styled_lines, fallback_title=fallback_title)
        if mcq_bank.is_mcq_bank:
            bundle.mcq_bank = mcq_bank
            bundle.quality_notes.insert(
                0,
                f"Nhận diện thành công Ngân hàng trắc nghiệm gồm {mcq_bank.total_questions} câu hỏi "
                f"({len(mcq_bank.chapters)} chương/phần, đã khớp tự động {mcq_bank.matched_answers_count}/{mcq_bank.total_questions} đáp án từ tài liệu).",
            )

    return bundle
