import { api, getStoredToken, setFolderAccessToken, setStoredToken } from "./api.js?v=15";
import { icon } from "./icons.js?v=15";
import { escapeHtml, renderRichText } from "./markdown.js?v=15";

const FOLDER_COLORS = [
  "#7C3AED",
  "#2563EB",
  "#059669",
  "#D97706",
  "#DC2626",
  "#DB2777",
  "#0891B2",
  "#4F46E5",
];

const TOPIC_PALETTE = [
  "#7C3AED",
  "#059669",
  "#2563EB",
  "#D97706",
  "#DB2777",
  "#0891B2",
  "#4F46E5",
  "#EA580C",
];

const DIFF_LABELS = {
  easy: { text: "Nhận biết", cls: "badge-success" },
  medium: { text: "Thông hiểu", cls: "badge-info" },
  hard: { text: "Vận dụng", cls: "badge-warning" },
};

const LETTERS = ["A", "B", "C", "D", "E", "F"];

const state = {
  theme: "light",
  identify: null,
  user: null,
  folders: [],
  quizzes: [],
  selectedFolderId: "", // "" means all folders
  searchQuery: "",
  sidebarOpen: false,

  // Active route/view: "dashboard" | "create" | "blueprint" | "quiz" | "exam" | "result" | "shared-folder"
  view: "dashboard",

  // Shared link & Free Access showcase flow
  sharedCode: null,
  sharedQuizPreview: null,
  sharedFolderCode: null,
  sharedFolderPreview: null,
  sharedFolderData: null,
  publicCatalog: null,
  lastWorkspaceFetchAt: 0,
  syncDebounceTimer: null,
  syncPending: false,

  // Onboarding UI state
  onboardingTab: "new", // "new" | "recover"

  // Step 1: Upload
  uploadFiles: [],
  uploadFolderId: "",
  appendToExistingFolderId: "",
  isAnalyzing: false,

  // Step 2: Blueprint Editor
  blueprint: null,
  bpForm: {
    title: "",
    folderId: "",
    durationMinutes: 15,
    numSets: 1,
    batchMode: "mixed", // "mixed" | "per_topic"
    createNewFolder: false,
    newFolderName: "",
    topics: [],
    difficultyMix: { easy: 30, medium: 50, hard: 20 },
    customInstructions: "",
    showExtractedPreview: false,
    chatMessages: [],
    chatDraft: "",
    chatSending: false,
  },
  isGenerating: false,

  // Quiz Detail Launchpad
  activeQuiz: null,
  activeQuizAttempts: [],
  launchOpts: {
    mode: "exam", // "exam" | "practice"
    shuffleQuestions: false,
    shuffleOptions: false,
    customDuration: 15,
  },

  // Exam Player
  examQuiz: null,
  examAttempt: null,
  examIndex: 0,
  examRemaining: 0,
  examTimerId: null,
  examSyncState: "saved", // "saved" | "saving" | "error"
  examSubmitting: false,

  // Result Review
  resultData: null,
  reviewFilter: "all", // "all" | "wrong" | "correct" | "flagged"

  // AI Explanation progress state (Owner-only)
  explainingQuestionIds: {},
  isBatchExplaining: false,

  // Mistakes Bank (Tổng hợp & Làm lại câu sai)
  mistakesData: null,
  mistakesScope: {}, // { folderId, shareCode, quizId }
  mistakesFilter: "still_wrong", // "still_wrong" | "all" | "mastered"
  mistakesQuizFilter: "",
  mistakesShuffle: true,
  mistakesLoading: false,
};

const appEl = document.getElementById("app");
const modalDialog = document.getElementById("modal-dialog");
const modalContent = document.getElementById("modal-content");
const toastContainer = document.getElementById("toast-container");

// ============================================================================
// Theme, Toast & Native Dialog Helpers
// ============================================================================

function initTheme() {
  const saved = localStorage.getItem("quizcloud_theme");
  if (saved === "dark" || saved === "light") {
    state.theme = saved;
  } else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
    state.theme = "dark";
  }
  document.documentElement.setAttribute("data-theme", state.theme);
}

function toggleTheme() {
  state.theme = state.theme === "dark" ? "light" : "dark";
  localStorage.setItem("quizcloud_theme", state.theme);
  document.documentElement.setAttribute("data-theme", state.theme);
  render();
}

function showToast(message, type = "info") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.innerHTML = `${icon(type === "error" ? "alert" : type === "success" ? "checkCircle" : "info", 17)}<span>${escapeHtml(message)}</span>`;
  toastContainer.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 220ms ease";
    setTimeout(() => el.remove(), 240);
  }, 3400);
}

function openModal(html, onBind) {
  modalContent.innerHTML = html;
  if (!modalDialog.open) {
    modalDialog.showModal();
  }
  if (onBind) onBind(modalContent);
}

function closeModal() {
  if (modalDialog.open) modalDialog.close();
}

modalDialog.addEventListener("click", (e) => {
  if (e.target === modalDialog) closeModal();
});

async function copyText(text, label = "Đã sao chép!") {
  try {
    await navigator.clipboard.writeText(text);
    showToast(label, "success");
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    showToast(label, "success");
  }
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatTimer(totalSec) {
  const s = Math.max(0, Math.floor(totalSec));
  const hrs = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return hrs > 0 ? `${pad(hrs)}:${pad(mins)}:${pad(secs)}` : `${pad(mins)}:${pad(secs)}`;
}

function formatShortDate(iso) {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    return d.toLocaleDateString("vi-VN", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" });
  } catch {
    return "";
  }
}

function formatCompactDate(iso) {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    return d.toLocaleDateString("vi-VN", { day: "2-digit", month: "2-digit" });
  } catch {
    return "";
  }
}

function renderQuizScoreHistoryStrip(q) {
  const recents = Array.isArray(q.recent_scores) ? q.recent_scores : [];
  if (recents.length === 0) return "";
  const latest = recents[0];
  const latestCls = latest.score_percent >= 80 ? "high" : latest.score_percent >= 50 ? "mid" : "low";
  const latestColor =
    latestCls === "high" ? "var(--success)" : latestCls === "mid" ? "var(--warning)" : "var(--danger)";

  return `
    <div class="score-history-strip">
      <div class="score-history-top">
        <span>
          Gần nhất: <strong class="mono" style="color:${latestColor};">${latest.score_correct}/${latest.score_total} (${latest.score_percent}%)</strong>
        </span>
        <span class="text-xs muted">
          ${q.attempt_count > 1 && q.best_score_percent !== null ? `Cao nhất: <strong class="mono">${q.best_score_percent}%</strong> · ${q.attempt_count} lần` : `${q.attempt_count || recents.length} lần làm`}
        </span>
      </div>
      <div class="score-history-pills" title="Bấm vào từng điểm để xem lại chi tiết bài làm">
        ${recents
          .map((r, idx) => {
            const cls = r.score_percent >= 80 ? "high" : r.score_percent >= 50 ? "mid" : "low";
            const dt = formatCompactDate(r.submitted_at);
            const fullDt = formatShortDate(r.submitted_at);
            const modeLabel = r.mode === "practice" ? "Ôn luyện" : "Thi thử";
            return `
              <button
                type="button"
                class="score-pill ${cls}"
                data-action="view-result"
                data-aid="${escapeHtml(r.attempt_id)}"
                title="${idx === 0 ? "Lần gần nhất · " : ""}${modeLabel}: ${r.score_correct}/${r.score_total} (${r.score_percent}%) · ${escapeHtml(fullDt)} — bấm để xem lại"
              >
                ${r.score_percent}%${dt ? `<span style="opacity:0.75;font-weight:500;">·${dt}</span>` : ""}
              </button>
            `;
          })
          .join("")}
      </div>
    </div>
  `;
}

