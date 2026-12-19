# -*- coding: utf-8 -*-
"""单元测试：不访问网络，覆盖核心纯逻辑与协议实现。"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from email.message import Message
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bili  # noqa: E402


# ----------------------------------------------------------------------
# 测试用 Protobuf 编码助手
# ----------------------------------------------------------------------
def encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def pb_varint(no: int, value: int) -> bytes:
    return encode_varint((no << 3) | 0) + encode_varint(value)


def pb_bytes(no: int, data: bytes) -> bytes:
    return encode_varint((no << 3) | 2) + encode_varint(len(data)) + data


def pb_string(no: int, text: str) -> bytes:
    return pb_bytes(no, text.encode("utf-8"))


def make_track_message(track_id: int, lan: str, lan_doc: str, url: str, label: str = "") -> bytes:
    parts = [
        pb_varint(1, track_id),
        pb_string(3, lan),
        pb_string(4, lan_doc),
        pb_string(5, url),
    ]
    if label:
        parts.append(pb_string(8, label))
    return b"".join(parts)


def make_web_view_message(tracks: list[bytes]) -> bytes:
    data = b"".join(pb_bytes(3, track) for track in tracks)
    return pb_bytes(1, data)


class WbiTests(unittest.TestCase):
    def test_mixin_key_documented_vector(self):
        img_key = "7cd084941338484aae1ad9425b84077c"
        sub_key = "4932caff0ff746eab6f01bf08b70ac45"
        self.assertEqual(bili.get_mixin_key(img_key, sub_key), "ea1db124af3c7062474693fa704f4ff8")

    def test_sign_documented_vector(self):
        query, w_rid, wts = bili.sign_wbi_params(
            {"foo": "114", "bar": "514", "zab": "1919810"},
            "ea1db124af3c7062474693fa704f4ff8",
            wts=1702204169,
        )
        self.assertEqual(query, "bar=514&foo=114&wts=1702204169&zab=1919810")
        self.assertEqual(wts, 1702204169)
        self.assertEqual(w_rid, "8f6f2b5b3d485fe1886cec6a0be8c5d4")

    def test_sign_encoding_and_punctuation(self):
        query, _, _ = bili.sign_wbi_params(
            {"foo": "one one four", "bar": "五一四", "punct": "a!b'c(d)e*f"},
            "ea1db124af3c7062474693fa704f4ff8",
            wts=1702204169,
        )
        self.assertIn("bar=%E4%BA%94%E4%B8%80%E5%9B%9B", query)
        self.assertIn("foo=one%20one%20four", query)
        self.assertIn("punct=abcdef", query)
        self.assertTrue(query.startswith("bar="))
        self.assertTrue(query.endswith("&wts=1702204169"))

    def test_key_from_url(self):
        self.assertEqual(
            bili._key_from_url("https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png"),
            "7cd084941338484aae1ad9425b84077c",
        )


class OwnershipTests(unittest.TestCase):
    AID = "116939846387549"
    CID = "40065631429"
    HASH = "4b6f803738d47df1bdaec174195d9492"
    AI_URL = f"https://aisubtitle.hdslb.com/bfs/ai_subtitle/prod/{AID}{CID}{HASH}?auth_key=K"
    HASHED_URL = "https://aisubtitle.hdslb.com/bfs/ai_subtitle/prod/956c3d6a69d54a6e187cf6d6730c4f37"
    FOREIGN_URL = f"https://aisubtitle.hdslb.com/bfs/ai_subtitle/prod/{AID}400999111114{HASH}?auth_key=K"

    def test_classification(self):
        self.assertEqual(bili.classify_subtitle_ownership(self.AI_URL, self.AID, self.CID), "verified")
        self.assertEqual(bili.classify_subtitle_ownership(self.FOREIGN_URL, self.AID, self.CID), "foreign")
        self.assertEqual(bili.classify_subtitle_ownership(self.HASHED_URL, self.AID, self.CID), "query")
        self.assertEqual(bili.classify_subtitle_ownership("", self.AID, self.CID), "query")

    def test_exact_id_matching_not_decimal_prefix(self):
        own = lambda body: bili.classify_subtitle_ownership(  # noqa: E731
            f"https://aisubtitle.hdslb.com/bfs/ai_subtitle/prod/{body}?auth_key=K",
            self.AID,
            self.CID,
        )
        self.assertEqual(own(f"{self.AID}{self.CID}0{self.HASH}"), "foreign")
        self.assertEqual(own(f"{self.AID}4006563142{'9' + self.HASH[1:]}"), "foreign")
        self.assertEqual(own(f"11762398764181826037066889{self.HASH}"), "foreign")
        self.assertEqual(own(f"{self.AID}{self.CID}{'ab' * 20}"), "verified")

    def test_non_prod_urls(self):
        own = lambda url: bili.classify_subtitle_ownership(url, self.AID, self.CID)  # noqa: E731
        self.assertEqual(own(f"https://subtitle.bilibili.com/bfs/subtitle/{self.CID}.json"), "query")
        self.assertEqual(
            own(f"https://subtitle.bilibili.com/bfs/subtitle/x.json?aid={self.AID}&cid={self.CID}"),
            "verified",
        )
        self.assertEqual(own(f"https://subtitle.bilibili.com/bfs/subtitle/{self.AID}9x.json"), "query")

    def test_production_marker_must_be_in_path(self):
        body = f"{self.AID}{self.CID}{self.HASH}"
        own = lambda url: bili.classify_subtitle_ownership(url, self.AID, self.CID)  # noqa: E731
        self.assertEqual(
            own(f"https://subtitle.bilibili.com/bfs/subtitle/file.json?next=/bfs/ai_subtitle/prod/{body}"),
            "query",
        )
        self.assertEqual(
            own(f"https://subtitle.bilibili.com/bfs/subtitle/file.json#/bfs/ai_subtitle/prod/{body}"),
            "query",
        )
        self.assertEqual(
            own(f"https://aisubtitle.hdslb.com/bfs/ai_subtitle/prod/?aid={self.AID}&cid={self.CID}"),
            "query",
        )
        self.assertEqual(
            own(f"https://aisubtitle.hdslb.com/bfs/ai_subtitle/prod/{body}/extra"),
            "query",
        )
        self.assertEqual(
            own(f"https://aisubtitle.hdslb.com/bfs/ai_subtitle/prod/{self.AID}400999111114{self.HASH}/extra"),
            "foreign",
        )
        self.assertEqual(
            own(f"https://aisubtitle.hdslb.com/v1/bfs/ai_subtitle/prod/{body}"),
            "query",
        )

    def test_normalize_subtitle_url(self):
        self.assertEqual(bili.normalize_subtitle_url("//aisubtitle.hdslb.com/a"), "https://aisubtitle.hdslb.com/a")
        self.assertEqual(bili.normalize_subtitle_url("http://aisubtitle.hdslb.com/a"), "https://aisubtitle.hdslb.com/a")
        self.assertEqual(bili.normalize_subtitle_url("https://aisubtitle.hdslb.com/a"), "https://aisubtitle.hdslb.com/a")


class ProtobufTests(unittest.TestCase):
    def test_decode_two_tracks(self):
        t1 = make_track_message(10, "ai-zh", "中文（AI）", "//aisubtitle.hdslb.com/x/one?auth_key=abc", "中文")
        t2 = make_track_message(11, "zh-Hans", "中文（简体）", "//subtitle.bilibili.com/x/two?auth_key=def")
        empty, tracks = bili.decode_web_view_tracks(make_web_view_message([t1, t2]))
        self.assertFalse(empty)
        self.assertEqual(len(tracks), 2)
        self.assertEqual(tracks[0]["lan"], "ai-zh")
        self.assertEqual(tracks[0]["lan_doc"], "中文（AI）")
        self.assertEqual(tracks[0]["id"], 10)
        self.assertEqual(tracks[0]["id_str"], "10")
        self.assertEqual(tracks[0]["label"], "中文")
        self.assertEqual(tracks[0]["subtitle_url"], "//aisubtitle.hdslb.com/x/one?auth_key=abc")
        self.assertEqual(tracks[1]["lan"], "zh-Hans")

    def test_multi_byte_varint(self):
        track = make_track_message(2065388298645511, "ai-zh", "中文（AI）", "https://x/y")
        _, tracks = bili.decode_web_view_tracks(make_web_view_message([track]))
        self.assertEqual(tracks[0]["id"], 2065388298645511)

    def test_large_uint64_varint_becomes_decimal_string(self):
        track = b"".join([
            pb_varint(1, 18446744073709551615),
            pb_string(3, "ai-zh"),
            pb_string(5, "https://x/y"),
        ])
        _, tracks = bili.decode_web_view_tracks(make_web_view_message([track]))
        self.assertEqual(tracks[0]["id"], 18446744073709551615)
        self.assertEqual(tracks[0]["id_str"], "18446744073709551615")

    def test_invalid_varint_tenth_byte(self):
        invalid = bytes([0x08] + [0x80] * 9 + [0x02])
        with self.assertRaises(ValueError):
            bili._decode_proto_message(invalid)

    def test_field_number_limit(self):
        too_large = bytes([0x80, 0x80, 0x80, 0x80, 0x10])
        with self.assertRaises(ValueError):
            bili._decode_proto_message(too_large)

    def test_unknown_fields_and_fixed_types_skipped(self):
        def fixed(no: int, size: int) -> bytes:
            wt = 1 if size == 8 else 5
            return encode_varint((no << 3) | wt) + b"\x00" * size

        track = b"".join([
            fixed(4, 8),
            pb_varint(1, 7),
            pb_string(3, "ai-zh"),
            fixed(6, 4),
            pb_string(5, "https://x/y"),
            pb_bytes(9, b"\xde\xad"),
        ])
        data = pb_bytes(3, track) + pb_varint(2, 1)
        message = pb_bytes(1, data)
        _, tracks = bili.decode_web_view_tracks(message)
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["lan"], "ai-zh")
        self.assertEqual(tracks[0]["subtitle_url"], "https://x/y")

    def test_tracks_without_lan_or_url_are_dropped(self):
        no_lan = pb_varint(1, 1) + pb_string(5, "https://x/y")
        no_url = pb_varint(1, 2) + pb_string(3, "ai-zh")
        good = make_track_message(3, "en", "English", "https://x/z")
        empty, tracks = bili.decode_web_view_tracks(make_web_view_message([no_lan, good, no_url]))
        self.assertFalse(empty)
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["lan"], "en")

    def test_corrupt_track_is_skipped(self):
        good = make_track_message(2, "en", "English", "https://x/z")
        truncated = make_track_message(1, "ai-zh", "x", "https://x/y")[:8]
        _, tracks = bili.decode_web_view_tracks(make_web_view_message([truncated, good]))
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["lan"], "en")

    def test_empty_payloads(self):
        self.assertEqual(bili.decode_web_view_tracks(b""), (True, []))
        self.assertEqual(bili.decode_web_view_tracks(b"\x0a\x00"), (True, []))

    def test_truncated_message_raises(self):
        full = make_web_view_message([make_track_message(1, "ai-zh", "x", "https://x/y")])
        with self.assertRaises(ValueError):
            bili.decode_web_view_tracks(full[:-3])

    def test_group_wire_type_rejected(self):
        with self.assertRaises(ValueError):
            bili._decode_proto_message(b"\x0b")


class SubtitleFormatTests(unittest.TestCase):
    def test_srt_clock(self):
        self.assertEqual(bili.format_srt_time(1.2), "00:00:01,200")
        self.assertEqual(bili.format_srt_time(3661.5), "01:01:01,500")
        self.assertEqual(bili.format_srt_time(59.9996), "00:01:00,000")
        self.assertEqual(bili.format_srt_time(3599.9996), "01:00:00,000")

    def test_srt_output_shape(self):
        self.assertEqual(
            bili.cues_to_srt([(1.2, 3.4, "hi")]),
            "1\n00:00:01,200 --> 00:00:03,400\nhi\n",
        )
        self.assertEqual(
            bili.cues_to_srt([(1.2, 3.4, "hi"), (59.9996, 3599.9996, "edge")]),
            "1\n00:00:01,200 --> 00:00:03,400\nhi\n\n"
            "2\n00:01:00,000 --> 01:00:00,000\nedge\n",
        )

    def test_json_body_sort_dedupe_and_skip_blank(self):
        data = {
            "body": [
                {"from": 3.0, "to": 4.0, "content": " b "},
                {"from": 1.0, "to": 2.0, "content": "a"},
                {"from": 1.0, "to": 2.0, "content": "a"},
                {"from": 2.0, "to": 3.0, "content": "   "},
                {"from": "x", "to": 1.0, "content": "bad"},
            ]
        }
        cues = bili.json_subtitle_to_cues(data)
        self.assertEqual(cues, [(1.0, 2.0, "a"), (3.0, 4.0, "b")])
        self.assertEqual(bili.cues_to_srt(cues), "1\n00:00:01,000 --> 00:00:02,000\na\n\n2\n00:00:03,000 --> 00:00:04,000\nb\n")

    def test_reverse_times_are_normalized(self):
        cues = bili.json_subtitle_to_cues({"body": [{"from": 5, "to": 3, "content": "x"}]})
        self.assertEqual(cues, [(3.0, 5.0, "x")])


class GeneralHelpersTests(unittest.TestCase):
    def test_safe_filename(self):
        self.assertEqual(bili.sanitize_filename('a/b\\c:d*e?f"g<h>i|j'), "a_b_c_d_e_f_g_h_i_j")
        self.assertEqual(bili.sanitize_filename(""), "untitled")
        self.assertEqual(bili.sanitize_filename("CON"), "_CON")
        self.assertEqual(bili.sanitize_filename("  名称.  "), "名称")

    def test_language_base_and_filter(self):
        tracks = [
            {"lan": "ai-zh", "lan_doc": "中文（自动生成）"},
            {"lan": "zh-Hans", "lan_doc": "中文（简体）"},
            {"lan": "ai-en", "lan_doc": "英语（自动翻译）"},
            {"lan": "ja", "lan_doc": "日语"},
        ]
        self.assertEqual([t["lan"] for t in bili.filter_tracks_by_mode(tracks, "zh")], ["ai-zh", "zh-Hans"])
        self.assertEqual([t["lan"] for t in bili.filter_tracks_by_mode(tracks, "zh_en")], ["ai-zh", "zh-Hans", "ai-en"])
        self.assertEqual(len(bili.filter_tracks_by_mode(tracks, "all")), 4)
        with self.assertRaises(bili.BiliError):
            bili.filter_tracks_by_mode(tracks, "bad")

    def test_video_reference_parsing(self):
        client = bili.BiliClient(data_dir=tempfile.mkdtemp(), download_dir=tempfile.mkdtemp(), download_delay=0)
        try:
            ref, page = client._parse_video_reference("https://www.bilibili.com/video/BV1CBfiYfEnN/?p=2")
            self.assertEqual(ref, {"bvid": "BV1CBfiYfEnN"})
            self.assertEqual(page, 2)

            ref, page = client._parse_video_reference("BV1CBfiYfEnN")
            self.assertEqual(ref, {"bvid": "BV1CBfiYfEnN"})
            self.assertEqual(page, 1)

            ref, page = client._parse_video_reference("https://www.bilibili.com/video/av170001?p=3")
            self.assertEqual(ref, {"aid": 170001})
            self.assertEqual(page, 3)

            with self.assertRaises(bili.BiliError):
                client._parse_video_reference("")
        finally:
            shutil.rmtree(client.data_dir, ignore_errors=True)
            shutil.rmtree(client.download_dir, ignore_errors=True)


class SessionTests(unittest.TestCase):
    def test_set_cookie_parsing(self):
        headers = Message()
        headers.add_header("Set-Cookie", "SESSDATA=abc%2C123; Path=/; Domain=.bilibili.com; Expires=Wed, 15 Nov 2029 07:34:10 GMT; HttpOnly; Secure")
        headers.add_header("Set-Cookie", "bili_jct=token; Path=/; Max-Age=3600")
        parsed = bili.parse_set_cookie_headers(headers)
        mapping = {name: (value, expires) for name, value, expires in parsed}
        self.assertEqual(mapping["SESSDATA"][0], "abc%2C123")
        self.assertIsNotNone(mapping["SESSDATA"][1])
        self.assertEqual(mapping["bili_jct"][0], "token")
        self.assertIsNotNone(mapping["bili_jct"][1])

    def test_session_persist_expiry_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.json"
            store = bili.SessionStore(path)
            store.merge_cookies([
                ("SESSDATA", "session-value", None),
                ("bili_jct", "csrf-value", None),
                ("expired", "old", 1.0),
            ])
            store.refresh_token = "refresh-123"
            store.user = {"mid": 1, "uname": "tester"}
            store.save()
            self.assertTrue(path.exists())

            loaded = bili.SessionStore(path)
            self.assertTrue(loaded.has_login())
            self.assertEqual(loaded.cookie_header(), "SESSDATA=session-value; bili_jct=csrf-value")
            self.assertEqual(loaded.refresh_token, "refresh-123")
            self.assertEqual(loaded.user, {"mid": 1, "uname": "tester"})

            loaded.clear()
            self.assertFalse(path.exists())
            self.assertFalse(loaded.has_login())
            self.assertEqual(loaded.cookie_header(), "")

    def test_corrupt_session_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.json"
            path.write_text("{not json", encoding="utf-8")
            store = bili.SessionStore(path)
            self.assertFalse(store.has_login())
            self.assertEqual(store.cookies, {})


class OaepTests(unittest.TestCase):
    def test_correspond_path_shape(self):
        n, e = bili._cookie_refresh_public_numbers()
        self.assertEqual((n.bit_length() + 7) // 8, 128)
        self.assertEqual(e, 65537)
        first = bili.rsa_oaep_sha256_hex(n, e, b"refresh_1700000000000")
        second = bili.rsa_oaep_sha256_hex(n, e, b"refresh_1700000000000")
        self.assertEqual(len(first), 256)
        self.assertEqual(len(second), 256)
        self.assertNotEqual(first, second)

    @unittest.skipUnless(shutil.which("node"), "Node.js not available")
    def test_oaep_roundtrip_with_node_private_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            public_jwk_path = tmp_path / "public.json"
            private_pem_path = tmp_path / "private.pem"
            script = r"""
