from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator
import unicodedata


def normalize_vn(text: str) -> str:
    """Normalize Vietnamese Unicode to NFC so diacritics never split or corrupt."""
    return unicodedata.normalize("NFC", text)


# ---------- Auth / Identity ----------

class UserPublic(BaseModel):
    id: str
    display_name: str
    recovery_code: str
    role: Literal["owner", "guest"] = "owner"
    last_ip: str = ""
    created_at: str
    updated_at: str


class IpMatchedProfile(BaseModel):
    id: str
    display_name: str
    recovery_code_hint: str
    role: Literal["owner", "guest"] = "owner"
    updated_at: str


class IdentifyResponse(BaseModel):
    authenticated: bool
    user: Optional[UserPublic] = None
    ip: str
    ip_matched_users: List[IpMatchedProfile] = Field(default_factory=list)
    storage_mode: Literal["supabase", "sqlite"]
    ai_configured: bool
    allow_demo_mode: bool
    owner_lock_enabled: bool = False
    gemini_model: str


class RegisterRequest(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=60)
    guest_mode: bool = False
    owner_access_code: str = Field(default="", max_length=120)

    @field_validator("display_name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        cleaned = normalize_vn(v).strip()
        if not cleaned:
            raise ValueError("Tên không được để trống")
        return cleaned


class ResumeByIpRequest(BaseModel):
    user_id: str = Field(..., min_length=1)


class RecoverRequest(BaseModel):
    recovery_code: str = Field(..., min_length=3, max_length=32)


class UpdateProfileRequest(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=60)

    @field_validator("display_name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        cleaned = normalize_vn(v).strip()
        if not cleaned:
            raise ValueError("Tên không được để trống")
        return cleaned


# ---------- Folders ----------

class FolderCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    color: str = Field(default="#7C3AED", max_length=20)

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        cleaned = normalize_vn(v).strip()
        if not cleaned:
            raise ValueError("Tên thư mục không được để trống")
        return cleaned


class FolderUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    color: Optional[str] = Field(default=None, max_length=20)
    is_shared: Optional[bool] = None
    share_password: Optional[str] = Field(default=None, max_length=64)

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = normalize_vn(v).strip()
        if not cleaned:
            raise ValueError("Tên thư mục không được để trống")
        return cleaned


class FolderOut(BaseModel):
    id: str
    user_id: str
    name: str
    color: str
    quiz_count: int = 0
    reference_count: int = 0
    is_shared: bool = False
    share_code: Optional[str] = None
    has_password: bool = False
    created_at: str
    updated_at: str


class FolderAddQuizzesRequest(BaseModel):
    quiz_ids: List[str] = Field(..., min_length=1, max_length=100)
    mode: Literal["move", "copy"] = "move"


class FolderAddQuizzesResponse(BaseModel):
    folder_id: str
    folder_name: str
    mode: Literal["move", "copy"]
    added_count: int
    folder_quiz_count: int


class FolderReferenceOut(BaseModel):
    id: str
    folder_id: str
    document_title: str
    source_files: List[str] = Field(default_factory=list)
    summary: str = ""
    char_count: int = 0
    created_at: str


class UnlockFolderRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=64)


class RecentScoreItem(BaseModel):
    attempt_id: str
    mode: str = "exam"
    score_correct: int
    score_total: int
    score_percent: float
    submitted_at: str


class SharedFolderQuizItem(BaseModel):
    id: str
    title: str
    description: str = ""
    duration_minutes: int
    question_count: int
    source_files: List[str] = Field(default_factory=list)
    is_free_preview: bool = False
    best_score_percent: Optional[float] = None
    latest_score_percent: Optional[float] = None
    latest_score_correct: Optional[int] = None
    latest_score_total: Optional[int] = None
    attempt_count: int = 0
    has_active_attempt: bool = False
    recent_scores: List[RecentScoreItem] = Field(default_factory=list)
    created_at: str


class SharedFolderOut(BaseModel):
    locked: bool
    has_password: bool
    folder_id: Optional[str] = None
    folder_name: str
    folder_color: str = "#7C3AED"
    owner_name: Optional[str] = None
    share_code: str
    quiz_count: int = 0
    access_token: Optional[str] = None
    quizzes: List[SharedFolderQuizItem] = Field(default_factory=list)
    free_quizzes: List[SharedFolderQuizItem] = Field(default_factory=list)
    locked_preview: List[SharedFolderQuizItem] = Field(default_factory=list)


class PublicFreeQuizItem(BaseModel):
    id: str
    title: str
    description: str = ""
    duration_minutes: int
    question_count: int
    folder_id: str
    folder_name: str = ""
    folder_color: str = "#7C3AED"
    owner_name: Optional[str] = None
    share_code: Optional[str] = None
    best_score_percent: Optional[float] = None
    latest_score_percent: Optional[float] = None
    latest_score_correct: Optional[int] = None
    latest_score_total: Optional[int] = None
    attempt_count: int = 0
    has_active_attempt: bool = False
    recent_scores: List[RecentScoreItem] = Field(default_factory=list)
    created_at: str


class PublicProtectedFolderItem(BaseModel):
    folder_id: str
    folder_name: str
    folder_color: str = "#7C3AED"
    owner_name: Optional[str] = None
    share_code: str
    has_password: bool = True
    total_quiz_count: int = 0
    free_quiz_count: int = 0
    locked_quiz_count: int = 0


class PublicCatalogOut(BaseModel):
    free_quizzes: List[PublicFreeQuizItem] = Field(default_factory=list)
    protected_folders: List[PublicProtectedFolderItem] = Field(default_factory=list)


# ---------- Blueprint & Quiz ----------

class BlueprintTopic(BaseModel):
    id: str
    title: str
    description: str = ""
    key_concepts: List[str] = Field(default_factory=list)
    question_count: int = Field(default=3, ge=0, le=500)
    available_count: Optional[int] = None
    enabled: bool = True


class BlueprintOut(BaseModel):
    id: str
    user_id: str
    folder_id: Optional[str] = None
    source_files: List[str] = Field(default_factory=list)
    document_title: str
    summary: str = ""
    extracted_content: str = ""
    reading_quality_note: str = ""
    topics: List[BlueprintTopic] = Field(default_factory=list)
    suggested_duration_minutes: int = 15
    source_mode: Literal["mcq_bank", "ai", "demo"] = "ai"
    question_bank_count: int = 0
    matched_answers_count: int = 0
    is_demo: bool = False
    created_at: str


class SaveAiKeyRequest(BaseModel):
    api_key: str = Field(..., min_length=10, max_length=256)
    model: Optional[str] = Field(default=None, max_length=80)


class DifficultyMix(BaseModel):
    easy: int = Field(default=30, ge=0, le=100)
    medium: int = Field(default=50, ge=0, le=100)
    hard: int = Field(default=20, ge=0, le=100)


class BlueprintChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=2500)


class BlueprintChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    history: List[BlueprintChatMessage] = Field(default_factory=list, max_length=20)
    title: str = Field(default="", max_length=160)
    duration_minutes: int = Field(default=15, ge=1, le=240)
    num_sets: int = Field(default=1, ge=1, le=30)
    batch_mode: Literal["mixed", "per_topic"] = "mixed"
    topics: List[BlueprintTopic] = Field(default_factory=list)
    difficulty_mix: DifficultyMix = Field(default_factory=DifficultyMix)
    custom_instructions: str = Field(default="", max_length=2500)

    @field_validator("message")
    @classmethod
    def clean_message(cls, v: str) -> str:
        cleaned = normalize_vn(v).strip()
        if not cleaned:
            raise ValueError("Nội dung tin nhắn không được để trống")
        return cleaned


class BlueprintChatResponse(BaseModel):
    reply: str
    changes_summary: List[str] = Field(default_factory=list)
    updated_title: Optional[str] = None
    updated_duration_minutes: Optional[int] = None
    updated_num_sets: Optional[int] = None
    updated_batch_mode: Optional[Literal["mixed", "per_topic"]] = None
    updated_difficulty_mix: Optional[DifficultyMix] = None
    updated_topics: Optional[List[BlueprintTopic]] = None
    updated_custom_instructions: str = ""
    used_ai: bool = True