function getInitials(name) {
  const parts = String(name || "U").trim().split(/\s+/);
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

// ============================================================================
// Routing & State Restoration (F5 Refresh-Proof!)
// ============================================================================

function clearExamTimer() {
  if (state.examTimerId) {
    clearInterval(state.examTimerId);
    state.examTimerId = null;
  }
}

let _historyNavDepth = 0;
let _navSeq = 0;

function setHash(hash, { replace = false } = {}) {
  const normalized = hash || "";
  if (window.location.hash === normalized) return;
  const targetUrl = `${window.location.pathname}${window.location.search}${normalized}`;
  if (replace || _historyNavDepth > 0) {
    window.history.replaceState({ hash: normalized }, "", targetUrl);
  } else {
    window.history.pushState({ hash: normalized }, "", targetUrl);
  }
}

function buildMistakesHash(scope = {}) {
  const params = new URLSearchParams();
  if (scope && scope.folderId) params.set("folder", scope.folderId);
  if (scope && scope.shareCode) params.set("share", scope.shareCode);
  if (scope && scope.quizId) params.set("quiz", scope.quizId);
  const qs = params.toString();
  return qs ? `#/mistakes?${qs}` : "#/mistakes";
}

function parseMistakesScope(queryStr = "") {
  const params = new URLSearchParams(queryStr);
  const scope = {};
  if (params.get("folder")) scope.folderId = params.get("folder");
  if (params.get("share")) scope.shareCode = params.get("share");
  if (params.get("quiz")) scope.quizId = params.get("quiz");
  return scope;
}

function isGuest() {
  return Boolean(state.user && state.user.role === "guest");
}

function isGenericExplanation(explanation) {
  const text = String(explanation || "").trim();
  if (text.length < 35) return true;
  const low = text.toLowerCase();
  if (low.startsWith("đáp án chính xác theo bảng đáp án của tài liệu")) return true;
  if (low.startsWith("tài liệu gốc chưa đính kèm bảng đáp án")) return true;
  if (low.includes("[chế độ dùng thử]") || low.includes("hãy thêm gemini_api_key")) return true;
  return false;
}

function applyQuestionExplanationLocally(quizId, questionId, explanation, sourceExcerpt) {
  const patchQuiz = (qz) => {
    if (!qz || qz.id !== quizId || !Array.isArray(qz.questions)) return;
    const item = qz.questions.find((x) => x.id === questionId);
    if (item) {
      item.explanation = explanation;
      if (sourceExcerpt) item.source_excerpt = sourceExcerpt;
    }
  };
  patchQuiz(state.activeQuiz);
  patchQuiz(state.examQuiz);
  if (state.resultData && state.resultData.quiz) {
    patchQuiz(state.resultData.quiz);
  }
}

async function refreshWorkspaceData() {
  if (isGuest()) {
    state.folders = [];
    state.quizzes = [];
    return;
  }
  const { folders, quizzes } = await api.getWorkspace();
  state.folders = folders;
  state.quizzes = quizzes;
  state.lastWorkspaceFetchAt = Date.now();
  if (!state.uploadFolderId && folders.length > 0) {
    state.uploadFolderId = folders[0].id;
  }
  if (state.selectedFolderId && !folders.some((f) => f.id === state.selectedFolderId)) {
    state.selectedFolderId = "";
  }
}

async function refreshPublicCatalog() {
  try {
    state.publicCatalog = await api.getPublicCatalog();
  } catch {
    if (!state.publicCatalog) {
      state.publicCatalog = { free_quizzes: [], protected_folders: [] };
    }
  }
  return state.publicCatalog;
}

async function restoreFromRoute({ fromHistory = false, replace = false } = {}) {
  clearExamTimer();
  const seq = ++_navSeq;
  const useHistoryGuard = fromHistory || replace;
  if (useHistoryGuard) _historyNavDepth += 1;

  try {
    // If user arrived via /f/{share_code}
    if (state.sharedFolderCode && !window.location.hash) {
      await openSharedFolderView(state.sharedFolderCode);
      return;
    }

    // If user arrived via /s/{share_code}
    if (state.sharedCode && !window.location.hash) {
      try {
        const quiz = await api.getSharedQuiz(state.sharedCode);
        if (seq !== _navSeq) return;
        await openQuizDetail(quiz.id, quiz);
        return;
      } catch (err) {
        if (seq !== _navSeq) return;
        showToast(err.message, "error");
      }
    }

    const rawHash = window.location.hash || "#/dashboard";
    const hashBody = rawHash.replace(/^#\/?/, "");
    const qMarkIdx = hashBody.indexOf("?");
    const pathPart = qMarkIdx >= 0 ? hashBody.slice(0, qMarkIdx) : hashBody;
    const queryPart = qMarkIdx >= 0 ? hashBody.slice(qMarkIdx + 1) : "";
    const [route, param] = pathPart.split("/");

    try {
      if (route === "free") {
        state.sharedFolderCode = null;
        await openFreeAccessPortal();
        return;
      }
      if (route === "mistakes") {
        const scope = queryPart
          ? parseMistakesScope(queryPart)
          : state.sharedFolderCode
            ? { shareCode: state.sharedFolderCode }
            : {};
        await openMistakesView(scope);
        return;
      }
      if (route === "shared-folder" && param) {
        await openSharedFolderView(param);
        return;
      }
      if (route === "quiz" && param) {
        await openQuizDetail(param);
        return;
      }
      if (route === "exam" && param) {
        if (param.startsWith("drill_")) {
          if (state.examAttempt && state.examAttempt.id === param && state.examQuiz) {
            enterExamPlayer(state.examQuiz, state.examAttempt);
            return;
          }
          await openMistakesView(state.mistakesScope || {});
          return;
        }
        await resumeExamById(param);
        return;
      }
      if (route === "result" && param) {
        if (param.startsWith("drill_")) {
          if (state.resultData && state.resultData.attempt && state.resultData.attempt.id === param) {
            state.view = "result";
            render();
            return;
          }
          await openMistakesView(state.mistakesScope || {});
          return;
        }
        await openAttemptResult(param);
        return;
      }
      if (isGuest()) {
        await openFreeAccessPortal();
        return;
      }
      if (route === "create") {
        state.sidebarOpen = false;
        state.view = "create";
        setHash("#/create", { replace: true });
        render();
        return;
      }
      if (route === "blueprint" && param) {
        const bp = await api.getBlueprint(param);
        if (seq !== _navSeq) return;
        loadBlueprintIntoEditor(bp);
        state.view = "blueprint";
        setHash(`#/blueprint/${bp.id}`, { replace: true });
        render();
        return;
      }
      if (route === "folder" && param) {
        state.selectedFolderId = state.folders.some((f) => f.id === param) ? param : "";
      } else {
        state.selectedFolderId = "";
      }
    } catch (err) {
      if (seq !== _navSeq) return;
      showToast(`Không khôi phục được phiên trước: ${err.message}`, "error");
    }

    if (seq !== _navSeq) return;
    if (isGuest()) {
      await openFreeAccessPortal();
      return;
    }

    state.sidebarOpen = false;
    state.view = "dashboard";
    setHash(state.selectedFolderId ? `#/folder/${state.selectedFolderId}` : "#/dashboard", { replace: true });
    render();
  } finally {
    if (useHistoryGuard) _historyNavDepth = Math.max(0, _historyNavDepth - 1);
  }
}

function loadBlueprintIntoEditor(bp) {
  state.blueprint = bp;
  const fallbackFolder =
    (state.appendToExistingFolderId && state.folders.some((f) => f.id === state.appendToExistingFolderId) && state.appendToExistingFolderId) ||
    (bp.folder_id && state.folders.some((f) => f.id === bp.folder_id) && bp.folder_id) ||
    state.uploadFolderId ||
    state.selectedFolderId ||
    (state.folders[0] && state.folders[0].id) ||
    "";
  state.bpForm = {
    title: bp.document_title || "Bài kiểm tra trắc nghiệm",
    folderId: fallbackFolder,
    durationMinutes: bp.suggested_duration_minutes || 15,
    numSets: 1,
    batchMode: "mixed",
    createNewFolder: false,
    newFolderName: `${(bp.document_title || "Bộ đề").slice(0, 48)} — Bộ đề`,
    topics: (bp.topics || []).map((t, idx) => ({
      id: t.id || `topic_${idx + 1}`,
      title: t.title || `Chủ đề ${idx + 1}`,
      description: t.description || "",
      key_concepts: Array.isArray(t.key_concepts) ? [...t.key_concepts] : [],
      question_count: Number(t.question_count ?? 3),
      available_count: t.available_count ?? null,
      enabled: t.enabled !== false,
    })),
    difficultyMix: { easy: 30, medium: 50, hard: 20 },
    customInstructions: "",
    showExtractedPreview: false,
    chatMessages: [],
    chatDraft: "",
    chatSending: false,
  };
}

async function openSharedFolderView(shareCode) {
  clearExamTimer();
  const seq = ++_navSeq;
  try {
    const data = await api.getSharedFolder(shareCode);
    if (seq !== _navSeq) return;
    if (!data.locked && data.access_token) {
      setFolderAccessToken(data.access_token);
    }
    state.sharedFolderCode = shareCode;
    state.sharedFolderData = data;
    state.view = "shared-folder";
    setHash(`#/shared-folder/${shareCode}`);
    render();
  } catch (err) {
    if (seq !== _navSeq) return;
    showToast(err.message, "error");
    state.view = "dashboard";
    setHash("#/dashboard", { replace: true });
    render();
  }
}

async function openQuizDetail(quizId, preloadedQuiz = null) {
  clearExamTimer();
  const seq = ++_navSeq;
  const quiz = preloadedQuiz || (await api.getQuiz(quizId));
  if (seq !== _navSeq) return;
  const attempts = await api.listQuizAttempts(quiz.id);
  if (seq !== _navSeq) return;
  state.activeQuiz = quiz;
  state.activeQuizAttempts = attempts;
  state.launchOpts = {
    mode: "exam",
    shuffleQuestions: false,
    shuffleOptions: false,
    customDuration: quiz.duration_minutes || 15,
  };
  state.view = "quiz";
  setHash(`#/quiz/${quiz.id}`);
  render();
}

async function resumeExamById(attemptId) {
  clearExamTimer();
  const seq = ++_navSeq;
  const attempt = await api.getAttempt(attemptId);
  if (seq !== _navSeq) return;
  if (attempt.status === "submitted") {
    await openAttemptResult(attempt.id, { replace: true });
    return;
  }
  const quiz = await api.getQuiz(attempt.quiz_id);
  if (seq !== _navSeq) return;
  enterExamPlayer(quiz, attempt);
}

function enterExamPlayer(quiz, attempt) {
  clearExamTimer();
  ++_navSeq;
  state.examQuiz = quiz;
  state.examAttempt = attempt;
  state.examIndex = 0;
  state.examRemaining = attempt.remaining_seconds;
  state.examSyncState = "saved";
  state.examSubmitting = false;
  state.view = "exam";
  setHash(`#/exam/${attempt.id}`);
  render();

  if (attempt.mode === "practice") {
    return;
  }

  if (state.examRemaining <= 0) {
    handleSubmitExam(true);
    return;
  }

  state.examTimerId = setInterval(() => {
    state.examRemaining = Math.max(0, state.examRemaining - 1);
    const timerEl = document.getElementById("live-exam-timer");
    if (timerEl) {
      timerEl.textContent = formatTimer(state.examRemaining);
      const pill = timerEl.closest(".timer-pill");
      if (pill) {
        pill.classList.toggle("danger", state.examRemaining <= 60);
        pill.classList.toggle("warning", state.examRemaining > 60 && state.examRemaining <= 180);
      }
    }
    if (state.examRemaining <= 0) {
      clearExamTimer();
      handleSubmitExam(true);
    }
  }, 1000);
}

async function openFreeAccessPortal() {
  clearExamTimer();
  const seq = ++_navSeq;
  await refreshPublicCatalog();
  if (seq !== _navSeq) return;
  const cat = state.publicCatalog || { free_quizzes: [], protected_folders: [] };
  const hasAny = (cat.free_quizzes || []).length > 0 || (cat.protected_folders || []).length > 0;
  state.view = hasAny ? "free-access" : "guest-locked";
  setHash("#/free");
  render();
}

async function openMistakesView(scope = {}) {
  clearExamTimer();
  const seq = ++_navSeq;
  state.sidebarOpen = false;
  state.mistakesScope = scope || {};
  state.mistakesFilter = "still_wrong";
  state.mistakesQuizFilter = "";
  state.mistakesLoading = true;
  state.view = "mistakes";
  setHash(buildMistakesHash(state.mistakesScope));
  render();
  try {
    const data = await api.getMistakes(state.mistakesScope);
    if (seq !== _navSeq) return;
    state.mistakesData = data;
  } catch (err) {
    if (seq !== _navSeq) return;
    showToast(err.message, "error");
    state.mistakesData = {
      scope_label: "Tổng hợp câu sai",
      total_still_wrong: 0,
      total_all_wrong: 0,
      mastered_count: 0,
      quiz_count_with_mistakes: 0,
      by_quiz: [],
      items: [],
    };
  } finally {
    if (seq === _navSeq) {
      state.mistakesLoading = false;
      if (state.view === "mistakes") render();
    }
  }
}

function startMistakeDrill(items, mode = "practice") {
  if (!items || items.length === 0) {
    showToast("Không có câu sai nào để làm lại trong bộ lọc hiện tại.", "info");
    return;
  }
  const shuffle = Boolean(state.mistakesShuffle);
  const questions = items.map((it) => ({
    id: it.uid,
    _quiz_id: it.quiz_id,
    _question_id: it.question_id,
    _quiz_title: it.quiz_title,
    topic_id: it.topic_id || "topic_1",
    topic_title: `${it.quiz_title} · ${it.topic_title}`,
    difficulty: it.difficulty || "medium",
    question: it.question,
    options: [...(it.options || [])],
    correct_index: Number(it.correct_index),
    explanation: it.explanation || "",
    source_excerpt: it.source_excerpt || "",
  }));

  const qOrder = questions.map((q) => q.id);
  if (shuffle) {
    for (let i = qOrder.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [qOrder[i], qOrder[j]] = [qOrder[j], qOrder[i]];
    }
  }
  const optionOrders = {};
  for (const q of questions) {
    const idxs = q.options.map((_, i) => i);
    if (shuffle) {
      for (let i = idxs.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [idxs[i], idxs[j]] = [idxs[j], idxs[i]];
      }
    }
    optionOrders[q.id] = idxs;
  }

  const durationSec = mode === "practice" ? 0 : Math.max(120, Math.min(7200, questions.length * 45));
  const drillQuiz = {
    id: "mistake-drill",
    user_id: state.user ? state.user.id : "",
    is_mistake_drill: true,
    title: `Ôn tập ${questions.length} câu sai${state.mistakesData && state.mistakesData.scope_label ? ` — ${state.mistakesData.scope_label}` : ""}`,
    duration_minutes: Math.max(2, Math.round(durationSec / 60)),
    questions,
  };
  const drillAttempt = {
    id: `drill_${Date.now()}`,
    quiz_id: "mistake-drill",
    is_mistake_drill: true,
    mode,
    status: "in_progress",
    question_order: qOrder,
    option_orders: optionOrders,
    answers: {},
    flagged: [],
    duration_seconds: durationSec,
    remaining_seconds: mode === "practice" ? 999999 : durationSec,
  };
  enterExamPlayer(drillQuiz, drillAttempt);
}

async function openAttemptResult(attemptId, { replace = false } = {}) {
  clearExamTimer();
  const seq = ++_navSeq;
  const data = await api.getAttemptResult(attemptId);
  if (seq !== _navSeq) return;
  state.resultData = data;
  state.reviewFilter = "all";
  state.view = "result";
  setHash(`#/result/${attemptId}`, { replace });
  render();
}

// ============================================================================
// Boot Sequence
// ============================================================================

async function boot() {
  initTheme();

  // Detect /s/{share_code} or /f/{share_code}
  const match = window.location.pathname.match(/^\/s\/([a-zA-Z0-9_-]+)/);
  if (match) {
    state.sharedCode = match[1];
    try {
      state.sharedQuizPreview = await api.getSharedQuiz(state.sharedCode);
    } catch {
      state.sharedQuizPreview = null;
    }
  }
  const folderMatch = window.location.pathname.match(/^\/f\/([a-zA-Z0-9_-]+)/);
  if (folderMatch) {
    state.sharedFolderCode = folderMatch[1];
    try {
      state.sharedFolderPreview = await api.getSharedFolder(state.sharedFolderCode);
    } catch {
      state.sharedFolderPreview = null;
    }
  }

  try {
    const [info] = await Promise.all([api.identify(), refreshPublicCatalog()]);
    state.identify = info;
    if (info.authenticated && info.user) {
      state.user = info.user;
      await refreshWorkspaceData();
      await restoreFromRoute({ replace: true });
    } else {
      const cat = state.publicCatalog || { free_quizzes: [], protected_folders: [] };
      const hasPublic = (cat.free_quizzes || []).length > 0 || (cat.protected_folders || []).length > 0;
      const isShareVisit = Boolean(state.sharedCode || state.sharedFolderCode);
      if (!isShareVisit && hasPublic && info.owner_lock_enabled) {
        state.onboardingTab = "free";
      }
      render();
    }
  } catch (err) {
    appEl.innerHTML = `
      <div class="onboarding-shell">
        <div class="onboarding-card">
          <h2>Không thể kết nối máy chủ</h2>
          <p class="muted">${escapeHtml(err.message)}</p>
          <button class="btn btn-primary" onclick="location.reload()">Thử lại</button>
        </div>
      </div>
    `;
  }
}

// ============================================================================
// Render Dispatcher
// ============================================================================

function render() {
  if (!state.user) {
    renderOnboarding();
    return;
  }

  if (isGuest()) {
    let guestMain = "";
    if (state.view === "free-access") guestMain = renderFreeAccessView();
    else if (state.view === "mistakes") guestMain = renderMistakesView();
    else if (state.view === "shared-folder") guestMain = renderSharedFolderView();
    else if (state.view === "quiz") guestMain = renderQuizLaunchpad();
    else if (state.view === "exam") guestMain = renderExamPlayer();
    else if (state.view === "result") guestMain = renderResultView();
    else guestMain = renderGuestLockedView();

    const cat = state.publicCatalog || { free_quizzes: [], protected_folders: [] };
    const hasPublicCatalog = (cat.free_quizzes || []).length > 0 || (cat.protected_folders || []).length > 0;

    appEl.innerHTML = `
      <div class="main-panel">
        <header class="topbar">
          <div class="topbar-left">
            <button type="button" class="sidebar-brand" style="background:none;border:0;padding:0;cursor:pointer;" data-action="go-free-access">
              <span class="sidebar-brand-mark">${icon("sparkles", 18)}</span>
              <span>QuizCloud<span class="hide-xs"> AI</span></span>
            </button>
            <span class="badge badge-info hide-xs">${icon("bookOpen", 13)} Chế độ Làm bài</span>
            ${
              hasPublicCatalog && state.view !== "free-access"
                ? `<button type="button" class="btn btn-ghost btn-sm" data-action="go-free-access">${icon("sparkles", 14)} <span class="hide-xs">Thư viện </span>Miễn phí</button>`
                : ""
            }
            ${
              state.view !== "mistakes"
                ? `<button type="button" class="btn btn-ghost btn-sm" data-action="open-mistakes" data-scope-share="${escapeHtml(state.sharedFolderCode || "")}">${icon("xCircle", 14)} Câu sai</button>`
                : ""
            }
          </div>
          <div class="topbar-right">
            <span class="badge badge-neutral hide-xs">${icon("user", 13)} ${escapeHtml(state.user.display_name)}</span>
            <button class="btn btn-ghost btn-icon" data-action="toggle-theme" title="Chuyển chế độ Sáng / Tối" aria-label="Chuyển chế độ Sáng Tối">
              ${icon(state.theme === "dark" ? "sun" : "moon", 18)}
            </button>
            <button class="btn btn-ghost btn-sm" data-action="switch-profile" title="Đổi tên hoặc đăng xuất">
              ${icon("logout", 15)} <span class="hide-xs">Đổi tài khoản</span>
            </button>
          </div>
        </header>
        <main class="content-wrap">
          ${guestMain}
        </main>
      </div>
    `;
    bindWorkspaceEvents();
    return;
  }

  const sidebarHtml = renderSidebar();
  const topbarHtml = renderTopbar();
  let mainHtml = "";

  if (state.view === "dashboard") mainHtml = renderDashboard();
  else if (state.view === "mistakes") mainHtml = renderMistakesView();
  else if (state.view === "create") mainHtml = renderCreateStep1();
  else if (state.view === "blueprint") mainHtml = renderBlueprintEditor();
  else if (state.view === "quiz") mainHtml = renderQuizLaunchpad();
  else if (state.view === "exam") mainHtml = renderExamPlayer();
  else if (state.view === "result") mainHtml = renderResultView();
  else if (state.view === "shared-folder") mainHtml = renderSharedFolderView();

  appEl.innerHTML = `
    <div class="workspace-shell">
      <div class="sidebar-backdrop ${state.sidebarOpen ? "open" : ""}" data-action="close-sidebar"></div>
      ${sidebarHtml}
      <div class="main-panel">
        ${topbarHtml}
        <main class="content-wrap">
          ${mainHtml}
        </main>
      </div>
    </div>
  `;

  bindWorkspaceEvents();
}

function renderFreeAccessView() {
  const cat = state.publicCatalog || { free_quizzes: [], protected_folders: [] };
  const freeQuizzes = cat.free_quizzes || [];
  const protectedFolders = cat.protected_folders || [];

  return `
    <div class="col" style="gap:28px;">
      <div class="page-header">
        <div>
          <div class="row" style="margin-bottom:6px;flex-wrap:wrap;">
            <span class="badge badge-success">${icon("sparkles", 13)} Free Access</span>
            <span class="badge badge-neutral">${freeQuizzes.length} đề miễn phí · ${protectedFolders.length} thư mục chia sẻ</span>
          </div>
          <h1 class="page-title">Thư viện Luyện thi &amp; Dùng thử Miễn phí</h1>
          <p class="page-subtitle">
            Làm thử miễn phí các đề mẫu ở mục trên mà không cần mật khẩu, hoặc mở khóa trọn bộ đề đầy đủ bằng mật khẩu ở mục bên dưới.
          </p>
        </div>
      </div>

      <!-- SECTION 1: FREE ACCESS -->
      <section class="section-block">
        <div class="section-heading-row">
          <div class="row" style="gap:10px;">
            <h2 style="margin:0;font-size:1.15rem;">Mục Dùng thử Miễn phí (Free Access)</h2>
            <span class="badge badge-success">${freeQuizzes.length} bộ đề mở sẵn</span>
          </div>
          <span class="text-xs muted">Vào làm thử ngay — không cần mật khẩu</span>
        </div>

        ${
          freeQuizzes.length === 0
            ? `<div class="card card-padded muted text-sm">Hiện chưa có bộ đề nào trong mục miễn phí. Bạn có thể mở khóa bộ đề bằng mật khẩu ở bên dưới.</div>`
            : `
            <div class="quiz-grid">
              ${freeQuizzes
                .map(
                  (q) => `
                <article class="quiz-card">
                  <div class="quiz-card-top">
                    <h3 class="quiz-card-title">${escapeHtml(q.title)}</h3>
                    <span class="badge badge-success">Miễn phí</span>
                  </div>
                  ${q.description ? `<p class="quiz-card-desc">${escapeHtml(q.description)}</p>` : ""}
                  <div class="quiz-meta-row">
                    ${
                      q.folder_name
                        ? `<span class="badge badge-neutral"><span class="folder-dot" style="background:${escapeHtml(q.folder_color)};width:8px;height:8px;"></span>${escapeHtml(q.folder_name)}</span>`
                        : ""
                    }
                    <span class="badge badge-primary">${q.question_count} câu</span>
                    <span class="badge badge-neutral">${icon("clock", 12)} ${q.duration_minutes} phút</span>
                    ${q.has_active_attempt ? `<span class="badge badge-warning">Đang làm dở</span>` : ""}
                  </div>
                  ${renderQuizScoreHistoryStrip(q)}
                  <div class="quiz-card-footer">
                    <button class="btn btn-primary btn-sm" data-action="open-quiz" data-id="${escapeHtml(q.id)}">
                      ${icon("play", 15)} ${q.has_active_attempt ? "Tiếp tục làm" : "Làm thử miễn phí"}
                    </button>
                  </div>
                </article>
              `
                )
                .join("")}
            </div>
          `
        }
      </section>

      <!-- SECTION 2: PASSWORD-PROTECTED FOLDERS -->
      ${
        protectedFolders.length > 0
          ? `
          <section class="section-block" style="border-top:1px solid var(--border);padding-top:24px;">
            <div class="section-heading-row">
              <div class="row" style="gap:10px;">
                <h2 style="margin:0;font-size:1.15rem;">${icon("lock", 18)} Bộ đề đầy đủ (Cần mật khẩu)</h2>
                <span class="badge badge-warning">${protectedFolders.length} thư mục</span>
              </div>
              <span class="text-xs muted">Nhập mật khẩu để mở khóa toàn bộ các đề luyện tập</span>
            </div>

            <div class="quiz-grid">
              ${protectedFolders
                .map(
                  (f) => `
                <article class="quiz-card locked-preview-card">
                  <div class="quiz-card-top">
                    <h3 class="quiz-card-title row" style="gap:8px;">
                      <span class="folder-dot" style="background:${escapeHtml(f.folder_color)};"></span>
                      ${escapeHtml(f.folder_name)}
                    </h3>
                    <span class="badge ${f.has_password ? "badge-warning" : "badge-info"}">
                      ${icon(f.has_password ? "lock" : "unlock", 12)} ${f.has_password ? "Cần mật khẩu" : "Mở công khai"}
                    </span>
                  </div>
                  <div class="quiz-meta-row">
                    <span class="badge badge-primary">Tổng ${f.total_quiz_count} bộ đề</span>
                    ${f.free_quiz_count > 0 ? `<span class="badge badge-success">${f.free_quiz_count} đề dùng thử</span>` : ""}
                    ${f.locked_quiz_count > 0 ? `<span class="badge badge-neutral">${f.locked_quiz_count} đề khóa MK</span>` : ""}
                    ${f.owner_name ? `<span class="badge badge-neutral">${icon("user", 12)} ${escapeHtml(f.owner_name)}</span>` : ""}
                  </div>
                  <div class="quiz-card-footer">
                    <button class="btn btn-primary btn-sm" data-action="open-public-folder" data-code="${escapeHtml(f.share_code)}">
                      ${icon(f.has_password ? "unlock" : "play", 15)} ${f.has_password ? "Mở khóa bộ đề" : "Xem danh sách đề"}
                    </button>
                  </div>
                </article>
              `
                )
                .join("")}
            </div>
          </section>
        `
          : ""
      }
    </div>
  `;
}

function getFilteredMistakeItems() {
  const data = state.mistakesData;
  if (!data || !Array.isArray(data.items)) return [];
  return data.items.filter((it) => {
    if (state.mistakesFilter === "still_wrong" && !it.still_wrong) return false;
    if (state.mistakesFilter === "mastered" && it.still_wrong) return false;
    if (state.mistakesQuizFilter && it.quiz_id !== state.mistakesQuizFilter) return false;
    return true;
  });
}

function renderMistakesView() {
  const data = state.mistakesData;
  const backBtn = isGuest()
    ? state.sharedFolderCode
      ? `<button class="btn btn-ghost btn-sm" data-action="back-shared-folder">${icon("arrowLeft", 16)} Về thư mục được chia sẻ</button>`
      : `<button class="btn btn-ghost btn-sm" data-action="go-free-access">${icon("arrowLeft", 16)} Về Thư viện Miễn phí</button>`
    : `<button class="btn btn-ghost btn-sm" data-action="go-home">${icon("arrowLeft", 16)} Về thư mục</button>`;

  if (state.mistakesLoading || !data) {
    return `
      <div class="row-between">${backBtn}</div>
      <div class="card card-padded row" style="justify-content:center;padding:48px;gap:12px;">
        <span class="spinner"></span>
        <span>Đang tổng hợp danh sách câu sai của bạn...</span>
      </div>
    `;
  }

  const filtered = getFilteredMistakeItems();
  const stillWrongFiltered = filtered.filter((it) => it.still_wrong);
  const drillPool = stillWrongFiltered.length > 0 ? stillWrongFiltered : filtered;

  return `
    <div class="col" style="gap:20px;">
      <div class="row-between">
        ${backBtn}
        ${
          state.mistakesScope && (state.mistakesScope.folderId || state.mistakesScope.quizId || state.mistakesScope.shareCode)
            ? `<button class="btn btn-ghost btn-sm" data-action="open-mistakes">Xem câu sai trên tất cả các đề</button>`
            : ""
        }
      </div>

      <div class="page-header">
        <div>
          <div class="row" style="margin-bottom:6px;flex-wrap:wrap;">
            <span class="badge badge-danger">${icon("xCircle", 13)} Đang còn sai: ${data.total_still_wrong} câu</span>
            <span class="badge badge-success">${icon("checkCircle", 13)} Đã khắc phục: ${data.mastered_count} câu</span>
            <span class="badge badge-neutral">Tổng từng sai: ${data.total_all_wrong} câu · ${data.quiz_count_with_mistakes} bộ đề</span>
          </div>
          <h1 class="page-title">Tổng hợp &amp; Làm lại những câu sai</h1>
          <p class="page-subtitle">
            Phạm vi: <strong>${escapeHtml(data.scope_label)}</strong>. Khi bạn làm lại đúng một câu sai, câu đó sẽ tự động chuyển sang trạng thái <strong>Đã khắc phục</strong>.
          </p>
        </div>
      </div>

      ${
        data.total_all_wrong === 0
          ? `
          <div class="empty-state">
            <div class="empty-icon" style="color:var(--success);">${icon("checkCircle", 28)}</div>
            <h2 style="margin:0;font-size:1.15rem;">Chưa có câu sai nào trong phạm vi này!</h2>
            <p class="muted text-sm" style="max-width:460px;margin:0;">
              Hãy làm bài ở chế độ <strong>Thi thử</strong> hoặc <strong>Ôn luyện nhanh</strong> — mọi câu làm sai sẽ tự động được tổng hợp tại đây để bạn ôn lại tập trung.
            </p>
          </div>
        `
          : `
          <!-- Retake Action Card -->
          <div class="card card-padded col" style="gap:14px;">
            <div class="row-between" style="flex-wrap:wrap;gap:12px;">
              <div class="col" style="gap:4px;">
                <strong style="font-size:1.02rem;">
                  ${
                    filtered.length > 0
                      ? `Sẵn sàng làm lại ${filtered.length} câu đang hiển thị`
                      : "Không có câu nào trong bộ lọc hiện tại"
                  }
                </strong>
                <label class="row text-xs muted" style="cursor:pointer;">
                  <input type="checkbox" id="mistakes-shuffle-opt" ${state.mistakesShuffle ? "checked" : ""} style="width:15px;height:15px;accent-color:var(--primary);" />
                  Xáo trộn thứ tự câu hỏi và đáp án A/B/C/D khi làm lại
                </label>
              </div>
              <div class="row" style="flex-wrap:wrap;gap:8px;">
                <button class="btn btn-primary" data-action="start-mistakes-practice" ${drillPool.length === 0 ? "disabled" : ""}>
                  ${icon("sparkles", 16)} Ôn luyện lại ngay (${filtered.length} câu)
                </button>
                <button class="btn btn-secondary" data-action="start-mistakes-exam" ${drillPool.length === 0 ? "disabled" : ""}>
                  ${icon("clock", 16)} Thi thử tính giờ (${filtered.length} câu)
                </button>
              </div>
            </div>

            <div class="row-between" style="flex-wrap:wrap;gap:10px;border-top:1px solid var(--border);padding-top:12px;">
              <div class="preset-row">
                ${[
                  ["still_wrong", `Đang còn sai (${data.total_still_wrong})`],
                  ["all", `Tất cả từng sai (${data.total_all_wrong})`],
                  ["mastered", `Đã khắc phục (${data.mastered_count})`],
                ]
                  .map(
                    ([k, label]) =>
                      `<button type="button" class="preset-chip ${state.mistakesFilter === k ? "active" : ""}" data-action="mistakes-filter" data-filter="${k}">${label}</button>`
                  )
                  .join("")}
              </div>
              ${
                (data.by_quiz || []).length > 1
                  ? `
                  <select id="mistakes-quiz-select" class="select" style="max-width:280px;min-height:36px;padding:4px 10px;">
                    <option value="">Tất cả bộ đề (${data.by_quiz.length} đề)</option>
                    ${data.by_quiz
                      .map(
                        (g) =>
                          `<option value="${escapeHtml(g.quiz_id)}" ${state.mistakesQuizFilter === g.quiz_id ? "selected" : ""}>${escapeHtml(g.quiz_title)} (còn sai ${g.still_wrong_count}/${g.total_wrong_count})</option>`
                      )
                      .join("")}
                  </select>
                `
                  : ""
              }
            </div>
          </div>

          <!-- Mistake Study Sheet -->
          ${
            filtered.length === 0
              ? `<div class="card card-padded muted text-sm">Tuyệt vời! Bạn không còn câu sai nào trong bộ lọc này. Hãy chuyển sang tab <strong>Đã khắc phục</strong> hoặc <strong>Tất cả từng sai</strong> nếu muốn ôn lại.</div>`
              : `
              <section class="col" style="gap:14px;">
                ${filtered
                  .map(
                    (it, idx) => `
                  <article class="card card-padded col review-card" style="gap:12px;">
                    <div class="row-between" style="flex-wrap:wrap;gap:8px;">
                      <div class="row" style="flex-wrap:wrap;gap:6px;">
                        <span class="badge ${it.still_wrong ? "badge-danger" : "badge-success"}">
                          ${icon(it.still_wrong ? "xCircle" : "checkCircle", 13)}
                          Câu ${idx + 1}: ${it.still_wrong ? `Đang sai (${it.wrong_count} lần)` : `Đã khắc phục (từng sai ${it.wrong_count} lần)`}
                        </span>
                        <span class="badge badge-primary">${escapeHtml(it.quiz_title)}</span>
                        <span class="badge badge-neutral">${escapeHtml(it.topic_title)}</span>
                      </div>
                    </div>

                    <div style="font-weight:700;font-size:1rem;">${renderRichText(it.question)}</div>

                    <div class="col" style="gap:8px;">
                      ${(it.options || [])
                        .map((opt, oIdx) => {
                          const isRight = oIdx === Number(it.correct_index);
                          const isLastWrong = it.last_chosen_index !== null && Number(it.last_chosen_index) === oIdx && !isRight;
                          const cls = isRight ? "correct" : isLastWrong ? "wrong" : "";
                          return `
                            <div class="review-option ${cls}">
                              <span class="option-letter">${LETTERS[oIdx] || oIdx + 1}</span>
                              <span style="flex:1;">${renderRichText(opt)}</span>
                              ${isRight ? `<span class="badge badge-success">Đáp án đúng</span>` : ""}
                              ${isLastWrong ? `<span class="badge badge-danger">Đã chọn nhầm</span>` : ""}
                            </div>
                          `;
                        })
                        .join("")}
                    </div>

                    ${
                      it.explanation || it.source_excerpt
                        ? `
                        <div class="explanation-box">
                          ${it.explanation ? `<div class="explanation-body">${renderRichText(it.explanation)}</div>` : ""}
                          ${it.source_excerpt ? `<div class="text-xs muted"><strong>Căn cứ tài liệu:</strong> ${escapeHtml(it.source_excerpt)}</div>` : ""}
                        </div>
                      `
                        : ""
                    }
                  </article>
                `
                  )
                  .join("")}
              </section>
            `
          }
        `
      }
    </div>
  `;
}

function renderGuestLockedView() {
  return `
    <div class="card card-padded col" style="max-width:520px;margin:36px auto;text-align:center;align-items:center;gap:14px;">
      <div class="empty-icon">${icon("lock", 26)}</div>
      <h1 style="margin:0;font-size:1.3rem;">Chế độ Khách chỉ hỗ trợ làm bài qua link chia sẻ</h1>
      <p class="muted text-sm" style="margin:0;">
        Tài khoản của bạn được tạo qua link bài thi được chia sẻ nên chỉ có thể làm bài trực tiếp trong thư mục hoặc bộ đề được gửi (không sử dụng chức năng tạo đề).
      </p>
      <div class="row" style="justify-content:center;flex-wrap:wrap;margin-top:6px;">
        ${
          state.sharedFolderCode
            ? `<button class="btn btn-primary" data-action="back-shared-folder">${icon("arrowLeft", 16)} Quay lại thư mục được chia sẻ</button>`
            : ""
        }
        <button class="btn btn-secondary" data-action="switch-profile">${icon("key", 16)} Đăng nhập Quản trị (dành cho chủ web)</button>
      </div>
    </div>
  `;
}

// ============================================================================
// View 0: Onboarding / Hybrid IP + Token + Recovery Code
// ============================================================================

function renderOnboarding() {
  const info = state.identify || {};
  const isShareVisit = Boolean(state.sharedCode || state.sharedFolderCode);
  const ownerLocked = Boolean(info.owner_lock_enabled);
  const cat = state.publicCatalog || { free_quizzes: [], protected_folders: [] };
  const freeCount = (cat.free_quizzes || []).length;
  const folderCount = (cat.protected_folders || []).length;
  const hasPublicCatalog = !isShareVisit && (freeCount > 0 || folderCount > 0);
  if (state.onboardingTab === "free" && !hasPublicCatalog) {
    state.onboardingTab = "new";
  }
  const isFreeGuestTab = state.onboardingTab === "free";
  const matched = (info.ip_matched_users || []).filter((u) => (isShareVisit || isFreeGuestTab ? u.role === "guest" : true));

  const sharedBanner = state.sharedQuizPreview
    ? `
      <div class="shared-invite-banner">
        <strong>Đề thi được chia sẻ: ${escapeHtml(state.sharedQuizPreview.title)}</strong>
        <span class="text-sm">
          ${state.sharedQuizPreview.questions.length} câu hỏi · ${state.sharedQuizPreview.duration_minutes} phút
          ${state.sharedQuizPreview.owner_name ? ` · Tạo bởi ${escapeHtml(state.sharedQuizPreview.owner_name)}` : ""}
        </span>
        <span class="text-xs muted">Nhập tên của bạn một lần để bắt đầu làm bài và tự động lưu điểm lên đám mây.</span>
      </div>
    `
    : state.sharedFolderPreview
    ? `
      <div class="shared-invite-banner">
        <strong>${state.sharedFolderPreview.has_password ? icon("lock", 15) + " " : ""}Thư mục được chia sẻ: ${escapeHtml(state.sharedFolderPreview.folder_name)}</strong>
        <span class="text-sm">
          ${state.sharedFolderPreview.quiz_count} bộ đề
          ${state.sharedFolderPreview.owner_name ? ` · Chia sẻ bởi ${escapeHtml(state.sharedFolderPreview.owner_name)}` : ""}
          ${state.sharedFolderPreview.has_password ? " · Bảo vệ bằng mật khẩu" : ""}
        </span>
        <span class="text-xs muted">Nhập tên của bạn trước để mở khóa và làm các bài tập trong thư mục này.</span>
      </div>
    `
    : "";

  const ipBox = matched.length
    ? `
      <div class="ip-match-box">
        <div class="ip-match-header">
          <span class="row" style="gap:6px;">${icon("shield", 16)} <strong>Nhận diện theo mạng của bạn</strong></span>
          <span class="mono text-xs">IP: ${escapeHtml(info.ip)}</span>
        </div>
        <div class="col" style="gap:8px;">
          ${matched
            .map(
              (u) => `
            <div class="ip-profile-item">
              <div>
                <div class="ip-profile-name">${escapeHtml(u.display_name)}</div>
                <div class="ip-profile-meta">Mã: ${escapeHtml(u.recovery_code_hint)}</div>
              </div>
              <button class="btn btn-primary btn-sm" data-action="resume-ip" data-uid="${escapeHtml(u.id)}">
                Tiếp tục ${icon("arrowRight", 15)}
              </button>
            </div>
          `
            )
            .join("")}
        </div>
        <p class="text-xs muted" style="margin:0;">
          Nếu bạn đang dùng chung Wi-Fi với người khác, hãy nhập tên mới bên dưới để tạo không gian riêng không bị trùng lặp.
        </p>
      </div>
    `
    : "";

  appEl.innerHTML = `
    <div class="onboarding-shell">
      <div class="onboarding-card">
        <div class="row-between">
          <div class="brand-lockup">
            <div class="brand-icon">${icon("sparkles", 24)}</div>
            <div>
              <h1 class="brand-title">QuizCloud AI</h1>
              <p class="brand-subtitle">Tạo đề trắc nghiệm chuẩn xác từ tài liệu &amp; lưu đám mây</p>
            </div>
          </div>
          <button class="btn btn-ghost btn-icon" data-action="toggle-theme" aria-label="Đổi giao diện sáng tối">
            ${icon(state.theme === "dark" ? "sun" : "moon", 18)}
          </button>
        </div>

        ${sharedBanner}
        ${ipBox}

        <div class="onboarding-tabs" role="tablist">
          ${
            hasPublicCatalog
              ? `<button class="onboarding-tab ${state.onboardingTab === "free" ? "active" : ""}" data-action="ob-tab" data-tab="free" role="tab">
                  Dùng thử Miễn phí
                </button>`
              : ""
          }
          <button class="onboarding-tab ${state.onboardingTab === "new" ? "active" : ""}" data-action="ob-tab" data-tab="new" role="tab">
            ${isShareVisit ? "Nhập tên để làm bài" : ownerLocked ? "Chủ web (Quản trị)" : "Vào bằng tên mới"}
          </button>
          <button class="onboarding-tab ${state.onboardingTab === "recover" ? "active" : ""}" data-action="ob-tab" data-tab="recover" role="tab">
            Khôi phục mã
          </button>
        </div>

        ${
          state.onboardingTab === "free" || state.onboardingTab === "new"
            ? `
            ${
              isFreeGuestTab
                ? `
                <div class="shared-invite-banner">
                  <strong>Thư viện Luyện thi &amp; Dùng thử Miễn phí (Free Access)</strong>
                  <span class="text-sm">
                    ${freeCount > 0 ? `${freeCount} đề dùng thử miễn phí` : "Xem trước danh mục"}
                    ${folderCount > 0 ? ` · ${folderCount} bộ đề bảo vệ mật khẩu` : ""}
                  </span>
                  <span class="text-xs muted">Chỉ cần nhập tên của bạn để làm thử miễn phí ngay và lưu kết quả riêng trên đám mây — không cần mã quản trị.</span>
                </div>
              `
                : ""
            }
            <form id="register-form" class="col">
              <div class="field">
                <label for="display-name-input">Tên của bạn</label>
                <input
                  id="display-name-input"
                  class="input"
                  type="text"
                  placeholder="Ví dụ: Nguyễn Ngọc Mai"
                  maxlength="60"
                  required
                  autofocus
                />
                <span class="text-xs muted">
                  ${
                    isShareVisit || isFreeGuestTab
                      ? "Tên của bạn dùng để lưu riêng kết quả và tiến độ làm bài (chế độ Khách chỉ làm bài)."
                      : "Hệ thống tự động ghi nhớ hồ sơ theo trình duyệt & IP mạng của bạn, đồng thời cấp Mã cá nhân ngắn để khôi phục khi đổi máy."
                  }
                </span>
              </div>
              ${
                !isShareVisit && !isFreeGuestTab && ownerLocked
                  ? `
                  <div class="field">
                    <label for="owner-code-input">Mã Quản trị (dành cho chủ web)</label>
                    <input
                      id="owner-code-input"
                      class="input"
                      type="password"
                      placeholder="Nhập mã quản trị..."
                      required
                    />
                    <span class="text-xs muted">
                      Chỉ chủ sở hữu mới cần mã này để tạo/quản lý đề. Người làm bài hãy chọn tab <strong>Dùng thử Miễn phí</strong> hoặc mở trực tiếp link chia sẻ.
                    </span>
                  </div>
                `
                  : ""
              }
              <button type="submit" class="btn btn-primary btn-lg w-full" id="register-submit-btn">
                ${isFreeGuestTab ? "Vào Dùng thử Miễn phí" : isShareVisit ? "Vào làm bài ngay" : "Bắt đầu ngay"} ${icon("arrowRight", 18)}
              </button>
            </form>
          `
            : `
            <form id="recover-form" class="col">
              <div class="field">
                <label for="recovery-code-input">Mã cá nhân (không phân biệt hoa/thường)</label>
                <input
                  id="recovery-code-input"
                  class="input mono"
                  type="text"
                  placeholder="Ví dụ: MAI-4821"
                  maxlength="24"
                  required
                  autofocus
                />
                <span class="text-xs muted">
                  Nhập mã được cấp ở lần truy cập đầu tiên để mở lại toàn bộ thư mục và bài tập trắc nghiệm trên đám mây.
                </span>
              </div>
              <button type="submit" class="btn btn-primary btn-lg w-full" id="recover-submit-btn">
                ${icon("key", 18)} Khôi phục không gian của tôi
              </button>
            </form>
          `
        }

        <div class="onboarding-footer">
          <span class="row" style="gap:6px;">
            ${icon("cloud", 15)}
            ${info.storage_mode === "supabase" ? "Lưu trữ Đám mây (Supabase)" : "Lưu trữ Cục bộ (SQLite)"}
          </span>
          <span class="mono">IP: ${escapeHtml(info.ip || "local")}</span>
        </div>
      </div>
    </div>
  `;

  appEl.querySelector('[data-action="toggle-theme"]')?.addEventListener("click", toggleTheme);
  appEl.querySelectorAll('[data-action="open-ai-key-modal"]').forEach((b) =>
    b.addEventListener("click", () => openAiKeyModal())
  );

  appEl.querySelectorAll('[data-action="ob-tab"]').forEach((btn) => {
    btn.addEventListener("click", () => {
      state.onboardingTab = btn.dataset.tab;
      renderOnboarding();
    });
  });

  appEl.querySelectorAll('[data-action="resume-ip"]').forEach((btn) => {
    btn.addEventListener("click", async () => {
      const uid = btn.dataset.uid;
      btn.disabled = true;
      try {
        const res = await api.resumeByIp(uid);
        setStoredToken(res.device_token);
        state.user = res.user;
        await refreshWorkspaceData();
        showToast(`Chào mừng ${res.user.display_name} quay trở lại!`, "success");
        await restoreFromRoute({ replace: true });
      } catch (err) {
        showToast(err.message, "error");
        btn.disabled = false;
      }
    });
  });

  document.getElementById("register-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("display-name-input");
    const ownerCodeInput = document.getElementById("owner-code-input");
    const btn = document.getElementById("register-submit-btn");
    const name = input.value.trim();
    if (!name) return;
    btn.disabled = true;
    try {
      const res = await api.register(name, {
        guestMode: isShareVisit || isFreeGuestTab,
        ownerAccessCode: ownerCodeInput ? ownerCodeInput.value.trim() : "",
      });
      setStoredToken(res.device_token);
      state.user = res.user;
      await refreshWorkspaceData();
      showToast(
        res.user.role === "guest"
          ? `Xin chào ${res.user.display_name}! Bạn đã sẵn sàng làm bài.`
          : `Xin chào ${res.user.display_name}! Mã cá nhân của bạn là ${res.user.recovery_code}`,
        "success"
      );
      await restoreFromRoute({ replace: true });
    } catch (err) {
      showToast(err.message, "error");
      btn.disabled = false;
    }
  });

  document.getElementById("recover-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("recovery-code-input");
    const btn = document.getElementById("recover-submit-btn");
    const code = input.value.trim();
    if (!code) return;
    btn.disabled = true;
    try {
      const res = await api.recover(code);
      setStoredToken(res.device_token);
      state.user = res.user;
      await refreshWorkspaceData();
      showToast(`Đã khôi phục hồ sơ ${res.user.display_name}!`, "success");
      await restoreFromRoute({ replace: true });
    } catch (err) {
      showToast(err.message, "error");
      btn.disabled = false;
    }
  });
}

// ============================================================================
// Sidebar & Topbar
// ============================================================================

