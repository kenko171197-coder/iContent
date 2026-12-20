"""Kiểm thử khóa bản quyền Studio566 với một máy chủ kích hoạt giả (cùng giao thức với máy chủ của Lớp Học Đố Vui).
Không cần mạng: máy chủ giả chạy trên 127.0.0.1."""
from __future__ import annotations

import base64
import hashlib
import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from icontent import _ed25519 as ed  # noqa: E402
from icontent import license as lic  # noqa: E402

SEED_TEXT = "seed-kiem-tra"
SEED = hashlib.sha256(("lhdv-license-v1:" + SEED_TEXT).encode()).digest()
KEY = "S566-ABCD-EFGH-JKLM-NPQR"


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def make_token(payload: dict) -> str:
    body = b64u(json.dumps(payload).encode())
    return body + "." + b64u(ed.sign(SEED, body.encode()))


class Fake:
    """Máy chủ giả: một key, trạng thái chỉnh được trong test."""
    def __init__(self):
        self.status = "active"
        self.exp: str | None = None
        self.app = "s566"
        self.calls: list[tuple[str, dict]] = []

    def token(self, mid: str) -> str:
        return make_token({"v": 2, "app": self.app, "key": KEY, "mid": mid, "iat": "x", "plan": "vĩnh viễn" if not self.exp else "1 tháng",
                           "exp": self.exp})


@pytest.fixture()
def server(tmp_path, monkeypatch):
    fake = Fake()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])) or b"{}")
            fake.calls.append((self.path, body))
            if self.path == "/api/activate":
                if body.get("app") != "s566":
                    out, code = {"ok": False, "code": "wrong_app", "message": "sai app"}, 400
                elif body.get("key") != KEY:
                    out, code = {"ok": False, "code": "not_found", "message": "Key không tồn tại. Hãy kiểm tra lại từng ký tự."}, 404
                elif fake.status != "active":
                    out, code = {"ok": False, "code": fake.status, "message": "Key này đã bị khóa. Hãy liên hệ người bán."}, 403
                else:
                    out, code = {"ok": True, "token": fake.token(body["machineId"])}, 200
            else:
                out, code = {"ok": True, "status": fake.status}, 200
                if fake.status == "active" and body.get("exp") != fake.exp:
                    out["token"] = fake.token(body["machineId"])
            data = json.dumps(out).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("ICONTENT_LICENSE_ENFORCE", "1")
    monkeypatch.setenv("ICONTENT_LICENSE_PUBKEY", lic.public_key_from_seed(SEED_TEXT))
    monkeypatch.setenv("ICONTENT_LICENSE_SERVER", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("ICONTENT_LICENSE_DIR", str(tmp_path / "lic"))
    monkeypatch.setenv("ICONTENT_LICENSE_CONTACT", "Zalo 0900000000")
    lic.reset_cache()
    yield fake
    srv.shutdown()
    lic.reset_cache()


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def test_chua_kich_hoat_thi_khoa(server):
    assert lic.enforced() and lic.locked()
    st = lic.public_state()
    assert st["reason"] == "none" and st["contact"] == "Zalo 0900000000" and len(st["machine"]) == 8


def test_chuan_hoa_key():
    assert lic.normalize_key("s566 abcd efgh jklm npqr") == KEY
    assert lic.normalize_key("abcdefghjklmnpqr") == KEY
    assert lic.normalize_key("LHDV-ABCD-EFGH-JKLM-NPQR") is None
    assert lic.normalize_key("S566-ABCD-EFGH-JKLM-NPQ0") is None      # số 0 không có trong bảng chữ


def test_kich_hoat(server):
    ok, msg = lic.activate("LHDV-ABCD-EFGH-JKLM-NPQR")
    assert not ok and "Lớp Học Đố Vui" in msg
    ok, msg = lic.activate("S566-AAAA-AAAA-AAAA-AAAA")
    assert not ok and "không tồn tại" in msg
    assert lic.locked()
    ok, msg = lic.activate("abcd-efgh-jklm-npqr")
    assert ok, msg
    assert not lic.locked()
    path, body = server.calls[-1]
    assert path == "/api/activate" and body["app"] == "s566" and body["key"] == KEY and len(body["machineId"]) == 40
    st = lic.public_state()
    assert st["licensed"] and st["lifetime"] and st["key"] == "S566-ABCD-****-****-NPQR"
    assert "token" not in json.dumps(st)


def test_giay_phep_cua_app_khac_khong_nhan(server):
    server.app = "lhdv"
    ok, msg = lic.activate(KEY)
    assert not ok and lic.locked()


def test_giay_phep_may_khac(server):
    f = lic.data_dir() / "license.json"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({"token": server.token("f" * 40)}))
    lic.reset_cache()
    st = lic.state()
    assert st["locked"] and st["reason"] == "other_machine"


