# Hướng dẫn chạy, lấy API Key & Deploy lên mạng (Miễn phí 100%, không cần thẻ tín dụng)

Web **QuizCloud AI** được thiết kế để:
- **Chạy thử ngay trên máy cá nhân** (tự động lưu bằng SQLite cục bộ + có Chế độ dùng thử mẫu).
- **Chạy thật trên đám mây cho nhiều người khác mạng dùng cùng lúc** bằng bộ 3 dịch vụ miễn phí: **Google AI Studio (Gemini API)** + **Supabase (PostgreSQL Đám mây)** + **Render.com** (hoặc **Vercel**).

---

## Phần 1: Chạy ngay trên máy cá nhân (Local)

Mở Terminal tại thư mục dự án `quizcloud-ai` và chạy:

```bash
uv run uvicorn app.main:app --reload --port 8000
```

Sau đó mở trình duyệt vào: **http://127.0.0.1:8000**

---

## Phần 2: Lấy Gemini API Key miễn phí (Để AI đọc PDF, ảnh chụp & sinh câu hỏi chuẩn tiếng Việt)

1. Truy cập: **https://aistudio.google.com/apikey** và đăng nhập bằng tài khoản Google.
2. Bấm nút **Create API key** -> chọn project mặc định -> bấm **Copy** để sao chép khóa (bắt đầu bằng `AIza...`).
3. Tạo file `.env` từ `.env.example` tại thư mục gốc dự án:
   ```bash
   cp .env.example .env
   ```
4. Dán khóa vào dòng `GEMINI_API_KEY`:
   ```env
   GEMINI_API_KEY=AIzaSyxxxxxxxxxxxxxxxxxxxx
   GEMINI_MODEL=gemini-4-hydrogen
   ```
5. Khởi động lại server -> góc trên web sẽ đổi sang huy hiệu **Gemini AI sẵn sàng**!

---

## Phần 3: Tạo Cơ sở dữ liệu Đám mây miễn phí trên Supabase (Refresh & đổi máy không mất dữ liệu)

1. Truy cập **https://supabase.com** -> đăng nhập miễn phí (bằng GitHub hoặc Email).
2. Bấm **New Project**, đặt tên `quizcloud-ai`, chọn vùng gần Việt Nam nhất (**Southeast Asia (Singapore)**) và bấm **Create new project** (chờ ~1 phút).
3. Ở menu bên trái, chọn **SQL Editor** -> bấm **New query**.
4. Mở file `supabase/schema.sql` trong dự án này, sao chép toàn bộ nội dung dán vào SQL Editor và bấm **Run** (sẽ tạo 5 bảng: `qc_users`, `qc_folders`, `qc_blueprints`, `qc_quizzes`, `qc_attempts`).
5. Lấy 2 thông số kết nối:
   - Vào **Project Settings** (biểu tượng bánh răng) -> **API** (hoặc **Data API** / **API Keys**).
   - Copy **Project URL** (`https://xxxxx.supabase.co`) -> điền vào `SUPABASE_URL`.
   - Copy khóa **service_role** (bí mật, chỉ dùng ở backend) -> điền vào `SUPABASE_SERVICE_ROLE_KEY`.

*(Lưu ý bảo mật: Tuyệt đối không đưa file `.env` hay khóa `service_role` lên GitHub công khai — file `.gitignore` đã tự động loại trừ `.env`.)*

---

## Phần 4: Đưa web lên mạng Internet miễn phí (Để nhiều người khác mạng cùng dùng)

### Cách khuyên dùng: Deploy miễn phí trên **Render.com** (hỗ trợ upload file PDF/ảnh tới 20 MB, không giới hạn 4.5 MB)

1. Đẩy thư mục `quizcloud-ai` lên một kho **GitHub** (có thể để Private).
2. Truy cập **https://render.com** -> đăng nhập bằng GitHub -> bấm **New +** -> **Web Service** (hoặc **Blueprint** vì dự án đã có sẵn file `render.yaml`).
3. Chọn repository `quizcloud-ai` của bạn.
4. Nếu tạo thủ công **Web Service**, điền:
   - **Runtime:** Python 3
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   - **Instance Type:** Free
5. Vào mục **Environment Variables**, thêm 3 biến:
   - `GEMINI_API_KEY` = *(khóa từ Phần 2)*
   - `SUPABASE_URL` = *(URL từ Phần 3)*
   - `SUPABASE_SERVICE_ROLE_KEY` = *(service_role key từ Phần 3)*
6. Bấm **Deploy Web Service**. Sau ~2 phút bạn sẽ nhận được đường link dạng `https://quizcloud-ai.onrender.com` — gửi cho bất kỳ ai ở bất kỳ mạng nào để dùng cùng lúc!

*(Mẹo: Gói Free của Render sẽ ngủ sau 15 phút không có người dùng và tự thức dậy sau ~20 giây ở lần truy cập đầu tiên; toàn bộ dữ liệu vẫn nằm an toàn 100% trên Supabase.)*
