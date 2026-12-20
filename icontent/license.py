"""Khóa bản quyền Studio566, cùng kiểu và dùng chung máy chủ kích hoạt với Lớp Học Đố Vui.

- Khách nhập key ngắn dạng S566-XXXX-XXXX-XXXX-XXXX (người bán tạo ở trang /admin của máy chủ, chọn phần mềm Studio566).
- Kích hoạt: gửi key + mã máy lên máy chủ -> nhận giấy phép có chữ ký Ed25519 -> lưu vào license.json.
- Mỗi lần mở: kiểm chữ ký + mã máy ngay trên máy (không cần mạng).
- Có mạng: hỏi máy chủ key còn hiệu lực không (khóa key, gỡ máy, gia hạn từ xa). Mất mạng vẫn chạy.
- Key có thời hạn: giấy phép mang ngày hết hạn. Hết hạn thì khóa, kể cả khi mất mạng; lùi đồng hồ máy để gian lận thì bị chặn.

Ai khóa: bản cài dựng trên GitHub ghi icontent/_build_info.py có ENFORCE=True, khóa công khai và địa chỉ máy chủ
(xem .github/workflows/build-windows.yml, lệnh `python -m icontent.license build-info`). Chạy từ mã nguồn thì không khóa,
trừ khi đặt ICONTENT_LICENSE_ENFORCE=1, ICONTENT_LICENSE_PUBKEY và ICONTENT_LICENSE_SERVER (để thử).

Mã máy = sha256(MachineGuid của Windows + kiến trúc)[:40]. Giấy phép nằm ở %LOCALAPPDATA%\\iContent, ngoài thư mục cài:
cài lại, cập nhật bản mới trên cùng máy vẫn còn kích hoạt; chép sang máy khác thì mã máy khác, giấy phép không chạy.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import _ed25519 as ed

APP_ID = "s566"                      # tên phần mềm trên máy chủ kích hoạt (máy chủ chung với Lớp Học Đố Vui)
APP_NAME = "Studio566"
KEY_PREFIX = "S566"
KEY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PROTO = 2                            # báo máy chủ app hiểu key có thời hạn
CLOCK_SLACK = 15 * 60                # cho phép đồng hồ lệch lùi tối đa 15 phút
CHECK_EVERY = 30 * 60                # hỏi máy chủ 30 phút một lần khi app đang mở
SEED_SALT = "lhdv-license-v1:"       # giống máy chủ: khóa ký = sha256(SEED_SALT + LICENSE_SEED)
DEFAULT_CONTACT = "SĐT 0357486568"      # liên hệ người bán khi không đặt LICENSE_CONTACT lúc dựng
SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")

MESSAGES = {
    "none": "Máy này chưa kích hoạt Studio566. Hãy nhập key bản quyền.",
    "invalid": "Giấy phép đã lưu bị hỏng. Hãy nhập lại key.",
    "other_machine": "Giấy phép đã lưu thuộc về máy khác (hoặc máy đã cài lại Windows). Hãy nhập lại key.",
    "clock": "Đồng hồ máy đang bị lùi. Hãy chỉnh lại ngày giờ cho đúng, bật mạng rồi mở lại Studio566.",
    "revoked": "Key của bạn đã bị khóa. Hãy liên hệ người bán.",
    "machine_removed": "Máy này đã được gỡ khỏi key (đổi máy). Nhập lại key nếu bạn vẫn dùng máy này.",
    "not_found": "Key không còn tồn tại. Hãy liên hệ người bán.",
}

_lock = threading.RLock()
_cache: dict[str, Any] | None = None
_mid: str | None = None
_watch: threading.Thread | None = None


# ---------------------------------------------------------------- cấu hình nhúng lúc dựng bản cài
def _build_info() -> Any:
    try:
        from . import _build_info  # type: ignore[attr-defined]
        return _build_info
    except ImportError:
        return None


def _info(name: str, env: str) -> str:
    info = _build_info()
    v = getattr(info, name, "") if info is not None else ""
    return str(v or os.environ.get(env, "")).strip()


def _decode_pubkey(raw: str) -> bytes | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        b = base64.urlsafe_b64decode(raw.replace("+", "-").replace("/", "_") + "=" * (-len(raw) % 4))
    except (ValueError, TypeError):
        return None
    if len(b) == 44 and b.startswith(SPKI_PREFIX):          # khóa dạng SPKI như license-config.json của Lớp Học Đố Vui
        b = b[len(SPKI_PREFIX):]
    return b if len(b) == 32 else None


def public_key() -> bytes | None:
    return _decode_pubkey(_info("PUBLIC_KEY", "ICONTENT_LICENSE_PUBKEY"))


def server_url() -> str:
    return _info("LICENSE_SERVER", "ICONTENT_LICENSE_SERVER").rstrip("/")


def contact() -> str:
    """Cách liên hệ người bán hiện trên màn Kích hoạt."""
    return _info("CONTACT", "ICONTENT_LICENSE_CONTACT") or DEFAULT_CONTACT


def enforced() -> bool:
    info = _build_info()
    on = bool(getattr(info, "ENFORCE", False)) if info is not None else False
    on = on or os.environ.get("ICONTENT_LICENSE_ENFORCE") == "1"
    return on and public_key() is not None and bool(server_url())


def data_dir() -> Path:
    """Nơi giữ giấy phép, ngoài thư mục cài đặt."""
    custom = os.environ.get("ICONTENT_LICENSE_DIR")
    if custom:
        return Path(custom)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".config")
    return Path(base) / "iContent"


def _license_file() -> Path:
    return data_dir() / "license.json"


def _notice_file() -> Path:
    return data_dir() / "license_notice.json"


# ---------------------------------------------------------------- mã máy
def _core_id() -> str:
    """Mã máy chính của hệ điều hành: đọc được ổn định mọi lần (không qua WMI/PowerShell hay lỗi)."""
    try:
        if sys.platform.startswith("win"):
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                                0, winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)) as k:
                return "machineGuid=" + str(winreg.QueryValueEx(k, "MachineGuid")[0]).lower()
        if sys.platform == "darwin":
            import subprocess
            r = subprocess.run(["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True, timeout=5)
            m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', r.stdout or "")
            if m:
                return "uuid=" + m.group(1).strip().lower()
        for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            if Path(path).is_file():
                v = Path(path).read_text(encoding="utf-8").strip()
                if v:
                    return "machineId=" + v
    except Exception:  # noqa: BLE001 — không đọc được thì dùng id ngẫu nhiên của lần cài
        pass
    return ""


def _install_id() -> str:
    f = data_dir() / ".install_id"
    try:
        v = f.read_text(encoding="utf-8").strip()
        if v:
            return v
    except OSError:
        pass
    v = uuid.uuid4().hex
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(v, encoding="utf-8")
    except OSError:
        pass
    return v


def machine_id() -> str:
    """40 ký tự hex, gửi lên máy chủ khi kích hoạt."""
    global _mid
    if _mid is None:
        core = _core_id() or "install=" + _install_id()
        arch = f"{sys.platform}-{platform.machine().lower()}"
        _mid = hashlib.sha256(f"s566-machine-v1\n{core}\narch={arch}".encode()).hexdigest()[:40]
    return _mid


def machine_fingerprint() -> str:      # tên cũ, giữ cho mã gọi cũ
    return machine_id()


# ---------------------------------------------------------------- key và giấy phép
def normalize_key(raw: str) -> str | None:
    """Chuẩn hóa key khách gõ/dán: bỏ dấu gạch, khoảng trắng, chữ thường. Thiếu tiền tố S566 vẫn nhận."""
    s = re.sub(r"[^A-Z0-9]", "", (raw or "").upper())
    if len(s) == 20:
        if not s.startswith(KEY_PREFIX):
            return None
        s = s[4:]
    if len(s) != 16 or any(c not in KEY_ALPHABET for c in s):
        return None
    return f"{KEY_PREFIX}-{s[0:4]}-{s[4:8]}-{s[8:12]}-{s[12:16]}"


def mask_key(key: str) -> str:
    m = re.fullmatch(r"(\w{4}-\w{4})-\w{4}-\w{4}-(\w{4})", key or "")
    return f"{m.group(1)}-****-****-{m.group(2)}" if m else ""


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def verify_token(token: str) -> dict[str, Any] | None:
    """Kiểm chữ ký giấy phép bằng khóa công khai đi kèm app. Trả nội dung nếu hợp lệ và đúng Studio566."""
    pub = public_key()
    if not pub or not isinstance(token, str) or token.count(".") != 1:
        return None
    body, sig = token.split(".")
    try:
        if not ed.verify(pub, _b64d(sig), body.encode("ascii")):
            return None
        payload = json.loads(_b64d(body))
    except (ValueError, TypeError, UnicodeError):
        return None
    if not isinstance(payload, dict) or payload.get("app") != APP_ID or not payload.get("mid") or not payload.get("key"):
        return None
    return payload


def _parse_time(iso: Any) -> float | None:
    if not iso:
        return None
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _read_saved() -> dict[str, Any] | None:
    try:
        d = json.loads(_license_file().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _write_saved(d: dict[str, Any]) -> None:
    f = _license_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".part")
    tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
    os.replace(tmp, f)


def _save_token(token: str) -> None:
    prev = _read_saved() or {}
    now = _iso(time.time())
    _write_saved({"token": token, "activatedAt": prev.get("activatedAt") or now, "maxSeen": now})


def _touch(reset: bool = False) -> None:
    """Ghi thời điểm lớn nhất đã thấy (để phát hiện lùi đồng hồ). reset: máy chủ vừa xác nhận còn hạn."""
    saved = _read_saved()
    if not saved or not saved.get("token"):
        return
    seen = _parse_time(saved.get("maxSeen"))
    if not reset and seen is not None and seen >= time.time():
        return
    saved["maxSeen"] = _iso(time.time())
    try:
        _write_saved(saved)
    except OSError:
        pass


def _remove() -> None:
    try:
        _license_file().unlink()
    except OSError:
        pass


def _set_notice(reason: str | None) -> None:
    try:
        if reason:
            _notice_file().parent.mkdir(parents=True, exist_ok=True)
            _notice_file().write_text(json.dumps({"reason": reason}), encoding="utf-8")
        else:
            _notice_file().unlink()
    except OSError:
        pass


def _notice() -> str | None:
    try:
        return json.loads(_notice_file().read_text(encoding="utf-8")).get("reason")
    except (OSError, ValueError, AttributeError):
        return None


def verify_local() -> dict[str, Any]:
    """Kiểm trên máy, không cần mạng. -> {ok, reason, payload}"""
    saved = _read_saved()
    if not saved or not saved.get("token"):
        return {"ok": False, "reason": "none", "payload": None}
    payload = verify_token(str(saved["token"]))
    if not payload:
        return {"ok": False, "reason": "invalid", "payload": None}
    if payload.get("mid") != machine_id():
        return {"ok": False, "reason": "other_machine", "payload": payload}
    exp = _parse_time(payload.get("exp"))
    if exp is not None:
        seen = _parse_time(saved.get("maxSeen"))
        if seen is not None and time.time() < seen - CLOCK_SLACK:
            return {"ok": False, "reason": "clock", "payload": payload}
        if time.time() >= exp:
            return {"ok": False, "reason": "expired", "payload": payload}
    return {"ok": True, "reason": "ok", "payload": payload}


# ---------------------------------------------------------------- máy chủ
def _post(path: str, body: dict[str, Any], timeout: float = 15) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(server_url() + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", "user-agent": f"{APP_NAME}/{_version()}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}


def _version() -> str:
    try:
        from . import __version__
        return __version__
    except ImportError:
        return ""


def activate(raw_key: str) -> tuple[bool, str]:
    """Kích hoạt bằng key khách nhập. Key sai không đè mất giấy phép đang chạy."""
    if not enforced():
        return False, "Bản này không khóa bản quyền, không cần kích hoạt."
    text = (raw_key or "").strip()
    if not text:
        return False, "Hãy nhập key bản quyền."
    key = normalize_key(text)
    if not key:
        if re.sub(r"[^A-Z0-9]", "", text.upper()).startswith("LHDV"):
            return False, "Đây là key của Lớp Học Đố Vui, không dùng được cho Studio566."
        return False, f"Key không đúng định dạng. Key có dạng {KEY_PREFIX}-XXXX-XXXX-XXXX-XXXX."
    mid = machine_id()
    try:
        status, d = _post("/api/activate", {"app": APP_ID, "key": key, "machineId": mid, "machineName": socket.gethostname()[:60],
                                            "appVersion": _version(), "proto": PROTO})
    except (OSError, ValueError) as e:
        print(f"[Bản quyền] Không gọi được máy chủ kích hoạt: {e}", file=sys.stderr)
        return False, "Không kết nối được máy chủ kích hoạt. Hãy kiểm tra mạng (tắt VPN nếu có) rồi thử lại."
    if not d.get("ok") or not d.get("token"):
        return False, str(d.get("message") or f"Máy chủ báo lỗi ({status}). Thử lại sau.")
    payload = verify_token(str(d["token"]))
    if not payload or payload.get("mid") != mid or payload.get("key") != key:
        return False, "Giấy phép nhận về không hợp lệ. Hãy liên hệ người bán."
    with _lock:
        _save_token(str(d["token"]))
        _set_notice(None)
    state(refresh=True)
    exp = _parse_time(payload.get("exp"))
    return True, "Đã kích hoạt Studio566" + (f", dùng tới {datetime.fromtimestamp(exp):%H:%M %d/%m/%Y}." if exp else ", dùng vĩnh viễn.")


def install_token(text: str) -> tuple[bool, str]:      # tên cũ, giao diện và lệnh `license <key>` gọi
    return activate(text)


def check_online() -> str:
    """Hỏi máy chủ key còn hiệu lực không. Mất mạng -> 'offline' (vẫn cho chạy).
    -> 'active' | 'expired' | 'revoked' | 'machine_removed' | 'not_found' | 'offline' | 'none'
    Máy chủ gửi kèm giấy phép mới (gia hạn, đổi gói) thì lưu luôn. Key bị khóa / gỡ máy / bị xóa thì xóa giấy phép trên máy."""
    if not enforced():
        return "none"
    saved = _read_saved()
    cur = verify_token(str(saved.get("token") or "")) if saved else None
    if not cur or cur.get("mid") != machine_id():
        return "none"
    try:
        _, d = _post("/api/check", {"app": APP_ID, "key": cur["key"], "machineId": cur["mid"], "appVersion": _version(),
                                    "proto": PROTO, "exp": cur.get("exp")}, timeout=10)
    except (OSError, ValueError):
        return "offline"
    st = d.get("status")
    with _lock:
        if st == "active":
            new = verify_token(str(d.get("token") or "")) if d.get("token") else None
            if new and new.get("mid") == cur["mid"] and new.get("key") == cur["key"]:
                _save_token(str(d["token"]))
            else:
                _touch(reset=True)            # máy chủ xác nhận còn hạn: đồng hồ đã chỉnh lại thì bỏ cờ lùi đồng hồ
        elif st in ("revoked", "machine_removed", "not_found"):
            _remove()
            _set_notice(st)
        if st not in ("active", "expired", "revoked", "machine_removed", "not_found"):
            return "offline"
    state(refresh=True)
    return st


def start_watch() -> None:
    """Chạy nền khi app mở: hỏi máy chủ lúc mở rồi 30 phút một lần, ghi mốc thời gian chống lùi đồng hồ."""
    global _watch
    if not enforced() or (_watch and _watch.is_alive()):
        return

    def loop() -> None:
        while True:
            try:
                if _read_saved():
                    st = check_online()
                    if st not in ("offline", "none"):
                        print(f"[Bản quyền] Máy chủ trả lời: {st}", file=sys.stderr)
                    _touch()
                    state(refresh=True)
            except Exception as e:  # noqa: BLE001 — luồng nền không được chết
                print(f"[Bản quyền] Lỗi kiểm tra: {e}", file=sys.stderr)
            time.sleep(CHECK_EVERY)

    _watch = threading.Thread(target=loop, name="license-watch", daemon=True)
    _watch.start()


# ---------------------------------------------------------------- trạng thái cho giao diện / CLI
def _message(reason: str, payload: dict[str, Any] | None) -> str:
    if reason == "expired":
        exp = _parse_time((payload or {}).get("exp"))
        day = f" ngày {datetime.fromtimestamp(exp):%d/%m/%Y}" if exp else ""
        return f"Key của bạn đã hết hạn{day}. Hãy liên hệ người bán để gia hạn, rồi bấm Kích hoạt (key đã điền sẵn)."
    return MESSAGES.get(reason, MESSAGES["none"])


def state(refresh: bool = False) -> dict[str, Any]:
    """Trạng thái hiện tại. Kiểm chữ ký một lần rồi nhớ; hạn dùng thì so lại mỗi lần (app mở qua giờ hết hạn vẫn bị khóa)."""
    global _cache
    with _lock:
        if not enforced():
            return {"licensed": True, "locked": False, "reason": "not_enforced", "claims": None, "enforced": False,
                    "message": "Bản chạy từ mã nguồn, không khóa bản quyền."}
        try:
            mtime = _license_file().stat().st_mtime_ns
        except OSError:
            mtime = 0
        stale = _cache is not None and _cache.get("_exp") is not None and time.time() >= _cache["_exp"]
        if refresh or _cache is None or _cache.get("_mtime") != mtime or stale:
            v = verify_local()
            reason = v["reason"]
            if reason == "none":
                reason = _notice() or "none"
            p = v["payload"]
            _cache = {"licensed": v["ok"], "reason": reason, "claims": p, "message": "Bản quyền hợp lệ." if v["ok"] else _message(reason, p),
                      "_exp": _parse_time(p.get("exp")) if p else None, "_mtime": mtime}
        st = {k: v for k, v in _cache.items() if not k.startswith("_")}
        st["_exp"] = _cache.get("_exp")
        st["locked"] = not st["licensed"]
        st["enforced"] = True
        return st


def locked() -> bool:
    return bool(state().get("locked"))


def _days_left(exp: float | None) -> int | None:
    return None if exp is None else max(0, int(-(-(exp - time.time()) // 86400)))


def public_state() -> dict[str, Any]:
    """Cho giao diện: trạng thái, key đã che bớt, hạn dùng. Không bao giờ trả giấy phép."""
    st = state()
    out = {k: st.get(k) for k in ("licensed", "locked", "reason", "message", "enforced")}
    if not st.get("enforced"):
        return out
    claims = st.get("claims") or {}
    exp = st.get("_exp")
    out.update(machine=machine_id()[:8].upper(), key=mask_key(claims.get("key", "")), key_full=claims.get("key", "") if st.get("reason") == "expired" else "",
               plan=claims.get("plan", ""), expires=_iso(exp) if exp else None, days_left=_days_left(exp) if st["licensed"] else None,
               lifetime=bool(st["licensed"] and exp is None), contact=contact(), key_format=f"{KEY_PREFIX}-XXXX-XXXX-XXXX-XXXX")
    return out


def reset_cache() -> None:
    """Cho test: quên mã máy và trạng thái đã nhớ."""
    global _cache, _mid
    with _lock:
        _cache, _mid = None, None


# ---------------------------------------------------------------- dựng bản cài
def public_key_from_seed(seed_text: str) -> str:
    """Khóa công khai (base64, 32 byte) tương ứng LICENSE_SEED của máy chủ kích hoạt."""
    seed = hashlib.sha256((SEED_SALT + seed_text).encode()).digest()
    return base64.b64encode(ed.publickey(seed)).decode()


def build_info_text(pubkey: str, server: str, version: str, contact_text: str = "") -> str:
    return ('"""Sinh tự động khi dựng bản cài. Không sửa tay: bản này khóa bản quyền, kích hoạt qua máy chủ chung với Lớp Học Đố Vui."""\n'
            f"PUBLIC_KEY = {pubkey!r}\nLICENSE_SERVER = {server!r}\nCONTACT = {contact_text!r}\nENFORCE = {bool(pubkey and server)}\n"
            f"VERSION = {version!r}\n")


def _main(argv: list[str]) -> int:
    """python -m icontent.license build-info: ghi icontent/_build_info.py từ biến môi trường LICENSE_SEED (hoặc LICENSE_PUBLIC_KEY),
    LICENSE_SERVER_URL, LICENSE_CONTACT. Thiếu thì ghi bản không khóa và báo."""
    if argv[:1] != ["build-info"]:
        print("Dùng: python -m icontent.license build-info", file=sys.stderr)
        return 2
    seed = os.environ.get("LICENSE_SEED", "").strip()
    pub = public_key_from_seed(seed) if seed else os.environ.get("LICENSE_PUBLIC_KEY", "").strip()
    server = os.environ.get("LICENSE_SERVER_URL", "").strip().rstrip("/")
    if pub and not _decode_pubkey(pub):
        print("LICENSE_PUBLIC_KEY không đúng dạng", file=sys.stderr)
        return 1
    if pub and server and not server.startswith("https://"):
        print("LICENSE_SERVER_URL phải bắt đầu bằng https://", file=sys.stderr)
        return 1
    out = Path(__file__).with_name("_build_info.py")
    out.write_text(build_info_text(pub if server else "", server if pub else "", _version(), os.environ.get("LICENSE_CONTACT", "").strip()),
                   encoding="utf-8")
    print(f"Đã ghi {out}: " + (f"KHÓA bản quyền, máy chủ {server}" if pub and server else "KHÔNG khóa (thiếu LICENSE_SEED hoặc LICENSE_SERVER_URL)"))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
