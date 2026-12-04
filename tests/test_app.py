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


def test_guest_mode_isolation_and_owner_access_code(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Verify Guest-Only share mode blocks all creator/AI/clone APIs and OWNER_ACCESS_CODE locks root app."""
    from app.config import get_settings

    ip_owner = {"X-Forwarded-For": "10.20.30.40"}
    ip_guest = {"X-Forwarded-For": "50.60.70.80"}

    # 1. Owner registers & creates a password-protected shared folder + quiz
    owner = client.post("/api/auth/register", json={"display_name": "Chủ Sở Hữu"}, headers=ip_owner).json()
    assert owner["user"]["role"] == "owner"
    assert not owner["device_token"].startswith("gst_")
    h_owner = {"X-Device-Token": owner["device_token"], **ip_owner}

    folder = client.post("/api/folders", json={"name": "Thư mục Thi Chung", "color": "#4F46E5"}, headers=h_owner).json()
    bp = client.post(f"/api/blueprints/sample?folder_id={folder['id']}", headers=h_owner).json()
    quiz = client.post(
        "/api/quizzes/generate",
        json={
            "blueprint_id": bp["id"],
            "folder_id": folder["id"],
            "title": "Đề Thi Chia Sẻ",
            "duration_minutes": 15,
            "topics": bp["topics"],
            "use_demo": True,
        },
        headers=h_owner,
    ).json()

    shared_folder = client.patch(
        f"/api/folders/{folder['id']}",
        json={"is_shared": True, "share_password": "lop12a"},
        headers=h_owner,
    ).json()
    shared_quiz = client.patch(f"/api/quizzes/{quiz['id']}", json={"is_shared": True}, headers=h_owner).json()

    # 2. Visitor registers via share link in Guest-Only mode
    guest = client.post(
        "/api/auth/register",
        json={"display_name": "Khách Làm Bài", "guest_mode": True},
        headers=ip_guest,
    ).json()
    assert guest["user"]["role"] == "guest"
    assert guest["default_folder"] is None
    assert guest["device_token"].startswith("gst_")
    h_guest = {"X-Device-Token": guest["device_token"], **ip_guest}

    # Guest identify returns role="guest"
    ident = client.get("/api/auth/identify", headers=h_guest).json()
    assert ident["authenticated"] is True
    assert ident["user"]["role"] == "guest"

    # 3. Guest is strictly BLOCKED (403) from all creator, upload, AI, folder, and clone endpoints
    assert client.get("/api/workspace", headers=h_guest).status_code == 403
    assert client.get("/api/folders", headers=h_guest).status_code == 403
    assert client.post("/api/folders", json={"name": "Hack"}, headers=h_guest).status_code == 403
    assert client.get("/api/quizzes", headers=h_guest).status_code == 403
    assert client.post("/api/blueprints/sample", headers=h_guest).status_code == 403
    assert (
        client.post(
            "/api/blueprints/analyze",
            files=[("files", ("note.txt", b"Hello", "text/plain"))],
            headers=h_guest,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/quizzes/generate",
            json={
                "blueprint_id": bp["id"],
                "folder_id": folder["id"],
                "title": "Hack",
                "duration_minutes": 10,
                "topics": bp["topics"],
                "use_demo": True,
            },
            headers=h_guest,
        ).status_code
        == 403
    )
    assert client.post("/api/settings/ai-key", json={"api_key": "fake-key"}, headers=h_guest).status_code == 403
    assert client.post(f"/api/share/{shared_quiz['share_code']}/clone", headers=h_guest).status_code == 403

    # 4. Guest CAN unlock the shared folder, take the exam, save progress, and submit!
    unlocked = client.post(
        f"/api/share/folder/{shared_folder['share_code']}/unlock",
        json={"password": "lop12a"},
    ).json()
    h_guest_unlocked = {**h_guest, "X-Folder-Access-Token": unlocked["access_token"]}

    # Cloning the shared folder is STILL blocked for guests!
    assert client.post(f"/api/share/folder/{shared_folder['share_code']}/clone", headers=h_guest_unlocked).status_code == 403

    # Opening quiz, starting attempt, saving progress, submitting, and reading result ALL work!
    assert client.get(f"/api/quizzes/{quiz['id']}", headers=h_guest_unlocked).status_code == 200
    att = client.post(
        f"/api/quizzes/{quiz['id']}/attempts/start",
        json={"mode": "exam"},
        headers=h_guest_unlocked,
    ).json()
    q0 = quiz["questions"][0]
    save = client.patch(
        f"/api/attempts/{att['id']}/progress",
        json={"answers": {q0["id"]: q0["correct_index"]}, "flagged": []},
        headers=h_guest_unlocked,
    )
    assert save.status_code == 200
    sub = client.post(
        f"/api/attempts/{att['id']}/submit",
        json={"answers": {q0["id"]: q0["correct_index"]}, "flagged": []},
        headers=h_guest_unlocked,
    )
    assert sub.status_code == 200
    assert sub.json()["attempt"]["score_correct"] == 1
    assert client.get(f"/api/attempts/{att['id']}/result", headers=h_guest_unlocked).status_code == 200

    # 5. Enable OWNER_ACCESS_CODE -> locks root app creation & hides owner profile from IP auto-resume
    monkeypatch.setenv("OWNER_ACCESS_CODE", "admin-bi-mat-2026")
    get_settings.cache_clear()
    try:
        ident_locked = client.get("/api/auth/identify", headers=ip_owner).json()
        assert ident_locked["owner_lock_enabled"] is True
        # Owner profile must NOT leak into IP resume suggestions when OWNER_ACCESS_CODE is active
        assert all(p["id"] != owner["user"]["id"] for p in ident_locked["ip_matched_users"])
        # Direct resume-by-ip on owner account must be rejected
        assert (
            client.post("/api/auth/resume-by-ip", json={"user_id": owner["user"]["id"]}, headers=ip_owner).status_code
            == 403
        )

        # Registering as owner without or with wrong code -> 403
        assert (
            client.post("/api/auth/register", json={"display_name": "Kẻ Lạ"}, headers=ip_guest).status_code == 403
        )
        assert (
            client.post(
                "/api/auth/register",
                json={"display_name": "Kẻ Lạ", "owner_access_code": "sai-ma"},
                headers=ip_guest,
            ).status_code
            == 403
        )

        # Registering as GUEST still succeeds without owner code (for share links!)
        guest2 = client.post(
            "/api/auth/register",
            json={"display_name": "Học Sinh 2", "guest_mode": True},
            headers=ip_guest,
        )
        assert guest2.status_code == 200
        assert guest2.json()["user"]["role"] == "guest"

        # Registering as owner with the exact OWNER_ACCESS_CODE succeeds!
        owner2 = client.post(
            "/api/auth/register",
            json={"display_name": "Quản Trị 2", "owner_access_code": "admin-bi-mat-2026"},
            headers=ip_guest,
        )
        assert owner2.status_code == 200
        assert owner2.json()["user"]["role"] == "owner"
        assert (
            client.get("/api/workspace", headers={"X-Device-Token": owner2.json()["device_token"]}).status_code == 200
        )
    finally:
        monkeypatch.delenv("OWNER_ACCESS_CODE", raising=False)
        get_settings.cache_clear()


def test_reference_rag_chapter_and_vietnamese_retrieval():
    """Verify Vietnamese textbook chunker & retriever prioritizes the matching chapter and exact concepts."""
    from app.reference_rag import chunk_reference_documents, retrieve_passages_for_batch, retrieve_passages_for_question

    textbook = """
Chương 1: NHẬP MÔN CHỦ NGHĨA XÃ HỘI KHOA HỌC
Chủ nghĩa xã hội khoa học ra đời vào những năm 40 của thế kỷ XIX dựa trên tiền đề kinh tế - xã hội, khoa học tự nhiên và tư tưởng lý luận.
Ba phát minh lớn của khoa học tự nhiên là học thuyết tiến hóa, định luật bảo toàn và chuyển hóa năng lượng, học thuyết tế bào.

Chương 6: VẤN ĐỀ DÂN TỘC VÀ TÔN GIÁO TRONG THỜI KỲ QUÁ ĐỘ LÊN CHỦ NGHĨA XÃ HỘI
1. Chính sách dân tộc của Đảng và Nhà nước Việt Nam hiện nay
Thực hiện chính sách dân tộc phát triển toàn diện về chính trị, kinh tế, văn hóa, xã hội, an ninh - quốc phòng ở các địa bàn dân tộc thiểu số, vùng biên giới, rừng núi, hải đảo.
Tăng cường khối đại đoàn kết toàn dân tộc trên nguyên tắc bình đẳng, đoàn kết, tôn trọng và giúp nhau cùng phát triển.
"""
    passages = chunk_reference_documents(
        [{"document_title": "Giáo trình CNXHKH (Bộ GD&ĐT)", "extracted_content": textbook}],
        chunk_size=500,
        overlap=80,
    )
    assert len(passages) >= 2

    q_ch6 = {
        "id": "q_9",
        "topic_title": "Chương 6: VẤN ĐỀ DÂN TỘC VÀ TÔN GIÁO TRONG THỜI KỲ QUÁ ĐỘ",
        "question": "Chọn phương án ĐÚNG về thực hiện chính sách dân tộc hiện nay ở Việt Nam?",
        "options": [
            "Phát triển toàn diện về chính trị, kinh tế, văn hóa, xã hội, an ninh – quốc phòng ở các địa bàn dân tộc thiểu số, vùng biên giới, rừng núi, hải đảo",
            "Phát triển ở các vùng có nền kinh tế phát triển gắn với hợp tác tài chính quốc tế",
            "Chỉ tập trung hạ tầng giao thông và du lịch",
            "Mở rộng liên kết vùng miền núi và đồng bằng",
        ],
        "correct_index": 0,
    }
    snippet = retrieve_passages_for_question(passages, q_ch6, top_k=1)
    assert "Chương 6" in snippet
    assert "địa bàn dân tộc thiểu số, vùng biên giới, rừng núi, hải đảo" in snippet

    batch_snippet = retrieve_passages_for_batch(passages, [q_ch6])
    assert "Giáo trình CNXHKH" in batch_snippet
    assert "Chương 6" in batch_snippet


def test_folder_references_and_ai_explanations_owner_only(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Verify folder textbook references, single + batch AI explanations with cloud caching, and strict guest 403."""
    import json
    from types import SimpleNamespace
    import app.ai_service as ai_mod
    from app.config import get_settings

    owner = client.post("/api/auth/register", json={"display_name": "Chủ Đề"}).json()
    h_owner = {"X-Device-Token": owner["device_token"]}
    guest = client.post("/api/auth/register", json={"display_name": "Khách Xem", "guest_mode": True}).json()
    h_guest = {"X-Device-Token": guest["device_token"]}

    folder = client.post("/api/folders", json={"name": "CNXHKH 1300", "color": "#7C3AED"}, headers=h_owner).json()

    # Create a 3-question MCQ-bank quiz (default generic explanations!)
    bank_txt = """
Chương 6: VẤN ĐỀ DÂN TỘC VÀ TÔN GIÁO
Câu 1: Chọn phương án ĐÚNG về thực hiện chính sách dân tộc hiện nay ở Việt Nam?
A. Phát triển toàn diện về chính trị, kinh tế, văn hóa, xã hội, an ninh – quốc phòng ở vùng dân tộc thiểu số
B. Chỉ phát triển du lịch biên giới
C. Chỉ tập trung tài chính quốc tế
D. Không đầu tư vùng hải đảo
Câu 2: Nguyên tắc cơ bản trong giải quyết vấn đề dân tộc theo V.I. Lênin gồm mấy nội dung?
A. 2 nội dung
B. 3 nội dung
C. 4 nội dung
D. 5 nội dung
Câu 3: Đặc trưng nổi bật của quan hệ dân tộc ở Việt Nam là gì?
A. Phân tán hoàn toàn
B. Cư trú xen kẽ và truyền thống đoàn kết lâu đời
C. Không có sự chênh lệch phát triển
D. Chỉ gồm 10 dân tộc
Câu 4: Chính sách tôn giáo của Đảng ta hiện nay là gì?
A. Tôn trọng quyền tự do tín ngưỡng, tôn giáo và không tín ngưỡng, tôn giáo
B. Cấm mọi hoạt động tôn giáo
C. Bắt buộc theo một tôn giáo duy nhất
D. Không quản lý hoạt động tôn giáo
Câu 5: Bản chất của tôn giáo theo quan điểm chủ nghĩa Mác - Lênin là gì?
A. Một hình thái ý thức xã hội phản ánh hư ảo hiện thực khách quan
B. Một học thuyết kinh tế
C. Một tổ chức quân sự
D. Một định luật vật lý
ĐÁP ÁN CHƯƠNG 6
1.A 2.B 3.B 4.A 5.A
""".encode("utf-8")

    bp = client.post(
        "/api/blueprints/analyze",
        files=[("files", ("cnxhkh_bank.txt", bank_txt, "text/plain"))],
        data={"folder_id": folder["id"]},
        headers=h_owner,
    ).json()
    topics = bp["topics"]
    topics[0]["question_count"] = 3
    quiz = client.post(
        "/api/quizzes/generate",
        json={
            "blueprint_id": bp["id"],
            "folder_id": folder["id"],
            "title": "CNXHKH — Đề số 01",
            "duration_minutes": 15,
            "topics": topics,
        },
        headers=h_owner,
    ).json()
    assert len(quiz["questions"]) == 3
    q0_id = quiz["questions"][0]["id"]

    # Share folder publicly so guest can read the quiz
    shared_folder = client.patch(
        f"/api/folders/{folder['id']}",
        json={"is_shared": True},
        headers=h_owner,
    ).json()
    assert shared_folder["is_shared"] is True

    # 1. Owner uploads a Reference Textbook into the folder
    ref_txt = """
Chương 6: VẤN ĐỀ DÂN TỘC VÀ TÔN GIÁO
Chính sách dân tộc của Việt Nam là phát triển toàn diện về chính trị, kinh tế, văn hóa, xã hội, an ninh - quốc phòng ở vùng dân tộc thiểu số, biên giới, rừng núi, hải đảo.
Cương lĩnh dân tộc của V.I. Lênin gồm 3 nội dung: các dân tộc hoàn toàn bình đẳng, được quyền tự quyết, và liên hiệp công nhân tất cả các dân tộc.
Tôn giáo là một hình thái ý thức xã hội phản ánh hư ảo hiện thực khách quan; Đảng tôn trọng quyền tự do tín ngưỡng, tôn giáo và không tín ngưỡng, tôn giáo.
""".encode("utf-8")
    ref_resp = client.post(
        f"/api/folders/{folder['id']}/references",
        files=[("files", ("Giao_trinh_CNXHKH.txt", ref_txt, "text/plain"))],
        data={"title": "Giáo trình CNXHKH chuẩn"},
        headers=h_owner,
    )
    assert ref_resp.status_code == 200, ref_resp.text
    ref_doc = ref_resp.json()
    assert ref_doc["document_title"] == "Giáo trình CNXHKH chuẩn"
    assert ref_doc["char_count"] > 100

    # Workspace & folder list accurately report reference_count == 1
    ws = client.get("/api/workspace", headers=h_owner).json()
    f_ws = next(f for f in ws["folders"] if f["id"] == folder["id"])
    assert f_ws["reference_count"] == 1

    # 2. Guest is STRICTLY BLOCKED (403) from references & all AI explanation endpoints!
    assert client.get(f"/api/folders/{folder['id']}/references", headers=h_guest).status_code == 403
    assert (
        client.post(
            f"/api/folders/{folder['id']}/references",
            files=[("files", ("x.txt", ref_txt, "text/plain"))],
            headers=h_guest,
        ).status_code
        == 403
    )
    assert client.delete(f"/api/folders/{folder['id']}/references/{ref_doc['id']}", headers=h_guest).status_code == 403
    assert client.post(f"/api/quizzes/{quiz['id']}/questions/{q0_id}/explain", headers=h_guest).status_code == 403
    assert client.post(f"/api/quizzes/{quiz['id']}/explain-all", headers=h_guest).status_code == 403

    # 3. Mock Gemini client & verify textbook RAG injection + cloud caching + batch explain
    captured_inputs: list[str] = []

    class FakeInteractions:
        def create(self, **kwargs):
            inp = str(kwargs.get("input") or "")
            captured_inputs.append(inp)
            schema = (kwargs.get("response_format") or {}).get("schema") or {}
            if "items" in (schema.get("properties") or {}):
                # Batch response: extract all IDs from input
                import re

                ids = re.findall(r"^ID:\s*(\S+)", inp, flags=re.MULTILINE)
                payload = {
                    "items": [
                        {
                            "id": qid,
                            "explanation": f"**Vì sao đúng:** Theo Giáo trình CNXHKH chuẩn, nội dung câu `{qid}` bám sát lý luận Chương 6.\n**Phân tích các phương án sai:** Các phương án nhiễu đều thu hẹp hoặc sai lệch bản chất.\n**Mẹo ghi nhớ:** Gắn từ khóa cốt lõi Chương 6.",
                            "source_excerpt": "Giáo trình CNXHKH chuẩn — Chương 6",
                        }
                        for qid in ids
                    ]
                }
            else:
                payload = {
                    "explanation": "**Vì sao đúng:** Theo Giáo trình CNXHKH chuẩn, đây là nội dung cốt lõi của Chương 6.\n**Phân tích các phương án sai:** Các phương án khác phiến diện hoặc trái quan điểm giáo trình.\n**Mẹo ghi nhớ:** Ghi nhớ từ khóa trọng tâm Chương 6.",
                    "source_excerpt": "Giáo trình CNXHKH chuẩn — Chương 6",
                }
            return SimpleNamespace(output_text=json.dumps(payload, ensure_ascii=False))

    class FakeGenaiClient:
        def __init__(self, api_key: str):
            self.interactions = FakeInteractions()

    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestFakeKey1234567890")
    get_settings.cache_clear()
    monkeypatch.setattr(ai_mod.genai, "Client", FakeGenaiClient)
    try:
        # 3a. Single-question AI explain uses textbook RAG & caches to DB
        exp1 = client.post(f"/api/quizzes/{quiz['id']}/questions/{q0_id}/explain", headers=h_owner)
        assert exp1.status_code == 200, exp1.text
        d1 = exp1.json()
        assert d1["cached"] is False
        assert "**Vì sao đúng:**" in d1["explanation"]
        assert "Giáo trình CNXHKH chuẩn" in d1["used_reference_titles"]
        assert len(captured_inputs) == 1
        assert "<GIAO_TRINH_THAM_KHAO>" in captured_inputs[0]

        # 3b. Calling again without force returns cached=True WITHOUT calling Gemini again!
        exp1_cached = client.post(f"/api/quizzes/{quiz['id']}/questions/{q0_id}/explain", headers=h_owner).json()
        assert exp1_cached["cached"] is True
        assert len(captured_inputs) == 1

        # 3c. Batch explain-all (only_missing=True) skips q0 (already explained) and explains the remaining 2!
        batch_exp = client.post(
            f"/api/quizzes/{quiz['id']}/explain-all",
            json={"only_missing": True},
            headers=h_owner,
        )
        assert batch_exp.status_code == 200, batch_exp.text
        bd = batch_exp.json()
        assert bd["skipped_count"] == 1
        assert bd["explained_count"] == 2
        assert bd["total_questions"] == 3
        assert "Giáo trình CNXHKH chuẩn" in bd["used_reference_titles"]

        # 3d. Shared-link GUEST opening the quiz immediately sees ALL 3 pre-generated detailed explanations!
        guest_quiz = client.get(f"/api/quizzes/{quiz['id']}", headers=h_guest)
        assert guest_quiz.status_code == 200
        for q in guest_quiz.json()["questions"]:
            assert "**Vì sao đúng:**" in q["explanation"]
            assert "Giáo trình CNXHKH chuẩn" in q["source_excerpt"]

        # 3e. Owner can delete reference textbook cleanly
        del_ref = client.delete(f"/api/folders/{folder['id']}/references/{ref_doc['id']}", headers=h_owner)
        assert del_ref.status_code == 200
        assert client.get(f"/api/folders/{folder['id']}/references", headers=h_owner).json() == []

        # 3f. Confirm prompt focuses strictly on the correct answer (no distractor list sent)
        assert "Phương án nhiễu:" not in captured_inputs[0]
        assert "Đáp án ĐÚNG (chỉ giải thích đáp án này):" in captured_inputs[0]
    finally:
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        get_settings.cache_clear()


def test_free_access_catalog_and_locked_folder_preview(client: TestClient):
    """Verify Free Access section on top + Password-Protected section below without leaking private content."""
    owner = client.post("/api/auth/register", json={"display_name": "Chủ Khóa Học"}).json()
    h_owner = {"X-Device-Token": owner["device_token"]}
    guest = client.post("/api/auth/register", json={"display_name": "Khách Dùng Thử", "guest_mode": True}).json()
    h_guest = {"X-Device-Token": guest["device_token"]}

    # Shared password-protected folder + 1 private folder that MUST NEVER leak
    pub_folder = client.post("/api/folders", json={"name": "Trọn bộ CNXHKH", "color": "#7C3AED"}, headers=h_owner).json()
    priv_folder = client.post("/api/folders", json={"name": "Thư mục Riêng Tư", "color": "#DC2626"}, headers=h_owner).json()

    bp = client.post(f"/api/blueprints/sample?folder_id={pub_folder['id']}", headers=h_owner).json()
    q_free = client.post(
        "/api/quizzes/generate",
        json={
            "blueprint_id": bp["id"],
            "folder_id": pub_folder["id"],
            "title": "Đề Dùng Thử 01",
            "duration_minutes": 10,
            "topics": bp["topics"],
            "use_demo": True,
        },
        headers=h_owner,
    ).json()
    q_locked = client.post(
        "/api/quizzes/generate",
        json={
            "blueprint_id": bp["id"],
            "folder_id": pub_folder["id"],
            "title": "Đề Nâng Cao 02 (Khóa MK)",
            "duration_minutes": 15,
            "topics": bp["topics"],
            "use_demo": True,
        },
        headers=h_owner,
    ).json()

    # Mark q_free as Free Access (is_shared=True), keep q_locked private under folder password
    client.patch(f"/api/quizzes/{q_free['id']}", json={"is_shared": True}, headers=h_owner)
    shared_f = client.patch(
        f"/api/folders/{pub_folder['id']}",
        json={"is_shared": True, "share_password": "vip2026"},
        headers=h_owner,
    ).json()

    # 1. Public catalog shows Free Access quizzes on top & password-protected folders below (never private folders!)
    cat = client.get("/api/public/catalog").json()
    assert len(cat["free_quizzes"]) == 1
    assert cat["free_quizzes"][0]["id"] == q_free["id"]
    assert len(cat["protected_folders"]) == 1
    pf = cat["protected_folders"][0]
    assert pf["folder_name"] == "Trọn bộ CNXHKH"
    assert pf["has_password"] is True
    assert pf["total_quiz_count"] == 2
    assert pf["free_quiz_count"] == 1
    assert pf["locked_quiz_count"] == 1
    assert all(f["folder_id"] != priv_folder["id"] for f in cat["protected_folders"])

    # 2. Locked shared folder view splits into free_quizzes (playable) + locked_preview (metadata only)
    sf_locked = client.get(f"/api/share/folder/{shared_f['share_code']}").json()
    assert sf_locked["locked"] is True
    assert sf_locked["quizzes"] == []
    assert [q["id"] for q in sf_locked["free_quizzes"]] == [q_free["id"]]
    assert [q["id"] for q in sf_locked["locked_preview"]] == [q_locked["id"]]

    # 3. Guest can IMMEDIATELY open & practice the Free Access quiz WITHOUT a password!
    assert client.get(f"/api/quizzes/{q_free['id']}", headers=h_guest).status_code == 200
    free_att = client.post(f"/api/quizzes/{q_free['id']}/attempts/start", json={"mode": "practice"}, headers=h_guest)
    assert free_att.status_code == 200

    # 4. Guest CANNOT open the locked quiz without unlocking the folder password!
    assert client.get(f"/api/quizzes/{q_locked['id']}", headers=h_guest).status_code == 403

    # 5. Once unlocked with password, guest can open & take q_locked too!
    unlocked = client.post(
        f"/api/share/folder/{shared_f['share_code']}/unlock",
        json={"password": "vip2026"},
    ).json()
    assert unlocked["locked"] is False
    assert len(unlocked["quizzes"]) == 2
    assert (
        client.get(
            f"/api/quizzes/{q_locked['id']}",
            headers={**h_guest, "X-Folder-Access-Token": unlocked["access_token"]},
        ).status_code
        == 200
    )


def test_add_existing_and_new_quizzes_into_existing_folder(client: TestClient):
    """Verify bulk move/copy into an existing folder + sequential numbering & unused-question sampling when appending."""
    owner = client.post("/api/auth/register", json={"display_name": "Chủ Thư Mục"}).json()
    h_owner = {"X-Device-Token": owner["device_token"]}
    guest = client.post("/api/auth/register", json={"display_name": "Khách", "guest_mode": True}).json()
    h_guest = {"X-Device-Token": guest["device_token"]}

    src_folder = client.post("/api/folders", json={"name": "Thư mục Nguồn", "color": "#2563EB"}, headers=h_owner).json()
    dst_folder = client.post("/api/folders", json={"name": "Thư mục Đích", "color": "#7C3AED"}, headers=h_owner).json()

    # Build a 20-question MCQ bank
    lines = ["NGÂN HÀNG 20 CÂU", "Chương 1: CHỦ ĐỀ 1"]
    ans = []
    for i in range(1, 21):
        lines.extend(
            [
                f"Câu {i}: Câu hỏi độc lập số {i} là gì?",
                f"A. Phương án A{i}",
                f"B. Phương án B{i}",
                f"C. Phương án C{i}",
                f"D. Phương án D{i}",
            ]
        )
        ans.append(f"{i}.A")
    lines.extend(["ĐÁP ÁN CHƯƠNG 1", " ".join(ans)])
    bank_bytes = "\n".join(lines).encode("utf-8")

    bp = client.post(
        "/api/blueprints/analyze",
        files=[("files", ("bank20.txt", bank_bytes, "text/plain"))],
        data={"folder_id": dst_folder["id"]},
        headers=h_owner,
    ).json()
    topics = bp["topics"]
    topics[0]["question_count"] = 4

    # 1. Generate initial 2 sets (Đề số 01, Đề số 02) into dst_folder -> uses 8 questions
    b1 = client.post(
        "/api/quizzes/generate-batch",
        json={
            "blueprint_id": bp["id"],
            "folder_id": dst_folder["id"],
            "title": "CNXHKH",
            "duration_minutes": 10,
            "topics": topics,
            "num_sets": 2,
        },
        headers=h_owner,
    ).json()
    assert [q["title"] for q in b1["quizzes"]] == ["CNXHKH — Đề số 01", "CNXHKH — Đề số 02"]
    stems_wave1 = {q_item["question"] for qz in b1["quizzes"] for q_item in qz["questions"]}
    assert len(stems_wave1) == 8

    # 2. Append 2 MORE sets directly into dst_folder -> auto-numbers Đề số 03, Đề số 04 & picks 8 UNUSED questions!
    b2 = client.post(
        "/api/quizzes/generate-batch",
        json={
            "blueprint_id": bp["id"],
            "folder_id": dst_folder["id"],
            "title": "CNXHKH",
            "duration_minutes": 10,
            "topics": topics,
            "num_sets": 2,
        },
        headers=h_owner,
    ).json()
    assert [q["title"] for q in b2["quizzes"]] == ["CNXHKH — Đề số 03", "CNXHKH — Đề số 04"]
    stems_wave2 = {q_item["question"] for qz in b2["quizzes"] for q_item in qz["questions"]}
    assert len(stems_wave2) == 8
    assert stems_wave1.isdisjoint(stems_wave2)

    # 3. Create 2 quizzes in src_folder, copy 1 and move 1 into dst_folder
    bp_sample = client.post(f"/api/blueprints/sample?folder_id={src_folder['id']}", headers=h_owner).json()
    q_extra_1 = client.post(
        "/api/quizzes/generate",
        json={
            "blueprint_id": bp_sample["id"],
            "folder_id": src_folder["id"],
            "title": "Đề Phụ 1",
            "duration_minutes": 10,
            "topics": bp_sample["topics"],
            "use_demo": True,
        },
        headers=h_owner,
    ).json()
    q_extra_2 = client.post(
        "/api/quizzes/generate",
        json={
            "blueprint_id": bp_sample["id"],
            "folder_id": src_folder["id"],
            "title": "Đề Phụ 2",
            "duration_minutes": 10,
            "topics": bp_sample["topics"],
            "use_demo": True,
        },
        headers=h_owner,
    ).json()

    # Guest blocked with 403
    assert (
        client.post(
            f"/api/folders/{dst_folder['id']}/add-quizzes",
            json={"quiz_ids": [q_extra_1["id"]], "mode": "move"},
            headers=h_guest,
        ).status_code
        == 403
    )

    # Copy q_extra_1 into dst_folder -> original stays in src_folder
    copy_res = client.post(
        f"/api/folders/{dst_folder['id']}/add-quizzes",
        json={"quiz_ids": [q_extra_1["id"]], "mode": "copy"},
        headers=h_owner,
    )
    assert copy_res.status_code == 200, copy_res.text
    assert copy_res.json()["added_count"] == 1
    assert copy_res.json()["folder_quiz_count"] == 5
    assert len(client.get(f"/api/quizzes?folder_id={src_folder['id']}", headers=h_owner).json()) == 2

    # Move q_extra_2 into dst_folder -> removed from src_folder, now in dst_folder
    move_res = client.post(
        f"/api/folders/{dst_folder['id']}/add-quizzes",
        json={"quiz_ids": [q_extra_2["id"]], "mode": "move"},
        headers=h_owner,
    )
    assert move_res.status_code == 200, move_res.text
    assert move_res.json()["added_count"] == 1
    assert move_res.json()["folder_quiz_count"] == 6
    assert len(client.get(f"/api/quizzes?folder_id={src_folder['id']}", headers=h_owner).json()) == 1


def test_recent_score_history_and_mistakes_bank_mastery(client: TestClient):
    """Verify recent scores on every quiz card (owner & guest) + cross-quiz mistakes aggregation & mastery."""
    owner = client.post("/api/auth/register", json={"display_name": "Học Viên A"}).json()
    h_owner = {"X-Device-Token": owner["device_token"]}
    guest = client.post("/api/auth/register", json={"display_name": "Khách Ôn Thi", "guest_mode": True}).json()
    h_guest = {"X-Device-Token": guest["device_token"]}

    folder = client.post("/api/folders", json={"name": "Bộ Đề Ôn Tập", "color": "#7C3AED"}, headers=h_owner).json()
    bp = client.post(f"/api/blueprints/sample?folder_id={folder['id']}", headers=h_owner).json()

    q1 = client.post(
        "/api/quizzes/generate",
        json={
            "blueprint_id": bp["id"],
            "folder_id": folder["id"],
            "title": "Đề 01",
            "duration_minutes": 10,
            "topics": bp["topics"],
            "use_demo": True,
        },
        headers=h_owner,
    ).json()
    q2 = client.post(
        "/api/quizzes/generate",
        json={
            "blueprint_id": bp["id"],
            "folder_id": folder["id"],
            "title": "Đề 02",
            "duration_minutes": 10,
            "topics": bp["topics"],
            "use_demo": True,
        },
        headers=h_owner,
    ).json()

    # Share folder publicly (no password) & mark q1 Free Access so we can verify Guest scores too
    client.patch(f"/api/quizzes/{q1['id']}", json={"is_shared": True}, headers=h_owner)
    sf = client.patch(f"/api/folders/{folder['id']}", json={"is_shared": True}, headers=h_owner).json()

    # 1. Owner takes Đề 01 TWICE: attempt 1 gets 1 right (rest wrong), attempt 2 gets all right EXCEPT first 2 questions
    att1 = client.post(f"/api/quizzes/{q1['id']}/attempts/start", json={"mode": "exam", "force_new": True}, headers=h_owner).json()
    ans1 = {}
    for i, item in enumerate(q1["questions"]):
        ans1[item["id"]] = item["correct_index"] if i == 0 else (item["correct_index"] + 1) % len(item["options"])
    client.post(f"/api/attempts/{att1['id']}/submit", json={"answers": ans1, "flagged": []}, headers=h_owner)

    att2 = client.post(f"/api/quizzes/{q1['id']}/attempts/start", json={"mode": "exam", "force_new": True}, headers=h_owner).json()
    ans2 = {}
    for i, item in enumerate(q1["questions"]):
        ans2[item["id"]] = (item["correct_index"] + 1) % len(item["options"]) if i < 2 else item["correct_index"]
    sub2 = client.post(f"/api/attempts/{att2['id']}/submit", json={"answers": ans2, "flagged": []}, headers=h_owner).json()

    # Owner also practices Đề 02 (in-progress!) and gets 1 question wrong
    att_p = client.post(f"/api/quizzes/{q2['id']}/attempts/start", json={"mode": "practice", "force_new": True}, headers=h_owner).json()
    q2_first = q2["questions"][0]
    wrong_opt_q2 = (q2_first["correct_index"] + 1) % len(q2_first["options"])
    client.patch(
        f"/api/attempts/{att_p['id']}/progress",
        json={"answers": {q2_first["id"]: wrong_opt_q2}, "flagged": []},
        headers=h_owner,
    )

    # Verify Owner's /api/workspace shows latest_score & recent_scores (newest first!) on Đề 01
    ws = client.get("/api/workspace", headers=h_owner).json()
    q1_ws = next(x for x in ws["quizzes"] if x["id"] == q1["id"])
    assert q1_ws["attempt_count"] == 2
    assert q1_ws["latest_score_percent"] == sub2["attempt"]["score_percent"]
    assert q1_ws["latest_score_correct"] == len(q1["questions"]) - 2
    assert len(q1_ws["recent_scores"]) == 2
    assert q1_ws["recent_scores"][0]["attempt_id"] == att2["id"]
    assert q1_ws["recent_scores"][1]["attempt_id"] == att1["id"]

    # 2. Check Mistakes Bank for the folder:
    # - From Đề 01: questions 0 & 1 are still_wrong (missed in att2), remaining questions were missed in att1 then corrected in att2 (mastered!)
    # - From Đề 02: q2_first is still_wrong (from in-progress practice!)
    mistakes = client.get(f"/api/mistakes?folder_id={folder['id']}", headers=h_owner).json()
    assert mistakes["total_still_wrong"] == 3
    assert mistakes["quiz_count_with_mistakes"] == 2
    assert mistakes["mastered_count"] == len(q1["questions"]) - 2

    # 3. Owner submits Mistake Drill answering ALL 3 still_wrong questions correctly -> all clear to 0 still_wrong!
    drill_answers = [
        {"quiz_id": it["quiz_id"], "question_id": it["question_id"], "chosen_index": it["correct_index"]}
        for it in mistakes["items"]
        if it["still_wrong"]
    ]
    drill_res = client.post("/api/mistakes/submit-review", json={"answers": drill_answers}, headers=h_owner)
    assert drill_res.status_code == 200, drill_res.text
    assert drill_res.json()["score_percent"] == 100.0
    assert drill_res.json()["mastered_now"] == 3

    # Re-check Mistakes Bank -> 0 still_wrong!
    mistakes_after = client.get(f"/api/mistakes?folder_id={folder['id']}", headers=h_owner).json()
    assert mistakes_after["total_still_wrong"] == 0
    assert mistakes_after["mastered_count"] == mistakes["total_all_wrong"]

    # Confirm mistake_review drill did NOT pollute Đề 01's attempt_count or latest_score!
    ws_after = client.get("/api/workspace", headers=h_owner).json()
    q1_after = next(x for x in ws_after["quizzes"] if x["id"] == q1["id"])
    assert q1_after["attempt_count"] == 2
    assert q1_after["latest_score_percent"] == sub2["attempt"]["score_percent"]

    # 4. Guest takes Đề 01 -> sees personal recent scores on Shared Folder & Public Catalog + personal Mistakes Bank!
    g_att = client.post(f"/api/quizzes/{q1['id']}/attempts/start", json={"mode": "exam"}, headers=h_guest).json()
    g_ans = {q1["questions"][0]["id"]: q1["questions"][0]["correct_index"]}
    client.post(f"/api/attempts/{g_att['id']}/submit", json={"answers": g_ans, "flagged": []}, headers=h_guest)

    sf_guest = client.get(f"/api/share/folder/{sf['share_code']}", headers=h_guest).json()
    q1_sf = next(x for x in sf_guest["quizzes"] if x["id"] == q1["id"])
    assert q1_sf["attempt_count"] == 1
    assert len(q1_sf["recent_scores"]) == 1

    cat_guest = client.get("/api/public/catalog", headers=h_guest).json()
    q1_cat = next(x for x in cat_guest["free_quizzes"] if x["id"] == q1["id"])
    assert q1_cat["attempt_count"] == 1
    assert q1_cat["latest_score_correct"] == 1

    g_mistakes = client.get(f"/api/mistakes?share_code={sf['share_code']}", headers=h_guest).json()
    assert g_mistakes["total_still_wrong"] == len(q1["questions"]) - 1


def test_ai_deduplicator_and_batch_zero_duplicates(monkeypatch):
    """AI batch generation MUST avoid existing folder questions, run sets sequentially with avoid-lists, deduplicate paraphrases, and top up deficits."""
    import json
    from types import SimpleNamespace
    from app import ai_service
    from app.config import Settings

    # 1. Direct QuestionDeduplicator behavior
    dedup = ai_service.QuestionDeduplicator(
        [
            {
                "topic_id": "t1",
                "question": "Câu 1: Bản chất của quy luật giá trị trong sản xuất hàng hóa là gì?",
                "options": ["Trao đổi theo hao phí lao động xã hội cần thiết", "A", "B", "C"],
                "correct_index": 0,
            }
        ]
    )
    # Exact / numbered-prefix duplicate -> caught
    assert dedup.is_duplicate("Bản chất của quy luật giá trị trong sản xuất hàng hóa là gì?") is True
    # Paraphrased duplicate with same correct answer -> caught
    assert (
        dedup.is_duplicate(
            "Quy luật giá trị trong sản xuất hàng hóa đòi hỏi nguyên tắc nào?",
            "Trao đổi theo hao phí lao động xã hội cần thiết",
        )
        is True
    )
    # Genuinely different question on the same topic -> allowed!
    assert (
        dedup.is_duplicate(
            "Chức năng thước đo giá trị của tiền tệ được thực hiện thông qua yếu tố nào?",
            "Giá cả hàng hóa trên thị trường",
        )
        is False
    )

    # 2. Mock Gemini client that intentionally returns duplicates on initial call for Set 2,
    #    then fresh unique questions on the top-up retry!
    prompts_seen = []
    call_counter = {"n": 0}
    unique_bank = [
        ("Khái niệm hàng hóa có hai thuộc tính cơ bản nào?", "Giá trị sử dụng và giá trị"),
        ("Lượng giá trị của một đơn vị hàng hóa được đo bằng gì?", "Thời gian lao động xã hội cần thiết"),
        ("Năng suất lao động xã hội tăng lên làm lượng giá trị một đơn vị hàng hóa thay đổi thế nào?", "Giảm xuống tỷ lệ nghịch"),
        ("Cường độ lao động tăng lên làm tổng lượng giá trị tạo ra trong cùng thời gian biến đổi ra sao?", "Tăng lên tương ứng"),
        ("Tiền tệ thực hiện chức năng phương tiện lưu thông khi nào?", "Làm môi giới trung gian trao đổi hàng hóa"),
        ("Công thức chung của tư bản lưu thông được biểu diễn như thế nào?", "T - H - T' với T' > T"),
        ("Điều kiện để sức lao động trở thành hàng hóa đặc biệt là gì?", "Người lao động tự do và không có tư liệu sản xuất"),
        ("Giá trị thặng dư tương đối được tạo ra chủ yếu nhờ biện pháp nào?", "Rút ngắn thời gian lao động tất yếu nhờ tăng năng suất"),
        ("Tích lũy tư bản về thực chất là quá trình gì?", "Chuyển hóa một phần giá trị thặng dư thành tư bản phụ thêm"),
        ("Tuần hoàn của tư bản công nghiệp trải qua mấy giai đoạn liên tiếp?", "Ba giai đoạn: mua, sản xuất và bán"),
        ("Cạnh tranh giữa các ngành dẫn đến sự hình thành phạm trù kinh tế nào?", "Tỷ suất lợi nhuận bình quân và giá cả sản xuất"),
        ("Địa tô chênh lệch I gắn liền với yếu tố tự nhiên nào của ruộng đất?", "Độ màu mỡ tự nhiên và vị trí địa lý thuận lợi"),
    ]

    class FakeInteractions:
        def create(self, **kwargs):
            prompts_seen.append(kwargs.get("input", ""))
            call_counter["n"] += 1
            n = call_counter["n"]
            if n == 1:
                # Set 1: returns 3 unique items (0, 1, 2)
                picked = [unique_bank[0], unique_bank[1], unique_bank[2]]
            elif n == 2:
                # Set 2 initial call: intentionally duplicates 2 items from Set 1 (0, 1) + 1 new item (3)!
                picked = [unique_bank[0], unique_bank[1], unique_bank[3]]
            elif n == 3:
                # Set 2 automatic top-up retry for 2 missing questions -> returns 2 fresh items (4, 5)
                picked = [unique_bank[4], unique_bank[5]]
            elif n == 4:
                # Set 3: returns 3 fresh items (6, 7, 8)
                picked = [unique_bank[6], unique_bank[7], unique_bank[8]]
            else:
                picked = [unique_bank[9], unique_bank[10], unique_bank[11]]

            qs = [
                {
                    "topic_id": "t1",
                    "topic_title": "Kinh tế chính trị",
                    "difficulty": "medium",
                    "question": stem,
                    "options": [ans, f"Phương án nhiễu 1 ({i})", f"Phương án nhiễu 2 ({i})", f"Phương án nhiễu 3 ({i})"],
                    "correct_index": 0,
                    "explanation": f"**{ans}** là nội dung chuẩn theo tài liệu.",
                    "source_excerpt": "Chương 2: Hàng hóa và thị trường",
                }
                for i, (stem, ans) in enumerate(picked)
            ]
            return SimpleNamespace(output_text=json.dumps({"questions": qs}, ensure_ascii=False))

    class FakeClient:
        def __init__(self, **kwargs):
            self.interactions = FakeInteractions()

    monkeypatch.setattr(ai_service.genai, "Client", FakeClient)

    fake_settings = Settings(gemini_api_key="test-fake-key")
    topics = [{"id": "t1", "title": "Kinh tế chính trị", "question_count": 3, "enabled": True, "key_concepts": ["Hàng hóa", "Giá trị"]}]
    existing_folder_qs = [
        {
            "topic_id": "t1",
            "question": "Bản chất của quy luật giá trị trong sản xuất hàng hóa là gì?",
            "options": ["Trao đổi theo hao phí lao động xã hội cần thiết", "X", "Y", "Z"],
            "correct_index": 0,
        }
    ]

    sets, note = ai_service.generate_batch_quizzes_with_ai(
        extracted_content="Giáo trình Kinh tế chính trị Mác - Lênin đầy đủ...",
        title="KTCT",
        topics=topics,
        difficulty_mix={"easy": 30, "medium": 50, "hard": 20},
        num_sets=3,
        settings=fake_settings,
        avoid_questions=existing_folder_qs,
    )

    assert len(sets) == 3
    assert all(len(s) == 3 for s in sets)
    assert note == ""
    # Confirm Set 2's prompt received BOTH the existing folder question AND Set 1's questions in its avoid list!
    assert "CÁC CÂU HỎI ĐÃ TỒN TẠI" in prompts_seen[1]
    assert "Khái niệm hàng hóa có hai thuộc tính cơ bản nào?" in prompts_seen[1]
    assert "Bản chất của quy luật giá trị" in prompts_seen[1]
    # Confirm 100% unique stems across all 9 generated questions + existing folder question!
    all_stems = [ai_service.normalize_question_key(q["question"]) for s in sets for q in s]
    assert len(all_stems) == len(set(all_stems)) == 9
    assert ai_service.normalize_question_key(existing_folder_qs[0]["question"]) not in all_stems


def test_mcq_bank_deduplication_and_single_quiz_folder_exclusion(client):
    """MCQ bank must collapse duplicate stems inside the file AND single-quiz generation must exclude already-used questions in the same folder."""
    from app import ai_service

    # Build a bank of 12 entries where 2 entries are exact duplicates of earlier stems -> 10 unique questions total
    bank = []
    for i in range(1, 11):
        bank.append(
            {
                "id": f"b_{i}",
                "topic_id": "ch1",
                "topic_title": "Chương 1",
                "question": f"Câu hỏi duy nhất số {i} về kiến thức chuyên ngành?",
                "options": [f"Đáp án A{i}", f"Đáp án B{i}", f"Đáp án C{i}", f"Đáp án D{i}"],
                "correct_index": 0,
                "has_verified_answer": True,
                "explanation": "Giải thích chuẩn",
                "source_excerpt": "Chương 1",
            }
        )
    # Inject 2 duplicate stems with different IDs
    bank.append({**bank[0], "id": "b_dup_1", "has_verified_answer": False})
    bank.append({**bank[1], "id": "b_dup_2", "has_verified_answer": False})

    topics = [{"id": "ch1", "title": "Chương 1", "question_count": 5, "enabled": True}]

    # Generating 2 sets of 5 from this 12-row (10-unique) bank MUST yield 10 completely distinct stems
    sets, note = ai_service.sample_batch_quizzes_from_mcq_bank(bank, topics, num_sets=2)
    stems_all = [ai_service.normalize_question_key(q["question"]) for s in sets for q in s]
    assert len(stems_all) == len(set(stems_all)) == 10
    assert note == ""

    # Generating a single quiz of 5 while excluding sets[0] MUST pick the other 5 unused questions (0% overlap!)
    q_second = ai_service.sample_quiz_from_mcq_bank(bank, topics, exclude_questions=sets[0])
    stems_1 = {ai_service.normalize_question_key(q["question"]) for q in sets[0]}
    stems_2 = {ai_service.normalize_question_key(q["question"]) for q in q_second}
    assert len(stems_1 & stems_2) == 0
    assert len(stems_2) == 5


def test_blueprint_ai_chat_refinement_both_demo_and_ai_modes(client, monkeypatch):
    """Owner can chat with AI on Step 2 (Blueprint) to update topics, counts, difficulty, duration, sets, and custom instructions; guests are blocked (403)."""
    import json
    from types import SimpleNamespace
    from app import ai_service

    owner = client.post("/api/auth/register", json={"display_name": "Chat Owner"}).json()
    guest = client.post("/api/auth/register", json={"display_name": "Chat Guest", "guest_mode": True}).json()
    h_owner = {"X-Device-Token": owner["device_token"]}
    h_guest = {"X-Device-Token": guest["device_token"]}

    folder = client.post("/api/folders", json={"name": "Môn Test Chat"}, headers=h_owner).json()
    bp = client.post(f"/api/blueprints/sample?folder_id={folder['id']}", headers=h_owner).json()

    # 1. Guest MUST be blocked (403)
    g_res = client.post(
        f"/api/blueprints/{bp['id']}/chat",
        json={"message": "Tăng lên 30 câu"},
        headers=h_guest,
    )
    assert g_res.status_code == 403

    # 2. Fallback / Demo mode (no GEMINI_API_KEY) still parses concrete numbers & merges custom instructions
    from app.config import Settings, get_settings
    from app import main as app_main

    demo_settings = Settings(gemini_api_key="", google_api_key="", allow_demo_mode=True)
    monkeypatch.setattr(app_main, "get_settings", lambda: demo_settings)

    res_demo = client.post(
        f"/api/blueprints/{bp['id']}/chat",
        json={
            "message": "Tạo 3 đề, mỗi đề 24 câu trong 45 phút, tắt chương 2 và tăng vận dụng, thêm câu hỏi tình huống",
            "title": bp["document_title"],
            "duration_minutes": bp["suggested_duration_minutes"],
            "num_sets": 1,
            "topics": bp["topics"],
            "difficulty_mix": {"easy": 30, "medium": 50, "hard": 20},
            "custom_instructions": "",
        },
        headers=h_owner,
    )
    assert res_demo.status_code == 200, res_demo.text
    d = res_demo.json()
    assert d["used_ai"] is False
    assert d["updated_duration_minutes"] == 45
    assert d["updated_num_sets"] == 3
    assert d["updated_difficulty_mix"]["hard"] == 40
    assert d["updated_topics"] is not None
    assert d["updated_topics"][1]["enabled"] is False
    assert d["updated_topics"][1]["question_count"] == 0
    assert sum(t["question_count"] for t in d["updated_topics"] if t["enabled"]) == 24
    assert "tình huống" in d["updated_custom_instructions"]

    # 3. Real AI path (mocked Gemini structured JSON response) updates fields & sanitizes values safely
    class FakeChatInteractions:
        def create(self, **kwargs):
            payload = {
                "reply": "Mình đã đổi tên đề, tăng lên 35 câu, điều chỉnh độ khó vận dụng lên 40% và thêm yêu cầu câu bẫy phủ định!",
                "changes_summary": ["Đổi tên đề", "Tổng câu: 35 câu", "Vận dụng: 40%", "+ Câu bẫy phủ định"],
                "apply_title": True,
                "updated_title": "Đề Ôn Giữa Kỳ AI & Mạng",
                "apply_duration": True,
                "updated_duration_minutes": 40,
                "apply_num_sets": True,
                "updated_num_sets": 2,
                "apply_difficulty_mix": True,
                "difficulty_easy": 20,
                "difficulty_medium": 40,
                "difficulty_hard": 40,
                "apply_topics": True,
                "updated_topics": [
                    {"id": bp["topics"][0]["id"], "title": bp["topics"][0]["title"], "question_count": 20, "enabled": True},
                    {"id": bp["topics"][1]["id"], "title": bp["topics"][1]["title"], "question_count": 15, "enabled": True},
                    {"id": bp["topics"][2]["id"], "title": bp["topics"][2]["title"], "question_count": 0, "enabled": False},
                ],
                "updated_custom_instructions": "- Ra nhiều câu hỏi bẫy phủ định (KHÔNG đúng / ngoại trừ).\n- Giải thích ngắn gọn 2 câu.",
            }
            return SimpleNamespace(output_text=json.dumps(payload, ensure_ascii=False))

    class FakeChatClient:
        def __init__(self, **kwargs):
            self.interactions = FakeChatInteractions()

    ai_settings = Settings(gemini_api_key="test-fake-chat-key", allow_demo_mode=True)
    monkeypatch.setattr(app_main, "get_settings", lambda: ai_settings)
    monkeypatch.setattr(ai_service.genai, "Client", FakeChatClient)

    res_ai = client.post(
        f"/api/blueprints/{bp['id']}/chat",
        json={
            "message": "Đổi tên thành Đề Ôn Giữa Kỳ AI & Mạng, lấy 35 câu trong 40 phút chia 2 đề, tắt phần 3 và thêm câu bẫy phủ định",
            "history": [{"role": "user", "content": "Xin chào"}, {"role": "assistant", "content": "Chào bạn!"}],
            "title": bp["document_title"],
            "duration_minutes": 15,
            "num_sets": 1,
            "topics": bp["topics"],
            "difficulty_mix": {"easy": 30, "medium": 50, "hard": 20},
            "custom_instructions": "",
        },
        headers=h_owner,
    )
    assert res_ai.status_code == 200, res_ai.text
    ai_out = res_ai.json()
    assert ai_out["used_ai"] is True
    assert ai_out["updated_title"] == "Đề Ôn Giữa Kỳ AI & Mạng"
    assert ai_out["updated_duration_minutes"] == 40
    assert ai_out["updated_num_sets"] == 2
    assert ai_out["updated_difficulty_mix"] == {"easy": 20, "medium": 40, "hard": 40}
    assert len(ai_out["updated_topics"]) == 3
    assert ai_out["updated_topics"][0]["question_count"] == 20
    assert ai_out["updated_topics"][2]["enabled"] is False
    assert "phủ định" in ai_out["updated_custom_instructions"]


def test_per_topic_split_7_chapters_via_chat_and_generate_batch(client, monkeypatch):
    """Saying 'chia thành 7 đề tương ứng 7 chương' switches to batch_mode='per_topic' and creates 7 dedicated quizzes (1 chapter per quiz, 0% cross-chapter mixing)."""
    from app.config import Settings
    from app import main as app_main

    demo_settings = Settings(gemini_api_key="", google_api_key="", allow_demo_mode=True)
    monkeypatch.setattr(app_main, "get_settings", lambda: demo_settings)

    owner = client.post("/api/auth/register", json={"display_name": "7 Chapter Owner"}).json()
    h_owner = {"X-Device-Token": owner["device_token"]}

    # Build a clean 7-chapter Vietnamese MCQ bank (6 questions per chapter = 42 questions total)
    lines = ["NGÂN HÀNG CÂU HỎI 7 CHƯƠNG CHỦ NGHĨA XÃ HỘI KHOA HỌC\n"]
    for ch in range(1, 8):
        lines.append(f"\nCHƯƠNG {ch}: CHỦ ĐỀ KIẾN THỨC SỐ {ch}")
        for qn in range(1, 7):
            lines.append(f"Câu {qn}: Nội dung câu hỏi chương {ch} câu số {qn} là gì?")
            lines.append(f"A. Phương án đúng chương {ch} câu {qn}")
            lines.append(f"B. Phương án nhiễu B của chương {ch} câu {qn}")
            lines.append(f"C. Phương án nhiễu C của chương {ch} câu {qn}")
            lines.append(f"D. Phương án nhiễu D của chương {ch} câu {qn}")
            lines.append("Đáp án: A")

    raw_bytes = "\n".join(lines).encode("utf-8")
    bp_res = client.post(
        "/api/blueprints/analyze",
        files=[("files", ("cnxhkh_7_chuong.txt", raw_bytes, "text/plain"))],
        headers=h_owner,
    )
    assert bp_res.status_code == 200, bp_res.text
    bp = bp_res.json()
    assert bp["source_mode"] == "mcq_bank"
    assert len(bp["topics"]) == 7

    # 1. Ask AI Chat: "chia thành 7 đề tương ứng 7 chương"
    chat_res = client.post(
        f"/api/blueprints/{bp['id']}/chat",
        json={
            "message": "chia thành 7 đề tương ứng 7 chương",
            "title": bp["document_title"],
            "duration_minutes": 20,
            "num_sets": 1,
            "batch_mode": "mixed",
            "topics": bp["topics"],
            "difficulty_mix": {"easy": 30, "medium": 50, "hard": 20},
            "custom_instructions": "",
        },
        headers=h_owner,
    )
    assert chat_res.status_code == 200, chat_res.text
    chat_data = chat_res.json()
    assert chat_data["updated_batch_mode"] == "per_topic"
    assert chat_data["updated_num_sets"] == 7
    assert chat_data["updated_topics"] is not None
    assert all(t["enabled"] and t["question_count"] == 6 for t in chat_data["updated_topics"])

    # 2. Generate using the exact settings returned by AI Chat!
    folder = client.post("/api/folders", json={"name": "CNXHKH 7 Chương"}, headers=h_owner).json()
    gen_res = client.post(
        "/api/quizzes/generate-batch",
        json={
            "blueprint_id": bp["id"],
            "folder_id": folder["id"],
            "title": "CNXHKH",
            "duration_minutes": 20,
            "num_sets": chat_data["updated_num_sets"],
            "batch_mode": chat_data["updated_batch_mode"],
            "topics": chat_data["updated_topics"],
            "difficulty_mix": {"easy": 30, "medium": 50, "hard": 20},
            "custom_instructions": chat_data["updated_custom_instructions"],
        },
        headers=h_owner,
    )
    assert gen_res.status_code == 200, gen_res.text
    batch = gen_res.json()
    assert batch["total_sets"] == 7
    assert batch["unique_questions_used"] == 42

    # Verify EACH quiz corresponds 1-to-1 with its own chapter (0% cross-chapter mixing!)
    for idx, qz in enumerate(batch["quizzes"], start=1):
        assert f"CHƯƠNG {idx}" in qz["title"].upper()
        assert len(qz["questions"]) == 6
        topic_ids = {q["topic_id"] for q in qz["questions"]}
        assert len(topic_ids) == 1
        assert all(f"chương {idx} câu" in q["question"].lower() for q in qz["questions"])












