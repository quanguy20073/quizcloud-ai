// API client with automatic device-token header & friendly Vietnamese error messages

const TOKEN_STORAGE_KEY = "quizcloud_device_token";
const FOLDER_ACCESS_KEY = "quizcloud_folder_access_token";

export function getStoredToken() {
  try {
    return localStorage.getItem(TOKEN_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

export function setStoredToken(token) {
  try {
    if (token) {
      localStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      localStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // ignore storage quota issues
  }
}

export function getFolderAccessToken() {
  try {
    return sessionStorage.getItem(FOLDER_ACCESS_KEY) || "";
  } catch {
    return "";
  }
}

export function setFolderAccessToken(token) {
  try {
    if (token) sessionStorage.setItem(FOLDER_ACCESS_KEY, token);
    else sessionStorage.removeItem(FOLDER_ACCESS_KEY);
  } catch {
    // ignore
  }
}

async function request(path, options = {}) {
  const headers = new Headers(options.headers || {});
  const token = getStoredToken();
  if (token) {
    headers.set("X-Device-Token", token);
  }
  const folderToken = getFolderAccessToken();
  if (folderToken && !headers.has("X-Folder-Access-Token")) {
    headers.set("X-Folder-Access-Token", folderToken);
  }
  if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const timeoutMs = options.timeoutMs || 110000;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  let res;
  try {
    res = await fetch(path, { ...options, headers, signal: controller.signal });
  } catch (err) {
    if (err && err.name === "AbortError") {
      throw new Error("Yêu cầu mất quá nhiều thời gian phản hồi (quá 110 giây). Vui lòng thử lại hoặc tách nhỏ tài liệu.");
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
  const text = await res.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  if (!res.ok) {
    const msg = (data && (data.detail || data.message)) || `Lỗi máy chủ (${res.status})`;
    const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    err.status = res.status;
    throw err;
  }
  return data;
}

export const api = {
  identify: () => request("/api/auth/identify"),
  register: (displayName, opts = {}) =>
    request("/api/auth/register", {
      method: "POST",
      body: JSON.stringify({
        display_name: displayName,
        guest_mode: Boolean(opts.guestMode),
        owner_access_code: opts.ownerAccessCode || "",
      }),
    }),
  resumeByIp: (userId) =>
    request("/api/auth/resume-by-ip", {
      method: "POST",
      body: JSON.stringify({ user_id: userId }),
    }),
  recover: (recoveryCode) =>
    request("/api/auth/recover", {
      method: "POST",
      body: JSON.stringify({ recovery_code: recoveryCode }),
    }),
  updateProfile: (displayName) =>
    request("/api/auth/me", {
      method: "PATCH",
      body: JSON.stringify({ display_name: displayName }),
    }),
  saveAiKey: (apiKey) =>
    request("/api/settings/ai-key", {
      method: "POST",
      body: JSON.stringify({ api_key: apiKey }),
    }),

  getWorkspace: () => request("/api/workspace"),
  listFolders: () => request("/api/folders"),
  createFolder: (name, color) =>
    request("/api/folders", {
      method: "POST",
      body: JSON.stringify({ name, color }),
    }),
  updateFolder: (id, payload) =>
    request(`/api/folders/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteFolder: (id) =>
    request(`/api/folders/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  addQuizzesToFolder: (folderId, quizIds, mode = "move") =>
    request(`/api/folders/${encodeURIComponent(folderId)}/add-quizzes`, {
      method: "POST",
      body: JSON.stringify({ quiz_ids: quizIds, mode }),
    }),
  listFolderReferences: (folderId) =>
    request(`/api/folders/${encodeURIComponent(folderId)}/references`),
  uploadFolderReference: (folderId, files, title = "") => {
    const fd = new FormData();
    for (const f of files) {
      fd.append("files", f);
    }
    if (title) fd.append("title", title);
    return request(`/api/folders/${encodeURIComponent(folderId)}/references`, {
      method: "POST",
      body: fd,
    });
  },
  deleteFolderReference: (folderId, refId) =>
    request(`/api/folders/${encodeURIComponent(folderId)}/references/${encodeURIComponent(refId)}`, {
      method: "DELETE",
    }),

  analyzeDocuments: (files, folderId, useDemo = false) => {
    const fd = new FormData();
    for (const f of files) {
      fd.append("files", f);
    }
    if (folderId) fd.append("folder_id", folderId);
    fd.append("use_demo", String(useDemo));
    return request("/api/blueprints/analyze", { method: "POST", body: fd });
  },
  createSampleBlueprint: (folderId) =>
    request(`/api/blueprints/sample${folderId ? `?folder_id=${encodeURIComponent(folderId)}` : ""}`, {
      method: "POST",
    }),
  getBlueprint: (id) => request(`/api/blueprints/${encodeURIComponent(id)}`),
  chatBlueprint: (id, payload) =>
    request(`/api/blueprints/${encodeURIComponent(id)}/chat`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  generateQuiz: (payload) =>
    request("/api/quizzes/generate", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  generateBatchQuizzes: (payload) =>
    request("/api/quizzes/generate-batch", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  listQuizzes: (folderId = "") =>
    request(`/api/quizzes${folderId ? `?folder_id=${encodeURIComponent(folderId)}` : ""}`),
  getQuiz: (id) => request(`/api/quizzes/${encodeURIComponent(id)}`),
  updateQuiz: (id, payload) =>
    request(`/api/quizzes/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteQuiz: (id) =>
    request(`/api/quizzes/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  explainQuestion: (quizId, questionId, force = false) =>
    request(`/api/quizzes/${encodeURIComponent(quizId)}/questions/${encodeURIComponent(questionId)}/explain`, {
      method: "POST",
      body: JSON.stringify({ force: Boolean(force) }),
    }),
  explainAllQuestions: (quizId, onlyMissing = true) =>
    request(`/api/quizzes/${encodeURIComponent(quizId)}/explain-all`, {
      method: "POST",
      body: JSON.stringify({ only_missing: Boolean(onlyMissing) }),
    }),

  getPublicCatalog: () => request("/api/public/catalog"),
  getSharedQuiz: (shareCode) => request(`/api/share/${encodeURIComponent(shareCode)}`),
  cloneSharedQuiz: (shareCode, folderId = "") =>
    request(
      `/api/share/${encodeURIComponent(shareCode)}/clone${folderId ? `?folder_id=${encodeURIComponent(folderId)}` : ""}`,
      { method: "POST" }
    ),
  getSharedFolder: (shareCode) => request(`/api/share/folder/${encodeURIComponent(shareCode)}`),
  unlockSharedFolder: (shareCode, password) =>
    request(`/api/share/folder/${encodeURIComponent(shareCode)}/unlock`, {
      method: "POST",
      body: JSON.stringify({ password }),
    }),
  cloneSharedFolder: (shareCode) =>
    request(`/api/share/folder/${encodeURIComponent(shareCode)}/clone`, {
      method: "POST",
    }),

  startAttempt: (quizId, payload = {}) =>
    request(`/api/quizzes/${encodeURIComponent(quizId)}/attempts/start`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getAttempt: (attemptId) => request(`/api/attempts/${encodeURIComponent(attemptId)}`),
  saveAttemptProgress: (attemptId, answers, flagged) =>
    request(`/api/attempts/${encodeURIComponent(attemptId)}/progress`, {
      method: "PATCH",
      body: JSON.stringify({ answers, flagged }),
    }),
  submitAttempt: (attemptId, answers, flagged) =>
    request(`/api/attempts/${encodeURIComponent(attemptId)}/submit`, {
      method: "POST",
      body: JSON.stringify({ answers, flagged }),
    }),
  getAttemptResult: (attemptId) => request(`/api/attempts/${encodeURIComponent(attemptId)}/result`),
  listQuizAttempts: (quizId) => request(`/api/quizzes/${encodeURIComponent(quizId)}/attempts`),

  getMistakes: (params = {}) => {
    const qs = new URLSearchParams();
    if (params.folderId) qs.set("folder_id", params.folderId);
    if (params.shareCode) qs.set("share_code", params.shareCode);
    if (params.quizId) qs.set("quiz_id", params.quizId);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request(`/api/mistakes${suffix}`);
  },
  submitMistakeReview: (answers) =>
    request("/api/mistakes/submit-review", {
      method: "POST",
      body: JSON.stringify({ answers }),
    }),
};
