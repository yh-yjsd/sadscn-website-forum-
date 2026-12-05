"""加密工具：AES-256-GCM 字段加密 + HMAC 盲索引 + token 哈希。

密钥只从环境变量读取（systemd EnvironmentFile 注入），不入代码、不入库、不进日志。
"""

import hashlib
import hmac
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_CHECK_PLAIN = b"mini-forum key check v1"
_cache = {}


def _load_key(name):
    if name not in _cache:
        raw = os.environ.get(name, "").strip()
        if not raw:
            raise RuntimeError(
                "缺少环境变量 %s：需要 64 位十六进制（32 字节），"
                "可用 python -c \"import secrets;print(secrets.token_hex(32))\" 生成" % name
            )
        try:
            key = bytes.fromhex(raw)
        except ValueError as exc:
            raise RuntimeError("环境变量 %s 不是合法的十六进制字符串" % name) from exc
        if len(key) != 32:
            raise RuntimeError("环境变量 %s 必须是 32 字节（64 位十六进制）" % name)
        _cache[name] = key
    return _cache[name]


def _aes():
    return AESGCM(_load_key("DATA_ENC_KEY"))


def _bidx_key():
    return _load_key("BIDX_KEY")


def reset_key_cache():
    """轮换密钥或测试时清空缓存。"""
    _cache.clear()


def aes_encrypt(plaintext: bytes) -> bytes:
    nonce = os.urandom(12)
    return nonce + _aes().encrypt(nonce, plaintext, None)


def aes_decrypt(blob: bytes) -> bytes:
    """篡改或密钥不匹配时抛 cryptography.exceptions.InvalidTag。"""
    return _aes().decrypt(blob[:12], blob[12:], None)


def blind_index(value: str) -> str:
    """用户名/邮箱盲索引：规范化（去空格、小写）后 HMAC-SHA256。"""
    normalized = (value or "").strip().lower()
    return hmac.new(_bidx_key(), normalized.encode("utf-8"), hashlib.sha256).hexdigest()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest(left or "", right or "")


def key_check_value() -> str:
    """写入 meta 表用于启动自检：密钥不匹配即拒绝启动。"""
    return aes_encrypt(KEY_CHECK_PLAIN).hex()


def key_check_valid(value: str) -> bool:
    if not value:
        return False
    try:
        return aes_decrypt(bytes.fromhex(value)) == KEY_CHECK_PLAIN
    except Exception:
        return False
