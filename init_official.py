#!/usr/bin/env python
"""创建站点官方号 `admin`：密码与站主一致，两步验证独立（首登自行绑定）。

可重复执行：已存在则只补上官方号标记，不改角色与密码。
"""

import sys

from app import create_app
from app.crypto import blind_index
from app.extensions import db
from app.models import User, utcnow


def main():
    app = create_app()
    with app.app_context():
        owner = User.query.filter_by(role="owner").first()
        if owner is None:
            sys.exit("未找到站主账号，无法创建官方号")

        existing = User.find_by_username("admin")
        if existing is not None:
            existing.is_official = True
            existing.role = "contributor"
            existing.is_active = True
            db.session.commit()
            print("admin 已存在，已标记为官方号（id=%s）" % existing.id)
            return 0

        user = User(
            username="admin",
            username_bidx=blind_index("admin"),
            role="contributor",
            is_active=True,
            must_change_password=False,
            is_official=True,
            password_hash=owner.password_hash,
            created_at=utcnow(),
        )
        if User.find_by_nickname("站点官方") is None:
            user.nickname = "站点官方"
            user.nickname_bidx = blind_index("站点官方")
        db.session.add(user)
        db.session.commit()
        print("已创建官方号 admin（id=%s）：密码与站主一致，2FA 独立" % user.id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