class GenerateQuizRequest(BaseModel):
    blueprint_id: str
    folder_id: str
    title: str = Field(..., min_length=1, max_length=160)
    duration_minutes: int = Field(default=15, ge=1, le=240)
    topics: List[BlueprintTopic] = Field(..., min_length=1)
    difficulty_mix: DifficultyMix = Field(default_factory=DifficultyMix)
    custom_instructions: str = Field(default="", max_length=2500)
    num_sets: int = Field(default=1, ge=1, le=30)
    batch_mode: Literal["mixed", "per_topic"] = "mixed"
    create_new_folder_name: Optional[str] = Field(default=None, max_length=80)
    use_demo: bool = False

    @field_validator("title")
    @classmethod
    def clean_title(cls, v: str) -> str:
        cleaned = normalize_vn(v).strip()
        if not cleaned:
            raise ValueError("Tiêu đề bài thi không được để trống")
        return cleaned

    @field_validator("create_new_folder_name")
    @classmethod
    def clean_new_folder(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = normalize_vn(v).strip()
        return cleaned or None


class BatchGenerateResponse(BaseModel):
    folder_id: str
    folder_name: str
    total_sets: int
    unique_questions_used: int
    note: str = ""
    quizzes: List[QuizDetail] = Field(default_factory=list)


class QuizQuestion(BaseModel):
    id: str
    topic_id: str
    topic_title: str
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    question: str
    options: List[str] = Field(..., min_length=2, max_length=6)
    correct_index: int = Field(..., ge=0, le=5)
    explanation: str = ""
    source_excerpt: str = ""


class ExplainQuestionRequest(BaseModel):
    force: bool = False


class ExplainQuestionResponse(BaseModel):
    quiz_id: str
    question_id: str
    explanation: str
    source_excerpt: str = ""
    used_reference_titles: List[str] = Field(default_factory=list)
    cached: bool = False


class ExplainQuizRequest(BaseModel):
    only_missing: bool = True


class ExplainQuizResponse(BaseModel):
    quiz_id: str
    explained_count: int
    skipped_count: int
    total_questions: int
    used_reference_titles: List[str] = Field(default_factory=list)
    questions: List[QuizQuestion] = Field(default_factory=list)


class QuizSummary(BaseModel):
    id: str
    user_id: str
    folder_id: str
    title: str
    description: str = ""
    source_files: List[str] = Field(default_factory=list)
    duration_minutes: int
    question_count: int
    is_shared: bool = False
    share_code: Optional[str] = None
    best_score_percent: Optional[float] = None
    latest_score_percent: Optional[float] = None
    latest_score_correct: Optional[int] = None
    latest_score_total: Optional[int] = None
    attempt_count: int = 0
    has_active_attempt: bool = False
    recent_scores: List[RecentScoreItem] = Field(default_factory=list)
    created_at: str
    updated_at: str


class QuizDetail(BaseModel):
    id: str
    user_id: str
    folder_id: str
    title: str
    description: str = ""
    source_files: List[str] = Field(default_factory=list)
    duration_minutes: int
    blueprint: Dict[str, Any] = Field(default_factory=dict)
    questions: List[QuizQuestion] = Field(default_factory=list)
    is_shared: bool = False
    share_code: Optional[str] = None
    owner_name: Optional[str] = None
    created_at: str
    updated_at: str


class QuizUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=160)
    folder_id: Optional[str] = None
    duration_minutes: Optional[int] = Field(default=None, ge=1, le=240)
    is_shared: Optional[bool] = None


# ---------- Exam Attempts (Auto-saved in Cloud) ----------

class StartAttemptRequest(BaseModel):
    mode: Literal["exam", "practice"] = "exam"
    shuffle_questions: bool = False
    shuffle_options: bool = False
    only_question_ids: Optional[List[str]] = None
    custom_duration_minutes: Optional[int] = Field(default=None, ge=1, le=240)
    force_new: bool = False


class SaveProgressRequest(BaseModel):
    answers: Dict[str, int] = Field(default_factory=dict)
    flagged: List[str] = Field(default_factory=list)


class AttemptOut(BaseModel):
    id: str
    quiz_id: str
    user_id: str
    user_name: str
    mode: Literal["exam", "practice", "mistake_review"] = "exam"
    status: Literal["in_progress", "submitted"]
    question_order: List[str]
    option_orders: Dict[str, List[int]]
    answers: Dict[str, int]
    flagged: List[str]
    duration_seconds: int
    started_at: str
    submitted_at: Optional[str] = None
    remaining_seconds: int = 0
    score_correct: int = 0
    score_total: int = 0
    score_percent: float = 0.0
    updated_at: str


class TopicScoreBreakdown(BaseModel):
    topic_id: str
    topic_title: str
    correct: int
    total: int
    percent: float


class AttemptResultOut(BaseModel):
    attempt: AttemptOut
    quiz: QuizDetail
    topic_breakdown: List[TopicScoreBreakdown]


# ---------- Mistakes Bank (Tổng hợp & Làm lại câu sai) ----------

class MistakeQuestionItem(BaseModel):
    uid: str  # unique key "{quiz_id}::{question_id}"
    quiz_id: str
    quiz_title: str
    folder_id: str
    question_id: str
    topic_id: str
    topic_title: str
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    question: str
    options: List[str]
    correct_index: int
    explanation: str = ""
    source_excerpt: str = ""
    wrong_count: int = 1
    still_wrong: bool = True
    last_chosen_index: Optional[int] = None
    last_wrong_at: str = ""


class MistakeQuizGroup(BaseModel):
    quiz_id: str
    quiz_title: str
    still_wrong_count: int
    total_wrong_count: int


class MistakesSummaryOut(BaseModel):
    scope_label: str = "Tất cả các bộ đề"
    total_still_wrong: int = 0
    total_all_wrong: int = 0
    mastered_count: int = 0
    quiz_count_with_mistakes: int = 0
    by_quiz: List[MistakeQuizGroup] = Field(default_factory=list)
    items: List[MistakeQuestionItem] = Field(default_factory=list)


class MistakeReviewAnswer(BaseModel):
    quiz_id: str
    question_id: str
    chosen_index: Optional[int] = None


class MistakeReviewSubmitRequest(BaseModel):
    answers: List[MistakeReviewAnswer] = Field(..., min_length=1, max_length=500)


class MistakeReviewSubmitResponse(BaseModel):
    score_correct: int
    score_total: int
    score_percent: float
    mastered_now: int
    still_wrong_now: int
