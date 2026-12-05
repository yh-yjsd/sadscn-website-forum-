#!/usr/bin/env python
"""运维验收：密钥轮换、旧密钥拒绝启动、init_db 幂等、上传文件重加密。

依赖 verify.py 先跑一遍（使用 verify-out/ 的数据）。
"""

import bootstrap  # noqa: F401  # 本地 .deps/ 引导（可选）
import os
import shutil
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = BASE / "verify-out"
ROT = BASE / "rotate-out"

if not (DATA / "forum.db").exists():
    print("请先运行 python verify.py 生成 verify-out/ 数据")
    sys.exit(2)

shutil.rmtree(ROT, ignore_errors=True)
(ROT / "uploads").mkdir(parents=True)

os.environ["FORUM_DATA_DIR"] = str(DATA)
os.environ["FORUM_DB"] = str(DATA / "forum.db")
os.environ["FORUM_UPLOADS"] = str(DATA / "uploads")
os.environ["SITE_URL"] = "http://127.0.0.1:8000"
os.environ["SESSION_COOKIE_SECURE"] = "0"
os.environ.setdefault("SECRET_KEY", "verify-secret-key-0123456789abcdef")

# 载入 .env 里的三把密钥（crypto 层按环境变量取值）
from app.config import load_env_file

load_env_file()

# 让 WAL 合并回主库，便于复制出一份一致的数据库
con = sqlite3.connect(DATA / "forum.db")
con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
con.close()

shutil.copy2(DATA / "forum.db", ROT / "forum.db")
for item in (DATA / "uploads").iterdir():
    if item.is_file():
        shutil.copy2(item, ROT / "uploads" / item.name)

OLD_DATA = os.environ["DATA_ENC_KEY"]
OLD_BIDX = os.environ["BIDX_KEY"]
import secrets

NEW_DATA = secrets.token_hex(32)
NEW_BIDX = secrets.token_hex(32)

RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append((name, bool(condition), detail))
    print("[%s] %s%s" % ("PASS" if condition else "FAIL", name, ("  <- " + str(detail)) if (detail and not condition) else ""))


from app.crypto import aes_decrypt, reset_key_cache
from app import create_app
from app.extensions import db
from app.models import Attachment, Board, Topic, User

# ---------- init_db 幂等 ----------
from init_db import main as init_main

rc = init_main()
check("init_db 可重复执行且不重复建站主", rc == 0)
with create_app({"TESTING": True}).app_context():
    check("站主唯一", User.query.filter_by(role="owner").count() == 1)
    check("默认版块不重复", Board.query.filter_by(slug="general").count() == 1)

# ---------- 密钥轮换 ----------
os.environ["OLD_DATA_ENC_KEY"] = OLD_DATA
os.environ["NEW_DATA_ENC_KEY"] = NEW_DATA
os.environ["OLD_BIDX_KEY"] = OLD_BIDX
os.environ["NEW_BIDX_KEY"] = NEW_BIDX

import rotate_keys

rotate_keys.DB_PATH = str(ROT / "forum.db")
rotate_keys.UPLOAD_DIR = str(ROT / "uploads")
rc = rotate_keys.main()
check("rotate_keys 执行成功", rc == 0, rc)

# 磁盘文件已用新密钥加密
first_upload = next(p for p in (ROT / "uploads").iterdir() if p.is_file())
os.environ["DATA_ENC_KEY"] = NEW_DATA
os.environ["BIDX_KEY"] = NEW_BIDX
reset_key_cache()
plain = None
try:
    plain = aes_decrypt(first_upload.read_bytes())
except Exception as exc:
    check("上传文件可用新密钥解密", False, exc)
if plain is not None:
    check("上传文件可用新密钥解密", plain.startswith(b"\x89PNG"), plain[:8])

# 用新密钥启动：盲索引/密文都能读
new_app = create_app(
    {
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": "sqlite:///" + str(ROT / "forum.db"),
        "DB_PATH": ROT / "forum.db",
        "UPLOAD_DIR": ROT / "uploads",
    }
)
with new_app.app_context():
    alice = User.find_by_username("alice")
    check("轮换后盲索引可查用户", alice is not None)
    nick = User.find_by_nickname("豆浆小明")
    check("轮换后昵称盲索引可查", nick is not None and nick.nickname == "豆浆小明",
          getattr(nick, "nickname", None))
    topic = Topic.query.first()
    check("轮换后标题可解密", topic is not None and "quantum" in topic.title, getattr(topic, "title", None))
    att = Attachment.query.first()
    ok = att is not None and aes_decrypt((ROT / "uploads" / att.stored_name).read_bytes()).startswith(b"\x89PNG")
    check("轮换后附件可解密", ok)

# 用旧密钥启动：必须拒绝
os.environ["DATA_ENC_KEY"] = OLD_DATA
os.environ["BIDX_KEY"] = OLD_BIDX
reset_key_cache()
refused = False
try:
    create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///" + str(ROT / "forum.db"),
            "DB_PATH": ROT / "forum.db",
            "UPLOAD_DIR": ROT / "uploads",
        }
    )
except RuntimeError as exc:
    refused = "DATA_ENC_KEY" in str(exc)
check("旧密钥启动被拒绝", refused)

failed = [row for row in RESULTS if not row[1]]
print("\n=== %d 项检查：%d 通过，%d 失败 ===" % (len(RESULTS), len(RESULTS) - len(failed), len(failed)))
sys.exit(1 if failed else 0)
