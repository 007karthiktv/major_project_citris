import importlib
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.context_engine.case_frame import CaseFrame
from app.db import repository, schema


def _load_main_with_stubs():
    """Import app.main with lightweight stubs for heavy ML deps if absent."""
    if "app.main" not in sys.modules:
        import atexit
        import shutil
        tmp_init = tempfile.mkdtemp()
        atexit.register(shutil.rmtree, tmp_init, True)
        schema.DB_PATH = os.path.join(tmp_init, "import_init.db")

    for mod_name, attrs in [
        ("app.nlp.distortions", {"detect_distortions": lambda t: ["catastrophizing"]}),
        (
            "app.emotion.classifier",
            {
                "EmotionClassifier": type(
                    "StubClassifier",
                    (),
                    {"classify": lambda self, t: ({"fear": 0.9}, "fear")},
                )
            },
        ),
        (
            "app.narrative_gen.generator",
            {
                "NarrativeGenerator": type(
                    "StubGen",
                    (),
                    {
                        "generate_stages": lambda self, cf, tech: [
                            {"index": 1, "type": "situation", "caption": cf.raw_text, "dialogue": "hi"},
                            {"index": 2, "type": "reframing", "caption": "reframe", "dialogue": "ok"},
                            {"index": 3, "type": "next_moment", "caption": "next", "dialogue": "step"},
                        ],
                        "unload": lambda self: None,
                    },
                )
            },
        ),
    ]:
        if mod_name not in sys.modules:
            mod = types.ModuleType(mod_name)
            for k, v in attrs.items():
                setattr(mod, k, v)
            sys.modules[mod_name] = mod

    return importlib.import_module("app.main")


class UIAndIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main_mod = _load_main_with_stubs()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self._orig_db_path = schema.DB_PATH
        self._orig_media_dir = self.main_mod.MEDIA_DIR
        schema.DB_PATH = os.path.join(self.tmpdir.name, "test.db")
        self.main_mod.MEDIA_DIR = os.path.join(self.tmpdir.name, "media")
        os.makedirs(self.main_mod.MEDIA_DIR, exist_ok=True)
        self.main_mod._simple_cache.clear()
        self.main_mod._image_status.clear()
        schema.init_db()

        self.main_mod.app.config["TESTING"] = True
        self.client = self.main_mod.app.test_client()

    def tearDown(self):
        schema.DB_PATH = self._orig_db_path
        self.main_mod.MEDIA_DIR = self._orig_media_dir
        self.tmpdir.cleanup()

    def _register(self, name, username, email, password="password123"):
        return self.client.post(
            "/register",
            data={"name": name, "username": username, "email": email, "password": password},
            follow_redirects=False,
        )

    def _login(self, username, password="password123"):
        return self.client.post(
            "/login",
            data={"username": username, "password": password},
            follow_redirects=False,
        )

    def test_auth_pages_render_with_validation_and_nav(self):
        login_page = self.client.get("/login")
        self.assertEqual(login_page.status_code, 200)
        self.assertIn(b"viewport", login_page.data)
        self.assertIn(b"Welcome back", login_page.data)

        reg_page = self.client.get("/register")
        self.assertEqual(reg_page.status_code, 200)
        self.assertIn(b"Create your account", reg_page.data)

        bad_reg = self.client.post(
            "/register",
            data={"name": "A", "username": "ab", "email": "not-an-email", "password": "123"},
        )
        self.assertEqual(bad_reg.status_code, 400)
        self.assertIn(b"alert-error", bad_reg.data)

        bad_login = self.client.post(
            "/login", data={"username": "nobody", "password": "wrong"}
        )
        self.assertEqual(bad_login.status_code, 401)
        self.assertIn(b"Invalid username or password.", bad_login.data)

    def test_dashboard_and_strict_cross_user_isolation(self):
        # Legacy record with user_id = NULL must remain hidden from all users
        legacy_cf = CaseFrame(raw_text="Legacy secret", distortions=["catastrophizing"], emotion_scores={}, core_emotion="sadness")
        repository.save_session(legacy_cf, "Legacy narrative", user_id=None)

        # User A registers and creates a session + media files
        self._register("Alice", "alice", "alice@example.com")
        user_a = repository.get_user_by_username("alice")
        cf_a = CaseFrame(raw_text="Alice private worry", distortions=["catastrophizing"], emotion_scores={"fear": 0.9}, core_emotion="fear")
        sid_a = repository.save_session(cf_a, "Alice narrative", user_id=user_a["id"])
        audio_a = os.path.join(self.main_mod.MEDIA_DIR, f"session_{sid_a}.wav")
        img_a = os.path.join(self.main_mod.MEDIA_DIR, f"session_{sid_a}.png")
        with open(audio_a, "wb") as f:
            f.write(b"RIFFtest")
        with open(img_a, "wb") as f:
            f.write(b"PNGtest")
        repository.update_audio_path(sid_a, audio_a)
        repository.update_image_path(sid_a, img_a)

        dash_a = self.client.get("/")
        self.assertEqual(dash_a.status_code, 200)
        self.assertIn(b"Welcome, Alice", dash_a.data)
        self.assertIn(b"Alice private worry", dash_a.data)
        self.assertIn(b"/logout", dash_a.data)
        self.assertNotIn(b"Legacy secret", dash_a.data)
        with self.client.get(f"/media/session_{sid_a}.wav") as media_resp:
            self.assertEqual(media_resp.status_code, 200)
        with self.client.get(f"/media/session_{sid_a}.png") as img_resp:
            self.assertEqual(img_resp.status_code, 200)
        self.assertEqual(self.client.get(f"/image_status/{sid_a}").get_json()["status"], "done")

        # Logout and register User B
        self.client.post("/logout")
        self.assertEqual(self.client.get("/").status_code, 302)

        self._register("Bob", "bob", "bob@example.com")
        dash_b = self.client.get("/")
        self.assertEqual(dash_b.status_code, 200)
        self.assertIn(b"Welcome, Bob", dash_b.data)
        self.assertNotIn(b"Alice private worry", dash_b.data)
        self.assertNotIn(b"Legacy secret", dash_b.data)

        journey_b = self.client.get("/journey")
        self.assertEqual(journey_b.status_code, 200)
        self.assertNotIn(b"Alice private worry", journey_b.data)

        # User B cannot access User A's image status or media
        self.assertEqual(self.client.get(f"/image_status/{sid_a}").status_code, 404)
        self.assertEqual(self.client.get(f"/media/session_{sid_a}.wav").status_code, 404)
        self.assertEqual(self.client.get(f"/media/session_{sid_a}.png").status_code, 404)
        self.assertEqual(self.client.get("/media/upload_abc.webm").status_code, 404)
        self.assertEqual(self.client.get(f"/media/session_{sid_a}_panel1.png").status_code, 404)

        # Log back in as User A -> still sees own data
        self.client.post("/logout")
        self._login("alice")
        self.assertIn(b"Alice private worry", self.client.get("/journey").data)

    def test_recurring_themes_isolated_and_demo_preserved(self):
        self._register("Alice", "alice", "alice@example.com")
        user_a = repository.get_user_by_username("alice")
        for i in range(3):
            cf = CaseFrame(raw_text=f"Alice {i}", distortions=["catastrophizing"], emotion_scores={}, core_emotion="fear")
            repository.save_session(cf, f"Nar {i}", user_id=user_a["id"])

        self.client.post("/logout")
        self._register("Bob", "bob", "bob@example.com")
        user_b = repository.get_user_by_username("bob")

        self.assertIn("catastrophizing", repository.find_recurring_themes(user_id=user_a["id"]))
        self.assertEqual(repository.find_recurring_themes(user_id=user_b["id"]), {})
        self.assertEqual(repository.build_recurring_theme_note(user_id=user_b["id"]), "")

        # Verify existing demo manifest remains intact
        manifest_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "data", "samples", "manifest.json",
        )
        self.assertTrue(os.path.exists(manifest_path))

    def test_process_pipeline_and_cache_isolated_per_user(self):
        orig_tts = self.main_mod._run_tts
        orig_prompts = self.main_mod._build_stage_image_prompts
        orig_thread = self.main_mod.threading.Thread
        self.main_mod._run_tts = lambda sid, aff: None
        self.main_mod._build_stage_image_prompts = lambda text, stages, emo: ["p"] * len(stages)
        self.main_mod.threading.Thread = lambda *a, **kw: type("T", (), {"start": lambda self: None})()

        try:
            shared_worry = "This is a total disaster and always happens."

            self._register("Alice", "alice", "alice@example.com")
            res_a = self.client.post("/process", data={"text": shared_worry})
            self.assertEqual(res_a.status_code, 200)
            data_a = res_a.get_json()

            self.client.post("/logout")
            self._register("Bob", "bob", "bob@example.com")
            res_b = self.client.post("/process", data={"text": shared_worry})
            self.assertEqual(res_b.status_code, 200)
            data_b = res_b.get_json()

            # Identical input for two users must not collide in _simple_cache
            self.assertNotEqual(data_a["session_id"], data_b["session_id"])
            self.assertEqual(self.client.get(f"/image_status/{data_a['session_id']}").status_code, 404)
            self.assertEqual(self.client.get(f"/image_status/{data_b['session_id']}").status_code, 200)
        finally:
            self.main_mod._run_tts = orig_tts
            self.main_mod._build_stage_image_prompts = orig_prompts
            self.main_mod.threading.Thread = orig_thread


if __name__ == "__main__":
    unittest.main()
