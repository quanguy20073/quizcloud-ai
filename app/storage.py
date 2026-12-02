from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
import httpx

from app.config import Settings, get_settings


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_iso(ts: str) -> datetime:
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def compute_remaining_seconds(started_at: str, duration_seconds: int, status: str) -> int:
    if status == "submitted":
        return 0
    elapsed = (datetime.now(timezone.utc) - parse_iso(started_at)).total_seconds()
    return max(0, int(round(duration_seconds - elapsed)))


FOLDER_REFERENCE_MARKER = "__FOLDER_REFERENCE__"


class StorageBackend:
    """Unified storage interface backed by Supabase PostgreSQL or local SQLite."""

    mode: str = "sqlite"

    # Users
    def get_user_by_token(self, device_token: str) -> Optional[Dict[str, Any]]: ...
    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]: ...
    def get_user_by_recovery_code(self, code: str) -> Optional[Dict[str, Any]]: ...
    def find_users_by_ip(self, ip: str, limit: int = 8) -> List[Dict[str, Any]]: ...
    def create_user(self, display_name: str, recovery_code: str, device_token: str, last_ip: str) -> Dict[str, Any]: ...
    def update_user(self, user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]: ...

    # Folders
    def list_folders(self, user_id: str) -> List[Dict[str, Any]]: ...
    def get_folder(self, folder_id: str) -> Optional[Dict[str, Any]]: ...
    def get_folder_by_share_code(self, share_code: str) -> Optional[Dict[str, Any]]: ...
    def create_folder(self, user_id: str, name: str, color: str = "#7C3AED") -> Dict[str, Any]: ...
    def update_folder(self, folder_id: str, user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]: ...
    def delete_folder(self, folder_id: str, user_id: str) -> bool: ...

    # Quizzes by folder & public showcase (for shared folder & Free Access portal)
    def list_quizzes_in_folder(self, folder_id: str) -> List[Dict[str, Any]]: ...
    def list_public_shared_folders(self) -> List[Dict[str, Any]]: ...
    def list_public_shared_quizzes(self) -> List[Dict[str, Any]]: ...

    # Blueprints & Folder Reference Textbooks
    def create_blueprint(self, data: Dict[str, Any]) -> Dict[str, Any]: ...
    def get_blueprint(self, blueprint_id: str) -> Optional[Dict[str, Any]]: ...
    def list_folder_references(self, user_id: str, folder_id: Optional[str] = None) -> List[Dict[str, Any]]: ...
    def get_folder_references_with_content(self, user_id: str, folder_id: str) -> List[Dict[str, Any]]: ...
    def delete_blueprint(self, blueprint_id: str, user_id: str) -> bool: ...

    # Quizzes
    def list_quizzes(self, user_id: str, folder_id: Optional[str] = None) -> List[Dict[str, Any]]: ...
    def get_quiz(self, quiz_id: str) -> Optional[Dict[str, Any]]: ...
    def get_quiz_by_share_code(self, share_code: str) -> Optional[Dict[str, Any]]: ...
    def create_quiz(self, data: Dict[str, Any]) -> Dict[str, Any]: ...
    def create_quizzes_bulk(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]: ...
    def update_quiz(self, quiz_id: str, user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]: ...
    def delete_quiz(self, quiz_id: str, user_id: str) -> bool: ...

    # Attempts
    def list_attempts(self, quiz_id: str, user_id: str) -> List[Dict[str, Any]]: ...
    def list_user_attempts(self, user_id: str) -> List[Dict[str, Any]]: ...
    def list_user_attempt_stats(self, user_id: str) -> List[Dict[str, Any]]: ...
    def get_attempt(self, attempt_id: str) -> Optional[Dict[str, Any]]: ...
    def get_active_attempt(self, quiz_id: str, user_id: str) -> Optional[Dict[str, Any]]: ...
    def create_attempt(self, data: Dict[str, Any]) -> Dict[str, Any]: ...
    def update_attempt(self, attempt_id: str, user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]: ...


