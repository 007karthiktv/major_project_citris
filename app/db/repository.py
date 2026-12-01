"""Read/write helpers for the users and sessions tables."""

import json
import sqlite3
from datetime import datetime, timezone

from werkzeug.security import check_password_hash, generate_password_hash

from .schema import get_connection


def _safe_user(row) -> dict | None:
    if not row:
        return None
    return {
        "id": row["id"],
        "name": row["name"],
        "username": row["username"],
        "email": row["email"],
        "created_at": row["created_at"],
    }


def create_user(name: str, username: str, email: str, password: str) -> dict:
    """Create a new user with a securely hashed password."""
    clean_name = (name or "").strip()
    clean_username = (username or "").strip()
    clean_email = (email or "").strip().lower()
    if not clean_name or not clean_username or not clean_email or not password:
        raise ValueError("All fields are required.")

    password_hash = generate_password_hash(password)
    created_at = datetime.now(timezone.utc).isoformat()

    conn = get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO users (name, username, email, password_hash, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (clean_name, clean_username, clean_email, password_hash, created_at),
        )
        conn.commit()
        user_id = cur.lastrowid
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _safe_user(row)
    except sqlite3.IntegrityError as exc:
        msg = str(exc).lower()
        if "username" in msg:
            raise ValueError("Username is already taken.") from exc
        if "email" in msg:
            raise ValueError("Email is already registered.") from exc
        raise ValueError("Username or email is already registered.") from exc
    finally:
        conn.close()


def get_user_by_id(user_id: int) -> dict | None:
    if user_id is None:
        return None
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _safe_user(row)
    finally:
        conn.close()


def get_user_by_username(username: str) -> dict | None:
    clean = (username or "").strip()
    if not clean:
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE LOWER(username) = LOWER(?)", (clean,)
        ).fetchone()
        return _safe_user(row)
    finally:
        conn.close()


def get_user_by_email(email: str) -> dict | None:
    clean = (email or "").strip().lower()
    if not clean:
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE LOWER(email) = LOWER(?)", (clean,)
        ).fetchone()
        return _safe_user(row)
    finally:
        conn.close()


def verify_user_credentials(username: str, password: str) -> dict | None:
    """Return safe user dict if username and password match, else None."""
    clean = (username or "").strip()
    if not clean or not password:
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE LOWER(username) = LOWER(?)", (clean,)
        ).fetchone()
        if not row or not check_password_hash(row["password_hash"], password):
            return None
        return _safe_user(row)
    finally:
        conn.close()


def save_session(
    case_frame,
    narrative: str,
    image_path: str = None,
    audio_path: str = None,
    user_id: int = None,
) -> int:
    conn = get_connection()
    cur = conn.execute(
        """
        INSERT INTO sessions
            (user_id, input_text, emotion_scores, core_emotion, distortions, techniques,
             narrative, image_path, audio_path, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            case_frame.raw_text,
            json.dumps(case_frame.emotion_scores),
            case_frame.core_emotion,
            json.dumps(case_frame.distortions),
            json.dumps(case_frame.selected_techniques),
            narrative,
            image_path,
            audio_path,
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    conn.commit()
    session_id = cur.lastrowid
    conn.close()
    return session_id


def update_image_path(session_id: int, image_path: str):
    conn = get_connection()
    conn.execute("UPDATE sessions SET image_path = ? WHERE id = ?", (image_path, session_id))
    conn.commit()
    conn.close()


def update_audio_path(session_id: int, audio_path: str):
    conn = get_connection()
    conn.execute("UPDATE sessions SET audio_path = ? WHERE id = ?", (audio_path, session_id))
    conn.commit()
    conn.close()


def get_session(session_id: int, user_id: int = None):
    conn = get_connection()
    if user_id is not None:
        row = conn.execute(
            "SELECT * FROM sessions WHERE id = ? AND user_id = ?",
            (session_id, user_id),
        ).fetchone()
    else:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def list_sessions(limit: int = 50, user_id: int = None):
    conn = get_connection()
    if user_id is not None:
        rows = conn.execute(
            "SELECT * FROM sessions WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM sessions ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_user_dashboard_stats(user_id: int) -> dict:
    """Return summary counts and top emotion for a single user's dashboard."""
    conn = get_connection()
    try:
        total = conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE user_id = ?", (user_id,)
        ).fetchone()[0]
        top_row = conn.execute(
            """
            SELECT core_emotion, COUNT(*) AS cnt
            FROM sessions
            WHERE user_id = ?
            GROUP BY core_emotion
            ORDER BY cnt DESC
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        return {
            "total_sessions": total,
            "top_emotion": top_row["core_emotion"] if top_row else None,
        }
    finally:
        conn.close()


def session_owns_media(filename: str, user_id: int) -> bool:
    """Verify a requested session_<id>.wav/.png file belongs to user_id."""
    if not filename or user_id is None:
        return False
    if not (filename.startswith("session_") and (filename.endswith(".wav") or filename.endswith(".png"))):
        return False
    stem = filename[len("session_") :].rsplit(".", 1)[0]
    if not stem.isdigit():
        return False
    session_id = int(stem)
    return get_session(session_id, user_id=user_id) is not None


def find_recurring_themes(min_occurrences: int = 3, user_id: int = None):
    """
    Very simple recurring-theme signal (Phase 2): counts how often each
    distortion has appeared across past sessions. Distortion type is used
    as the "theme" proxy (rather than raw topic extraction, which is out of
    scope) since it captures a recurring pattern of thinking, not just a
    recurring subject. If a distortion has appeared >= min_occurrences
    times, it's surfaced so it can be folded into future narrative prompts.
    """
    conn = get_connection()
    if user_id is not None:
        rows = conn.execute(
            "SELECT distortions FROM sessions WHERE user_id = ?", (user_id,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT distortions FROM sessions").fetchall()
    conn.close()

    counts = {}
    for row in rows:
        distortions = json.loads(row["distortions"])
        for d in distortions:
            counts[d] = counts.get(d, 0) + 1

    return {d: c for d, c in counts.items() if c >= min_occurrences}


def build_recurring_theme_note(min_occurrences: int = 3, user_id: int = None) -> str:
    """
    Human-readable version of find_recurring_themes, e.g. "self-labeling
    has come up 3 times recently". Returns "" if nothing recurs yet.
    """
    themes = find_recurring_themes(min_occurrences, user_id=user_id)
    if not themes:
        return ""
    top_theme, count = max(themes.items(), key=lambda kv: kv[1])
    readable = top_theme.replace("_", " ")
    return f"{readable} has come up {count} times in recent sessions"
