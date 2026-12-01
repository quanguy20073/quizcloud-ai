from __future__ import annotations

import io
import unicodedata
from pathlib import Path

import pytest
from docx import Document as DocxDocument
from fastapi.testclient import TestClient
from PIL import Image

from app.document_parser import parse_uploaded_files
from app.main import app
from app.storage import SQLiteStorage, reset_storage_for_tests


@pytest.fixture()
def client(tmp_path: Path):
    db_file = tmp_path / "test_quizcloud.db"
    storage = SQLiteStorage(str(db_file))
    reset_storage_for_tests(storage)
    with TestClient(app) as c:
        yield c
    reset_storage_for_tests(None)


def test_hybrid_ip_token_and_recovery_identity(client: TestClient):
    ip_a = {"X-Forwarded-For": "203.113.10.15"}

    # 1. First visit: unauthenticated, no IP matches yet
    r = client.get("/api/auth/identify", headers=ip_a)
    assert r.status_code == 200
    data = r.json()
    assert data["authenticated"] is False
    assert data["ip"] == "203.113.10.15"
    assert data["ip_matched_users"] == []

    # 2. Register Vietnamese name (even NFD input gets normalized to NFC)
    nfd_name = unicodedata.normalize("NFD", "Nguyễn Ngọc Mai")
    reg = client.post("/api/auth/register", json={"display_name": nfd_name}, headers=ip_a)
    assert reg.status_code == 200
    user_a = reg.json()["user"]
    token_a = reg.json()["device_token"]
    assert user_a["display_name"] == unicodedata.normalize("NFC", "Nguyễn Ngọc Mai")
    assert user_a["recovery_code"].startswith("MAI-")

    # 3. Returning WITH device token auto-authenticates
    r2 = client.get("/api/auth/identify", headers={**ip_a, "X-Device-Token": token_a})
    assert r2.status_code == 200
    assert r2.json()["authenticated"] is True
    assert r2.json()["user"]["id"] == user_a["id"]

    # 4. Returning WITHOUT token on SAME IP suggests matching profile & lets resume
    r3 = client.get("/api/auth/identify", headers=ip_a)
    assert r3.status_code == 200
    assert r3.json()["authenticated"] is False
    assert len(r3.json()["ip_matched_users"]) == 1
    assert r3.json()["ip_matched_users"][0]["display_name"] == "Nguyễn Ngọc Mai"

    resumed = client.post("/api/auth/resume-by-ip", json={"user_id": user_a["id"]}, headers=ip_a)
    assert resumed.status_code == 200
    assert resumed.json()["device_token"] == token_a

    # 5. Another user on the SAME Wi-Fi IP registers separately without collision
    reg_b = client.post("/api/auth/register", json={"display_name": "Trần Minh Quân"}, headers=ip_a)
    assert reg_b.status_code == 200
    assert reg_b.json()["user"]["id"] != user_a["id"]
    assert reg_b.json()["device_token"] != token_a

    # 6. User A switches to a completely DIFFERENT network (4G IP) & recovers via personal code
    ip_4g = {"X-Forwarded-For": "14.161.22.99"}
    rec = client.post("/api/auth/recover", json={"recovery_code": user_a["recovery_code"].lower()}, headers=ip_4g)
    assert rec.status_code == 200
    assert rec.json()["user"]["id"] == user_a["id"]
    assert rec.json()["user"]["last_ip"] == "14.161.22.99"


def test_document_parser_vietnamese_docx_txt_and_image():
    # Create an in-memory DOCX with Vietnamese headings & table
    doc = DocxDocument()
    doc.add_heading("Chương 1: Cơ sở dữ liệu quan hệ", level=1)
    doc.add_paragraph("Khóa chính (Primary Key) dùng để định danh duy nhất mỗi bản ghi trong bảng.")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Khái niệm"
    tbl.cell(0, 1).text = "Ý nghĩa"
    tbl.cell(1, 0).text = "Chuẩn hóa 3NF"
    tbl.cell(1, 1).text = "Loại bỏ phụ thuộc bắc cầu"
    docx_buf = io.BytesIO()
    doc.save(docx_buf)

    # Create an in-memory PNG image
    img = Image.new("RGB", (320, 180), color=(255, 255, 255))
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")

    txt_bytes = "Mục 1: Mạng máy tính\nGiao thức TCP đảm bảo truyền tin cậy tiếng Việt có dấu đầy đủ.".encode("utf-8-sig")

    bundle = parse_uploaded_files(
        [
            ("bai_giang.docx", docx_buf.getvalue()),
            ("ghi_chu.txt", txt_bytes),
            ("chup_bang.png", img_buf.getvalue()),
        ]
    )
    assert len(bundle.file_names) == 3
    assert "Chương 1: Cơ sở dữ liệu quan hệ" in bundle.local_text_preview
    assert "Chuẩn hóa 3NF" in bundle.local_text_preview
    assert "Giao thức TCP đảm bảo truyền tin cậy tiếng Việt" in bundle.local_text_preview
    assert any(b["type"] == "image" for b in bundle.input_blocks)