class SQLiteStorage(StorageBackend):
    mode = "sqlite"

    def __init__(self, db_path: str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS qc_users (
                    id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    recovery_code TEXT NOT NULL UNIQUE,
                    device_token TEXT NOT NULL UNIQUE,
                    last_ip TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_qc_users_ip ON qc_users(last_ip);

                CREATE TABLE IF NOT EXISTS qc_folders (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES qc_users(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    color TEXT NOT NULL DEFAULT '#7C3AED',
                    is_shared INTEGER NOT NULL DEFAULT 0,
                    share_code TEXT UNIQUE,
                    share_password_hash TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_qc_folders_user ON qc_folders(user_id);
                CREATE INDEX IF NOT EXISTS idx_qc_folders_share ON qc_folders(share_code);

                CREATE TABLE IF NOT EXISTS qc_blueprints (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES qc_users(id) ON DELETE CASCADE,
                    folder_id TEXT,
                    source_files TEXT NOT NULL DEFAULT '[]',
                    document_title TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    extracted_content TEXT NOT NULL DEFAULT '',
                    reading_quality_note TEXT NOT NULL DEFAULT '',
                    topics TEXT NOT NULL DEFAULT '[]',
                    question_bank TEXT NOT NULL DEFAULT '[]',
                    suggested_duration_minutes INTEGER NOT NULL DEFAULT 15,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS qc_quizzes (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES qc_users(id) ON DELETE CASCADE,
                    folder_id TEXT NOT NULL REFERENCES qc_folders(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    source_files TEXT NOT NULL DEFAULT '[]',
                    duration_minutes INTEGER NOT NULL DEFAULT 15,
                    blueprint TEXT NOT NULL DEFAULT '{}',
                    questions TEXT NOT NULL DEFAULT '[]',
                    is_shared INTEGER NOT NULL DEFAULT 0,
                    share_code TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_qc_quizzes_user ON qc_quizzes(user_id);
                CREATE INDEX IF NOT EXISTS idx_qc_quizzes_folder ON qc_quizzes(folder_id);
                CREATE INDEX IF NOT EXISTS idx_qc_quizzes_share ON qc_quizzes(share_code);

                CREATE TABLE IF NOT EXISTS qc_attempts (
                    id TEXT PRIMARY KEY,
                    quiz_id TEXT NOT NULL REFERENCES qc_quizzes(id) ON DELETE CASCADE,
                    user_id TEXT NOT NULL REFERENCES qc_users(id) ON DELETE CASCADE,
                    user_name TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'exam',
                    status TEXT NOT NULL DEFAULT 'in_progress',
                    question_order TEXT NOT NULL DEFAULT '[]',
                    option_orders TEXT NOT NULL DEFAULT '{}',
                    answers TEXT NOT NULL DEFAULT '{}',
                    flagged TEXT NOT NULL DEFAULT '[]',
                    duration_seconds INTEGER NOT NULL DEFAULT 900,
                    started_at TEXT NOT NULL,
                    submitted_at TEXT,
                    score_correct INTEGER NOT NULL DEFAULT 0,
                    score_total INTEGER NOT NULL DEFAULT 0,
                    score_percent REAL NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_qc_attempts_quiz_user ON qc_attempts(quiz_id, user_id);
                """
            )
            # Safe auto-migrations for existing SQLite databases
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(qc_blueprints)").fetchall()}
            if "question_bank" not in cols:
                conn.execute("ALTER TABLE qc_blueprints ADD COLUMN question_bank TEXT NOT NULL DEFAULT '[]'")
            att_cols = {r["name"] for r in conn.execute("PRAGMA table_info(qc_attempts)").fetchall()}
            if "mode" not in att_cols:
                conn.execute("ALTER TABLE qc_attempts ADD COLUMN mode TEXT NOT NULL DEFAULT 'exam'")
            folder_cols = {r["name"] for r in conn.execute("PRAGMA table_info(qc_folders)").fetchall()}
            if "is_shared" not in folder_cols:
                conn.execute("ALTER TABLE qc_folders ADD COLUMN is_shared INTEGER NOT NULL DEFAULT 0")
            if "share_code" not in folder_cols:
                conn.execute("ALTER TABLE qc_folders ADD COLUMN share_code TEXT")
            if "share_password_hash" not in folder_cols:
                conn.execute("ALTER TABLE qc_folders ADD COLUMN share_password_hash TEXT")

    @staticmethod
    def _decode_row(row: Optional[sqlite3.Row], json_fields: tuple[str, ...] = (), bool_fields: tuple[str, ...] = ()) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        d = dict(row)
        for k in json_fields:
            if k in d and isinstance(d[k], str):
                try:
                    d[k] = json.loads(d[k])
                except Exception:
                    d[k] = [] if k.endswith("s") or k in ("flagged", "question_order") else {}
        for k in bool_fields:
            if k in d:
                d[k] = bool(d[k])
        return d

    # --- Users ---
    def get_user_by_token(self, device_token: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM qc_users WHERE device_token = ?", (device_token,)).fetchone()
            return self._decode_row(row)

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM qc_users WHERE id = ?", (user_id,)).fetchone()
            return self._decode_row(row)

    def get_user_by_recovery_code(self, code: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM qc_users WHERE UPPER(recovery_code) = UPPER(?)", (code.strip(),)).fetchone()
            return self._decode_row(row)

    def find_users_by_ip(self, ip: str, limit: int = 8) -> List[Dict[str, Any]]:
        if not ip:
            return []
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM qc_users WHERE last_ip = ? ORDER BY updated_at DESC LIMIT ?",
                (ip, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def create_user(self, display_name: str, recovery_code: str, device_token: str, last_ip: str) -> Dict[str, Any]:
        now = utc_now_iso()
        uid = str(uuid.uuid4())
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO qc_users (id, display_name, recovery_code, device_token, last_ip, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (uid, display_name, recovery_code.upper(), device_token, last_ip, now, now),
            )
        return {
            "id": uid,
            "display_name": display_name,
            "recovery_code": recovery_code.upper(),
            "device_token": device_token,
            "last_ip": last_ip,
            "created_at": now,
            "updated_at": now,
        }

    def update_user(self, user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"display_name", "last_ip", "device_token"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        updates["updated_at"] = utc_now_iso()
        sets = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [user_id]
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE qc_users SET {sets} WHERE id = ?", params)
            row = conn.execute("SELECT * FROM qc_users WHERE id = ?", (user_id,)).fetchone()
            return self._decode_row(row)

    # --- Folders ---
    def list_folders(self, user_id: str) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM qc_folders WHERE user_id = ? ORDER BY created_at ASC",
                (user_id,),
            ).fetchall()
            return [self._decode_row(r, bool_fields=("is_shared",)) for r in rows]

    def get_folder(self, folder_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM qc_folders WHERE id = ?", (folder_id,)).fetchone()
            return self._decode_row(row, bool_fields=("is_shared",))

    def get_folder_by_share_code(self, share_code: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM qc_folders WHERE share_code = ? AND is_shared = 1",
                (share_code.strip(),),
            ).fetchone()
            return self._decode_row(row, bool_fields=("is_shared",))

    def create_folder(self, user_id: str, name: str, color: str = "#7C3AED") -> Dict[str, Any]:
        now = utc_now_iso()
        fid = str(uuid.uuid4())
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO qc_folders (id, user_id, name, color, is_shared, share_code, share_password_hash, created_at, updated_at) VALUES (?, ?, ?, ?, 0, NULL, NULL, ?, ?)",
                (fid, user_id, name, color, now, now),
            )
        return {
            "id": fid,
            "user_id": user_id,
            "name": name,
            "color": color,
            "is_shared": False,
            "share_code": None,
            "share_password_hash": None,
            "created_at": now,
            "updated_at": now,
        }

    def update_folder(self, folder_id: str, user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"name", "color", "is_shared", "share_code", "share_password_hash"}
        updates: Dict[str, Any] = {}
        for k, v in fields.items():
            if k in allowed:
                if k == "is_shared":
                    updates[k] = 1 if v else 0
                else:
                    updates[k] = v
        if not updates:
            return self.get_folder(folder_id)
        updates["updated_at"] = utc_now_iso()
        sets = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [folder_id, user_id]
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE qc_folders SET {sets} WHERE id = ? AND user_id = ?", params)
            row = conn.execute("SELECT * FROM qc_folders WHERE id = ? AND user_id = ?", (folder_id, user_id)).fetchone()
            return self._decode_row(row, bool_fields=("is_shared",))

    def delete_folder(self, folder_id: str, user_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM qc_folders WHERE id = ? AND user_id = ?", (folder_id, user_id))
            return cur.rowcount > 0

    def list_quizzes_in_folder(self, folder_id: str) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM qc_quizzes WHERE folder_id = ? ORDER BY created_at ASC",
                (folder_id,),
            ).fetchall()
            return [
                self._decode_row(r, json_fields=("source_files", "blueprint", "questions"), bool_fields=("is_shared",))
                for r in rows
            ]

    def list_public_shared_folders(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM qc_folders WHERE is_shared = 1 AND share_code IS NOT NULL ORDER BY created_at DESC"
            ).fetchall()
            return [self._decode_row(r, bool_fields=("is_shared",)) for r in rows]

    def list_public_shared_quizzes(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM qc_quizzes WHERE is_shared = 1 ORDER BY created_at ASC"
            ).fetchall()
            return [
                self._decode_row(r, json_fields=("source_files", "blueprint", "questions"), bool_fields=("is_shared",))
                for r in rows
            ]

    # --- Blueprints ---
    def create_blueprint(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        bid = data.get("id") or str(uuid.uuid4())
        record = {
            "id": bid,
            "user_id": data["user_id"],
            "folder_id": data.get("folder_id"),
            "source_files": data.get("source_files", []),
            "document_title": data["document_title"],
            "summary": data.get("summary", ""),
            "extracted_content": data.get("extracted_content", ""),
            "reading_quality_note": data.get("reading_quality_note", ""),
            "topics": data.get("topics", []),
            "question_bank": data.get("question_bank", []),
            "suggested_duration_minutes": int(data.get("suggested_duration_minutes", 15)),
            "created_at": now,
        }
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO qc_blueprints
                (id, user_id, folder_id, source_files, document_title, summary, extracted_content,
                 reading_quality_note, topics, question_bank, suggested_duration_minutes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["id"],
                    record["user_id"],
                    record["folder_id"],
                    json.dumps(record["source_files"], ensure_ascii=False),
                    record["document_title"],
                    record["summary"],
                    record["extracted_content"],
                    record["reading_quality_note"],
                    json.dumps(record["topics"], ensure_ascii=False),
                    json.dumps(record["question_bank"], ensure_ascii=False),
                    record["suggested_duration_minutes"],
                    record["created_at"],
                ),
            )
        return record

    def get_blueprint(self, blueprint_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM qc_blueprints WHERE id = ?", (blueprint_id,)).fetchone()
            return self._decode_row(row, json_fields=("source_files", "topics", "question_bank"))

    def list_folder_references(self, user_id: str, folder_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if folder_id:
                rows = conn.execute(
                    """
                    SELECT id, user_id, folder_id, source_files, document_title, summary,
                           LENGTH(extracted_content) AS char_count, created_at
                    FROM qc_blueprints
                    WHERE user_id = ? AND folder_id = ? AND reading_quality_note = ?
                    ORDER BY created_at DESC
                    """,
                    (user_id, folder_id, FOLDER_REFERENCE_MARKER),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, user_id, folder_id, source_files, document_title, summary,
                           LENGTH(extracted_content) AS char_count, created_at
                    FROM qc_blueprints
                    WHERE user_id = ? AND reading_quality_note = ?
                    ORDER BY created_at DESC
                    """,
                    (user_id, FOLDER_REFERENCE_MARKER),
                ).fetchall()
            return [self._decode_row(r, json_fields=("source_files",)) for r in rows]

    def get_folder_references_with_content(self, user_id: str, folder_id: str) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, user_id, folder_id, source_files, document_title, summary, extracted_content, created_at
                FROM qc_blueprints
                WHERE user_id = ? AND folder_id = ? AND reading_quality_note = ?
                ORDER BY created_at DESC
                """,
                (user_id, folder_id, FOLDER_REFERENCE_MARKER),
            ).fetchall()
            return [self._decode_row(r, json_fields=("source_files",)) for r in rows]

    def delete_blueprint(self, blueprint_id: str, user_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM qc_blueprints WHERE id = ? AND user_id = ?", (blueprint_id, user_id))
            return cur.rowcount > 0

    # --- Quizzes ---
    def list_quizzes(self, user_id: str, folder_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if folder_id:
                rows = conn.execute(
                    "SELECT * FROM qc_quizzes WHERE user_id = ? AND folder_id = ? ORDER BY created_at DESC",
                    (user_id, folder_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM qc_quizzes WHERE user_id = ? ORDER BY created_at DESC",
                    (user_id,),
                ).fetchall()
            return [
                self._decode_row(r, json_fields=("source_files", "blueprint", "questions"), bool_fields=("is_shared",))
                for r in rows
            ]

    def get_quiz(self, quiz_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM qc_quizzes WHERE id = ?", (quiz_id,)).fetchone()
            return self._decode_row(row, json_fields=("source_files", "blueprint", "questions"), bool_fields=("is_shared",))

    def get_quiz_by_share_code(self, share_code: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM qc_quizzes WHERE share_code = ? AND is_shared = 1",
                (share_code.strip(),),
            ).fetchone()
            return self._decode_row(row, json_fields=("source_files", "blueprint", "questions"), bool_fields=("is_shared",))

    def create_quiz(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        qid = data.get("id") or str(uuid.uuid4())
        record = {
            "id": qid,
            "user_id": data["user_id"],
            "folder_id": data["folder_id"],
            "title": data["title"],
            "description": data.get("description", ""),
            "source_files": data.get("source_files", []),
            "duration_minutes": int(data.get("duration_minutes", 15)),
            "blueprint": data.get("blueprint", {}),
            "questions": data.get("questions", []),
            "is_shared": bool(data.get("is_shared", False)),
            "share_code": data.get("share_code"),
            "created_at": now,
            "updated_at": now,
        }
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO qc_quizzes
                (id, user_id, folder_id, title, description, source_files, duration_minutes,
                 blueprint, questions, is_shared, share_code, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["id"],
                    record["user_id"],
                    record["folder_id"],
                    record["title"],
                    record["description"],
                    json.dumps(record["source_files"], ensure_ascii=False),
                    record["duration_minutes"],
                    json.dumps(record["blueprint"], ensure_ascii=False),
                    json.dumps(record["questions"], ensure_ascii=False),
                    1 if record["is_shared"] else 0,
                    record["share_code"],
                    record["created_at"],
                    record["updated_at"],
                ),
            )
        return record

    def create_quizzes_bulk(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not items:
            return []
        now = utc_now_iso()
        records: List[Dict[str, Any]] = []
        rows_to_insert = []
        for data in items:
            rec = {
                "id": data.get("id") or str(uuid.uuid4()),
                "user_id": data["user_id"],
                "folder_id": data["folder_id"],
                "title": data["title"],
                "description": data.get("description", ""),
                "source_files": data.get("source_files", []),
                "duration_minutes": int(data.get("duration_minutes", 15)),
                "blueprint": data.get("blueprint", {}),
                "questions": data.get("questions", []),
                "is_shared": bool(data.get("is_shared", False)),
                "share_code": data.get("share_code"),
                "created_at": now,
                "updated_at": now,
            }
            records.append(rec)
            rows_to_insert.append(
                (
                    rec["id"],
                    rec["user_id"],
                    rec["folder_id"],
                    rec["title"],
                    rec["description"],
                    json.dumps(rec["source_files"], ensure_ascii=False),
                    rec["duration_minutes"],
                    json.dumps(rec["blueprint"], ensure_ascii=False),
                    json.dumps(rec["questions"], ensure_ascii=False),
                    1 if rec["is_shared"] else 0,
                    rec["share_code"],
                    rec["created_at"],
                    rec["updated_at"],
                )
            )
        with self._lock, self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO qc_quizzes
                (id, user_id, folder_id, title, description, source_files, duration_minutes,
                 blueprint, questions, is_shared, share_code, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )
        return records

    def update_quiz(self, quiz_id: str, user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"title", "folder_id", "duration_minutes", "is_shared", "share_code", "description", "questions"}
        updates: Dict[str, Any] = {}
        for k, v in fields.items():
            if k in allowed:
                if k == "is_shared":
                    updates[k] = 1 if v else 0
                elif k == "questions":
                    updates[k] = json.dumps(v, ensure_ascii=False)
                else:
                    updates[k] = v
        if not updates:
            return self.get_quiz(quiz_id)
        updates["updated_at"] = utc_now_iso()
        sets = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [quiz_id, user_id]
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE qc_quizzes SET {sets} WHERE id = ? AND user_id = ?", params)
            row = conn.execute("SELECT * FROM qc_quizzes WHERE id = ? AND user_id = ?", (quiz_id, user_id)).fetchone()
            return self._decode_row(row, json_fields=("source_files", "blueprint", "questions"), bool_fields=("is_shared",))

    def delete_quiz(self, quiz_id: str, user_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM qc_quizzes WHERE id = ? AND user_id = ?", (quiz_id, user_id))
            return cur.rowcount > 0

    # --- Attempts ---
    def list_attempts(self, quiz_id: str, user_id: str) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM qc_attempts WHERE quiz_id = ? AND user_id = ? ORDER BY started_at DESC",
                (quiz_id, user_id),
            ).fetchall()
            return [
                self._decode_row(r, json_fields=("question_order", "option_orders", "answers", "flagged"))
                for r in rows
            ]

    def list_user_attempts(self, user_id: str) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM qc_attempts WHERE user_id = ? ORDER BY updated_at DESC",
                (user_id,),
            ).fetchall()
            return [
                self._decode_row(r, json_fields=("question_order", "option_orders", "answers", "flagged"))
                for r in rows
            ]

    def list_user_attempt_stats(self, user_id: str) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, quiz_id, mode, status, score_correct, score_total, score_percent, submitted_at, updated_at
                FROM qc_attempts
                WHERE user_id = ?
                ORDER BY updated_at DESC
                """,
                (user_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_attempt(self, attempt_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM qc_attempts WHERE id = ?", (attempt_id,)).fetchone()
            return self._decode_row(row, json_fields=("question_order", "option_orders", "answers", "flagged"))

    def get_active_attempt(self, quiz_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM qc_attempts WHERE quiz_id = ? AND user_id = ? AND status = 'in_progress' ORDER BY started_at DESC LIMIT 1",
                (quiz_id, user_id),
            ).fetchone()
            return self._decode_row(row, json_fields=("question_order", "option_orders", "answers", "flagged"))

    def create_attempt(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        aid = data.get("id") or str(uuid.uuid4())
        record = {
            "id": aid,
            "quiz_id": data["quiz_id"],
            "user_id": data["user_id"],
            "user_name": data.get("user_name", ""),
            "mode": data.get("mode", "exam"),
            "status": data.get("status", "in_progress"),
            "question_order": data.get("question_order", []),
            "option_orders": data.get("option_orders", {}),
            "answers": data.get("answers", {}),
            "flagged": data.get("flagged", []),
            "duration_seconds": int(data.get("duration_seconds", 900)),
            "started_at": data.get("started_at", now),
            "submitted_at": data.get("submitted_at"),
            "score_correct": int(data.get("score_correct", 0)),
            "score_total": int(data.get("score_total", 0)),
            "score_percent": float(data.get("score_percent", 0.0)),
            "updated_at": now,
        }
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO qc_attempts
                (id, quiz_id, user_id, user_name, mode, status, question_order, option_orders,
                 answers, flagged, duration_seconds, started_at, submitted_at,
                 score_correct, score_total, score_percent, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["id"],
                    record["quiz_id"],
                    record["user_id"],
                    record["user_name"],
                    record["mode"],
                    record["status"],
                    json.dumps(record["question_order"], ensure_ascii=False),
                    json.dumps(record["option_orders"], ensure_ascii=False),
                    json.dumps(record["answers"], ensure_ascii=False),
                    json.dumps(record["flagged"], ensure_ascii=False),
                    record["duration_seconds"],
                    record["started_at"],
                    record["submitted_at"],
                    record["score_correct"],
                    record["score_total"],
                    record["score_percent"],
                    record["updated_at"],
                ),
            )
        return record

    def update_attempt(self, attempt_id: str, user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        json_cols = {"question_order", "option_orders", "answers", "flagged"}
        allowed = {"status", "answers", "flagged", "submitted_at", "score_correct", "score_total", "score_percent"}
        updates: Dict[str, Any] = {}
        for k, v in fields.items():
            if k in allowed:
                updates[k] = json.dumps(v, ensure_ascii=False) if k in json_cols else v
        updates["updated_at"] = utc_now_iso()
        sets = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [attempt_id, user_id]
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE qc_attempts SET {sets} WHERE id = ? AND user_id = ?", params)
            row = conn.execute("SELECT * FROM qc_attempts WHERE id = ? AND user_id = ?", (attempt_id, user_id)).fetchone()
            return self._decode_row(row, json_fields=("question_order", "option_orders", "answers", "flagged"))


class SupabaseStorage(StorageBackend):
    """Cloud PostgreSQL persistence via Supabase PostgREST API (zero native driver dependencies)."""

    mode = "supabase"

    def __init__(self, url: str, service_role_key: str):
        clean_url = url.strip().rstrip("/")
        if clean_url.endswith("/rest/v1"):
            clean_url = clean_url[: -len("/rest/v1")]
        self.base_url = clean_url + "/rest/v1"
        clean_key = service_role_key.strip()
        self.headers = {
            "apikey": clean_key,
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        }
        # Only attach Bearer JWT header for legacy 3-part JWT keys (eyJ...);
        # newer Supabase sb_secret_... keys authenticate via apikey header alone.
        if clean_key.count(".") == 2:
            self.headers["Authorization"] = f"Bearer {clean_key}"
        self._client = httpx.Client(timeout=30.0)
        self._token_cache: Dict[str, tuple[float, Dict[str, Any]]] = {}
        self._read_cache: Dict[str, tuple[float, Any]] = {}
        self._cache_lock = threading.Lock()

    def _cache_get(self, key: str) -> Any:
        now = time.monotonic()
        with self._cache_lock:
            hit = self._read_cache.get(key)
            if hit and hit[0] > now:
                val = hit[1]
                if isinstance(val, list):
                    return [dict(x) if isinstance(x, dict) else x for x in val]
                if isinstance(val, dict):
                    return dict(val)
                return val
        return None

    def _cache_set(self, key: str, value: Any, ttl: float = 25.0) -> None:
        with self._cache_lock:
            if len(self._read_cache) > 256:
                self._read_cache.clear()
            self._read_cache[key] = (time.monotonic() + ttl, value)

    def _cache_invalidate(self, *prefixes: str) -> None:
        with self._cache_lock:
            if not prefixes:
                self._read_cache.clear()
                return
            for k in list(self._read_cache.keys()):
                if any(k.startswith(p) for p in prefixes):
                    self._read_cache.pop(k, None)

    def _request(
        self,
        method: str,
        table: str,
        params: Optional[Dict[str, str]] = None,
        payload: Any = None,
        prefer_minimal: bool = False,
    ) -> Any:
        url = f"{self.base_url}/{table}"
        headers = self.headers
        if prefer_minimal:
            headers = {**self.headers, "Prefer": "return=minimal"}
        resp = self._client.request(method, url, headers=headers, params=params, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"Supabase error ({resp.status_code}) on {table}: {resp.text[:300]}")
        if not resp.text or prefer_minimal:
            return []
        return resp.json()

    # --- Users ---
    def get_user_by_token(self, device_token: str) -> Optional[Dict[str, Any]]:
        now = time.monotonic()
        with self._cache_lock:
            cached = self._token_cache.get(device_token)
            if cached and cached[0] > now:
                return dict(cached[1])
        rows = self._request("GET", "qc_users", {"device_token": f"eq.{device_token}", "limit": "1"})
        if rows:
            with self._cache_lock:
                self._token_cache[device_token] = (now + 300.0, dict(rows[0]))
            return rows[0]
        return None

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        rows = self._request("GET", "qc_users", {"id": f"eq.{user_id}", "limit": "1"})
        return rows[0] if rows else None

    def get_user_by_recovery_code(self, code: str) -> Optional[Dict[str, Any]]:
        rows = self._request("GET", "qc_users", {"recovery_code": f"eq.{code.strip().upper()}", "limit": "1"})
        return rows[0] if rows else None

    def find_users_by_ip(self, ip: str, limit: int = 8) -> List[Dict[str, Any]]:
        if not ip:
            return []
        return self._request(
            "GET",
            "qc_users",
            {"last_ip": f"eq.{ip}", "order": "updated_at.desc", "limit": str(limit)},
        )

    def create_user(self, display_name: str, recovery_code: str, device_token: str, last_ip: str) -> Dict[str, Any]:
        now = utc_now_iso()
        payload = {
            "id": str(uuid.uuid4()),
            "display_name": display_name,
            "recovery_code": recovery_code.upper(),
            "device_token": device_token,
            "last_ip": last_ip,
            "created_at": now,
            "updated_at": now,
        }
        rows = self._request("POST", "qc_users", payload=payload)
        return rows[0]

    def update_user(self, user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"display_name", "last_ip", "device_token"}
        payload = {k: v for k, v in fields.items() if k in allowed}
        payload["updated_at"] = utc_now_iso()
        rows = self._request("PATCH", "qc_users", {"id": f"eq.{user_id}"}, payload=payload)
        if rows:
            tok = rows[0].get("device_token")
            if tok:
                with self._cache_lock:
                    self._token_cache[tok] = (time.monotonic() + 300.0, dict(rows[0]))
            return rows[0]
        return None

    # --- Folders ---
    def list_folders(self, user_id: str) -> List[Dict[str, Any]]:
        ck = f"folders:{user_id}"
        cached = self._cache_get(ck)
        if cached is not None:
            return cached
        rows = self._request("GET", "qc_folders", {"user_id": f"eq.{user_id}", "order": "created_at.asc"})
        self._cache_set(ck, rows, ttl=25.0)
        return [dict(r) for r in rows]

    def get_folder(self, folder_id: str) -> Optional[Dict[str, Any]]:
        ck = f"folder:{folder_id}"
        cached = self._cache_get(ck)
        if cached is not None:
            return cached
        rows = self._request("GET", "qc_folders", {"id": f"eq.{folder_id}", "limit": "1"})
        if rows:
            self._cache_set(ck, rows[0], ttl=25.0)
            return dict(rows[0])
        return None

    def get_folder_by_share_code(self, share_code: str) -> Optional[Dict[str, Any]]:
        rows = self._request(
            "GET",
            "qc_folders",
            {"share_code": f"eq.{share_code.strip()}", "is_shared": "eq.true", "limit": "1"},
        )
        return rows[0] if rows else None

    def create_folder(self, user_id: str, name: str, color: str = "#7C3AED") -> Dict[str, Any]:
        now = utc_now_iso()
        payload = {
            "id": str(uuid.uuid4()),
            "user_id": user_id,
            "name": name,
            "color": color,
            "created_at": now,
            "updated_at": now,
        }
        rows = self._request("POST", "qc_folders", payload=payload)
        self._cache_invalidate(f"folders:{user_id}", "public:")
        return rows[0]

    def update_folder(self, folder_id: str, user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"name", "color", "is_shared", "share_code", "share_password_hash"}
        payload = {k: v for k, v in fields.items() if k in allowed}
        if not payload:
            return self.get_folder(folder_id)
        payload["updated_at"] = utc_now_iso()
        rows = self._request(
            "PATCH",
            "qc_folders",
            {"id": f"eq.{folder_id}", "user_id": f"eq.{user_id}"},
            payload=payload,
        )
        self._cache_invalidate(f"folders:{user_id}", f"folder:{folder_id}", "public:")
        return rows[0] if rows else None

    def delete_folder(self, folder_id: str, user_id: str) -> bool:
        rows = self._request("DELETE", "qc_folders", {"id": f"eq.{folder_id}", "user_id": f"eq.{user_id}"})
        self._cache_invalidate(f"folders:{user_id}", f"folder:{folder_id}", f"quizzes:{user_id}", f"folder_quizzes:{folder_id}", "public:")
        return bool(rows)

    def list_quizzes_in_folder(self, folder_id: str) -> List[Dict[str, Any]]:
        ck = f"folder_quizzes:{folder_id}"
        cached = self._cache_get(ck)
        if cached is not None:
            return cached
        rows = self._request(
            "GET",
            "qc_quizzes",
            {
                "folder_id": f"eq.{folder_id}",
                "select": "id,user_id,folder_id,title,description,source_files,duration_minutes,questions,is_shared,share_code,created_at,updated_at",
                "order": "created_at.asc",
            },
        )
        self._cache_set(ck, rows, ttl=25.0)
        return [dict(r) for r in rows]

    def list_public_shared_folders(self) -> List[Dict[str, Any]]:
        ck = "public:folders"
        cached = self._cache_get(ck)
        if cached is not None:
            return cached
        rows = self._request(
            "GET",
            "qc_folders",
            {
                "is_shared": "eq.true",
                "share_code": "not.is.null",
                "order": "created_at.desc",
            },
        )
        self._cache_set(ck, rows, ttl=20.0)
        return [dict(r) for r in rows]

    def list_public_shared_quizzes(self) -> List[Dict[str, Any]]:
        ck = "public:quizzes"
        cached = self._cache_get(ck)
        if cached is not None:
            return cached
        rows = self._request(
            "GET",
            "qc_quizzes",
            {
                "is_shared": "eq.true",
                "select": "id,user_id,folder_id,title,description,source_files,duration_minutes,questions,is_shared,share_code,created_at,updated_at",
                "order": "created_at.asc",
            },
        )
        self._cache_set(ck, rows, ttl=20.0)
        return [dict(r) for r in rows]

    # --- Blueprints ---
    def create_blueprint(self, data: Dict[str, Any]) -> Dict[str, Any]:
        payload = {
            "id": data.get("id") or str(uuid.uuid4()),
            "user_id": data["user_id"],
            "folder_id": data.get("folder_id"),
            "source_files": data.get("source_files", []),
            "document_title": data["document_title"],
            "summary": data.get("summary", ""),
            "extracted_content": data.get("extracted_content", ""),
            "reading_quality_note": data.get("reading_quality_note", ""),
            "topics": data.get("topics", []),
            "question_bank": data.get("question_bank", []),
            "suggested_duration_minutes": int(data.get("suggested_duration_minutes", 15)),
            "created_at": utc_now_iso(),
        }
        # Avoid echoing back 500KB+ question_bank over the ocean on insert
        self._request("POST", "qc_blueprints", payload=payload, prefer_minimal=True)
        return payload

    def get_blueprint(self, blueprint_id: str) -> Optional[Dict[str, Any]]:
        rows = self._request("GET", "qc_blueprints", {"id": f"eq.{blueprint_id}", "limit": "1"})
        return rows[0] if rows else None

    def list_folder_references(self, user_id: str, folder_id: Optional[str] = None) -> List[Dict[str, Any]]:
        params: Dict[str, str] = {
            "user_id": f"eq.{user_id}",
            "reading_quality_note": f"eq.{FOLDER_REFERENCE_MARKER}",
            "select": "id,user_id,folder_id,source_files,document_title,summary,suggested_duration_minutes,created_at",
            "order": "created_at.desc",
        }
        if folder_id:
            params["folder_id"] = f"eq.{folder_id}"
        rows = self._request("GET", "qc_blueprints", params)
        for r in rows:
            # We store character count in suggested_duration_minutes for fast zero-payload listing
            r["char_count"] = int(r.get("suggested_duration_minutes") or 0)
        return rows

    def get_folder_references_with_content(self, user_id: str, folder_id: str) -> List[Dict[str, Any]]:
        return self._request(
            "GET",
            "qc_blueprints",
            {
                "user_id": f"eq.{user_id}",
                "folder_id": f"eq.{folder_id}",
                "reading_quality_note": f"eq.{FOLDER_REFERENCE_MARKER}",
                "select": "id,user_id,folder_id,source_files,document_title,summary,extracted_content,created_at",
                "order": "created_at.desc",
            },
        )

    def delete_blueprint(self, blueprint_id: str, user_id: str) -> bool:
        rows = self._request(
            "DELETE",
            "qc_blueprints",
            {"id": f"eq.{blueprint_id}", "user_id": f"eq.{user_id}"},
        )
        return bool(rows)

    # --- Quizzes ---
    def list_quizzes(self, user_id: str, folder_id: Optional[str] = None) -> List[Dict[str, Any]]:
        ck = f"quizzes:{user_id}:{folder_id or 'all'}"
        cached = self._cache_get(ck)
        if cached is not None:
            return cached
        # Omit heavy `blueprint` column on list views to keep payload fast
        params = {
            "user_id": f"eq.{user_id}",
            "select": "id,user_id,folder_id,title,description,source_files,duration_minutes,questions,is_shared,share_code,created_at,updated_at",
            "order": "created_at.desc",
        }
        if folder_id:
            params["folder_id"] = f"eq.{folder_id}"
        rows = self._request("GET", "qc_quizzes", params)
        self._cache_set(ck, rows, ttl=25.0)
        return [dict(r) for r in rows]

    def get_quiz(self, quiz_id: str) -> Optional[Dict[str, Any]]:
        ck = f"quiz:{quiz_id}"
        cached = self._cache_get(ck)
        if cached is not None:
            return cached
        rows = self._request("GET", "qc_quizzes", {"id": f"eq.{quiz_id}", "limit": "1"})
        if rows:
            self._cache_set(ck, rows[0], ttl=25.0)
            return dict(rows[0])
        return None

    def get_quiz_by_share_code(self, share_code: str) -> Optional[Dict[str, Any]]:
        rows = self._request(
            "GET",
            "qc_quizzes",
            {"share_code": f"eq.{share_code.strip()}", "is_shared": "eq.true", "limit": "1"},
        )
        return rows[0] if rows else None

    def create_quiz(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        payload = {
            "id": data.get("id") or str(uuid.uuid4()),
            "user_id": data["user_id"],
            "folder_id": data["folder_id"],
            "title": data["title"],
            "description": data.get("description", ""),
            "source_files": data.get("source_files", []),
            "duration_minutes": int(data.get("duration_minutes", 15)),
            "blueprint": data.get("blueprint", {}),
            "questions": data.get("questions", []),
            "is_shared": bool(data.get("is_shared", False)),
            "share_code": data.get("share_code"),
            "created_at": now,
            "updated_at": now,
        }
        self._request("POST", "qc_quizzes", payload=payload, prefer_minimal=True)
        self._cache_invalidate(f"quizzes:{data['user_id']}", f"folder_quizzes:{data['folder_id']}", "public:")
        return payload

    def create_quizzes_bulk(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not items:
            return []
        now = utc_now_iso()
        payloads = [
            {
                "id": data.get("id") or str(uuid.uuid4()),
                "user_id": data["user_id"],
                "folder_id": data["folder_id"],
                "title": data["title"],
                "description": data.get("description", ""),
                "source_files": data.get("source_files", []),
                "duration_minutes": int(data.get("duration_minutes", 15)),
                "blueprint": data.get("blueprint", {}),
                "questions": data.get("questions", []),
                "is_shared": bool(data.get("is_shared", False)),
                "share_code": data.get("share_code"),
                "created_at": now,
                "updated_at": now,
            }
            for data in items
        ]
        # Single bulk HTTP POST instead of N sequential inserts (~20x faster on Render -> Supabase)
        self._request("POST", "qc_quizzes", payload=payloads, prefer_minimal=True)
        self._cache_invalidate(f"quizzes:{items[0]['user_id']}", f"folder_quizzes:{items[0]['folder_id']}", "public:")
        return payloads

    def update_quiz(self, quiz_id: str, user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"title", "folder_id", "duration_minutes", "is_shared", "share_code", "description", "questions"}
        payload = {k: v for k, v in fields.items() if k in allowed}
        if not payload:
            return self.get_quiz(quiz_id)
        payload["updated_at"] = utc_now_iso()
        rows = self._request(
            "PATCH",
            "qc_quizzes",
            {"id": f"eq.{quiz_id}", "user_id": f"eq.{user_id}"},
            payload=payload,
        )
        self._cache_invalidate(f"quiz:{quiz_id}", f"quizzes:{user_id}", "folder_quizzes:", "public:")
        return rows[0] if rows else None

    def delete_quiz(self, quiz_id: str, user_id: str) -> bool:
        rows = self._request("DELETE", "qc_quizzes", {"id": f"eq.{quiz_id}", "user_id": f"eq.{user_id}"})
        self._cache_invalidate(f"quiz:{quiz_id}", f"quizzes:{user_id}", "folder_quizzes:", "public:")
        return bool(rows)

    # --- Attempts ---
    def list_attempts(self, quiz_id: str, user_id: str) -> List[Dict[str, Any]]:
        return self._request(
            "GET",
            "qc_attempts",
            {"quiz_id": f"eq.{quiz_id}", "user_id": f"eq.{user_id}", "order": "started_at.desc"},
        )

    def list_user_attempts(self, user_id: str) -> List[Dict[str, Any]]:
        return self._request(
            "GET",
            "qc_attempts",
            {"user_id": f"eq.{user_id}", "order": "updated_at.desc"},
        )

    def list_user_attempt_stats(self, user_id: str) -> List[Dict[str, Any]]:
        return self._request(
            "GET",
            "qc_attempts",
            {
                "user_id": f"eq.{user_id}",
                "select": "id,quiz_id,mode,status,score_correct,score_total,score_percent,submitted_at,updated_at",
                "order": "updated_at.desc",
            },
        )

    def get_attempt(self, attempt_id: str) -> Optional[Dict[str, Any]]:
        rows = self._request("GET", "qc_attempts", {"id": f"eq.{attempt_id}", "limit": "1"})
        return rows[0] if rows else None

    def get_active_attempt(self, quiz_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        rows = self._request(
            "GET",
            "qc_attempts",
            {
                "quiz_id": f"eq.{quiz_id}",
                "user_id": f"eq.{user_id}",
                "status": "eq.in_progress",
                "order": "started_at.desc",
                "limit": "1",
            },
        )
        return rows[0] if rows else None

    def create_attempt(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        payload = {
            "id": data.get("id") or str(uuid.uuid4()),
            "quiz_id": data["quiz_id"],
            "user_id": data["user_id"],
            "user_name": data.get("user_name", ""),
            "mode": data.get("mode", "exam"),
            "status": data.get("status", "in_progress"),
            "question_order": data.get("question_order", []),
            "option_orders": data.get("option_orders", {}),
            "answers": data.get("answers", {}),
            "flagged": data.get("flagged", []),
            "duration_seconds": int(data.get("duration_seconds", 900)),
            "started_at": data.get("started_at", now),
            "submitted_at": data.get("submitted_at"),
            "score_correct": int(data.get("score_correct", 0)),
            "score_total": int(data.get("score_total", 0)),
            "score_percent": float(data.get("score_percent", 0.0)),
            "updated_at": now,
        }
        rows = self._request("POST", "qc_attempts", payload=payload)
        return rows[0]

    def update_attempt(self, attempt_id: str, user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"status", "answers", "flagged", "submitted_at", "score_correct", "score_total", "score_percent"}
        payload = {k: v for k, v in fields.items() if k in allowed}
        payload["updated_at"] = utc_now_iso()
        rows = self._request(
            "PATCH",
            "qc_attempts",
            {"id": f"eq.{attempt_id}", "user_id": f"eq.{user_id}"},
            payload=payload,
        )
        return rows[0] if rows else None


_storage_instance: Optional[StorageBackend] = None


def get_storage(settings: Optional[Settings] = None) -> StorageBackend:
    global _storage_instance
    if _storage_instance is not None:
        return _storage_instance
    cfg = settings or get_settings()
    if cfg.is_cloud_db:
        _storage_instance = SupabaseStorage(cfg.supabase_url, cfg.supabase_service_role_key)
    else:
        _storage_instance = SQLiteStorage(cfg.local_db_path)
    return _storage_instance


def reset_storage_for_tests(storage: Optional[StorageBackend] = None) -> None:
    global _storage_instance
    _storage_instance = storage