function renderSidebar() {
  const totalQuizzes = state.quizzes.length;
  return `
    <aside class="sidebar ${state.sidebarOpen ? "open" : ""}" aria-label="Điều hướng thư mục">
      <div class="sidebar-top">
        <button class="sidebar-brand" data-action="go-home">
          <span class="sidebar-brand-mark">${icon("sparkles", 18)}</span>
          <span>QuizCloud AI</span>
        </button>
        <button class="btn btn-ghost btn-icon mobile-menu-btn" data-action="close-sidebar" aria-label="Đóng menu">
          ${icon("x", 18)}
        </button>
      </div>

      <div class="sidebar-body">
        <button class="btn btn-primary w-full" data-action="go-create">
          ${icon("plus", 18)} Tạo đề từ tài liệu
        </button>

        <div>
          <div class="sidebar-section-header" style="margin-bottom:8px;">
            <span>Thư mục của tôi</span>
            <button class="btn btn-ghost btn-icon" style="width:26px;height:26px;min-height:26px;" data-action="new-folder" title="Tạo thư mục mới" aria-label="Tạo thư mục mới">
              ${icon("folderPlus", 16)}
            </button>
          </div>
          <div class="folder-list">
            <button class="folder-item ${state.view === "dashboard" && !state.selectedFolderId ? "active" : ""}" data-action="select-folder" data-id="">
              <span class="folder-item-left">
                ${icon("layers", 16)}
                <span class="folder-name-text">Tất cả bài tập</span>
              </span>
              <span class="folder-count">${totalQuizzes}</span>
            </button>
            <button class="folder-item ${state.view === "mistakes" ? "active" : ""}" data-action="open-mistakes">
              <span class="folder-item-left">
                <span style="color:var(--danger);display:inline-flex;">${icon("xCircle", 16)}</span>
                <span class="folder-name-text">Tổng hợp câu sai</span>
              </span>
            </button>
            ${state.folders
              .map(
                (f) => `
              <div class="folder-row">
                <button class="folder-item ${state.view === "dashboard" && state.selectedFolderId === f.id ? "active" : ""}" data-action="select-folder" data-id="${escapeHtml(f.id)}">
                  <span class="folder-item-left">
                    <span class="folder-dot" style="background:${escapeHtml(f.color || "#7C3AED")}"></span>
                    <span class="folder-name-text">${escapeHtml(f.name)}</span>
                    ${f.is_shared ? `<span title="${f.has_password ? "Đang chia sẻ có mật khẩu" : "Đang chia sẻ công khai"}" style="color:var(--info);display:inline-flex;">${icon(f.has_password ? "lock" : "share", 13)}</span>` : ""}
                  </span>
                  <span class="folder-count">${f.quiz_count}</span>
                </button>
                <div class="folder-actions">
                  <button class="btn btn-ghost btn-icon" style="width:28px;height:28px;min-height:28px;" data-action="share-folder" data-id="${escapeHtml(f.id)}" title="Chia sẻ thư mục" aria-label="Chia sẻ thư mục ${escapeHtml(f.name)}">
                    ${icon("share", 14)}
                  </button>
                  <button class="btn btn-ghost btn-icon" style="width:28px;height:28px;min-height:28px;" data-action="edit-folder" data-id="${escapeHtml(f.id)}" title="Đổi tên thư mục" aria-label="Đổi tên thư mục ${escapeHtml(f.name)}">
                    ${icon("edit", 14)}
                  </button>
                  ${
                    state.folders.length > 1
                      ? `<button class="btn btn-ghost btn-icon" style="width:28px;height:28px;min-height:28px;color:var(--danger);" data-action="delete-folder" data-id="${escapeHtml(f.id)}" title="Xóa thư mục" aria-label="Xóa thư mục ${escapeHtml(f.name)}">${icon("trash", 14)}</button>`
                      : ""
                  }
                </div>
              </div>
            `
              )
              .join("")}
          </div>
        </div>
      </div>

      <div class="sidebar-profile">
        <div class="profile-top">
          <div class="avatar-circle">${escapeHtml(getInitials(state.user.display_name))}</div>
          <div class="profile-info">
            <div class="profile-name">${escapeHtml(state.user.display_name)}</div>
            <div class="profile-ip">IP: ${escapeHtml(state.user.last_ip || "local")}</div>
          </div>
          <button class="btn btn-ghost btn-icon" data-action="edit-profile" title="Đổi tên hiển thị" aria-label="Đổi tên hiển thị">
            ${icon("edit", 15)}
          </button>
        </div>

        <div class="recovery-chip">
          <span>Mã cá nhân: <strong class="recovery-code-val">${escapeHtml(state.user.recovery_code)}</strong></span>
          <button class="btn btn-ghost btn-icon" style="width:26px;height:26px;min-height:26px;" data-action="copy-recovery" title="Sao chép mã khôi phục" aria-label="Sao chép mã khôi phục">
            ${icon("copy", 14)}
          </button>
        </div>

        <button class="btn btn-ghost btn-sm w-full" style="justify-content:flex-start;" data-action="switch-profile">
          ${icon("logout", 15)} Chuyển hồ sơ / Đổi máy
        </button>
      </div>
    </aside>
  `;
}

function renderTopbar() {
  const info = state.identify || {};
  const cloudBadge =
    info.storage_mode === "supabase"
      ? `<span class="badge badge-success hide-xs">${icon("cloud", 13)} Đám mây Supabase</span>`
      : `<span class="badge badge-neutral hide-xs" title="Cấu hình SUPABASE_URL trong .env để đồng bộ nhiều máy chủ">${icon("cloud", 13)} Tự động lưu (SQLite)</span>`;

  const aiBadge = info.ai_configured
    ? `<button class="badge badge-primary" style="cursor:pointer;" data-action="open-ai-key-modal" title="Bấm để cập nhật Gemini API Key">${icon("sparkles", 13)} Gemini AI sẵn sàng</button>`
    : `<button class="badge badge-warning" style="cursor:pointer;" data-action="open-ai-key-modal" title="Bấm để dán Gemini API Key miễn phí">${icon("key", 13)} Cấu hình AI Key</button>`;

  return `
    <header class="topbar">
      <div class="topbar-left">
        <button class="btn btn-ghost btn-icon mobile-menu-btn" data-action="open-sidebar" aria-label="Mở menu thư mục">
          ${icon("menu", 20)}
        </button>
        ${cloudBadge}
        ${aiBadge}
      </div>
      <div class="topbar-right">
        <button class="btn btn-ghost btn-icon" data-action="toggle-theme" title="Chuyển chế độ Sáng / Tối" aria-label="Chuyển chế độ Sáng Tối">
          ${icon(state.theme === "dark" ? "sun" : "moon", 18)}
        </button>
      </div>
    </header>
  `;
}

// ============================================================================
// View 1: Workspace Dashboard (Folders & Quizzes)
// ============================================================================

function renderDashboardQuizListHtml() {
  const query = state.searchQuery.trim().toLowerCase();
  const visible = state.quizzes.filter((q) => {
    if (state.selectedFolderId && q.folder_id !== state.selectedFolderId) return false;
    if (query) {
      const hay = `${q.title} ${q.description} ${(q.source_files || []).join(" ")}`.toLowerCase();
      return hay.includes(query);
    }
    return true;
  });
  const folderMap = Object.fromEntries(state.folders.map((f) => [f.id, f]));

  if (visible.length === 0) {
    return {
      count: 0,
      html: `
        <div class="empty-state">
          <div class="empty-icon">${icon("bookOpen", 28)}</div>
          <h2 style="margin:0;font-size:1.15rem;">${query ? "Không tìm thấy bộ đề phù hợp" : "Chưa có bài tập trắc nghiệm nào trong thư mục này"}</h2>
          <p class="muted text-sm" style="max-width:440px;margin:0;">
            Tải lên tài liệu PDF (cả file scan), Word (.docx), văn bản (.txt) hoặc ảnh chụp — AI sẽ tự động phân tích bố cục kiến thức để bạn tùy chỉnh số câu và thời gian thi.
          </p>
          <div class="row" style="margin-top:6px;">
            <button class="btn btn-primary" data-action="go-create">
              ${icon("upload", 17)} Tải tài liệu tạo đề ngay
            </button>
            <button class="btn btn-soft" data-action="quick-sample">
              ${icon("sparkles", 17)} Thử nhanh với tài liệu mẫu
            </button>
          </div>
        </div>
      `,
    };
  }

  return {
    count: visible.length,
    html: `
      <div class="quiz-grid">
        ${visible
          .map((q) => {
            const folder = folderMap[q.folder_id];
            return `
              <article class="quiz-card">
                <div class="quiz-card-top">
                  <h3 class="quiz-card-title">${escapeHtml(q.title)}</h3>
                  <button
                    type="button"
                    class="free-pill-btn ${q.is_shared ? "active" : ""}"
                    data-action="toggle-free-quiz"
                    data-id="${escapeHtml(q.id)}"
                    title="${q.is_shared ? "Đang hiển thị trong mục Dùng thử Miễn phí (Free Access) — bấm để tắt" : "Bấm để đưa bộ đề này vào mục Dùng thử Miễn phí (Free Access)"}"
                  >
                    ${icon(q.is_shared ? "checkCircle" : "sparkles", 12)} ${q.is_shared ? "Miễn phí" : "+ Miễn phí"}
                  </button>
                </div>
                ${q.description ? `<p class="quiz-card-desc">${escapeHtml(q.description)}</p>` : ""}

                <div class="quiz-meta-row">
                  ${
                    folder && !state.selectedFolderId
                      ? `<span class="badge badge-neutral"><span class="folder-dot" style="background:${escapeHtml(folder.color)};width:8px;height:8px;"></span>${escapeHtml(folder.name)}</span>`
                      : ""
                  }
                  <span class="badge badge-primary">${q.question_count} câu</span>
                  <span class="badge badge-neutral">${icon("clock", 12)} ${q.duration_minutes} phút</span>
                  ${q.has_active_attempt ? `<span class="badge badge-warning">Đang làm dở</span>` : ""}
                </div>

                ${renderQuizScoreHistoryStrip(q)}

                ${
                  q.source_files && q.source_files.length
                    ? `<div class="text-xs muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">Nguồn: ${escapeHtml(q.source_files.join(", "))}</div>`
                    : ""
                }

                <div class="quiz-card-footer">
                  <button class="btn btn-primary btn-sm" data-action="open-quiz" data-id="${escapeHtml(q.id)}">
                    ${icon("play", 15)} ${q.has_active_attempt ? "Tiếp tục làm" : "Mở bài thi"}
                  </button>
                  <div class="row" style="gap:4px;">
                    <button class="btn btn-ghost btn-icon" data-action="share-quiz" data-id="${escapeHtml(q.id)}" title="Chia sẻ link đề thi" aria-label="Chia sẻ đề thi">
                      ${icon("share", 16)}
                    </button>
                    <button class="btn btn-ghost btn-icon" data-action="move-quiz" data-id="${escapeHtml(q.id)}" title="Đổi tên / Chuyển thư mục" aria-label="Chỉnh sửa đề thi">
                      ${icon("edit", 16)}
                    </button>
                    <button class="btn btn-ghost btn-icon" style="color:var(--danger);" data-action="delete-quiz" data-id="${escapeHtml(q.id)}" title="Xóa đề thi" aria-label="Xóa đề thi">
                      ${icon("trash", 16)}
                    </button>
                  </div>
                </div>
              </article>
            `;
          })
          .join("")}
      </div>
    `,
  };
}

function renderDashboard() {
  const activeFolder = state.folders.find((f) => f.id === state.selectedFolderId);
  const { count, html: quizListHtml } = renderDashboardQuizListHtml();

  return `
    <div class="page-header">
      <div>
        <h1 class="page-title">${activeFolder ? escapeHtml(activeFolder.name) : "Tất cả bài tập trắc nghiệm"}</h1>
        <p class="page-subtitle">
          Mọi thư mục, bộ đề và tiến độ làm bài đều được tự động lưu trữ — làm mới trang (F5) không mất dữ liệu.
        </p>
      </div>
      <div class="row" style="flex-wrap:wrap;">
        ${
          activeFolder
            ? `<button class="btn btn-primary" data-action="add-quizzes-to-folder" data-id="${escapeHtml(activeFolder.id)}" title="Chọn nhanh các đề có sẵn từ thư mục khác hoặc tạo thêm đề mới vào thư mục này">
                ${icon("plus", 17)} Bổ sung đề
              </button>
              <button class="btn btn-secondary" data-action="open-mistakes" data-scope-folder="${escapeHtml(activeFolder.id)}" title="Tổng hợp và làm lại các câu đã làm sai trong thư mục này">
                ${icon("xCircle", 17)} Câu sai thư mục
              </button>
              <button class="btn ${activeFolder.reference_count > 0 ? "btn-soft" : "btn-secondary"}" data-action="manage-folder-refs" data-id="${escapeHtml(activeFolder.id)}" title="Đính kèm giáo trình PDF/Word để AI trích dẫn chuẩn xác khi giải thích đáp án">
                ${icon("bookOpen", 17)} Giáo trình tham khảo${activeFolder.reference_count > 0 ? ` (${activeFolder.reference_count})` : ""}
              </button>
              <button class="btn ${activeFolder.is_shared ? "btn-soft" : "btn-secondary"}" data-action="share-folder" data-id="${escapeHtml(activeFolder.id)}">
                ${icon(activeFolder.has_password ? "lock" : "share", 17)} ${activeFolder.is_shared ? "Chia sẻ & Mật khẩu" : "Chia sẻ thư mục"}
              </button>`
            : `<button class="btn btn-secondary" data-action="open-mistakes">
                ${icon("xCircle", 17)} Tổng hợp câu sai
              </button>
              <button class="btn btn-secondary" data-action="new-folder">
                ${icon("folderPlus", 17)} Thư mục mới
              </button>
              <button class="btn btn-primary" data-action="go-create">
                ${icon("sparkles", 17)} Tạo đề từ tài liệu
              </button>`
        }
      </div>
    </div>

    ${
      state.identify && !state.identify.ai_configured
        ? `
        <div class="alert-box alert-info">
          ${icon("info", 18)}
          <div class="row-between" style="flex:1;gap:12px;">
            <div>
              <strong>Hỗ trợ 2 chế độ đọc tài liệu:</strong> File <strong>Ngân hàng trắc nghiệm có sẵn</strong> (PDF/Word/TXT nhiều chương kèm đáp án) được tách chuẩn xác ngay lập tức <strong>không cần API Key</strong>. Với file <strong>giáo trình / ảnh chụp / PDF scan</strong> cần AI tự soạn câu hỏi mới, hãy gắn Gemini API Key miễn phí.
            </div>
            <button class="btn btn-primary btn-sm" data-action="open-ai-key-modal">${icon("key", 14)} Nhập AI Key</button>
          </div>
        </div>
      `
        : ""
    }

    <div class="toolbar-row">
      <div class="search-box">
        ${icon("search", 17)}
        <input
          id="quiz-search-input"
          class="input"
          type="search"
          placeholder="Tìm theo tên bộ đề hoặc tên file tài liệu..."
          value="${escapeHtml(state.searchQuery)}"
        />
      </div>
      <span class="text-sm muted">Hiển thị <strong id="dashboard-quiz-count">${count}</strong> bộ đề</span>
    </div>

    <div id="dashboard-quiz-list">
      ${quizListHtml}
    </div>
  `;
}

// ============================================================================
// View 2: Step 1 — Upload Files & Analyze
// ============================================================================

function renderCreateStep1() {
  const appendFolder = state.appendToExistingFolderId
    ? state.folders.find((f) => f.id === state.appendToExistingFolderId)
    : null;
  const folderOptions = state.folders
    .map(
      (f) =>
        `<option value="${escapeHtml(f.id)}" ${f.id === state.uploadFolderId ? "selected" : ""}>${escapeHtml(f.name)} (${f.quiz_count} đề)</option>`
    )
    .join("");

  return `
    <div class="row-between">
      <button class="btn btn-ghost btn-sm" data-action="go-home">${icon("arrowLeft", 16)} Quay lại thư mục</button>
      <div class="stepper">
        <span class="step-pill active">1. Tải tài liệu</span>
        <span class="step-pill">2. Chỉnh bố cục &amp; số câu</span>
        <span class="step-pill">3. Làm bài &amp; lưu đám mây</span>
      </div>
    </div>

    ${
      appendFolder
        ? `
        <div class="alert-box alert-info">
          ${icon("folderPlus", 18)}
          <div>
            <strong>Đang bổ sung đề trực tiếp vào thư mục "${escapeHtml(appendFolder.name)}"</strong> (hiện có ${appendFolder.quiz_count} đề).
            Bộ đề tạo mới sẽ lưu thẳng vào thư mục này và tự động đánh số nối tiếp nếu bạn tạo nhiều đề.
          </div>
        </div>
      `
        : ""
    }

    <div class="page-header">
      <div>
        <h1 class="page-title">Tải tài liệu để AI phân tích kiến thức</h1>
        <p class="page-subtitle">
          Hỗ trợ PDF (cả file chữ lẫn file scan), Word (.docx), văn bản (.txt/.md) và ảnh chụp (.png, .jpg) — tối ưu nhận diện tiếng Việt không lỗi font.
        </p>
      </div>
    </div>

    <div class="card card-padded col" style="gap:18px;">
      <div id="upload-dropzone" class="dropzone" tabindex="0" role="button" aria-label="Chọn hoặc kéo thả tài liệu vào đây">
        <div class="empty-icon">${icon("upload", 28)}</div>
        <div>
          <strong style="font-size:1.05rem;">Kéo thả tài liệu vào đây hoặc bấm để chọn file</strong>
          <p class="muted text-sm" style="margin:4px 0 0;">
            Chấp nhận nhiều file cùng lúc: <code>.pdf</code>, <code>.docx</code>, <code>.txt</code>, <code>.md</code>, <code>.png</code>, <code>.jpg</code>, <code>.webp</code> (tối đa 20 MB)
          </p>
        </div>
        <input
          id="file-input"
          type="file"
          multiple
          accept=".pdf,.docx,.txt,.md,.png,.jpg,.jpeg,.webp"
          style="display:none;"
        />
      </div>

      ${
        state.uploadFiles.length > 0
          ? `
          <div class="col" style="gap:8px;">
            <div class="row-between">
              <strong class="text-sm">Danh sách tài liệu đã chọn (${state.uploadFiles.length})</strong>
              <button class="btn btn-ghost btn-sm" data-action="clear-files">Xóa tất cả</button>
            </div>
            <div class="file-list">
              ${state.uploadFiles
                .map((f, idx) => {
                  const isImg = /\.(png|jpe?g|webp)$/i.test(f.name);
                  return `
                    <div class="file-item">
                      <div class="file-item-left">
                        ${icon(isImg ? "image" : "fileText", 18)}
                        <span class="file-item-name">${escapeHtml(f.name)}</span>
                        <span class="file-item-size">${formatBytes(f.size)}</span>
                      </div>
                      <button class="btn btn-ghost btn-icon" data-action="remove-file" data-idx="${idx}" aria-label="Bỏ file ${escapeHtml(f.name)}">
                        ${icon("x", 16)}
                      </button>
                    </div>
                  `;
                })
                .join("")}
            </div>
          </div>
        `
          : ""
      }

      <div class="field" style="max-width:360px;">
        <label for="upload-folder-select">Lưu bài tập vào thư mục</label>
        <select id="upload-folder-select" class="select">${folderOptions}</select>
      </div>

      <div class="alert-box alert-info">
        ${icon("shield", 18)}
        <div>
          <strong>Chống lỗi font chữ tiếng Việt:</strong> File PDF và ảnh chụp sẽ được AI đọc trực quan nguyên trang (không bị mất dấu hay vỡ chữ như bộ tách PDF cũ). Ở bước tiếp theo bạn sẽ được xem trước văn bản đã nhận diện và tự điều chỉnh bố cục trước khi sinh câu hỏi.
        </div>
      </div>

      <div class="row-between" style="padding-top:6px;">
        <button class="btn btn-soft" data-action="quick-sample" ${state.isAnalyzing ? "disabled" : ""}>
          ${icon("sparkles", 17)} Thử ngay với tài liệu mẫu
        </button>
        <button class="btn btn-primary btn-lg" id="analyze-btn" data-action="analyze-files" ${state.uploadFiles.length === 0 || state.isAnalyzing ? "disabled" : ""}>
          ${
            state.isAnalyzing
              ? `<span class="spinner spinner-sm"></span> Đang đọc tài liệu &amp; lập bố cục kiến thức...`
              : `${icon("sparkles", 18)} Phân tích tài liệu &amp; Gợi ý bố cục`
          }
        </button>
      </div>
    </div>
  `;
}

// ============================================================================
// View 3: Step 2 — Interactive Knowledge Blueprint & Exam Setup
// ============================================================================

function renderBlueprintChatCard(bp, f, isBank) {
  const msgs = Array.isArray(f.chatMessages) ? f.chatMessages : [];
  const topicLen = (f.topics || []).length;
  const perChapterSuggestion =
    topicLen > 1
      ? `Chia thành ${topicLen} đề riêng tương ứng ${topicLen} chương`
      : "Tách mỗi chương thành 1 đề riêng";
  const suggestions = isBank
    ? [
        perChapterSuggestion,
        "Chia thành 5 đề trộn đều, mỗi đề 30 câu",
        "Chỉ lấy 2 chương đầu, tắt các chương còn lại",
        "Đặt thời gian 45 phút cho mỗi đề",
      ]
    : [
        perChapterSuggestion,
        "Tăng câu vận dụng & tình huống thực tế lên 40%",
        "Thêm câu hỏi bẫy phủ định (KHÔNG đúng / ngoại trừ)",
        "Tạo 3 bộ đề trộn đều, mỗi đề 30 câu trong 30 phút",
      ];

  return `
    <section class="card card-padded col bp-chat-card" style="gap:12px;">
      <div class="bp-chat-header">
        <div class="bp-chat-title-wrap">
          <span class="bp-chat-avatar">${icon("messageCircle", 18)}</span>
          <div>
            <div class="row" style="gap:8px;">
              <h2 style="margin:0;font-size:1.02rem;">Chat với AI để thêm yêu cầu tạo đề</h2>
              <span class="badge badge-primary">${icon("sparkles", 12)} Trợ lý thiết kế đề</span>
            </div>
            <p class="text-xs muted" style="margin:2px 0 0;">
              Nhắn tự nhiên để đổi số câu, bật/tắt chương, chia nhiều đề, chỉnh độ khó hoặc thêm yêu cầu riêng — bảng thiết lập tự động cập nhật theo.
            </p>
          </div>
        </div>
        ${
          msgs.length > 0
            ? `<button type="button" class="btn btn-ghost btn-sm" data-action="clear-bp-chat" ${f.chatSending ? "disabled" : ""}>Xóa chat</button>`
            : ""
        }
      </div>

      ${
        msgs.length > 0
          ? `
            <div class="bp-chat-messages" id="bp-chat-messages">
              ${msgs
                .map((m, idx) => {
                  const changes = Array.isArray(m.changes_summary) ? m.changes_summary : [];
                  return `
                    <div class="bp-chat-msg ${m.role === "user" ? "user" : "assistant"}">
                      <div class="bp-chat-bubble">${escapeHtml(m.content)}</div>
                      ${
                        m.role === "assistant" && changes.length > 0
                          ? `
                            <div class="bp-chat-changes">
                              ${changes
                                .map(
                                  (c) =>
                                    `<span class="bp-chat-change-pill ${m.undone ? "undone" : ""}">${icon("check", 12)} ${escapeHtml(c)}</span>`
                                )
                                .join("")}
                              ${
                                m.undoSnapshot && !m.undone
                                  ? `<button type="button" class="btn btn-ghost btn-sm" style="padding:2px 8px;font-size:0.74rem;" data-action="undo-bp-chat" data-idx="${idx}">${icon("undo", 12)} Hoàn tác</button>`
                                  : m.undone
                                  ? `<span class="text-xs muted">Đã hoàn tác</span>`
                                  : ""
                              }
                            </div>
                          `
                          : ""
                      }
                    </div>
                  `;
                })
                .join("")}
              ${
                f.chatSending
                  ? `
                    <div class="bp-chat-msg assistant">
                      <div class="bp-chat-bubble row" style="gap:8px;">
                        <span class="spinner spinner-sm"></span>
                        <span>AI đang đọc yêu cầu và cập nhật bố cục đề...</span>
                      </div>
                    </div>
                  `
                  : ""
              }
            </div>
          `
          : ""
      }

      <div class="bp-chat-suggestions">
        ${suggestions
          .map(
            (s) =>
              `<button type="button" class="bp-chat-chip" data-action="bp-chat-suggest" data-text="${escapeHtml(s)}" ${f.chatSending ? "disabled" : ""}>${escapeHtml(s)}</button>`
          )
          .join("")}
      </div>

      <div class="bp-chat-input-row">
        <textarea
          id="bp-chat-input"
          class="bp-chat-input"
          rows="1"
          placeholder="Nhập yêu cầu cho AI (vd: 'Tăng lên 40 câu, tập trung chương 2, ra nhiều câu tình huống thực tế')... Enter để gửi"
          ${f.chatSending ? "disabled" : ""}
        >${escapeHtml(f.chatDraft || "")}</textarea>
        <button
          type="button"
          class="btn btn-primary"
          id="bp-chat-send-btn"
          data-action="send-bp-chat"
          ${f.chatSending ? "disabled" : ""}
          style="height:44px;padding:0 16px;flex-shrink:0;"
        >
          ${f.chatSending ? `<span class="spinner spinner-sm"></span>` : `${icon("send", 15)} Gửi`}
        </button>
      </div>
    </section>
  `;
}

