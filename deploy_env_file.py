"""在服务器上生成 /opt/forum/.env：缺什么补什么，已有值不覆盖；只回显站主初始密码。"""

import os
import pathlib
import secrets

PATH = pathlib.Path("/opt/forum/.env")
existing = {}
if PATH.exists():
    for line in PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        existing[key.strip()] = value.strip()


def pick(key, factory):
    return existing.get(key) or factory()


env = {
    "SECRET_KEY": pick("SECRET_KEY", lambda: secrets.token_hex(32)),
    "DATA_ENC_KEY": pick("DATA_ENC_KEY", lambda: secrets.token_hex(32)),
    "BIDX_KEY": pick("BIDX_KEY", lambda: secrets.token_hex(32)),
    "OWNER_INIT_PASSWORD": pick("OWNER_INIT_PASSWORD", lambda: secrets.token_urlsafe(12)),
    "SITE_NAME": existing.get("SITE_NAME", "豆浆论坛"),
    "SITE_URL": existing.get("SITE_URL", "http://192.3.199.38"),
    "SESSION_COOKIE_SECURE": existing.get("SESSION_COOKIE_SECURE", "0"),
    "CODECARD_MIN_ROLE": existing.get("CODECARD_MIN_ROLE", "member"),
}

PATH.write_text(
    "# 由部署脚本生成；密钥务必离线备份，且与数据库备份分开存放。\n"
    + "\n".join("%s=%s" % (k, v) for k, v in env.items())
    + "\n",
    encoding="utf-8",
)
os.chmod(PATH, 0o600)
print("owner_password=" + env["OWNER_INIT_PASSWORD"])
print("keys_present=" + str(all(env[k] for k in ("SECRET_KEY", "DATA_ENC_KEY", "BIDX_KEY"))))
print("site_url=" + env["SITE_URL"])
