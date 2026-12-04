from __future__ import annotations

import asyncio
import gc
import random
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.ai_service import (
    analyze_document_with_ai,
    build_blueprint_from_mcq_bank,
    chat_refine_blueprint_with_ai,
    demo_analyze_sample,
    demo_generate_quiz,
    explain_quiz_batch_with_ai,
    explain_single_question_with_ai,
    generate_batch_quizzes_with_ai,
    generate_per_topic_quizzes_with_ai,
    generate_quiz_with_ai,
    is_generic_explanation,
    sample_batch_quizzes_from_mcq_bank,
    sample_per_topic_quizzes_from_mcq_bank,
    sample_quiz_from_mcq_bank,
)
from app.config import BASE_DIR, Settings, get_settings, persist_gemini_api_key
from app.document_parser import parse_uploaded_files
from app.ip_utils import (
    generate_device_token,
    generate_recovery_code,
    generate_share_code,
    get_client_ip,
    hash_share_password,
    is_guest_token,
    make_folder_access_token,
    mask_recovery_code,
    verify_folder_access_token,
    verify_owner_code,
    verify_share_password,
)
from app.models import (
    AttemptOut,
    AttemptResultOut,
    BatchGenerateResponse,
    BlueprintChatRequest,
    BlueprintChatResponse,
    BlueprintOut,
    ExplainQuestionRequest,
    ExplainQuestionResponse,
    ExplainQuizRequest,
    ExplainQuizResponse,
    FolderAddQuizzesRequest,
    FolderAddQuizzesResponse,
    FolderCreate,
    FolderOut,
    FolderReferenceOut,
    FolderUpdate,
    GenerateQuizRequest,
    IdentifyResponse,
    IpMatchedProfile,
    MistakeQuestionItem,
    MistakeQuizGroup,
    MistakeReviewSubmitRequest,
    MistakeReviewSubmitResponse,
    MistakesSummaryOut,
    PublicCatalogOut,
    PublicFreeQuizItem,
    PublicProtectedFolderItem,
    QuizDetail,
    QuizQuestion,
    QuizSummary,
    QuizUpdateRequest,
    RecentScoreItem,
    RecoverRequest,
    RegisterRequest,
    ResumeByIpRequest,
    SaveAiKeyRequest,
    SaveProgressRequest,
    SharedFolderOut,
    SharedFolderQuizItem,
    StartAttemptRequest,
    TopicScoreBreakdown,
    UnlockFolderRequest,
    UpdateProfileRequest,
    UserPublic,
)
from app.storage import (
    FOLDER_REFERENCE_MARKER,
    StorageBackend,
    compute_remaining_seconds,
    get_storage,
    utc_now_iso,
)


app = FastAPI(
    title="QuizCloud AI",
    version="1.0.0",
    description="Tạo bài tập trắc nghiệm AI từ tài liệu với bố cục kiến thức tùy chỉnh và lưu trữ đám mây.",
)

app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_static_cache_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        # Revalidate via ETag/Last-Modified so JS module updates never clash with stale browser caches
        response.headers["Cache-Control"] = "public, no-cache"
    return response

STATIC_DIR = BASE_DIR / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.exception_handler(RuntimeError)
async def runtime_error_handler(request: Request, exc: RuntimeError) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": str(exc)})


# Limit concurrent heavy document parsing jobs so Render Free (512 MB RAM) never OOMs under multi-user traffic
_UPLOAD_PARSE_SEMAPHORE = asyncio.Semaphore(2)


# ==============================================================================
# Helpers & Dependencies
# ==============================================================================

def _user_role(row: Dict[str, Any]) -> str:
    return "guest" if is_guest_token(row.get("device_token", "")) else "owner"


