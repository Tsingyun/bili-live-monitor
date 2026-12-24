"""敏感信息保护：优先使用 Windows 凭据管理器（CredWriteW/CredReadW），
凭据管理器不可用时回退到 Windows DPAPI 加密文件。日志统一脱敏。"""
import ctypes
import ctypes.wintypes as w
import json
import logging
import os
import re

logger = logging.getLogger(__name__)

_CRED_TARGET = "BiliLiveMonitor/BarkKeys"
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", w.DWORD),
        ("Type", w.DWORD),
        ("TargetName", w.LPWSTR),
        ("Comment", w.LPWSTR),
        ("LastWritten", w.FILETIME),
        ("CredentialBlobSize", w.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
        ("Persist", w.DWORD),
        ("AttributeCount", w.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", w.LPWSTR),
        ("UserName", w.LPWSTR),
    ]


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", w.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _cred_write(target: str, text: str) -> bool:
    adv = ctypes.windll.advapi32
    adv.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), w.DWORD]
    adv.CredWriteW.restype = w.BOOL
    blob = text.encode("utf-16-le")
    buf = (ctypes.c_byte * max(1, len(blob))).from_buffer_copy(blob or b"\x00\x00")
    cred = _CREDENTIALW()
    cred.Type = _CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
    cred.CredentialBlob = buf
    cred.CredentialBlobSize = len(blob)
    cred.UserName = "BiliLiveMonitor"
    ok = adv.CredWriteW(ctypes.byref(cred), 0)
    return bool(ok)


def _cred_read(target: str) -> str | None:
    adv = ctypes.windll.advapi32
    adv.CredReadW.argtypes = [w.LPWSTR, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.POINTER(_CREDENTIALW))]
    adv.CredReadW.restype = w.BOOL
    adv.CredFree.argtypes = [ctypes.c_void_p]
    p = ctypes.POINTER(_CREDENTIALW)()
    if not adv.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(p)):
        return None
    try:
        raw = ctypes.string_at(p.contents.CredentialBlob, p.contents.CredentialBlobSize)
        return raw.decode("utf-16-le", errors="replace").rstrip("\x00")
    finally:
        adv.CredFree(p)


def _cred_delete(target: str) -> bool:
    adv = ctypes.windll.advapi32
    adv.CredDeleteW.argtypes = [w.LPWSTR, w.DWORD, w.DWORD]
    adv.CredDeleteW.restype = w.BOOL
    return bool(adv.CredDeleteW(target, _CRED_TYPE_GENERIC, 0))


def _dpapi_protect(data: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), w.LPWSTR, ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, w.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = w.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    in_buf = (ctypes.c_byte * len(data)).from_buffer_copy(data)
    in_blob = _DATA_BLOB(len(data), in_buf)
    out_blob = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x1
    if not crypt32.CryptProtectData(ctypes.byref(in_blob), None, None, None, None, 0x1, ctypes.byref(out_blob)):
        raise OSError("CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), w.LPWSTR, ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, w.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = w.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    in_buf = (ctypes.c_byte * len(data)).from_buffer_copy(data)
    in_blob = _DATA_BLOB(len(data), in_buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x1, ctypes.byref(out_blob)):
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


class SecretStore:
    """管理 Bark 设备密钥列表，绝不写入 config.json 明文。"""

    def __init__(self, data_dir: str, target: str = _CRED_TARGET):
        self.data_dir = data_dir
        self.target = os.environ.get("BLM_CRED_TARGET") or target
        self.fallback_path = os.path.join(data_dir, "secrets.dat")
        self.backend = "credential_manager"
        self.last_error = ""

    def get_keys(self) -> list[str]:
        try:
            txt = _cred_read(self.target)
            if txt:
                val = json.loads(txt)
                if isinstance(val, list):
                    return [str(k).strip() for k in val if str(k).strip()]
        except Exception as e:
            self.last_error = f"读取凭据管理器异常: {e}"
        try:
            if os.path.exists(self.fallback_path):
                raw = _dpapi_unprotect(open(self.fallback_path, "rb").read())
                val = json.loads(raw.decode("utf-8"))
                if isinstance(val, list):
                    self.backend = "dpapi_file"
                    return [str(k).strip() for k in val if str(k).strip()]
        except Exception as e:
            self.last_error = f"读取备用密钥文件失败: {e}"
        return []

    def set_keys(self, keys: list[str]) -> str:
        clean = []
        for k in keys:
            k = str(k).strip()
            if k and k not in clean:
                clean.append(k)
        payload = json.dumps(clean, ensure_ascii=False)
        try:
            if _cred_write(self.target, payload):
                self.backend = "credential_manager"
                if os.path.exists(self.fallback_path):
                    try:
                        os.remove(self.fallback_path)
                    except OSError:
                        pass
                return self.backend
            self.last_error = "CredWriteW 返回失败"
        except Exception as e:
            self.last_error = f"CredWriteW 异常: {e}"
        # 回退 DPAPI
        enc = _dpapi_protect(payload.encode("utf-8"))
        os.makedirs(self.data_dir, exist_ok=True)
        with open(self.fallback_path, "wb") as f:
            f.write(enc)
        self.backend = "dpapi_file"
        return self.backend

    def add_key(self, key: str) -> bool:
        key = key.strip()
        if not key:
            return False
        keys = self.get_keys()
        if key in keys:
            return True
        keys.append(key)
        self.set_keys(keys)
        return True

    def remove_key(self, index: int) -> bool:
        keys = self.get_keys()
        if 0 <= index < len(keys):
            keys.pop(index)
            self.set_keys(keys)
            return True
        return False

    def clear(self) -> None:
        self.set_keys([])

    def get_secrets_for_mask(self) -> list[str]:
        keys = self.get_keys()
        return [k for k in keys if len(k) >= 4]


def mask_text(text, secrets: list[str] | None = None) -> str:
    if text is None:
        return ""
    s = str(text)
    for sec in secrets or []:
        if sec:
            s = s.replace(sec, "***密钥***")
    # 兜底：URL 路径中 /key/ 形式的 Bark 密钥
    s = re.sub(r"(https?://[^\s/]+/)([A-Za-z0-9_\-]{16,})(/)", r"\1***\3", s)
    return s


def key_label(key: str) -> str:
    if not key:
        return "(空)"
    if len(key) <= 6:
        return "*" * len(key)
    return f"{key[:3]}****{key[-2:]} (长度{len(key)})"
