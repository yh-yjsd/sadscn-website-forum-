"""站主 2FA 应急重置（需服务器控制权，操作写入审计日志）。

用法：
    python reset_2fa.py <用户名>
    python reset_2fa.py owner --force

只对 admin / owner 账号生效；重置后该账号下次登录需重新绑定 TOTP。
"""

import bootstrap  # noqa: F401  # 本地 .deps/ 引导（可选）
import os
import sys
from datetime import datetime

from app import create_app
from app.extensions import db
from app.models import RecoveryCode, User

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AUDIT_LOG = os.path.join(BASE_DIR, "audit.log")


def audit(message):
    line = "%s %s\n" % (datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), message)
    with open(AUDIT_LOG, "a", encoding="utf-8") as handle:
        handle.write(line)
    print(line.strip())


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    username = argv[0]
    force = "--force" in argv[1:]

    app = create_app()
    with app.app_context():
        user = User.find_by_username(username)
        if user is None:
            print("[失败] 用户不存在：%s" % username)
            return 1
        if not user.needs_totp and not force:
            print("[失败] %s 不是管理岗；如确需重置请加 --force" % username)
            return 1
        user.totp_secret = None
        RecoveryCode.query.filter_by(user_id=user.id).delete()
        db.session.commit()
        audit("reset_2fa user_id=%s role=%s operator=local-cli" % (user.id, user.role))
        print("[完成] 已重置 %s 的 TOTP 与恢复码，下次登录需重新绑定" % username)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
