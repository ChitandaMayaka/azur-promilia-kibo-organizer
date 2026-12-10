"""Localhost-only HTTP server bridging the Web UI (ui/) with KiboOrganizerService.

Security & portability properties:
  - Binds strictly to 127.0.0.1 on an OS-assigned free port (no port conflicts).
  - Generates a per-session random token injected into index.html and required
    on all mutating POST requests via `X-Kibo-Token` header.
  - Zero third-party web framework dependencies (uses Python stdlib http.server).
  - Serves thumbnails, pixel icons, and static assets directly with strict
    path-traversal validation.
"""

from __future__ import annotations

import json
import mimetypes
import os
import secrets
import threading
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from .app_service import KiboOrganizerService
from .paths import get_config_dir, get_pixel_icons_dir, get_runs_dir, get_ui_dir


def _pick_image_file_dialog() -> str:
    """Open a native Windows file dialog to pick a screenshot image."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        path = filedialog.askopenfilename(
            title="选择《蓝色星原：旅谣》奇波小屋截图",
            filetypes=[("图片文件", "*.png;*.jpg;*.jpeg;*.bmp;*.webp"), ("所有文件", "*.*")],
        )
        root.destroy()
        return str(path or "")
    except Exception:
        return ""


def _safe_child_file(base_dir: Path, *parts: str) -> Path | None:
    """Resolve a file strictly inside `base_dir`, rejecting any traversal."""
    for p in parts:
        if not p or "/" in p or "\\" in p or p in (".", "..") or ".." in p:
            return None
    root = base_dir.resolve()
    target = root.joinpath(*parts).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    if not target.is_file():
        return None
    return target


class LocalUIServer:
    """Threaded localhost HTTP server exposing UI static assets and JSON API."""

    def __init__(
        self,
        service: KiboOrganizerService,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        file_picker: Callable[[], str] | None = None,
        on_request_exit: Callable[[], None] | None = None,
        exit_delay_sec: float = 0.2,
    ) -> None:
        self.service = service
        self.host = host
        self.token = secrets.token_urlsafe(24)
        self._file_picker = file_picker or _pick_image_file_dialog
        self._on_request_exit = on_request_exit
        self._exit_delay_sec = max(0.0, float(exit_delay_sec))
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._requested_port = port

    @property
    def port(self) -> int:
        if self._httpd is None:
            return self._requested_port
        return int(self._httpd.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def dispatch(
        self,
        method: str,
        raw_path: str,
        headers: dict[str, str] | None = None,
        body_bytes: bytes = b"",
    ) -> tuple[int, str, bytes, str]:
        """Pure HTTP request dispatcher returning (status, content_type, body, cache_control).

        Separated from ThreadingHTTPServer so all routes, CSRF checks, and path-traversal
        guards are 100% unit-testable in-memory without opening TCP sockets.
        """
        hdrs = {k.lower(): v for k, v in (headers or {}).items()}
        parsed = urllib.parse.urlsplit(raw_path)
        path = urllib.parse.unquote(parsed.path)
        qs = urllib.parse.parse_qs(parsed.query)
        svc = self.service

        def _json(obj: Any, status: int = HTTPStatus.OK) -> tuple[int, str, bytes, str]:
            return (
                int(status),
                "application/json; charset=utf-8",
                json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                "no-cache",
            )

        def _file(fp: Path, cache_control: str = "public, max-age=3600") -> tuple[int, str, bytes, str]:
            ctype, _ = mimetypes.guess_type(str(fp))
            suf = fp.suffix.lower()
            if suf == ".webp":
                ctype = "image/webp"
            elif suf == ".js":
                ctype = "application/javascript; charset=utf-8"
            elif suf == ".css":
                ctype = "text/css; charset=utf-8"
            elif suf == ".html":
                ctype = "text/html; charset=utf-8"
            return (int(HTTPStatus.OK), ctype or "application/octet-stream", fp.read_bytes(), cache_control)

        try:
            if method.upper() == "GET":
                if path in ("/", "/index.html"):
                    idx = get_ui_dir() / "index.html"
                    if not idx.exists():
                        return (int(HTTPStatus.NOT_FOUND), "text/plain; charset=utf-8", b"UI index.html not found", "no-store")
                    html_txt = idx.read_text(encoding="utf-8").replace("__KIBO_TOKEN__", self.token)
                    return (int(HTTPStatus.OK), "text/html; charset=utf-8", html_txt.encode("utf-8"), "no-store")

                if path.startswith("/static/"):
                    fp = _safe_child_file(get_ui_dir(), path[len("/static/") :])
                    if fp is None:
                        return (int(HTTPStatus.NOT_FOUND), "text/plain", b"Not Found", "no-cache")
                    return _file(fp, cache_control="no-cache")

                if path.startswith("/assets/pixel_icons/"):
                    fp = _safe_child_file(get_pixel_icons_dir(), path[len("/assets/pixel_icons/") :])
                    if fp is None:
                        return (int(HTTPStatus.NOT_FOUND), "text/plain", b"Not Found", "no-cache")
                    return _file(fp, cache_control="public, max-age=86400")

                if path.startswith("/runs/"):
                    segs = [s for s in path[len("/runs/") :].split("/") if s]
                    if len(segs) == 2 and segs[1] == "report.html":
                        fp = _safe_child_file(get_runs_dir(), segs[0], "report.html")
                    elif len(segs) == 3 and segs[1] in ("thumbs", "debug"):
                        fp = _safe_child_file(get_runs_dir(), segs[0], segs[1], segs[2])
                    else:
                        fp = None
                    if fp is None:
                        return (int(HTTPStatus.NOT_FOUND), "text/plain", b"Not Found", "no-cache")
                    return _file(fp, cache_control="no-cache" if fp.suffix == ".html" else "public, max-age=3600")

                if path == "/api/env":
                    wt = (qs.get("window_title") or [""])[0]
                    return _json(svc.get_environment_status(window_title=wt))
                if path == "/api/catalog":
                    return _json({"ok": True, "items": svc.get_catalog_items()})
                if path == "/api/rules":
                    return _json({"ok": True, **svc.get_rules()})
                if path == "/api/runs":
                    return _json({"ok": True, "runs": svc.list_runs()})
                if path == "/api/runs/detail":
                    rid = (qs.get("run_id") or [""])[0] or None
                    return _json(svc.get_run_detail(rid))
                if path == "/api/jobs/status":
                    since_raw = (qs.get("since_seq") or ["0"])[0]
                    since = int(since_raw) if since_raw.isdigit() else 0
                    return _json({"ok": True, **svc.get_job_status(since_seq=since)})
                return _json({"ok": False, "error": f"未知接口: {path}"}, status=HTTPStatus.NOT_FOUND)

            if method.upper() == "POST":
                if hdrs.get("x-kibo-token") != self.token:
                    return _json({"ok": False, "error": "会话校验失败（缺少有效令牌）"}, status=HTTPStatus.FORBIDDEN)
                if len(body_bytes) > 4 * 1024 * 1024:
                    raise ValueError("请求体过大")
                body = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
                if not isinstance(body, dict):
                    body = {}

                if path == "/api/relaunch-admin":
                    res = svc.relaunch_as_admin()
                    closing = bool(res.get("ok") and res.get("launched") and self._on_request_exit is not None)
                    res["closing"] = closing
                    if closing:
                        cb = self._on_request_exit
                        t = threading.Timer(self._exit_delay_sec, cb)
                        t.daemon = True
                        t.start()
                    return _json(res)
                if path == "/api/rules":
                    patch = body.get("patch") if "patch" in body else body
                    save = bool(body.get("save", True))
                    return _json(svc.update_rules(patch, save=save))
                if path == "/api/rules/preset":
                    pid = str(body.get("preset_id") or "")
                    save = bool(body.get("save", True))
                    return _json(svc.apply_strategy_preset(pid, save=save))
                if path == "/api/rules/reset":
                    return _json(svc.reset_rules_to_default())
                if path == "/api/rules/preview":
                    patch = body.get("patch") or {}
                    rid = body.get("run_id") or None
                    return _json(svc.preview_rules(patch, run_id=rid))
                if path == "/api/runs/replan":
                    rid = body.get("run_id") or None
                    return _json(svc.replan_run(rid))
                if path == "/api/runs/override":
                    rid = str(body.get("run_id") or "")
                    uid = str(body.get("uid") or "")
                    act = body.get("action")
                    return _json(svc.set_manual_override(rid, uid, act))
                if path == "/api/runs/delete":
                    rid = str(body.get("run_id") or "")
                    return _json(svc.delete_run(rid))
                if path == "/api/runs/open-report":
                    rid = str(body.get("run_id") or "")
                    fp = _safe_child_file(get_runs_dir(), rid, "report.html")
                    if fp is None:
                        return _json({"ok": False, "error": "未找到报告文件"}, status=HTTPStatus.NOT_FOUND)
                    webbrowser.open(fp.as_uri())
                    return _json({"ok": True, "path": str(fp)})
                if path == "/api/open-folder":
                    target = str(body.get("target") or "config")
                    folder = get_config_dir() if target == "config" else get_runs_dir()
                    folder.mkdir(parents=True, exist_ok=True)
                    if hasattr(os, "startfile"):
                        os.startfile(str(folder))
                    return _json({"ok": True, "path": str(folder)})
                if path == "/api/jobs/scan":
                    return _json(
                        svc.start_scan(
                            max_boxes=int(body.get("max_boxes", 50)),
                            prescan_release=bool(body.get("prescan_release", True)),
                            window_title=str(body.get("window_title") or ""),
                        )
                    )
                if path == "/api/jobs/execute":
                    return _json(
                        svc.start_execute(
                            run_id=body.get("run_id") or None,
                            do_lock=bool(body.get("do_lock", False)),
                            do_release=bool(body.get("do_release", True)),
                            window_title=str(body.get("window_title") or ""),
                        )
                    )
                if path == "/api/jobs/cancel":
                    return _json(svc.cancel_job())
                if path == "/api/diag/pick-image":
                    return _json({"ok": True, "path": self._file_picker()})
                if path == "/api/diag/test-image":
                    img_path = str(body.get("image_path") or "")
                    row = int(body.get("row", 0))
                    col = int(body.get("col", 0))
                    return _json(svc.test_single_image(img_path, row=row, col=col))
                return _json({"ok": False, "error": f"未知接口: {path}"}, status=HTTPStatus.NOT_FOUND)

            return _json({"ok": False, "error": f"不支持的 HTTP 方法: {method}"}, status=HTTPStatus.METHOD_NOT_ALLOWED)
        except FileNotFoundError as exc:
            return _json({"ok": False, "error": str(exc)}, status=HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            return _json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            return _json({"ok": False, "error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def start(self) -> str:
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b""
                hdrs = {k: v for k, v in self.headers.items()}
                status, ctype, data, cache_ctrl = server_ref.dispatch(method, self.path, hdrs, raw)
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", cache_ctrl)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

        self._httpd = ThreadingHTTPServer((self.host, self._requested_port), Handler)
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.25},
            name="kibo-ui-http",
            daemon=True,
        )
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