function renderBlueprintEditor() {
  const bp = state.blueprint;
  const f = state.bpForm;
  const isBank = bp.source_mode === "mcq_bank" && bp.question_bank_count > 0;
  const maxAllowed = isBank ? Math.min(500, bp.question_bank_count) : 100;
  const maxSetsAllowed = isBank ? 30 : bp.is_demo ? 3 : 10;
  const presets = isBank && bp.question_bank_count >= 100 ? [15, 30, 50, 80, 100] : [10, 20, 30, 50];
  const enabledTopics = f.topics.filter((t) => t.enabled && t.question_count > 0);
  const totalQuestions = enabledTopics.reduce((sum, t) => sum + Number(t.question_count || 0), 0);
  const isPerTopic = f.batchMode === "per_topic";
  const numSets = isPerTopic
    ? Math.max(1, enabledTopics.length)
    : Math.max(1, Math.min(maxSetsAllowed, Number(f.numSets || 1)));
  const maxPerSetForBank = isBank ? Math.max(1, Math.min(maxAllowed, Math.floor(bp.question_bank_count / numSets))) : maxAllowed;
  const grandTotalNeeded = isPerTopic ? totalQuestions : totalQuestions * numSets;
  const overPerQuizCap = isPerTopic
    ? enabledTopics.some((t) => Number(t.question_count || 0) > maxAllowed)
    : totalQuestions > maxAllowed;
  const bankInsufficient = isBank
    ? isPerTopic
      ? enabledTopics.some((t) => t.available_count != null && Number(t.question_count || 0) > Number(t.available_count))
      : grandTotalNeeded > bp.question_bank_count
    : false;
  const showBatchFolderToggle = isPerTopic || numSets > 1;

  const folderOptions = state.folders
    .map(
      (folder) =>
        `<option value="${escapeHtml(folder.id)}" ${folder.id === f.folderId ? "selected" : ""}>${escapeHtml(folder.name)}</option>`
    )
    .join("");

  const distSegments = enabledTopics
    .map((t, idx) => {
      const pct = totalQuestions > 0 ? (t.question_count / totalQuestions) * 100 : 0;
      const color = TOPIC_PALETTE[idx % TOPIC_PALETTE.length];
      return `<div class="dist-seg" style="width:${pct}%;background:${color};" title="${escapeHtml(t.title)}: ${t.question_count} câu (${Math.round(pct)}%)"></div>`;
    })
    .join("");

  return `
    <div class="row-between">
      <button class="btn btn-ghost btn-sm" data-action="go-create">${icon("arrowLeft", 16)} Tải tài liệu khác</button>
      <div class="stepper">
        <span class="step-pill done">${icon("check", 14)} 1. Đã đọc tài liệu</span>
        <span class="step-pill active">2. Chỉnh bố cục &amp; số câu</span>
        <span class="step-pill">3. Làm bài &amp; lưu đám mây</span>
      </div>
    </div>

    <div class="page-header">
      <div>
        <h1 class="page-title">Gợi ý bố cục kiến thức &amp; Thiết lập bài thi</h1>
        <p class="page-subtitle">
          Điều chỉnh số lượng câu cho từng chủ đề, tắt phần không cần ôn, hoặc thiết lập thời gian làm bài trước khi tạo đề.
        </p>
      </div>
    </div>

    <div class="alert-box ${bp.is_demo ? "alert-warning" : "alert-success"}">
      ${icon(bp.is_demo ? "alert" : "checkCircle", 18)}
      <div class="col" style="gap:6px;flex:1;">
        <div>
          <strong>${isBank ? `Đã nhận diện Ngân hàng ${bp.question_bank_count} câu hỏi chuẩn (khớp ${bp.matched_answers_count} đáp án):` : "Kiểm tra chất lượng đọc văn bản:"}</strong>
          ${escapeHtml(bp.reading_quality_note || "Tài liệu đã được nhận diện sạch chuẩn tiếng Việt.")}
        </div>
        <div>
          <button class="btn btn-secondary btn-sm" data-action="toggle-extracted-preview">
            ${icon("fileText", 15)} ${f.showExtractedPreview ? "Ẩn bản xem trước" : "Xem trước câu hỏi / văn bản đã trích xuất (kiểm tra lỗi font)"}
          </button>
        </div>
        ${
          f.showExtractedPreview
            ? `<div class="extracted-preview">${escapeHtml(bp.extracted_content || bp.summary)}</div>`
            : ""
        }
      </div>
    </div>

    <div class="blueprint-grid">
      <!-- Left: AI Chat Co-Pilot + Editable Knowledge Topics Matrix -->
      <div class="col" style="gap:16px;">
        ${renderBlueprintChatCard(bp, f, isBank)}

        <section class="card card-padded col" style="gap:14px;">
        <div class="row-between">
          <div>
            <h2 style="margin:0;font-size:1.08rem;">Phân bổ kiến thức trong bài thi</h2>
            <p class="text-xs muted" style="margin:2px 0 0;">Tổng số câu hiện tại: <strong style="color:var(--primary);">${totalQuestions} câu</strong> (tối đa ${maxAllowed} câu)</p>
          </div>
          <div class="preset-row">
            ${presets
              .map(
                (n) =>
                  `<button class="preset-chip ${totalQuestions === n ? "active" : ""}" data-action="scale-total" data-total="${n}">${n} câu</button>`
              )
              .join("")}
          </div>
        </div>

        <div class="dist-bar" aria-label="Tỷ lệ phân bổ câu hỏi theo chủ đề">${distSegments}</div>

        <div class="col" style="gap:10px;">
          ${f.topics
            .map((t, idx) => {
              const color = TOPIC_PALETTE[idx % TOPIC_PALETTE.length];
              const sharePct = t.enabled && totalQuestions > 0 ? Math.round((t.question_count / totalQuestions) * 100) : 0;
              return `
                <div class="topic-card ${t.enabled ? "" : "disabled"}">
                  <div class="topic-card-head">
                    <input
                      type="checkbox"
                      ${t.enabled ? "checked" : ""}
                      data-action="toggle-topic"
                      data-idx="${idx}"
                      style="width:18px;height:18px;accent-color:var(--primary);cursor:pointer;"
                      aria-label="Bật hoặc tắt chủ đề ${escapeHtml(t.title)}"
                    />
                    <span class="folder-dot" style="background:${color};"></span>
                    <input
                      class="topic-title-input"
                      type="text"
                      value="${escapeHtml(t.title)}"
                      data-action="edit-topic-title"
                      data-idx="${idx}"
                      aria-label="Tên chủ đề"
                    />
                    ${t.available_count ? `<span class="badge badge-success mono">Sẵn: ${t.available_count}</span>` : ""}
                    <span class="badge badge-neutral mono">${sharePct}%</span>
                    <div class="stepper-control">
                      <button type="button" data-action="dec-topic" data-idx="${idx}" aria-label="Giảm số câu">−</button>
                      <input
                        type="number"
                        min="0"
                        max="${t.available_count || 100}"
                        value="${t.question_count}"
                        data-action="input-topic-count"
                        data-idx="${idx}"
                        aria-label="Số câu hỏi cho chủ đề"
                      />
                      <button type="button" data-action="inc-topic" data-idx="${idx}" aria-label="Tăng số câu">+</button>
                    </div>
                  </div>
                  ${t.description ? `<p class="text-xs muted" style="margin:0 0 0 28px;">${escapeHtml(t.description)}</p>` : ""}
                  ${
                    t.key_concepts && t.key_concepts.length
                      ? `<div class="concept-chips" style="margin-left:28px;">${t.key_concepts
                          .map((c) => `<span class="concept-chip">${escapeHtml(c)}</span>`)
                          .join("")}</div>`
                      : ""
                  }
                </div>
              `;
            })
            .join("")}
        </div>

        <button class="btn btn-secondary btn-sm" style="align-self:flex-start;" data-action="add-custom-topic">
          ${icon("plus", 15)} Thêm chủ đề kiến thức tùy chỉnh
        </button>
        </section>
      </div>

      <!-- Right: Exam Config & Generate CTA -->
      <aside class="card card-padded col sticky-aside" style="gap:16px;">
        <h2 style="margin:0;font-size:1.08rem;">Thiết lập bài thi</h2>

        <div class="field">
          <label for="bp-quiz-title">Tên bộ đề trắc nghiệm</label>
          <input id="bp-quiz-title" class="input" type="text" value="${escapeHtml(f.title)}" maxlength="160" />
        </div>

        <div class="field">
          <label>Cách chia bộ đề</label>
          <div class="preset-row" style="gap:6px;">
            <button
              type="button"
              class="preset-chip ${!isPerTopic ? "active" : ""}"
              data-action="set-batch-mode"
              data-mode="mixed"
              style="flex:1;justify-content:center;"
            >
              ${icon("shuffle", 14)} Trộn đều các chương
            </button>
            <button
              type="button"
              class="preset-chip ${isPerTopic ? "active" : ""}"
              data-action="set-batch-mode"
              data-mode="per_topic"
              style="flex:1;justify-content:center;"
            >
              ${icon("layers", 14)} Mỗi chương 1 đề riêng
            </button>
          </div>
        </div>

        ${
          !isPerTopic
            ? `
        <div class="field">
          <label for="bp-custom-total">Tổng số câu mỗi đề (tùy chỉnh tự do, tối đa ${maxAllowed} câu)</label>
          <div class="row">
            <input
              id="bp-custom-total"
              class="input mono"
              type="number"
              min="1"
              max="${maxAllowed}"
              value="${totalQuestions}"
              style="max-width:110px;"
            />
            <button type="button" class="btn btn-secondary btn-sm" data-action="apply-custom-total">Áp dụng chia đều</button>
          </div>
          <span class="text-xs muted">Nhập bất kỳ số câu nào (vd: 25, 40, 86...) rồi nhấn Enter — hệ thống tự phân bổ đều theo các chương đang bật.</span>
        </div>

        <div class="field">
          <label for="bp-num-sets">Số lượng bộ đề muốn tạo (không trùng câu hỏi)</label>
          <div class="row">
            <input id="bp-num-sets" class="input mono" type="number" min="1" max="${maxSetsAllowed}" value="${numSets}" style="max-width:96px;" />
            <div class="preset-row">
              ${(isBank ? [1, 5, 10, 15] : [1, 2, 3, 5])
                .filter((n) => n <= maxSetsAllowed)
                .map(
                  (n) =>
                    `<button type="button" class="preset-chip ${numSets === n ? "active" : ""}" data-action="set-num-sets" data-sets="${n}">${n} đề</button>`
                )
                .join("")}
            </div>
          </div>
          ${
            numSets > 1
              ? `
              <div class="alert-box ${bankInsufficient ? "alert-warning" : "alert-info"}" style="padding:10px 12px;margin-top:4px;">
                ${icon(bankInsufficient ? "alert" : "layers", 16)}
                <div class="col text-xs" style="gap:6px;">
                  <div>
                    <strong>${numSets} đề × ${totalQuestions} câu = ${grandTotalNeeded} câu</strong> hoàn toàn không trùng nhau.
                    ${
                      isBank
                        ? bankInsufficient
                          ? `<br/><span style="color:var(--danger);font-weight:700;">Vượt quá ngân hàng (${bp.question_bank_count} câu)! Tối đa ${maxPerSetForBank} câu/đề cho ${numSets} đề.</span>`
                          : `<br/>Ngân hàng có sẵn <strong>${bp.question_bank_count} câu</strong> — đủ để tách 0% trùng lặp!`
                        : ""
                    }
                  </div>
                  ${
                    isBank
                      ? `<div><button type="button" class="btn btn-soft btn-sm" data-action="scale-total" data-total="${maxPerSetForBank}">Chia tối đa mỗi đề (${maxPerSetForBank} câu/đề)</button></div>`
                      : ""
                  }
                </div>
              </div>
            `
              : ""
          }
        </div>
            `
            : `
        <div class="alert-box ${bankInsufficient ? "alert-warning" : "alert-success"}" style="padding:11px 13px;">
          ${icon("layers", 16)}
          <div class="col text-xs" style="gap:6px;flex:1;">
            <div>
              <strong>Tách riêng ${enabledTopics.length} đề tương ứng ${enabledTopics.length} chương đang bật</strong> (tổng ${grandTotalNeeded} câu, mỗi đề chỉ chứa câu của đúng chương đó).
            </div>
            <div class="muted" style="line-height:1.5;">
              ${enabledTopics
                .slice(0, 8)
                .map((t) => `${escapeHtml(t.title.slice(0, 34))}${t.title.length > 34 ? "…" : ""}: <strong>${t.question_count} câu</strong>`)
                .join(" · ")}${enabledTopics.length > 8 ? ` · +${enabledTopics.length - 8} chương khác` : ""}
            </div>
            ${
              isBank
                ? `<div><button type="button" class="btn btn-soft btn-sm" data-action="fill-all-per-topic">Lấy toàn bộ câu sẵn có của từng chương</button></div>`
                : ""
            }
          </div>
        </div>
            `
        }

        ${
          showBatchFolderToggle
            ? `
            <div class="col" style="gap:6px;">
              <label class="row text-xs" style="cursor:pointer;">
                <input type="checkbox" id="bp-create-new-folder" ${f.createNewFolder ? "checked" : ""} style="width:16px;height:16px;accent-color:var(--primary);" />
                Tự tạo thư mục mới để gom trọn bộ ${numSets} đề này
              </label>
              ${
                f.createNewFolder
                  ? `<input id="bp-new-folder-name" class="input" type="text" value="${escapeHtml(f.newFolderName)}" placeholder="Tên thư mục mới..." maxlength="80" />`
                  : ""
              }
            </div>
          `
            : ""
        }

        <div class="field" ${showBatchFolderToggle && f.createNewFolder ? 'style="opacity:0.5;pointer-events:none;"' : ""}>
          <label for="bp-folder-select">Lưu vào thư mục</label>
          <select id="bp-folder-select" class="select">${folderOptions}</select>
        </div>

        <div class="field">
          <label for="bp-duration">Thời gian làm bài (phút)</label>
          <div class="row">
            <input id="bp-duration" class="input mono" type="number" min="1" max="240" value="${f.durationMinutes}" style="max-width:110px;" />
            <div class="preset-row">
              ${[10, 15, 30, 45, 60]
                .map(
                  (m) =>
                    `<button type="button" class="preset-chip ${f.durationMinutes === m ? "active" : ""}" data-action="set-duration" data-min="${m}">${m}p</button>`
                )
                .join("")}
            </div>
          </div>
        </div>

        <div class="field">
          <label>Tỷ lệ mức độ câu hỏi (%)</label>
          <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;">
            <div class="field">
              <span class="text-xs" style="color:var(--success);font-weight:700;">Nhận biết</span>
              <input id="diff-easy" class="input mono" type="number" min="0" max="100" value="${f.difficultyMix.easy}" />
            </div>
            <div class="field">
              <span class="text-xs" style="color:var(--info);font-weight:700;">Thông hiểu</span>
              <input id="diff-medium" class="input mono" type="number" min="0" max="100" value="${f.difficultyMix.medium}" />
            </div>
            <div class="field">
              <span class="text-xs" style="color:var(--warning);font-weight:700;">Vận dụng</span>
              <input id="diff-hard" class="input mono" type="number" min="0" max="100" value="${f.difficultyMix.hard}" />
            </div>
          </div>
        </div>

        <div class="field">
          <label for="bp-custom-notes">Ghi chú thêm cho AI (tùy chọn)</label>
          <textarea
            id="bp-custom-notes"
            class="textarea"
            placeholder="Ví dụ: Tập trung nhiều câu hỏi tình huống thực tế, giải thích ngắn gọn..."
          >${escapeHtml(f.customInstructions)}</textarea>
        </div>

        <button
          class="btn btn-primary btn-lg w-full"
          id="generate-quiz-btn"
          data-action="generate-quiz"
          ${totalQuestions <= 0 || overPerQuizCap || bankInsufficient || state.isGenerating ? "disabled" : ""}
        >
          ${
            state.isGenerating
              ? `<span class="spinner spinner-sm"></span> Đang tạo ${isPerTopic ? `${numSets} đề theo từng chương (${grandTotalNeeded} câu)` : numSets > 1 ? `bộ ${numSets} đề (${grandTotalNeeded} câu)` : `${totalQuestions} câu hỏi`}...`
              : isPerTopic
              ? `${icon("layers", 18)} Tạo ${numSets} đề riêng theo ${numSets} chương (${grandTotalNeeded} câu)`
              : numSets > 1
              ? `${icon("layers", 18)} Tạo bộ ${numSets} đề không trùng câu (${grandTotalNeeded} câu)`
              : `${icon("sparkles", 18)} Tạo đề (${totalQuestions} câu · ${f.durationMinutes}p)`
          }
        </button>
      </aside>
    </div>
  `;
}

// ============================================================================
// View 4: Quiz Detail Launchpad (Pre-Exam, History, Share & Clone)
// ============================================================================

function renderQuizLaunchpad() {
  const q = state.activeQuiz;
  const isOwner = q.user_id === state.user.id;
  const activeAttempt = state.activeQuizAttempts.find((a) => a.status === "in_progress" && a.remaining_seconds > 0);
  const submitted = state.activeQuizAttempts.filter((a) => a.status === "submitted");

  // Summarize topics inside the generated quiz
  const topicCounts = new Map();
  for (const item of q.questions || []) {
    const key = item.topic_title || "Kiến thức chung";
    topicCounts.set(key, (topicCounts.get(key) || 0) + 1);
  }

  return `
    <div class="row-between">
      ${
        isGuest()
          ? state.sharedFolderCode
            ? `<button class="btn btn-ghost btn-sm" data-action="back-shared-folder">${icon("arrowLeft", 16)} Về danh sách đề được chia sẻ</button>`
            : `<button class="btn btn-ghost btn-sm" data-action="go-free-access">${icon("arrowLeft", 16)} Về Thư viện Miễn phí</button>`
          : `<button class="btn btn-ghost btn-sm" data-action="go-home">${icon("arrowLeft", 16)} Về thư mục</button>`
      }
      <div class="row">
        ${
          isOwner && !isGuest()
            ? `<button class="btn btn-secondary btn-sm" data-action="share-quiz" data-id="${escapeHtml(q.id)}">${icon("share", 15)} ${q.is_shared ? "Quản lý chia sẻ" : "Chia sẻ link"}</button>`
            : !isGuest() && q.share_code
            ? `<button class="btn btn-secondary btn-sm" data-action="clone-shared" data-code="${escapeHtml(q.share_code)}">${icon("folderPlus", 15)} Lưu bản sao vào thư mục tôi</button>`
            : ""
        }
      </div>
    </div>

    <div class="card card-padded col" style="gap:18px;">
      <div>
        <div class="quiz-meta-row" style="margin-bottom:8px;">
          <span class="badge badge-primary">${q.questions.length} câu hỏi</span>
          <span class="badge badge-neutral">${icon("clock", 13)} ${q.duration_minutes} phút</span>
          ${q.owner_name ? `<span class="badge badge-neutral">${icon("user", 13)} ${escapeHtml(q.owner_name)}</span>` : ""}
          ${q.is_shared ? `<span class="badge badge-info">${icon("share", 13)} Đang chia sẻ công khai</span>` : ""}
        </div>
        <h1 class="page-title">${escapeHtml(q.title)}</h1>
        ${q.description ? `<p class="page-subtitle">${escapeHtml(q.description)}</p>` : ""}
      </div>

      ${
        topicCounts.size > 0
          ? `
          <div class="col" style="gap:8px;">
            <strong class="text-sm">Bố cục kiến thức trong đề:</strong>
            <div class="concept-chips">
              ${Array.from(topicCounts.entries())
                .map(([name, cnt]) => `<span class="badge badge-neutral">${escapeHtml(name)} (${cnt} câu)</span>`)
                .join("")}
            </div>
          </div>
        `
          : ""
      }

      ${(() => {
        if (!isOwner || isGuest()) return "";
        const totalQ = (q.questions || []).length;
        const missingQ = (q.questions || []).filter((item) => isGenericExplanation(item.explanation)).length;
        const detailedQ = totalQ - missingQ;
        const folderObj = state.folders.find((f) => f.id === q.folder_id);
        const refCount = folderObj ? Number(folderObj.reference_count || 0) : 0;
        return `
          <div class="ai-explain-panel">
            <div class="row-between" style="flex-wrap:wrap;gap:10px;">
              <div class="row" style="flex-wrap:wrap;gap:8px;">
                <strong class="text-sm">${icon("sparkles", 15)} Lời giải chi tiết AI</strong>
                <span class="badge ${missingQ === 0 ? "badge-success" : "badge-warning"} mono">${detailedQ}/${totalQ} câu đã có lời giải sâu</span>
                ${
                  refCount > 0
                    ? `<span class="badge badge-info">${icon("bookOpen", 13)} Đối chiếu ${refCount} giáo trình tham khảo</span>`
                    : `<span class="badge badge-neutral">Chưa gắn giáo trình tham khảo</span>`
                }
              </div>
              <div class="row" style="flex-wrap:wrap;gap:8px;">
                ${
                  folderObj
                    ? `<button class="btn btn-secondary btn-sm" data-action="manage-folder-refs" data-id="${escapeHtml(folderObj.id)}">
                        ${icon("bookOpen", 14)} ${refCount > 0 ? "Quản lý giáo trình" : "Gắn giáo trình tham khảo"}
                      </button>`
                    : ""
                }
                ${
                  missingQ > 0
                    ? `<button class="btn btn-primary btn-sm" id="batch-explain-btn" data-action="explain-quiz-all" data-id="${escapeHtml(q.id)}" data-only-missing="1" ${state.isBatchExplaining ? "disabled" : ""}>
                        ${state.isBatchExplaining ? `<span class="spinner spinner-sm"></span> Đang tạo lời giải AI...` : `${icon("sparkles", 14)} Tạo sẵn lời giải AI (${missingQ} câu)`}
                      </button>`
                    : `<button class="btn btn-soft btn-sm" id="batch-explain-btn" data-action="explain-quiz-all" data-id="${escapeHtml(q.id)}" data-only-missing="0" ${state.isBatchExplaining ? "disabled" : ""}>
                        ${state.isBatchExplaining ? `<span class="spinner spinner-sm"></span> Đang viết lại lời giải...` : `${icon("sparkles", 14)} Viết lại toàn bộ bằng AI`}
                      </button>`
                }
              </div>
            </div>
            <div class="text-xs muted">
              AI giải thích tập trung, chính xác <strong>vì sao đáp án đúng là chính xác</strong> (đối chiếu giáo trình nếu đã gắn) rồi lưu vĩnh viễn lên đám mây — khách vào link chia sẻ xem được ngay lập tức mà không tốn API Key của bạn.
            </div>
          </div>
        `;
      })()}

      ${
        activeAttempt
          ? `
          <div class="alert-box alert-warning">
            ${icon(activeAttempt.mode === "practice" ? "bookOpen" : "clock", 18)}
            <div class="row-between" style="flex:1;">
              <div>
                <strong>Bạn có một phiên ${activeAttempt.mode === "practice" ? "Ôn luyện nhanh" : "Thi thử"} đang dở dang!</strong>
                <div class="text-xs">
                  Đã chọn ${Object.keys(activeAttempt.answers || {}).length}/${activeAttempt.question_order.length} câu
                  ${activeAttempt.mode === "practice" ? " · Không giới hạn thời gian" : ` · Còn lại <span class="mono">${formatTimer(activeAttempt.remaining_seconds)}</span>`}
                </div>
              </div>
              <button class="btn btn-primary btn-sm" data-action="resume-active-attempt" data-aid="${escapeHtml(activeAttempt.id)}">
                ${icon("play", 15)} Tiếp tục ngay
              </button>
            </div>
          </div>
        `
          : ""
      }

      <div style="border-top:1px solid var(--border);padding-top:16px;" class="col">
        <strong class="text-sm">Chọn chế độ làm bài:</strong>
        <div class="mode-cards" role="radiogroup" aria-label="Chế độ làm bài">
          <button type="button" class="mode-card ${state.launchOpts.mode === "exam" ? "active" : ""}" data-action="select-launch-mode" data-mode="exam" role="radio" aria-checked="${state.launchOpts.mode === "exam"}">
            <span class="mode-card-title">${icon("clock", 17)} Thi thử tính giờ</span>
            <span class="mode-card-desc">Đồng hồ đếm ngược như thi thật, ẩn đáp án trong lúc làm, nộp bài mới chấm điểm và phân tích.</span>
          </button>
          <button type="button" class="mode-card ${state.launchOpts.mode === "practice" ? "active" : ""}" data-action="select-launch-mode" data-mode="practice" role="radio" aria-checked="${state.launchOpts.mode === "practice"}">
            <span class="mode-card-title">${icon("sparkles", 17)} Ôn luyện nhanh</span>
            <span class="mode-card-desc">Không giới hạn thời gian — chọn đáp án là hiện đúng/sai và giải thích ngay lập tức để học thuộc nhanh.</span>
          </button>
        </div>

        <div class="row" style="flex-wrap:wrap;gap:18px;margin-top:4px;">
          <label class="row text-sm" style="cursor:pointer;">
            <input type="checkbox" id="opt-shuffle-q" ${state.launchOpts.shuffleQuestions ? "checked" : ""} style="width:17px;height:17px;accent-color:var(--primary);" />
            Xáo trộn thứ tự câu hỏi
          </label>
          <label class="row text-sm" style="cursor:pointer;">
            <input type="checkbox" id="opt-shuffle-o" ${state.launchOpts.shuffleOptions ? "checked" : ""} style="width:17px;height:17px;accent-color:var(--primary);" />
            Xáo trộn đáp án A/B/C/D
          </label>
          ${
            state.launchOpts.mode === "exam"
              ? `
              <label class="row text-sm">
                Thời gian (phút):
                <input id="opt-custom-duration" type="number" min="1" max="240" value="${state.launchOpts.customDuration}" class="input mono" style="width:86px;min-height:36px;padding:4px 10px;" />
              </label>
            `
              : `<span class="badge badge-success">${icon("checkCircle", 13)} Không giới hạn thời gian</span>`
          }
        </div>

        <div class="row" style="margin-top:6px;flex-wrap:wrap;">
          <button class="btn btn-primary btn-lg" data-action="start-new-exam">
            ${icon("play", 18)} ${state.launchOpts.mode === "practice" ? "Bắt đầu Ôn luyện nhanh" : activeAttempt ? "Bắt đầu lượt thi thử mới" : "Bắt đầu làm bài thi"}
          </button>
          ${
            submitted.length > 0 || activeAttempt
              ? `<button class="btn btn-soft btn-lg" data-action="open-mistakes" data-scope-quiz="${escapeHtml(q.id)}">
                  ${icon("xCircle", 17)} Tổng hợp &amp; làm lại câu sai đề này
                </button>`
              : ""
          }
        </div>
      </div>
    </div>

    ${
      submitted.length > 0
        ? `
        <div class="card card-padded col" style="gap:12px;">
          <h2 style="margin:0;font-size:1.05rem;">Lịch sử làm bài của bạn (${submitted.length} lần)</h2>
          <div class="col" style="gap:8px;">
            ${submitted
              .map(
                (a) => `
              <div class="file-item">
                <div class="row">
                  <span class="badge ${a.score_percent >= 80 ? "badge-success" : a.score_percent >= 50 ? "badge-warning" : "badge-danger"} mono">
                    ${a.score_correct}/${a.score_total} (${a.score_percent}%)
                  </span>
                  <span class="text-sm muted">Nộp lúc ${formatShortDate(a.submitted_at || a.updated_at)}</span>
                </div>
                <button class="btn btn-secondary btn-sm" data-action="view-result" data-aid="${escapeHtml(a.id)}">
                  Xem chi tiết &amp; giải thích
                </button>
              </div>
            `
              )
              .join("")}
          </div>
        </div>
      `
        : ""
    }
  `;
}

// ============================================================================
// View 5: Interactive Exam Player (Cloud Auto-Save, Keyboard Shortcuts, Timer)
// ============================================================================

function renderExamQuestionCardInner() {
  const quiz = state.examQuiz;
  const attempt = state.examAttempt;
  const isPractice = attempt.mode === "practice";
  const qMap = Object.fromEntries((quiz.questions || []).map((q) => [q.id, q]));
  const order = attempt.question_order || [];
  const currentQId = order[state.examIndex];
  const currentQ = qMap[currentQId];
  if (!currentQ) return `<p>Không tìm thấy câu hỏi.</p>`;

  const optionOrder = (attempt.option_orders && attempt.option_orders[currentQId]) || currentQ.options.map((_, i) => i);
  const chosenOriginalIdx = attempt.answers[currentQId];
  const hasAnsweredCurrent = chosenOriginalIdx !== undefined;
  const isCurrentCorrect = hasAnsweredCurrent && Number(chosenOriginalIdx) === Number(currentQ.correct_index);
  const isFlagged = (attempt.flagged || []).includes(currentQId);
  const diff = DIFF_LABELS[currentQ.difficulty] || DIFF_LABELS.medium;

  return `
    <div class="row-between">
      <div class="row" style="flex-wrap:wrap;gap:8px;">
        <span class="badge badge-primary mono">Câu ${state.examIndex + 1} / ${order.length}</span>
        <span class="badge badge-neutral">${escapeHtml(currentQ.topic_title)}</span>
        <span class="badge ${diff.cls}">${diff.text}</span>
      </div>
      <button class="btn ${isFlagged ? "btn-soft" : "btn-ghost"} btn-sm" data-action="toggle-flag" data-qid="${escapeHtml(currentQId)}">
        ${icon("flag", 15)} ${isFlagged ? "Đã đánh dấu" : "Đánh dấu xem lại"}
      </button>
    </div>

    <div class="question-text">${renderRichText(currentQ.question)}</div>

    <div class="option-list" role="radiogroup" aria-label="Các phương án trả lời">
      ${optionOrder
        .map((origIdx, displayIdx) => {
          const selected = chosenOriginalIdx === origIdx;
          const isRightOpt = origIdx === Number(currentQ.correct_index);
          let extraCls = "";
          let statusBadge = "";
          if (isPractice && hasAnsweredCurrent) {
            extraCls = "locked";
            if (isRightOpt) {
              extraCls += " practice-correct";
              statusBadge = `<span class="badge badge-success">${icon("checkCircle", 13)} Đáp án đúng</span>`;
            } else if (selected) {
              extraCls += " practice-wrong";
              statusBadge = `<span class="badge badge-danger">${icon("xCircle", 13)} Chưa đúng</span>`;
            }
          } else if (selected) {
            extraCls = "selected";
          }
          return `
            <button
              type="button"
              class="option-btn ${extraCls}"
              role="radio"
              aria-checked="${selected}"
              data-action="pick-option"
              data-qid="${escapeHtml(currentQId)}"
              data-orig="${origIdx}"
              ${isPractice && hasAnsweredCurrent ? 'data-locked="1"' : ""}
            >
              <span class="option-letter">${LETTERS[displayIdx] || displayIdx + 1}</span>
              <span style="flex:1;min-width:0;">${renderRichText(currentQ.options[origIdx])}</span>
              ${statusBadge}
            </button>
          `;
        })
        .join("")}
    </div>

    ${
      isPractice && hasAnsweredCurrent
        ? (() => {
            const canUseAiExplain = !isGuest() && !quiz.is_mistake_drill && state.user && quiz.user_id === state.user.id;
            const isGeneric = isGenericExplanation(currentQ.explanation);
            const isExplainingNow = Boolean(state.explainingQuestionIds[currentQId]);
            return `
            <div class="explanation-box" style="border-left-color:${isCurrentCorrect ? "var(--success)" : "var(--danger)"};">
              <div style="font-weight:700;color:${isCurrentCorrect ? "var(--success)" : "var(--danger)"};">
                ${isCurrentCorrect ? "Chính xác! Bạn đã chọn đúng đáp án." : "Chưa chính xác! Hãy xem đáp án đúng màu xanh phía trên."}
              </div>
              ${
                currentQ.explanation
                  ? `<div class="explanation-body">${isGeneric ? "<strong>Giải thích:</strong> " : ""}${renderRichText(currentQ.explanation)}</div>`
                  : ""
              }
              <div class="explanation-footer">
                ${
                  currentQ.source_excerpt
                    ? `<div class="text-xs muted"><strong>Căn cứ tài liệu:</strong> ${escapeHtml(currentQ.source_excerpt)}</div>`
                    : `<span></span>`
                }
                ${
                  canUseAiExplain
                    ? `<button
                        type="button"
                        class="btn ${isGeneric ? "btn-soft" : "btn-ghost"} btn-sm"
                        data-action="explain-question"
                        data-quiz-id="${escapeHtml(quiz.id)}"
                        data-qid="${escapeHtml(currentQId)}"
                        data-force="${isGeneric ? "0" : "1"}"
                        ${isExplainingNow ? "disabled" : ""}
                      >
                        ${
                          isExplainingNow
                            ? `<span class="spinner spinner-sm"></span> Đang phân tích AI...`
                            : `${icon("sparkles", 14)} ${isGeneric ? "Giải thích chi tiết bằng AI" : "Phân tích lại với AI"}`
                        }
                      </button>`
                    : ""
                }
              </div>
            </div>
          `;
          })()
        : ""
    }

    <div class="col" style="gap:10px;padding-top:12px;border-top:1px solid var(--border);">
      <div class="row-between exam-nav-actions">
        <button class="btn btn-secondary" data-action="prev-question" ${state.examIndex <= 0 ? "disabled" : ""}>
          ${icon("arrowLeft", 16)} Câu trước
        </button>
        ${
          state.examIndex < order.length - 1
            ? `<button class="btn btn-primary" data-action="next-question">Câu tiếp ${icon("arrowRight", 16)}</button>`
            : `<button class="btn btn-success" data-action="confirm-submit-exam">${icon("checkCircle", 16)} ${isPractice ? "Hoàn tất & Xem tổng kết" : "Hoàn tất & Nộp bài"}</button>`
        }
      </div>
      <span class="text-xs muted hide-xs" style="text-align:center;">Phím tắt: A–D hoặc 1–4 để chọn · ← / → để chuyển câu · F để đánh dấu</span>
    </div>
  `;
}

