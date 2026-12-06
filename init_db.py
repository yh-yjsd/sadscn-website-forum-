"""初始化：建表 + 唯一站主 + 初始版块 + 密钥自检。

用法：
    export OWNER_INIT_PASSWORD='首次登录用的强密码'
    python init_db.py
"""

import bootstrap  # noqa: F401  # 本地 .deps/ 引导（可选）
import os
import sys

from app import create_app
from app.crypto import blind_index
from app.extensions import db
from app.models import Board, User

DEFAULT_BOARDS = [
    ("综合讨论", "general", "什么都可以聊，先读置顶", 0, "member"),
    ("技术分享", "tech", "代码、工具、踩坑记录", 10, "member"),
    ("公告与反馈", "notice", "站务公告与问题反馈", 20, "member"),
    ("测试版块", "test", "仅管理员及以上可见的测试版块", 30, "admin"),
]


def main():
    app = create_app()
    with app.app_context():
        db.create_all()

        owner = User.find_by_username("owner")
        if owner is None:
            password = os.environ.get("OWNER_INIT_PASSWORD", "")
            if len(password) < 8:
                print("[失败] 请先设置 OWNER_INIT_PASSWORD（至少 8 位）", file=sys.stderr)
                return 1
            owner = User(
                username="owner",
                username_bidx=blind_index("owner"),
                role="owner",
                is_active=True,
                must_change_password=True,
            )
            owner.set_password(password)
            db.session.add(owner)
            print("[创建] 站主账号 owner（首登强制改密 → 强制绑定 TOTP）")
        else:
            print("[跳过] 站主账号已存在（id=%s）" % owner.id)

        created = 0
        for name, slug, description, order, min_role in DEFAULT_BOARDS:
            if Board.query.filter_by(slug=slug).first() is None:
                db.session.add(
                    Board(
                        name=name,
                        slug=slug,
                        description=description,
                        sort_order=order,
                        min_role=min_role,
                    )
                )
                created += 1
        db.session.commit()

        print("[完成] 数据库：%s" % app.config["DB_PATH"])
        print("[完成] 上传目录：%s" % app.config["UPLOAD_DIR"])
        print("[完成] 新建版块 %d 个" % created)
        if not os.environ.get("SMTP_HOST"):
            print("[提示] 未配置 SMTP：开号/重置将降级为“临时密码 + 首登强制改密”")
    return 0


if __name__ == "__main__":
    sys.exit(main())
