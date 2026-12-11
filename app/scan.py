"""附件病毒扫描：优先连接 clamd 守护进程；不可用时安全跳过（避免拖垮上传）。

返回：
- None        扫描通过，或本机没有 ClamAV（跳过）
- "infected"  命中病毒，调用方应拒绝并记录
- "error"     扫描器出错，调用方按配置决定放行或拒绝（默认放行并记日志）
"""

import socket
import struct
import threading

from flask import current_app

_skip_logged = False
_lock = threading.Lock()


def _clamd_address():
    return current_app.config.get("CLAMD_ADDRESS") or ""


def _scan_via_clamd(data):
    address = _clamd_address()
    host, _, port = address.partition(":")
    port = int(port or 3310)
    with socket.create_connection((host, port), timeout=15) as sock:
        sock.sendall(b"zINSTREAM\0")
        chunk_size = 64 * 1024
        for offset in range(0, len(data), chunk_size):
            chunk = data[offset:offset + chunk_size]
            sock.sendall(struct.pack("!I", len(chunk)) + chunk)
        sock.sendall(struct.pack("!I", 0))
        reply = b""
        while True:
            part = sock.recv(4096)
            if not part:
                break
            reply += part
            if b"\0" in reply or b"\n" in reply:
                break
    text = reply.decode("utf-8", "replace")
    if "FOUND" in text:
        return "infected"
    if "OK" in text:
        return None
    return "error"


def scan_bytes(data):
    """扫描上传内容；未配置 ClamAV 时返回 None（跳过）。"""
    global _skip_logged
    if not _clamd_address():
        return None
    try:
        return _scan_via_clamd(data)
    except (OSError, ValueError) as exc:
        with _lock:
            if not _skip_logged:
                current_app.logger.warning("virus_scan_unavailable error=%s", exc)
                _skip_logged = True
        return "error"