def test_chu_ky_gia_khong_nhan(server):
    tok = server.token(lic.machine_id())
    body, sig = tok.split(".")
    forged = b64u(json.dumps({**json.loads(base64.urlsafe_b64decode(body + "==")), "plan": "gia mao"}).encode())
    (lic.data_dir()).mkdir(parents=True)
    (lic.data_dir() / "license.json").write_text(json.dumps({"token": forged + "." + sig}))
    assert lic.state(refresh=True)["reason"] == "invalid"


def test_het_han_va_gia_han(server):
    server.exp = iso(datetime.now(timezone.utc) + timedelta(seconds=2))
    assert lic.activate(KEY)[0]
    assert not lic.locked() and lic.public_state()["days_left"] == 1
    time.sleep(2.2)
    st = lic.public_state()
    assert st["locked"] and st["reason"] == "expired" and st["key_full"] == KEY and "hết hạn" in st["message"]
    # người bán gia hạn: máy chủ gửi giấy phép mới, app nhận
    server.exp = iso(datetime.now(timezone.utc) + timedelta(days=30))
    assert lic.check_online() == "active"
    assert not lic.locked() and lic.public_state()["days_left"] == 30


def test_lui_dong_ho_bi_chan(server):
    server.exp = iso(datetime.now(timezone.utc) + timedelta(days=30))
    assert lic.activate(KEY)[0]
    f = lic.data_dir() / "license.json"
    d = json.loads(f.read_text())
    d["maxSeen"] = iso(datetime.now(timezone.utc) + timedelta(days=3))      # lần trước thấy ngày sau hơn bây giờ
    f.write_text(json.dumps(d))
    assert lic.state(refresh=True)["reason"] == "clock"
    # máy chủ xác nhận còn hạn (đồng hồ đã chỉnh lại) thì mở khóa
    assert lic.check_online() == "active"
    assert not lic.locked()


def test_khoa_key_tu_xa(server):
    assert lic.activate(KEY)[0]
    server.status = "revoked"
    assert lic.check_online() == "revoked"
    st = lic.public_state()
    assert st["locked"] and st["reason"] == "revoked" and not (lic.data_dir() / "license.json").exists()
    lic.reset_cache()
    assert lic.state()["reason"] == "revoked"      # mở lại app vẫn nói rõ lý do
    server.status = "active"
    assert lic.activate(KEY)[0] and lic.state()["reason"] == "ok"


def test_mat_mang_van_chay(server, monkeypatch):
    assert lic.activate(KEY)[0]
    monkeypatch.setenv("ICONTENT_LICENSE_SERVER", "http://127.0.0.1:9")
    assert lic.check_online() == "offline"
    assert not lic.locked()
    ok, msg = lic.activate(KEY)
    assert not ok and "kết nối" in msg and not lic.locked()      # kích hoạt lại lỗi mạng không làm mất giấy phép đang chạy


def test_ghi_build_info(tmp_path, monkeypatch):
    out = tmp_path / "_build_info.py"
    monkeypatch.setattr(lic, "__file__", str(tmp_path / "license.py"))
    monkeypatch.setenv("LICENSE_SEED", SEED_TEXT)
    monkeypatch.setenv("LICENSE_SERVER_URL", "https://lop-hoc-do-vui-license.abc.workers.dev/")
    assert lic._main(["build-info"]) == 0
    ns: dict = {}
    exec(out.read_text(encoding="utf-8"), ns)
    assert ns["ENFORCE"] is True and ns["LICENSE_SERVER"] == "https://lop-hoc-do-vui-license.abc.workers.dev"
    assert lic._decode_pubkey(ns["PUBLIC_KEY"]) == ed.publickey(SEED)
    monkeypatch.delenv("LICENSE_SEED")
    assert lic._main(["build-info"]) == 0
    ns = {}
    exec(out.read_text(encoding="utf-8"), ns)
    assert ns["ENFORCE"] is False