def test_full_quiz_lifecycle_cloud_autosave_and_sharing(client: TestClient):
    # Register Owner A and Friend B on different networks
    reg_a = client.post("/api/auth/register", json={"display_name": "Lan Anh"}, headers={"X-Forwarded-For": "1.1.1.1"}).json()
    h_a = {"X-Device-Token": reg_a["device_token"], "X-Forwarded-For": "1.1.1.1"}

    reg_b = client.post("/api/auth/register", json={"display_name": "Hoàng Nam"}, headers={"X-Forwarded-For": "2.2.2.2"}).json()
    h_b = {"X-Device-Token": reg_b["device_token"], "X-Forwarded-For": "2.2.2.2"}

    # Owner A creates a custom folder
    folder = client.post("/api/folders", json={"name": "Ôn thi Mạng & AI", "color": "#059669"}, headers=h_a).json()
    assert folder["name"] == "Ôn thi Mạng & AI"

    # Step 1: Analyze sample document into Knowledge Blueprint
    bp = client.post(f"/api/blueprints/sample?folder_id={folder['id']}", headers=h_a).json()
    assert len(bp["topics"]) == 3

    # User customizes blueprint: 2 + 3 + 2 = 7 questions, 20 minutes
    custom_topics = bp["topics"]
    custom_topics[0]["question_count"] = 2
    custom_topics[1]["question_count"] = 3
    custom_topics[2]["question_count"] = 2

    # Step 2: Generate quiz from customized blueprint
    quiz = client.post(
        "/api/quizzes/generate",
        json={
            "blueprint_id": bp["id"],
            "folder_id": folder["id"],
            "title": "Đề ôn tập giữa kỳ (Tùy chỉnh)",
            "duration_minutes": 20,
            "topics": custom_topics,
            "difficulty_mix": {"easy": 30, "medium": 50, "hard": 20},
            "use_demo": True,
        },
        headers=h_a,
    ).json()
    assert len(quiz["questions"]) == 7
    assert quiz["duration_minutes"] == 20
    assert quiz["folder_id"] == folder["id"]

    # Privacy check: Friend B cannot access Owner A's private quiz
    assert client.get(f"/api/quizzes/{quiz['id']}", headers=h_b).status_code == 403

    # Start exam with shuffled options & test F5 cloud auto-save
    attempt = client.post(
        f"/api/quizzes/{quiz['id']}/attempts/start",
        json={"shuffle_questions": True, "shuffle_options": True},
        headers=h_a,
    ).json()
    assert attempt["status"] == "in_progress"
    assert len(attempt["question_order"]) == 7

    # Answer first 3 questions correctly using original option index, flag question 1
    q_map = {q["id"]: q for q in quiz["questions"]}
    answers = {}
    for qid in attempt["question_order"][:3]:
        answers[qid] = q_map[qid]["correct_index"]
    flagged = [attempt["question_order"][0]]

    saved = client.patch(
        f"/api/attempts/{attempt['id']}/progress",
        json={"answers": answers, "flagged": flagged},
        headers=h_a,
    ).json()
    assert saved["answers"] == answers
    assert saved["flagged"] == flagged

    # Simulate browser F5 refresh: calling start again resumes the exact same attempt with saved progress!
    resumed = client.post(
        f"/api/quizzes/{quiz['id']}/attempts/start",
        json={},
        headers=h_a,
    ).json()
    assert resumed["id"] == attempt["id"]
    assert resumed["answers"] == answers
    assert resumed["flagged"] == flagged

    # Submit exam and verify grading & topic breakdown
    result = client.post(
        f"/api/attempts/{attempt['id']}/submit",
        json={"answers": answers, "flagged": flagged},
        headers=h_a,
    ).json()
    assert result["attempt"]["status"] == "submitted"
    assert result["attempt"]["score_correct"] == 3
    assert result["attempt"]["score_total"] == 7
    assert len(result["topic_breakdown"]) == 3

    # Owner A enables public share link -> Friend B on a different network can open & clone it!
    shared_quiz = client.patch(
        f"/api/quizzes/{quiz['id']}",
        json={"is_shared": True},
        headers=h_a,
    ).json()
    assert shared_quiz["is_shared"] is True
    assert shared_quiz["share_code"]

    public_view = client.get(f"/api/share/{shared_quiz['share_code']}")
    assert public_view.status_code == 200
    assert public_view.json()["title"] == quiz["title"]

    cloned = client.post(f"/api/share/{shared_quiz['share_code']}/clone", headers=h_b).json()
    assert cloned["user_id"] == reg_b["user"]["id"]
    assert len(cloned["questions"]) == 7


