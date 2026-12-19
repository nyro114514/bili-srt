# -*- coding: utf-8 -*-
"""Bilibili 字幕批量下载核心逻辑。

只依赖 Python 标准库；二维码渲染使用可选的 segno（仅生成登录二维码时需要）。
协议与算法参考 / 移植自以下 MIT 项目：
  - ymt200120/bili-subtitle（dm-view 匿名通道、字幕归属校验、Protobuf 解码、WBI 重试）
  - lululu811/bilibili-subtitle-downloader（WBI 签名、SRT 转换、API fallback 思路）
  - WittF/bilibili-qr-login / Tsuk1ko/bilibili-qr-login（扫码登录与 buvid 流程）
详见 THIRD_PARTY_NOTICES.md。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any, Iterator

ROOT_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = ROOT_DIR / "data"
DEFAULT_DOWNLOAD_DIR = ROOT_DIR / "downloads"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BASE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept": "application/json, text/plain, */*",
}

VIEW_API = "https://api.bilibili.com/x/web-interface/view"
NAV_API = "https://api.bilibili.com/x/web-interface/nav"
PLAYER_WBI_API = "https://api.bilibili.com/x/player/wbi/v2"
DM_VIEW_API = "https://api.bilibili.com/x/v2/dm/view"
WEB_VIEW_API = "https://api.bilibili.com/x/v2/subtitle/web/view"
FINGERPRINT_API = "https://api.bilibili.com/x/frontend/finger/spi"
QR_GENERATE_API = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
QR_POLL_API = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
LOGOUT_API = "https://passport.bilibili.com/login/exit/v2"
COOKIE_INFO_API = "https://passport.bilibili.com/x/passport-login/web/cookie/info"
COOKIE_REFRESH_API = "https://passport.bilibili.com/x/passport-login/web/cookie/refresh"
COOKIE_CONFIRM_API = "https://passport.bilibili.com/x/passport-login/web/confirm/refresh"

BV_RE = re.compile(r"BV[0-9A-Za-z]{10}")
AV_RE = re.compile(r"(?:^|[^0-9A-Za-z])av(\d+)(?:$|[^0-9A-Za-z])", re.IGNORECASE)
SHORT_LINK_HOSTS = {"b23.tv", "bili2233.cn"}

# 文档中的 WBI 64 位重排表
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

# 字幕 URL 归属校验（来自 ymt200120/bili-subtitle 的 dm-view 规则）
PROD_PATH_PREFIX = "/bfs/ai_subtitle/prod"
DIGEST_LENGTHS = (16, 32, 40, 64, 128)
HEX_RE = re.compile(r"^[0-9a-f]+$", re.IGNORECASE)

# Cookie 刷新使用的 B 站 Web 端 RSA 公钥（JWK n / e）
COOKIE_REFRESH_PUBLIC_N_B64 = (
    "y4HdjgJHBlbaBN04VERG4qNBIFHP6a3GozCl75AihQloSWCXC5HDNgyinEnhaQ_4-gaMud_GF50elYXLl"
    "CToR9se9Z8z433U3KjM-3Yx7ptKkmQNAMggQwAVKgq3zYAoidNEWuxpkY_mAitTSRLnsJW-NCTa0bqBF"
    "F6Wm1MxgfE"
)
COOKIE_REFRESH_PUBLIC_E = 65537
COOKIE_REFRESH_CHECK_INTERVAL = 6 * 3600

LANG_MODE_LABELS = {
    "zh": "中文字幕",
    "zh_en": "中英文字幕",
    "all": "全部语言",
}
LANG_MODE_ALLOWED = {
    "zh": {"zh"},
    "zh_en": {"zh", "en"},
}


class BiliError(Exception):
    """可展示给用户的业务/网络错误。"""


class HttpResult:
    def __init__(self, status: int, headers: Any, body: bytes, final_url: str = ""):
        self.status = status
        self.headers = headers
        self.body = body
        self.final_url = final_url

    def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BiliError(f"接口返回了无法解析的内容（HTTP {self.status}）") from exc

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


def _header_values(headers: Any, name: str) -> list[str]:
    if headers is None:
        return []
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        return list(get_all(name) or [])
    values: list[str] = []
    for key, value in headers.items():
        if str(key).lower() == name.lower():
            if isinstance(value, (list, tuple)):
                values.extend(str(v) for v in value)
            else:
                values.append(str(value))
    return values


def parse_set_cookie_headers(headers: Any) -> list[tuple[str, str, float | None]]:
    """解析 HTTP 响应中的多条 Set-Cookie，返回 (name, value, expires_ts)。"""
    cookies: list[tuple[str, str, float | None]] = []
    for raw in _header_values(headers, "Set-Cookie"):
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            continue
        for name, morsel in jar.items():
            value = morsel.value
            expires: float | None = None
            max_age = morsel.get("max-age")
            if max_age:
                try:
                    expires = time.time() + int(max_age)
                except (TypeError, ValueError):
                    pass
            elif morsel.get("expires"):
                try:
                    expires = parsedate_to_datetime(morsel["expires"]).timestamp()
                except (TypeError, ValueError, OverflowError):
                    pass
            cookies.append((name, value, expires))
    return cookies


class SessionStore:
    """本地登录态：Cookie、refresh_token、用户信息，写入 data/session.json。"""

    def __init__(self, path: Path, autosave: bool = True):
        self.path = Path(path)
        self.autosave = autosave
        self._lock = threading.RLock()
        self.cookies: dict[str, dict[str, Any]] = {}
        self.refresh_token = ""
        self.user: dict[str, Any] | None = None
        self.saved_at = 0.0
        self.last_refresh_check = 0.0
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        raw_cookies = data.get("cookies") or {}
        cookies: dict[str, dict[str, Any]] = {}
        if isinstance(raw_cookies, dict):
            for name, item in raw_cookies.items():
                if isinstance(item, dict):
                    cookies[str(name)] = {
                        "value": str(item.get("value", "")),
                        "expires": item.get("expires"),
                    }
                else:
                    cookies[str(name)] = {"value": str(item), "expires": None}
        self.cookies = cookies
        self.refresh_token = str(data.get("refresh_token") or "")
        user = data.get("user")
        self.user = user if isinstance(user, dict) else None
        self.saved_at = float(data.get("saved_at") or 0)
        self.last_refresh_check = float(data.get("last_refresh_check") or 0)

    def save(self) -> None:
        with self._lock:
            payload = {
                "cookies": self.cookies,
                "refresh_token": self.refresh_token,
                "user": self.user,
                "saved_at": time.time(),
                "last_refresh_check": self.last_refresh_check,
            }
            text = json.dumps(payload, ensure_ascii=False, indent=2)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(
            f".{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)

    def _save_if_needed(self) -> None:
        if self.autosave:
            self.save()

    def cookie_value(self, name: str) -> str:
        with self._lock:
            item = self.cookies.get(name)
            if not item:
                return ""
            expires = item.get("expires")
            if expires is not None:
                try:
                    if float(expires) <= time.time():
                        return ""
                except (TypeError, ValueError):
                    pass
            return str(item.get("value", ""))

    def has_login(self) -> bool:
        return bool(self.cookie_value("SESSDATA"))

    def set_cookie(self, name: str, value: str, expires: float | None = None) -> None:
        with self._lock:
            self.cookies[name] = {"value": str(value), "expires": expires}

    def merge_cookies(self, items: list[tuple[str, str, float | None]]) -> None:
        with self._lock:
            for name, value, expires in items:
                if not name:
                    continue
                self.cookies[name] = {"value": str(value), "expires": expires}

    def cookie_header(self) -> str:
        with self._lock:
            parts: list[str] = []
            for name in list(self.cookies.keys()):
                value = self.cookie_value(name)
                if value:
                    parts.append(f"{name}={value}")
            return "; ".join(parts)

    def clear(self) -> None:
        with self._lock:
            self.cookies = {}
            self.refresh_token = ""
            self.user = None
            self.saved_at = 0.0
            self.last_refresh_check = 0.0
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def _mgf1_sha256(seed: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hashlib.sha256(seed + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(out[:length])


def rsa_oaep_sha256_hex(n: int, e: int, message: bytes) -> str:
    """用 RSA-OAEP(SHA-256) 公钥加密，返回小写 hex（B 站 CorrespondPath 算法）。"""
    k = (n.bit_length() + 7) // 8
    hlen = hashlib.sha256().digest_size
    if len(message) > k - 2 * hlen - 2:
        raise ValueError("message too long for RSA key size")
    lhash = hashlib.sha256(b"").digest()
    ps = b"\x00" * (k - len(message) - 2 * hlen - 2)
    db = lhash + ps + b"\x01" + message
    seed = secrets.token_bytes(hlen)
    db_mask = _mgf1_sha256(seed, k - hlen - 1)
    masked_db = bytes(a ^ b for a, b in zip(db, db_mask))
    seed_mask = _mgf1_sha256(masked_db, hlen)
    masked_seed = bytes(a ^ b for a, b in zip(seed, seed_mask))
    em = b"\x00" + masked_seed + masked_db
    cipher = pow(int.from_bytes(em, "big"), e, n)
    return cipher.to_bytes(k, "big").hex()


def _cookie_refresh_public_numbers() -> tuple[int, int]:
    padded = COOKIE_REFRESH_PUBLIC_N_B64 + "=" * (-len(COOKIE_REFRESH_PUBLIC_N_B64) % 4)
    n = int.from_bytes(base64.urlsafe_b64decode(padded.encode("ascii")), "big")
    return n, COOKIE_REFRESH_PUBLIC_E


def get_mixin_key(img_key: str, sub_key: str) -> str:
    raw = str(img_key) + str(sub_key)
    return "".join(raw[i] for i in MIXIN_KEY_ENC_TAB if i < len(raw))[:32]


def _wbi_encode_value(value: Any) -> str:
    text = str(value)
    for ch in "!'()*":
        text = text.replace(ch, "")
    return urllib.parse.quote(text, safe="")


def sign_wbi_params(params: dict[str, Any], mixin_key: str, wts: int | None = None) -> tuple[str, str, int]:
    """对参数做 WBI 签名，返回 (encoded_query, w_rid, wts)。"""
    ts = int(wts if wts is not None else time.time())
    all_params = dict(params)
    all_params["wts"] = ts
    query = "&".join(
        f"{urllib.parse.quote(str(key), safe='')}={_wbi_encode_value(all_params[key])}"
        for key in sorted(all_params.keys(), key=str)
    )
    w_rid = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    return query, w_rid, ts


def _key_from_url(url: str) -> str:
    tail = str(url or "").split("?", 1)[0].rstrip("/").split("/")[-1]
    return re.sub(r"\.[a-z0-9]+$", "", tail, flags=re.IGNORECASE)


def _is_digest(text: str) -> bool:
    return len(text) in DIGEST_LENGTHS and bool(HEX_RE.fullmatch(text))


def _get_production_path(url: str) -> tuple[str, str] | None:
    raw = str(url or "")
    end_match = re.search(r"[?#]", raw)
    before_query = raw[: end_match.start()] if end_match else raw
    path = re.sub(r"^(?:[a-z][a-z0-9+.-]*:)?//[^/]*", "", before_query, flags=re.IGNORECASE)
    if not path.startswith(PROD_PATH_PREFIX):
        return None
    after_marker = path[len(PROD_PATH_PREFIX):]
    if after_marker and after_marker[0] != "/":
        return None
    object_path = after_marker[1:]
    slash = object_path.find("/")
    if slash < 0:
        return object_path, ""
    return object_path[:slash], object_path[slash:]


def _classify_prod_body(body: str, aid: str, cid: str) -> str:
    expected = f"{aid}{cid}"
    if body.startswith(expected):
        return "verified" if _is_digest(body[len(expected):]) else "foreign"
    for length in DIGEST_LENGTHS:
        if len(body) <= length:
            continue
        ids = body[: -length]
        if re.fullmatch(r"\d{16,}", ids) and _is_digest(body[-length:]):
            return "foreign"
    return "query"


def _mentions_number(url: str, number: str) -> bool:
    if not number:
        return False
    return bool(re.search(rf"(^|[^0-9]){re.escape(str(number))}([^0-9]|$)", url))


def classify_subtitle_ownership(url: str, aid: int | str, cid: int | str) -> str:
    """字幕 URL 归属分类：verified / foreign / query（移植自 bili-subtitle）。"""
    if not url or not aid or not cid:
        return "query"
    aid_s, cid_s = str(aid), str(cid)
    prod = _get_production_path(url)
    if prod is not None:
        body, suffix = prod
        kind = _classify_prod_body(body, aid_s, cid_s)
        if suffix:
            return "foreign" if kind == "foreign" else "query"
        return kind
    has_aid = _mentions_number(url, aid_s)
    has_cid = _mentions_number(url, cid_s)
    if has_aid and has_cid:
        return "verified"
    if has_aid:
        return "foreign"
    return "query"


def normalize_subtitle_url(url: str) -> str:
    value = str(url or "").strip()
    if value.startswith("//"):
        return "https:" + value
    if value.startswith("http://"):
        return "https://" + value[len("http://"):]
    return value


def language_base(lan: str) -> str:
    value = str(lan or "").strip().lower()
    if value.startswith("ai-"):
        value = value[3:]
    return re.split(r"[-_]", value, maxsplit=1)[0]


def language_score(track: dict[str, Any]) -> int:
    base = language_base(track.get("lan", ""))
    if base == "zh":
        return 3
    if base == "en":
        return 2
    return 1 if base else 0


def filter_tracks_by_mode(tracks: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    if mode == "all":
        return list(tracks)
    allowed = LANG_MODE_ALLOWED.get(mode)
    if allowed is None:
        raise BiliError(f"不支持的字幕语言选项：{mode}")
    return [t for t in tracks if language_base(t.get("lan", "")) in allowed]


def format_srt_time(seconds: float) -> str:
    total_ms = int(round(float(seconds) * 1000))
    if total_ms < 0:
        total_ms = 0
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def json_subtitle_to_cues(sub_data: Any) -> list[tuple[float, float, str]]:
    if not isinstance(sub_data, dict):
        return []
    body = sub_data.get("body")
    if not isinstance(body, list):
        return []
    cues: list[tuple[float, float, str]] = []
    for item in body:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item.get("from", 0))
            end = float(item.get("to", 0))
        except (TypeError, ValueError):
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        if end < start:
            start, end = end, start
        cues.append((start, end, content))
    cues.sort(key=lambda cue: (cue[0], cue[1]))
    deduped: list[tuple[float, float, str]] = []
    for cue in cues:
        if not deduped or cue != deduped[-1]:
            deduped.append(cue)
    return deduped


def cues_to_srt(cues: list[tuple[float, float, str]]) -> str:
    blocks: list[str] = []
    for index, (start, end, content) in enumerate(cues, 1):
        blocks.append(f"{index}\n{format_srt_time(start)} --> {format_srt_time(end)}\n{content}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def sanitize_filename(name: str, fallback: str = "untitled", max_length: int = 80) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name or ""))
    value = re.sub(r"\s+", " ", value).strip().strip(".")
    if not value:
        value = fallback
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])", value):
        value = "_" + value
    if len(value) > max_length:
        value = value[:max_length].rstrip(" .")
    return value or fallback


def make_qr_data_uri(content: str) -> str:
    try:
        import segno
    except ImportError as exc:
        raise BiliError("缺少 segno 依赖，请先运行：pip install -r requirements.txt") from exc
    qr = segno.make(content, error="m")
    try:
        return qr.svg_data_uri(scale=6, border=2, dark="#111827", light="#ffffff")
    except TypeError:
        return qr.svg_data_uri(scale=6, border=2)


class WbiSigner:
    def __init__(self, client: "BiliClient"):
        self.client = client
        self._lock = threading.Lock()
        self._keys: tuple[str, str, str] | None = None
        self._fetched_at = 0.0

    def invalidate(self) -> None:
        with self._lock:
            self._keys = None
            self._fetched_at = 0.0

    def get_keys(self, force: bool = False) -> tuple[str, str, str]:
        with self._lock:
            if not force and self._keys and time.time() - self._fetched_at < 900:
                return self._keys
            result = self.client.request(NAV_API, authenticated=True, timeout=12)
            payload = result.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            wbi_img = (data or {}).get("wbi_img") if isinstance(data, dict) else None
            img_key = _key_from_url((wbi_img or {}).get("img_url", ""))
            sub_key = _key_from_url((wbi_img or {}).get("sub_url", ""))
            if not img_key or not sub_key:
                raise BiliError("无法从 nav 接口获取 WBI 密钥")
            keys = (img_key, sub_key, get_mixin_key(img_key, sub_key))
            self._keys = keys
            self._fetched_at = time.time()
            return keys

    def sign(self, params: dict[str, Any], wts: int | None = None) -> tuple[str, str]:
        _, _, mixin_key = self.get_keys()
        query, w_rid, _ = sign_wbi_params(params, mixin_key, wts)
        return query, w_rid


class BiliClient:
    def __init__(
        self,
        data_dir: str | Path | None = None,
        download_dir: str | Path | None = None,
        download_delay: float = 0.25,
    ):
        self.data_dir = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
        self.download_dir = Path(download_dir) if download_dir else DEFAULT_DOWNLOAD_DIR
        self.download_delay = max(0.0, float(download_delay))
        self.session = SessionStore(self.data_dir / "session.json")
        self.wbi = WbiSigner(self)
        self._me_lock = threading.RLock()
        self._me_cache: tuple[float, dict[str, Any]] | None = None

    # ------------------------------------------------------------------
    # HTTP 层
    # ------------------------------------------------------------------
    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        form: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        authenticated: bool = True,
        timeout: float = 15,
    ) -> HttpResult:
        request_headers = dict(BASE_HEADERS)
        if authenticated:
            cookie_header = self.session.cookie_header()
            if cookie_header:
                request_headers["Cookie"] = cookie_header
        if headers:
            request_headers.update(headers)

        body: bytes | None = None
        if form is not None:
            body = urllib.parse.urlencode(form).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        elif json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")

        request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return HttpResult(
                    response.status,
                    response.headers,
                    response.read(),
                    response.geturl(),
                )
        except urllib.error.HTTPError as exc:
            try:
                error_body = exc.read()
            except Exception:
                error_body = b""
            return HttpResult(exc.code, exc.headers, error_body, getattr(exc, "url", url))
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise BiliError(f"网络请求失败：{reason}") from exc
        except TimeoutError as exc:
            raise BiliError("网络请求超时，请稍后重试") from exc
        except Exception as exc:
            raise BiliError(f"网络请求失败：{exc}") from exc

    # ------------------------------------------------------------------
    # 扫码登录 / 登录态 / 退出登录
    # ------------------------------------------------------------------
    def qr_generate(self) -> dict[str, Any]:
        result = self.request(QR_GENERATE_API + "?source=main-fe-header", authenticated=False)
        payload = result.json()
        if result.status != 200 or not isinstance(payload, dict) or payload.get("code") != 0:
            message = payload.get("message") if isinstance(payload, dict) else ""
            raise BiliError(f"获取登录二维码失败：{message or f'HTTP {result.status}'}")
        data = payload.get("data") or {}
        qr_url = str(data.get("url") or "")
        key = str(data.get("qrcode_key") or "")
        if not qr_url or not key:
            raise BiliError("登录接口未返回二维码内容")
        return {"key": key, "url": qr_url, "qr_svg": make_qr_data_uri(qr_url)}

    def qr_poll(self, key: str) -> dict[str, Any]:
        if not key:
            raise BiliError("缺少二维码 key")
        query = urllib.parse.urlencode({"qrcode_key": key, "source": "main-fe-header"})
        result = self.request(f"{QR_POLL_API}?{query}", authenticated=False)
        payload = result.json()
        if result.status != 200 or not isinstance(payload, dict):
            raise BiliError(f"查询扫码状态失败（HTTP {result.status}）")
        if payload.get("code") != 0:
            return {
                "status": "error",
                "code": payload.get("code"),
                "message": payload.get("message") or "登录接口返回错误",
            }
        data = payload.get("data") or {}
        code = data.get("code")
        if code == 86101:
            return {"status": "waiting", "code": code, "message": "等待扫码"}
        if code == 86090:
            return {"status": "scanned", "code": code, "message": "已扫码，请在手机端确认登录"}
        if code == 86038:
            return {"status": "expired", "code": code, "message": "二维码已过期，请刷新"}
        if code != 0:
            return {
                "status": "error",
                "code": code,
                "message": data.get("message") or "登录失败，请重试",
            }

        new_cookies = parse_set_cookie_headers(result.headers)
        if not any(name == "SESSDATA" for name, _, _ in new_cookies):
            return {"status": "error", "code": "no_cookie", "message": "登录成功但未收到会话 Cookie，请重试"}

        self.session.merge_cookies(new_cookies)
        self.session.refresh_token = str(data.get("refresh_token") or "")
        self.session.last_refresh_check = time.time()
        self.session.save()

        # 补充 buvid3 / buvid4（bili-subtitle 与 QR 登录项目都使用这一流程）
        try:
            spi = self.request(FINGERPRINT_API, authenticated=False, timeout=10).json()
            if isinstance(spi, dict) and spi.get("code") == 0:
                spi_data = spi.get("data") or {}
                expires = time.time() + 365 * 86400
                if spi_data.get("b_3"):
                    self.session.set_cookie("buvid3", str(spi_data["b_3"]), expires)
                if spi_data.get("b_4"):
                    self.session.set_cookie("buvid4", str(spi_data["b_4"]), expires)
                self.session.set_cookie("b_nut", str(int(time.time())), expires)
        except Exception:
            pass

        self.wbi.invalidate()
        self._invalidate_me_cache()

        user: dict[str, Any] | None = None
        verified = False
        try:
            nav = self._nav_payload()
            if nav.get("code") == 0 and (nav.get("data") or {}).get("isLogin"):
                user = self._user_from_nav(nav)
                verified = True
                self.session.user = user
        except Exception:
            pass
        self.session.save()
        return {"status": "success", "code": 0, "message": "登录成功", "user": user, "verified": verified}

    def _nav_payload(self, timeout: float = 12) -> dict[str, Any]:
        result = self.request(NAV_API, authenticated=True, timeout=timeout)
        payload = result.json()
        if not isinstance(payload, dict):
            raise BiliError("nav 接口返回格式异常")
        return payload

    @staticmethod
    def _user_from_nav(payload: dict[str, Any]) -> dict[str, Any]:
        data = payload.get("data") or {}
        level_info = data.get("level_info") or {}
        vip_info = data.get("vipInfo") or {}
        return {
            "mid": data.get("mid"),
            "uname": data.get("uname") or "B站用户",
            "face": data.get("face") or "",
            "level": level_info.get("current_level"),
            "vip": bool(data.get("vipStatus") == 1 or vip_info.get("vipStatus") == 1),
        }

    def _invalidate_me_cache(self) -> None:
        self._me_cache = None

    def get_login_state(self, force: bool = False) -> dict[str, Any]:
        with self._me_lock:
            now = time.time()
            if not force and self._me_cache and now - self._me_cache[0] < 20:
                return self._me_cache[1]

            if not self.session.has_login():
                result = {"logged_in": False, "user": None}
                self._me_cache = (now, result)
                return result

            self._maybe_refresh_session_locked()

            try:
                payload = self._nav_payload()
            except BiliError as exc:
                result = {
                    "logged_in": bool(self.session.has_login()),
                    "user": self.session.user,
                    "warning": str(exc),
                }
                return result

            code = payload.get("code")
            data = payload.get("data") or {}
            if code == 0 and data.get("isLogin"):
                user = self._user_from_nav(payload)
                old_user = self.session.user
                self.session.user = user
                if user != old_user:
                    self.session.save()
                result = {"logged_in": True, "user": user}
                self._me_cache = (time.time(), result)
                return result

            if code in (-101, -111) or (code == 0 and not data.get("isLogin")):
                self.session.clear()
                self.wbi.invalidate()
                result = {
                    "logged_in": False,
                    "user": None,
                    "expired": True,
                    "message": "登录状态已失效，请重新扫码登录",
                }
                self._me_cache = (time.time(), result)
                return result

            result = {
                "logged_in": True,
                "user": self.session.user,
                "warning": payload.get("message") or f"B 站返回 code {code}",
            }
            self._me_cache = (time.time(), result)
            return result

    def logout(self) -> dict[str, Any]:
        with self._me_lock:
            remote_ok = False
            csrf = self.session.cookie_value("bili_jct")
            had_cookie = self.session.has_login()
            if had_cookie and csrf:
                try:
                    result = self.request(
                        LOGOUT_API,
                        method="POST",
                        form={"biliCSRF": csrf, "gourl": "https://www.bilibili.com/"},
                        authenticated=True,
                        timeout=12,
                    )
                    if result.status == 200 and result.body.lstrip().startswith(b"{"):
                        payload = result.json()
                        remote_ok = bool(payload.get("code") == 0 or payload.get("status") is True)
                except Exception:
                    pass
            self.session.clear()
            self.wbi.invalidate()
            self._invalidate_me_cache()
            message = "已退出登录，本机登录信息已清除"
            if had_cookie and not remote_ok:
                message += "（B 站服务器未确认注销，但本地会话已清除）"
            return {"ok": True, "remote": remote_ok, "message": message}

    def _maybe_refresh_session_locked(self) -> bool:
        """按需刷新 Cookie。失败时保留当前会话，不影响使用。"""
        now = time.time()
        if not self.session.refresh_token or not self.session.has_login():
            return False
        if now - (self.session.last_refresh_check or 0) < COOKIE_REFRESH_CHECK_INTERVAL:
            return False
        self.session.last_refresh_check = now
        self.session.save()

        try:
            csrf = self.session.cookie_value("bili_jct")
            if not csrf:
                return False
            query = urllib.parse.urlencode({"csrf": csrf})
            info = self.request(f"{COOKIE_INFO_API}?{query}", authenticated=True, timeout=10).json()
            if not isinstance(info, dict) or info.get("code") != 0:
                return False
            info_data = info.get("data") or {}
            if not info_data.get("refresh"):
                return False
            timestamp = info_data.get("timestamp") or int(time.time() * 1000)

            n, e = _cookie_refresh_public_numbers()
            correspond_path = rsa_oaep_sha256_hex(n, e, f"refresh_{int(timestamp)}".encode("utf-8"))
            corr = self.request(
                f"https://www.bilibili.com/correspond/1/{correspond_path}",
                authenticated=True,
                timeout=10,
            )
            if corr.status != 200:
                return False
            match = re.search(r'id=["\']1-name["\'][^>]*>([^<]+)<', corr.text())
            if not match:
                return False
            refresh_csrf = match.group(1).strip()
            old_refresh_token = self.session.refresh_token

            refresh_result = self.request(
                COOKIE_REFRESH_API,
                method="POST",
                form={
                    "csrf": csrf,
                    "refresh_csrf": refresh_csrf,
                    "source": "main_web",
                    "refresh_token": old_refresh_token,
                },
                authenticated=True,
                timeout=10,
            )
            refresh_payload = refresh_result.json()
            if not isinstance(refresh_payload, dict) or refresh_payload.get("code") != 0:
                return False
            new_cookies = parse_set_cookie_headers(refresh_result.headers)
            if not any(name == "SESSDATA" for name, _, _ in new_cookies):
                return False
            self.session.merge_cookies(new_cookies)
            self.session.refresh_token = str(
                (refresh_payload.get("data") or {}).get("refresh_token") or old_refresh_token
            )
            self.session.save()

            new_csrf = self.session.cookie_value("bili_jct") or csrf
            try:
                self.request(
                    COOKIE_CONFIRM_API,
                    method="POST",
                    form={"csrf": new_csrf, "refresh_token": old_refresh_token},
                    authenticated=True,
                    timeout=10,
                )
            except Exception:
                pass
            self.session.last_refresh_check = time.time()
            self.session.save()
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------
    # 视频解析
    # ------------------------------------------------------------------
    def _parse_video_reference(self, raw: str) -> tuple[dict[str, Any], int]:
        text = str(raw or "").strip()
        if not text:
            raise BiliError("请输入 B 站视频链接或 BV 号")

        match = BV_RE.search(text)
        if match:
            return {"bvid": match.group(0)}, self._extract_page_number(text)

        # b23.tv 短链：只允许访问已知短链域名，解析重定向后的最后 URL
        candidates = []
        if text.lower().startswith(("http://", "https://")):
            candidates.append(text)
        elif re.match(r"^(?:www\.)?(?:b23\.tv|bili2233\.cn)/", text, re.IGNORECASE):
            candidates.append("https://" + text)
        short_error: BiliError | None = None
        for url in candidates:
            try:
                host = urllib.parse.urlparse(url).hostname or ""
            except ValueError:
                host = ""
            if host in SHORT_LINK_HOSTS or host.endswith(".b23.tv"):
                try:
                    result = self.request(url, authenticated=False, timeout=15)
                except BiliError as exc:
                    short_error = exc
                    continue
                final_url = result.final_url or ""
                match = BV_RE.search(final_url) or BV_RE.search(result.text()[:20000])
                if match:
                    return {"bvid": match.group(0)}, self._extract_page_number(final_url)

        match = AV_RE.search(text)
        if match:
            return {"aid": int(match.group(1))}, self._extract_page_number(text)

        if short_error is not None:
            raise BiliError(f"短链解析失败：{short_error}")
        raise BiliError("没有在输入中识别到 BV 号；请粘贴 B 站视频链接或直接输入 BV 号")

    @staticmethod
    def _extract_page_number(text: str) -> int:
        try:
            query = urllib.parse.urlparse(text).query
        except ValueError:
            return 1
        if not query:
            match = re.search(r"(?:[?&])p=(\d+)", text)
            if match:
                value = int(match.group(1))
                return value if value >= 1 else 1
            return 1
        params = urllib.parse.parse_qs(query)
        values = params.get("p") or []
        if values:
            try:
                value = int(values[0])
                return value if value >= 1 else 1
            except ValueError:
                return 1
        return 1

    def resolve_video(self, raw: str) -> dict[str, Any]:
        ref, requested_page = self._parse_video_reference(raw)
        params = ref if "bvid" in ref else {"aid": ref["aid"]}
        result = self.request(f"{VIEW_API}?{urllib.parse.urlencode(params)}", authenticated=True)
        payload = result.json()
        if result.status != 200 or not isinstance(payload, dict):
            raise BiliError(f"解析视频失败（HTTP {result.status}）")
        code = payload.get("code")
        if code != 0:
            message = payload.get("message") or "未知错误"
            if code == -404:
                message = "视频不存在或已被删除"
            raise BiliError(f"解析视频失败：{message}（code {code}）")
        data = payload.get("data") or {}
        raw_pages = data.get("pages") or []
        if not raw_pages:
            cid = data.get("cid")
            if not cid:
                raise BiliError("视频没有可用的分集信息")
            raw_pages = [{
                "page": 1,
                "cid": cid,
                "part": data.get("title") or "正片",
                "duration": data.get("duration") or 0,
            }]

        pages: list[dict[str, Any]] = []
        for index, page in enumerate(raw_pages, 1):
            try:
                page_no = int(page.get("page") or index)
            except (TypeError, ValueError):
                page_no = index
            try:
                cid = int(page.get("cid"))
            except (TypeError, ValueError):
                continue
            part = str(page.get("part") or "").strip() or f"第 {page_no} 集"
            try:
                duration = int(page.get("duration") or 0)
            except (TypeError, ValueError):
                duration = 0
            pages.append({
                "page": page_no,
                "cid": cid,
                "title": part,
                "duration": duration,
            })
        if not pages:
            raise BiliError("视频没有可用的分集信息")

        owner = data.get("owner") or {}
        try:
            aid = int(data.get("aid"))
        except (TypeError, ValueError):
            aid = 0
        if not aid:
            raise BiliError("视频信息缺少 aid，无法读取字幕")
        title = str(data.get("title") or "未命名视频")
        page_numbers = {p["page"] for p in pages}
        current_page = requested_page if requested_page in page_numbers else pages[0]["page"]
        return {
            "bvid": str(data.get("bvid") or ref.get("bvid") or ""),
            "aid": aid,
            "title": title,
            "cover": str(data.get("pic") or ""),
            "duration": int(data.get("duration") or 0),
            "owner": {
                "name": str(owner.get("name") or "未知 UP 主"),
                "mid": owner.get("mid"),
                "face": str(owner.get("face") or ""),
            },
            "pages": pages,
            "current_page": current_page,
            "requested_page": requested_page,
        }

    @staticmethod
    def _public_track(track: dict[str, Any]) -> dict[str, Any]:
        return {
            "lan": track.get("lan", ""),
            "lan_doc": track.get("lan_doc") or track.get("lan") or "",
            "source": track.get("source", ""),
            "verified_by": track.get("verified_by", ""),
        }

    @staticmethod
    def _public_video(video: dict[str, Any]) -> dict[str, Any]:
        return {
            "bvid": video.get("bvid", ""),
            "aid": video.get("aid"),
            "title": video.get("title", ""),
            "cover": video.get("cover", ""),
            "duration": video.get("duration", 0),
            "owner": video.get("owner") or {},
            "current_page": video.get("current_page", 1),
            "page_count": len(video.get("pages") or []),
        }

    def parse_video(self, raw: str) -> dict[str, Any]:
        """解析视频并预取每个分集的字幕轨道元数据，供批量选择。"""
        video = self.resolve_video(raw)
        pages = video["pages"]

        def enrich(page: dict[str, Any]) -> dict[str, Any]:
            try:
                tracks, source, note = self.discover_subtitle_tracks(
                    video["bvid"], video["aid"], page["cid"]
                )
            except Exception as exc:
                tracks, source, note = [], "none", f"检测字幕失败：{exc}"
            return {
                **page,
                "tracks": [self._public_track(track) for track in tracks],
                "track_source": source,
                "track_note": note,
            }

        workers = max(1, min(4, len(pages)))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            enriched_pages = list(executor.map(enrich, pages))
        public_video = self._public_video(video)
        public_video["pages"] = enriched_pages
        public_video["logged_in"] = self.session.has_login()
        return public_video

    # ------------------------------------------------------------------
    # 字幕发现（多策略 fallback）
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_track(raw: dict[str, Any], *, source: str, verified_by: str) -> dict[str, Any] | None:
        url = normalize_subtitle_url(raw.get("subtitle_url") or raw.get("url") or "")
        if not url:
            return None
        lan = str(raw.get("lan") or "").strip()
        if not lan:
            return None
        track_id = raw.get("id_str") or raw.get("id")
        return {
            "id": str(track_id) if track_id is not None else "",
            "lan": lan,
            "lan_doc": str(raw.get("lan_doc") or raw.get("lanDoc") or lan),
            "url": url,
            "source": source,
            "verified_by": verified_by,
            "ai_type": raw.get("ai_type"),
            "ai_status": raw.get("ai_status"),
        }

    @staticmethod
    def _dedupe_sort_tracks(tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[tuple[str, str]] = set()
        deduped: list[dict[str, Any]] = []
        for track in tracks:
            key = (track.get("lan", ""), track.get("url", ""))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(track)

        def score(track: dict[str, Any]) -> tuple[int, int]:
            verified = 1 if track.get("verified_by") == "verified" else 0
            return verified, language_score(track)

        # 稳定排序：先看归属校验，再看语言偏好，其余保持接口顺序
        return sorted(deduped, key=score, reverse=True)

    def _signed_wbi_tracks(self, aid: int, cid: int) -> list[dict[str, Any]]:
        last_error = ""
        for attempt in range(2):
            try:
                query, w_rid = self.wbi.sign({"aid": aid, "cid": cid})
                result = self.request(f"{PLAYER_WBI_API}?{query}&w_rid={w_rid}", authenticated=True)
                if result.status == 412 and attempt == 0:
                    self.wbi.invalidate()
                    continue
                if result.status != 200:
                    last_error = f"signed-wbi HTTP {result.status}"
                    break
                payload = result.json()
                if not isinstance(payload, dict):
                    break
                code = payload.get("code")
                if code in (-352, -403) and attempt == 0:
                    self.wbi.invalidate()
                    continue
                if code != 0:
                    last_error = f"signed-wbi code {code}: {payload.get('message') or ''}".strip()
                    break
                subtitles = (((payload.get("data") or {}).get("subtitle") or {}).get("subtitles")) or []
                tracks: list[dict[str, Any]] = []
                for raw in subtitles:
                    if isinstance(raw, dict):
                        track = self._normalize_track(raw, source="signed-wbi", verified_by="signed")
                        if track:
                            tracks.append(track)
                return self._dedupe_sort_tracks(tracks)
            except BiliError as exc:
                last_error = f"signed-wbi: {exc}"
                break
        if last_error:
            raise BiliError(last_error)
        return []

    def _dm_view_tracks(self, aid: int, cid: int) -> tuple[list[dict[str, Any]], str]:
        query = urllib.parse.urlencode({"aid": aid, "oid": cid, "type": 1})
        result = self.request(f"{DM_VIEW_API}?{query}", authenticated=True)
        if result.status != 200:
            raise BiliError(f"dm-view HTTP {result.status}")
        payload = result.json()
        if not isinstance(payload, dict):
            raise BiliError("dm-view 响应格式异常")
        code = payload.get("code")
        if code != 0:
            raise BiliError(f"dm-view code {code}: {payload.get('message') or ''}".strip())
        raw_list = (((payload.get("data") or {}).get("subtitle") or {}).get("subtitles")) or []
        if not isinstance(raw_list, list) or not raw_list:
            return [], "字幕列表为空"

        tracks: list[dict[str, Any]] = []
        verified = 0
        dropped = 0
        for raw in raw_list:
            if not isinstance(raw, dict):
                continue
            url = normalize_subtitle_url(raw.get("subtitle_url") or "")
            if not url:
                continue
            ownership = classify_subtitle_ownership(url, aid, cid)
            if ownership == "foreign":
                dropped += 1
                continue
            if ownership == "verified":
                verified += 1
            track = self._normalize_track(
                {**raw, "subtitle_url": url}, source="dm-view", verified_by=ownership
            )
            if track:
                tracks.append(track)

        tracks = self._dedupe_sort_tracks(tracks)
        notes = [f"{len(tracks)} 条轨道", f"{verified} 条已校验归属"]
        if dropped:
            notes.append(f"{dropped} 条归属不符已丢弃")
        return tracks, " · ".join(notes)

    def _web_view_tracks(self, aid: int, cid: int) -> tuple[list[dict[str, Any]], str]:
        query = urllib.parse.urlencode({
            "oid": cid,
            "pid": aid,
            "type": 1,
            "context_ext": json.dumps({"video_type": 1}, separators=(",", ":")),
            "cur_production_type": 0,
            "playlist_switch": 0,
        })
        result = self.request(f"{WEB_VIEW_API}?{query}", authenticated=True)
        if result.status != 200:
            raise BiliError(f"web-view HTTP {result.status}")
        raw_bytes = result.body
        if not raw_bytes:
            return [], "空响应"
        stripped = raw_bytes.lstrip()
        if stripped[:1] in (b"{", b"["):
            try:
                payload = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if isinstance(payload, dict) and payload.get("code") not in (None, 0):
                raise BiliError(f"web-view code {payload.get('code')}: {payload.get('message') or ''}".strip())
            raise BiliError("web-view 返回了无法识别的 JSON")
        empty, decoded = decode_web_view_tracks(raw_bytes)
        if empty:
            return [], "接口可达但无轨道"
        tracks: list[dict[str, Any]] = []
        for raw in decoded:
            track = self._normalize_track(raw, source="web-view", verified_by="query")
            if track:
                tracks.append(track)
        tracks = self._dedupe_sort_tracks(tracks)
        return tracks, f"{len(tracks)} 条轨道"

    def discover_subtitle_tracks(
        self, bvid: str, aid: int, cid: int
    ) -> tuple[list[dict[str, Any]], str, str]:
        """按 signed-wbi -> dm-view -> web-view 的顺序查找字幕轨道。"""
        notes: list[str] = []

        if self.session.has_login():
            try:
                tracks = self._signed_wbi_tracks(aid, cid)
                if tracks:
                    return tracks, "signed-wbi", f"{len(tracks)} 条轨道"
                notes.append("signed-wbi: 空列表")
            except Exception as exc:
                notes.append(str(exc))

        try:
            tracks, note = self._dm_view_tracks(aid, cid)
            if tracks:
                return tracks, "dm-view", note
            notes.append(f"dm-view: {note}")
        except Exception as exc:
            notes.append(f"dm-view: {exc}")

        if self.session.has_login():
            try:
                tracks, note = self._web_view_tracks(aid, cid)
                if tracks:
                    return tracks, "web-view", note
                notes.append(f"web-view: {note}")
            except Exception as exc:
                notes.append(f"web-view: {exc}")

        return [], "none", "未找到可用字幕（" + "；".join(notes) + "）"

    # ------------------------------------------------------------------
    # 字幕正文下载与 SRT 导出
    # ------------------------------------------------------------------
    def _fetch_subtitle_json(
        self, video: dict[str, Any], page: dict[str, Any], track: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """下载字幕正文；遇到 403/404 时重新发现轨道并重试一次。"""
        current_track = track
        last_error = ""
        for attempt in range(2):
            try:
                result = self.request(
                    current_track["url"],
                    authenticated=True,
                    headers={"Referer": f"https://www.bilibili.com/video/{video['bvid']}/"},
                    timeout=20,
                )
            except BiliError as exc:
                last_error = str(exc)
                result = None

            expired = False
            if result is None:
                expired = True
            elif result.status in (403, 404):
                expired = True
                last_error = f"字幕链接已失效（HTTP {result.status}）"
            elif result.status != 200:
                raise BiliError(f"下载字幕失败（HTTP {result.status}）")
            else:
                try:
                    payload = result.json()
                except BiliError:
                    if attempt == 0:
                        expired = True
                        last_error = "字幕正文格式异常，尝试重新获取链接"
                    else:
                        raise
                else:
                    if isinstance(payload, dict) and payload.get("code") not in (None, 0) and "body" not in payload:
                        if attempt == 0:
                            expired = True
                            last_error = f"字幕接口返回 code {payload.get('code')}"
                        else:
                            raise BiliError(f"字幕接口返回 code {payload.get('code')}")
                    else:
                        return payload, current_track

            if expired and attempt == 0:
                try:
                    fresh_tracks, _, _ = self.discover_subtitle_tracks(
                        video["bvid"], video["aid"], page["cid"]
                    )
                except Exception:
                    fresh_tracks = []
                candidates = [
                    t for t in fresh_tracks
                    if t.get("lan") == current_track.get("lan")
                ]
                if not candidates:
                    raise BiliError(f"{last_error}，重新获取后未找到同一语言字幕")
                same_source = [t for t in candidates if t.get("source") == current_track.get("source")]
                current_track = (same_source or candidates)[0]
                continue
            if expired:
                raise BiliError(last_error or "字幕下载失败")
        raise BiliError(last_error or "字幕下载失败")

    def _download_one_page(
        self,
        video: dict[str, Any],
        page: dict[str, Any],
        out_dir: Path,
        lang_mode: str,
    ) -> dict[str, Any]:
        page_no = page["page"]
        try:
            tracks, source, note = self.discover_subtitle_tracks(
                video["bvid"], video["aid"], page["cid"]
            )
        except Exception as exc:
            return {
                "status": "error",
                "message": f"获取字幕列表失败：{exc}",
                "files": [],
                "track_source": "none",
                "tracks_found": 0,
            }

        if not tracks:
            return {
                "status": "empty",
                "message": note,
                "files": [],
                "track_source": source,
                "tracks_found": 0,
            }

        selected = filter_tracks_by_mode(tracks, lang_mode)
        if not selected:
            label = LANG_MODE_LABELS.get(lang_mode, lang_mode)
            available = "、".join(track.get("lan_doc") or track.get("lan") or "" for track in tracks)
            return {
                "status": "empty",
                "message": f"有字幕但不符合“{label}”筛选（可用：{available}）",
                "files": [],
                "track_source": source,
                "tracks_found": len(tracks),
            }

        files: list[dict[str, Any]] = []
        errors: list[str] = []
        used_names: set[str] = set()
        for track in selected:
            lan = str(track.get("lan") or "subtitle")
            try:
                payload, actual_track = self._fetch_subtitle_json(video, page, track)
                cues = json_subtitle_to_cues(payload)
                if not cues:
                    errors.append(f"{lan}: 字幕正文为空")
                    continue
                srt = cues_to_srt(cues)
                safe_part = sanitize_filename(page.get("title", ""), fallback=f"P{page_no:02d}", max_length=60)
                safe_lan = sanitize_filename(lan, fallback="subtitle", max_length=24)
                base_name = f"P{page_no:02d}_{safe_part}_{safe_lan}"
                name = base_name + ".srt"
                suffix = 2
                while name in used_names:
                    name = f"{base_name}_{suffix}.srt"
                    suffix += 1
                used_names.add(name)
                target = out_dir / name
                target.write_text(srt, encoding="utf-8")
                files.append({
                    "name": name,
                    "lan": lan,
                    "lan_doc": actual_track.get("lan_doc") or lan,
                    "source": actual_track.get("source", source),
                    "cues": len(cues),
                    "size": target.stat().st_size,
                })
            except Exception as exc:
                errors.append(f"{lan}: {exc}")

        if files:
            message = f"已保存 {len(files)} 个字幕"
            if errors:
                message += f"；{len(errors)} 条失败：{'；'.join(errors)}"
            return {
                "status": "done",
                "message": message,
                "files": files,
                "track_source": source,
                "tracks_found": len(tracks),
            }
        return {
            "status": "error",
            "message": "；".join(errors) or "未能保存字幕",
            "files": [],
            "track_source": source,
            "tracks_found": len(tracks),
        }

    def iter_download(
        self, video_input: str, page_numbers: list[int], lang_mode: str
    ) -> Iterator[dict[str, Any]]:
        """批量下载生成器，逐步产出进度事件，供后台任务转换为前端状态。"""
        if lang_mode not in ("zh", "zh_en", "all"):
            raise BiliError(f"不支持的字幕语言选项：{lang_mode}")
        video = self.resolve_video(video_input)
        pages_by_no = {p["page"]: p for p in video["pages"]}
        wanted: list[int] = []
        seen: set[int] = set()
        for no in page_numbers:
            try:
                value = int(no)
            except (TypeError, ValueError):
                continue
            if value in pages_by_no and value not in seen:
                seen.add(value)
                wanted.append(value)
        wanted.sort()
        if not wanted:
            raise BiliError("没有选择有效的分集")

        selected_pages = [pages_by_no[no] for no in wanted]
        folder_name = sanitize_filename(f"{video['title']}_{video['bvid']}", fallback=video["bvid"], max_length=90)
        out_dir = self.download_dir / folder_name
        out_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir.mkdir(parents=True, exist_ok=True)

        yield {
            "type": "video",
            "video": self._public_video(video),
            "output_dir": str(out_dir),
            "pages": [
                {"page": p["page"], "title": p["title"], "duration": p["duration"]}
                for p in selected_pages
            ],
            "total": len(selected_pages),
            "lang_mode": lang_mode,
        }

        done = success = empty = failed = 0
        for index, page in enumerate(selected_pages, 1):
            yield {
                "type": "page_start",
                "page": page["page"],
                "title": page["title"],
                "index": index,
                "total": len(selected_pages),
            }
            result = self._download_one_page(video, page, out_dir, lang_mode)
            done += 1
            if result["status"] == "done":
                success += 1
            elif result["status"] == "empty":
                empty += 1
            else:
                failed += 1
            yield {"type": "page_done", "page": page["page"], "title": page["title"], **result}
            if self.download_delay and index < len(selected_pages):
                time.sleep(self.download_delay)

        yield {
            "type": "done",
            "total": len(selected_pages),
            "done": done,
            "success": success,
            "empty": empty,
            "failed": failed,
            "output_dir": str(out_dir),
        }


# ----------------------------------------------------------------------
# 最小 Protobuf 解码器（/x/v2/subtitle/web/view）
# ----------------------------------------------------------------------
MAX_PROTO_FIELD = 0x1FFFFFFF


def _read_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    pos = offset
    for index in range(10):
        if pos >= len(data):
            raise ValueError(f"unterminated varint at {offset}")
        byte = data[pos]
        pos += 1
        if index == 9 and byte > 0x01:
            raise ValueError(f"invalid tenth byte at {offset}")
        value |= (byte & 0x7F) << (index * 7)
        if (byte & 0x80) == 0:
            return value, pos
    raise ValueError("unterminated varint")


def _decode_proto_message(data: bytes) -> list[tuple[int, int, Any]]:
    fields: list[tuple[int, int, Any]] = []
    offset = 0
    while offset < len(data):
        key, offset = _read_varint(data, offset)
        field_no = key >> 3
        wire_type = key & 0x7
        if field_no < 1 or field_no > MAX_PROTO_FIELD:
            raise ValueError(f"invalid field number {field_no}")
        if wire_type == 0:
            value, offset = _read_varint(data, offset)
            fields.append((field_no, wire_type, value))
        elif wire_type == 1:
            end = offset + 8
            if end > len(data):
                raise ValueError("truncated 64-bit field")
            fields.append((field_no, wire_type, data[offset:end]))
            offset = end
        elif wire_type == 2:
            length, offset = _read_varint(data, offset)
            if length > len(data) - offset:
                raise ValueError("truncated length-delimited field")
            end = offset + length
            fields.append((field_no, wire_type, data[offset:end]))
            offset = end
        elif wire_type == 5:
            end = offset + 4
            if end > len(data):
                raise ValueError("truncated 32-bit field")
            fields.append((field_no, wire_type, data[offset:end]))
            offset = end
        else:
            raise ValueError(f"unsupported wire type {wire_type}")
    return fields


def _proto_string(fields: list[tuple[int, int, Any]], number: int) -> str:
    for field_no, wire_type, value in fields:
        if field_no == number and wire_type == 2:
            return value.decode("utf-8", errors="replace")
    return ""


def _proto_varint(fields: list[tuple[int, int, Any]], number: int) -> int:
    for field_no, wire_type, value in fields:
        if field_no == number and wire_type == 0:
            return int(value)
    return 0


def decode_web_view_tracks(buffer: bytes) -> tuple[bool, list[dict[str, Any]]]:
    """解码 /x/v2/subtitle/web/view 的 protobuf 字幕轨道列表。"""
    if not buffer:
        return True, []
    top_fields = _decode_proto_message(buffer)
    data_bytes = None
    for field_no, wire_type, value in top_fields:
        if field_no == 1 and wire_type == 2:
            data_bytes = value
            break
    if data_bytes is None:
        return True, []
    data_fields = _decode_proto_message(data_bytes)
    tracks: list[dict[str, Any]] = []
    for field_no, wire_type, value in data_fields:
        if field_no != 3 or wire_type != 2:
            continue
        try:
            inner = _decode_proto_message(value)
        except Exception:
            continue
        lan = _proto_string(inner, 3)
        url = _proto_string(inner, 5)
        if not lan or not url:
            continue
        raw_id = _proto_varint(inner, 1)
        id_str = _proto_string(inner, 2)
        tracks.append({
            "id": raw_id,
            "id_str": id_str or (str(raw_id) if raw_id else ""),
            "lan": lan,
            "lan_doc": _proto_string(inner, 4),
            "subtitle_url": url,
            "label": _proto_string(inner, 8),
        })
    return len(tracks) == 0, tracks