const fs = require('fs');
const crypto = require('crypto');
const { publicKey, privateKey } = crypto.generateKeyPairSync('rsa', { modulusLength: 1024 });
const jwk = publicKey.export({ format: 'jwk' });
const n = Buffer.from(jwk.n, 'base64url');
fs.writeFileSync(process.argv[1], JSON.stringify({ n: n.toString('base64url'), e: parseInt(Buffer.from(jwk.e, 'base64url').toString('hex'), 16) }));
fs.writeFileSync(process.argv[2], privateKey.export({ type: 'pkcs8', format: 'pem' }));
"""
            subprocess.run(["node", "-e", script, str(public_jwk_path), str(private_pem_path)], check=True)
            jwk = json.loads(public_jwk_path.read_text(encoding="utf-8"))
            n = int.from_bytes(base64.urlsafe_b64decode(jwk["n"] + "=" * (-len(jwk["n"]) % 4)), "big")
            message = b"refresh_1700000000000"
            cipher_hex = bili.rsa_oaep_sha256_hex(n, jwk["e"], message)

            decrypt_script = r"""
const fs = require('fs');
const crypto = require('crypto');
const privateKey = fs.readFileSync(process.argv[1], 'utf8');
const cipherHex = process.argv[2];
const out = crypto.privateDecrypt(
  { key: privateKey, padding: crypto.constants.RSA_PKCS1_OAEP_PADDING, oaepHash: 'sha256' },
  Buffer.from(cipherHex, 'hex')
);
process.stdout.write(out.toString('utf8'));
"""
            result = subprocess.run(
                ["node", "-e", decrypt_script, str(private_pem_path), cipher_hex],
                check=True,
                capture_output=True,
            )
            self.assertEqual(result.stdout, message)


class LoginFlowTests(unittest.TestCase):
    def _headers(self, *cookies: str) -> Message:
        headers = Message()
        for cookie in cookies:
            headers.add_header("Set-Cookie", cookie)
        return headers

    def _make_client(self, tmp: str, nav_payload: dict) -> "FakeBiliClient":
        client = FakeBiliClient(tmp, nav_payload)
        return client

    def test_qr_poll_success_persists_session_and_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._make_client(tmp, {
                "code": 0,
                "data": {
                    "isLogin": True,
                    "mid": 12345,
                    "uname": "测试用户",
                    "face": "https://example.com/face.jpg",
                    "level_info": {"current_level": 6},
                    "vipStatus": 1,
                },
            })
            result = client.qr_poll("qr-key")
            self.assertEqual(result["status"], "success")
            self.assertEqual(result["user"]["uname"], "测试用户")
            self.assertEqual(result["user"]["mid"], 12345)
            self.assertTrue(result["verified"])

            self.assertEqual(client.session.cookie_value("SESSDATA"), "sess-value")
            self.assertEqual(client.session.cookie_value("bili_jct"), "csrf-value")
            self.assertEqual(client.session.cookie_value("DedeUserID"), "12345")
            self.assertEqual(client.session.cookie_value("buvid3"), "B3-VALUE")
            self.assertEqual(client.session.cookie_value("buvid4"), "B4-VALUE")
            self.assertEqual(client.session.refresh_token, "refresh-token-value")

            path = Path(tmp) / "data" / "session.json"
            self.assertTrue(path.exists())
            reloaded = bili.SessionStore(path)
            self.assertTrue(reloaded.has_login())
            self.assertEqual(reloaded.cookie_value("SESSDATA"), "sess-value")
            self.assertEqual(reloaded.refresh_token, "refresh-token-value")
            self.assertEqual(reloaded.user["uname"], "测试用户")

            state = client.get_login_state(force=True)
            self.assertTrue(state["logged_in"])
            self.assertEqual(state["user"]["uname"], "测试用户")

    def test_qr_poll_without_sessdata_returns_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._make_client(tmp, {"code": 0, "data": {"isLogin": True}})
            client.poll_headers = self._headers("bili_jct=only-csrf; Path=/")
            result = client.qr_poll("qr-key")
            self.assertEqual(result["status"], "error")
            self.assertFalse((Path(tmp) / "data" / "session.json").exists())

    def test_expired_nav_clears_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._make_client(tmp, {
                "code": 0,
                "data": {
                    "isLogin": True,
                    "mid": 12345,
                    "uname": "测试用户",
                    "face": "",
                },
            })
            client.qr_poll("qr-key")
            self.assertTrue(client.session.has_login())

            client.nav_payload = {"code": -101, "message": "账号未登录", "data": {"isLogin": False}}
            state = client.get_login_state(force=True)
            self.assertFalse(state["logged_in"])
            self.assertTrue(state.get("expired"))
            self.assertFalse((Path(tmp) / "data" / "session.json").exists())

    def test_logout_calls_remote_and_clears_local_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._make_client(tmp, {
                "code": 0,
                "data": {"isLogin": True, "mid": 12345, "uname": "测试用户", "face": ""},
            })
            client.qr_poll("qr-key")
            client.logout_called = []
            result = client.logout()
            self.assertTrue(result["ok"])
            self.assertTrue(result["remote"])
            self.assertTrue(client.logout_called)
            self.assertFalse(client.session.has_login())
            self.assertFalse((Path(tmp) / "data" / "session.json").exists())

    def test_cookie_refresh_rotates_cookies_and_confirm_uses_new_csrf(self):
        with tempfile.TemporaryDirectory() as tmp:
            nav = {
                "code": 0,
                "data": {"isLogin": True, "mid": 12345, "uname": "测试用户", "face": ""},
            }
            client = RefreshFakeClient(tmp, nav)
            client.session.merge_cookies([
                ("SESSDATA", "old-sess", time.time() + 86400 * 30),
                ("bili_jct", "old-csrf", None),
                ("DedeUserID", "12345", None),
            ])
            client.session.refresh_token = "old-refresh-token"
            client.session.last_refresh_check = 0
            client.session.save()

            state = client.get_login_state(force=True)
            self.assertTrue(state["logged_in"])
            self.assertEqual(client.session.cookie_value("SESSDATA"), "new-sess")
            self.assertEqual(client.session.cookie_value("bili_jct"), "new-csrf")
            self.assertEqual(client.session.refresh_token, "new-refresh-token")
            self.assertGreater(client.session.last_refresh_check, 0)

            urls = [call["url"] for call in client.refresh_calls]
            self.assertTrue(urls[0].startswith(bili.COOKIE_INFO_API))
            self.assertIn("/correspond/1/", urls[1])
            self.assertEqual(urls[2], bili.COOKIE_REFRESH_API)
            self.assertEqual(urls[3], bili.COOKIE_CONFIRM_API)

            refresh_form = client.refresh_calls[2]["form"]
            self.assertEqual(refresh_form["csrf"], "old-csrf")
            self.assertEqual(refresh_form["refresh_csrf"], "refresh-csrf-from-html")
            self.assertEqual(refresh_form["refresh_token"], "old-refresh-token")
            self.assertEqual(refresh_form["source"], "main_web")

            confirm_form = client.refresh_calls[3]["form"]
            self.assertEqual(confirm_form["csrf"], "new-csrf")
            self.assertEqual(confirm_form["refresh_token"], "old-refresh-token")


class FakeBiliClient(bili.BiliClient):
    def __init__(self, tmp: str, nav_payload: dict):
        super().__init__(data_dir=Path(tmp) / "data", download_dir=Path(tmp) / "downloads", download_delay=0)
        self.nav_payload = nav_payload
        self.poll_headers = Message()
        self.poll_headers.add_header(
            "Set-Cookie",
            "SESSDATA=sess-value; Path=/; Domain=.bilibili.com; Expires=Wed, 15 Nov 2030 07:34:10 GMT; HttpOnly; Secure",
        )
        self.poll_headers.add_header("Set-Cookie", "bili_jct=csrf-value; Path=/; Domain=.bilibili.com")
        self.poll_headers.add_header("Set-Cookie", "DedeUserID=12345; Path=/; Domain=.bilibili.com")
        self.logout_called = []

    def request(self, url, **kwargs):
        if url.startswith(bili.QR_POLL_API):
            payload = {
                "code": 0,
                "message": "0",
                "data": {"code": 0, "message": "", "refresh_token": "refresh-token-value", "url": ""},
            }
            return bili.HttpResult(200, self.poll_headers, json.dumps(payload).encode("utf-8"), url)
        if url.startswith(bili.FINGERPRINT_API):
            payload = {"code": 0, "data": {"b_3": "B3-VALUE", "b_4": "B4-VALUE"}}
            return bili.HttpResult(200, Message(), json.dumps(payload).encode("utf-8"), url)
        if url.startswith(bili.NAV_API):
            return bili.HttpResult(200, Message(), json.dumps(self.nav_payload).encode("utf-8"), url)
        if url.startswith(bili.LOGOUT_API):
            self.logout_called.append({"url": url, "form": kwargs.get("form"), "auth": kwargs.get("authenticated")})
            payload = {"code": 0, "status": True, "ts": 1, "data": {"redirectUrl": "https://www.bilibili.com/"}}
            return bili.HttpResult(200, Message(), json.dumps(payload).encode("utf-8"), url)
        raise AssertionError(f"unexpected request: {url}")


class RefreshFakeClient(FakeBiliClient):
    def __init__(self, tmp: str, nav_payload: dict):
        super().__init__(tmp, nav_payload)
        self.refresh_calls = []

    def request(self, url, **kwargs):
        if url.startswith(bili.COOKIE_INFO_API):
            self.refresh_calls.append({"url": url, "form": kwargs.get("form")})
            payload = {"code": 0, "data": {"refresh": True, "timestamp": 1700000000000}}
            return bili.HttpResult(200, Message(), json.dumps(payload).encode("utf-8"), url)
        if "/correspond/1/" in url:
            self.refresh_calls.append({"url": url, "form": kwargs.get("form")})
            html = '<html><body><div id="1-name">refresh-csrf-from-html</div></body></html>'
            return bili.HttpResult(200, Message(), html.encode("utf-8"), url)
        if url.startswith(bili.COOKIE_REFRESH_API):
            self.refresh_calls.append({"url": url, "form": kwargs.get("form")})
            headers = Message()
            headers.add_header("Set-Cookie", "SESSDATA=new-sess; Path=/; Domain=.bilibili.com")
            headers.add_header("Set-Cookie", "bili_jct=new-csrf; Path=/; Domain=.bilibili.com")
            payload = {"code": 0, "data": {"status": 0, "message": "", "refresh_token": "new-refresh-token"}}
            return bili.HttpResult(200, headers, json.dumps(payload).encode("utf-8"), url)
        if url.startswith(bili.COOKIE_CONFIRM_API):
            self.refresh_calls.append({"url": url, "form": kwargs.get("form")})
            payload = {"code": 0, "message": "0"}
            return bili.HttpResult(200, Message(), json.dumps(payload).encode("utf-8"), url)
        return super().request(url, **kwargs)


if __name__ == "__main__":
    unittest.main()
