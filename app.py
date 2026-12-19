# -*- coding: utf-8 -*-
"""B 站字幕批量下载 —— 本地 Web 服务。

启动：python app.py
默认仅监听 127.0.0.1，不向局域网暴露。
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import platform
import subprocess
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from bili import BiliClient, BiliError, DEFAULT_DATA_DIR, DEFAULT_DOWNLOAD_DIR, ROOT_DIR

INDEX_PATH = ROOT_DIR / "web" / "index.html"
MAX_BODY_BYTES = 1024 * 1024
VALID_LANG_MODES = {"zh", "zh_en", "all"}


def log(message: str) -> None:
    print(f"[bili-srt] {message}", flush=True)


class App:
    def __init__(self, client: BiliClient):
        self.client = client
        self.tasks: dict[str, dict[str, Any]] = {}
        self.tasks_lock = threading.RLock()

    # ------------------------------------------------------------------
    # 任务
    # ------------------------------------------------------------------
    def start_download(self, payload: dict[str, Any]) -> dict[str, Any]:
        video_input = str(payload.get("bvid") or payload.get("url") or "").strip()
        if not video_input:
            raise BiliError("缺少视频 BV 号或链接")

        raw_pages = payload.get("pages")
        if not isinstance(raw_pages, list) or not raw_pages:
            raise BiliError("请先选择至少一个分集")
        page_numbers: list[int] = []
        for item in raw_pages:
            try:
                number = int(item)
            except (TypeError, ValueError):
                raise BiliError("分集参数无效") from None
            if number not in page_numbers:
                page_numbers.append(number)
        if not page_numbers:
            raise BiliError("请先选择至少一个分集")

        lang_mode = str(payload.get("lang_mode") or "zh")
        if lang_mode not in VALID_LANG_MODES:
            raise BiliError("字幕语言选项无效")

        task_id = uuid.uuid4().hex[:12]
        now = time.time()
        task: dict[str, Any] = {
            "id": task_id,
            "status": "running",
            "error": "",
            "created_at": now,
            "finished_at": None,
            "video": None,
            "lang_mode": lang_mode,
            "output_dir": "",
            "total": len(page_numbers),
            "done": 0,
            "success": 0,
            "empty": 0,
            "failed": 0,
            "items": {},
        }
        with self.tasks_lock:
            self._prune_tasks_locked()
            self.tasks[task_id] = task

        worker = threading.Thread(
            target=self._run_download_task,
            args=(task_id, video_input, page_numbers, lang_mode),
            name=f"download-{task_id}",
            daemon=True,
        )
        worker.start()
        return {"task_id": task_id, "status": "running", "message": "字幕下载任务已启动"}

    def _prune_tasks_locked(self) -> None:
        if len(self.tasks) < 40:
            return
        finished = [
            (task.get("finished_at") or task.get("created_at") or 0, task_id)
            for task_id, task in self.tasks.items()
            if task.get("status") in ("completed", "failed")
        ]
        finished.sort()
        for _, task_id in finished[: max(0, len(self.tasks) - 25)]:
            self.tasks.pop(task_id, None)

    def _run_download_task(
        self, task_id: str, video_input: str, page_numbers: list[int], lang_mode: str
    ) -> None:
        log(f"任务 {task_id} 开始：{video_input}，分集 {page_numbers}，语言 {lang_mode}")
        try:
            for event in self.client.iter_download(video_input, page_numbers, lang_mode):
                event_type = event.get("type")
                with self.tasks_lock:
                    task = self.tasks.get(task_id)
                    if task is None:
                        return
                    if event_type == "video":
                        task["video"] = event.get("video")
                        task["output_dir"] = event.get("output_dir", "")
                        task["total"] = int(event.get("total") or 0)
                        task["items"] = {
                            str(page["page"]): {
                                "page": page["page"],
                                "title": page.get("title", ""),
                                "status": "pending",
                                "message": "等待处理",
                                "files": [],
                                "track_source": "",
                                "tracks_found": 0,
                            }
                            for page in (event.get("pages") or [])
                        }
                    elif event_type == "page_start":
                        item = task["items"].setdefault(
                            str(event.get("page")),
                            {
                                "page": event.get("page"),
                                "title": event.get("title", ""),
                                "status": "pending",
                                "message": "",
                                "files": [],
                                "track_source": "",
                                "tracks_found": 0,
                            },
                        )
                        item["status"] = "running"
                        item["message"] = "正在获取字幕…"
                    elif event_type == "page_done":
                        page = event.get("page")
                        item = task["items"].setdefault(
                            str(page),
                            {
                                "page": page,
                                "title": event.get("title", ""),
                                "status": "pending",
                                "message": "",
                                "files": [],
                                "track_source": "",
                                "tracks_found": 0,
                            },
                        )
                        page_status = event.get("status", "error")
                        item["status"] = page_status
                        item["message"] = event.get("message", "")
                        item["files"] = event.get("files") or []
                        item["track_source"] = event.get("track_source", "")
                        item["tracks_found"] = int(event.get("tracks_found") or 0)
                        task["done"] = int(task.get("done") or 0) + 1
                        if page_status == "done":
                            task["success"] = int(task.get("success") or 0) + 1
                        elif page_status == "empty":
                            task["empty"] = int(task.get("empty") or 0) + 1
                        else:
                            task["failed"] = int(task.get("failed") or 0) + 1
                    elif event_type == "done":
                        task["status"] = "completed"
                        task["finished_at"] = time.time()
                        task["output_dir"] = event.get("output_dir") or task.get("output_dir", "")
            with self.tasks_lock:
                task = self.tasks.get(task_id)
                if task and task.get("status") == "running":
                    task["status"] = "completed"
                    task["finished_at"] = time.time()
        except Exception as exc:
            with self.tasks_lock:
                task = self.tasks.get(task_id)
                if task is not None:
                    task["status"] = "failed"
                    task["error"] = str(exc) or "下载任务失败"
                    task["finished_at"] = time.time()
            log(f"任务 {task_id} 失败：{exc}")

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self.tasks_lock:
            task = self.tasks.get(task_id)
            return copy.deepcopy(task) if task is not None else None

    def open_output_folder(self, task_id: str) -> dict[str, Any]:
        task = self.get_task(task_id)
        if not task:
            raise BiliError("找不到这个下载任务")
        output_dir = task.get("output_dir")
        if not output_dir:
            raise BiliError("任务尚未生成输出目录")
        folder = Path(output_dir).resolve()
        base = self.client.download_dir.resolve()
        try:
            folder.relative_to(base)
        except ValueError:
            raise BiliError("输出目录不在允许范围内") from None
        if not folder.exists():
            raise BiliError("输出目录不存在")
        try:
            if platform.system() == "Windows":
                os.startfile(str(folder))  # type: ignore[attr-defined]
            elif platform.system() == "Darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except Exception as exc:
            raise BiliError(f"打开文件夹失败：{exc}") from exc
        return {"ok": True, "path": str(folder)}


class LocalHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], handler: type[BaseHTTPRequestHandler], app: App):
        self.app = app
        super().__init__(server_address, handler)


class Handler(BaseHTTPRequestHandler):
    server_version = "bili-srt/1.0.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if os.environ.get("BILI_SRT_DEBUG"):
            super().log_message(format, *args)

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    # ------------------------------------------------------------------
    # 响应助手
    # ------------------------------------------------------------------
    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status: int, data: Any) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _read_json_body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise BiliError("请求长度无效") from None
        if length <= 0:
            raise BiliError("请求内容为空")
        if length > MAX_BODY_BYTES:
            raise BiliError("请求内容过大")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise BiliError("请求数据不是有效的 JSON") from None
        if not isinstance(data, dict):
            raise BiliError("请求数据格式错误")
        return data

    def _serve_index(self) -> None:
        if not INDEX_PATH.exists():
            self._send_bytes(500, b"web/index.html not found", "text/plain; charset=utf-8")
            return
        body = INDEX_PATH.read_bytes()
        self._send_bytes(200, body, "text/html; charset=utf-8")

    def _handle_error(self, exc: Exception) -> None:
        self.close_connection = True
        if isinstance(exc, BiliError):
            self._send_json(400, {"error": str(exc)})
            return
        traceback.print_exc()
        self._send_json(500, {"error": f"服务器内部错误：{exc}"})

    # ------------------------------------------------------------------
    # GET
    # ------------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                self._serve_index()
            elif path == "/favicon.ico":
                self._send_bytes(204, b"", "image/x-icon")
            elif path == "/api/health":
                self._send_json(200, {"ok": True, "name": "bili-srt"})
            elif path == "/api/me":
                force = (query.get("force") or [""])[0] in ("1", "true", "yes")
                self._send_json(200, self.app.client.get_login_state(force=force))
            elif path == "/api/auth/qr/status":
                key = (query.get("key") or [""])[0]
                self._send_json(200, self.app.client.qr_poll(key))
            elif path.startswith("/api/tasks/"):
                task_id = unquote(path[len("/api/tasks/"):])
                task = self.app.get_task(task_id)
                if task is None:
                    self._send_json(404, {"error": "任务不存在或已过期"})
                else:
                    self._send_json(200, task)
            else:
                self._send_json(404, {"error": "接口不存在"})
        except Exception as exc:
            self._handle_error(exc)

    # ------------------------------------------------------------------
    # 请求来源校验（仅允许本机页面；防跨站 POST）
    # ------------------------------------------------------------------
    def _is_trusted_post(self) -> bool:
        host_header = (self.headers.get("Host") or "").strip().lower()
        if not host_header:
            return False
        if host_header.startswith("[") and "]" in host_header:
            hostname = host_header[1:host_header.index("]")]
        elif ":" in host_header:
            hostname = host_header.rsplit(":", 1)[0]
        else:
            hostname = host_header
        bind_host = str(getattr(self.server, "server_address", ("",))[0]).lower()
        if bind_host not in ("", "0.0.0.0", "::"):
            allowed_hosts = {"127.0.0.1", "localhost", "::1", bind_host}
            if hostname not in allowed_hosts:
                return False
        origin = self.headers.get("Origin")
        if origin:
            try:
                origin_host = urlparse(origin).netloc.lower()
            except ValueError:
                return False
            if origin_host != host_header:
                return False
        return True

    # ------------------------------------------------------------------
    # POST
    # ------------------------------------------------------------------
    def do_POST(self) -> None:  # noqa: N802
        if not self._is_trusted_post():
            self.close_connection = True
            self._send_json(403, {"error": "仅允许本机页面访问该接口"})
            return
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/auth/qr":
                self._send_json(200, self.app.client.qr_generate())
            elif path == "/api/auth/logout":
                self._send_json(200, self.app.client.logout())
            elif path == "/api/parse":
                payload = self._read_json_body()
                self._send_json(200, self.app.client.parse_video(str(payload.get("url") or "")))
            elif path == "/api/download":
                payload = self._read_json_body()
                self._send_json(200, self.app.start_download(payload))
            elif path == "/api/open-folder":
                payload = self._read_json_body()
                self._send_json(200, self.app.open_output_folder(str(payload.get("task_id") or "")))
            else:
                self._send_json(404, {"error": "接口不存在"})
        except Exception as exc:
            self._handle_error(exc)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="B 站字幕批量下载本地工具")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机）")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765，被占用时自动尝试后续端口）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR), help="登录态数据目录")
    parser.add_argument("--download-dir", default=str(DEFAULT_DOWNLOAD_DIR), help="字幕输出目录")
    parser.add_argument("--download-delay", type=float, default=0.25, help="每个分集之间的间隔秒数")
    args = parser.parse_args(argv)

    client = BiliClient(
        data_dir=args.data_dir,
        download_dir=args.download_dir,
        download_delay=args.download_delay,
    )
    app = App(client)

    server: LocalHTTPServer | None = None
    chosen_port = args.port
    last_error: Exception | None = None
    for offset in range(10):
        candidate = args.port + offset
        try:
            server = LocalHTTPServer((args.host, candidate), Handler, app)
            chosen_port = candidate
            break
        except OSError as exc:
            last_error = exc
            continue
    if server is None:
        print(f"[错误] 无法监听端口 {args.port}-{args.port + 9}：{last_error}")
        return 1

    host_for_url = args.host
    if host_for_url in ("0.0.0.0", "::", ""):
        host_for_url = "127.0.0.1"
    url = f"http://{host_for_url}:{chosen_port}"
    print("=" * 56)
    print("  B 站字幕批量下载")
    print(f"  打开页面：{url}")
    print(f"  字幕目录：{Path(args.download_dir).resolve()}")
    print(f"  登录数据：{Path(args.data_dir).resolve() / 'session.json'}")
    print("  按 Ctrl+C 结束程序")
    print("=" * 56, flush=True)

    if not args.no_browser:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[bili-srt] 已停止")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
