#!/usr/bin/env python
"""以站点官方号在公告版发一条通知（供发版时由部署脚本调用）。

用法：
    sudo -u forum ./venv/bin/python announce.py --title "版本更新：..." --body "变更说明"
"""

import argparse
import sys

from app import create_app
from app.extensions import db
from app.models import Board, Topic, User, utcnow


def main():
    parser = argparse.ArgumentParser(description="以官方号发布公告")
    parser.add_argument("--title", required=True, help="公告标题（≤120 字）")
    parser.add_argument("--body", required=True, help="公告正文（Markdown）")
    parser.add_argument("--board", default="notice", help="版块 slug，默认 notice")
    parser.add_argument("--commit", default="", help="附带提交编号，如 b0937c9")
    args = parser.parse_args()

    app = create_app()
    with app.app_context():
        official = User.query.filter_by(is_official=True).first()
        if official is None:
            sys.exit("未找到官方号，请先运行 init_official.py")
        board = Board.query.filter_by(slug=args.board).first()
        if board is None:
            sys.exit("公告版块不存在：%s" % args.board)
        title = (args.title or "").strip()[:120] or "站点公告"
        body = (args.body or "").strip() or title
        if args.commit:
            if title.startswith("版本更新："):
                title = "版本更新：%s %s" % (args.commit, title[len("版本更新："):].strip())
            else:
                title = "%s %s" % (args.commit, title)
            title = title[:120]
        topic = Topic(
            board_id=board.id,
            author_id=official.id,
            title=title,
            content=body,
            is_pinned=False,   # 只加精，不置顶
            is_digest=True,
            license="cc-by",   # 公告统一 CC BY 4.0
            created_at=utcnow(),
            last_reply_at=utcnow(),
        )
        db.session.add(topic)
        db.session.flush()
        # 新公告发布后，取消更早公告的加精（只保留最新一篇在精华区）
        Topic.query.filter(
            Topic.author_id == official.id, Topic.id != topic.id
        ).update({Topic.is_digest: False}, synchronize_session=False)
        db.session.commit()
        print("已发布公告 topic_id=%s title=%s（旧公告已取消加精）" % (topic.id, title))
    return 0


if __name__ == "__main__":
    sys.exit(main())