def test_vietnamese_mcq_bank_with_toc_and_end_of_chapter_answers(client: TestClient):
    """Test multi-chapter Vietnamese MCQ bank with MỤC LỤC, wrapped lines, and ĐÁP ÁN CHƯƠNG X."""
    reg = client.post("/api/auth/register", json={"display_name": "Ngọc Mai"}).json()
    headers = {"X-Device-Token": reg["device_token"]}
    folder_id = reg["default_folder"]["id"]

    sample_bank = """
0
CHỦ NGHĨA XÃ HỘI KHOA HỌC
1.300 CÂU HỎI TRẮC NGHIỆM
• File KHÔNG có đáp án trong từng câu hỏi, đáp án ở cuối chương.

MỤC LỤC
Chương 1: NHẬP MÔN CHỦ NGHĨA XÃ HỘI KHOA HỌC (3 câu) ............................ 4
ĐÁP ÁN CHƯƠNG 1 .......................................................................... 5
Chương 2: SỨ MỆNH LỊCH SỬ CỦA GIAI CẤP CÔNG NHÂN (3 câu) ...................... 6
ĐÁP ÁN CHƯƠNG 2 .......................................................................... 7

4
Chương 1: NHẬP MÔN CHỦ NGHĨA XÃ HỘI KHOA HỌC
Câu 1: Nội dung nào dưới đây là tiền đề khoa học tự nhiên
cho sự ra đời của chủ nghĩa xã hội khoa học?
A. Định luật chuyển động Newton
B. Định luật bảo toàn và chuyển hóa năng lượng
C. Thuyết hoài nghi
D. Thuyết trường lượng tử
Câu 2: Ba nguồn gốc lý luận trực tiếp hình thành Chủ nghĩa Mác là gì?
A. Triết học cổ điển Đức, Kinh tế chính trị cổ điển Anh,
Chủ nghĩa xã hội không tưởng Pháp
B. Chủ nghĩa duy vật lịch sử và giá trị thặng dư
C. Học thuyết tiến hóa và học thuyết tế bào
D. Triết học Hy Lạp cổ đại và kinh tế học hiện đại
Câu 3: Các nhà triết học tiêu biểu của Triết học cổ điển Đức?
A. A.Smith, D.Ricardo
B. Xanh Ximông, S.Phuriê
C. Ph.Hêghen, L. Phoiơbắc
D. Các Mác, Ph. Ăngghen

ĐÁP ÁN CHƯƠNG 1
1  2  3
B  A  C

6
Chương 2: SỨ MỆNH LỊCH SỬ CỦA GIAI CẤP CÔNG NHÂN
Câu 1: Giai cấp công nhân là con đẻ của nền sản xuất nào?
A. Nền sản xuất thủ công nghiệp
B. Nền sản xuất nông nghiệp tự cung
C. Nền đại công nghiệp tư bản chủ nghĩa
D. Nền kinh tế trao đổi giản đơn
Câu 2: Đặc trưng cơ bản phân biệt giai cấp công nhân với các giai cấp khác là gì?
A. Sở hữu tư liệu sản xuất lớn
B. Trực tiếp hoặc gián tiếp vận hành công cụ sản xuất có tính công nghiệp ngày càng hiện đại
C. Làm việc hoàn toàn độc lập tại gia đình
D. Không tham gia sản xuất vật chất
Câu 3: Nhân tố chủ quan quan trọng nhất để giai cấp công nhân thực hiện thắng lợi sứ mệnh lịch sử?
A. Sự tăng trưởng dân số nhanh
B. Vai trò lãnh đạo của Đảng Cộng sản
C. Sự hỗ trợ tài chính từ tư sản
D. Điều kiện địa lý thuận lợi

ĐÁP ÁN CHƯƠNG 2
1.C   2.B   3.B
""".encode("utf-8")

    # Step 1: Upload and analyze without GEMINI_API_KEY -> must detect real MCQ bank!
    resp = client.post(
        "/api/blueprints/analyze",
        files=[("files", ("KĐA.1300-câu-CNXHKH-2.txt", sample_bank, "text/plain"))],
        data={"folder_id": folder_id},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    bp = resp.json()
    assert bp["source_mode"] == "mcq_bank"
    assert bp["question_bank_count"] == 6
    assert bp["matched_answers_count"] == 6
    assert len(bp["topics"]) == 2
    assert "Chương 1" in bp["topics"][0]["title"]
    assert bp["topics"][0]["available_count"] == 3
    assert "Chương 2" in bp["topics"][1]["title"]
    assert bp["topics"][1]["available_count"] == 3

    # Step 2: Generate exam with 2 questions from Ch1 + 2 questions from Ch2
    topics = bp["topics"]
    topics[0]["question_count"] = 2
    topics[1]["question_count"] = 2

    quiz_resp = client.post(
        "/api/quizzes/generate",
        json={
            "blueprint_id": bp["id"],
            "folder_id": folder_id,
            "title": "Đề ôn CNXHKH Chương 1-2",
            "duration_minutes": 15,
            "topics": topics,
        },
        headers=headers,
    )
    assert quiz_resp.status_code == 200, quiz_resp.text
    quiz = quiz_resp.json()
    assert len(quiz["questions"]) == 4

    # Verify zero fake demo text, clean reflowed Vietnamese, and exact matched answer keys!
    expected_answers = {
        "tiền đề khoa học tự nhiên": 1,   # B
        "Ba nguồn gốc lý luận": 0,        # A
        "Triết học cổ điển Đức": 2,       # C
        "con đẻ của nền sản xuất": 2,     # C
        "Đặc trưng cơ bản phân biệt": 1,  # B
        "Nhân tố chủ quan quan trọng nhất": 1,  # B
    }
    for q in quiz["questions"]:
        assert "[Chế độ dùng thử]" not in q["question"]
        assert "=== " not in q["question"]
        assert "\n" not in q["question"]  # Multi-line PDF wrap cleanly joined!
        matched_key = next((k for k in expected_answers if k in q["question"]), None)
        assert matched_key is not None
        assert q["correct_index"] == expected_answers[matched_key]


def test_batch_15_non_overlapping_sets_and_practice_mode(client: TestClient):
    """Verify generating 15 completely non-overlapping exam sets into a dedicated folder + practice mode."""
    reg = client.post("/api/auth/register", json={"display_name": "Ngọc Mai"}).json()
    headers = {"X-Device-Token": reg["device_token"]}
    folder_id = reg["default_folder"]["id"]

    # Build a synthetic 90-question bank across 3 chapters (30 questions each) with answer keys
    lines = ["CHỦ NGHĨA XÃ HỘI KHOA HỌC — NGÂN HÀNG 90 CÂU"]
    letters = ["A", "B", "C", "D"]
    for ch in range(1, 4):
        lines.append(f"Chương {ch}: CHỦ ĐỀ KIẾN THỨC SỐ {ch}")
        ans_pairs = []
        for qn in range(1, 31):
            ans_idx = (ch + qn) % 4
            lines.append(f"Câu {qn}: Nội dung câu hỏi duy nhất chương {ch} mã số {qn} là gì?")
            lines.append(f"A. Phương án A của C{ch}-Q{qn}")
            lines.append(f"B. Phương án B của C{ch}-Q{qn}")
            lines.append(f"C. Phương án C của C{ch}-Q{qn}")
            lines.append(f"D. Phương án D của C{ch}-Q{qn}")
            ans_pairs.append(f"{qn}.{letters[ans_idx]}")
        lines.append(f"ĐÁP ÁN CHƯƠNG {ch}")
        lines.append("  ".join(ans_pairs))

    bank_bytes = "\n".join(lines).encode("utf-8")
    bp = client.post(
        "/api/blueprints/analyze",
        files=[("files", ("cnxhkh_90.txt", bank_bytes, "text/plain"))],
        data={"folder_id": folder_id},
        headers=headers,
    ).json()
    assert bp["question_bank_count"] == 90
    assert bp["matched_answers_count"] == 90

    # Generate 15 disjoint sets × 6 questions/set (2 per chapter) = 90 unique questions!
    topics = bp["topics"]
    for t in topics:
        t["question_count"] = 2

    batch = client.post(
        "/api/quizzes/generate-batch",
        json={
            "blueprint_id": bp["id"],
            "folder_id": folder_id,
            "title": "CNXHKH",
            "duration_minutes": 15,
            "topics": topics,
            "num_sets": 15,
            "create_new_folder_name": "CNXHKH — Bộ 15 đề",
        },
        headers=headers,
    )
    assert batch.status_code == 200, batch.text
    bdata = batch.json()
    assert bdata["total_sets"] == 15
    assert bdata["unique_questions_used"] == 90
    assert bdata["folder_name"] == "CNXHKH — Bộ 15 đề"

    # Assert 0% overlap across all 15 exam sets!
    all_stems = []
    for idx_q, qz in enumerate(bdata["quizzes"], start=1):
        assert qz["title"] == f"CNXHKH — Đề số {idx_q:02d}"
        assert len(qz["questions"]) == 6
        all_stems.extend(q["question"] for q in qz["questions"])
    assert len(all_stems) == 90
    assert len(set(all_stems)) == 90

    # Test Practice Mode (mode="practice"): unlimited time, cloud auto-save, resumes cleanly!
    first_quiz = bdata["quizzes"][0]
    practice = client.post(
        f"/api/quizzes/{first_quiz['id']}/attempts/start",
        json={"mode": "practice", "force_new": True},
        headers=headers,
    ).json()
    assert practice["mode"] == "practice"
    assert practice["duration_seconds"] == 0
    assert practice["remaining_seconds"] > 100000

    # Save 1 correct answer & resume
    q0 = first_quiz["questions"][0]
    client.patch(
        f"/api/attempts/{practice['id']}/progress",
        json={"answers": {q0["id"]: q0["correct_index"]}, "flagged": []},
        headers=headers,
    )
    resumed = client.post(
        f"/api/quizzes/{first_quiz['id']}/attempts/start",
        json={"mode": "practice"},
        headers=headers,
    ).json()
    assert resumed["id"] == practice["id"]
    assert resumed["answers"][q0["id"]] == q0["correct_index"]


def test_password_protected_folder_sharing_and_cloning(client: TestClient):
    """Verify password-protected folder sharing, token invalidation on password change, and full-folder clone."""
    owner = client.post("/api/auth/register", json={"display_name": "Chủ Thư Mục"}).json()
    h_owner = {"X-Device-Token": owner["device_token"]}
    friend = client.post("/api/auth/register", json={"display_name": "Bạn Cùng Lớp"}).json()
    h_friend = {"X-Device-Token": friend["device_token"]}

    folder = client.post("/api/folders", json={"name": "Bộ đề CNXHKH Mật", "color": "#2563EB"}, headers=h_owner).json()
    bp = client.post(f"/api/blueprints/sample?folder_id={folder['id']}", headers=h_owner).json()
    q1 = client.post(
        "/api/quizzes/generate",
        json={
            "blueprint_id": bp["id"],
            "folder_id": folder["id"],
            "title": "Đề số 01",
            "duration_minutes": 15,
            "topics": bp["topics"],
            "use_demo": True,
        },
        headers=h_owner,
    ).json()

    # Enable folder sharing WITH password
    shared = client.patch(
        f"/api/folders/{folder['id']}",
        json={"is_shared": True, "share_password": "cnxhkh2026"},
        headers=h_owner,
    ).json()
    assert shared["is_shared"] is True
    assert shared["has_password"] is True
    share_code = shared["share_code"]
    assert share_code

    # 1. Locked before password -> quizzes MUST NOT leak!
    locked_view = client.get(f"/api/share/folder/{share_code}").json()
    assert locked_view["locked"] is True
    assert locked_view["has_password"] is True
    assert locked_view["quiz_count"] == 1
    assert locked_view["quizzes"] == []

    # Friend cannot access quiz inside locked folder without access token
    assert client.get(f"/api/quizzes/{q1['id']}", headers=h_friend).status_code == 403

    # 2. Wrong password rejected with 403
    wrong = client.post(f"/api/share/folder/{share_code}/unlock", json={"password": "wrong"})
    assert wrong.status_code == 403

    # 3. Correct password unlocks and issues access token
    unlocked = client.post(f"/api/share/folder/{share_code}/unlock", json={"password": "cnxhkh2026"}).json()
    assert unlocked["locked"] is False
    assert len(unlocked["quizzes"]) == 1
    access_token = unlocked["access_token"]
    assert access_token

    # Friend can now read quiz & start attempt using X-Folder-Access-Token
    h_friend_unlocked = {**h_friend, "X-Folder-Access-Token": access_token}
    assert client.get(f"/api/quizzes/{q1['id']}", headers=h_friend_unlocked).status_code == 200
    att = client.post(f"/api/quizzes/{q1['id']}/attempts/start", json={"mode": "practice"}, headers=h_friend_unlocked)
    assert att.status_code == 200

    # Friend can clone the entire shared folder into their own private workspace
    cloned_folder = client.post(f"/api/share/folder/{share_code}/clone", headers=h_friend_unlocked).json()
    assert cloned_folder["user_id"] == friend["user"]["id"]
    assert cloned_folder["quiz_count"] == 1

    # 4. Owner changes password -> old access_token is IMMEDIATELY invalidated!
    client.patch(f"/api/folders/{folder['id']}", json={"share_password": "matkhauMoi99"}, headers=h_owner)
    assert client.get(f"/api/quizzes/{q1['id']}", headers=h_friend_unlocked).status_code == 403
    assert client.get(f"/api/share/folder/{share_code}", headers={"X-Folder-Access-Token": access_token}).json()["locked"] is True


def test_two_column_merged_options_recovery():
    """Verify 2-column (A/C + B/D) and (A/B + C/D) merged options split cleanly while keeping author initials intact."""
    from app.mcq_parser import StyledLine, parse_vietnamese_mcq_bank

    text = """
Chương 1: NHẬP MÔN
Câu 1: Học thuyết về hình thái kinh tế - xã hội do ai khởi xướng?
A. Ph. Ăngghen và V.I. Lênin C. Các Mác và Xanh Ximong
B. Các Mác và Ph. Ăngghen D. Các Mác và V.I. Lênin
Câu 2: Các nhà kinh tế chính trị cổ điển Anh tiêu biểu là ai?
A. Ph. Hêghen, L. Phoiơbắc
B. W. Petty, A. Smith, D. Ricardo
C. Xanh Ximông, S. Phuriê
D. Các Mác, Ph. Ăngghen
Câu 3: Mô hình OSI có bao nhiêu tầng?
A. 4 tầng B. 5 tầng
C. 7 tầng D. 9 tầng
Câu 4: Câu 1 dòng 4 đáp án?
A. Đúng 1 B. Đúng 2 C. Đúng 3 D. Đúng 4
Câu 5: Câu kiểm tra thêm?
A. Một
B. Hai
C. Ba
D. Bốn
ĐÁP ÁN CHƯƠNG 1
1.B 2.B 3.C 4.D 5.A
"""
    bank = parse_vietnamese_mcq_bank([StyledLine(text=l) for l in text.splitlines() if l.strip()], "Test")
    assert bank.total_questions == 5
    q1 = bank.questions[0]
    assert q1["options"] == [
        "Ph. Ăngghen và V.I. Lênin",
        "Các Mác và Ph. Ăngghen",
        "Các Mác và Xanh Ximong",
        "Các Mác và V.I. Lênin",
    ]
    assert q1["correct_index"] == 1

    # Author initials 'A. Smith, D. Ricardo' must NOT be split when all 4 options already exist
    q2 = bank.questions[1]
    assert len(q2["options"]) == 4
    assert q2["options"][1] == "W. Petty, A. Smith, D. Ricardo"

    q3 = bank.questions[2]
    assert q3["options"] == ["4 tầng", "5 tầng", "7 tầng", "9 tầng"]
    assert q3["correct_index"] == 2

    q4 = bank.questions[3]
    assert q4["options"] == ["Đúng 1", "Đúng 2", "Đúng 3", "Đúng 4"]
    assert q4["correct_index"] == 3