function renderExamPlayer() {
  const quiz = state.examQuiz;
  const attempt = state.examAttempt;
  const isPractice = attempt.mode === "practice";
  const qMap = Object.fromEntries((quiz.questions || []).map((q) => [q.id, q]));
  const order = attempt.question_order || [];
  const answeredCount = Object.keys(attempt.answers || {}).length;

  let liveCorrect = 0;
  let liveWrong = 0;
  if (isPractice) {
    for (const [qid, ansIdx] of Object.entries(attempt.answers || {})) {
      const qItem = qMap[qid];
      if (!qItem) continue;
      if (Number(ansIdx) === Number(qItem.correct_index)) liveCorrect += 1;
      else liveWrong += 1;
    }
  }

  const timerClass =
    state.examRemaining <= 60 ? "danger" : state.examRemaining <= 180 ? "warning" : "";

  const syncLabel =
    state.examSyncState === "saving"
      ? "Đang đồng bộ..."
      : state.examSyncState === "error"
      ? "Lỗi mạng (đang thử lại)"
      : "Đã lưu đám mây";

  return `
    <div class="exam-header-bar">
      <div class="row exam-header-left" style="min-width:0;">
        <button class="btn btn-ghost btn-sm" data-action="exit-exam" title="Thoát (tiến độ vẫn được tự động lưu)">
          ${icon("arrowLeft", 16)} <span class="hide-xs">Lưu &amp; </span>Thoát
        </button>
        <strong class="exam-title-text">${escapeHtml(quiz.title)}</strong>
      </div>
      <div class="row exam-header-right" style="flex-wrap:wrap;">
        <span class="badge badge-neutral hide-xs" id="exam-sync-badge">${icon("cloud", 13)} ${syncLabel}</span>
        ${
          isPractice
            ? `
            <span class="badge badge-primary hide-xs">${icon("sparkles", 13)} Ôn luyện nhanh</span>
            <span class="badge badge-success mono" id="exam-live-correct">Đúng: ${liveCorrect}</span>
            <span class="badge badge-danger mono" id="exam-live-wrong">Sai: ${liveWrong}</span>
          `
            : `
            <div class="timer-pill ${timerClass}" aria-label="Thời gian còn lại">
              ${icon("clock", 17)}
              <span id="live-exam-timer">${formatTimer(state.examRemaining)}</span>
            </div>
          `
        }
        <button class="btn btn-success" data-action="confirm-submit-exam" ${state.examSubmitting ? "disabled" : ""}>
          ${icon("checkCircle", 17)} ${isPractice ? "Tổng kết" : "Nộp bài"}
        </button>
      </div>
    </div>

    <div class="exam-layout">
      <!-- Current Question (Targeted in-place DOM updates for 60fps smoothness!) -->
      <section class="card question-card" id="exam-question-card">
        ${renderExamQuestionCardInner()}
      </section>

      <!-- Question Navigator -->
      <aside class="card card-padded col sticky-aside exam-nav-card" style="gap:14px;">
        <div class="row-between">
          <strong class="text-sm">Danh sách câu hỏi</strong>
          <span class="badge badge-primary mono" id="exam-answered-count">${answeredCount}/${order.length}</span>
        </div>

        <div class="nav-grid">
          ${order
            .map((qid, idx) => {
              const ans = attempt.answers[qid] !== undefined;
              const flg = (attempt.flagged || []).includes(qid);
              const cur = idx === state.examIndex;
              let cellState = "";
              if (ans) {
                if (isPractice) {
                  const qItem = qMap[qid];
                  cellState = qItem && Number(attempt.answers[qid]) === Number(qItem.correct_index) ? "correct" : "wrong";
                } else {
                  cellState = "answered";
                }
              }
              return `
                <button
                  type="button"
                  class="nav-cell ${cellState} ${flg ? "flagged" : ""} ${cur ? "current" : ""}"
                  data-action="jump-question"
                  data-idx="${idx}"
                  aria-label="Câu ${idx + 1}${ans ? ", đã chọn" : ""}${flg ? ", đã đánh dấu" : ""}"
                >
                  ${idx + 1}
                </button>
              `;
            })
            .join("")}
        </div>

        <div class="col text-xs muted" style="gap:5px;border-top:1px solid var(--border);padding-top:10px;">
          ${
            isPractice
              ? `
              <span class="row" style="gap:6px;"><span class="folder-dot" style="background:var(--success);"></span> Trả lời đúng</span>
              <span class="row" style="gap:6px;"><span class="folder-dot" style="background:var(--danger);"></span> Trả lời sai</span>
            `
              : `<span class="row" style="gap:6px;"><span class="folder-dot" style="background:var(--primary);"></span> Đã chọn đáp án</span>`
          }
          <span class="row" style="gap:6px;"><span class="folder-dot" style="background:#f59e0b;"></span> Đã đánh dấu xem lại</span>
          <span>Mỗi lần chọn đều tự động lưu lên đám mây — tải lại trang (F5) không mất bài.</span>
        </div>
      </aside>
    </div>
  `;
}

// ============================================================================
// View 6: Result Analytics & Deep Review
// ============================================================================

function renderResultView() {
  const { attempt, quiz, topic_breakdown } = state.resultData;
  const qMap = Object.fromEntries((quiz.questions || []).map((q) => [q.id, q]));
  const order = attempt.question_order || [];
  const ringClass = attempt.score_percent >= 80 ? "high" : attempt.score_percent >= 50 ? "mid" : "low";
  const verdict =
    attempt.score_percent >= 85
      ? "Xuất sắc! Bạn nắm rất vững nội dung tài liệu."
      : attempt.score_percent >= 65
      ? "Khá tốt! Hãy xem lại các câu sai để đạt điểm tuyệt đối."
      : "Cần ôn tập thêm các chủ đề có tỷ lệ đúng thấp bên dưới.";

  const wrongIds = order.filter((qid) => {
    const q = qMap[qid];
    if (!q) return false;
    const chosen = attempt.answers[qid];
    return chosen === undefined || Number(chosen) !== Number(q.correct_index);
  });

  const filteredOrder = order.filter((qid) => {
    const q = qMap[qid];
    if (!q) return false;
    const chosen = attempt.answers[qid];
    const isCorrect = chosen !== undefined && Number(chosen) === Number(q.correct_index);
    const isFlagged = (attempt.flagged || []).includes(qid);
    if (state.reviewFilter === "wrong") return !isCorrect;
    if (state.reviewFilter === "correct") return isCorrect;
    if (state.reviewFilter === "flagged") return isFlagged;
    return true;
  });

  const isDrill = Boolean(quiz && quiz.is_mistake_drill);

  return `
    <div class="row-between">
      ${
        isDrill
          ? `<button class="btn btn-ghost btn-sm" data-action="back-to-mistakes">${icon("arrowLeft", 16)} Về Tổng hợp câu sai</button>`
          : `<button class="btn btn-ghost btn-sm" data-action="open-quiz" data-id="${escapeHtml(quiz.id)}">${icon("arrowLeft", 16)} Về trang bộ đề</button>`
      }
      ${
        isGuest()
          ? state.sharedFolderCode
            ? `<button class="btn btn-ghost btn-sm" data-action="back-shared-folder">Về danh sách đề được chia sẻ</button>`
            : `<button class="btn btn-ghost btn-sm" data-action="go-free-access">Về Thư viện Miễn phí</button>`
          : `<button class="btn btn-ghost btn-sm" data-action="go-home">Về thư mục</button>`
      }
    </div>

    <div class="card result-hero">
      <div class="score-ring ${ringClass}">
        <span class="score-big">${attempt.score_percent}%</span>
        <span class="score-sub">${attempt.score_correct}/${attempt.score_total} câu</span>
      </div>
      <div class="col" style="gap:10px;">
        <div>
          <h1 class="page-title" style="font-size:1.35rem;">${escapeHtml(quiz.title)}</h1>
          <p class="page-subtitle">
            ${
              isDrill
                ? `Bạn đã khắc phục đúng ${attempt.score_correct}/${attempt.score_total} câu sai trong lượt ôn tập này!`
                : verdict
            }
          </p>
        </div>
        <div class="row" style="flex-wrap:wrap;">
          ${
            isDrill
              ? `
              <button class="btn btn-primary" data-action="back-to-mistakes">
                ${icon("checkCircle", 16)} Xem lại danh sách câu sai còn lại
              </button>
              ${
                wrongIds.length > 0
                  ? `<button class="btn btn-soft" data-action="retake-drill-wrong">${icon("alert", 16)} Làm lại ngay ${wrongIds.length} câu vẫn sai</button>`
                  : ""
              }
            `
              : `
              <button class="btn btn-primary" data-action="retake-all" data-qid="${escapeHtml(quiz.id)}">
                ${icon("clock", 16)} Thi thử lại
              </button>
              <button class="btn btn-secondary" data-action="retake-practice" data-qid="${escapeHtml(quiz.id)}">
                ${icon("sparkles", 16)} Ôn luyện nhanh lại
              </button>
              <button class="btn btn-secondary" data-action="retake-shuffle" data-qid="${escapeHtml(quiz.id)}">
                ${icon("shuffle", 16)} Trộn câu &amp; thi lại
              </button>
              ${
                wrongIds.length > 0
                  ? `<button class="btn btn-soft" data-action="retake-wrong" data-qid="${escapeHtml(quiz.id)}">${icon("alert", 16)} Ôn nhanh ${wrongIds.length} câu sai</button>`
                  : ""
              }
            `
          }
        </div>
      </div>
    </div>

    <!-- Topic Mastery Breakdown -->
    <section class="card card-padded col" style="gap:12px;">
      <h2 style="margin:0;font-size:1.05rem;">Phân tích mức độ nắm vững theo từng chủ đề</h2>
      <div class="col" style="gap:12px;">
        ${(topic_breakdown || [])
          .map(
            (tb) => `
          <div class="topic-bar-row">
            <div class="row-between text-sm">
              <strong>${escapeHtml(tb.topic_title)}</strong>
              <span class="mono">${tb.correct}/${tb.total} (${tb.percent}%)</span>
            </div>
            <div class="topic-bar-track">
              <div class="topic-bar-fill" style="width:${tb.percent}%;background:${tb.percent >= 80 ? "var(--success)" : tb.percent >= 50 ? "var(--primary)" : "var(--danger)"};"></div>
            </div>
          </div>
        `
          )
          .join("")}
      </div>
    </section>

    <!-- Detailed Question-by-Question Review -->
    <section class="col" style="gap:14px;">
      <div class="row-between">
        <h2 style="margin:0;font-size:1.1rem;">Xem lại chi tiết đáp án &amp; giải thích</h2>
        <div class="preset-row">
          ${[
            ["all", `Tất cả (${order.length})`],
            ["wrong", `Câu sai (${wrongIds.length})`],
            ["correct", `Câu đúng (${order.length - wrongIds.length})`],
            ["flagged", `Đã đánh dấu (${(attempt.flagged || []).length})`],
          ]
            .map(
              ([key, label]) =>
                `<button class="preset-chip ${state.reviewFilter === key ? "active" : ""}" data-action="review-filter" data-filter="${key}">${label}</button>`
            )
            .join("")}
        </div>
      </div>

      ${
        filteredOrder.length === 0
          ? `<div class="card card-padded muted text-sm">Không có câu hỏi nào thuộc bộ lọc này.</div>`
          : filteredOrder
              .map((qid) => {
                const q = qMap[qid];
                const idx = order.indexOf(qid);
                const chosen = attempt.answers[qid];
                const isCorrect = chosen !== undefined && Number(chosen) === Number(q.correct_index);
                const optOrder = (attempt.option_orders && attempt.option_orders[qid]) || q.options.map((_, i) => i);

                return `
                  <article class="card card-padded col review-card" style="gap:12px;">
                    <div class="row-between">
                      <div class="row" style="flex-wrap:wrap;gap:8px;">
                        <span class="badge ${isCorrect ? "badge-success" : "badge-danger"}">
                          ${icon(isCorrect ? "checkCircle" : "xCircle", 14)} Câu ${idx + 1}: ${isCorrect ? "Đúng" : chosen === undefined ? "Chưa chọn" : "Sai"}
                        </span>
                        <span class="badge badge-neutral">${escapeHtml(q.topic_title)}</span>
                      </div>
                    </div>

                    <div style="font-weight:700;font-size:1rem;">${renderRichText(q.question)}</div>

                    <div class="col" style="gap:8px;">
                      ${optOrder
                        .map((origIdx, dispIdx) => {
                          const isRightOpt = origIdx === q.correct_index;
                          const isUserPick = chosen !== undefined && Number(chosen) === origIdx;
                          const cls = isRightOpt ? "correct" : isUserPick && !isRightOpt ? "wrong" : "";
                          return `
                            <div class="review-option ${cls}">
                              <span class="option-letter">${LETTERS[dispIdx] || dispIdx + 1}</span>
                              <span style="flex:1;">${renderRichText(q.options[origIdx])}</span>
                              ${isRightOpt ? `<span class="badge badge-success">Đáp án đúng</span>` : ""}
                              ${isUserPick && !isRightOpt ? `<span class="badge badge-danger">Bạn đã chọn</span>` : ""}
                            </div>
                          `;
                        })
                        .join("")}
                    </div>

                    ${(() => {
                      const canUseAiExplain = !isGuest() && !quiz.is_mistake_drill && state.user && quiz.user_id === state.user.id;
                      const isGeneric = isGenericExplanation(q.explanation);
                      const isExplainingNow = Boolean(state.explainingQuestionIds[qid]);
                      if (!q.explanation && !q.source_excerpt && !canUseAiExplain) return "";
                      return `
                        <div class="explanation-box">
                          ${
                            q.explanation
                              ? `<div class="explanation-body">${isGeneric ? "<strong>Giải thích:</strong> " : ""}${renderRichText(q.explanation)}</div>`
                              : ""
                          }
                          <div class="explanation-footer">
                            ${
                              q.source_excerpt
                                ? `<div class="text-xs muted"><strong>Căn cứ tài liệu:</strong> ${escapeHtml(q.source_excerpt)}</div>`
                                : `<span></span>`
                            }
                            ${
                              canUseAiExplain
                                ? `<button
                                    type="button"
                                    class="btn ${isGeneric ? "btn-soft" : "btn-ghost"} btn-sm"
                                    data-action="explain-question"
                                    data-quiz-id="${escapeHtml(quiz.id)}"
                                    data-qid="${escapeHtml(qid)}"
                                    data-force="${isGeneric ? "0" : "1"}"
                                    ${isExplainingNow ? "disabled" : ""}
                                  >
                                    ${
                                      isExplainingNow
                                        ? `<span class="spinner spinner-sm"></span> Đang phân tích AI...`
                                        : `${icon("sparkles", 14)} ${isGeneric ? "Giải thích chi tiết bằng AI" : "Phân tích lại với AI"}`
                                    }
                                  </button>`
                                : ""
                            }
                          </div>
                        </div>
                      `;
                    })()}
                  </article>
                `;
              })
              .join("")
      }
    </section>
  `;
}

// ============================================================================
// View 7: Shared Folder (Password Unlock & Quiz List)
// ============================================================================

function renderSharedFolderView() {
  const sf = state.sharedFolderData;
  if (!sf) return `<p>Không tìm thấy thư mục được chia sẻ.</p>`;

  if (sf.locked) {
    const freeList = sf.free_quizzes || [];
    const lockedList = sf.locked_preview || [];
    return `
      <div class="col" style="gap:24px;">
        ${
          isGuest()
            ? ""
            : `<div class="row-between"><button class="btn btn-ghost btn-sm" data-action="go-home">${icon("arrowLeft", 16)} Về thư mục của tôi</button></div>`
        }

        <div class="page-header">
          <div>
            <div class="row" style="margin-bottom:6px;flex-wrap:wrap;">
              <span class="badge badge-warning">${icon("lock", 13)} Thư mục có mật khẩu</span>
              ${sf.owner_name ? `<span class="badge badge-neutral">${icon("user", 13)} ${escapeHtml(sf.owner_name)}</span>` : ""}
              <span class="badge badge-primary">Tổng ${sf.quiz_count} bộ đề</span>
              ${freeList.length > 0 ? `<span class="badge badge-success">${freeList.length} đề dùng thử miễn phí</span>` : ""}
            </div>
            <h1 class="page-title">${escapeHtml(sf.folder_name)}</h1>
            <p class="page-subtitle">
              ${
                freeList.length > 0
                  ? "Bạn có thể làm thử miễn phí các đề mở sẵn ở mục trên, sau đó nhập mật khẩu ở mục bên dưới để mở khóa toàn bộ bộ đề."
                  : `Nhập mật khẩu bên dưới để mở khóa và làm toàn bộ ${sf.quiz_count} bộ đề trong thư mục này.`
              }
            </p>
          </div>
        </div>

        ${
          freeList.length > 0
            ? `
            <!-- TOP: FREE PREVIEW QUIZZES -->
            <section class="section-block">
              <div class="section-heading-row">
                <div class="row" style="gap:10px;">
                  <h2 style="margin:0;font-size:1.15rem;">Mục Dùng thử Miễn phí (Free Access)</h2>
                  <span class="badge badge-success">${freeList.length} bộ đề mở sẵn</span>
                </div>
                <span class="text-xs muted">Vào làm thử ngay — không cần mật khẩu</span>
              </div>
              <div class="quiz-grid">
                ${freeList
                  .map(
                    (q) => `
                  <article class="quiz-card">
                    <div class="quiz-card-top">
                      <h3 class="quiz-card-title">${escapeHtml(q.title)}</h3>
                      <span class="badge badge-success">Miễn phí</span>
                    </div>
                    ${q.description ? `<p class="quiz-card-desc">${escapeHtml(q.description)}</p>` : ""}
                    <div class="quiz-meta-row">
                      <span class="badge badge-primary">${q.question_count} câu</span>
                      <span class="badge badge-neutral">${icon("clock", 12)} ${q.duration_minutes} phút</span>
                      ${q.has_active_attempt ? `<span class="badge badge-warning">Đang làm dở</span>` : ""}
                    </div>
                    ${renderQuizScoreHistoryStrip(q)}
                    <div class="quiz-card-footer">
                      <button class="btn btn-primary btn-sm" data-action="open-quiz" data-id="${escapeHtml(q.id)}">
                        ${icon("play", 15)} ${q.has_active_attempt ? "Tiếp tục làm" : "Làm thử miễn phí"}
                      </button>
                    </div>
                  </article>
                `
                  )
                  .join("")}
              </div>
            </section>
          `
            : ""
        }

        <!-- BOTTOM: PASSWORD-PROTECTED SECTION -->
        <section class="section-block" style="${freeList.length > 0 ? "border-top:1px solid var(--border);padding-top:22px;" : ""}">
          <div class="section-heading-row">
            <div class="row" style="gap:10px;">
              <h2 style="margin:0;font-size:1.15rem;">${icon("lock", 18)} Bộ đề đầy đủ (Cần mật khẩu mở khóa)</h2>
              <span class="badge badge-warning">${lockedList.length || sf.quiz_count} bộ đề đang khóa</span>
            </div>
          </div>

          <div class="card card-padded col" style="max-width:520px;gap:14px;">
            <div class="alert-box alert-info" style="margin:0;">
              ${icon("shield", 17)}
              <span>Nhập mật khẩu từ chủ thư mục để mở khóa toàn bộ ${sf.quiz_count} bộ đề bên trong.</span>
            </div>
            <form id="unlock-folder-form" class="row" style="gap:10px;flex-wrap:wrap;">
              <input id="unlock-folder-pw" class="input" style="flex:1;min-width:200px;" type="password" placeholder="Nhập mật khẩu thư mục..." required ${freeList.length === 0 ? "autofocus" : ""} />
              <button type="submit" class="btn btn-primary" id="unlock-folder-btn">
                ${icon("unlock", 17)} Mở khóa ngay
              </button>
            </form>
          </div>

          ${
            lockedList.length > 0
              ? `
              <div class="quiz-grid">
                ${lockedList
                  .map(
                    (q) => `
                  <article class="quiz-card locked-preview-card">
                    <div class="quiz-card-top">
                      <h3 class="quiz-card-title">${escapeHtml(q.title)}</h3>
                      <span class="badge badge-warning">${icon("lock", 12)} Khóa MK</span>
                    </div>
                    <div class="quiz-meta-row">
                      <span class="badge badge-primary">${q.question_count} câu</span>
                      <span class="badge badge-neutral">${icon("clock", 12)} ${q.duration_minutes} phút</span>
                    </div>
                    <div class="quiz-card-footer">
                      <button type="button" class="btn btn-secondary btn-sm" data-action="focus-unlock-pw">
                        ${icon("lock", 14)} Nhập mật khẩu để mở
                      </button>
                    </div>
                  </article>
                `
                  )
                  .join("")}
              </div>
            `
              : ""
          }
        </section>
      </div>
    `;
  }

  return `
    ${
      isGuest()
        ? ""
        : `
        <div class="row-between">
          <button class="btn btn-ghost btn-sm" data-action="go-home">${icon("arrowLeft", 16)} Về thư mục của tôi</button>
          <button class="btn btn-primary btn-sm" data-action="clone-shared-folder" data-code="${escapeHtml(sf.share_code)}">
            ${icon("folderPlus", 16)} Lưu toàn bộ thư mục về máy tôi
          </button>
        </div>
      `
    }

    <div class="page-header">
      <div>
        <div class="row" style="margin-bottom:6px;flex-wrap:wrap;">
          <span class="badge badge-info">${icon(sf.has_password ? "unlock" : "share", 13)} Thư mục được chia sẻ${sf.has_password ? " (Đã mở khóa)" : ""}</span>
          ${sf.owner_name ? `<span class="badge badge-neutral">${icon("user", 13)} ${escapeHtml(sf.owner_name)}</span>` : ""}
          <span class="badge badge-primary">${sf.quizzes.length} bộ đề</span>
        </div>
        <h1 class="page-title">${escapeHtml(sf.folder_name)}</h1>
        <p class="page-subtitle">Chọn bất kỳ bộ đề nào bên dưới để Thi thử tính giờ hoặc Ôn luyện nhanh — kết quả và câu sai của riêng bạn đều tự động lưu lên đám mây.</p>
      </div>
      <div class="row">
        <button class="btn btn-soft" data-action="open-mistakes" data-scope-share="${escapeHtml(sf.share_code)}">
          ${icon("xCircle", 16)} Tổng hợp &amp; làm lại câu sai
        </button>
      </div>
    </div>

    ${
      sf.quizzes.length === 0
        ? `<div class="empty-state"><p class="muted">Thư mục này hiện chưa có bộ đề nào.</p></div>`
        : `
        <div class="quiz-grid">
          ${sf.quizzes
            .map(
              (q) => `
            <article class="quiz-card">
              <div class="quiz-card-top">
                <h3 class="quiz-card-title">${escapeHtml(q.title)}</h3>
                ${q.is_free_preview ? `<span class="badge badge-success">Miễn phí</span>` : ""}
              </div>
              ${q.description ? `<p class="quiz-card-desc">${escapeHtml(q.description)}</p>` : ""}
              <div class="quiz-meta-row">
                <span class="badge badge-primary">${q.question_count} câu</span>
                <span class="badge badge-neutral">${icon("clock", 12)} ${q.duration_minutes} phút</span>
                ${q.has_active_attempt ? `<span class="badge badge-warning">Đang làm dở</span>` : ""}
              </div>
              ${renderQuizScoreHistoryStrip(q)}
              <div class="quiz-card-footer">
                <button class="btn btn-primary btn-sm" data-action="open-quiz" data-id="${escapeHtml(q.id)}">
                  ${icon("play", 15)} ${q.has_active_attempt ? "Tiếp tục làm" : "Mở bài thi"}
                </button>
              </div>
            </article>
          `
            )
            .join("")}
        </div>
      `
    }
  `;
}

// ============================================================================
// Actions & Modals
// ============================================================================

