"""密钥在线轮换：DATA_ENC_KEY / BIDX_KEY 全量重加密 + 盲索引重建 + 上传文件重加密。

用法（务必先备份数据库与 uploads/，并把新密钥离线备份）：
    OLD_DATA_ENC_KEY=… NEW_DATA_ENC_KEY=… OLD_BIDX_KEY=… NEW_BIDX_KEY=… python rotate_keys.py

实现要点：
1. 数据库在单个事务里全量重加密，失败即回滚，不会出现半新半旧；
2. 盲索引用新 BIDX_KEY 重算 username_bidx / email_bidx，否则登录查找全部失效；
3. uploads/ 下的密文文件同步重加密（先写临时文件，数据库提交后再原子替换）；
4. meta.enc_check 更新为新密钥指纹，启动自检据此校验。
"""

import bootstrap  # noqa: F401  # 本地 .deps/ 引导（可选）
import hashlib
import hmac
import os
import shutil
import sqlite3
import sys
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("FORUM_DB", os.path.join(BASE_DIR, "forum.db"))
UPLOAD_DIR = os.environ.get("FORUM_UPLOADS", os.path.join(BASE_DIR, "uploads"))

TABLES_COLS = {
    "users": ["username_enc", "nickname_enc", "email_enc", "title_enc", "totp_secret_enc"],
    "topics": ["title_enc", "content_enc"],
    "posts": ["content_enc"],
    "drafts": ["title_enc", "content_enc"],
    "attachments": ["orig_name_enc"],
    "code_cards": ["html_enc", "css_enc", "js_enc"],
    "reports": ["detail_enc", "handle_note_enc"],
}

KEY_CHECK_PLAIN = b"mini-forum key check v1"


def need(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit("[失败] 缺少环境变量 %s" % name)
    return value


def aes(hex_key):
    raw = bytes.fromhex(hex_key)
    if len(raw) != 32:
        sys.exit("[失败] 密钥必须是 32 字节（64 位十六进制）")
    return AESGCM(raw)


def decrypt(key, blob):
    return key.decrypt(blob[:12], blob[12:], None)


def encrypt(key, plaintext):
    nonce = os.urandom(12)
    return nonce + key.encrypt(nonce, plaintext, None)


def blind_index(bidx_key, value):
    return hmac.new(
        bytes.fromhex(bidx_key), (value or "").strip().lower().encode("utf-8"), hashlib.sha256
    ).hexdigest()


def main():
    old_data = aes(need("OLD_DATA_ENC_KEY"))
    new_data = aes(need("NEW_DATA_ENC_KEY"))
    old_bidx = need("OLD_BIDX_KEY")
    new_bidx = need("NEW_BIDX_KEY")

    if not os.path.exists(DB_PATH):
        sys.exit("[失败] 数据库不存在：%s" % DB_PATH)

    con = sqlite3.connect(DB_PATH)
    # 老库先补齐昵称列，保证下面的全量重加密与盲索引重建能统一处理
    user_columns = {row[1] for row in con.execute("PRAGMA table_info(users)")}
    if "nickname_enc" not in user_columns:
        con.execute("ALTER TABLE users ADD COLUMN nickname_enc BLOB")
    if "nickname_bidx" not in user_columns:
        con.execute("ALTER TABLE users ADD COLUMN nickname_bidx TEXT")
        con.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_users_nickname_bidx ON users(nickname_bidx)"
        )
    con.commit()
    # 暂存目录放在上传目录内：同一文件系统，替换用 os.replace 才是原子的
    tmpdir = os.path.join(UPLOAD_DIR, ".rotate-%s" % uuid.uuid4().hex)
    os.makedirs(tmpdir, exist_ok=True)
    staged = []  # (临时文件, 目标文件)
    counters = {}

    try:
        con.execute("BEGIN IMMEDIATE")

        for table, cols in TABLES_COLS.items():
            rows = con.execute(
                "SELECT id, %s FROM %s" % (",".join(cols), table)
            ).fetchall()
            counters[table] = 0
            for row in rows:
                values = []
                for blob in row[1:]:
                    if blob is None:
                        values.append(None)
                    else:
                        values.append(encrypt(new_data, decrypt(old_data, blob)))
                sets = ",".join("%s=?" % col for col in cols)
                con.execute(
                    "UPDATE %s SET %s WHERE id=?" % (table, sets),
                    (*values, row[0]),
                )
                counters[table] += 1

        # 盲索引重建：users 列此时已是新密钥密文，用新密钥解出明文后按新 BIDX_KEY 重算
        users = con.execute(
            "SELECT id, username_enc, nickname_enc, email_enc FROM users"
        ).fetchall()
        for uid, username_blob, nickname_blob, email_blob in users:
            username = decrypt(new_data, username_blob).decode("utf-8")
            nickname = decrypt(new_data, nickname_blob).decode("utf-8") if nickname_blob else None
            email = decrypt(new_data, email_blob).decode("utf-8") if email_blob else None
            con.execute(
                "UPDATE users SET username_bidx=?, nickname_bidx=?, email_bidx=? WHERE id=?",
                (
                    blind_index(new_bidx, username),
                    blind_index(new_bidx, nickname) if nickname else None,
                    blind_index(new_bidx, email) if email else None,
                    uid,
                ),
            )

        # 密钥指纹
        con.execute(
            "UPDATE meta SET value=? WHERE key='enc_check'",
            (encrypt(new_data, KEY_CHECK_PLAIN).hex(),),
        )
        if con.total_changes == 0:
            con.execute("INSERT INTO meta(key, value) VALUES('enc_check', ?)",
                        (encrypt(new_data, KEY_CHECK_PLAIN).hex(),))

        # 上传文件：先写临时文件，等数据库提交成功后再替换
        if os.path.isdir(UPLOAD_DIR):
            for name in os.listdir(UPLOAD_DIR):
                src = os.path.join(UPLOAD_DIR, name)
                if not os.path.isfile(src):
                    continue
                with open(src, "rb") as handle:
                    blob = handle.read()
                if len(blob) < 13:
                    continue
                new_blob = encrypt(new_data, decrypt(old_data, blob))
                staged_path = os.path.join(tmpdir, name)
                with open(staged_path, "wb") as handle:
                    handle.write(new_blob)
                staged.append((staged_path, src))

        con.commit()
    except Exception as exc:  # 任何一步失败：数据库回滚，上传文件尚未替换
        con.rollback()
        shutil.rmtree(tmpdir, ignore_errors=True)
        print("[失败] 轮换中止，数据库已回滚：%s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        import traceback

        traceback.print_exc()
        return 1
    finally:
        con.close()

    for staged_path, target in staged:
        os.replace(staged_path, target)
    shutil.rmtree(tmpdir, ignore_errors=True)

    print("[完成] 数据库重加密：")
    for table, count in counters.items():
        print("  %-12s %d 行" % (table, count))
    print("[完成] 盲索引已用新 BIDX_KEY 重建")
    print("[完成] 上传文件重加密：%d 个" % len(staged))
    print("[下一步] 更新 .env 中的 DATA_ENC_KEY / BIDX_KEY → 重启服务 → 启动自检 →")
    print("         抽查登录 / 发帖 / 搜索 / 2FA / 举报详情；确认无误后销毁旧密钥备份。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
