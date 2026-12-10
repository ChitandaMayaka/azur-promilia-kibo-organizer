"""End-to-end tests for LocalUIServer HTTP bridge, static/asset serving, CSRF guard, and JSON API."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ORGANIZER_ROOT = Path(__file__).resolve().parents[1]
if str(ORGANIZER_ROOT) not in sys.path:
    sys.path.insert(0, str(ORGANIZER_ROOT))

from src.app_service import KiboOrganizerService
from src.models import KiboRecord, STAT_DIMS, StatValue, grade_to_int
from src.ui_server import LocalUIServer


def _mk_rec(
    uid: str,
    pet_id: int,
    name: str,
    score: int,
    grades: tuple[str, str, str, str, str, str],
    *,
    is_shiny: bool = False,
) -> KiboRecord:
    return KiboRecord(
        uid=uid,
        box_index=0,
        box_num="01",
        box_label="01 Test",
        row=0,
        col=0,
        pet_id=pet_id,
        species_name=name,
        stage=1,
        rare_tier=3,
        species_confidence=1.0,
        total_score=score,
        level=1,
        stats={d: StatValue(grade=g, grade_num=grade_to_int(g), confidence=0.95) for d, g in zip(STAT_DIMS, grades)},
        stats_valid=True,
        is_shiny=is_shiny,
    )


class TestLocalUIServer(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="kibo_ui_srv_test_"))
        self._old_env = os.environ.get("KIBO_APP_DIR")
        os.environ["KIBO_APP_DIR"] = str(self._tmp)

        shutil.copytree(ORGANIZER_ROOT / "data", self._tmp / "data")
        shutil.copytree(ORGANIZER_ROOT / "assets", self._tmp / "assets")
        shutil.copytree(ORGANIZER_ROOT / "ui", self._tmp / "ui")
        (self._tmp / "config").mkdir(parents=True, exist_ok=True)
        shutil.copy2(ORGANIZER_ROOT / "config" / "ui_layout.yaml", self._tmp / "config" / "ui_layout.yaml")

        self.run_id = "20261210_888888"
        run_dir = self._tmp / "runs" / self.run_id
        (run_dir / "thumbs").mkdir(parents=True, exist_ok=True)
        (run_dir / "thumbs" / "B01_R0_C0.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        recs = [
            _mk_rec("B01_R0_C0", 500005, "火灵仔", 8000, ("B", "S", "B", "B", "B", "B")),
            _mk_rec("B01_R0_C1", 500005, "火灵仔", 4000, ("D", "D", "D", "D", "D", "D")),
            _mk_rec("B01_R0_C2", 500005, "火灵仔", 3500, ("D", "D", "D", "D", "D", "D"), is_shiny=True),
        ]
        (run_dir / "scan.json").write_text(
            json.dumps(
                {
                    "scanned_at": "2026-12-10 18:00:00",
                    "count": len(recs),
                    "boxes": [{"box_index": 0, "box_num": "01", "box_label": "01 Test", "grid_phash": "0" * 16}],
                    "records": [r.to_dict() for r in recs],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        self.svc = KiboOrganizerService()
        self.srv = LocalUIServer(self.svc, port=0, file_picker=lambda: "")

    def tearDown(self) -> None:
        self.srv.stop()
        if self._old_env is None:
            os.environ.pop("KIBO_APP_DIR", None)
        else:
            os.environ["KIBO_APP_DIR"] = self._old_env
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _get(self, path: str) -> tuple[int, bytes, str]:
        status, ctype, body, _ = self.srv.dispatch("GET", path)
        return status, body, ctype

    def _post_json(self, path: str, body: dict, *, with_token: bool = True) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if with_token:
            headers["X-Kibo-Token"] = self.srv.token
        status, _, raw, _ = self.srv.dispatch("POST", path, headers, json.dumps(body).encode("utf-8"))
        return status, json.loads(raw.decode("utf-8"))

    def test_static_pages_assets_and_traversal_guards(self) -> None:
        status, body, ctype = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        html_txt = body.decode("utf-8")
        self.assertNotIn("__KIBO_TOKEN__", html_txt)
        m = re.search(r'<meta name="kibo-token" content="([^"]+)"', html_txt)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), self.srv.token)

        st_css, _, ct_css = self._get("/static/styles.css")
        self.assertEqual(st_css, 200)
        self.assertIn("text/css", ct_css)

        st_js, _, ct_js = self._get("/static/app.js")
        self.assertEqual(st_js, 200)
        self.assertIn("javascript", ct_js)

        st_ico, ico_bytes, ct_ico = self._get("/assets/pixel_icons/tex_icon_pet_500020_1.webp")
        self.assertEqual(st_ico, 200)
        self.assertEqual(ct_ico, "image/webp")
        self.assertGreater(len(ico_bytes), 50)

        st_th, th_bytes, _ = self._get(f"/runs/{self.run_id}/thumbs/B01_R0_C0.png")
        self.assertEqual(st_th, 200)
        self.assertTrue(th_bytes.startswith(b"\x89PNG"))

        # Path traversal must be rejected (404)
        for bad in ("/static/..%2Fconfig%2Fui_layout.yaml", f"/runs/{self.run_id}/thumbs/..%2Fscan.json"):
            st_bad, _, _ = self._get(bad)
            self.assertEqual(st_bad, 404)

    def test_csrf_token_and_full_api_roundtrip(self) -> None:
        # POST without token must be rejected with 403
        code, payload = self._post_json("/api/rules/preset", {"preset_id": "plan1"}, with_token=False)
        self.assertEqual(code, 403)
        self.assertFalse(payload["ok"])

        # GET /api/env & /api/catalog & /api/runs
        _, env_raw, _ = self._get("/api/env")
        env = json.loads(env_raw.decode("utf-8"))
        self.assertEqual(env["catalog_codex_count"], 215)

        _, cat_raw, _ = self._get("/api/catalog")
        cat = json.loads(cat_raw.decode("utf-8"))
        self.assertEqual(len(cat["items"]), 215)

        _, detail_raw, _ = self._get(f"/api/runs/detail?run_id={self.run_id}")
        detail = json.loads(detail_raw.decode("utf-8"))
        self.assertTrue(detail["ok"])
        self.assertEqual(detail["summary"]["release"], 1)

        # Manual override KEEP on RELEASE Kibo succeeds via HTTP
        code, ov = self._post_json(
            "/api/runs/override", {"run_id": self.run_id, "uid": "B01_R0_C1", "action": "KEEP"}
        )
        self.assertEqual(code, 200)
        self.assertTrue(ov["ok"])
        self.assertEqual(ov["summary"]["release"], 0)

        # Manual override RELEASE on RARE shiny Kibo is blocked!
        code, ov_bad = self._post_json(
            "/api/runs/override", {"run_id": self.run_id, "uid": "B01_R0_C2", "action": "RELEASE"}
        )
        self.assertEqual(code, 200)
        self.assertFalse(ov_bad["ok"])

        # Preview rules without saving
        code, prev = self._post_json(
            "/api/rules/preview",
            {"run_id": self.run_id, "patch": {"strategy": {"non_recommended_fodder_min_grade": "NONE"}}},
        )
        self.assertEqual(code, 200)
        self.assertTrue(prev["ok"])
        self.assertEqual(prev["active_preset"], "plan4")

    def test_relaunch_admin_triggers_auto_exit_only_when_new_instance_launched(self) -> None:
        exit_called = threading.Event()
        srv = LocalUIServer(
            self.svc,
            port=0,
            file_picker=lambda: "",
            on_request_exit=exit_called.set,
            exit_delay_sec=0.02,
        )

        def _post() -> tuple[int, dict]:
            headers = {"Content-Type": "application/json", "X-Kibo-Token": srv.token}
            st, _, raw, _ = srv.dispatch("POST", "/api/relaunch-admin", headers, b"{}")
            return st, json.loads(raw.decode("utf-8"))

        # Case 1: UAC cancelled -> must NOT close current instance
        with mock.patch("src.app_service.is_running_as_admin", return_value=False), mock.patch(
            "src.app_service.relaunch_as_admin", return_value=False
        ):
            st, payload = _post()
            self.assertEqual(st, 200)
            self.assertFalse(payload["ok"])
            self.assertFalse(payload["launched"])
            self.assertFalse(payload["closing"])
            self.assertFalse(exit_called.wait(0.08))

        # Case 2: Already admin -> must NOT close current instance
        with mock.patch("src.app_service.is_running_as_admin", return_value=True):
            st, payload = _post()
            self.assertEqual(st, 200)
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["already_admin"])
            self.assertFalse(payload["launched"])
            self.assertFalse(payload["closing"])
            self.assertFalse(exit_called.wait(0.08))

        # Case 3: UAC approved & elevated instance launched -> MUST auto-close old instance
        with mock.patch("src.app_service.is_running_as_admin", return_value=False), mock.patch(
            "src.app_service.relaunch_as_admin", return_value=True
        ):
            st, payload = _post()
            self.assertEqual(st, 200)
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["launched"])
            self.assertTrue(payload["closing"])
            self.assertTrue(exit_called.wait(0.5))


if __name__ == "__main__":
    unittest.main(verbosity=2)
