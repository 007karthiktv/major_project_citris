import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_ui_and_isolation import _load_main_with_stubs
from app.db import repository, schema


class TwoUserEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main_mod = _load_main_with_stubs()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self._orig_db = schema.DB_PATH
        self._orig_media = self.main_mod.MEDIA_DIR
        schema.DB_PATH = os.path.join(self.tmpdir.name, "e2e.db")
        self.main_mod.MEDIA_DIR = os.path.join(self.tmpdir.name, "media")
        os.makedirs(self.main_mod.MEDIA_DIR, exist_ok=True)
        self.main_mod._simple_cache.clear()
        self.main_mod._image_status.clear()
        schema.init_db()
        self.main_mod.app.config["TESTING"] = True
        self.client = self.main_mod.app.test_client()

    def tearDown(self):
        schema.DB_PATH = self._orig_db
        self.main_mod.MEDIA_DIR = self._orig_media
        self.tmpdir.cleanup()

    def test_complete_two_user_workflow_and_isolation(self):
        # 1. Unauthenticated access blocked everywhere
        self.assertEqual(self.client.get("/").status_code, 302)
        self.assertEqual(self.client.get("/journey").status_code, 302)
        self.assertEqual(self.client.post("/transcribe").status_code, 401)
        self.assertEqual(self.client.post("/process", data={"text": "hi"}).status_code, 401)
        self.assertEqual(self.client.get("/image_status/1").status_code, 401)
        self.assertEqual(self.client.get("/media/session_1.wav").status_code, 302)

        orig_tts = self.main_mod._run_tts
        orig_prompts = self.main_mod._build_stage_image_prompts
        orig_thread = self.main_mod.threading.Thread

        def fake_tts(session_id, affirmation):
            p = os.path.join(self.main_mod.MEDIA_DIR, f"session_{session_id}.wav")
            with open(p, "wb") as f:
                f.write(b"RIFF" + str(session_id).encode())
            return p

        self.main_mod._run_tts = fake_tts
        self.main_mod._build_stage_image_prompts = lambda t, s, e: ["p"] * len(s)
        self.main_mod.threading.Thread = lambda *a, **kw: type("T", (), {"start": lambda self: None})()

        try:
            # 2. User 1 (Alice) signup + dashboard
            r1 = self.client.post(
                "/register",
                data={"name": "Alice", "username": "alice", "email": "alice@example.com", "password": "password123"},
                follow_redirects=True,
            )
            self.assertEqual(r1.status_code, 200)
            self.assertIn(b"Welcome, Alice", r1.data)

            # 3. Crisis safety gate preserved & does not store a session
            crisis = self.client.post("/process", data={"text": "I want to kill myself"}).get_json()
            self.assertTrue(crisis["crisis"])
            self.assertIn("Tele-MANAS", crisis["message"])
            self.assertEqual(repository.list_sessions(user_id=repository.get_user_by_username("alice")["id"]), [])

            # 4. Alice creates an AI session + checks transcribe validation
            self.assertEqual(self.client.post("/transcribe").status_code, 400)
            proc_a = self.client.post("/process", data={"text": "Alice worry: everything is falling apart"})
            self.assertEqual(proc_a.status_code, 200)
            data_a = proc_a.get_json()
            sid_a = data_a["session_id"]
            self.assertFalse(data_a["crisis"])
            self.assertEqual(data_a["audio_url"], f"/media/session_{sid_a}.wav")
            self.assertIn(b"Alice worry", self.client.get("/").data)
            self.assertIn(b"Alice worry", self.client.get("/journey").data)
            with self.client.get(data_a["audio_url"]) as audio_a_resp:
                self.assertEqual(audio_a_resp.status_code, 200)

            # 5. Alice logs out
            self.assertEqual(self.client.post("/logout").status_code, 302)
            self.assertEqual(self.client.get("/").status_code, 302)

            # 6. User 2 (Bob) signup + isolated dashboard
            r2 = self.client.post(
                "/register",
                data={"name": "Bob", "username": "bob", "email": "bob@example.com", "password": "password456"},
                follow_redirects=True,
            )
            self.assertEqual(r2.status_code, 200)
            self.assertIn(b"Welcome, Bob", r2.data)
            self.assertNotIn(b"Alice worry", r2.data)
            self.assertNotIn(b"Alice worry", self.client.get("/journey").data)

            # 7. Bob cannot access Alice's session status or audio
            self.assertEqual(self.client.get(f"/image_status/{sid_a}").status_code, 404)
            self.assertEqual(self.client.get(f"/media/session_{sid_a}.wav").status_code, 404)

            # 8. Bob creates his own session, logs out, logs back in
            proc_b = self.client.post("/process", data={"text": "Bob worry: this is a total disaster"})
            self.assertEqual(proc_b.status_code, 200)
            sid_b = proc_b.get_json()["session_id"]
            self.assertNotEqual(sid_a, sid_b)

            self.client.post("/logout")
            login_b = self.client.post(
                "/login",
                data={"username": "bob", "password": "password456"},
                follow_redirects=True,
            )
            self.assertIn(b"Bob worry", login_b.data)
            self.assertNotIn(b"Alice worry", login_b.data)

            # 9. Alice logs back in and cannot access Bob's session
            self.client.post("/logout")
            login_a = self.client.post(
                "/login",
                data={"username": "alice", "password": "password123"},
                follow_redirects=True,
            )
            self.assertIn(b"Alice worry", login_a.data)
            self.assertNotIn(b"Bob worry", login_a.data)
            self.assertEqual(self.client.get(f"/image_status/{sid_b}").status_code, 404)
            self.assertEqual(self.client.get(f"/media/session_{sid_b}.wav").status_code, 404)
        finally:
            self.main_mod._run_tts = orig_tts
            self.main_mod._build_stage_image_prompts = orig_prompts
            self.main_mod.threading.Thread = orig_thread


if __name__ == "__main__":
    unittest.main()