function openFolderModal(existing = null) {
  let selectedColor = existing ? existing.color : FOLDER_COLORS[0];
  openModal(
    `
      <div class="modal-header">
        <h3 class="modal-title">${existing ? "Chỉnh sửa thư mục" : "Tạo thư mục riêng mới"}</h3>
        <button class="btn btn-ghost btn-icon" data-close>${icon("x", 18)}</button>
      </div>
      <form id="folder-modal-form" class="col">
        <div class="field">
          <label for="folder-name-input">Tên thư mục (ví dụ: Giải tích 1, Lịch sử Đảng, Ôn thi cuối kỳ...)</label>
          <input id="folder-name-input" class="input" type="text" value="${escapeHtml(existing ? existing.name : "")}" maxlength="80" required autofocus />
        </div>
        <div class="field">
          <label>Màu đánh dấu</label>
          <div class="color-swatches">
            ${FOLDER_COLORS.map(
              (c) => `<button type="button" class="swatch-btn ${c === selectedColor ? "selected" : ""}" data-color="${c}" style="background:${c};" aria-label="Màu ${c}"></button>`
            ).join("")}
          </div>
        </div>
        <div class="modal-actions">
          <button type="button" class="btn btn-secondary" data-close>Hủy</button>
          <button type="submit" class="btn btn-primary">${existing ? "Lưu thay đổi" : "Tạo thư mục"}</button>
        </div>
      </form>
    `,
    (root) => {
      root.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", closeModal));
      root.querySelectorAll(".swatch-btn").forEach((b) => {
        b.addEventListener("click", () => {
          selectedColor = b.dataset.color;
          root.querySelectorAll(".swatch-btn").forEach((x) => x.classList.toggle("selected", x === b));
        });
      });
      root.querySelector("#folder-modal-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const name = root.querySelector("#folder-name-input").value.trim();
        if (!name) return;
        try {
          if (existing) {
            await api.updateFolder(existing.id, { name, color: selectedColor });
            showToast("Đã cập nhật thư mục!", "success");
          } else {
            const created = await api.createFolder(name, selectedColor);
            state.selectedFolderId = created.id;
            showToast(`Đã tạo thư mục "${created.name}"`, "success");
          }
          closeModal();
          await refreshWorkspaceData();
          render();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    }
  );
}

function openShareFolderModal(folder) {
  const renderModal = (f) => {
    const shareUrl = f.share_code ? `${window.location.origin}/f/${f.share_code}` : "";
    openModal(
      `
        <div class="modal-header">
          <h3 class="modal-title">Chia sẻ thư mục "${escapeHtml(f.name)}"</h3>
          <button class="btn btn-ghost btn-icon" data-close>${icon("x", 18)}</button>
        </div>
        <p class="text-sm muted" style="margin:0;">
          Chia sẻ trọn bộ <strong>${f.quiz_count} bài tập trắc nghiệm</strong> trong thư mục này bằng 1 đường link duy nhất (có thể đặt mật khẩu bảo vệ).
        </p>

        <div class="file-item">
          <div>
            <strong>Cho phép truy cập thư mục qua link</strong>
            <div class="text-xs muted">${f.is_shared ? "Đang bật chia sẻ" : "Đang riêng tư — chỉ mình bạn thấy"}</div>
          </div>
          <button class="btn ${f.is_shared ? "btn-danger-soft" : "btn-primary"} btn-sm" id="toggle-folder-share-btn">
            ${f.is_shared ? "Tắt chia sẻ" : "Bật chia sẻ ngay"}
          </button>
        </div>

        ${
          f.is_shared && shareUrl
            ? `
            <div class="field">
              <label>Link chia sẻ thư mục</label>
              <div class="row">
                <input class="input mono text-xs" readonly value="${escapeHtml(shareUrl)}" />
                <button class="btn btn-primary" id="copy-folder-url-btn">${icon("copy", 16)} Chép</button>
              </div>
            </div>

            <div class="card card-padded col" style="gap:10px;background:var(--bg-subtle);border-style:dashed;">
              <div class="row-between">
                <strong class="text-sm row" style="gap:6px;">
                  ${icon(f.has_password ? "lock" : "unlock", 16)}
                  ${f.has_password ? "Đang bảo vệ bằng mật khẩu" : "Chưa đặt mật khẩu (ai có link đều vào được)"}
                </strong>
                ${
                  f.has_password
                    ? `<button type="button" class="btn btn-ghost btn-sm" style="color:var(--danger);" id="remove-folder-pw-btn">Gỡ mật khẩu</button>`
                    : ""
                }
              </div>
              <form id="folder-password-form" class="row" style="gap:8px;">
                <input
                  id="folder-pw-input"
                  class="input"
                  type="text"
                  placeholder="${f.has_password ? "Nhập mật khẩu mới để đổi..." : "Đặt mật khẩu bảo vệ (vd: 123456)..."}"
                  maxlength="64"
                  required
                />
                <button type="submit" class="btn btn-secondary" id="save-folder-pw-btn">
                  ${f.has_password ? "Đổi MK" : "Đặt MK"}
                </button>
              </form>
              <span class="text-xs muted">Khi đổi mật khẩu hoặc tắt chia sẻ, mọi người dùng cũ sẽ phải nhập lại mật khẩu mới.</span>
            </div>

            ${(() => {
              const folderQuizzes = state.quizzes.filter((qz) => qz.folder_id === f.id);
              if (folderQuizzes.length === 0) return "";
              const freeCnt = folderQuizzes.filter((qz) => qz.is_shared).length;
              return `
                <div class="col" style="gap:8px;border-top:1px solid var(--border);padding-top:12px;">
                  <div class="row-between">
                    <strong class="text-sm">Đề dùng thử Miễn phí (Free Access)</strong>
                    <span class="badge badge-success">${freeCnt}/${folderQuizzes.length} đề mở miễn phí</span>
                  </div>
                  <span class="text-xs muted">Tích chọn các đề cho phép khách xem trước &amp; làm thử miễn phí ở mục trên — các đề không tích sẽ yêu cầu nhập mật khẩu ở mục dưới.</span>
                  <div class="col" style="gap:6px;max-height:175px;overflow-y:auto;padding-right:4px;">
                    ${folderQuizzes
                      .map(
                        (qz) => `
                      <label class="file-item" style="cursor:pointer;padding:8px 10px;">
                        <span class="row" style="gap:8px;min-width:0;flex:1;">
                          <input type="checkbox" data-folder-free-toggle="${escapeHtml(qz.id)}" ${qz.is_shared ? "checked" : ""} style="width:16px;height:16px;accent-color:var(--success);" />
                          <span style="font-size:0.86rem;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(qz.title)}</span>
                        </span>
                        <span class="badge ${qz.is_shared ? "badge-success" : "badge-neutral"}">${qz.is_shared ? "Miễn phí" : "Cần MK"}</span>
                      </label>
                    `
                      )
                      .join("")}
                  </div>
                </div>
              `;
            })()}
          `
            : ""
        }

        <div class="modal-actions">
          <button type="button" class="btn btn-secondary" data-close>Đóng</button>
        </div>
      `,
      (root) => {
        root.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", closeModal));
        root.querySelector("#copy-folder-url-btn")?.addEventListener("click", () => {
          copyText(shareUrl, "Đã sao chép link chia sẻ thư mục!");
        });
        root.querySelectorAll("[data-folder-free-toggle]").forEach((cb) =>
          cb.addEventListener("change", async () => {
            const qid = cb.dataset.folderFreeToggle;
            const nextVal = cb.checked;
            cb.disabled = true;
            try {
              const updatedQuiz = await api.updateQuiz(qid, { is_shared: nextVal });
              const localQ = state.quizzes.find((x) => x.id === qid);
              if (localQ) {
                localQ.is_shared = updatedQuiz.is_shared;
                localQ.share_code = updatedQuiz.share_code;
              }
              render();
              renderModal(f);
              showToast(
                nextVal ? `Đã đưa "${updatedQuiz.title}" vào mục Miễn phí!` : `Đã khóa "${updatedQuiz.title}" bằng mật khẩu thư mục.`,
                "success"
              );
            } catch (err) {
              cb.checked = !nextVal;
              cb.disabled = false;
              showToast(err.message, "error");
            }
          })
        );
        root.querySelector("#toggle-folder-share-btn")?.addEventListener("click", async () => {
          try {
            const updated = await api.updateFolder(f.id, { is_shared: !f.is_shared });
            await refreshWorkspaceData();
            render();
            renderModal(updated);
            showToast(updated.is_shared ? "Đã bật chia sẻ thư mục!" : "Đã tắt chia sẻ thư mục.", "success");
          } catch (err) {
            showToast(err.message, "error");
          }
        });
        root.querySelector("#folder-password-form")?.addEventListener("submit", async (e) => {
          e.preventDefault();
          const pw = root.querySelector("#folder-pw-input").value.trim();
          if (!pw) return;
          try {
            const updated = await api.updateFolder(f.id, { is_shared: true, share_password: pw });
            await refreshWorkspaceData();
            render();
            renderModal(updated);
            showToast("Đã đặt mật khẩu bảo vệ thư mục!", "success");
          } catch (err) {
            showToast(err.message, "error");
          }
        });
        root.querySelector("#remove-folder-pw-btn")?.addEventListener("click", async () => {
          try {
            const updated = await api.updateFolder(f.id, { share_password: "" });
            await refreshWorkspaceData();
            render();
            renderModal(updated);
            showToast("Đã gỡ mật khẩu — ai có link đều mở được thư mục.", "info");
          } catch (err) {
            showToast(err.message, "error");
          }
        });
      }
    );
  };
  renderModal(folder);
}

async function openShareModal(quizId) {
  let quiz;
  try {
    quiz = await api.getQuiz(quizId);
  } catch (err) {
    showToast(err.message, "error");
    return;
  }

  const renderShareBody = (q) => {
    const shareUrl = q.share_code ? `${window.location.origin}/s/${q.share_code}` : "";
    openModal(
      `
        <div class="modal-header">
          <h3 class="modal-title">Chia sẻ bài thi qua mạng</h3>
          <button class="btn btn-ghost btn-icon" data-close>${icon("x", 18)}</button>
        </div>
        <p class="text-sm muted" style="margin:0;">
          Bật chia sẻ để tạo đường dẫn công khai — bạn bè hoặc đồng nghiệp ở bất kỳ mạng nào mở link này đều có thể làm bài thi trực tiếp.
        </p>
        <div class="file-item">
          <div>
            <strong>Cho phép truy cập qua link</strong>
            <div class="text-xs muted">${q.is_shared ? "Đang bật — ai có link đều làm được bài" : "Đang riêng tư — chỉ mình bạn thấy"}</div>
          </div>
          <button class="btn ${q.is_shared ? "btn-danger-soft" : "btn-primary"} btn-sm" id="toggle-share-btn">
            ${q.is_shared ? "Tắt chia sẻ" : "Bật chia sẻ ngay"}
          </button>
        </div>
        ${
          q.is_shared && shareUrl
            ? `
            <div class="field">
              <label>Link chia sẻ bài thi</label>
              <div class="row">
                <input class="input mono text-xs" readonly value="${escapeHtml(shareUrl)}" id="share-url-input" />
                <button class="btn btn-primary" id="copy-share-url-btn">${icon("copy", 16)} Chép</button>
              </div>
            </div>
          `
            : ""
        }
        <div class="modal-actions">
          <button type="button" class="btn btn-secondary" data-close>Đóng</button>
        </div>
      `,
      (root) => {
        root.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", closeModal));
        root.querySelector("#copy-share-url-btn")?.addEventListener("click", () => {
          copyText(shareUrl, "Đã sao chép link chia sẻ bài thi!");
        });
        root.querySelector("#toggle-share-btn")?.addEventListener("click", async () => {
          try {
            const updated = await api.updateQuiz(q.id, { is_shared: !q.is_shared });
            await refreshWorkspaceData();
            if (state.activeQuiz && state.activeQuiz.id === updated.id) {
              state.activeQuiz = updated;
            }
            render();
            renderShareBody(updated);
            showToast(updated.is_shared ? "Đã bật link chia sẻ!" : "Đã chuyển về chế độ riêng tư.", "success");
          } catch (err) {
            showToast(err.message, "error");
          }
        });
      }
    );
  };
  renderShareBody(quiz);
}

function openEditQuizModal(quizSummary) {
  const folderOpts = state.folders
    .map(
      (f) =>
        `<option value="${escapeHtml(f.id)}" ${f.id === quizSummary.folder_id ? "selected" : ""}>${escapeHtml(f.name)}</option>`
    )
    .join("");

  openModal(
    `
      <div class="modal-header">
        <h3 class="modal-title">Chỉnh sửa bộ đề</h3>
        <button class="btn btn-ghost btn-icon" data-close>${icon("x", 18)}</button>
      </div>
      <form id="edit-quiz-form" class="col">
        <div class="field">
          <label for="eq-title">Tên bộ đề</label>
          <input id="eq-title" class="input" type="text" value="${escapeHtml(quizSummary.title)}" maxlength="160" required />
        </div>
        <div class="field">
          <label for="eq-folder">Chuyển sang thư mục</label>
          <select id="eq-folder" class="select">${folderOpts}</select>
        </div>
        <div class="field">
          <label for="eq-duration">Thời gian làm bài mặc định (phút)</label>
          <input id="eq-duration" class="input mono" type="number" min="1" max="240" value="${quizSummary.duration_minutes}" required />
        </div>
        <div class="modal-actions">
          <button type="button" class="btn btn-secondary" data-close>Hủy</button>
          <button type="submit" class="btn btn-primary">Lưu thay đổi</button>
        </div>
      </form>
    `,
    (root) => {
      root.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", closeModal));
      root.querySelector("#edit-quiz-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await api.updateQuiz(quizSummary.id, {
            title: root.querySelector("#eq-title").value.trim(),
            folder_id: root.querySelector("#eq-folder").value,
            duration_minutes: Number(root.querySelector("#eq-duration").value) || 15,
          });
          closeModal();
          await refreshWorkspaceData();
          render();
          showToast("Đã cập nhật bộ đề!", "success");
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    }
  );
}

function openAddQuizzesToFolderModal(folder) {
  let activeTab = "existing"; // "existing" | "create"
  let mode = "move"; // "move" | "copy"
  let searchText = "";
  const selectedIds = new Set();

  const renderModal = () => {
    const folderMap = Object.fromEntries(state.folders.map((f) => [f.id, f]));
    const candidates = state.quizzes.filter((q) => {
      if (mode === "move" && q.folder_id === folder.id) return false;
      if (searchText.trim()) {
        const hay = `${q.title} ${(folderMap[q.folder_id]?.name || "")}`.toLowerCase();
        if (!hay.includes(searchText.trim().toLowerCase())) return false;
      }
      return true;
    });

    const listHtml =
      candidates.length === 0
        ? `<div class="text-sm muted" style="padding:14px;border:1px dashed var(--border);border-radius:var(--radius-md);text-align:center;">
            ${
              searchText.trim()
                ? "Không tìm thấy bộ đề phù hợp với từ khóa."
                : "Tất cả bộ đề hiện có đều đã nằm trong thư mục này. Hãy chuyển sang tab <strong>Tạo thêm đề mới</strong> để tải tài liệu bổ sung!"
            }
          </div>`
        : candidates
            .map((q) => {
              const curFolder = folderMap[q.folder_id];
              const checked = selectedIds.has(q.id);
              return `
                <label class="file-item" style="cursor:pointer;padding:8px 10px;">
                  <span class="row" style="gap:8px;min-width:0;flex:1;">
                    <input type="checkbox" data-pick-add-quiz="${escapeHtml(q.id)}" ${checked ? "checked" : ""} style="width:16px;height:16px;accent-color:var(--primary);" />
                    <span class="col" style="gap:2px;min-width:0;flex:1;">
                      <span style="font-size:0.88rem;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(q.title)}</span>
                      <span class="text-xs muted">
                        ${curFolder ? `Đang ở: ${escapeHtml(curFolder.name)} · ` : ""}${q.question_count} câu · ${q.duration_minutes} phút
                      </span>
                    </span>
                  </span>
                </label>
              `;
            })
            .join("");

    openModal(
      `
        <div class="modal-header">
          <h3 class="modal-title">${icon("folderPlus", 18)} Bổ sung đề vào "${escapeHtml(folder.name)}"</h3>
          <button class="btn btn-ghost btn-icon" data-close>${icon("x", 18)}</button>
        </div>

        <div class="onboarding-tabs" role="tablist">
          <button type="button" class="onboarding-tab ${activeTab === "existing" ? "active" : ""}" data-add-tab="existing" role="tab">
            Chọn từ đề có sẵn
          </button>
          <button type="button" class="onboarding-tab ${activeTab === "create" ? "active" : ""}" data-add-tab="create" role="tab">
            Tạo thêm đề từ tài liệu
          </button>
        </div>

        ${
          activeTab === "existing"
            ? `
            <div class="row" style="gap:14px;flex-wrap:wrap;">
              <label class="row text-sm" style="cursor:pointer;">
                <input type="radio" name="add-quiz-mode" value="move" ${mode === "move" ? "checked" : ""} style="accent-color:var(--primary);" />
                Di chuyển sang thư mục này
              </label>
              <label class="row text-sm" style="cursor:pointer;">
                <input type="radio" name="add-quiz-mode" value="copy" ${mode === "copy" ? "checked" : ""} style="accent-color:var(--primary);" />
                Sao chép bản sao (giữ nguyên ở thư mục cũ)
              </label>
            </div>

            <div class="row" style="gap:8px;">
              <input id="add-quiz-search" class="input" type="search" placeholder="Tìm tên bộ đề hoặc tên thư mục..." value="${escapeHtml(searchText)}" style="flex:1;" />
              ${
                candidates.length > 0
                  ? `<button type="button" class="btn btn-secondary btn-sm" id="add-quiz-select-all">
                      ${candidates.every((c) => selectedIds.has(c.id)) ? "Bỏ chọn hết" : "Chọn tất cả"}
                    </button>`
                  : ""
              }
            </div>

            <div class="col" style="gap:6px;max-height:240px;overflow-y:auto;padding-right:4px;">
              ${listHtml}
            </div>

            <div class="modal-actions">
              <button type="button" class="btn btn-secondary" data-close>Đóng</button>
              <button type="button" class="btn btn-primary" id="confirm-add-quizzes-btn" ${selectedIds.size === 0 ? "disabled" : ""}>
                ${icon("plus", 15)} ${mode === "move" ? "Chuyển" : "Sao chép"} ${selectedIds.size} đề vào thư mục
              </button>
            </div>
          `
            : `
            <div class="alert-box alert-info">
              ${icon("sparkles", 18)}
              <div class="text-sm">
                Tải lên tài liệu PDF, Word (.docx), TXT hoặc ảnh chụp để tạo thêm 1 hoặc nhiều bộ đề mới lưu thẳng vào <strong>${escapeHtml(folder.name)}</strong> (hiện có ${folder.quiz_count} đề).
                <br/><span class="text-xs muted">Nếu bạn tạo nhiều bộ đề từ cùng ngân hàng câu hỏi, hệ thống tự ưu tiên lấy các câu chưa có trong thư mục và tự đánh số nối tiếp (Đề số ${folder.quiz_count + 1}...).</span>
              </div>
            </div>
            <div class="modal-actions">
              <button type="button" class="btn btn-secondary" data-close>Đóng</button>
              <button type="button" class="btn btn-primary" id="go-create-into-folder-btn">
                ${icon("upload", 16)} Chọn tài liệu &amp; Tạo đề ngay
              </button>
            </div>
          `
        }
      `,
      (root) => {
        root.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", closeModal));
        root.querySelectorAll("[data-add-tab]").forEach((b) =>
          b.addEventListener("click", () => {
            activeTab = b.dataset.addTab;
            renderModal();
          })
        );
        root.querySelectorAll('input[name="add-quiz-mode"]').forEach((r) =>
          r.addEventListener("change", () => {
            mode = r.value;
            selectedIds.clear();
            renderModal();
          })
        );
        const searchEl = root.querySelector("#add-quiz-search");
        if (searchEl) {
          searchEl.addEventListener("input", (e) => {
            searchText = e.target.value;
            const pos = e.target.selectionStart;
            renderModal();
            const restored = document.getElementById("add-quiz-search");
            if (restored) {
              restored.focus();
              restored.setSelectionRange(pos, pos);
            }
          });
        }
        root.querySelector("#add-quiz-select-all")?.addEventListener("click", () => {
          const allSelected = candidates.length > 0 && candidates.every((c) => selectedIds.has(c.id));
          if (allSelected) {
            candidates.forEach((c) => selectedIds.delete(c.id));
          } else {
            candidates.forEach((c) => selectedIds.add(c.id));
          }
          renderModal();
        });
        root.querySelectorAll("[data-pick-add-quiz]").forEach((cb) =>
          cb.addEventListener("change", () => {
            const qid = cb.dataset.pickAddQuiz;
            if (cb.checked) selectedIds.add(qid);
            else selectedIds.delete(qid);
            const btn = root.querySelector("#confirm-add-quizzes-btn");
            if (btn) {
              btn.disabled = selectedIds.size === 0;
              btn.innerHTML = `${icon("plus", 15)} ${mode === "move" ? "Chuyển" : "Sao chép"} ${selectedIds.size} đề vào thư mục`;
            }
          })
        );
        root.querySelector("#confirm-add-quizzes-btn")?.addEventListener("click", async (e) => {
          const btn = e.currentTarget;
          if (selectedIds.size === 0) return;
          btn.disabled = true;
          btn.innerHTML = `<span class="spinner spinner-sm"></span> Đang bổ sung...`;
          try {
            const res = await api.addQuizzesToFolder(folder.id, Array.from(selectedIds), mode);
            closeModal();
            await refreshWorkspaceData();
            state.selectedFolderId = folder.id;
            render();
            showToast(
              `Đã ${res.mode === "move" ? "chuyển" : "sao chép"} ${res.added_count} bộ đề vào thư mục "${res.folder_name}"!`,
              "success"
            );
          } catch (err) {
            showToast(err.message, "error");
            btn.disabled = false;
          }
        });
        root.querySelector("#go-create-into-folder-btn")?.addEventListener("click", () => {
          closeModal();
          clearExamTimer();
          state.sidebarOpen = false;
          state.uploadFolderId = folder.id;
          state.appendToExistingFolderId = folder.id;
          state.view = "create";
          setHash("#/create");
          render();
        });
      }
    );
  };
  renderModal();
}

function openFolderReferencesModal(folder) {
  const loadAndRender = async () => {
    openModal(
      `
        <div class="modal-header">
          <h3 class="modal-title">${icon("bookOpen", 18)} Giáo trình tham khảo — ${escapeHtml(folder.name)}</h3>
          <button class="btn btn-ghost btn-icon" data-close>${icon("x", 18)}</button>
        </div>
        <div class="row" style="justify-content:center;padding:20px;"><span class="spinner"></span> Đang tải danh sách giáo trình...</div>
      `,
      (root) => root.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", closeModal))
    );

    let refs = [];
    try {
      refs = await api.listFolderReferences(folder.id);
    } catch (err) {
      showToast(err.message, "error");
      closeModal();
      return;
    }

    const refListHtml =
      refs.length === 0
        ? `<div class="text-sm muted" style="padding:10px 12px;border:1px dashed var(--border);border-radius:var(--radius-md);">
            Chưa có giáo trình tham khảo nào trong thư mục này. Khi bạn tải lên PDF/Word/TXT giáo trình hoặc đề cương, AI sẽ tự tìm đúng chương &amp; đoạn văn liên quan để trích dẫn chuẩn xác khi giải thích đáp án.
          </div>`
        : refs
            .map(
              (r) => `
            <div class="file-item">
              <div style="min-width:0;flex:1;">
                <div style="font-weight:700;font-size:0.9rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(r.document_title)}</div>
                <div class="text-xs muted">
                  ${escapeHtml((r.source_files || []).join(", "))} · ~${Math.max(1, Math.round((r.char_count || 0) / 1000))}K ký tự · ${formatShortDate(r.created_at)}
                </div>
              </div>
              <button type="button" class="btn btn-ghost btn-icon" style="color:var(--danger);" data-del-ref="${escapeHtml(r.id)}" title="Xóa giáo trình tham khảo">
                ${icon("trash", 15)}
              </button>
            </div>
          `
            )
            .join("");

    openModal(
      `
        <div class="modal-header">
          <h3 class="modal-title">${icon("bookOpen", 18)} Giáo trình tham khảo — ${escapeHtml(folder.name)}</h3>
          <button class="btn btn-ghost btn-icon" data-close>${icon("x", 18)}</button>
        </div>
        <p class="text-sm muted" style="margin:0;">
          Đính kèm file <strong>Giáo trình / Slide / Đề cương</strong> (PDF văn bản, Word <code>.docx</code>, TXT/MD). Khi tạo giải thích AI cho bất kỳ bộ đề nào trong thư mục này, hệ thống sẽ tự đối chiếu đúng chương mục để trích dẫn chuẩn sách.
        </p>
        <div class="col" style="gap:8px;max-height:220px;overflow-y:auto;">
          ${refListHtml}
        </div>
        <form id="upload-ref-form" class="col" style="gap:10px;border-top:1px solid var(--border);padding-top:12px;">
          <div class="field">
            <label for="ref-title-input">Tên giáo trình (tùy chọn — để trống sẽ lấy theo tên file)</label>
            <input id="ref-title-input" class="input" type="text" placeholder="VD: Giáo trình Chủ nghĩa xã hội khoa học (Bộ GD&ĐT)" maxlength="140" />
          </div>
          <div class="field">
            <label for="ref-file-input">Chọn file giáo trình (PDF, DOCX, TXT, MD — tối đa 35 MB)</label>
            <input id="ref-file-input" class="input" type="file" accept=".pdf,.docx,.txt,.md" multiple required style="padding:8px;" />
          </div>
          <div class="modal-actions">
            <button type="button" class="btn btn-secondary" data-close>Đóng</button>
            <button type="submit" class="btn btn-primary" id="upload-ref-btn">${icon("upload", 15)} Tải lên &amp; Lưu vào thư mục</button>
          </div>
        </form>
      `,
      (root) => {
        root.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", closeModal));
        root.querySelectorAll("[data-del-ref]").forEach((b) =>
          b.addEventListener("click", async () => {
            if (!window.confirm("Xóa giáo trình tham khảo này khỏi thư mục?")) return;
            try {
              await api.deleteFolderReference(folder.id, b.dataset.delRef);
              await refreshWorkspaceData();
              render();
              showToast("Đã xóa giáo trình tham khảo.", "success");
              await loadAndRender();
            } catch (err) {
              showToast(err.message, "error");
            }
          })
        );
        root.querySelector("#upload-ref-form").addEventListener("submit", async (e) => {
          e.preventDefault();
          const fileInp = root.querySelector("#ref-file-input");
          const titleInp = root.querySelector("#ref-title-input");
          const btn = root.querySelector("#upload-ref-btn");
          const files = Array.from(fileInp.files || []);
          if (!files.length) return;
          btn.disabled = true;
          btn.innerHTML = `<span class="spinner spinner-sm"></span> Đang đọc &amp; lập chỉ mục...`;
          try {
            const uploaded = await api.uploadFolderReference(folder.id, files, titleInp.value.trim());
            await refreshWorkspaceData();
            render();
            showToast(`Đã gắn giáo trình "${uploaded.document_title}" (~${Math.max(1, Math.round(uploaded.char_count / 1000))}K ký tự)!`, "success");
            await loadAndRender();
          } catch (err) {
            showToast(err.message, "error");
            btn.disabled = false;
            btn.innerHTML = `${icon("upload", 15)} Tải lên &amp; Lưu vào thư mục`;
          }
        });
      }
    );
  };
  loadAndRender();
}

function openAiKeyModal(reasonMessage = "") {
  const configured = Boolean(state.identify && state.identify.ai_configured);
  openModal(
    `
      <div class="modal-header">
        <h3 class="modal-title">${configured ? "Cập nhật Gemini API Key" : "Cấu hình Gemini API Key (Miễn phí)"}</h3>
        <button class="btn btn-ghost btn-icon" data-close>${icon("x", 18)}</button>
      </div>
      ${
        reasonMessage
          ? `<div class="alert-box alert-warning">${icon("alert", 17)}<div>${escapeHtml(reasonMessage)}</div></div>`
          : ""
      }
      <p class="text-sm muted" style="margin:0;">
        Gemini AI giúp đọc trực quan <strong>PDF scan, ảnh chụp, giáo trình</strong> không lỗi font và tự biên soạn câu hỏi trắc nghiệm mới kèm giải thích chi tiết.
      </p>
      <div class="alert-box alert-info">
        ${icon("key", 18)}
        <div class="text-xs">
          <strong>Cách lấy key miễn phí (1 phút, không cần thẻ):</strong><br/>
          1. Mở <a href="https://aistudio.google.com/apikey" target="_blank" rel="noopener" style="color:var(--primary);font-weight:700;">aistudio.google.com/apikey</a> và đăng nhập Google.<br/>
          2. Bấm <strong>Create API key</strong> → <strong>Copy</strong> rồi dán vào ô bên dưới.
        </div>
      </div>
      <form id="ai-key-form" class="col">
        <div class="field">
          <label for="gemini-key-input">Gemini API Key (bắt đầu bằng AIza...)</label>
          <input id="gemini-key-input" class="input mono" type="password" placeholder="AIzaSy..." required autofocus />
        </div>
        <div class="modal-actions">
          <button type="button" class="btn btn-secondary" data-close>Đóng</button>
          <button type="submit" class="btn btn-primary" id="save-ai-key-btn">${icon("sparkles", 16)} Lưu &amp; Kích hoạt ngay</button>
        </div>
      </form>
    `,
    (root) => {
      root.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", closeModal));
      root.querySelector("#ai-key-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const key = root.querySelector("#gemini-key-input").value.trim();
        const btn = root.querySelector("#save-ai-key-btn");
        if (!key) return;
        btn.disabled = true;
        try {
          const res = await api.saveAiKey(key);
          if (state.identify) {
            state.identify.ai_configured = res.ai_configured;
            state.identify.gemini_model = res.gemini_model;
          }
          closeModal();
          render();
          showToast(`Đã kích hoạt Gemini AI (${res.masked_key})! Bạn có thể phân tích tài liệu ngay.`, "success");
        } catch (err) {
          showToast(err.message, "error");
          btn.disabled = false;
        }
      });
    }
  );
}