def _to_user_public(row: Dict[str, Any]) -> UserPublic:
    return UserPublic(
        id=row["id"],
        display_name=row["display_name"],
        recovery_code=row["recovery_code"],
        role=_user_role(row),
        last_ip=row.get("last_ip", ""),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _to_attempt_out(row: Dict[str, Any]) -> AttemptOut:
    mode = row.get("mode") or "exam"
    if mode == "practice":
        rem = 0 if row["status"] == "submitted" else 999999
    else:
        rem = compute_remaining_seconds(row["started_at"], int(row["duration_seconds"]), row["status"])
    return AttemptOut(
        id=row["id"],
        quiz_id=row["quiz_id"],
        user_id=row["user_id"],
        user_name=row.get("user_name", ""),
        mode=mode,
        status=row["status"],
        question_order=row.get("question_order", []),
        option_orders=row.get("option_orders", {}),
        answers={str(k): int(v) for k, v in (row.get("answers") or {}).items()},
        flagged=list(row.get("flagged") or []),
        duration_seconds=int(row["duration_seconds"]),
        started_at=row["started_at"],
        submitted_at=row.get("submitted_at"),
        remaining_seconds=rem,
        score_correct=int(row.get("score_correct", 0)),
        score_total=int(row.get("score_total", 0)),
        score_percent=float(row.get("score_percent", 0.0)),
        updated_at=row["updated_at"],
    )


def _to_folder_out(row: Dict[str, Any], quiz_count: int = 0, reference_count: int = 0) -> FolderOut:
    return FolderOut(
        id=row["id"],
        user_id=row["user_id"],
        name=row["name"],
        color=row.get("color", "#7C3AED"),
        quiz_count=quiz_count,
        reference_count=reference_count,
        is_shared=bool(row.get("is_shared", False)),
        share_code=row.get("share_code"),
        has_password=bool(row.get("share_password_hash")),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _to_folder_ref_out(row: Dict[str, Any]) -> FolderReferenceOut:
    char_count = int(row.get("char_count") or row.get("suggested_duration_minutes") or len(row.get("extracted_content") or ""))
    return FolderReferenceOut(
        id=row["id"],
        folder_id=str(row.get("folder_id") or ""),
        document_title=row["document_title"],
        source_files=row.get("source_files") or [],
        summary=row.get("summary") or "",
        char_count=char_count,
        created_at=row["created_at"],
    )


def _can_access_quiz(
    quiz: Dict[str, Any],
    user: Dict[str, Any],
    storage: StorageBackend,
    folder_access_token: Optional[str] = None,
) -> bool:
    if quiz["user_id"] == user["id"]:
        return True
    if quiz.get("is_shared"):
        return True
    # Check if quiz belongs to a shared folder unlocked via link/password
    folder = storage.get_folder(quiz["folder_id"])
    if folder and folder.get("is_shared") and folder.get("share_code"):
        pw_hash = folder.get("share_password_hash") or ""
        if not pw_hash:
            return True
        if folder_access_token and verify_folder_access_token(
            folder_access_token, folder["id"], folder["share_code"], pw_hash
        ):
            return True
    return False


def _summarize_quiz_attempts(q_attempts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Summarize real (non-mistake-drill) attempts for a quiz card: latest score, recent history, best, active."""
    normal = [a for a in q_attempts if (a.get("mode") or "exam") != "mistake_review"]
    submitted = [a for a in normal if a.get("status") == "submitted"]
    submitted.sort(key=lambda a: str(a.get("submitted_at") or a.get("updated_at") or ""), reverse=True)
    active = any(a.get("status") == "in_progress" for a in normal)
    best = max((float(a.get("score_percent", 0.0)) for a in submitted), default=None)
    latest = submitted[0] if submitted else None
    recent_scores = [
        RecentScoreItem(
            attempt_id=a["id"],
            mode=a.get("mode") or "exam",
            score_correct=int(a.get("score_correct", 0)),
            score_total=int(a.get("score_total", 0)),
            score_percent=float(a.get("score_percent", 0.0)),
            submitted_at=str(a.get("submitted_at") or a.get("updated_at") or ""),
        )
        for a in submitted[:4]
    ]
    return {
        "best_score_percent": best,
        "latest_score_percent": float(latest.get("score_percent", 0.0)) if latest else None,
        "latest_score_correct": int(latest.get("score_correct", 0)) if latest else None,
        "latest_score_total": int(latest.get("score_total", 0)) if latest else None,
        "attempt_count": len(submitted),
        "has_active_attempt": active,
        "recent_scores": recent_scores,
    }


def _optional_user_attempt_map(
    storage: StorageBackend,
    x_device_token: Optional[str],
) -> Dict[str, List[Dict[str, Any]]]:
    if not x_device_token:
        return {}
    user = storage.get_user_by_token(x_device_token.strip())
    if not user:
        return {}
    attempts = storage.list_user_attempt_stats(user["id"])
    by_quiz: Dict[str, List[Dict[str, Any]]] = {}
    for a in attempts:
        by_quiz.setdefault(a["quiz_id"], []).append(a)
    return by_quiz


def _build_shared_folder_out(
    folder: Dict[str, Any],
    storage: StorageBackend,
    unlocked: bool,
    user_attempts_by_quiz: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> SharedFolderOut:
    owner = storage.get_user_by_id(folder["user_id"])
    owner_name = owner["display_name"] if owner else None
    pw_hash = folder.get("share_password_hash") or ""
    has_pw = bool(pw_hash)
    quizzes_raw = storage.list_quizzes_in_folder(folder["id"])
    att_map = user_attempts_by_quiz or {}

    def _to_item(q: Dict[str, Any]) -> SharedFolderQuizItem:
        stats = _summarize_quiz_attempts(att_map.get(q["id"], []))
        return SharedFolderQuizItem(
            id=q["id"],
            title=q["title"],
            description=q.get("description", ""),
            duration_minutes=int(q["duration_minutes"]),
            question_count=len(q.get("questions") or []),
            source_files=q.get("source_files", []),
            is_free_preview=bool(q.get("is_shared", False)),
            best_score_percent=stats["best_score_percent"],
            latest_score_percent=stats["latest_score_percent"],
            latest_score_correct=stats["latest_score_correct"],
            latest_score_total=stats["latest_score_total"],
            attempt_count=stats["attempt_count"],
            has_active_attempt=stats["has_active_attempt"],
            recent_scores=stats["recent_scores"],
            created_at=q["created_at"],
        )

    all_items = [_to_item(q) for q in quizzes_raw]
    free_items = [it for it in all_items if it.is_free_preview]
    locked_items = [it for it in all_items if not it.is_free_preview]

    if not unlocked:
        return SharedFolderOut(
            locked=True,
            has_password=has_pw,
            folder_id=None,
            folder_name=folder["name"],
            folder_color=folder.get("color", "#7C3AED"),
            owner_name=owner_name,
            share_code=folder["share_code"],
            quiz_count=len(all_items),
            access_token=None,
            quizzes=[],
            free_quizzes=free_items,
            locked_preview=locked_items,
        )

    token = make_folder_access_token(folder["id"], folder["share_code"], pw_hash)
    return SharedFolderOut(
        locked=False,
        has_password=has_pw,
        folder_id=folder["id"],
        folder_name=folder["name"],
        folder_color=folder.get("color", "#7C3AED"),
        owner_name=owner_name,
        share_code=folder["share_code"],
        quiz_count=len(all_items),
        access_token=token,
        quizzes=all_items,
        free_quizzes=free_items,
        locked_preview=[],
    )


def _to_quiz_detail(row: Dict[str, Any], storage: StorageBackend, owner_name: Optional[str] = None) -> QuizDetail:
    resolved_owner = owner_name
    if resolved_owner is None:
        owner = storage.get_user_by_id(row["user_id"])
        resolved_owner = owner["display_name"] if owner else None
    return QuizDetail(
        id=row["id"],
        user_id=row["user_id"],
        folder_id=row["folder_id"],
        title=row["title"],
        description=row.get("description", ""),
        source_files=row.get("source_files", []),
        duration_minutes=int(row["duration_minutes"]),
        blueprint=row.get("blueprint", {}),
        questions=row.get("questions", []),
        is_shared=bool(row.get("is_shared", False)),
        share_code=row.get("share_code"),
        owner_name=resolved_owner,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _grade_attempt(quiz: Dict[str, Any], attempt: Dict[str, Any]) -> tuple[int, int, float, List[TopicScoreBreakdown]]:
    q_map = {q["id"]: q for q in (quiz.get("questions") or [])}
    order = attempt.get("question_order") or list(q_map.keys())
    answers = attempt.get("answers") or {}

    correct = 0
    total = 0
    topic_stats: Dict[str, Dict[str, Any]] = {}

    for qid in order:
        q = q_map.get(qid)
        if not q:
            continue
        total += 1
        tid = q.get("topic_id", "general")
        ttitle = q.get("topic_title", "Kiến thức chung")
        if tid not in topic_stats:
            topic_stats[tid] = {"topic_id": tid, "topic_title": ttitle, "correct": 0, "total": 0}
        topic_stats[tid]["total"] += 1

        chosen = answers.get(qid)
        if chosen is not None and int(chosen) == int(q["correct_index"]):
            correct += 1
            topic_stats[tid]["correct"] += 1

    pct = round((correct / total) * 100.0, 1) if total > 0 else 0.0
    breakdown = [
        TopicScoreBreakdown(
            topic_id=s["topic_id"],
            topic_title=s["topic_title"],
            correct=s["correct"],
            total=s["total"],
            percent=round((s["correct"] / s["total"]) * 100.0, 1) if s["total"] > 0 else 0.0,
        )
        for s in topic_stats.values()
    ]
    return correct, total, pct, breakdown


def get_current_user(
    request: Request,
    x_device_token: Optional[str] = Header(default=None, alias="X-Device-Token"),
) -> Dict[str, Any]:
    if not x_device_token:
        raise HTTPException(status_code=401, detail="Vui lòng nhập tên hoặc khôi phục hồ sơ để tiếp tục.")
    storage = get_storage()
    user = storage.get_user_by_token(x_device_token.strip())
    if not user:
        raise HTTPException(status_code=401, detail="Phiên làm việc không hợp lệ. Vui lòng nhập lại mã cá nhân hoặc tạo hồ sơ mới.")
    client_ip = get_client_ip(request)
    if client_ip and user.get("last_ip") != client_ip:
        updated = storage.update_user(user["id"], {"last_ip": client_ip})
        if updated:
            user = updated
    return user


def get_owner_user(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if _user_role(user) == "guest":
        raise HTTPException(
            status_code=403,
            detail="Chế độ Khách chỉ cho phép làm bài trong thư mục/bộ đề được chia sẻ, không sử dụng được chức năng tạo đề.",
        )
    return user


# ==============================================================================
# Health & System Status
# ==============================================================================

@app.get("/api/health")
def health_check() -> Dict[str, Any]:
    settings = get_settings()
    storage = get_storage(settings)
    return {
        "status": "ok",
        "storage_mode": storage.mode,
        "ai_configured": settings.is_ai_configured,
        "owner_lock_enabled": settings.is_owner_locked,
        "gemini_model": settings.gemini_model,
    }


@app.post("/api/settings/ai-key")
def save_ai_key(
    body: SaveAiKeyRequest,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> Dict[str, Any]:
    key = body.api_key.strip()
    if len(key) < 15:
        raise HTTPException(status_code=400, detail="Gemini API Key không hợp lệ (quá ngắn).")
    new_settings = persist_gemini_api_key(key, body.model)
    return {
        "ai_configured": new_settings.is_ai_configured,
        "gemini_model": new_settings.gemini_model,
        "masked_key": f"{key[:6]}...{key[-4:]}",
    }


# ==============================================================================
# Auth & Hybrid IP + Token + Recovery Code Identity
# ==============================================================================

@app.get("/api/auth/identify", response_model=IdentifyResponse)
def identify_user(
    request: Request,
    x_device_token: Optional[str] = Header(default=None, alias="X-Device-Token"),
) -> IdentifyResponse:
    settings = get_settings()
    storage = get_storage(settings)
    client_ip = get_client_ip(request)

    if x_device_token:
        user = storage.get_user_by_token(x_device_token.strip())
        if user:
            if client_ip and user.get("last_ip") != client_ip:
                user = storage.update_user(user["id"], {"last_ip": client_ip}) or user
            return IdentifyResponse(
                authenticated=True,
                user=_to_user_public(user),
                ip=client_ip,
                ip_matched_users=[],
                storage_mode=storage.mode,
                ai_configured=settings.is_ai_configured,
                allow_demo_mode=settings.allow_demo_mode,
                owner_lock_enabled=settings.is_owner_locked,
                gemini_model=settings.gemini_model,
            )

    matched_rows = storage.find_users_by_ip(client_ip)
    # When OWNER_ACCESS_CODE is enabled, never expose owner accounts for 1-click IP resume on shared Wi-Fi
    if settings.is_owner_locked:
        matched_rows = [r for r in matched_rows if _user_role(r) == "guest"]
    matched = [
        IpMatchedProfile(
            id=r["id"],
            display_name=r["display_name"],
            recovery_code_hint=mask_recovery_code(r["recovery_code"]),
            role=_user_role(r),
            updated_at=r["updated_at"],
        )
        for r in matched_rows
    ]
    return IdentifyResponse(
        authenticated=False,
        user=None,
        ip=client_ip,
        ip_matched_users=matched,
        storage_mode=storage.mode,
        ai_configured=settings.is_ai_configured,
        allow_demo_mode=settings.allow_demo_mode,
        owner_lock_enabled=settings.is_owner_locked,
        gemini_model=settings.gemini_model,
    )


@app.post("/api/auth/register")
def register_user(body: RegisterRequest, request: Request) -> Dict[str, Any]:
    settings = get_settings()
    storage = get_storage(settings)
    client_ip = get_client_ip(request)

    is_guest = bool(body.guest_mode)
    if not is_guest and settings.is_owner_locked:
        if not verify_owner_code(body.owner_access_code, settings.effective_owner_access_code):
            raise HTTPException(
                status_code=403,
                detail="Mã Quản trị không đúng. Chỉ chủ web mới được tạo tài khoản dùng app — người làm bài hãy mở trực tiếp link chia sẻ được gửi.",
            )

    token = generate_device_token(is_guest=is_guest)

    # Ensure unique personal recovery code
    code_seed = "KHACH" if is_guest else body.display_name
    recovery_code = generate_recovery_code(code_seed)
    for _ in range(10):
        if not storage.get_user_by_recovery_code(recovery_code):
            break
        recovery_code = generate_recovery_code(code_seed)

    user = storage.create_user(
        display_name=body.display_name,
        recovery_code=recovery_code,
        device_token=token,
        last_ip=client_ip,
    )
    default_folder = None if is_guest else storage.create_folder(user["id"], "Thư mục mặc định", "#7C3AED")
    return {
        "user": _to_user_public(user).model_dump(),
        "device_token": token,
        "default_folder": default_folder,
    }


@app.post("/api/auth/resume-by-ip")
def resume_by_ip(body: ResumeByIpRequest, request: Request) -> Dict[str, Any]:
    settings = get_settings()
    storage = get_storage(settings)
    client_ip = get_client_ip(request)
    user = storage.get_user_by_id(body.user_id)
    if not user or user.get("last_ip") != client_ip:
        raise HTTPException(
            status_code=403,
            detail="Không tìm thấy hồ sơ khớp với địa chỉ IP hiện tại. Hãy dùng Mã cá nhân để khôi phục.",
        )
    if settings.is_owner_locked and _user_role(user) == "owner":
        raise HTTPException(
            status_code=403,
            detail="Hồ sơ Quản trị đã bật khóa bảo vệ. Vui lòng dùng Mã cá nhân để khôi phục.",
        )
    updated = storage.update_user(user["id"], {"last_ip": client_ip}) or user
    return {
        "user": _to_user_public(updated).model_dump(),
        "device_token": updated["device_token"],
    }


@app.post("/api/auth/recover")
def recover_profile(body: RecoverRequest, request: Request) -> Dict[str, Any]:
    storage = get_storage()
    client_ip = get_client_ip(request)
    user = storage.get_user_by_recovery_code(body.recovery_code)
    if not user:
        raise HTTPException(
            status_code=404,
            detail="Mã cá nhân không tồn tại. Vui lòng kiểm tra lại (ví dụ: MAI-4821).",
        )
    updated = storage.update_user(user["id"], {"last_ip": client_ip}) or user
    return {
        "user": _to_user_public(updated).model_dump(),
        "device_token": updated["device_token"],
    }


@app.patch("/api/auth/me", response_model=UserPublic)
def update_profile(body: UpdateProfileRequest, user: Dict[str, Any] = Depends(get_current_user)) -> UserPublic:
    storage = get_storage()
    updated = storage.update_user(user["id"], {"display_name": body.display_name})
    if not updated:
        raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ.")
    return _to_user_public(updated)


# ==============================================================================
# Folders
# ==============================================================================

@app.get("/api/folders", response_model=List[FolderOut])
def list_folders(user: Dict[str, Any] = Depends(get_owner_user)) -> List[FolderOut]:
    storage = get_storage()
    folders = storage.list_folders(user["id"])
    if not folders:
        folders = [storage.create_folder(user["id"], "Thư mục mặc định", "#7C3AED")]
    quizzes = storage.list_quizzes(user["id"])
    refs = storage.list_folder_references(user["id"])
    counts: Dict[str, int] = {}
    for q in quizzes:
        fid = q["folder_id"]
        counts[fid] = counts.get(fid, 0) + 1
    ref_counts: Dict[str, int] = {}
    for r in refs:
        fid = r.get("folder_id")
        if fid:
            ref_counts[fid] = ref_counts.get(fid, 0) + 1
    return [_to_folder_out(f, counts.get(f["id"], 0), ref_counts.get(f["id"], 0)) for f in folders]


@app.post("/api/folders", response_model=FolderOut)
def create_folder(body: FolderCreate, user: Dict[str, Any] = Depends(get_owner_user)) -> FolderOut:
    storage = get_storage()
    folder = storage.create_folder(user["id"], body.name, body.color)
    return _to_folder_out(folder, 0)


@app.patch("/api/folders/{folder_id}", response_model=FolderOut)
def update_folder(
    folder_id: str,
    body: FolderUpdate,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> FolderOut:
    storage = get_storage()
    existing = storage.get_folder(folder_id)
    if not existing or existing["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy thư mục.")

    fields: Dict[str, Any] = {}
    if body.name is not None:
        fields["name"] = body.name
    if body.color is not None:
        fields["color"] = body.color
    if body.is_shared is not None:
        fields["is_shared"] = body.is_shared
        if body.is_shared and not existing.get("share_code"):
            code = generate_share_code()
            for _ in range(10):
                if not storage.get_folder_by_share_code(code):
                    break
                code = generate_share_code()
            fields["share_code"] = code
    if body.share_password is not None:
        pw = body.share_password.strip()
        fields["share_password_hash"] = hash_share_password(pw) if pw else None

    try:
        updated = storage.update_folder(folder_id, user["id"], fields)
    except RuntimeError as exc:
        if "share_password_hash" in str(exc) or "is_shared" in str(exc) or "share_code" in str(exc):
            raise HTTPException(
                status_code=500,
                detail="Bảng qc_folders trên Supabase chưa có cột chia sẻ. Hãy chạy 4 dòng SQL nâng cấp trong Supabase SQL Editor.",
            )
        raise
    if not updated:
        raise HTTPException(status_code=404, detail="Không tìm thấy thư mục.")
    quizzes = storage.list_quizzes(user["id"], folder_id=folder_id)
    refs = storage.list_folder_references(user["id"], folder_id=folder_id)
    return _to_folder_out(updated, len(quizzes), len(refs))


@app.delete("/api/folders/{folder_id}")
def delete_folder(folder_id: str, user: Dict[str, Any] = Depends(get_owner_user)) -> Dict[str, Any]:
    storage = get_storage()
    folders = storage.list_folders(user["id"])
    if len(folders) <= 1:
        raise HTTPException(status_code=400, detail="Cần giữ lại ít nhất 1 thư mục cá nhân.")
    ok = storage.delete_folder(folder_id, user["id"])
    if not ok:
        raise HTTPException(status_code=404, detail="Không tìm thấy thư mục.")
    return {"deleted": True, "id": folder_id}


@app.post("/api/folders/{folder_id}/add-quizzes", response_model=FolderAddQuizzesResponse)
def add_quizzes_to_folder(
    folder_id: str,
    body: FolderAddQuizzesRequest,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> FolderAddQuizzesResponse:
    """Bulk move or copy existing owner-owned quizzes into an existing folder."""
    storage = get_storage()
    folder = storage.get_folder(folder_id)
    if not folder or folder["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy thư mục đích.")

    unique_ids = list(dict.fromkeys(qid.strip() for qid in body.quiz_ids if qid and qid.strip()))
    if not unique_ids:
        raise HTTPException(status_code=400, detail="Vui lòng chọn ít nhất 1 bộ đề để bổ sung.")

    added = 0
    clones_to_insert: List[Dict[str, Any]] = []
    for qid in unique_ids:
        q = storage.get_quiz(qid)
        if not q or q["user_id"] != user["id"]:
            continue
        if body.mode == "move":
            if q["folder_id"] == folder_id:
                continue
            updated = storage.update_quiz(qid, user["id"], {"folder_id": folder_id})
            if updated:
                added += 1
        else:
            clones_to_insert.append(
                {
                    "user_id": user["id"],
                    "folder_id": folder_id,
                    "title": q["title"] if q["folder_id"] != folder_id else f"{q['title']} (Bản sao)",
                    "description": q.get("description", ""),
                    "source_files": q.get("source_files", []),
                    "duration_minutes": int(q["duration_minutes"]),
                    "blueprint": q.get("blueprint", {}),
                    "questions": q.get("questions", []),
                    "is_shared": False,
                    "share_code": None,
                }
            )

    if clones_to_insert:
        storage.create_quizzes_bulk(clones_to_insert)
        added += len(clones_to_insert)

    if added == 0:
        raise HTTPException(status_code=400, detail="Không có bộ đề hợp lệ nào cần bổ sung vào thư mục này.")

    folder_quizzes = storage.list_quizzes(user["id"], folder_id=folder_id)
    return FolderAddQuizzesResponse(
        folder_id=folder["id"],
        folder_name=folder["name"],
        mode=body.mode,
        added_count=added,
        folder_quiz_count=len(folder_quizzes),
    )


# ==============================================================================
# Folder Reference Textbooks (Giáo trình tham khảo dùng cho RAG giải thích AI)
# ==============================================================================

@app.get("/api/folders/{folder_id}/references", response_model=List[FolderReferenceOut])
def list_folder_references(
    folder_id: str,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> List[FolderReferenceOut]:
    storage = get_storage()
    folder = storage.get_folder(folder_id)
    if not folder or folder["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy thư mục.")
    rows = storage.list_folder_references(user["id"], folder_id=folder_id)
    return [_to_folder_ref_out(r) for r in rows]


@app.post("/api/folders/{folder_id}/references", response_model=FolderReferenceOut)
async def upload_folder_reference(
    folder_id: str,
    files: List[UploadFile] = File(...),
    title: Optional[str] = Form(default=None),
    user: Dict[str, Any] = Depends(get_owner_user),
) -> FolderReferenceOut:
    storage = get_storage()
    folder = storage.get_folder(folder_id)
    if not folder or folder["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy thư mục.")
    if not files:
        raise HTTPException(status_code=400, detail="Vui lòng chọn ít nhất 1 tệp giáo trình (PDF, DOCX, TXT, MD).")

    raw_files: List[tuple[str, bytes]] = []
    total_bytes = 0
    for f in files:
        content = await f.read()
        total_bytes += len(content)
        if total_bytes > 35 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Tổng dung lượng giáo trình tham khảo tối đa 35 MB.")
        raw_files.append((f.filename or "giao_trinh.pdf", content))

    async with _UPLOAD_PARSE_SEMAPHORE:
        try:
            bundle = await asyncio.to_thread(parse_uploaded_files, raw_files)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        finally:
            raw_files.clear()
            gc.collect()

    extracted = (bundle.local_text_preview or "").strip()
    if len(extracted) < 40:
        raise HTTPException(
            status_code=400,
            detail="Không trích xuất được chữ từ giáo trình (có thể là PDF dạng ảnh scan không có lớp chữ). Hãy dùng PDF văn bản, Word (.docx) hoặc TXT.",
        )

    # Cap at 600,000 chars (~250-300 pages of clean Vietnamese text) to keep Supabase/RAM fast
    extracted = extracted[:600000]
    doc_title = (title or "").strip() or Path(bundle.file_names[0]).stem
    preview_summary = f"Đã trích xuất {len(extracted):,} ký tự từ {len(bundle.file_names)} tệp để AI đối chiếu khi giải thích đáp án."

    saved = storage.create_blueprint(
        {
            "user_id": user["id"],
            "folder_id": folder_id,
            "source_files": bundle.file_names,
            "document_title": doc_title,
            "summary": preview_summary,
            "extracted_content": extracted,
            "reading_quality_note": FOLDER_REFERENCE_MARKER,
            "topics": [],
            "question_bank": [],
            # Store char count here so Supabase lightweight list queries know length without downloading text
            "suggested_duration_minutes": len(extracted),
        }
    )
    saved["char_count"] = len(extracted)
    return _to_folder_ref_out(saved)


@app.delete("/api/folders/{folder_id}/references/{ref_id}")
def delete_folder_reference(
    folder_id: str,
    ref_id: str,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> Dict[str, Any]:
    storage = get_storage()
    folder = storage.get_folder(folder_id)
    if not folder or folder["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy thư mục.")
    bp = storage.get_blueprint(ref_id)
    if (
        not bp
        or bp["user_id"] != user["id"]
        or bp.get("folder_id") != folder_id
        or bp.get("reading_quality_note") != FOLDER_REFERENCE_MARKER
    ):
        raise HTTPException(status_code=404, detail="Không tìm thấy giáo trình tham khảo này.")
    ok = storage.delete_blueprint(ref_id, user["id"])
    if not ok:
        raise HTTPException(status_code=404, detail="Không thể xóa giáo trình tham khảo.")
    return {"deleted": True, "id": ref_id}


# ==============================================================================
# Step 1: Analyze Documents -> Suggest Knowledge Blueprint
# ==============================================================================

def _to_blueprint_out(bp: Dict[str, Any]) -> BlueprintOut:
    bank = bp.get("question_bank") or []
    is_demo = (not bank) and ("Chế độ dùng thử" in (bp.get("reading_quality_note") or ""))
    source_mode = "mcq_bank" if bank else ("demo" if is_demo else "ai")
    matched = sum(1 for q in bank if q.get("has_verified_answer"))
    return BlueprintOut(
        id=bp["id"],
        user_id=bp["user_id"],
        folder_id=bp.get("folder_id"),
        source_files=bp.get("source_files", []),
        document_title=bp["document_title"],
        summary=bp.get("summary", ""),
        extracted_content=bp.get("extracted_content", ""),
        reading_quality_note=bp.get("reading_quality_note", ""),
        topics=bp.get("topics", []),
        suggested_duration_minutes=int(bp.get("suggested_duration_minutes", 15)),
        source_mode=source_mode,
        question_bank_count=len(bank),
        matched_answers_count=matched,
        is_demo=is_demo,
        created_at=bp["created_at"],
    )


@app.post("/api/blueprints/analyze", response_model=BlueprintOut)
async def analyze_documents(
    files: List[UploadFile] = File(...),
    folder_id: Optional[str] = Form(default=None),
    use_demo: bool = Form(default=False),
    user: Dict[str, Any] = Depends(get_owner_user),
) -> BlueprintOut:
    settings = get_settings()
    storage = get_storage(settings)

    file_pairs: List[tuple[str, bytes]] = []
    for f in files:
        content = await f.read()
        file_pairs.append((f.filename or "tai-lieu", content))

    async with _UPLOAD_PARSE_SEMAPHORE:
        try:
            bundle = await asyncio.to_thread(parse_uploaded_files, file_pairs, settings.max_upload_mb)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        finally:
            file_pairs.clear()

        try:
            if bundle.mcq_bank and bundle.mcq_bank.is_mcq_bank:
                # Structured Vietnamese MCQ Question Bank -> exact chapter & answer key extraction!
                result = build_blueprint_from_mcq_bank(bundle)
            elif settings.is_ai_configured and not use_demo:
                result = await asyncio.to_thread(analyze_document_with_ai, bundle, settings)
            else:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "AI_KEY_REQUIRED: Tài liệu này không phải ngân hàng câu hỏi trắc nghiệm có sẵn "
                        "(hoặc là file ảnh/PDF scan) nên cần Gemini AI để đọc chuẩn dấu và tự biên soạn câu hỏi. "
                        "Hãy bấm nút 'Cấu hình AI Key' trên góc trên để dán Gemini API Key miễn phí."
                    ),
                )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Lỗi khi phân tích tài liệu: {exc}")
        finally:
            bundle.input_blocks.clear()
            gc.collect()

    saved = storage.create_blueprint(
        {
            "user_id": user["id"],
            "folder_id": folder_id,
            "source_files": bundle.file_names,
            "document_title": result["document_title"],
            "summary": result["summary"],
            "extracted_content": result["extracted_content"],
            "reading_quality_note": result["reading_quality_note"],
            "topics": result["topics"],
            "question_bank": result.get("question_bank", []),
            "suggested_duration_minutes": result["suggested_duration_minutes"],
        }
    )
    return _to_blueprint_out(saved)


@app.post("/api/blueprints/sample", response_model=BlueprintOut)
def create_sample_blueprint(
    folder_id: Optional[str] = None,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> BlueprintOut:
    storage = get_storage()
    result = demo_analyze_sample()
    saved = storage.create_blueprint(
        {
            "user_id": user["id"],
            "folder_id": folder_id,
            "source_files": ["Tai_lieu_mau_AI_va_Mang_May_Tinh.pdf"],
            "document_title": result["document_title"],
            "summary": result["summary"],
            "extracted_content": result["extracted_content"],
            "reading_quality_note": result["reading_quality_note"],
            "topics": result["topics"],
            "question_bank": [],
            "suggested_duration_minutes": result["suggested_duration_minutes"],
        }
    )
    return _to_blueprint_out(saved)


@app.get("/api/blueprints/{blueprint_id}", response_model=BlueprintOut)
def get_blueprint(blueprint_id: str, user: Dict[str, Any] = Depends(get_owner_user)) -> BlueprintOut:
    storage = get_storage()
    bp = storage.get_blueprint(blueprint_id)
    if not bp or bp["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy bố cục kiến thức này.")
    return _to_blueprint_out(bp)


@app.post("/api/blueprints/{blueprint_id}/chat", response_model=BlueprintChatResponse)
def chat_refine_blueprint(
    blueprint_id: str,
    body: BlueprintChatRequest,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> BlueprintChatResponse:
    settings = get_settings()
    storage = get_storage(settings)
    bp = storage.get_blueprint(blueprint_id)
    if not bp or bp["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy bố cục kiến thức này.")

    if not settings.is_ai_configured and not settings.allow_demo_mode:
        raise HTTPException(status_code=503, detail="Chưa cấu hình GEMINI_API_KEY để chat với AI.")

    try:
        res = chat_refine_blueprint_with_ai(
            bp=bp,
            message=body.message,
            history=[m.model_dump() for m in body.history],
            current_title=body.title or bp.get("document_title", ""),
            current_duration=body.duration_minutes,
            current_num_sets=body.num_sets,
            current_batch_mode=body.batch_mode,
            current_topics=[t.model_dump() for t in body.topics] if body.topics else list(bp.get("topics") or []),
            current_difficulty_mix=body.difficulty_mix.model_dump(),
            current_instructions=body.custom_instructions,
            settings=settings,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Trợ lý AI gặp lỗi khi xử lý yêu cầu: {exc}")

    return BlueprintChatResponse(**res)


# ==============================================================================
# Step 2: Generate Quiz from User-Adjusted Blueprint & Save to Cloud Folder
# ==============================================================================

@app.post("/api/quizzes/generate-batch", response_model=BatchGenerateResponse)
def generate_batch_quizzes(
    body: GenerateQuizRequest,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> BatchGenerateResponse:
    settings = get_settings()
    storage = get_storage(settings)

    bp = storage.get_blueprint(body.blueprint_id)
    if not bp or bp["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy bản phân tích tài liệu. Hãy tải lại tài liệu.")

    # Resolve target folder (either existing or newly auto-created for the batch)
    existing_in_folder: List[Dict[str, Any]] = []
    if body.create_new_folder_name:
        folder = storage.create_folder(user["id"], body.create_new_folder_name, "#6D28D9")
    else:
        folder = storage.get_folder(body.folder_id)
        if not folder or folder["user_id"] != user["id"]:
            raise HTTPException(status_code=404, detail="Thư mục lưu bài thi không hợp lệ.")
        existing_in_folder = storage.list_quizzes_in_folder(folder["id"])

    topic_dicts = [t.model_dump() for t in body.topics]
    active_topics = [t for t in topic_dicts if t.get("enabled", True) and int(t.get("question_count", 0)) > 0]
    active_count = sum(int(t["question_count"]) for t in active_topics)
    question_bank = bp.get("question_bank") or []
    is_per_topic = body.batch_mode == "per_topic"
    num_sets = len(active_topics) if is_per_topic else int(body.num_sets or 1)
    max_q = min(500, len(question_bank)) if question_bank else 100

    if active_count <= 0 or not active_topics:
        raise HTTPException(status_code=400, detail="Tổng số câu hỏi mỗi đề phải lớn hơn 0.")
    if is_per_topic:
        max_single_topic = max(int(t["question_count"]) for t in active_topics)
        if max_single_topic > max_q:
            raise HTTPException(status_code=400, detail=f"Tối đa {max_q} câu hỏi cho mỗi đề chương.")
    elif active_count > max_q:
        raise HTTPException(status_code=400, detail=f"Tối đa {max_q} câu hỏi cho mỗi bộ đề.")

    existing_questions = [
        q_item
        for ex_q in existing_in_folder
        for q_item in (ex_q.get("questions") or [])
        if q_item.get("question")
    ]

    note = ""
    question_sets: List[List[Dict[str, Any]]] = []
    per_topic_entries: List[Dict[str, Any]] = []

    try:
        if is_per_topic:
            if question_bank:
                per_topic_entries, note = sample_per_topic_quizzes_from_mcq_bank(
                    question_bank=question_bank,
                    topics=topic_dicts,
                    exclude_questions=existing_questions,
                )
            elif settings.is_ai_configured and not body.use_demo:
                per_topic_entries, note = generate_per_topic_quizzes_with_ai(
                    extracted_content=bp["extracted_content"],
                    title=body.title,
                    topics=topic_dicts,
                    difficulty_mix=body.difficulty_mix.model_dump(),
                    custom_instructions=body.custom_instructions,
                    settings=settings,
                    avoid_questions=existing_questions,
                )
            elif settings.allow_demo_mode:
                for t in active_topics:
                    qs = demo_generate_quiz(
                        extracted_content=bp["extracted_content"],
                        topics=[t],
                        set_offset=0,
                    )
                    per_topic_entries.append({"topic": t, "questions": qs})
            else:
                raise HTTPException(status_code=503, detail="Chưa cấu hình GEMINI_API_KEY.")
        elif question_bank:
            # Always prioritize questions not yet used in existing folder quizzes + collapse bank duplicates
            question_sets, note = sample_batch_quizzes_from_mcq_bank(
                question_bank=question_bank,
                topics=topic_dicts,
                num_sets=num_sets,
                exclude_questions=existing_questions,
            )
        elif settings.is_ai_configured and not body.use_demo:
            if num_sets > 10:
                raise HTTPException(
                    status_code=400,
                    detail="Với tài liệu giáo trình cần AI tự biên soạn mới, mỗi lần tạo tối đa 10 bộ đề để đảm bảo tốc độ và không trùng lặp.",
                )
            question_sets, note = generate_batch_quizzes_with_ai(
                extracted_content=bp["extracted_content"],
                title=body.title,
                topics=topic_dicts,
                difficulty_mix=body.difficulty_mix.model_dump(),
                num_sets=num_sets,
                custom_instructions=body.custom_instructions,
                settings=settings,
                avoid_questions=existing_questions,
            )
        elif settings.allow_demo_mode:
            if num_sets > 3:
                raise HTTPException(
                    status_code=400,
                    detail="Tài liệu mẫu chỉ có 12 câu (tối đa 3 bộ đề nhỏ). Hãy tải file ngân hàng câu hỏi thật hoặc gắn Gemini API Key để tạo nhiều bộ đề.",
                )
            for s_idx in range(num_sets):
                question_sets.append(
                    demo_generate_quiz(
                        extracted_content=bp["extracted_content"],
                        topics=topic_dicts,
                        set_offset=s_idx,
                    )
                )
        else:
            raise HTTPException(status_code=503, detail="Chưa cấu hình GEMINI_API_KEY.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi khi tạo bộ đề: {exc}")

    items_to_save: List[Dict[str, Any]] = []
    unique_total = 0

    if is_per_topic:
        for idx_s, entry in enumerate(per_topic_entries, start=1):
            t_obj = entry["topic"]
            qs = entry["questions"]
            unique_total += len(qs)
            t_title = str(t_obj.get("title") or f"Chương {idx_s}").strip()
            if body.title and body.title.lower() not in t_title.lower():
                q_title = f"{body.title} — {t_title}"[:160]
            else:
                q_title = t_title[:160]
            items_to_save.append(
                {
                    "user_id": user["id"],
                    "folder_id": folder["id"],
                    "title": q_title,
                    "description": t_obj.get("description") or bp.get("summary", ""),
                    "source_files": bp.get("source_files", []),
                    "duration_minutes": body.duration_minutes,
                    "blueprint": {
                        "blueprint_id": bp["id"],
                        "batch_mode": "per_topic",
                        "set_index": idx_s,
                        "total_sets": len(per_topic_entries),
                        "topics": [t_obj],
                        "difficulty_mix": body.difficulty_mix.model_dump(),
                        "custom_instructions": body.custom_instructions,
                    },
                    "questions": qs,
                    "is_shared": False,
                    "share_code": None,
                }
            )
    else:
        # Auto-continue sequential numbering ("Đề số 16, 17...") when appending into an existing folder!
        start_num = 1
        if existing_in_folder and num_sets > 1:
            import re as _re

            max_seen = 0
            for ex_q in existing_in_folder:
                m_num = _re.search(r"Đề\s+số\s+(\d+)\b", str(ex_q.get("title") or ""), flags=_re.IGNORECASE)
                if m_num:
                    max_seen = max(max_seen, int(m_num.group(1)))
            start_num = (max_seen + 1) if max_seen > 0 else (len(existing_in_folder) + 1)

        for offset, qs in enumerate(question_sets):
            idx_s = start_num + offset
            unique_total += len(qs)
            q_title = f"{body.title} — Đề số {idx_s:02d}" if num_sets > 1 else body.title
            items_to_save.append(
                {
                    "user_id": user["id"],
                    "folder_id": folder["id"],
                    "title": q_title,
                    "description": bp.get("summary", ""),
                    "source_files": bp.get("source_files", []),
                    "duration_minutes": body.duration_minutes,
                    "blueprint": {
                        "blueprint_id": bp["id"],
                        "batch_mode": "mixed",
                        "set_index": idx_s,
                        "total_sets": num_sets,
                        "topics": topic_dicts,
                        "difficulty_mix": body.difficulty_mix.model_dump(),
                        "custom_instructions": body.custom_instructions,
                    },
                    "questions": qs,
                    "is_shared": False,
                    "share_code": None,
                }
            )

    saved_rows = storage.create_quizzes_bulk(items_to_save)
    created_quizzes = [
        _to_quiz_detail(saved, storage, owner_name=user["display_name"])
        for saved in saved_rows
    ]

    return BatchGenerateResponse(
        folder_id=folder["id"],
        folder_name=folder["name"],
        total_sets=len(created_quizzes),
        unique_questions_used=unique_total,
        note=note,
        quizzes=created_quizzes,
    )


@app.post("/api/quizzes/generate", response_model=QuizDetail)
def generate_quiz(
    body: GenerateQuizRequest,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> QuizDetail:
    settings = get_settings()
    storage = get_storage(settings)

    bp = storage.get_blueprint(body.blueprint_id)
    if not bp or bp["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy bản phân tích tài liệu. Hãy tải lại tài liệu.")

    folder = storage.get_folder(body.folder_id)
    if not folder or folder["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Thư mục lưu bài thi không hợp lệ.")

    topic_dicts = [t.model_dump() for t in body.topics]
    active_count = sum(int(t["question_count"]) for t in topic_dicts if t.get("enabled", True))
    question_bank = bp.get("question_bank") or []
    max_q = min(500, len(question_bank)) if question_bank else 100
    if active_count <= 0:
        raise HTTPException(status_code=400, detail="Tổng số câu hỏi phải lớn hơn 0.")
    if active_count > max_q:
        raise HTTPException(status_code=400, detail=f"Tối đa {max_q} câu hỏi cho mỗi bộ đề.")

    existing_in_folder = storage.list_quizzes_in_folder(folder["id"])
    existing_questions = [
        q_item
        for ex_q in existing_in_folder
        for q_item in (ex_q.get("questions") or [])
        if q_item.get("question")
    ]

    try:
        if question_bank:
            questions = sample_quiz_from_mcq_bank(
                question_bank=question_bank,
                topics=topic_dicts,
                exclude_questions=existing_questions,
            )
        elif settings.is_ai_configured and not body.use_demo:
            questions = generate_quiz_with_ai(
                extracted_content=bp["extracted_content"],
                title=body.title,
                topics=topic_dicts,
                difficulty_mix=body.difficulty_mix.model_dump(),
                custom_instructions=body.custom_instructions,
                settings=settings,
                avoid_questions=existing_questions,
            )
        elif settings.allow_demo_mode:
            questions = demo_generate_quiz(
                extracted_content=bp["extracted_content"],
                topics=topic_dicts,
                set_offset=len(existing_in_folder),
            )
        else:
            raise HTTPException(status_code=503, detail="Chưa cấu hình GEMINI_API_KEY.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi khi sinh bộ câu hỏi: {exc}")

    quiz = storage.create_quiz(
        {
            "user_id": user["id"],
            "folder_id": folder["id"],
            "title": body.title,
            "description": bp.get("summary", ""),
            "source_files": bp.get("source_files", []),
            "duration_minutes": body.duration_minutes,
            "blueprint": {
                "blueprint_id": bp["id"],
                "topics": topic_dicts,
                "difficulty_mix": body.difficulty_mix.model_dump(),
                "custom_instructions": body.custom_instructions,
            },
            "questions": questions,
            "is_shared": False,
            "share_code": None,
        }
    )
    return _to_quiz_detail(quiz, storage)


# ==============================================================================
# Quiz CRUD & Sharing across Networks
# ==============================================================================

@app.get("/api/workspace")
async def get_workspace_bundle(user: Dict[str, Any] = Depends(get_owner_user)) -> Dict[str, Any]:
    """Single-roundtrip parallel fetch of folders + quiz summaries for fast Dashboard loads."""
    storage = get_storage()
    folders, quizzes, attempts, refs = await asyncio.gather(
        asyncio.to_thread(storage.list_folders, user["id"]),
        asyncio.to_thread(storage.list_quizzes, user["id"], None),
        asyncio.to_thread(storage.list_user_attempt_stats, user["id"]),
        asyncio.to_thread(storage.list_folder_references, user["id"], None),
    )
    if not folders:
        folders = [await asyncio.to_thread(storage.create_folder, user["id"], "Thư mục mặc định", "#7C3AED")]

    folder_counts: Dict[str, int] = {}
    for q in quizzes:
        fid = q["folder_id"]
        folder_counts[fid] = folder_counts.get(fid, 0) + 1

    ref_counts: Dict[str, int] = {}
    for r in refs:
        fid = r.get("folder_id")
        if fid:
            ref_counts[fid] = ref_counts.get(fid, 0) + 1

    by_quiz: Dict[str, List[Dict[str, Any]]] = {}
    for a in attempts:
        by_quiz.setdefault(a["quiz_id"], []).append(a)

    folder_outs = [
        _to_folder_out(f, folder_counts.get(f["id"], 0), ref_counts.get(f["id"], 0)).model_dump()
        for f in folders
    ]

    quiz_outs = []
    for q in quizzes:
        stats = _summarize_quiz_attempts(by_quiz.get(q["id"], []))
        quiz_outs.append(
            QuizSummary(
                id=q["id"],
                user_id=q["user_id"],
                folder_id=q["folder_id"],
                title=q["title"],
                description=q.get("description", ""),
                source_files=q.get("source_files", []),
                duration_minutes=int(q["duration_minutes"]),
                question_count=len(q.get("questions") or []),
                is_shared=bool(q.get("is_shared", False)),
                share_code=q.get("share_code"),
                best_score_percent=stats["best_score_percent"],
                latest_score_percent=stats["latest_score_percent"],
                latest_score_correct=stats["latest_score_correct"],
                latest_score_total=stats["latest_score_total"],
                attempt_count=stats["attempt_count"],
                has_active_attempt=stats["has_active_attempt"],
                recent_scores=stats["recent_scores"],
                created_at=q["created_at"],
                updated_at=q["updated_at"],
            ).model_dump()
        )
    return {"folders": folder_outs, "quizzes": quiz_outs}


@app.get("/api/quizzes", response_model=List[QuizSummary])
def list_quizzes(
    folder_id: Optional[str] = None,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> List[QuizSummary]:
    storage = get_storage()
    quizzes = storage.list_quizzes(user["id"], folder_id=folder_id)
    attempts = storage.list_user_attempt_stats(user["id"])

    by_quiz: Dict[str, List[Dict[str, Any]]] = {}
    for a in attempts:
        by_quiz.setdefault(a["quiz_id"], []).append(a)

    summaries: List[QuizSummary] = []
    for q in quizzes:
        stats = _summarize_quiz_attempts(by_quiz.get(q["id"], []))
        summaries.append(
            QuizSummary(
                id=q["id"],
                user_id=q["user_id"],
                folder_id=q["folder_id"],
                title=q["title"],
                description=q.get("description", ""),
                source_files=q.get("source_files", []),
                duration_minutes=int(q["duration_minutes"]),
                question_count=len(q.get("questions") or []),
                is_shared=bool(q.get("is_shared", False)),
                share_code=q.get("share_code"),
                best_score_percent=stats["best_score_percent"],
                latest_score_percent=stats["latest_score_percent"],
                latest_score_correct=stats["latest_score_correct"],
                latest_score_total=stats["latest_score_total"],
                attempt_count=stats["attempt_count"],
                has_active_attempt=stats["has_active_attempt"],
                recent_scores=stats["recent_scores"],
                created_at=q["created_at"],
                updated_at=q["updated_at"],
            )
        )
    return summaries


@app.get("/api/quizzes/{quiz_id}", response_model=QuizDetail)
def get_quiz(
    quiz_id: str,
    user: Dict[str, Any] = Depends(get_current_user),
    x_folder_access_token: Optional[str] = Header(default=None, alias="X-Folder-Access-Token"),
) -> QuizDetail:
    storage = get_storage()
    quiz = storage.get_quiz(quiz_id)
    if not quiz:
        raise HTTPException(status_code=404, detail="Không tìm thấy bộ đề.")
    if not _can_access_quiz(quiz, user, storage, x_folder_access_token):
        raise HTTPException(status_code=403, detail="Bạn không có quyền xem bộ đề riêng tư này.")
    return _to_quiz_detail(quiz, storage)


@app.patch("/api/quizzes/{quiz_id}", response_model=QuizDetail)
def update_quiz(
    quiz_id: str,
    body: QuizUpdateRequest,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> QuizDetail:
    storage = get_storage()
    quiz = storage.get_quiz(quiz_id)
    if not quiz or quiz["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy bộ đề.")

    fields: Dict[str, Any] = {}
    if body.title is not None:
        fields["title"] = body.title.strip()
    if body.duration_minutes is not None:
        fields["duration_minutes"] = body.duration_minutes
    if body.folder_id is not None:
        folder = storage.get_folder(body.folder_id)
        if not folder or folder["user_id"] != user["id"]:
            raise HTTPException(status_code=404, detail="Thư mục đích không hợp lệ.")
        fields["folder_id"] = folder["id"]
    if body.is_shared is not None:
        fields["is_shared"] = body.is_shared
        if body.is_shared and not quiz.get("share_code"):
            code = generate_share_code()
            for _ in range(10):
                if not storage.get_quiz_by_share_code(code):
                    break
                code = generate_share_code()
            fields["share_code"] = code

    updated = storage.update_quiz(quiz_id, user["id"], fields)
    if not updated:
        raise HTTPException(status_code=404, detail="Cập nhật bộ đề thất bại.")
    return _to_quiz_detail(updated, storage)


@app.delete("/api/quizzes/{quiz_id}")
def delete_quiz(quiz_id: str, user: Dict[str, Any] = Depends(get_owner_user)) -> Dict[str, Any]:
    storage = get_storage()
    ok = storage.delete_quiz(quiz_id, user["id"])
    if not ok:
        raise HTTPException(status_code=404, detail="Không tìm thấy bộ đề.")
    return {"deleted": True, "id": quiz_id}


# ==============================================================================
# AI Detailed Explanations (Owner-Only — Cached Permanently to Cloud)
# ==============================================================================

@app.post("/api/quizzes/{quiz_id}/questions/{question_id}/explain", response_model=ExplainQuestionResponse)
async def explain_single_question(
    quiz_id: str,
    question_id: str,
    body: Optional[ExplainQuestionRequest] = None,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> ExplainQuestionResponse:
    """Generate & persist a rich AI explanation for 1 question (Owner-only; guests view cached explanations)."""
    settings = get_settings()
    storage = get_storage(settings)
    req = body or ExplainQuestionRequest()

    quiz = await asyncio.to_thread(storage.get_quiz, quiz_id)
    if not quiz or quiz["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy bộ đề hoặc bạn không phải chủ sở hữu.")

    questions = list(quiz.get("questions") or [])
    q_idx = next((i for i, q in enumerate(questions) if str(q.get("id")) == question_id), -1)
    if q_idx < 0:
        raise HTTPException(status_code=404, detail="Không tìm thấy câu hỏi trong bộ đề.")

    target_q = dict(questions[q_idx])
    if not req.force and not is_generic_explanation(target_q.get("explanation")):
        return ExplainQuestionResponse(
            quiz_id=quiz_id,
            question_id=question_id,
            explanation=str(target_q.get("explanation") or ""),
            source_excerpt=str(target_q.get("source_excerpt") or ""),
            used_reference_titles=[],
            cached=True,
        )

    if not settings.is_ai_configured:
        raise HTTPException(
            status_code=400,
            detail="Chưa cấu hình GEMINI_API_KEY. Hãy gắn API Key ở thanh trên cùng để dùng giải thích AI.",
        )

    ref_docs = await asyncio.to_thread(storage.get_folder_references_with_content, user["id"], quiz["folder_id"])

    try:
        result = await asyncio.to_thread(
            explain_single_question_with_ai,
            target_q,
            ref_docs,
            quiz.get("title", ""),
            settings,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi khi tạo giải thích AI: {exc}")

    target_q["explanation"] = result["explanation"]
    if result.get("source_excerpt"):
        target_q["source_excerpt"] = result["source_excerpt"]
    questions[q_idx] = target_q

    await asyncio.to_thread(storage.update_quiz, quiz_id, user["id"], {"questions": questions})

    return ExplainQuestionResponse(
        quiz_id=quiz_id,
        question_id=question_id,
        explanation=target_q["explanation"],
        source_excerpt=str(target_q.get("source_excerpt") or ""),
        used_reference_titles=result.get("used_reference_titles") or [],
        cached=False,
    )


@app.post("/api/quizzes/{quiz_id}/explain-all", response_model=ExplainQuizResponse)
async def explain_all_questions_in_quiz(
    quiz_id: str,
    body: Optional[ExplainQuizRequest] = None,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> ExplainQuizResponse:
    """Batch-generate & persist detailed AI explanations for an entire quiz (Owner-only)."""
    settings = get_settings()
    storage = get_storage(settings)
    req = body or ExplainQuizRequest()

    quiz = await asyncio.to_thread(storage.get_quiz, quiz_id)
    if not quiz or quiz["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy bộ đề hoặc bạn không phải chủ sở hữu.")

    if not settings.is_ai_configured:
        raise HTTPException(
            status_code=400,
            detail="Chưa cấu hình GEMINI_API_KEY. Hãy gắn API Key ở thanh trên cùng để tạo lời giải AI hàng loạt.",
        )

    questions = list(quiz.get("questions") or [])
    if not questions:
        return ExplainQuizResponse(
            quiz_id=quiz_id,
            explained_count=0,
            skipped_count=0,
            total_questions=0,
            used_reference_titles=[],
            questions=[],
        )

    ref_docs = await asyncio.to_thread(storage.get_folder_references_with_content, user["id"], quiz["folder_id"])

    try:
        batch_res = await asyncio.to_thread(
            explain_quiz_batch_with_ai,
            questions,
            req.only_missing,
            ref_docs,
            quiz.get("title", ""),
            settings,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi khi tạo lời giải AI hàng loạt: {exc}")

    updated_questions = batch_res["questions"]
    if batch_res["explained_count"] > 0:
        await asyncio.to_thread(storage.update_quiz, quiz_id, user["id"], {"questions": updated_questions})

    return ExplainQuizResponse(
        quiz_id=quiz_id,
        explained_count=batch_res["explained_count"],
        skipped_count=batch_res["skipped_count"],
        total_questions=len(updated_questions),
        used_reference_titles=batch_res.get("used_reference_titles") or [],
        questions=[QuizQuestion(**q) for q in updated_questions],
    )


@app.get("/api/public/catalog", response_model=PublicCatalogOut)
async def get_public_catalog(
    x_device_token: Optional[str] = Header(default=None, alias="X-Device-Token"),
) -> PublicCatalogOut:
    """Public Free Access showcase: explicitly free quizzes on top + password-protected shared folders below."""
    storage = get_storage()
    shared_folders, shared_quizzes, user_att_map = await asyncio.gather(
        asyncio.to_thread(storage.list_public_shared_folders),
        asyncio.to_thread(storage.list_public_shared_quizzes),
        asyncio.to_thread(_optional_user_attempt_map, storage, x_device_token),
    )

    folder_map: Dict[str, Dict[str, Any]] = {f["id"]: f for f in shared_folders}
    owner_cache: Dict[str, Optional[str]] = {}

    def _owner_name(uid: str) -> Optional[str]:
        if uid not in owner_cache:
            u = storage.get_user_by_id(uid)
            owner_cache[uid] = u["display_name"] if u else None
        return owner_cache[uid]

    # Build folder summaries in parallel
    folder_quiz_lists = await asyncio.gather(
        *[asyncio.to_thread(storage.list_quizzes_in_folder, f["id"]) for f in shared_folders]
    ) if shared_folders else []

    protected_folders: List[PublicProtectedFolderItem] = []
    for f, q_list in zip(shared_folders, folder_quiz_lists):
        free_cnt = sum(1 for q in q_list if q.get("is_shared"))
        total_cnt = len(q_list)
        protected_folders.append(
            PublicProtectedFolderItem(
                folder_id=f["id"],
                folder_name=f["name"],
                folder_color=f.get("color", "#7C3AED"),
                owner_name=_owner_name(f["user_id"]),
                share_code=f["share_code"],
                has_password=bool(f.get("share_password_hash")),
                total_quiz_count=total_cnt,
                free_quiz_count=free_cnt,
                locked_quiz_count=max(0, total_cnt - free_cnt),
            )
        )

    free_quizzes: List[PublicFreeQuizItem] = []
    for q in shared_quizzes:
        f_obj = folder_map.get(q["folder_id"])
        if f_obj is None:
            f_obj = await asyncio.to_thread(storage.get_folder, q["folder_id"])
            if f_obj:
                folder_map[f_obj["id"]] = f_obj
        stats = _summarize_quiz_attempts(user_att_map.get(q["id"], []))
        free_quizzes.append(
            PublicFreeQuizItem(
                id=q["id"],
                title=q["title"],
                description=q.get("description", ""),
                duration_minutes=int(q["duration_minutes"]),
                question_count=len(q.get("questions") or []),
                folder_id=q["folder_id"],
                folder_name=f_obj["name"] if f_obj else "",
                folder_color=(f_obj.get("color") or "#7C3AED") if f_obj else "#7C3AED",
                owner_name=_owner_name(q["user_id"]),
                share_code=q.get("share_code"),
                best_score_percent=stats["best_score_percent"],
                latest_score_percent=stats["latest_score_percent"],
                latest_score_correct=stats["latest_score_correct"],
                latest_score_total=stats["latest_score_total"],
                attempt_count=stats["attempt_count"],
                has_active_attempt=stats["has_active_attempt"],
                recent_scores=stats["recent_scores"],
                created_at=q["created_at"],
            )
        )

    return PublicCatalogOut(free_quizzes=free_quizzes, protected_folders=protected_folders)


@app.get("/api/share/folder/{share_code}", response_model=SharedFolderOut)
def get_shared_folder(
    share_code: str,
    x_folder_access_token: Optional[str] = Header(default=None, alias="X-Folder-Access-Token"),
    x_device_token: Optional[str] = Header(default=None, alias="X-Device-Token"),
) -> SharedFolderOut:
    storage = get_storage()
    folder = storage.get_folder_by_share_code(share_code)
    if not folder:
        raise HTTPException(status_code=404, detail="Link chia sẻ thư mục không tồn tại hoặc chủ sở hữu đã tắt chia sẻ.")
    pw_hash = folder.get("share_password_hash") or ""
    unlocked = (not pw_hash) or (
        bool(x_folder_access_token)
        and verify_folder_access_token(x_folder_access_token, folder["id"], folder["share_code"], pw_hash)
    )
    user_att_map = _optional_user_attempt_map(storage, x_device_token)
    return _build_shared_folder_out(folder, storage, unlocked=unlocked, user_attempts_by_quiz=user_att_map)


@app.post("/api/share/folder/{share_code}/unlock", response_model=SharedFolderOut)
def unlock_shared_folder(
    share_code: str,
    body: UnlockFolderRequest,
    x_device_token: Optional[str] = Header(default=None, alias="X-Device-Token"),
) -> SharedFolderOut:
    storage = get_storage()
    folder = storage.get_folder_by_share_code(share_code)
    if not folder:
        raise HTTPException(status_code=404, detail="Link chia sẻ thư mục không tồn tại hoặc đã bị tắt.")
    pw_hash = folder.get("share_password_hash") or ""
    if pw_hash and not verify_share_password(body.password.strip(), pw_hash):
        raise HTTPException(status_code=403, detail="Mật khẩu thư mục không đúng. Vui lòng thử lại.")
    user_att_map = _optional_user_attempt_map(storage, x_device_token)
    return _build_shared_folder_out(folder, storage, unlocked=True, user_attempts_by_quiz=user_att_map)


@app.post("/api/share/folder/{share_code}/clone", response_model=FolderOut)
def clone_shared_folder(
    share_code: str,
    user: Dict[str, Any] = Depends(get_owner_user),
    x_folder_access_token: Optional[str] = Header(default=None, alias="X-Folder-Access-Token"),
) -> FolderOut:
    storage = get_storage()
    source_folder = storage.get_folder_by_share_code(share_code)
    if not source_folder:
        raise HTTPException(status_code=404, detail="Link chia sẻ thư mục không tồn tại hoặc đã bị tắt.")
    pw_hash = source_folder.get("share_password_hash") or ""
    if pw_hash and not (
        x_folder_access_token
        and verify_folder_access_token(x_folder_access_token, source_folder["id"], source_folder["share_code"], pw_hash)
    ):
        raise HTTPException(status_code=403, detail="Vui lòng nhập mật khẩu mở khóa thư mục trước khi sao chép.")

    source_quizzes = storage.list_quizzes_in_folder(source_folder["id"])
    new_folder = storage.create_folder(
        user["id"],
        f"{source_folder['name']} (Bản sao)",
        source_folder.get("color", "#7C3AED"),
    )
    if source_quizzes:
        clones = [
            {
                "user_id": user["id"],
                "folder_id": new_folder["id"],
                "title": q["title"],
                "description": q.get("description", ""),
                "source_files": q.get("source_files", []),
                "duration_minutes": int(q["duration_minutes"]),
                "blueprint": q.get("blueprint", {}),
                "questions": q.get("questions", []),
                "is_shared": False,
                "share_code": None,
            }
            for q in source_quizzes
        ]
        storage.create_quizzes_bulk(clones)
    return _to_folder_out(new_folder, len(source_quizzes))


@app.get("/api/share/{share_code}", response_model=QuizDetail)
def get_shared_quiz(share_code: str) -> QuizDetail:
    storage = get_storage()
    quiz = storage.get_quiz_by_share_code(share_code)
    if not quiz:
        raise HTTPException(status_code=404, detail="Link chia sẻ không tồn tại hoặc chủ sở hữu đã tắt chia sẻ.")
    return _to_quiz_detail(quiz, storage)


@app.post("/api/share/{share_code}/clone", response_model=QuizDetail)
def clone_shared_quiz(
    share_code: str,
    folder_id: Optional[str] = None,
    user: Dict[str, Any] = Depends(get_owner_user),
) -> QuizDetail:
    storage = get_storage()
    source = storage.get_quiz_by_share_code(share_code)
    if not source:
        raise HTTPException(status_code=404, detail="Link chia sẻ không tồn tại hoặc đã bị tắt.")

    folders = storage.list_folders(user["id"])
    target_folder_id = folder_id
    if target_folder_id:
        if not any(f["id"] == target_folder_id for f in folders):
            raise HTTPException(status_code=404, detail="Thư mục lưu không hợp lệ.")
    else:
        if not folders:
            folders = [storage.create_folder(user["id"], "Thư mục mặc định", "#7C3AED")]
        target_folder_id = folders[0]["id"]

    cloned = storage.create_quiz(
        {
            "user_id": user["id"],
            "folder_id": target_folder_id,
            "title": f"{source['title']} (Bản sao)",
            "description": source.get("description", ""),
            "source_files": source.get("source_files", []),
            "duration_minutes": source["duration_minutes"],
            "blueprint": source.get("blueprint", {}),
            "questions": source.get("questions", []),
            "is_shared": False,
            "share_code": None,
        }
    )
    return _to_quiz_detail(cloned, storage)


# ==============================================================================
# Live Exam Attempts (Auto-saved in Cloud -> Refresh-proof!)
# ==============================================================================

@app.get("/api/quizzes/{quiz_id}/attempts", response_model=List[AttemptOut])
def list_quiz_attempts(
    quiz_id: str,
    user: Dict[str, Any] = Depends(get_current_user),
    x_folder_access_token: Optional[str] = Header(default=None, alias="X-Folder-Access-Token"),
) -> List[AttemptOut]:
    storage = get_storage()
    quiz = storage.get_quiz(quiz_id)
    if not quiz:
        raise HTTPException(status_code=404, detail="Không tìm thấy bộ đề.")
    if not _can_access_quiz(quiz, user, storage, x_folder_access_token):
        raise HTTPException(status_code=403, detail="Không có quyền truy cập.")
    rows = storage.list_attempts(quiz_id, user["id"])
    return [_to_attempt_out(r) for r in rows if (r.get("mode") or "exam") != "mistake_review"]


@app.post("/api/quizzes/{quiz_id}/attempts/start", response_model=AttemptOut)
def start_or_resume_attempt(
    quiz_id: str,
    body: StartAttemptRequest,
    user: Dict[str, Any] = Depends(get_current_user),
    x_folder_access_token: Optional[str] = Header(default=None, alias="X-Folder-Access-Token"),
) -> AttemptOut:
    storage = get_storage()
    quiz = storage.get_quiz(quiz_id)
    if not quiz:
        raise HTTPException(status_code=404, detail="Không tìm thấy bộ đề.")
    if not _can_access_quiz(quiz, user, storage, x_folder_access_token):
        raise HTTPException(status_code=403, detail="Bạn không có quyền làm bộ đề này.")

    # Resume active attempt if exists (same mode) and user isn't explicitly requesting a fresh / filtered attempt
    if not body.force_new and not body.only_question_ids:
        active = storage.get_active_attempt(quiz_id, user["id"])
        if active and (active.get("mode") or "exam") == body.mode:
            if body.mode == "practice":
                return _to_attempt_out(active)
            rem = compute_remaining_seconds(active["started_at"], int(active["duration_seconds"]), active["status"])
            if rem > 0:
                return _to_attempt_out(active)
            # Expired active exam attempt -> auto-submit it before starting a new one
            correct, total, pct, _ = _grade_attempt(quiz, active)
            storage.update_attempt(
                active["id"],
                user["id"],
                {
                    "status": "submitted",
                    "submitted_at": utc_now_iso(),
                    "score_correct": correct,
                    "score_total": total,
                    "score_percent": pct,
                },
            )

    questions = quiz.get("questions") or []
    if body.only_question_ids:
        wanted = set(body.only_question_ids)
        selected = [q for q in questions if q["id"] in wanted]
        if not selected:
            selected = questions
    else:
        selected = list(questions)

    q_order = [q["id"] for q in selected]
    if body.shuffle_questions:
        random.shuffle(q_order)

    option_orders: Dict[str, List[int]] = {}
    for q in selected:
        indices = list(range(len(q.get("options") or [])))
        if body.shuffle_options:
            random.shuffle(indices)
        option_orders[q["id"]] = indices

    duration_minutes = body.custom_duration_minutes or int(quiz["duration_minutes"])
    if body.only_question_ids and not body.custom_duration_minutes:
        # Proportional time when retrying only wrong questions
        ratio = max(0.2, len(selected) / max(1, len(questions)))
        duration_minutes = max(2, round(int(quiz["duration_minutes"]) * ratio))

    attempt = storage.create_attempt(
        {
            "quiz_id": quiz_id,
            "user_id": user["id"],
            "user_name": user["display_name"],
            "mode": body.mode,
            "status": "in_progress",
            "question_order": q_order,
            "option_orders": option_orders,
            "answers": {},
            "flagged": [],
            "duration_seconds": 0 if body.mode == "practice" else duration_minutes * 60,
            "score_total": len(q_order),
        }
    )
    return _to_attempt_out(attempt)


@app.get("/api/attempts/{attempt_id}", response_model=AttemptOut)
def get_attempt(attempt_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> AttemptOut:
    storage = get_storage()
    attempt = storage.get_attempt(attempt_id)
    if not attempt or attempt["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiên làm bài.")
    return _to_attempt_out(attempt)


@app.patch("/api/attempts/{attempt_id}/progress", response_model=AttemptOut)
def save_attempt_progress(
    attempt_id: str,
    body: SaveProgressRequest,
    user: Dict[str, Any] = Depends(get_current_user),
) -> AttemptOut:
    storage = get_storage()
    attempt = storage.get_attempt(attempt_id)
    if not attempt or attempt["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiên làm bài.")
    if attempt["status"] == "submitted":
        return _to_attempt_out(attempt)

    updated = storage.update_attempt(
        attempt_id,
        user["id"],
        {"answers": body.answers, "flagged": body.flagged},
    )
    return _to_attempt_out(updated or attempt)


@app.post("/api/attempts/{attempt_id}/submit", response_model=AttemptResultOut)
def submit_attempt(
    attempt_id: str,
    body: Optional[SaveProgressRequest] = None,
    user: Dict[str, Any] = Depends(get_current_user),
) -> AttemptResultOut:
    storage = get_storage()
    attempt = storage.get_attempt(attempt_id)
    if not attempt or attempt["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiên làm bài.")

    quiz = storage.get_quiz(attempt["quiz_id"])
    if not quiz:
        raise HTTPException(status_code=404, detail="Bộ đề của phiên làm bài không còn tồn tại.")

    if attempt["status"] != "submitted":
        merged_answers = body.answers if body is not None else attempt.get("answers", {})
        merged_flagged = body.flagged if body is not None else attempt.get("flagged", [])
        attempt["answers"] = merged_answers
        attempt["flagged"] = merged_flagged

        correct, total, pct, breakdown = _grade_attempt(quiz, attempt)
        attempt = storage.update_attempt(
            attempt_id,
            user["id"],
            {
                "status": "submitted",
                "answers": merged_answers,
                "flagged": merged_flagged,
                "submitted_at": utc_now_iso(),
                "score_correct": correct,
                "score_total": total,
                "score_percent": pct,
            },
        ) or attempt
    else:
        _, _, _, breakdown = _grade_attempt(quiz, attempt)

    return AttemptResultOut(
        attempt=_to_attempt_out(attempt),
        quiz=_to_quiz_detail(quiz, storage),
        topic_breakdown=breakdown,
    )


@app.get("/api/attempts/{attempt_id}/result", response_model=AttemptResultOut)
def get_attempt_result(attempt_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> AttemptResultOut:
    storage = get_storage()
    attempt = storage.get_attempt(attempt_id)
    if not attempt or attempt["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Không tìm thấy kết quả bài thi.")
    quiz = storage.get_quiz(attempt["quiz_id"])
    if not quiz:
        raise HTTPException(status_code=404, detail="Không tìm thấy bộ đề.")
    _, _, _, breakdown = _grade_attempt(quiz, attempt)
    return AttemptResultOut(
        attempt=_to_attempt_out(attempt),
        quiz=_to_quiz_detail(quiz, storage),
        topic_breakdown=breakdown,
    )


# ==============================================================================
# Mistakes Bank — Tổng hợp & Làm lại những câu sai (Chủ sở hữu & Khách)
# ==============================================================================

@app.get("/api/mistakes", response_model=MistakesSummaryOut)
def get_user_mistakes(
    folder_id: Optional[str] = None,
    share_code: Optional[str] = None,
    quiz_id: Optional[str] = None,
    user: Dict[str, Any] = Depends(get_current_user),
    x_folder_access_token: Optional[str] = Header(default=None, alias="X-Folder-Access-Token"),
) -> MistakesSummaryOut:
    """Aggregate all questions the current user got wrong (by folder, shared folder, quiz, or overall)."""
    storage = get_storage()
    scope_label = "Tất cả các bộ đề đã làm"
    scoped_quizzes: Dict[str, Dict[str, Any]] = {}

    if share_code:
        folder = storage.get_folder_by_share_code(share_code)
        if not folder:
            raise HTTPException(status_code=404, detail="Không tìm thấy thư mục chia sẻ.")
        scope_label = f"Thư mục: {folder['name']}"
        for q in storage.list_quizzes_in_folder(folder["id"]):
            if _can_access_quiz(q, user, storage, x_folder_access_token):
                scoped_quizzes[q["id"]] = q
    elif quiz_id:
        q = storage.get_quiz(quiz_id)
        if not q or not _can_access_quiz(q, user, storage, x_folder_access_token):
            raise HTTPException(status_code=404, detail="Không tìm thấy bộ đề.")
        scope_label = q["title"]
        scoped_quizzes[q["id"]] = q
    elif folder_id:
        folder = storage.get_folder(folder_id)
        if not folder:
            raise HTTPException(status_code=404, detail="Không tìm thấy thư mục.")
        scope_label = f"Thư mục: {folder['name']}"
        for q in storage.list_quizzes_in_folder(folder["id"]):
            if _can_access_quiz(q, user, storage, x_folder_access_token):
                scoped_quizzes[q["id"]] = q

    attempts = storage.list_user_attempts(user["id"])
    if not attempts:
        return MistakesSummaryOut(scope_label=scope_label)

    # If no explicit scope filter was given, resolve all quizzes the user has attempted & can still access
    if not share_code and not quiz_id and not folder_id:
        seen_qids = {a["quiz_id"] for a in attempts}
        for qid in seen_qids:
            q = storage.get_quiz(qid)
            if q and _can_access_quiz(q, user, storage, x_folder_access_token):
                scoped_quizzes[q["id"]] = q

    if not scoped_quizzes:
        return MistakesSummaryOut(scope_label=scope_label)

    # Replay attempts chronologically (oldest -> newest) so re-doing a wrong question correctly marks it mastered!
    scoped_attempts = [a for a in attempts if a["quiz_id"] in scoped_quizzes]
    scoped_attempts.sort(key=lambda a: str(a.get("submitted_at") or a.get("updated_at") or a.get("started_at") or ""))

    q_lookup_by_quiz: Dict[str, Dict[str, Dict[str, Any]]] = {
        qz_id: {str(item["id"]): item for item in (qz.get("questions") or [])}
        for qz_id, qz in scoped_quizzes.items()
    }

    # key: (quiz_id, question_id) -> tracking dict
    mistake_map: Dict[tuple[str, str], Dict[str, Any]] = {}

    for att in scoped_attempts:
        qz_id = att["quiz_id"]
        q_lookup = q_lookup_by_quiz.get(qz_id) or {}
        mode = att.get("mode") or "exam"
        status = att.get("status") or "in_progress"
        answers = att.get("answers") or {}
        q_order = att.get("question_order") or []
        ts = str(att.get("submitted_at") or att.get("updated_at") or att.get("started_at") or "")

        if status == "submitted":
            eval_qids = list(answers.keys()) if mode == "mistake_review" else list(q_order)
            for qid in eval_qids:
                qid_str = str(qid)
                q_obj = q_lookup.get(qid_str)
                if not q_obj:
                    continue
                chosen = answers.get(qid_str)
                is_right = chosen is not None and int(chosen) == int(q_obj["correct_index"])
                key = (qz_id, qid_str)
                if is_right:
                    if key in mistake_map:
                        mistake_map[key]["still_wrong"] = False
                else:
                    rec = mistake_map.get(key)
                    if rec is None:
                        mistake_map[key] = {
                            "wrong_count": 1,
                            "still_wrong": True,
                            "last_chosen_index": int(chosen) if chosen is not None else None,
                            "last_wrong_at": ts,
                        }
                    else:
                        rec["wrong_count"] += 1
                        rec["still_wrong"] = True
                        rec["last_chosen_index"] = int(chosen) if chosen is not None else None
                        rec["last_wrong_at"] = ts
        elif status == "in_progress" and mode == "practice":
            # In Practice mode, include questions already answered wrong even before clicking "Tổng kết"
            for qid_raw, chosen in answers.items():
                qid_str = str(qid_raw)
                q_obj = q_lookup.get(qid_str)
                if not q_obj or chosen is None:
                    continue
                is_right = int(chosen) == int(q_obj["correct_index"])
                key = (qz_id, qid_str)
                if is_right:
                    if key in mistake_map:
                        mistake_map[key]["still_wrong"] = False
                else:
                    rec = mistake_map.get(key)
                    if rec is None:
                        mistake_map[key] = {
                            "wrong_count": 1,
                            "still_wrong": True,
                            "last_chosen_index": int(chosen),
                            "last_wrong_at": ts,
                        }
                    else:
                        rec["wrong_count"] += 1
                        rec["still_wrong"] = True
                        rec["last_chosen_index"] = int(chosen)
                        rec["last_wrong_at"] = ts

    items: List[MistakeQuestionItem] = []
    by_quiz_counts: Dict[str, Dict[str, Any]] = {}

    for (qz_id, qid_str), rec in mistake_map.items():
        qz = scoped_quizzes[qz_id]
        q_obj = q_lookup_by_quiz[qz_id][qid_str]
        items.append(
            MistakeQuestionItem(
                uid=f"{qz_id}::{qid_str}",
                quiz_id=qz_id,
                quiz_title=qz["title"],
                folder_id=qz["folder_id"],
                question_id=qid_str,
                topic_id=str(q_obj.get("topic_id") or "topic_1"),
                topic_title=str(q_obj.get("topic_title") or "Kiến thức chung"),
                difficulty=q_obj.get("difficulty") or "medium",
                question=q_obj["question"],
                options=list(q_obj.get("options") or []),
                correct_index=int(q_obj["correct_index"]),
                explanation=str(q_obj.get("explanation") or ""),
                source_excerpt=str(q_obj.get("source_excerpt") or ""),
                wrong_count=int(rec["wrong_count"]),
                still_wrong=bool(rec["still_wrong"]),
                last_chosen_index=rec["last_chosen_index"],
                last_wrong_at=str(rec["last_wrong_at"]),
            )
        )
        grp = by_quiz_counts.setdefault(
            qz_id,
            {"quiz_id": qz_id, "quiz_title": qz["title"], "still_wrong_count": 0, "total_wrong_count": 0},
        )
        grp["total_wrong_count"] += 1
        if rec["still_wrong"]:
            grp["still_wrong_count"] += 1

    # Sort: still_wrong first, then most missed, then newest mistake
    items.sort(key=lambda x: (not x.still_wrong, -x.wrong_count, x.last_wrong_at), reverse=False)
    items.sort(key=lambda x: (0 if x.still_wrong else 1, -x.wrong_count))

    still_wrong_total = sum(1 for it in items if it.still_wrong)
    mastered_total = len(items) - still_wrong_total
    quiz_groups = [
        MistakeQuizGroup(**g)
        for g in sorted(by_quiz_counts.values(), key=lambda g: (-g["still_wrong_count"], g["quiz_title"]))
    ]

    return MistakesSummaryOut(
        scope_label=scope_label,
        total_still_wrong=still_wrong_total,
        total_all_wrong=len(items),
        mastered_count=mastered_total,
        quiz_count_with_mistakes=len(quiz_groups),
        by_quiz=quiz_groups,
        items=items,
    )


@app.post("/api/mistakes/submit-review", response_model=MistakeReviewSubmitResponse)
def submit_mistake_review(
    body: MistakeReviewSubmitRequest,
    user: Dict[str, Any] = Depends(get_current_user),
    x_folder_access_token: Optional[str] = Header(default=None, alias="X-Folder-Access-Token"),
) -> MistakeReviewSubmitResponse:
    """Persist results of a cross-quiz Mistake Retake session so mastered questions automatically clear."""
    storage = get_storage()
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for ans in body.answers:
        grouped.setdefault(ans.quiz_id, []).append(
            {"question_id": ans.question_id, "chosen_index": ans.chosen_index}
        )

    total_correct = 0
    total_questions = 0
    now = utc_now_iso()

    for qz_id, entries in grouped.items():
        quiz = storage.get_quiz(qz_id)
        if not quiz or not _can_access_quiz(quiz, user, storage, x_folder_access_token):
            continue
        q_lookup = {str(q["id"]): q for q in (quiz.get("questions") or [])}
        q_order: List[str] = []
        ans_map: Dict[str, int] = {}
        qz_correct = 0
        for e in entries:
            qid = str(e["question_id"])
            q_obj = q_lookup.get(qid)
            if not q_obj:
                continue
            q_order.append(qid)
            total_questions += 1
            chosen = e["chosen_index"]
            if chosen is not None:
                ans_map[qid] = int(chosen)
                if int(chosen) == int(q_obj["correct_index"]):
                    qz_correct += 1
                    total_correct += 1

        if q_order:
            pct = round((qz_correct / len(q_order)) * 100.0, 1)
            storage.create_attempt(
                {
                    "quiz_id": qz_id,
                    "user_id": user["id"],
                    "user_name": user["display_name"],
                    "mode": "mistake_review",
                    "status": "submitted",
                    "question_order": q_order,
                    "option_orders": {},
                    "answers": ans_map,
                    "flagged": [],
                    "duration_seconds": 0,
                    "started_at": now,
                    "submitted_at": now,
                    "score_correct": qz_correct,
                    "score_total": len(q_order),
                    "score_percent": pct,
                }
            )

    if total_questions == 0:
        raise HTTPException(status_code=400, detail="Không có câu trả lời hợp lệ để lưu kết quả ôn tập.")

    overall_pct = round((total_correct / total_questions) * 100.0, 1)
    return MistakeReviewSubmitResponse(
        score_correct=total_correct,
        score_total=total_questions,
        score_percent=overall_pct,
        mastered_now=total_correct,
        still_wrong_now=total_questions - total_correct,
    )


# ==============================================================================
# SPA Entrypoints
# ==============================================================================

@app.get("/")
def serve_home() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/s/{share_code}")
def serve_shared_page(share_code: str) -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/f/{share_code}")
def serve_shared_folder_page(share_code: str) -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))
