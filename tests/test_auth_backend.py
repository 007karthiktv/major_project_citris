import os
import sqlite3
import sys
import tempfile
import unittest

from flask import Flask, g, jsonify

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.auth import configure_auth, login_required
from app.context_engine.case_frame import CaseFrame
from app.db import repository, schema


class AuthBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_reframe.db")
        self._orig_db_path = schema.DB_PATH
        schema.DB_PATH = self.db_path

        self.app = Flask(
            __name__,
            template_folder=os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "app",
                "templates",
            ),
            instance_path=os.path.join(self.tmpdir.name, "instance"),
        )
        self.app.config["TESTING"] = True
        self.app.config["SECRET_KEY"] = "test-secret-key"

        @self.app.route("/")
        def index():
            return jsonify({"user": g.current_user})

        @self.app.route("/protected")
        @login_required
        def protected():
            return jsonify({"user_id": g.current_user["id"]})

        @self.app.route("/process", methods=["POST"])
        @login_required
        def process_stub():
            return jsonify({"ok": True})

        schema.init_db()
        configure_auth(self.app)
        self.client = self.app.test_client()

    def tearDown(self):
        schema.DB_PATH = self._orig_db_path
        self.tmpdir.cleanup()

    def test_safe_migration_preserves_existing_sessions(self):
        legacy_db = os.path.join(self.tmpdir.name, "legacy.db")
        conn = sqlite3.connect(legacy_db)
        conn.execute(
            """
            CREATE TABLE sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                input_text TEXT NOT NULL,
                emotion_scores TEXT NOT NULL,
                core_emotion TEXT NOT NULL,
                distortions TEXT NOT NULL,
                techniques TEXT NOT NULL,
                narrative TEXT NOT NULL,
                image_path TEXT,
                audio_path TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO sessions
                (input_text, emotion_scores, core_emotion, distortions, techniques, narrative, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("legacy worry", "{}", "sadness", "[]", "[]", "legacy narrative", "2026-01-01T00:00:00Z"),
        )
        conn.commit()
        conn.close()

        schema.DB_PATH = legacy_db
        schema.init_db()

        migrated = schema.get_connection()
        cols = {r["name"] for r in migrated.execute("PRAGMA table_info(sessions)").fetchall()}
        self.assertIn("user_id", cols)
        rows = migrated.execute("SELECT * FROM sessions").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["input_text"], "legacy worry")
        self.assertIsNone(rows[0]["user_id"])
        migrated.close()

    def test_password_hashing_and_unique_constraints(self):
        user = repository.create_user("Alice Doe", "alice", "Alice@Example.com", "strongpass123")
        self.assertEqual(user["email"], "alice@example.com")
        self.assertNotIn("password_hash", user)

        conn = schema.get_connection()
        row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()
        conn.close()
        self.assertNotEqual(row["password_hash"], "strongpass123")
        self.assertTrue(len(row["password_hash"]) > 20)

        self.assertIsNotNone(repository.verify_user_credentials("ALICE", "strongpass123"))
        self.assertIsNone(repository.verify_user_credentials("alice", "wrongpass"))

        with self.assertRaises(ValueError):
            repository.create_user("Alice 2", "ALICE", "other@example.com", "strongpass123")
        with self.assertRaises(ValueError):
            repository.create_user("Bob", "bob", "alice@example.com", "strongpass123")

    def test_save_session_associates_user_id(self):
        user = repository.create_user("Alice", "alice", "alice@example.com", "strongpass123")
        cf = CaseFrame(raw_text="worry", distortions=[], emotion_scores={}, core_emotion="sadness")
        sid = repository.save_session(cf, "narrative text", user_id=user["id"])
        saved = repository.get_session(sid)
        self.assertEqual(saved["user_id"], user["id"])

    def test_register_login_logout_flow(self):
        # Unauthenticated access
        resp_html = self.client.get("/protected")
        self.assertEqual(resp_html.status_code, 302)
        self.assertIn("/login", resp_html.headers["Location"])

        resp_api = self.client.post("/process")
        self.assertEqual(resp_api.status_code, 401)

        # Register via form
        reg = self.client.post(
            "/register",
            data={
                "name": "Alice",
                "username": "alice",
                "email": "alice@example.com",
                "password": "password123",
            },
            follow_redirects=False,
        )
        self.assertEqual(reg.status_code, 302)

        # Authenticated session works
        prot = self.client.get("/protected")
        self.assertEqual(prot.status_code, 200)
        self.assertEqual(prot.get_json()["user_id"], 1)

        # Logout clears session
        out = self.client.post("/logout", follow_redirects=False)
        self.assertEqual(out.status_code, 302)
        self.assertEqual(self.client.get("/protected").status_code, 302)

        # Wrong password fails
        bad = self.client.post(
            "/login",
            json={"username": "alice", "password": "wrongpassword"},
        )
        self.assertEqual(bad.status_code, 401)

        # Valid login restores session and ignores external next URL
        good = self.client.post(
            "/login",
            data={"username": "alice", "password": "password123", "next": "https://evil.example"},
            follow_redirects=False,
        )
        self.assertEqual(good.status_code, 302)
        self.assertEqual(good.headers["Location"], "/")
        self.assertEqual(self.client.get("/protected").status_code, 200)


if __name__ == "__main__":
    unittest.main()