function openProfileModal() {
  openModal(
    `
      <div class="modal-header">
        <h3 class="modal-title">Thông tin hồ sơ cá nhân</h3>
        <button class="btn btn-ghost btn-icon" data-close>${icon("x", 18)}</button>
      </div>
      <form id="profile-form" class="col">
        <div class="field">
          <label for="prof-name">Tên hiển thị của bạn</label>
          <input id="prof-name" class="input" type="text" value="${escapeHtml(state.user.display_name)}" maxlength="60" required />
        </div>
        <div class="alert-box alert-info">
          ${icon("key", 18)}
          <div>
            <strong>Mã khôi phục cá nhân:</strong> <span class="mono">${escapeHtml(state.user.recovery_code)}</span><br/>
            Hãy lưu mã này lại — nếu bạn đổi sang điện thoại, máy tính khác hoặc đổi mạng Wi-Fi/4G, chỉ cần nhập mã này là mở lại ngay toàn bộ thư mục của mình.
          </div>
        </div>
        <div class="modal-actions">
          <button type="button" class="btn btn-secondary" data-close>Đóng</button>
          <button type="submit" class="btn btn-primary">Lưu tên mới</button>
        </div>
      </form>
    `,
    (root) => {
      root.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", closeModal));
      root.querySelector("#profile-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const name = root.querySelector("#prof-name").value.trim();
        if (!name) return;
        try {
          state.user = await api.updateProfile(name);
          closeModal();
          render();
          showToast("Đã đổi tên hiển thị!", "success");
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    }
  );
}

function openSubmitConfirmModal() {
  const attempt = state.examAttempt;
  const total = attempt.question_order.length;
  const answered = Object.keys(attempt.answers || {}).length;
  const unanswered = total - answered;
  const flaggedCount = (attempt.flagged || []).length;

  openModal(
    `
      <div class="modal-header">
        <h3 class="modal-title">Xác nhận nộp bài thi?</h3>
        <button class="btn btn-ghost btn-icon" data-close>${icon("x", 18)}</button>
      </div>
      <div class="col" style="gap:8px;">
        <p style="margin:0;">Bạn đã trả lời <strong>${answered}/${total}</strong> câu hỏi.</p>
        ${unanswered > 0 ? `<div class="alert-box alert-warning">${icon("alert", 17)}<span>Còn <strong>${unanswered} câu</strong> chưa chọn đáp án.</span></div>` : ""}
        ${flaggedCount > 0 ? `<div class="alert-box alert-info">${icon("flag", 17)}<span>Bạn đang đánh dấu xem lại <strong>${flaggedCount} câu</strong>.</span></div>` : ""}
      </div>
      <div class="modal-actions">
        <button type="button" class="btn btn-secondary" data-close>Tiếp tục kiểm tra</button>
        <button type="button" class="btn btn-success" id="do-submit-exam-btn">${icon("checkCircle", 17)} Nộp bài ngay</button>
      </div>
    `,
    (root) => {
      root.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", closeModal));
      root.querySelector("#do-submit-exam-btn").addEventListener("click", () => {
        closeModal();
        handleSubmitExam(false);
      });
    }
  );
}

// ============================================================================
// Live Exam Auto-Save & Submit Logic
// ============================================================================

async function _sendExamProgressNow() {
  if (!state.examAttempt || state.examAttempt.is_mistake_drill) return;
  state.syncPending = false;
  state.examSyncState = "saving";
  const badge = document.getElementById("exam-sync-badge");
  if (badge) badge.innerHTML = `${icon("cloud", 13)} Đang đồng bộ...`;
  try {
    await api.saveAttemptProgress(
      state.examAttempt.id,
      state.examAttempt.answers,
      state.examAttempt.flagged
    );
    state.examSyncState = "saved";
    const latestBadge = document.getElementById("exam-sync-badge");
    if (latestBadge) latestBadge.innerHTML = `${icon("cloud", 13)} Đã lưu đám mây`;
  } catch {
    state.examSyncState = "error";
    const latestBadge = document.getElementById("exam-sync-badge");
    if (latestBadge) latestBadge.innerHTML = `${icon("alert", 13)} Lỗi đồng bộ`;
  }
}

function syncExamProgress() {
  if (!state.examAttempt || state.examAttempt.is_mistake_drill) return;
  state.syncPending = true;
  if (state.syncDebounceTimer) clearTimeout(state.syncDebounceTimer);
  state.syncDebounceTimer = setTimeout(() => {
    state.syncDebounceTimer = null;
    _sendExamProgressNow();
  }, 240);
}

async function flushExamProgress() {
  if (state.syncDebounceTimer) {
    clearTimeout(state.syncDebounceTimer);
    state.syncDebounceTimer = null;
  }
  if (state.syncPending || state.examSyncState === "error") {
    await _sendExamProgressNow();
  }
}

async function handleExplainQuestionClick(btn) {
  const quizId = btn.dataset.quizId;
  const qid = btn.dataset.qid;
  const force = btn.dataset.force === "1";
  if (!quizId || !qid || state.explainingQuestionIds[qid]) return;
  state.explainingQuestionIds[qid] = true;
  if (state.view === "exam") patchExamView();
  else render();
  try {
    const res = await api.explainQuestion(quizId, qid, force);
    applyQuestionExplanationLocally(quizId, qid, res.explanation, res.source_excerpt);
    const refNote =
      res.used_reference_titles && res.used_reference_titles.length > 0
        ? ` (đối chiếu ${res.used_reference_titles[0]})`
        : "";
    showToast(`Đã tạo giải thích chi tiết và lưu lên đám mây${refNote}!`, "success");
  } catch (err) {
    if (err.message && err.message.includes("GEMINI_API_KEY")) {
      openAiKeyModal(err.message);
    } else {
      showToast(err.message, "error");
    }
  } finally {
    delete state.explainingQuestionIds[qid];
    if (state.view === "exam") patchExamView();
    else render();
  }
}

function bindExamQuestionCardEvents(card) {
  if (!card) return;
  card.querySelectorAll('[data-action="pick-option"]').forEach((b) =>
    b.addEventListener("click", () => {
      if (b.dataset.locked === "1") return;
      const qid = b.dataset.qid;
      const orig = Number(b.dataset.orig);
      state.examAttempt.answers[qid] = orig;
      patchExamView();
      syncExamProgress();
    })
  );

  card.querySelector('[data-action="toggle-flag"]')?.addEventListener("click", (e) => {
    const qid = e.currentTarget.dataset.qid;
    const list = state.examAttempt.flagged || [];
    const pos = list.indexOf(qid);
    if (pos >= 0) list.splice(pos, 1);
    else list.push(qid);
    state.examAttempt.flagged = list;
    patchExamView();
    syncExamProgress();
  });

  card.querySelector('[data-action="prev-question"]')?.addEventListener("click", () => {
    if (state.examIndex > 0) {
      state.examIndex -= 1;
      patchExamView();
    }
  });

  card.querySelector('[data-action="next-question"]')?.addEventListener("click", () => {
    if (state.examIndex < state.examAttempt.question_order.length - 1) {
      state.examIndex += 1;
      patchExamView();
    }
  });

  card.querySelectorAll('[data-action="confirm-submit-exam"]').forEach((b) =>
    b.addEventListener("click", openSubmitConfirmModal)
  );

  card.querySelectorAll('[data-action="explain-question"]').forEach((b) =>
    b.addEventListener("click", () => handleExplainQuestionClick(b))
  );
}

function patchExamView() {
  const card = document.getElementById("exam-question-card");
  if (!card || !state.examQuiz || !state.examAttempt) {
    render();
    return;
  }
  card.innerHTML = renderExamQuestionCardInner();
  bindExamQuestionCardEvents(card);

  const quiz = state.examQuiz;
  const attempt = state.examAttempt;
  const isPractice = attempt.mode === "practice";
  const order = attempt.question_order || [];
  const qMap = Object.fromEntries((quiz.questions || []).map((q) => [q.id, q]));
  const flaggedSet = new Set(attempt.flagged || []);

  const answeredCountEl = document.getElementById("exam-answered-count");
  if (answeredCountEl) {
    answeredCountEl.textContent = `${Object.keys(attempt.answers || {}).length}/${order.length}`;
  }

  if (isPractice) {
    let liveCorrect = 0;
    let liveWrong = 0;
    for (const [qid, ansIdx] of Object.entries(attempt.answers || {})) {
      const qItem = qMap[qid];
      if (!qItem) continue;
      if (Number(ansIdx) === Number(qItem.correct_index)) liveCorrect += 1;
      else liveWrong += 1;
    }
    const cEl = document.getElementById("exam-live-correct");
    const wEl = document.getElementById("exam-live-wrong");
    if (cEl) cEl.textContent = `Đúng: ${liveCorrect}`;
    if (wEl) wEl.textContent = `Sai: ${liveWrong}`;
  }

  // Update navigator cells in place without tearing down the 80-button grid
  appEl.querySelectorAll(".nav-cell[data-idx]").forEach((cell) => {
    const idx = Number(cell.dataset.idx);
    const qid = order[idx];
    const hasAns = attempt.answers[qid] !== undefined;
    let cellState = "";
    if (hasAns) {
      if (isPractice) {
        const qItem = qMap[qid];
        cellState = qItem && Number(attempt.answers[qid]) === Number(qItem.correct_index) ? "correct" : "wrong";
      } else {
        cellState = "answered";
      }
    }
    cell.className = `nav-cell ${cellState} ${flaggedSet.has(qid) ? "flagged" : ""} ${idx === state.examIndex ? "current" : ""}`;
  });
}

async function handleSubmitExam(isTimeout = false) {
  if (!state.examAttempt || state.examSubmitting) return;
  state.examSubmitting = true;
  clearExamTimer();
  if (state.syncDebounceTimer) {
    clearTimeout(state.syncDebounceTimer);
    state.syncDebounceTimer = null;
  }
  try {
    if (state.examAttempt.is_mistake_drill && state.examQuiz && state.examQuiz.is_mistake_drill) {
      const qz = state.examQuiz;
      const att = state.examAttempt;
      const qMap = Object.fromEntries((qz.questions || []).map((q) => [q.id, q]));
      const payloadAnswers = (att.question_order || [])
        .map((uid) => {
          const q = qMap[uid];
          if (!q) return null;
          const chosen = att.answers[uid];
          return {
            quiz_id: q._quiz_id,
            question_id: q._question_id,
            chosen_index: chosen !== undefined ? Number(chosen) : null,
          };
        })
        .filter(Boolean);

      const res = await api.submitMistakeReview(payloadAnswers);

      // Build per-topic/quiz breakdown locally for Result View
      const byTopic = new Map();
      for (const uid of att.question_order || []) {
        const q = qMap[uid];
        if (!q) continue;
        const key = q.topic_title || "Kiến thức chung";
        const cur = byTopic.get(key) || { topic_id: q.topic_id || key, topic_title: key, correct: 0, total: 0 };
        cur.total += 1;
        if (att.answers[uid] !== undefined && Number(att.answers[uid]) === Number(q.correct_index)) {
          cur.correct += 1;
        }
        byTopic.set(key, cur);
      }
      const topic_breakdown = Array.from(byTopic.values()).map((tb) => ({
        ...tb,
        percent: tb.total > 0 ? Math.round((tb.correct / tb.total) * 1000) / 10 : 0,
      }));

      state.resultData = {
        attempt: {
          ...att,
          status: "submitted",
          score_correct: res.score_correct,
          score_total: res.score_total,
          score_percent: res.score_percent,
        },
        quiz: qz,
        topic_breakdown,
      };
      state.reviewFilter = "all";
      state.view = "result";
      setHash(`#/result/${att.id}`, { replace: true });
      render();
      showToast(
        `Đã khắc phục thành công ${res.mastered_now}/${res.score_total} câu sai (${res.score_percent}%)!`,
        "success"
      );
      return;
    }

    const result = await api.submitAttempt(
      state.examAttempt.id,
      state.examAttempt.answers,
      state.examAttempt.flagged
    );
    state.resultData = result;
    state.reviewFilter = "all";
    state.view = "result";
    setHash(`#/result/${result.attempt.id}`, { replace: true });
    render();
    showToast(
      isTimeout ? "Hết giờ! Hệ thống đã tự động nộp bài của bạn." : "Đã nộp bài và chấm điểm thành công!",
      "success"
    );
    // Refresh dashboard stats silently in background without blocking the result screen
    refreshWorkspaceData().catch(() => {});
  } catch (err) {
    state.examSubmitting = false;
    showToast(err.message, "error");
    render();
  }
}

function scaleBlueprintTotal(rawTarget) {
  const bp = state.blueprint;
  const isBank = bp && bp.source_mode === "mcq_bank" && bp.question_bank_count > 0;
  const maxAllowed = isBank ? Math.min(500, bp.question_bank_count) : 100;
  const topics = state.bpForm.topics;
  if (topics.filter((t) => t.enabled).length === 0) {
    topics.forEach((t) => (t.enabled = true));
  }
  const active = topics.filter((t) => t.enabled);
  const maxCapacity = active.reduce((s, t) => s + (t.available_count || maxAllowed), 0);
  const targetTotal = Math.max(1, Math.min(maxAllowed, maxCapacity, parseInt(rawTarget, 10) || 10));

  // Proportional distribution weighted by available_count (or current count), respecting per-chapter capacity
  const weights = active.map((t) => Math.max(1, Number(t.available_count || t.question_count || 1)));
  const weightSum = weights.reduce((a, b) => a + b, 0);
  const caps = active.map((t) => t.available_count || maxAllowed);

  const counts = active.map((_, i) => Math.min(caps[i], Math.floor((weights[i] / weightSum) * targetTotal)));
  let assigned = counts.reduce((a, b) => a + b, 0);

  // Distribute remaining slots cleanly across chapters that still have capacity
  let guard = 0;
  while (assigned < targetTotal && guard < targetTotal + active.length + 5) {
    let progressed = false;
    for (let i = 0; i < active.length && assigned < targetTotal; i++) {
      if (counts[i] < caps[i]) {
        counts[i] += 1;
        assigned += 1;
        progressed = true;
      }
    }
    if (!progressed) break;
    guard += 1;
  }

  active.forEach((t, i) => {
    t.question_count = counts[i];
  });
  state.bpForm.durationMinutes = Math.max(5, Math.min(240, Math.round(assigned * 1.1)));
  render();
}

// ============================================================================
// Event Binding for Workspace Views
// ============================================================================

function bindWorkspaceEvents() {
  // Sidebar & Topbar common controls
  appEl.querySelector('[data-action="open-sidebar"]')?.addEventListener("click", () => {
    state.sidebarOpen = true;
    render();
  });
  appEl.querySelectorAll('[data-action="close-sidebar"]').forEach((el) =>
    el.addEventListener("click", () => {
      state.sidebarOpen = false;
      render();
    })
  );
  appEl.querySelector('[data-action="toggle-theme"]')?.addEventListener("click", toggleTheme);
  appEl.querySelectorAll('[data-action="open-ai-key-modal"]').forEach((b) =>
    b.addEventListener("click", () => openAiKeyModal())
  );

  appEl.querySelectorAll('[data-action="back-shared-folder"]').forEach((b) =>
    b.addEventListener("click", () => {
      if (state.sharedFolderCode) openSharedFolderView(state.sharedFolderCode);
    })
  );

  appEl.querySelectorAll('[data-action="go-free-access"]').forEach((b) =>
    b.addEventListener("click", () => {
      state.sharedFolderCode = null;
      openFreeAccessPortal();
    })
  );

  appEl.querySelectorAll('[data-action="open-public-folder"]').forEach((b) =>
    b.addEventListener("click", () => {
      const code = b.dataset.code;
      if (code) {
        state.sharedFolderCode = code;
        openSharedFolderView(code);
      }
    })
  );

  appEl.querySelectorAll('[data-action="focus-unlock-pw"]').forEach((b) =>
    b.addEventListener("click", () => {
      const inp = document.getElementById("unlock-folder-pw");
      if (inp) {
        inp.scrollIntoView({ behavior: "smooth", block: "center" });
        inp.focus();
      }
    })
  );

  appEl.querySelectorAll('[data-action="go-home"]').forEach((b) =>
    b.addEventListener("click", () => {
      clearExamTimer();
      ++_navSeq;
      state.sidebarOpen = false;
      state.view = "dashboard";
      setHash(state.selectedFolderId ? `#/folder/${state.selectedFolderId}` : "#/dashboard");
      render();
      // Silently refresh workspace in background if cache is older than 15 seconds
      if (Date.now() - state.lastWorkspaceFetchAt > 15000) {
        refreshWorkspaceData()
          .then(() => {
            if (state.view === "dashboard") render();
          })
          .catch(() => {});
      }
    })
  );

  appEl.querySelectorAll('[data-action="go-create"]').forEach((b) =>
    b.addEventListener("click", () => {
      clearExamTimer();
      ++_navSeq;
      state.sidebarOpen = false;
      state.appendToExistingFolderId = "";
      if (state.selectedFolderId) state.uploadFolderId = state.selectedFolderId;
      state.view = "create";
      setHash("#/create");
      render();
    })
  );

  appEl.querySelectorAll('[data-action="add-quizzes-to-folder"]').forEach((b) =>
    b.addEventListener("click", () => {
      const f = state.folders.find((x) => x.id === b.dataset.id);
      if (f) openAddQuizzesToFolderModal(f);
    })
  );

  appEl.querySelectorAll('[data-action="new-folder"]').forEach((b) =>
    b.addEventListener("click", () => openFolderModal(null))
  );

  appEl.querySelectorAll('[data-action="select-folder"]').forEach((b) =>
    b.addEventListener("click", () => {
      clearExamTimer();
      ++_navSeq;
      state.selectedFolderId = b.dataset.id || "";
      state.sidebarOpen = false;
      state.view = "dashboard";
      setHash(state.selectedFolderId ? `#/folder/${state.selectedFolderId}` : "#/dashboard");
      render();
    })
  );

  appEl.querySelectorAll('[data-action="share-folder"]').forEach((b) =>
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      const f = state.folders.find((x) => x.id === b.dataset.id);
      if (f) openShareFolderModal(f);
    })
  );

  appEl.querySelectorAll('[data-action="edit-folder"]').forEach((b) =>
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      const f = state.folders.find((x) => x.id === b.dataset.id);
      if (f) openFolderModal(f);
    })
  );

  appEl.querySelectorAll('[data-action="delete-folder"]').forEach((b) =>
    b.addEventListener("click", async (e) => {
      e.stopPropagation();
      const f = state.folders.find((x) => x.id === b.dataset.id);
      if (!f) return;
      openModal(
        `
          <div class="modal-header">
            <h3 class="modal-title">Xóa thư mục "${escapeHtml(f.name)}"?</h3>
            <button class="btn btn-ghost btn-icon" data-close>${icon("x", 18)}</button>
          </div>
          <p class="text-sm muted" style="margin:0;">Toàn bộ ${f.quiz_count} bài tập trắc nghiệm bên trong thư mục này cũng sẽ bị xóa vĩnh viễn.</p>
          <div class="modal-actions">
            <button type="button" class="btn btn-secondary" data-close>Hủy</button>
            <button type="button" class="btn btn-danger" id="confirm-del-folder">Xóa thư mục</button>
          </div>
        `,
        (root) => {
          root.querySelectorAll("[data-close]").forEach((x) => x.addEventListener("click", closeModal));
          root.querySelector("#confirm-del-folder").addEventListener("click", async () => {
            try {
              await api.deleteFolder(f.id);
              closeModal();
              await refreshWorkspaceData();
              showToast(`Đã xóa thư mục "${f.name}"`, "success");
              render();
            } catch (err) {
              showToast(err.message, "error");
            }
          });
        }
      );
    })
  );

  appEl.querySelector('[data-action="edit-profile"]')?.addEventListener("click", openProfileModal);
  appEl.querySelector('[data-action="copy-recovery"]')?.addEventListener("click", () => {
    copyText(state.user.recovery_code, `Đã sao chép mã cá nhân: ${state.user.recovery_code}`);
  });
  appEl.querySelector('[data-action="switch-profile"]')?.addEventListener("click", async () => {
    clearExamTimer();
    setStoredToken("");
    state.user = null;
    state.folders = [];
    state.quizzes = [];
    state.identify = await api.identify();
    setHash("", { replace: true });
    render();
  });

  // Shared folder unlock & clone events
  document.getElementById("unlock-folder-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const pw = document.getElementById("unlock-folder-pw").value.trim();
    const btn = document.getElementById("unlock-folder-btn");
    if (!pw || !state.sharedFolderCode) return;
    btn.disabled = true;
    try {
      const unlocked = await api.unlockSharedFolder(state.sharedFolderCode, pw);
      if (unlocked.access_token) {
        setFolderAccessToken(unlocked.access_token);
      }
      state.sharedFolderData = unlocked;
      showToast(`Đã mở khóa thư mục "${unlocked.folder_name}"!`, "success");
      render();
    } catch (err) {
      showToast(err.message, "error");
      btn.disabled = false;
    }
  });

  appEl.querySelector('[data-action="clone-shared-folder"]')?.addEventListener("click", async (e) => {
    const code = e.currentTarget.dataset.code;
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const cloned = await api.cloneSharedFolder(code);
      await refreshWorkspaceData();
      state.selectedFolderId = cloned.id;
      state.view = "dashboard";
      setHash(`#/folder/${cloned.id}`);
      showToast(`Đã lưu bản sao thư mục "${cloned.name}" (${cloned.quiz_count} đề) về máy bạn!`, "success");
      render();
    } catch (err) {
      showToast(err.message, "error");
      btn.disabled = false;
    }
  });

  // Helper to bind quiz card actions inside either full page or filtered dashboard container
  const bindQuizCardActions = (root) => {
    root.querySelectorAll('[data-action="open-quiz"]').forEach((b) =>
      b.addEventListener("click", () => openQuizDetail(b.dataset.id))
    );

    root.querySelectorAll('[data-action="view-result"]').forEach((b) =>
      b.addEventListener("click", (e) => {
        e.stopPropagation();
        openAttemptResult(b.dataset.aid);
      })
    );

    root.querySelectorAll('[data-action="toggle-free-quiz"]').forEach((b) =>
      b.addEventListener("click", async (e) => {
        e.stopPropagation();
        const q = state.quizzes.find((x) => x.id === b.dataset.id);
        if (!q || b.disabled) return;
        const nextVal = !q.is_shared;
        b.disabled = true;
        try {
          const updated = await api.updateQuiz(q.id, { is_shared: nextVal });
          q.is_shared = updated.is_shared;
          q.share_code = updated.share_code;
          b.classList.toggle("active", q.is_shared);
          b.innerHTML = `${icon(q.is_shared ? "checkCircle" : "sparkles", 12)} ${q.is_shared ? "Miễn phí" : "+ Miễn phí"}`;
          b.title = q.is_shared
            ? "Đang hiển thị trong mục Dùng thử Miễn phí (Free Access) — bấm để tắt"
            : "Bấm để đưa bộ đề này vào mục Dùng thử Miễn phí (Free Access)";
          showToast(
            q.is_shared
              ? `Đã đưa "${q.title}" vào mục Dùng thử Miễn phí (Free Access)!`
              : `Đã gỡ "${q.title}" khỏi mục Miễn phí.`,
            "success"
          );
        } catch (err) {
          showToast(err.message, "error");
        } finally {
          b.disabled = false;
        }
      })
    );

    root.querySelectorAll('[data-action="share-quiz"]').forEach((b) =>
      b.addEventListener("click", () => openShareModal(b.dataset.id))
    );

    root.querySelectorAll('[data-action="move-quiz"]').forEach((b) =>
      b.addEventListener("click", () => {
        const q = state.quizzes.find((x) => x.id === b.dataset.id);
        if (q) openEditQuizModal(q);
      })
    );

    root.querySelectorAll('[data-action="delete-quiz"]').forEach((b) =>
      b.addEventListener("click", () => {
        const q = state.quizzes.find((x) => x.id === b.dataset.id);
        if (!q) return;
        openModal(
          `
            <div class="modal-header">
              <h3 class="modal-title">Xóa bộ đề này?</h3>
              <button class="btn btn-ghost btn-icon" data-close>${icon("x", 18)}</button>
            </div>
            <p class="text-sm muted" style="margin:0;">Bộ đề <strong>${escapeHtml(q.title)}</strong> và lịch sử làm bài của nó sẽ bị xóa khỏi đám mây.</p>
            <div class="modal-actions">
              <button type="button" class="btn btn-secondary" data-close>Hủy</button>
              <button type="button" class="btn btn-danger" id="confirm-del-quiz">Xóa bộ đề</button>
            </div>
          `,
          (modalRoot) => {
            modalRoot.querySelectorAll("[data-close]").forEach((x) => x.addEventListener("click", closeModal));
            modalRoot.querySelector("#confirm-del-quiz").addEventListener("click", async () => {
              try {
                await api.deleteQuiz(q.id);
                closeModal();
                await refreshWorkspaceData();
                showToast("Đã xóa bộ đề!", "success");
                render();
              } catch (err) {
                showToast(err.message, "error");
              }
            });
          }
        );
      })
    );
  };

  // Dashboard targeted search (zero full-page teardown -> smooth typing + preserves Vietnamese IME!)
  const searchInput = document.getElementById("quiz-search-input");
  if (searchInput) {
    searchInput.addEventListener("input", (e) => {
      state.searchQuery = e.target.value;
      const listEl = document.getElementById("dashboard-quiz-list");
      const countEl = document.getElementById("dashboard-quiz-count");
      if (listEl) {
        const { count, html } = renderDashboardQuizListHtml();
        listEl.innerHTML = html;
        if (countEl) countEl.textContent = String(count);
        bindQuizCardActions(listEl);
        listEl.querySelectorAll('[data-action="go-create"]').forEach((b) =>
          b.addEventListener("click", () => {
            clearExamTimer();
            state.sidebarOpen = false;
            if (state.selectedFolderId) state.uploadFolderId = state.selectedFolderId;
            state.view = "create";
            setHash("#/create");
            render();
          })
        );
      }
    });
  }

  bindQuizCardActions(appEl);

  appEl.querySelectorAll('[data-action="quick-sample"]').forEach((b) =>
    b.addEventListener("click", async () => {
      state.isAnalyzing = true;
      render();
      try {
        const folderId = state.uploadFolderId || state.selectedFolderId || (state.folders[0] && state.folders[0].id);
        const bp = await api.createSampleBlueprint(folderId);
        loadBlueprintIntoEditor(bp);
        state.view = "blueprint";
        setHash(`#/blueprint/${bp.id}`);
        showToast("Đã phân tích xong tài liệu mẫu! Bạn có thể chỉnh bố cục ngay.", "success");
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        state.isAnalyzing = false;
        render();
      }
    })
  );

  // Step 1: Upload events
  const dropzone = document.getElementById("upload-dropzone");
  const fileInput = document.getElementById("file-input");
  if (dropzone && fileInput) {
    const addFiles = (fileList) => {
      const incoming = Array.from(fileList || []);
      state.uploadFiles = [...state.uploadFiles, ...incoming];
      render();
    };
    dropzone.addEventListener("click", () => fileInput.click());
    dropzone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        fileInput.click();
      }
    });
    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("dragover");
    });
    dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
    dropzone.addEventListener("drop", (e) => {
      e.preventDefault();
      dropzone.classList.remove("dragover");
      addFiles(e.dataTransfer.files);
    });
    fileInput.addEventListener("change", (e) => addFiles(e.target.files));
  }

  document.getElementById("upload-folder-select")?.addEventListener("change", (e) => {
    state.uploadFolderId = e.target.value;
  });

  appEl.querySelector('[data-action="clear-files"]')?.addEventListener("click", () => {
    state.uploadFiles = [];
    render();
  });

  appEl.querySelectorAll('[data-action="remove-file"]').forEach((b) =>
    b.addEventListener("click", () => {
      state.uploadFiles.splice(Number(b.dataset.idx), 1);
      render();
    })
  );

  appEl.querySelector('[data-action="analyze-files"]')?.addEventListener("click", async () => {
    if (state.uploadFiles.length === 0 || state.isAnalyzing) return;
    state.isAnalyzing = true;
    render();
    let elapsed = 0;
    const elapsedTimer = setInterval(() => {
      elapsed += 1;
      const btn = document.getElementById("analyze-btn");
      if (btn) {
        btn.innerHTML = `<span class="spinner spinner-sm"></span> Đang đọc tài liệu &amp; lập bố cục... (${elapsed}s)`;
      }
    }, 1000);
    try {
      const bp = await api.analyzeDocuments(state.uploadFiles, state.uploadFolderId, false);
      loadBlueprintIntoEditor(bp);
      state.uploadFiles = [];
      state.view = "blueprint";
      setHash(`#/blueprint/${bp.id}`);
      showToast("Đã phân tích tài liệu & lập bố cục kiến thức!", "success");
    } catch (err) {
      if (err.message && err.message.includes("AI_KEY_REQUIRED:")) {
        openAiKeyModal(err.message.replace("AI_KEY_REQUIRED:", "").trim());
      } else {
        showToast(err.message, "error");
      }
    } finally {
      clearInterval(elapsedTimer);
      state.isAnalyzing = false;
      render();
    }
  });

  // Step 2: Blueprint editor events
  const scrollBpChatToBottom = () => {
    const box = document.getElementById("bp-chat-messages");
    if (box) box.scrollTop = box.scrollHeight;
  };
  scrollBpChatToBottom();

  const sendBlueprintChatMessage = async (overrideText = null) => {
    const f = state.bpForm;
    if (!state.blueprint || f.chatSending) return;
    const text = String(overrideText !== null ? overrideText : f.chatDraft || "").trim();
    if (!text) return;

    const snapshot = {
      title: f.title,
      durationMinutes: f.durationMinutes,
      numSets: f.numSets,
      batchMode: f.batchMode,
      createNewFolder: f.createNewFolder,
      newFolderName: f.newFolderName,
      topics: f.topics.map((t) => ({ ...t, key_concepts: [...(t.key_concepts || [])] })),
      difficultyMix: { ...f.difficultyMix },
      customInstructions: f.customInstructions,
    };

    const historyPayload = (f.chatMessages || [])
      .filter((m) => m && (m.role === "user" || m.role === "assistant") && m.content)
      .slice(-12)
      .map((m) => ({ role: m.role, content: m.content }));

    f.chatMessages = [...(f.chatMessages || []), { role: "user", content: text }];
    f.chatDraft = "";
    f.chatSending = true;
    render();
    scrollBpChatToBottom();

    try {
      const res = await api.chatBlueprint(state.blueprint.id, {
        message: text,
        history: historyPayload,
        title: f.title,
        duration_minutes: f.durationMinutes,
        num_sets: f.numSets,
        batch_mode: f.batchMode || "mixed",
        topics: f.topics,
        difficulty_mix: f.difficultyMix,
        custom_instructions: f.customInstructions,
      });

      let appliedAny = false;
      if (res.updated_title && res.updated_title !== f.title) {
        f.title = res.updated_title;
        appliedAny = true;
      }
      if (res.updated_duration_minutes && res.updated_duration_minutes !== f.durationMinutes) {
        f.durationMinutes = res.updated_duration_minutes;
        appliedAny = true;
      }
      if (res.updated_batch_mode && res.updated_batch_mode !== f.batchMode) {
        f.batchMode = res.updated_batch_mode;
        if (f.batchMode === "per_topic" && !state.appendToExistingFolderId) {
          f.createNewFolder = true;
          const activeLen = f.topics.filter((t) => t.enabled && t.question_count > 0).length || f.topics.length;
          f.newFolderName = `${(f.title || "Bộ đề").slice(0, 42)} — ${activeLen} đề theo chương`;
        }
        appliedAny = true;
      }
      if (res.updated_num_sets && res.updated_num_sets !== f.numSets) {
        const prevSets = f.numSets;
        f.numSets = res.updated_num_sets;
        if (f.numSets > 1 && prevSets <= 1 && !state.appendToExistingFolderId) {
          f.createNewFolder = true;
          f.newFolderName =
            f.batchMode === "per_topic"
              ? `${(f.title || "Bộ đề").slice(0, 42)} — ${f.numSets} đề theo chương`
              : `${(f.title || "Bộ đề").slice(0, 45)} — Bộ ${f.numSets} đề`;
        } else if (f.numSets <= 1 && f.batchMode !== "per_topic") {
          f.createNewFolder = false;
        }
        appliedAny = true;
      }
      if (res.updated_difficulty_mix) {
        f.difficultyMix = {
          easy: Number(res.updated_difficulty_mix.easy ?? f.difficultyMix.easy),
          medium: Number(res.updated_difficulty_mix.medium ?? f.difficultyMix.medium),
          hard: Number(res.updated_difficulty_mix.hard ?? f.difficultyMix.hard),
        };
        appliedAny = true;
      }
      if (Array.isArray(res.updated_topics) && res.updated_topics.length > 0) {
        f.topics = res.updated_topics.map((t, idx) => ({
          id: t.id || `topic_${idx + 1}`,
          title: t.title || `Chủ đề ${idx + 1}`,
          description: t.description || "",
          key_concepts: Array.isArray(t.key_concepts) ? [...t.key_concepts] : [],
          question_count: Number(t.question_count ?? 0),
          available_count: t.available_count ?? null,
          enabled: t.enabled !== false && Number(t.question_count ?? 0) > 0,
        }));
        appliedAny = true;
      }
      if (typeof res.updated_custom_instructions === "string" && res.updated_custom_instructions !== f.customInstructions) {
        f.customInstructions = res.updated_custom_instructions;
        appliedAny = true;
      }

      f.chatMessages.push({
        role: "assistant",
        content: res.reply || "Đã cập nhật yêu cầu tạo đề cho bạn.",
        changes_summary: Array.isArray(res.changes_summary) ? res.changes_summary : [],
        undoSnapshot: appliedAny ? snapshot : null,
        undone: false,
      });

      if (appliedAny) {
        showToast("AI đã cập nhật thiết lập & yêu cầu tạo đề!", "success");
      }
    } catch (err) {
      if (err.message && err.message.includes("GEMINI_API_KEY")) {
        openAiKeyModal(err.message);
      } else {
        showToast(err.message, "error");
      }
      f.chatMessages.push({
        role: "assistant",
        content: `Xin lỗi, không xử lý được tin nhắn vừa rồi: ${err.message}`,
        changes_summary: [],
      });
    } finally {
      f.chatSending = false;
      render();
      scrollBpChatToBottom();
      const inp = document.getElementById("bp-chat-input");
      if (inp) inp.focus();
    }
  };

  const bpChatInput = document.getElementById("bp-chat-input");
  if (bpChatInput) {
    bpChatInput.addEventListener("input", (e) => {
      state.bpForm.chatDraft = e.target.value;
    });
    bpChatInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendBlueprintChatMessage();
      }
    });
  }

  appEl.querySelector('[data-action="send-bp-chat"]')?.addEventListener("click", () => {
    sendBlueprintChatMessage();
  });

  appEl.querySelectorAll('[data-action="bp-chat-suggest"]').forEach((b) =>
    b.addEventListener("click", () => {
      sendBlueprintChatMessage(b.dataset.text || "");
    })
  );

  appEl.querySelector('[data-action="clear-bp-chat"]')?.addEventListener("click", () => {
    state.bpForm.chatMessages = [];
    render();
  });

  appEl.querySelectorAll('[data-action="undo-bp-chat"]').forEach((b) =>
    b.addEventListener("click", () => {
      const idx = Number(b.dataset.idx);
      const msg = state.bpForm.chatMessages && state.bpForm.chatMessages[idx];
      if (!msg || !msg.undoSnapshot || msg.undone) return;
      const snap = msg.undoSnapshot;
      state.bpForm.title = snap.title;
      state.bpForm.durationMinutes = snap.durationMinutes;
      state.bpForm.numSets = snap.numSets;
      state.bpForm.batchMode = snap.batchMode || "mixed";
      state.bpForm.createNewFolder = snap.createNewFolder;
      state.bpForm.newFolderName = snap.newFolderName;
      state.bpForm.topics = snap.topics.map((t) => ({ ...t, key_concepts: [...(t.key_concepts || [])] }));
      state.bpForm.difficultyMix = { ...snap.difficultyMix };
      state.bpForm.customInstructions = snap.customInstructions;
      msg.undone = true;
      showToast("Đã hoàn tác thay đổi của AI!", "info");
      render();
    })
  );

  appEl.querySelector('[data-action="toggle-extracted-preview"]')?.addEventListener("click", () => {
    state.bpForm.showExtractedPreview = !state.bpForm.showExtractedPreview;
    render();
  });

  appEl.querySelectorAll('[data-action="scale-total"]').forEach((b) =>
    b.addEventListener("click", () => scaleBlueprintTotal(Number(b.dataset.total)))
  );

  appEl.querySelectorAll('[data-action="toggle-topic"]').forEach((cb) =>
    cb.addEventListener("change", () => {
      const idx = Number(cb.dataset.idx);
      state.bpForm.topics[idx].enabled = cb.checked;
      render();
    })
  );

  appEl.querySelectorAll('[data-action="edit-topic-title"]').forEach((inp) =>
    inp.addEventListener("input", () => {
      state.bpForm.topics[Number(inp.dataset.idx)].title = inp.value;
    })
  );

  appEl.querySelectorAll('[data-action="dec-topic"]').forEach((b) =>
    b.addEventListener("click", () => {
      const t = state.bpForm.topics[Number(b.dataset.idx)];
      t.question_count = Math.max(0, Number(t.question_count || 0) - 1);
      if (t.question_count === 0) t.enabled = false;
      render();
    })
  );

  appEl.querySelectorAll('[data-action="inc-topic"]').forEach((b) =>
    b.addEventListener("click", () => {
      const t = state.bpForm.topics[Number(b.dataset.idx)];
      const cap = t.available_count || 100;
      t.enabled = true;
      t.question_count = Math.min(cap, Number(t.question_count || 0) + 1);
      render();
    })
  );

  appEl.querySelectorAll('[data-action="input-topic-count"]').forEach((inp) =>
    inp.addEventListener("change", () => {
      const t = state.bpForm.topics[Number(inp.dataset.idx)];
      const cap = t.available_count || 100;
      const val = Math.max(0, Math.min(cap, parseInt(inp.value, 10) || 0));
      t.question_count = val;
      if (val > 0) t.enabled = true;
      render();
    })
  );

  appEl.querySelector('[data-action="add-custom-topic"]')?.addEventListener("click", () => {
    const nextNum = state.bpForm.topics.length + 1;
    state.bpForm.topics.push({
      id: `topic_custom_${Date.now()}`,
      title: `Chủ đề bổ sung ${nextNum}`,
      description: "Chủ đề tùy chỉnh bởi người dùng",
      key_concepts: [],
      question_count: 3,
      enabled: true,
    });
    render();
  });

  document.getElementById("bp-quiz-title")?.addEventListener("input", (e) => {
    state.bpForm.title = e.target.value;
  });
  const customTotalInput = document.getElementById("bp-custom-total");
  if (customTotalInput) {
    customTotalInput.addEventListener("change", () => scaleBlueprintTotal(customTotalInput.value));
    customTotalInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        scaleBlueprintTotal(customTotalInput.value);
      }
    });
  }
  appEl.querySelector('[data-action="apply-custom-total"]')?.addEventListener("click", () => {
    const inp = document.getElementById("bp-custom-total");
    if (inp) scaleBlueprintTotal(inp.value);
  });
  document.getElementById("bp-num-sets")?.addEventListener("change", (e) => {
    const bp = state.blueprint;
    const isBank = bp && bp.source_mode === "mcq_bank" && bp.question_bank_count > 0;
    const maxSets = isBank ? 30 : bp && bp.is_demo ? 3 : 10;
    const nextSets = Math.max(1, Math.min(maxSets, parseInt(e.target.value, 10) || 1));
    state.bpForm.numSets = nextSets;
    if (nextSets > 1 && !state.appendToExistingFolderId) {
      state.bpForm.createNewFolder = true;
      state.bpForm.newFolderName = `${(state.bpForm.title || "Bộ đề").slice(0, 45)} — Bộ ${nextSets} đề`;
    } else if (nextSets <= 1) {
      state.bpForm.createNewFolder = false;
    }
    render();
  });
  appEl.querySelectorAll('[data-action="set-num-sets"]').forEach((b) =>
    b.addEventListener("click", () => {
      const nextSets = Number(b.dataset.sets);
      state.bpForm.numSets = nextSets;
      if (nextSets > 1 && !state.appendToExistingFolderId) {
        state.bpForm.createNewFolder = true;
        state.bpForm.newFolderName = `${(state.bpForm.title || "Bộ đề").slice(0, 45)} — Bộ ${nextSets} đề`;
      } else {
        state.bpForm.createNewFolder = false;
      }
      render();
    })
  );
  document.getElementById("bp-create-new-folder")?.addEventListener("change", (e) => {
    state.bpForm.createNewFolder = e.target.checked;
    render();
  });
  document.getElementById("bp-new-folder-name")?.addEventListener("input", (e) => {
    state.bpForm.newFolderName = e.target.value;
  });
  document.getElementById("bp-folder-select")?.addEventListener("change", (e) => {
    state.bpForm.folderId = e.target.value;
  });
  document.getElementById("bp-duration")?.addEventListener("change", (e) => {
    state.bpForm.durationMinutes = Math.max(1, Math.min(240, parseInt(e.target.value, 10) || 15));
    render();
  });
  appEl.querySelectorAll('[data-action="set-duration"]').forEach((b) =>
    b.addEventListener("click", () => {
      state.bpForm.durationMinutes = Number(b.dataset.min);
      render();
    })
  );
  ["easy", "medium", "hard"].forEach((k) => {
    document.getElementById(`diff-${k}`)?.addEventListener("change", (e) => {
      state.bpForm.difficultyMix[k] = Math.max(0, Math.min(100, parseInt(e.target.value, 10) || 0));
    });
  });
  document.getElementById("bp-custom-notes")?.addEventListener("input", (e) => {
    state.bpForm.customInstructions = e.target.value;
  });

  appEl.querySelectorAll('[data-action="set-batch-mode"]').forEach((b) =>
    b.addEventListener("click", () => {
      const nextMode = b.dataset.mode === "per_topic" ? "per_topic" : "mixed";
      const bp = state.blueprint;
      const isBank = bp && bp.source_mode === "mcq_bank" && bp.question_bank_count > 0;
      state.bpForm.batchMode = nextMode;
      if (nextMode === "per_topic") {
        const activeCount = state.bpForm.topics.filter((t) => t.enabled && t.question_count > 0).length;
        state.bpForm.numSets = Math.max(1, activeCount);
        if (isBank) {
          // Default each enabled chapter to its full available bank count so every chapter quiz is complete
          state.bpForm.topics.forEach((t) => {
            if (t.enabled && t.available_count != null) {
              t.question_count = Math.max(1, Math.min(500, Number(t.available_count)));
            }
          });
        }
        if (!state.appendToExistingFolderId) {
          state.bpForm.createNewFolder = true;
          state.bpForm.newFolderName = `${(state.bpForm.title || "Bộ đề").slice(0, 42)} — ${state.bpForm.numSets} đề theo chương`;
        }
      }
      render();
    })
  );

  appEl.querySelector('[data-action="fill-all-per-topic"]')?.addEventListener("click", () => {
    state.bpForm.topics.forEach((t) => {
      if (t.enabled && t.available_count != null) {
        t.question_count = Math.max(1, Math.min(500, Number(t.available_count)));
      }
    });
    render();
  });

  appEl.querySelector('[data-action="generate-quiz"]')?.addEventListener("click", async () => {
    if (state.isGenerating) return;
    const f = state.bpForm;
    const isPerTopic = f.batchMode === "per_topic";
    const enabledCount = (f.topics || []).filter((t) => t.enabled && Number(t.question_count || 0) > 0).length;
    const numSets = isPerTopic ? Math.max(1, enabledCount) : Math.max(1, Number(f.numSets || 1));
    state.isGenerating = true;
    render();
    let genElapsed = 0;
    const genTimer = setInterval(() => {
      genElapsed += 1;
      const btn = document.getElementById("generate-quiz-btn");
      if (btn) {
        btn.innerHTML = `<span class="spinner spinner-sm"></span> Đang tạo ${isPerTopic ? `${numSets} đề theo chương` : numSets > 1 ? `bộ ${numSets} đề` : "bộ đề"}... (${genElapsed}s)`;
      }
    }, 1000);
    try {
      const payload = {
        blueprint_id: state.blueprint.id,
        folder_id: f.folderId,
        title: f.title.trim() || "Bài tập trắc nghiệm",
        duration_minutes: f.durationMinutes,
        topics: f.topics,
        difficulty_mix: f.difficultyMix,
        custom_instructions: f.customInstructions,
        num_sets: numSets,
        batch_mode: isPerTopic ? "per_topic" : "mixed",
        create_new_folder_name:
          (isPerTopic || numSets > 1) && f.createNewFolder
            ? f.newFolderName.trim() ||
              (isPerTopic ? `${f.title.trim()} — ${numSets} đề theo chương` : `${f.title.trim()} — Bộ ${numSets} đề`)
            : null,
        use_demo: Boolean(state.blueprint.is_demo && !(state.identify && state.identify.ai_configured)),
      };
      if (isPerTopic || numSets > 1) {
        const res = await api.generateBatchQuizzes(payload);
        state.appendToExistingFolderId = "";
        await refreshWorkspaceData();
        state.selectedFolderId = res.folder_id;
        state.view = "dashboard";
        setHash(`#/folder/${res.folder_id}`);
        showToast(
          isPerTopic
            ? `Đã tạo thành công ${res.total_sets} đề riêng tương ứng từng chương (${res.unique_questions_used} câu) vào thư mục "${res.folder_name}"!`
            : `Đã tạo thành công ${res.total_sets} bộ đề (${res.unique_questions_used} câu không trùng lặp) vào thư mục "${res.folder_name}"!`,
          "success"
        );
        if (res.note) showToast(res.note, "info");
      } else {
        const quiz = await api.generateQuiz(payload);
        const wasAppending = Boolean(state.appendToExistingFolderId);
        state.appendToExistingFolderId = "";
        await refreshWorkspaceData();
        showToast(`Đã tạo thành công bộ đề "${quiz.title}" và lưu vào đám mây!`, "success");
        if (wasAppending) {
          state.selectedFolderId = quiz.folder_id;
          state.view = "dashboard";
          setHash(`#/folder/${quiz.folder_id}`);
        } else {
          await openQuizDetail(quiz.id, quiz);
        }
      }
    } catch (err) {
      if (err.message && err.message.includes("AI_KEY_REQUIRED:")) {
        openAiKeyModal(err.message.replace("AI_KEY_REQUIRED:", "").trim());
      } else {
        showToast(err.message, "error");
      }
    } finally {
      clearInterval(genTimer);
      state.isGenerating = false;
      render();
    }
  });

  // Quiz Launchpad events
  appEl.querySelectorAll('[data-action="select-launch-mode"]').forEach((b) =>
    b.addEventListener("click", () => {
      state.launchOpts.mode = b.dataset.mode;
      render();
    })
  );
  document.getElementById("opt-shuffle-q")?.addEventListener("change", (e) => {
    state.launchOpts.shuffleQuestions = e.target.checked;
  });
  document.getElementById("opt-shuffle-o")?.addEventListener("change", (e) => {
    state.launchOpts.shuffleOptions = e.target.checked;
  });
  document.getElementById("opt-custom-duration")?.addEventListener("change", (e) => {
    state.launchOpts.customDuration = Math.max(1, Math.min(240, parseInt(e.target.value, 10) || 15));
  });

  appEl.querySelector('[data-action="resume-active-attempt"]')?.addEventListener("click", (e) => {
    resumeExamById(e.currentTarget.dataset.aid);
  });

  appEl.querySelector('[data-action="start-new-exam"]')?.addEventListener("click", async () => {
    try {
      const attempt = await api.startAttempt(state.activeQuiz.id, {
        mode: state.launchOpts.mode,
        shuffle_questions: state.launchOpts.shuffleQuestions,
        shuffle_options: state.launchOpts.shuffleOptions,
        custom_duration_minutes: state.launchOpts.customDuration,
        force_new: true,
      });
      enterExamPlayer(state.activeQuiz, attempt);
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  appEl.querySelector('[data-action="clone-shared"]')?.addEventListener("click", async (e) => {
    try {
      const cloned = await api.cloneSharedQuiz(e.currentTarget.dataset.code, state.selectedFolderId);
      await refreshWorkspaceData();
      showToast(`Đã lưu bản sao "${cloned.title}" vào thư mục của bạn!`, "success");
      await openQuizDetail(cloned.id, cloned);
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Exam Player events (Targeted 60fps updates — never rebuilds sidebar/nav grid!)
  appEl.querySelector('[data-action="exit-exam"]')?.addEventListener("click", async () => {
    const qz = state.examQuiz;
    const isDrill = Boolean(state.examAttempt && state.examAttempt.is_mistake_drill);
    clearExamTimer();
    if (isDrill) {
      await openMistakesView(state.mistakesScope);
      return;
    }
    flushExamProgress().catch(() => {});
    showToast("Tiến độ làm bài đã được lưu tự động. Bạn có thể quay lại làm tiếp bất cứ lúc nào!", "info");
    await openQuizDetail(qz.id, qz);
  });

  const examCard = document.getElementById("exam-question-card");
  if (examCard) {
    bindExamQuestionCardEvents(examCard);
  }

  appEl.querySelectorAll('[data-action="jump-question"]').forEach((b) =>
    b.addEventListener("click", () => {
      state.examIndex = Number(b.dataset.idx);
      patchExamView();
    })
  );

  appEl.querySelectorAll('.exam-header-bar [data-action="confirm-submit-exam"]').forEach((b) =>
    b.addEventListener("click", openSubmitConfirmModal)
  );

  // Result Review events
  appEl.querySelectorAll('[data-action="review-filter"]').forEach((b) =>
    b.addEventListener("click", () => {
      state.reviewFilter = b.dataset.filter;
      render();
    })
  );

  appEl.querySelector('[data-action="retake-all"]')?.addEventListener("click", async (e) => {
    const qid = e.currentTarget.dataset.qid;
    const quiz = state.resultData.quiz;
    const attempt = await api.startAttempt(qid, { mode: "exam", force_new: true });
    enterExamPlayer(quiz, attempt);
  });

  appEl.querySelector('[data-action="retake-practice"]')?.addEventListener("click", async (e) => {
    const qid = e.currentTarget.dataset.qid;
    const quiz = state.resultData.quiz;
    const attempt = await api.startAttempt(qid, { mode: "practice", force_new: true });
    enterExamPlayer(quiz, attempt);
  });

  appEl.querySelector('[data-action="retake-shuffle"]')?.addEventListener("click", async (e) => {
    const qid = e.currentTarget.dataset.qid;
    const quiz = state.resultData.quiz;
    const attempt = await api.startAttempt(qid, {
      mode: "exam",
      force_new: true,
      shuffle_questions: true,
      shuffle_options: true,
    });
    enterExamPlayer(quiz, attempt);
  });

  appEl.querySelector('[data-action="retake-wrong"]')?.addEventListener("click", async (e) => {
    const qid = e.currentTarget.dataset.qid;
    const { attempt: oldAttempt, quiz } = state.resultData;
    const qMap = Object.fromEntries((quiz.questions || []).map((q) => [q.id, q]));
    const wrongIds = (oldAttempt.question_order || []).filter((id) => {
      const q = qMap[id];
      const chosen = oldAttempt.answers[id];
      return q && (chosen === undefined || Number(chosen) !== Number(q.correct_index));
    });
    const attempt = await api.startAttempt(qid, {
      mode: "practice",
      force_new: true,
      only_question_ids: wrongIds,
    });
    enterExamPlayer(quiz, attempt);
  });

  // Owner-only: Folder Reference Textbooks & AI Explanations
  appEl.querySelectorAll('[data-action="manage-folder-refs"]').forEach((b) =>
    b.addEventListener("click", () => {
      const f = state.folders.find((x) => x.id === b.dataset.id);
      if (f) openFolderReferencesModal(f);
    })
  );

  appEl.querySelectorAll('[data-action="explain-quiz-all"]').forEach((b) =>
    b.addEventListener("click", async () => {
      if (state.isBatchExplaining) return;
      const quizId = b.dataset.id;
      const onlyMissing = b.dataset.onlyMissing !== "0";
      if (!onlyMissing && !window.confirm("Viết lại lời giải chi tiết AI cho toàn bộ câu hỏi trong bộ đề này?")) {
        return;
      }
      state.isBatchExplaining = true;
      render();
      let sec = 0;
      const timer = setInterval(() => {
        sec += 1;
        const btnEl = document.getElementById("batch-explain-btn");
        if (btnEl) {
          btnEl.innerHTML = `<span class="spinner spinner-sm"></span> Đang tạo lời giải AI... (${sec}s)`;
        }
      }, 1000);
      try {
        const res = await api.explainAllQuestions(quizId, onlyMissing);
        if (state.activeQuiz && state.activeQuiz.id === quizId) {
          state.activeQuiz.questions = res.questions;
        }
        if (state.examQuiz && state.examQuiz.id === quizId) {
          state.examQuiz.questions = res.questions;
        }
        if (state.resultData && state.resultData.quiz && state.resultData.quiz.id === quizId) {
          state.resultData.quiz.questions = res.questions;
        }
        const refNote =
          res.used_reference_titles && res.used_reference_titles.length > 0
            ? ` (có đối chiếu: ${res.used_reference_titles.join(", ")})`
            : "";
        showToast(
          res.explained_count > 0
            ? `Đã tạo xong lời giải chi tiết cho ${res.explained_count}/${res.total_questions} câu và lưu lên đám mây${refNote}!`
            : "Tất cả câu hỏi trong bộ đề đã có lời giải chi tiết sẵn.",
          "success"
        );
      } catch (err) {
        if (err.message && err.message.includes("GEMINI_API_KEY")) {
          openAiKeyModal(err.message);
        } else {
          showToast(err.message, "error");
        }
      } finally {
        clearInterval(timer);
        state.isBatchExplaining = false;
        render();
      }
    })
  );

  appEl.querySelectorAll('[data-action="open-mistakes"]').forEach((b) =>
    b.addEventListener("click", () => {
      const scope = {};
      if (b.dataset.scopeFolder) scope.folderId = b.dataset.scopeFolder;
      if (b.dataset.scopeShare) scope.shareCode = b.dataset.scopeShare;
      if (b.dataset.scopeQuiz) scope.quizId = b.dataset.scopeQuiz;
      openMistakesView(scope);
    })
  );

  appEl.querySelectorAll('[data-action="back-to-mistakes"]').forEach((b) =>
    b.addEventListener("click", () => openMistakesView(state.mistakesScope))
  );

  appEl.querySelectorAll('[data-action="mistakes-filter"]').forEach((b) =>
    b.addEventListener("click", () => {
      state.mistakesFilter = b.dataset.filter;
      render();
    })
  );

  document.getElementById("mistakes-quiz-select")?.addEventListener("change", (e) => {
    state.mistakesQuizFilter = e.target.value;
    render();
  });

  document.getElementById("mistakes-shuffle-opt")?.addEventListener("change", (e) => {
    state.mistakesShuffle = e.target.checked;
  });

  appEl.querySelector('[data-action="start-mistakes-practice"]')?.addEventListener("click", () => {
    const items = getFilteredMistakeItems();
    startMistakeDrill(items, "practice");
  });

  appEl.querySelector('[data-action="start-mistakes-exam"]')?.addEventListener("click", () => {
    const items = getFilteredMistakeItems();
    startMistakeDrill(items, "exam");
  });

  appEl.querySelector('[data-action="retake-drill-wrong"]')?.addEventListener("click", () => {
    const { attempt: oldAtt, quiz } = state.resultData || {};
    if (!oldAtt || !quiz) return;
    const qMap = Object.fromEntries((quiz.questions || []).map((q) => [q.id, q]));
    const stillWrongItems = (oldAtt.question_order || [])
      .map((uid) => {
        const q = qMap[uid];
        const chosen = oldAtt.answers[uid];
        if (!q || (chosen !== undefined && Number(chosen) === Number(q.correct_index))) return null;
        return {
          uid: q.id,
          quiz_id: q._quiz_id,
          quiz_title: q._quiz_title || "",
          question_id: q._question_id,
          topic_id: q.topic_id,
          topic_title: q.topic_title,
          difficulty: q.difficulty,
          question: q.question,
          options: q.options,
          correct_index: q.correct_index,
          explanation: q.explanation,
          source_excerpt: q.source_excerpt,
        };
      })
      .filter(Boolean);
    startMistakeDrill(stillWrongItems, "practice");
  });

  // In Result View, bind single-question AI explain buttons (exam view binds inside examCard)
  if (state.view !== "exam") {
    appEl.querySelectorAll('[data-action="explain-question"]').forEach((b) =>
      b.addEventListener("click", () => handleExplainQuestionClick(b))
    );
  }
}

// ============================================================================
// Keyboard Shortcuts inside Exam Player
// ============================================================================

document.addEventListener("keydown", (e) => {
  if (state.view !== "exam" || !state.examAttempt || modalDialog.open) return;
  const tag = (e.target && e.target.tagName) || "";
  if (["INPUT", "TEXTAREA", "SELECT"].includes(tag)) return;

  const order = state.examAttempt.question_order || [];
  const qid = order[state.examIndex];
  const quiz = state.examQuiz;
  const q = (quiz.questions || []).find((x) => x.id === qid);
  if (!q) return;
  const optOrder = (state.examAttempt.option_orders && state.examAttempt.option_orders[qid]) || q.options.map((_, i) => i);

  if (e.key === "ArrowLeft" && state.examIndex > 0) {
    e.preventDefault();
    state.examIndex -= 1;
    patchExamView();
  } else if (e.key === "ArrowRight" && state.examIndex < order.length - 1) {
    e.preventDefault();
    state.examIndex += 1;
    patchExamView();
  } else if (e.key.toLowerCase() === "f") {
    e.preventDefault();
    const list = state.examAttempt.flagged || [];
    const pos = list.indexOf(qid);
    if (pos >= 0) list.splice(pos, 1);
    else list.push(qid);
    state.examAttempt.flagged = list;
    patchExamView();
    syncExamProgress();
  } else {
    const keyUpper = e.key.toUpperCase();
    let pickIdx = -1;
    if (["1", "2", "3", "4"].includes(keyUpper)) pickIdx = Number(keyUpper) - 1;
    else if (["A", "B", "C", "D"].includes(keyUpper)) pickIdx = keyUpper.charCodeAt(0) - 65;

    if (pickIdx >= 0 && pickIdx < optOrder.length) {
      e.preventDefault();
      if (state.examAttempt.mode === "practice" && state.examAttempt.answers[qid] !== undefined) {
        return;
      }
      state.examAttempt.answers[qid] = optOrder[pickIdx];
      patchExamView();
      syncExamProgress();
    }
  }
});

// ============================================================================
// Browser Back / Forward Navigation (History API popstate)
// ============================================================================

window.addEventListener("popstate", () => {
  closeModal();
  state.sidebarOpen = false;

  if (state.view === "exam" && state.examAttempt && state.examAttempt.status === "in_progress") {
    flushExamProgress().catch(() => {});
  }

  if (!state.user) {
    render();
    return;
  }

  restoreFromRoute({ fromHistory: true });
});

boot();
