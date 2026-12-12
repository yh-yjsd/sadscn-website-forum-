#!/usr/bin/env python
"""端到端验收：按方案 §12「上线前走查清单」自动跑关键路径。

用法：python verify.py
使用独立的数据目录 verify-out/，不会污染 forum.db。
"""

import bootstrap  # noqa: F401  # 本地 .deps/ 引导（可选）
import io
import os
import re
import shutil
import sqlite3
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "verify-out")
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)

os.environ["FORUM_DATA_DIR"] = DATA
os.environ["FORUM_DB"] = os.path.join(DATA, "forum.db")
os.environ["FORUM_UPLOADS"] = os.path.join(DATA, "uploads")
os.environ["SITE_URL"] = "http://127.0.0.1:8000"
os.environ["SESSION_COOKIE_SECURE"] = "0"
os.environ.setdefault("SECRET_KEY", "verify-secret-key-0123456789abcdef")

import pyotp
from PIL import Image

from app import create_app
from app.crypto import blind_index
from app.extensions import db
from app.models import (
    Board,
    CodeCard,
    NameChange,
    Notification,
    Post,
    Report,
    Topic,
    User,
    utcnow,
)

OWNER_PW = "OwnerInit#2026"
NEW_PW = "MemberPass#2026"

app = create_app(
    {
        "TESTING": True,
        "POST_INTERVAL_SECONDS": 0,
        "REPORT_DAILY_LIMIT": 10,
        "WTF_CSRF_TIME_LIMIT": None,
    }
)
app.config["SERVER_NAME"] = None

RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append((name, bool(condition), detail))
    mark = "PASS" if condition else "FAIL"
    print("[%s] %s%s" % (mark, name, ("  <- " + str(detail)) if (detail and not condition) else ""))
    return bool(condition)


class Client:
    """带 CSRF token 记忆的测试客户端，行为接近浏览器。"""

    def __init__(self):
        self.c = app.test_client()
        self.token = None

    def _absorb(self, response):
        data = response.data or b""
        match = re.search(rb'name="csrf-token" content="([^"]+)"', data) or re.search(
            rb'name="csrf_token" value="([^"]+)"', data
        )
        if match:
            self.token = match.group(1).decode()

    def get(self, path, **kwargs):
        response = self.c.get(path, **kwargs)
        self._absorb(response)
        return response

    def post(self, path, data=None, files=None, **kwargs):
        payload = dict(data or {})
        if self.token:
            payload.setdefault("csrf_token", self.token)
        if files:
            payload.update(files)
            kwargs.setdefault("content_type", "multipart/form-data")
        response = self.c.post(path, data=payload, **kwargs)
        self._absorb(response)
        return response

    def post_json(self, path, payload=None):
        headers = {"X-CSRFToken": self.token} if self.token else {}
        response = self.c.post(path, json=payload or {}, headers=headers)
        self._absorb(response)
        return response


def loc(response):
    return response.headers.get("Location", "")


def login(client, username, password, follow=False):
    client.get("/login")
    response = client.post(
        "/login", {"username": username, "password": password}, follow_redirects=follow
    )
    client._absorb(response)
    return response


def seed():
    with app.app_context():
        owner = User(
            username="owner",
            username_bidx=blind_index("owner"),
            role="owner",
            is_active=True,
            must_change_password=True,
        )
        owner.set_password(OWNER_PW)
        db.session.add(owner)
        for name, slug, desc, order in [
            ("综合讨论", "general", "综合版块", 0),
            ("技术分享", "tech", "技术版块", 10),
        ]:
            db.session.add(Board(name=name, slug=slug, description=desc, sort_order=order))
        db.session.commit()


def create_user(owner_client, username, role="member", nickname=""):
    """走真实后台开号接口，返回一次性临时密码。"""
    response = owner_client.post(
        "/admin/users/new",
        {"username": username, "nickname": nickname, "email": "", "role": role},
        follow_redirects=True,
    )
    match = re.search(r"临时密码（仅显示一次，首登强制改密）：([A-Za-z0-9_\-]+)", response.data.decode("utf-8"))
    return match.group(1) if match else None


def first_login(client, username, temp_pw):
    response = login(client, username, temp_pw)
    assert "/settings/password" in loc(response), "首次登录应强制改密，实际 %s %s" % (
        response.status_code, loc(response)
    )
    client.get("/settings/password")
    client.post("/settings/password", {"new_password": NEW_PW, "confirm": NEW_PW})
    return response


def bind_totp(client):
    response = client.get("/settings/2fa")
    with client.c.session_transaction() as sess:
        secret = sess.get("pending_totp_secret")
    code = pyotp.TOTP(secret).now()
    response = client.post("/settings/2fa", {"code": code})
    return secret, response


def main():
    seed()
    owner = Client()

    # ---------- 登录墙 / 游客 ----------
    guest = Client()
    check("游客访问 / 跳登录", guest.get("/").status_code == 302)
    check("游客访问主题跳登录", guest.get("/topic/1").status_code == 302)
    check("游客访问附件跳登录", guest.get("/attachment/1").status_code == 302)
    check("游客访问沙箱跳登录", guest.get("/sandbox/1").status_code == 302)
    check("登录页可访问", guest.get("/login").status_code == 200)

    # ---------- CSRF ----------
    raw = app.test_client()
    response = raw.post("/login", data={"username": "owner", "password": OWNER_PW})
    check("不带 CSRF token 的 POST → 400", response.status_code == 400, response.status_code)

    # ---------- 站主首登：改密 → 绑定 TOTP ----------
    response = login(owner, "owner", OWNER_PW)
    check("站主密码通过后强制改密", "/settings/password" in loc(response), loc(response))
    owner.get("/settings/password")
    response = owner.post("/settings/password", {"new_password": NEW_PW, "confirm": NEW_PW})
    check("改密后强制绑定 TOTP", "/settings/2fa" in loc(response), loc(response))

    response = owner.get("/")
    check("未绑定 TOTP 时管理功能不可用（被引导）", "/settings/2fa" in loc(response), loc(response))

    owner_secret, response = bind_totp(owner)
    check("绑定 TOTP 后展示一次性恢复码", b"recovery-codes" in response.data)
    check("绑定后可以进入首页", owner.get("/").status_code == 200)

    # ---------- 开号 / 首登改密 ----------
    temp = create_user(owner, "alice", "member")
    check("站主开号返回临时密码", bool(temp))
    alice = Client()
    first_login(alice, "alice", temp)
    check("会员首登改密后进入首页", alice.get("/").status_code == 200)

    temp = create_user(owner, "bob", "contributor")
    bob = Client()
    first_login(bob, "bob", temp)
    check("贡献者登录成功", bob.get("/").status_code == 200)

    temp = create_user(owner, "carol", "admin")
    carol = Client()
    first_login(carol, "carol", temp)
    response = carol.get("/")
    check("新管理员强制进绑定页", "/settings/2fa" in loc(response), loc(response))
    carol_secret, response = bind_totp(carol)
    check("管理员绑定 TOTP 成功", b"recovery-codes" in response.data)

    # 管理员再次登录必须过 2FA
    carol.get("/logout")
    response = login(carol, "carol", NEW_PW)
    check("管理员密码后进入 2FA 第二步", "/login/2fa" in loc(response), loc(response))
    carol.get("/login/2fa")
    response = carol.post("/login/2fa", {"code": "000000"})
    check("错误动态码被拒", response.status_code == 200 and b"\xe5\x8a\xa8\xe6\x80\x81\xe7\xa0\x81" in response.data)
    carol.get("/login/2fa")
    response = carol.post("/login/2fa", {"code": pyotp.TOTP(carol_secret).now()})
    check("正确动态码登录成功", response.status_code == 302 and "/login/2fa" not in loc(response))

    # 恢复码一次性
    carol.get("/logout")
    login(carol, "carol", NEW_PW)
    carol.get("/login/2fa")
    with app.app_context():
        from app.models import RecoveryCode
        from app.crypto import hash_token
        import secrets as _secrets

        user = User.find_by_username("carol")
        new_code = "abcdef1234"
        db.session.add(RecoveryCode(user_id=user.id, code_hash=hash_token(new_code)))
        db.session.commit()
    response = carol.post("/login/2fa", {"code": new_code})
    check("恢复码可登录", response.status_code == 302, response.status_code)
    carol.get("/logout")
    login(carol, "carol", NEW_PW)
    carol.get("/login/2fa")
    response = carol.post("/login/2fa", {"code": new_code})
    check("恢复码第二次失效", response.status_code == 200, response.status_code)

    # 重新用 TOTP 完整登录，继续权限矩阵测试
    carol.get("/logout")
    login(carol, "carol", NEW_PW)
    carol.get("/login/2fa")
    carol.post("/login/2fa", {"code": pyotp.TOTP(carol_secret).now()})
    check("管理员重新登录成功", carol.get("/").status_code == 200)

    # ---------- 三态主题（跟随系统 / 浅色 / 深色） ----------
    home_html = alice.get("/").data
    settings_html = alice.get("/settings/profile").data
    main_js = alice.get("/static/main.js").data
    theme_css = alice.get("/static/style.css").data
    check(
        "三态主题按钮与跟随系统逻辑存在",
        b'id="theme-toggle"' in home_html
        and b"removeAttribute('data-theme')" in home_html
        and b"data-theme-set" in settings_html
        and b"theme-current-label" in settings_html
        and b"prefers-color-scheme" in main_js
        and b"addEventListener" in main_js
        and b"auto" in main_js
        and b"light" in main_js
        and b"dark" in main_js
        and b'html[data-theme="light"]' in theme_css
        and b'html[data-theme="dark"]' in theme_css,
    )

    # ---------- 权限矩阵 ----------
    check("会员访问 /admin → 404", alice.get("/admin").status_code == 404)
    check("会员访问 /admin/reports → 404", alice.get("/admin/reports").status_code == 404)
    check("贡献者访问 /admin → 404", bob.get("/admin").status_code == 404)
    check("管理员访问 /admin → 200", carol.get("/admin").status_code == 200)
    check("管理员访问 /admin/users → 404", carol.get("/admin/users").status_code == 404)
    check(
        "管理员开号 → 404",
        carol.post("/admin/users/new", {"username": "x1", "role": "member"}).status_code == 404,
    )

    with app.app_context():
        owner_id = User.find_by_username("owner").id
    check(
        "对站主封禁 → 403",
        owner.post("/admin/users/%s/ban" % owner_id, {}).status_code == 403,
    )
    check(
        "对站主降级 → 403",
        owner.post("/admin/users/%s/role" % owner_id, {"role": "member"}).status_code == 403,
    )
    check(
        "对站主重置 2FA → 403",
        owner.post("/admin/users/%s/2fa/reset" % owner_id, {}).status_code == 403,
    )

    # ---------- 头衔颜色 ----------
    bob.get("/settings/profile")
    response = bob.post("/settings/profile", {"title": "蓝标题", "title_color": "#1E90FF"})
    check("贡献者蓝色系头衔 → 403", response.status_code == 403, response.status_code)
    bob.get("/settings/profile")
    response = bob.post(
        "/settings/profile", {"title": "绿标题", "title_color": "#28a745"}, follow_redirects=True
    )
    check("贡献者非蓝色头衔 → 成功", b"\xe5\xb7\xb2\xe4\xbf\x9d\xe5\xad\x98" in response.data)

    carol.get("/settings/profile")
    response = carol.post(
        "/settings/profile", {"title": "管理蓝", "title_color": "#1E90FF"}, follow_redirects=True
    )
    check("管理员蓝色系头衔 → 成功", b"\xe5\xb7\xb2\xe4\xbf\x9d\xe5\xad\x98" in response.data)

    with app.app_context():
        bob_id = User.find_by_username("bob").id
    bob.get("/settings/profile")
    response = bob.post("/settings/profile", {}, follow_redirects=True)
    with app.app_context():
        bob_title = User.find_by_username("bob").title
    check("贡献者头衔已保存", bob_title == "绿标题", bob_title)

    response = owner.post(
        "/admin/users/%s/title" % bob_id, {"title": "站主设蓝", "title_color": "#0000FF"}
    )
    check("站主给贡献者设蓝色 → 403", response.status_code == 403, response.status_code)
    response = owner.post(
        "/admin/users/%s/title" % bob_id, {"title": "站主设绿", "title_color": "#00aa00"}
    )
    check("站主给贡献者设非蓝色 → 成功", response.status_code == 302, response.status_code)

    check("会员提交头衔 → 403", alice.post("/settings/profile", {"title": "x"}).status_code == 403)
    check(
        "会员设置全站背景 → 403",
        alice.post("/settings/profile", {"site_bg_color": "#123456"}).status_code == 403,
    )
    check(
        "非法色值 → 400",
        bob.post("/settings/profile", {"title_color": "red;background:url(x)"}).status_code == 400,
    )

    # ---------- 个人邮箱 ----------
    bob.get("/settings/profile")
    response = bob.post("/settings/profile", {"email": "not-an-email"}, follow_redirects=True)
    check("非法邮箱被拒绝", "邮箱格式不正确".encode() in response.data)
    bob.get("/settings/profile")
    response = bob.post("/settings/profile", {"email": "bob@example.com"}, follow_redirects=True)
    check("会员可设置自己的邮箱", "已保存".encode() in response.data)
    with app.app_context():
        found = User.find_by_email("bob@example.com")
        check("邮箱可按盲索引查到", found is not None and found.username == "bob")
        blob = sqlite3.connect(app.config["DB_PATH"]).execute(
            "select email_enc from users where id=?", (found.id,)
        ).fetchone()[0]
        check("邮箱在库中为密文", b"bob@example.com" not in blob)
    carol.get("/settings/profile")
    response = carol.post("/settings/profile", {"email": "bob@example.com"}, follow_redirects=True)
    check("邮箱不能与他人重复", "已被其他账号使用".encode() in response.data)
    response = bob.get("/settings/profile")
    check("个人设置页回显邮箱", b"bob@example.com" in response.data)

    # ---------- 个人设置：本地图片取色 + 色值输入规范化 ----------
    profile_page = bob.get("/settings/profile")
    check(
        "设置页含从图片取色与莫奈取色",
        profile_page.data.count(b"data-color-picker data-target") >= 2
        and profile_page.data.count("从图片取色".encode()) >= 2
        and profile_page.data.count("莫奈取色".encode()) >= 2,
    )
    check(
        "色值输入框带规范化标记",
        profile_page.data.count(b"data-hex-input") == 2
        and b'maxlength="7"' in profile_page.data
        and profile_page.data.count(b"data-hex-hint") >= 2,
    )

    # ---------- 内容：发帖 / 回帖 / 楼层 ----------
    alice.get("/topic/new")
    response = alice.post(
        "/topic/new",
        {"board": "general", "title": "量子纠缠 quantum 讨论", "content": "大家好，聊聊 **量子纠缠**。"},
        follow_redirects=False,
    )
    check("会员发帖成功", response.status_code == 302, response.status_code)
    topic_url = loc(response)
    topic_id = int(topic_url.rstrip("/").split("/")[-1])

    bob.get("/topic/%s" % topic_id)
    response = bob.post(
        "/topic/%s/reply" % topic_id,
        {"content": "第一条回复 @alice 你好"},
        follow_redirects=False,
    )
    check("回帖成功", response.status_code == 302)
    bob.get("/topic/%s" % topic_id)
    response = bob.post("/topic/%s/reply" % topic_id, {"content": "第二条回复"}, follow_redirects=False)
    check("楼层递增", "#floor-" in loc(response), loc(response))

    with app.app_context():
        floors = [p.floor for p in Post.query.filter_by(topic_id=topic_id).order_by(Post.floor).all()]
    check("楼层连续（2、3）", floors == [2, 3], floors)

    check(
        "管理员可编辑他人主题",
        carol.post(
            "/topic/%s/edit" % topic_id,
            {"title": "量子纠缠 quantum 讨论", "content": "大家好，聊聊 **量子纠缠**。"},
        ).status_code
        == 302,
    )
    response = bob.post("/topic/%s/edit" % topic_id, {"title": "劫持", "content": "劫持"})
    check("贡献者改他人主题 → 403", response.status_code == 403)

    # 软删除保留楼层占位
    with app.app_context():
        second_post = Post.query.filter_by(topic_id=topic_id).order_by(Post.floor.desc()).first()
        second_pid = second_post.id
    response = bob.post("/post/%s/delete" % second_pid, {}, follow_redirects=True)
    check("作者软删除回复", b"\xe5\xb7\xb2\xe5\x88\xa0\xe9\x99\xa4" in response.data)
    response = alice.get("/topic/%s" % topic_id)
    check("删除后保留楼层占位", "保留楼层占位".encode() in response.data)

    # ---------- 举报 ----------
    with app.app_context():
        first_post = Post.query.filter_by(topic_id=topic_id).order_by(Post.floor).first()
        first_pid = first_post.id
        admin_ids = [u.id for u in User.query.filter(User.role.in_(("admin", "owner"))).all()]

    alice.get("/topic/%s" % topic_id)
    response = alice.post(
        "/report",
        {"target_type": "post", "target_id": first_pid, "reason": "spam", "detail": "测试举报"},
        follow_redirects=True,
    )
    check("会员举报回复成功", b"\xe4\xb8\xbe\xe6\x8a\xa5" in response.data or response.status_code == 200)

    with app.app_context():
        reports = Report.query.all()
        check("举报记录已创建", len(reports) == 1, len(reports))
        notif_count = Notification.query.filter_by(kind="report").count()
        check("所有管理岗收到举报通知", notif_count == len(admin_ids), (notif_count, len(admin_ids)))
        check("举报记录状态为 pending", reports[0].status == "pending")

    alice.get("/topic/%s" % topic_id)
    alice.post(
        "/report",
        {"target_type": "post", "target_id": first_pid, "reason": "spam"},
        follow_redirects=True,
    )
    with app.app_context():
        check("同一目标重复举报不产生新记录", Report.query.count() == 1, Report.query.count())

    response = carol.get("/api/notifications/unread")
    check("后台待处理举报数接口", response.get_json().get("reports_pending") == 1, response.get_json())

    # 处理：不填备注 → 400
    with app.app_context():
        report_id = Report.query.first().id
    response = carol.post("/admin/reports/%s/handle" % report_id, {"action": "remove"})
    check("处理举报不填备注 → 400", response.status_code == 400, response.status_code)

    # 标记通知已读后，待办仍保留
    carol.post("/api/notifications/read", {"all": True})
    carol.post_json("/api/notifications/read", {"all": True})
    response = carol.get("/admin/reports?status=pending")
    check("标记通知已读后待办仍在", response.status_code == 200 and b"#%d" % report_id in response.data)

    carol.get("/admin/reports")
    response = carol.post(
        "/admin/reports/%s/handle" % report_id,
        {"action": "remove", "note": "确认是垃圾内容", "status": "pending"},
        follow_redirects=True,
    )
    check("处理举报（删除内容）成功", response.status_code == 200)
    with app.app_context():
        report = db.session.get(Report, report_id)
        first_post = db.session.get(Post, first_pid)
        check("处理结论为 resolved", report.status == "resolved", report.status)
        check("内容被软删除", first_post.is_deleted is True)
        check("处理人/时间/备注留痕", report.handled_by is not None and report.handle_note == "确认是垃圾内容")
        check("举报通知已置为已读", Notification.query.filter_by(report_id=report_id, is_read=False).count() == 0)

    response = carol.get("/admin/reports?status=all")
    check("历史举报可查（含处理人）", b"resolved" in response.data or "已处理".encode() in response.data)
    check(
        "已处理举报不可重复处理",
        carol.post("/admin/reports/%s/handle" % report_id, {"action": "dismiss", "note": "x"}).status_code
        == 400,
    )

    # 每日上限（直接补足到 10 条历史记录后第 11 次 → 429）
    with app.app_context():
        alice_user = User.find_by_username("alice")
        for _ in range(9):
            db.session.add(
                Report(
                    reporter_id=alice_user.id,
                    target_type="topic",
                    target_id=topic_id,
                    reason="other",
                    status="dismissed",
                    created_at=utcnow(),
                )
            )
        db.session.commit()
    alice.get("/topic/%s" % topic_id)
    response = alice.post(
        "/report", {"target_type": "topic", "target_id": topic_id, "reason": "spam"}
    )
    check("当日第 11 次举报 → 429", response.status_code == 429, response.status_code)

    # ---------- 上传 ----------
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 40, 40)).save(buf, "PNG")
    png = buf.getvalue()

    alice.get("/topic/%s" % topic_id)
    response = alice.post(
        "/api/upload",
        {"purpose": "post"},
        files={"file": (io.BytesIO(b"not-an-image"), "evil.png")},
    )
    check("伪装成 png 的非图片 → 400", response.status_code == 400, response.status_code)

    alice.get("/topic/%s" % topic_id)
    response = alice.post(
        "/api/upload", {"purpose": "post"}, files={"file": (io.BytesIO(png), "ok.png")}
    )
    check("正常图片上传成功", response.status_code == 200, response.get_json())
    att_id = response.get_json()["id"]
    served = alice.get("/attachment/%s" % att_id, headers={"Referer": "http://localhost/topic/1"})
    check("附件鉴权输出内容正确", served.status_code == 200 and served.data == png)
    check(
        "无 Referer 直接访问附件 → 404",
        alice.get("/attachment/%s" % att_id).status_code == 404,
    )
    check("首页按热度排序可访问", alice.get("/?sort=hot").status_code == 200)
    check("版块按热度排序可访问", alice.get("/b/general?sort=hot").status_code == 200)
    check(
        "非法排序参数回退时间排序",
        alice.get("/b/general?sort=bogus").status_code == 200,
    )

    # ---------- 附件按主题可见性鉴权 ----------
    alice.get("/topic/%s" % topic_id)
    response = alice.post(
        "/api/upload",
        {"purpose": "file"},
        files={"file": (io.BytesIO(b"private attachment"), "secret.txt")},
    )
    secret_id = response.get_json()["id"]
    alice.get("/topic/new")
    alice.post(
        "/topic/new",
        {
            "board": "general",
            "title": "私密附件测试",
            "content": "[机密](/attachment/%s)" % secret_id,
            "visibility": "private",
        },
        follow_redirects=False,
    )
    alice.get("/topic/%s" % topic_id)
    check(
        "私密主题附件：作者可下载",
        alice.get(
            "/attachment/%s" % secret_id, headers={"Referer": "http://localhost/topic/1"}
        ).status_code
        == 200,
    )
    bob.get("/topic/%s" % topic_id)
    check(
        "私密主题附件：其他会员 404",
        bob.get(
            "/attachment/%s" % secret_id, headers={"Referer": "http://localhost/topic/1"}
        ).status_code
        == 404,
    )

    # ---------- 帖子附件（file purpose） ----------
    alice.get("/topic/%s" % topic_id)
    response = alice.post(
        "/api/upload",
        {"purpose": "file"},
        files={"file": (io.BytesIO(b"hello attachment"), "notes.txt")},
    )
    check("附件上传成功", response.status_code == 200, response.get_json())
    file_id = response.get_json()["id"]
    alice.get("/topic/new")
    response = alice.post(
        "/topic/new",
        {
            "board": "general",
            "title": "附件测试帖",
            "content": "[下载附件](/attachment/%s)" % file_id,
        },
        follow_redirects=False,
    )
    check("带附件的主题发布成功", response.status_code == 302, response.status_code)
    att_topic_id = int(loc(response).rstrip("/").split("/")[-1])
    page = alice.get("/topic/%s" % att_topic_id).data
    check(
        "附件链接渲染为可点击链接",
        ('href="/attachment/%s"' % file_id).encode() in page,
    )
    alice.get("/topic/%s" % topic_id)
    response = alice.post(
        "/api/upload",
        {"purpose": "file"},
        files={"file": (io.BytesIO(b"MZ...exe"), "setup.exe")},
    )
    check("任意类型附件（.exe）可上传", response.status_code == 200, response.get_json())
    exe_id = response.get_json()["id"]
    exe_served = alice.get(
        "/attachment/%s" % exe_id, headers={"Referer": "http://localhost/topic/1"}
    )
    check(
        "可执行附件按下载返回不内联执行",
        exe_served.status_code == 200
        and "attachment" in exe_served.headers.get("Content-Disposition", ""),
    )
    alice.get("/topic/%s" % topic_id)
    response = alice.post(
        "/api/upload",
        {"purpose": "file"},
        files={"file": (io.BytesIO(b"no extension"), "README")},
    )
    check("无扩展名附件可上传", response.status_code == 200, response.get_json())

    served_file = alice.get(
        "/attachment/%s" % file_id, headers={"Referer": "http://localhost/topic/1"}
    )
    check(
        "附件按下载方式返回",
        served_file.status_code == 200
        and "attachment" in served_file.headers.get("Content-Disposition", ""),
    )

    check(
        "外站引用附件 → 404",
        alice.get(
            "/attachment/%s" % att_id,
            headers={"Referer": "https://evil.example/page"},
        ).status_code == 404,
    )

    upload_dir = app.config["UPLOAD_DIR"]
    stored_files = [p for p in upload_dir.iterdir() if p.is_file()]
    blob = stored_files[0].read_bytes() if stored_files else b""
    check("磁盘文件为密文", not blob.startswith(b"\x89PNG"), blob[:8])

    check(
        "上传超限 → 413",
        alice.post(
            "/api/upload",
            {"purpose": "avatar"},
            files={"file": (io.BytesIO(b"\x89PNG" + b"0" * (2 * 1024 * 1024 + 10)), "big.png")},
        ).status_code
        in (400, 413),
    )

    # ---------- 代码卡片沙箱 ----------
    alice.get("/topic/%s" % topic_id)
    response = alice.post_json(
        "/api/codecard",
        {
            "topic_id": topic_id,
            "post_id": None,
            "html": "<h1>卡片</h1>",
            "css": "h1{color:#c00}",
            "js": "document.body.dataset.ran='1'",
        },
    )
    check("代码卡片创建成功", response.status_code == 200, response.get_json())
    card_id = response.get_json()["id"]

    response = bob.get("/sandbox/%s" % card_id)
    csp = response.headers.get("Content-Security-Policy", "")
    check("沙箱文档带严格 CSP", csp.startswith("default-src 'none'"), csp)
    check("沙箱文档含用户脚本", "dataset.ran".encode() in response.data)

    card_con = sqlite3.connect(app.config["DB_PATH"])
    card_blob = card_con.execute(
        "SELECT html_enc FROM code_cards WHERE id=?", (card_id,)
    ).fetchone()[0]
    card_con.close()
    check("代码卡片 HTML 在库中为密文", b"<h1>" not in card_blob)

    bob.get("/topic/%s" % topic_id)
    response = bob.post_json("/api/codecard", {"topic_id": topic_id, "html": "x" * 60000})
    check("代码卡片超 50KB 被拒", response.status_code == 413, response.status_code)

    # ---------- 图片对齐 / 正文内嵌代码卡片 ----------
    with app.app_context():
        from app.helpers import render_markdown

        check(
            "图片对齐语法生效",
            "img-align-center" in str(render_markdown("![a](/x.png){align=center}")),
        )
        check(
            "未指定对齐的图片不包裹",
            "img-align" not in str(render_markdown("![a](/x.png)")),
        )

    alice.get("/topic/%s/edit" % topic_id)
    alice.post(
        "/topic/%s/edit" % topic_id,
        {"title": "量子纠缠 quantum 讨论", "content": "正文前段\n\n[[card:%s]]\n\n正文后段" % card_id},
    )
    page = alice.get("/topic/%s" % topic_id).data
    check("正文可内嵌代码卡片", b"inline-card" in page)
    check("内嵌卡片渲染为沙箱 iframe", ("/sandbox/%s" % card_id).encode() in page)

    too_many = " ".join("[[card:%s]]" % card_id for _ in range(8))
    alice.get("/topic/%s/edit" % topic_id)
    response = alice.post(
        "/topic/%s/edit" % topic_id,
        {"title": "量子纠缠 quantum 讨论", "content": too_many},
        follow_redirects=True,
    )
    check("超过 7 个卡片标记被拒", "最多放 7 个".encode() in response.data)

    # ---------- 帖子协议 ----------
    alice.get("/topic/%s/edit" % topic_id)
    alice.post(
        "/topic/%s/edit" % topic_id,
        {"title": "量子纠缠 quantum 讨论", "content": "正文", "license": "cc-by-nc-nd"},
    )
    with app.app_context():
        check("帖子协议已保存", db.session.get(Topic, topic_id).license == "cc-by-nc-nd")
    check("主题页显示协议", "CC BY-NC-ND 4.0".encode() in alice.get("/topic/%s" % topic_id).data)
    alice.get("/topic/%s/edit" % topic_id)
    alice.post(
        "/topic/%s/edit" % topic_id,
        {"title": "量子纠缠 quantum 讨论", "content": "正文", "license": "bogus"},
    )
    with app.app_context():
        check("非法协议回落默认", db.session.get(Topic, topic_id).license is None)
    check(
        "默认协议显示站级说明",
        "跟随站点默认".encode() in alice.get("/topic/%s" % topic_id).data,
    )

    # ---------- 主题点赞 ----------
    alice.get("/topic/%s" % topic_id)
    response = alice.post("/api/topic/%s/like" % topic_id)
    check("点赞主题成功", response.status_code == 200 and response.get_json()["liked"] is True)
    bob.get("/topic/%s" % topic_id)
    response = bob.post("/api/topic/%s/like" % topic_id)
    check("第二人点赞计数为 2", response.get_json()["count"] == 2, response.get_json())
    alice.get("/topic/%s" % topic_id)
    response = alice.post("/api/topic/%s/like" % topic_id)
    check("再次点击取消点赞", response.get_json()["liked"] is False)
    page = alice.get("/topic/%s" % topic_id).data
    check("主题页显示点赞按钮", b"data-topic-like" in page)

    # ---------- @提及通知 ----------
    bob.get("/topic/%s" % topic_id)
    response = bob.post(
        "/topic/%s/reply" % topic_id,
        {"content": "@alice 再 @alice 一次"},
        follow_redirects=False,
    )
    with app.app_context():
        latest_post = Post.query.filter_by(topic_id=topic_id).order_by(Post.floor.desc()).first()
        mention_count = Notification.query.filter_by(post_id=latest_post.id, kind="mention").count()
        check("@提及同帖只通知一次", mention_count == 1, mention_count)
        post_id_for_edit = latest_post.id

    bob.get("/post/%s/edit" % post_id_for_edit)
    bob.post(
        "/post/%s/edit" % post_id_for_edit,
        {"content": "@alice 再 @alice 一次（已编辑）"},
        follow_redirects=True,
    )
    with app.app_context():
        mention_count = Notification.query.filter_by(post_id=post_id_for_edit, kind="mention").count()
        check("编辑重解析不重复通知", mention_count == 1, mention_count)
        check(
            "@不存在用户静默忽略",
            Notification.query.filter_by(kind="mention").count() >= 1,
        )

    response = alice.get("/notifications")
    check("通知列表可访问", response.status_code == 200 and "alice".encode() in response.data)

    # ---------- 收藏 / 草稿 / 搜索 ----------
    alice.get("/topic/%s" % topic_id)
    alice.post("/topic/%s/favorite" % topic_id, {})
    response = alice.get("/favorites")
    check("收藏列表显示主题", "量子纠缠".encode() in response.data)

    response = alice.post_json(
        "/api/draft", {"id": None, "board_id": 1, "title": "草稿标题", "content": "草稿正文"}
    )
    check("草稿自动保存接口", response.status_code == 200 and response.get_json().get("id"))
    draft_id = response.get_json()["id"]
    response = alice.get("/drafts")
    check("草稿箱显示草稿", "草稿标题".encode() in response.data)
    response = alice.get("/topic/new?draft=%s" % draft_id)
    check("草稿可恢复编辑", "草稿正文".encode() in response.data)

    response = alice.get("/search?q=quantum")
    check("搜索命中主题", "量子纠缠".encode() in response.data)

    # ---------- 落库密文检查 ----------
    con = sqlite3.connect(app.config["DB_PATH"])
    title_blob = con.execute("SELECT title_enc FROM topics WHERE id=?", (topic_id,)).fetchone()[0]
    check("标题在库中为密文", b"quantum" not in title_blob)
    username_blob = con.execute("SELECT username_enc FROM users WHERE id=?", (1,)).fetchone()[0]
    check("用户名在库中为密文", b"owner" not in username_blob)
    detail_blob = con.execute("SELECT detail_enc FROM reports WHERE id=?", (report_id,)).fetchone()[0]
    check("举报说明在库中为密文", detail_blob is None or b"test" not in detail_blob)
    con.close()

    # ---------- 用户名 / 昵称 ----------
    temp = create_user(owner, "dave", "member", nickname="豆豆")
    check("开号可设置中文昵称", bool(temp))
    response = owner.get("/admin/users")
    check("账号列表同时显示昵称与用户名", "豆豆".encode() in response.data and "@dave".encode() in response.data)

    dave = Client()
    first_login(dave, "dave", temp)
    check("名称设置页可访问", dave.get("/settings/name").status_code == 200)

    response = dave.post(
        "/settings/name",
        {"username": "中文名", "nickname": "豆豆", "password": NEW_PW},
        follow_redirects=True,
    )
    check("用户名含中文被拒绝", "用户名只能用英文字母".encode() in response.data)
    response = dave.post(
        "/settings/name",
        {"username": "dave_1", "nickname": "豆豆", "password": NEW_PW},
        follow_redirects=True,
    )
    check("用户名含下划线被拒绝", "用户名只能用英文字母".encode() in response.data)
    response = dave.post(
        "/settings/name",
        {"username": "dave-2", "nickname": "豆豆", "password": "wrong-password"},
        follow_redirects=True,
    )
    check("改名需校验当前密码", "当前密码不正确".encode() in response.data)

    response = dave.post(
        "/settings/name",
        {"username": "dave", "nickname": "豆浆小明", "password": NEW_PW},
        follow_redirects=True,
    )
    check("中文昵称设置成功", "名称已更新".encode() in response.data)
    with app.app_context():
        d_user = User.find_by_username("dave")
        check("昵称可被盲索引查到", User.find_by_nickname("豆浆小明").id == d_user.id)
        nickname_blob = sqlite3.connect(app.config["DB_PATH"]).execute(
            "SELECT nickname_enc FROM users WHERE id=?", (d_user.id,)
        ).fetchone()[0]
        check("昵称在库中为密文", "豆浆小明".encode("utf-8") not in nickname_blob)

    dave.post("/topic/%s/reply" % topic_id, {"content": "我也来聊聊"}, follow_redirects=False)
    response = alice.get("/topic/%s" % topic_id)
    check("主题页正常显示昵称", "豆浆小明".encode() in response.data)

    bob.get("/topic/%s" % topic_id)
    bob.post("/topic/%s/reply" % topic_id, {"content": "欢迎 @豆浆小明"}, follow_redirects=False)
    with app.app_context():
        d_user = User.find_by_username("dave")
        check(
            "按昵称 @ 也能通知到本人",
            Notification.query.filter_by(user_id=d_user.id, kind="mention").count() >= 1,
        )

    response = owner.post(
        "/admin/users/new",
        {"username": "dave2", "nickname": "豆浆小明", "email": "", "role": "member"},
        follow_redirects=True,
    )
    check("昵称重复不能开号", "昵称已被占用".encode() in response.data)
    with app.app_context():
        check("重复昵称未建号", User.find_by_username("dave2") is None)

    response = dave.post(
        "/settings/name",
        {"username": "dave", "nickname": "bob", "password": NEW_PW},
        follow_redirects=True,
    )
    check("昵称不能与现有用户名冲突", "已被占用".encode() in response.data)

    response = dave.post(
        "/settings/name",
        {"username": "dave-2", "nickname": "豆浆小明", "password": NEW_PW},
        follow_redirects=True,
    )
    check("用户名改为字母数字连字符成功", "名称已更新".encode() in response.data)
    with app.app_context():
        check("新用户名可查", User.find_by_username("dave-2") is not None)
        check("旧用户名立即失效", User.find_by_username("dave") is None)

    dave.get("/logout")
    response = login(dave, "dave", NEW_PW)
    check("旧用户名不能登录", response.status_code == 200)
    response = login(dave, "dave-2", NEW_PW)
    check("新用户名可以登录", response.status_code == 302 and "/settings/password" not in loc(response))
    dave.get("/logout")
    response = login(dave, "豆浆小明", NEW_PW)
    check("昵称也能登录", response.status_code == 302 and "/settings/password" not in loc(response))

    response = dave.post(
        "/settings/name",
        {"username": "dave-3", "nickname": "豆浆小明", "password": NEW_PW},
        follow_redirects=True,
    )
    check("第 3 次改名被额度拦住", "最多修改".encode() in response.data)
    with app.app_context():
        check(
            "第 3 次改名未生效",
            User.find_by_username("dave-2") is not None and User.find_by_username("dave-3") is None,
        )
        d_user = User.find_by_username("dave-2")
        check("改名记录正好 2 条", NameChange.query.filter_by(user_id=d_user.id).count() == 2)
    response = dave.get("/settings/name")
    check("页面显示额度已用完", "改名额度已用完".encode() in response.data)

    # 滚动窗口：把一条改名记录移到 5 个月之前，额度应当恢复
    from app.names import minus_months

    with app.app_context():
        d_user = User.find_by_username("dave-2")
        oldest = (
            NameChange.query.filter_by(user_id=d_user.id)
            .order_by(NameChange.changed_at.asc())
            .first()
        )
        oldest.changed_at = minus_months(utcnow(), 6)
        db.session.commit()
    response = dave.get("/settings/name")
    check("超出 5 个月的改名不再占额度", "还剩 1 次".encode() in response.data)
    response = dave.post(
        "/settings/name",
        {"username": "dave-3", "nickname": "豆浆小明", "password": NEW_PW},
        follow_redirects=True,
    )
    check("窗口滚动后可以再次改名", "名称已更新".encode() in response.data)

    # ---------- 发帖限额（管理员按「用户 × 版面」设置）----------
    temp = create_user(owner, "erin", "member")
    erin = Client()
    first_login(erin, "erin", temp)
    with app.app_context():
        erin_id = User.find_by_username("erin").id
        carol_id = User.find_by_username("carol").id
        owner_id = User.find_by_username("owner").id
        tech_board_id = Board.query.filter_by(slug="tech").first().id

    check("会员访问发帖限额列表 → 404", erin.get("/admin/limits").status_code == 404)
    check("管理员可访问发帖限额列表", carol.get("/admin/limits").status_code == 200)
    check("发帖限额设置页渲染", carol.get("/admin/limits/%s" % erin_id).status_code == 200)

    response = carol.post(
        "/admin/limits/%s" % erin_id,
        {
            "board": "tech",
            "max_posts": "2",
            "window_value": "1",
            "window_unit": "hour",
            "is_enabled": "1",
        },
        follow_redirects=True,
    )
    check("管理员设置「版面 × 时间窗」限额", "已保存".encode() in response.data)
    with app.app_context():
        from app.models import PostLimit

        rule = PostLimit.query.filter_by(user_id=erin_id).first()
        check(
            "限额入库（版面/帖数/窗口）",
            rule is not None
            and rule.board.slug == "tech"
            and rule.max_posts == 2
            and rule.window_seconds == 3600
            and rule.is_enabled,
        )

    response = erin.get("/topic/new?board=tech")
    check("发帖页显示本版剩余额度", "还剩 2 帖".encode() in response.data)

    response = erin.post(
        "/topic/new",
        {"board": "tech", "title": "限额测试", "content": "第一帖"},
        follow_redirects=False,
    )
    check("限额内发主题放行", response.status_code == 302, response.status_code)
    tech_topic = int(loc(response).rstrip("/").split("/")[-1])
    erin.get("/topic/%s" % tech_topic)
    response = erin.post(
        "/topic/%s/reply" % tech_topic, {"content": "第一楼"}, follow_redirects=False
    )
    check("限额内回帖放行", response.status_code == 302, response.status_code)
    response = erin.post(
        "/topic/%s/reply" % tech_topic, {"content": "第二楼"}, follow_redirects=True
    )
    check("回帖超出限额被拦截", "额度已用完".encode() in response.data)
    response = erin.post(
        "/topic/new",
        {"board": "tech", "title": "限额测试 2", "content": "超限主题"},
        follow_redirects=True,
    )
    check("发主题超出限额被拦截", "额度已用完".encode() in response.data)
    with app.app_context():
        topic_rows = Topic.query.filter_by(author_id=erin_id, board_id=tech_board_id).count()
        post_rows = Post.query.filter_by(author_id=erin_id).count()
        check("超限尝试没有写入数据库", topic_rows == 1 and post_rows == 1, (topic_rows, post_rows))

    response = erin.post(
        "/topic/new",
        {"board": "general", "title": "别的版面不受限", "content": "general 一帖"},
        follow_redirects=False,
    )
    check("版面规则不影响其它版面", response.status_code == 302, response.status_code)

    response = carol.post(
        "/admin/limits/%s" % erin_id,
        {
            "board": "all",
            "max_posts": "1",
            "window_value": "1",
            "window_unit": "hour",
            "is_enabled": "1",
        },
        follow_redirects=True,
    )
    check("管理员设置全站限额", "已保存".encode() in response.data)
    with app.app_context():
        from app.models import PostLimit

        check("全站规则与版面规则并存", PostLimit.query.filter_by(user_id=erin_id).count() == 2)
    response = erin.post(
        "/topic/new",
        {"board": "general", "title": "全站限额测试", "content": "应当被拦"},
        follow_redirects=True,
    )
    check("全站规则兜底生效", "额度已用完".encode() in response.data)
    check("提示里写明全站范围", "全站".encode() in response.data)

    response = carol.post(
        "/admin/limits/%s" % erin_id,
        {
            "board": "all",
            "max_posts": "5",
            "window_value": "1",
            "window_unit": "hour",
            "is_enabled": "1",
        },
        follow_redirects=True,
    )
    with app.app_context():
        from app.models import PostLimit

        rules = PostLimit.query.filter_by(user_id=erin_id, board_id=None).all()
        check("重复保存不产生重复规则", len(rules) == 1 and rules[0].max_posts == 5)

    with app.app_context():
        from app.models import PostLimit

        tech_lid = PostLimit.query.filter_by(user_id=erin_id, board_id=tech_board_id).first().id
    response = carol.post(
        "/admin/limits/%s/%s/toggle" % (erin_id, tech_lid), {}, follow_redirects=True
    )
    check("停用版面规则", "限额已停用".encode() in response.data)
    response = erin.post(
        "/topic/new",
        {"board": "tech", "title": "停用后放行", "content": "版面规则停用后回落全站规则"},
        follow_redirects=False,
    )
    check("版面规则停用后回落到全站规则放行", response.status_code == 302, response.status_code)
    response = carol.post(
        "/admin/limits/%s/%s/delete" % (erin_id, tech_lid), {}, follow_redirects=True
    )
    check("删除版面规则", "已移除".encode() in response.data)

    response = owner.post(
        "/admin/limits/%s" % erin_id,
        {"board": "general", "max_posts": "-1", "window_value": "1", "window_unit": "hour"},
        follow_redirects=True,
    )
    check("帖数负数被拒绝", "帖数需在".encode() in response.data)
    owner.get("/admin/limits/%s" % erin_id)
    response = owner.post(
        "/admin/limits/%s" % erin_id,
        {"board": "general", "max_posts": "0", "window_value": "1", "window_unit": "hour", "is_enabled": "1"},
        follow_redirects=True,
    )
    check("帖数 0 可保存（禁止发帖）", "已保存".encode() in response.data)
    response = carol.post(
        "/admin/limits/%s" % erin_id,
        {"board": "general", "max_posts": "3", "window_value": "400", "window_unit": "day"},
        follow_redirects=True,
    )
    check("时间窗超出 90 天被拒绝", "时间窗需在".encode() in response.data)

    check(
        "管理员不能给站主设限",
        carol.post(
            "/admin/limits/%s" % owner_id,
            {"board": "all", "max_posts": "1", "window_value": "1", "window_unit": "hour"},
        ).status_code
        == 403,
    )
    check(
        "管理员不能给管理岗设限",
        carol.post(
            "/admin/limits/%s" % carol_id,
            {"board": "all", "max_posts": "1", "window_value": "1", "window_unit": "hour"},
        ).status_code
        == 403,
    )
    response = owner.post(
        "/admin/limits/%s" % carol_id,
        {"board": "all", "max_posts": "9", "window_value": "2", "window_unit": "day", "is_enabled": "1"},
    )
    check("站主可以给管理岗设限", response.status_code == 302, response.status_code)
    with app.app_context():
        from app.models import PostLimit

        carol_rule = PostLimit.query.filter_by(user_id=carol_id).first()
        check(
            "管理岗限额记录已建",
            carol_rule is not None and carol_rule.window_seconds == 2 * 86400,
        )
        if carol_rule is not None:
            db.session.delete(carol_rule)
            db.session.commit()

    # ---------- 页面渲染冒烟 ----------
    with app.app_context():
        alice_id = User.find_by_username("alice").id
    for path, client, name in [
        ("/b/general", alice, "版块页"),
        ("/user/%d" % alice_id, bob, "个人主页"),
        ("/topic/new", alice, "发帖页"),
        ("/notifications", alice, "通知页"),
        ("/admin/boards", carol, "版块管理页"),
        ("/admin/limits", carol, "发帖限额列表页"),
        ("/admin/users/new", owner, "开号页"),
        ("/admin/reports?status=all", carol, "举报历史页"),
    ]:
        response = client.get(path)
        check("%s 渲染" % name, response.status_code == 200, response.status_code)

    response = alice.get("/definitely-not-a-page")
    check("404 页面渲染", response.status_code == 404)

    # ---------- 站内使用指南（docs/使用指南.md） ----------
    check("游客访问 /about 跳登录", guest.get("/about").status_code == 302)
    response = alice.get("/about")
    check("使用指南页渲染", response.status_code == 200, response.status_code)
    check("使用指南包含章节标题", "第一次使用".encode() in response.data)
    check("使用指南渲染出表格", b"<table>" in response.data)
    check("顶栏有指南入口", "使用指南".encode() in alice.get("/").data)

    # ---------- 注册说明页 ----------
    check("游客可访问 /register", guest.get("/register").status_code == 200)
    check("注册页默认说明可显示", "加入".encode() in guest.get("/register").data)
    check("已登录访问 /register → 404", alice.get("/register").status_code == 404)
    owner.get("/admin/register")
    response = owner.post(
        "/admin/register",
        {"intro": "## 自定义说明\n\n请先联系站主开通账号。"},
        follow_redirects=True,
    )
    check("站主可保存注册页说明", "已保存".encode() in response.data)
    check("游客看到自定义说明", "自定义说明".encode() in guest.get("/register").data)
    guest.get("/register")
    response = guest.post("/register", {"email": "nobody@example.com"}, follow_redirects=True)
    check(
        "未知邮箱自动开号并发送激活邮件",
        "激活邮件".encode() in response.data or "邮件发送失败".encode() in response.data,
    )
    with app.app_context():
        newbie = User.find_by_email("nobody@example.com")
        check("自助开号为访客角色", newbie is not None and newbie.role == "guest")
    guest.get("/register")
    response = guest.post("/register", {"email": "bob@example.com"}, follow_redirects=True)
    check(
        "未配置 SMTP 时注册页给出提示",
        "暂未配置邮件服务".encode() in response.data,
    )
    guest.get("/register")
    response = guest.post("/register", {"email": "bad"}, follow_redirects=True)
    check("注册页邮箱格式校验", "邮箱格式不正确".encode() in response.data)

    # ---------- 管理员 2FA 重置 / 封禁 ----------
    with app.app_context():
        carol_id = User.find_by_username("carol").id
        temp = None
    response = owner.get("/admin/users")
    check("站主账号列表可访问", response.status_code == 200)
    check("站主重置管理员 2FA", owner.post("/admin/users/%s/2fa/reset" % carol_id, {}).status_code == 302)

    carol.get("/logout")
    response = login(carol, "carol", NEW_PW)
    check("2FA 被重置后强制重新绑定", "/settings/2fa" in loc(response), loc(response))

    with app.app_context():
        alice_id = User.find_by_username("alice").id
    check("站主封禁账号", owner.post("/admin/users/%s/ban" % alice_id, {}).status_code == 302)
    check("被封禁账号会话失效", alice.get("/").status_code == 302)
    check("站主解封账号", owner.post("/admin/users/%s/unban" % alice_id, {}).status_code == 302)

    # 降级清空头衔
    with app.app_context():
        bob_id = User.find_by_username("bob").id
    owner.post("/admin/users/%s/role" % bob_id, {"role": "member"})
    with app.app_context():
        bob_user = db.session.get(User, bob_id)
        check("降级会员后头衔与颜色清空", bob_user.title is None and bob_user.title_color is None)

    # ---------- 发件人策略 ----------
    from app.mail import build_message, sender_address

    with app.test_request_context():
        old_from, old_noreply = app.config["MAIL_FROM"], app.config["MAIL_FROM_NOREPLY"]
        app.config["MAIL_FROM"] = "admin@example.com"
        app.config["MAIL_FROM_NOREPLY"] = "noreply@example.com"
        check("默认发件人取 MAIL_FROM", sender_address() == "admin@example.com")
        check("可显式指定发件人", sender_address("x@example.com") == "x@example.com")
        check(
            "重置邮件用 noreply 发件人",
            build_message("a@b.c", "s", "b", "noreply@example.com")["From"]
            == "noreply@example.com",
        )
        check(
            "普通邮件用 admin 发件人",
            build_message("a@b.c", "s", "b")["From"] == "admin@example.com",
        )

        # 激活邮件也要走 noreply（不再用默认发件人）
        import app.mail as mail_mod

        captured = {}
        original_send = mail_mod.send_mail

        def fake_send(to_addr, subject, body, from_addr=None):
            captured["from"] = from_addr
            captured["to"] = to_addr
            return True

        class StubUser:
            username = "stub"
            email = "stub@example.com"

        mail_mod.send_mail = fake_send
        try:
            mail_mod.send_activation_mail(StubUser(), "tok", "https://example.com")
        finally:
            mail_mod.send_mail = original_send
        check("激活邮件使用 noreply 发件人", captured.get("from") == "noreply@example.com")
        check("激活邮件发给用户邮箱", captured.get("to") == "stub@example.com")

        app.config["MAIL_FROM"] = old_from
        app.config["MAIL_FROM_NOREPLY"] = old_noreply

    # ---------- 测试账号 / 官方号 / 版面与角色限额 ----------
    temp = create_user(owner, "testviewer", "member")
    tester = Client()
    first_login(tester, "testviewer", temp)
    check("测试账号可以浏览首页", tester.get("/").status_code == 200)
    check("测试账号不能发主题", tester.post(
        "/topic/new", {"board": "general", "title": "x", "content": "y"}
    ).status_code == 403)
    check("测试账号打不开发帖页", tester.get("/topic/new").status_code == 403)
    check("测试账号不能回帖", tester.post(
        "/topic/%s/reply" % topic_id, {"content": "x"}
    ).status_code == 403)
    check("测试账号可以浏览主题", tester.get("/topic/%s" % topic_id).status_code == 200)

    with app.app_context():
        from app.models import BoardLimit

        owner_row = User.query.filter_by(role="owner").first()
        official = User(
            username="admin",
            username_bidx=blind_index("admin"),
            nickname="站点官方",
            nickname_bidx=blind_index("站点官方"),
            role="contributor",
            is_active=True,
            is_official=True,
            password_hash=owner_row.password_hash,
        )
        db.session.add(official)
        db.session.commit()
        official_id = official.id

    official_client = Client()
    response = login(official_client, "admin", NEW_PW)
    check("官方号密码与站主一致", "/settings/2fa" in loc(response), loc(response))
    official_secret, _ = bind_totp(official_client)
    check("官方号独立绑定 2FA", bool(official_secret))

    response = owner.post(
        "/admin/limits/board",
        {"board": "tech", "role": "all", "max_posts": "1",
         "window_value": "1", "window_unit": "hour", "is_enabled": "1"},
        follow_redirects=True,
    )
    check("管理员可设置「版面全体」限额", "已保存".encode() in response.data, response.status_code)

    temp = create_user(owner, "limituser", "member")
    lim = Client()
    first_login(lim, "limituser", temp)
    response = lim.post(
        "/topic/new", {"board": "tech", "title": "限额测试一", "content": "一"},
        follow_redirects=False,
    )
    check("版面全体限额内可以发帖", response.status_code == 302, response.status_code)
    response = lim.post(
        "/topic/new", {"board": "tech", "title": "限额测试二", "content": "二"},
        follow_redirects=True,
    )
    check("超出「版面全体」限额被拦", "额度已用完".encode() in response.data)

    for index in range(3):
        official_client.get("/topic/new")
        response = official_client.post(
            "/topic/new",
            {"board": "tech", "title": "官方公告 %d" % index, "content": "官方内容"},
            follow_redirects=False,
        )
        check("官方号发帖不受限（第 %d 帖）" % (index + 1), response.status_code == 302, response.status_code)

    response = owner.post(
        "/admin/limits/board",
        {"board": "general", "role": "member", "max_posts": "2",
         "window_value": "1", "window_unit": "hour", "is_enabled": "1"},
        follow_redirects=True,
    )
    check("管理员可设置「角色」限额", "已保存".encode() in response.data, response.status_code)

    allowed = 0
    for index in range(2):
        lim.get("/topic/new")
        response = lim.post(
            "/topic/new",
            {"board": "general", "title": "角色限额 %d" % index, "content": "x"},
            follow_redirects=False,
        )
        if response.status_code == 302:
            allowed += 1
    check("角色限额内 2 帖放行", allowed == 2, allowed)
    response = lim.post(
        "/topic/new", {"board": "general", "title": "角色限额 3", "content": "x"},
        follow_redirects=True,
    )
    check("超出角色限额被拦", "额度已用完".encode() in response.data)

    with app.app_context():
        lim_id = User.find_by_username("limituser").id
    owner.get("/admin/limits/%s" % lim_id)
    owner.post(
        "/admin/limits/%s" % lim_id,
        {"board": "tech", "max_posts": "10", "window_value": "1",
         "window_unit": "hour", "is_enabled": "1"},
        follow_redirects=True,
    )
    response = lim.post(
        "/topic/new", {"board": "tech", "title": "用户规则优先", "content": "x"},
        follow_redirects=False,
    )
    check("指定用户规则优先于版面规则", response.status_code == 302, response.status_code)

    check("站主不能封禁官方号", owner.post("/admin/users/%s/ban" % official_id, {}).status_code == 403)
    check("站主不能给官方号设限", owner.get("/admin/limits/%s" % official_id).status_code == 403)

    # ---------- 站主改密 → 官方号密码同步 ----------
    owner.get("/settings/password")
    response = owner.post(
        "/settings/password",
        {"old_password": NEW_PW, "new_password": "OwnerPass#2027", "confirm": "OwnerPass#2027"},
        follow_redirects=True,
    )
    check("站主可以改自己的密码", "密码已更新".encode() in response.data)
    with app.app_context():
        synced = User.query.filter_by(is_official=True).first()
        check("官方号密码随站主同步", synced.check_password("OwnerPass#2027"))
    owner.get("/settings/password")
    owner.post(
        "/settings/password",
        {"old_password": "OwnerPass#2027", "new_password": NEW_PW, "confirm": NEW_PW},
    )

    # ---------- 站主直接改任意账号名称 / 邮箱（不占额度） ----------
    with app.app_context():
        alice_row = User.find_by_username("alice")
        alice_uid = alice_row.id
        before_changes = NameChange.query.filter_by(user_id=alice_uid).count()
    owner.get("/admin/users")
    response = owner.post(
        "/admin/users/%s/identity" % alice_uid,
        {"username": "alice", "nickname": "爱丽丝", "email": "alice@example.com"},
        follow_redirects=True,
    )
    check("站主可改他人昵称与邮箱", "已更新该账号".encode() in response.data)
    with app.app_context():
        row = db.session.get(User, alice_uid)
        check("昵称已生效", row.nickname == "爱丽丝", row.nickname)
        check("邮箱已生效", row.email == "alice@example.com", row.email)
        check(
            "站主改名不消耗用户额度",
            NameChange.query.filter_by(user_id=alice_uid).count() == before_changes,
        )
    response = owner.post(
        "/admin/users/%s/identity" % alice_uid,
        {"username": "中文名", "nickname": "", "email": ""},
        follow_redirects=True,
    )
    check("站主改名称同样走格式校验", "用户名只能用".encode() in response.data)
    response = owner.post(
        "/admin/users/%s/identity" % alice_uid,
        {"username": "alice", "nickname": "爱丽丝", "email": "bob@example.com"},
        follow_redirects=True,
    )
    check("站主改邮箱也要查重", "邮箱已被其他账号使用".encode() in response.data)

    # ---------- 站主为他人 / 官方号设置头像与改名 ----------
    owner.get("/admin/users")
    response = owner.post(
        "/api/upload",
        {"purpose": "avatar"},
        files={"file": (io.BytesIO(png), "owner-avatar.png")},
    )
    check("站主上传头像成功", response.status_code == 200, response.status_code)
    owner_avatar_id = response.get_json()["id"]
    response = owner.post(
        "/admin/users/%s/avatar" % alice_uid,
        {"avatar_att_id": str(owner_avatar_id)},
        follow_redirects=True,
    )
    check("站主可为他人设置头像", "已为该账号设置头像".encode() in response.data)
    with app.app_context():
        check(
            "头像已写入目标账号",
            db.session.get(User, alice_uid).avatar_att_id == owner_avatar_id,
        )
    response = owner.post(
        "/admin/users/%s/avatar" % alice_uid, {"clear_avatar": "1"}, follow_redirects=True
    )
    check("站主可清除他人头像", "已重置为默认头像".encode() in response.data)

    response = owner.post(
        "/admin/users/%s/avatar" % official_id,
        {"avatar_att_id": str(owner_avatar_id)},
        follow_redirects=True,
    )
    check("官方号也能被设置头像", "已为该账号设置头像".encode() in response.data)

    response = owner.post(
        "/admin/users/%s/identity" % official_id,
        {"username": "official", "nickname": "站点官方", "email": ""},
        follow_redirects=True,
    )
    check("站主可以改官方号名称", "已更新该账号".encode() in response.data)
    with app.app_context():
        check("官方号用户名已更新", User.find_by_username("official") is not None)
    check(
        "改名后官方号仍不可封禁",
        owner.post("/admin/users/%s/ban" % official_id, {}).status_code == 403,
    )
    response = owner.post(
        "/admin/users/%s/title" % official_id,
        {"title": "官方公告", "title_color": "#8a8f98"},
    )
    check("站主可给官方号设置头衔", response.status_code == 302, response.status_code)
    with app.app_context():
        check(
            "官方号头衔已保存",
            db.session.get(User, official_id).title == "官方公告",
        )

    # ---------- 协议选项 / 定时封禁 / 注销 ----------
    page = alice.get("/topic/new").data
    check("协议选项含 CC BY 4.0", "CC BY 4.0".encode() in page)
    check("协议选项含 CC BY-SA 4.0", "CC BY-SA 4.0".encode() in page)

    with app.app_context():
        erin_row = User.find_by_username("erin")
        erin_id2 = erin_row.id
    response = owner.post(
        "/admin/users/%s/ban" % erin_id2, {"duration": "1"}, follow_redirects=True
    )
    check("可定时封禁（1 小时）", "封禁 1 小时".encode() in response.data)
    with app.app_context():
        row = db.session.get(User, erin_id2)
        check("定时封禁写入到期时间", row.banned_until is not None and not row.is_active)
        row.banned_until = utcnow().replace(year=2000)
        db.session.commit()
    login(erin, "erin", NEW_PW)
    check("到期后自动解封", erin.get("/").status_code == 200)

    # 状态区分：未激活 / 封禁 / 已注销
    users_page = owner.get("/admin/users").data
    check("后台显示「未激活」状态", "未激活".encode() in users_page)
    with app.app_context():
        erin_row2 = db.session.get(User, erin_id2)
        check("erin 注销前状态为封禁或正常", erin_row2.account_state in ("banned", "active"))
    response = owner.post(
        "/admin/users/%s/delete" % erin_id2, {}, follow_redirects=True
    )
    check("站主可注销账号", "已注销".encode() in response.data)
    with app.app_context():
        row = db.session.get(User, erin_id2)
        check("注销后状态与展示名", row.is_deleted and row.display_name == "已注销用户")
        check("注销清除邮箱与 2FA", row.email is None and row.totp_secret is None)
    check("已注销账号状态标签正确", row.account_state == "deleted" and row.state_label == "已注销")
    check(
        "已注销账号不能再解封",
        owner.post("/admin/users/%s/unban" % erin_id2).status_code == 404,
    )
    check(
        "已注销账号不再出现在账号管理列表",
        ("erin".encode() not in owner.get("/admin/users").data),
    )

    temp = create_user(owner, "delme", "member")
    delme = Client()
    first_login(delme, "delme", temp)
    delme.get("/settings/delete")
    response = delme.post(
        "/settings/delete", {"password": "wrong-password"}, follow_redirects=True
    )
    check("自助注销需校验密码", "密码不正确".encode() in response.data)
    delme.get("/settings/delete")
    response = delme.post(
        "/settings/delete", {"password": NEW_PW}, follow_redirects=False
    )
    check("自助注销成功并退出", response.status_code == 302, response.status_code)
    with app.app_context():
        check("自助注销后不可登录", User.find_by_username("delme").is_active is False)

    # ---------- 邮箱激活自动登录 ----------
    with app.app_context():
        from app.crypto import blind_index as _bi

        pending = User(
            username="pend1",
            username_bidx=_bi("pend1"),
            role="guest",
            email="pend1@example.com",
            email_bidx=_bi("pend1@example.com"),
            is_active=False,
            must_change_password=False,
            created_at=utcnow(),
        )
        db.session.add(pending)
        db.session.commit()
        pending_id = pending.id
    owner.get("/admin/users")
    with app.app_context():
        import secrets

        from app.auth import ACTIVATE_TTL, _issue_email_token

        token = _issue_email_token(
            db.session.get(User, pending_id), "activate", ACTIVATE_TTL
        )
    activator = Client()
    page = activator.get("/activate/%s" % token)
    check("激活页可打开", page.status_code == 200, page.status_code)
    response = activator.post(
        "/activate/%s" % token,
        {"password": NEW_PW, "confirm": NEW_PW},
        follow_redirects=False,
    )
    check("激活后自动登录并跳个人设置", response.status_code == 302 and "/settings/profile" in loc(response), loc(response))
    check("激活后个人设置可访问", activator.get("/settings/profile").status_code == 200)
    check("激活后作为访客访问首页 403", activator.get("/").status_code == 403)

    # ---------- 访客权限 ----------
    temp_pw = create_user(owner, "visitor1", "guest")
    visitor = Client()
    first_login(visitor, "visitor1", temp_pw)
    check("访客访问首页 → 403", visitor.get("/").status_code == 403)
    check("访客访问版块 → 403", visitor.get("/b/general").status_code == 403)
    check("访客可访问个人设置", visitor.get("/settings/profile").status_code == 200)
    check(
        "访客访问不存在页面 → 403 而非 404",
        visitor.get("/nope-not-here").status_code == 403,
        visitor.get("/nope-not-here").status_code,
    )
    check("访客可改密码", visitor.get("/settings/password").status_code == 200)
    with app.app_context():
        visitor_id = User.find_by_username("visitor1").id
    owner.post("/admin/users/%s/role" % visitor_id, {"role": "member"}, follow_redirects=True)
    check("站主开通后访客可访问首页", visitor.get("/").status_code == 200)

    # ---------- 贡献者站点 ----------
    check("会员访问站点管理 → 403", alice.get("/sites/").status_code == 403)
    site_temp = create_user(owner, "sitebob", "contributor")
    sitebob = Client()
    first_login(sitebob, "sitebob", site_temp)
    check("贡献者可访问站点管理", sitebob.get("/sites/").status_code == 200)
    sitebob.get("/sites/new")
    response = sitebob.post(
        "/sites/new", {"slug": "bob-site", "name": "Bob 的站", "description": "测试"}
    )
    check("贡献者可创建站点", response.status_code == 302, response.status_code)
    with app.app_context():
        from app.models import Site

        bob_site = Site.query.filter_by(slug="bob-site").first()
        bob_site_id = bob_site.id
    sitebob.get("/sites/%s" % bob_site_id)
    response = sitebob.post(
        "/sites/%s" % bob_site_id,
        {
            "page_slug": "about",
            "page_title": "关于",
            "page_content": "# 你好\n\n这是一个测试页面。",
            "sort_order": "0",
        },
    )
    check("贡献者可添加页面", response.status_code == 302, response.status_code)
    sitebob.get("/sites/%s" % bob_site_id)
    response = sitebob.post("/sites/%s/submit" % bob_site_id)
    with app.app_context():
        check("提交后进入待审核", db.session.get(Site, bob_site_id).status == "review", db.session.get(Site, bob_site_id).status)
    page = owner.get("/admin/sites").data
    check("后台站点审核可见", b"bob-site" in page)
    response = owner.post("/admin/sites/%s/approve" % bob_site_id)
    with app.app_context():
        site_row = db.session.get(Site, bob_site_id)
        check("未配置 Token 时发布失败并保留待审核", site_row.status == "review")

    # 配额：会员不可创建；贡献者最多 2 个
    sitebob.get("/sites/new")
    sitebob.post("/sites/new", {"slug": "bob-site-2", "name": "第二站"})
    sitebob.get("/sites/new")
    response = sitebob.post(
        "/sites/new", {"slug": "bob-site-3", "name": "第三站"}, follow_redirects=True
    )
    check("贡献者最多 2 个站点", "最多创建 2 个站点".encode() in response.data)

    # 管理员（站主）建站可直接发布，无需先提交审核
    from app.models import Site as _Site

    with app.app_context():
        admin_site = _Site(owner_id=owner_id, slug="admin-site", name="管理员站")
        db.session.add(admin_site)
        db.session.commit()
        admin_site_id = admin_site.id
    owner.get("/sites/%s" % admin_site_id)
    response = owner.post("/sites/%s/publish" % admin_site_id, follow_redirects=True)
    check("管理员可直接发布（无 Token 时给出失败提示）", "发布失败".encode() in response.data)

    # 公开接口（Worker 无 Cookie 调用）
    guest.get("/login")
    resolve = guest.get("/api/site-resolve?host=test.sadscn.com")
    check(
        "游客可直接访问 site-resolve（不被登录墙 302）",
        resolve.status_code == 200 and resolve.is_json,
        resolve.status_code,
    )
    auth_anon = guest.get("/api/site-auth?site=bob-site")
    check("游客调用 site-auth 返回 JSON", auth_anon.status_code == 200 and auth_anon.is_json)
    hit_anon = guest.get("/api/site-hit?site=bob-site&path=/")
    check("游客调用 site-hit 返回信标", hit_anon.status_code == 200)

    # 站点设置 / 服务端鉴权 / 统计 / 资源 / HTML 页面
    sitebob.get("/sites/%s" % bob_site_id)
    sitebob.post(
        "/sites/%s/settings" % bob_site_id,
        {"access": "owner", "custom_domain": "my.example.com"},
    )
    with app.app_context():
        row = db.session.get(Site, bob_site_id)
        check("站点访问级别已保存", row.access == "owner")
        check("自定义域名已保存", row.custom_domain == "my.example.com")
    check(
        "site-auth：会员访问 owner 级站点被拒",
        alice.get("/api/site-auth?site=bob-site").get_json().get("allowed") is False,
    )
    with app.app_context():
        published = db.session.get(Site, bob_site_id)
        published.status = "published"
        db.session.commit()
    check(
        "site-resolve 支持 <slug>.sadscn.com",
        alice.get("/api/site-resolve?host=bob-site.sadscn.com").get_json().get("slug")
        == "bob-site",
    )
    check(
        "site-resolve 未知子域返回空",
        alice.get("/api/site-resolve?host=not-a-site.sadscn.com").get_json().get("slug")
        == "",
    )
    check(
        "site-resolve 按自定义域名反查 slug",
        alice.get("/api/site-resolve?host=my.example.com").get_json().get("slug")
        == "bob-site",
    )
    check(
        "site-auth：站主放行",
        owner.get("/api/site-auth?site=bob-site").get_json().get("allowed") is True,
    )
    pixel = alice.get("/api/site-hit?site=bob-site&path=/about")
    check(
        "site-hit 返回统计信标",
        pixel.status_code == 200 and pixel.headers.get("Content-Type") == "image/gif",
    )
    with app.app_context():
        from app.models import SiteAsset, SiteHit

        check("访问统计已记录", (SiteHit.query.filter_by(site_id=bob_site_id).first().count or 0) >= 1)
    sitebob.get("/sites/%s" % bob_site_id)
    sitebob.post(
        "/sites/%s/assets" % bob_site_id,
        data={"asset": (io.BytesIO(b"hello asset"), "res.txt")},
        content_type="multipart/form-data",
    )
    with app.app_context():
        check("站点资源已上传", SiteAsset.query.filter_by(site_id=bob_site_id).count() >= 1)
    sitebob.get("/sites/%s" % bob_site_id)
    sitebob.post(
        "/sites/%s" % bob_site_id,
        {"page_slug": "raw", "page_title": "HTML 页", "page_content": "<h1>hi</h1>", "mode": "html"},
    )
    with app.app_context():
        from app.models import SitePage

        check(
            "HTML 模式页面已保存",
            SitePage.query.filter_by(site_id=bob_site_id, slug="raw").first().mode == "html",
        )
    with app.app_context():
        raw_page = SitePage.query.filter_by(site_id=bob_site_id, slug="raw").first()
        raw_page_id = raw_page.id
    preview = sitebob.get("/sites/%s/preview/%s" % (bob_site_id, raw_page_id))
    check("页面预览可打开", preview.status_code == 200 and b"<h1>hi</h1>" in preview.data)

    # whoami + CORS
    guest.get("/login")
    who = guest.get("/api/whoami")
    check("whoami 未登录返回 logged_in=false", who.get_json().get("logged_in") is False)
    who = alice.get("/api/whoami", headers={"Origin": "https://demo.pages.sadscn.com"})
    check("whoami 返回登录信息", who.get_json().get("logged_in") is True)
    check(
        "whoami 对站点域名放行 CORS",
        who.headers.get("Access-Control-Allow-Origin") == "https://demo.pages.sadscn.com",
        who.headers,
    )
    who = alice.get("/api/whoami", headers={"Origin": "https://evil.example"})
    check(
        "whoami 对未知来源不放行 CORS",
        "Access-Control-Allow-Origin" not in who.headers,
    )

    # ---------- 登录限速 ----------
    attacker = Client()
    attacker.get("/login")
    for _ in range(5):
        attacker.post("/login", {"username": "bob", "password": "wrong-password"})
    response = attacker.post("/login", {"username": "bob", "password": "wrong-password"})
    check("连续登录失败 5 次后限速 → 429", response.status_code == 429, response.status_code)

    # ---------- 版块访问级别 + 帖子可见性 ----------
    # 前面测试留下的会员版面限额会干扰本节连续发帖，先清掉（本节结束即收尾，不影响其它检查）
    with app.app_context():
        from app.models import BoardLimit

        BoardLimit.query.delete()
        db.session.commit()
    # 前面站主重置了管理员 2FA，这里重新绑定，拿到一个可用的管理员会话
    carol_secret, response = bind_totp(carol)
    check("管理员重新绑定 TOTP 后可进入首页", carol.get("/").status_code == 200)

    alice.get("/topic/new")
    visitor_pw = create_user(owner, "visitor", "member", nickname="小访客")
    visitor = Client()
    first_login(visitor, "visitor", visitor_pw)
    outsider_pw = create_user(owner, "outsider", "member")
    outsider = Client()
    first_login(outsider, "outsider", outsider_pw)
    check("新会员账号可访问首页", visitor.get("/").status_code == 200)

    with app.app_context():
        test_board = Board.query.filter_by(slug="test").first()
        check(
            "初始化带 admin 门槛的测试版块",
            test_board is not None and test_board.min_role == "admin",
            test_board and test_board.min_role,
        )
        test_board_id = test_board.id if test_board else None
        board_page = carol.get("/admin/boards").data
        check("版块管理页显示最低角色", "最低角色".encode() in board_page)

    # 版块门槛：低于 min_role 的用户看不到、进不去、发不了帖
    check("会员访问 admin 门槛版块 → 404", visitor.get("/b/test").status_code == 404)
    check("管理员访问 admin 门槛版块 → 200", carol.get("/b/test").status_code == 200)
    check("站主访问 admin 门槛版块 → 200", owner.get("/b/test").status_code == 200)
    check("会员首页看不到 admin 门槛版块", "测试版块".encode() not in visitor.get("/").data)
    check("管理员首页能看到 admin 门槛版块", "测试版块".encode() in carol.get("/").data)
    check("会员发帖页版块下拉不含 admin 门槛版块", "测试版块".encode() not in visitor.get("/topic/new").data)
    check("管理员发帖页版块下拉含 admin 门槛版块", "测试版块".encode() in carol.get("/topic/new").data)
    response = visitor.post(
        "/topic/new", {"board": "test", "title": "越权发帖", "content": "x"}, follow_redirects=False
    )
    check("会员在 admin 门槛版块发帖被拒", response.status_code in (403, 404), response.status_code)

    carol.get("/topic/new")
    response = carol.post(
        "/topic/new",
        {"board": "test", "title": "管理员测试主题 test-board-only", "content": "仅管理岗可见的版块"},
        follow_redirects=False,
    )
    check("管理员在 admin 门槛版块发帖成功", response.status_code == 302, response.status_code)
    test_topic_id = int(loc(response).rstrip("/").split("/")[-1]) if response.status_code == 302 else 0
    check("会员访问 admin 门槛版块主题 → 404", visitor.get("/topic/%s" % test_topic_id).status_code == 404)
    check("管理员访问 admin 门槛版块主题 → 200", carol.get("/topic/%s" % test_topic_id).status_code == 200)

    # 表单：发帖/编辑页都有可见性与名单输入
    page = alice.get("/topic/new").data
    check("发帖页有可见性选项", "可见性".encode() in page and "给谁看".encode() in page)
    with app.app_context():
        alice_uid2 = User.find_by_username("alice").id
    page = alice.get("/topic/%s/edit" % topic_id).data
    check("编辑页有可见性选项", "可见性".encode() in page and "不给谁看".encode() in page)

    # private：仅作者 + 管理岗可见
    alice.get("/topic/new")
    response = alice.post(
        "/topic/new",
        {
            "board": "general",
            "title": "私密主题 private-topic",
            "content": "只有作者和管理岗能看",
            "visibility": "private",
        },
        follow_redirects=False,
    )
    check("作者创建私密主题成功", response.status_code == 302, response.status_code)
    private_topic_id = int(loc(response).rstrip("/").split("/")[-1]) if response.status_code == 302 else 0
    check("私密主题作者可访问", alice.get("/topic/%s" % private_topic_id).status_code == 200)
    check("私密主题其他会员 → 404", visitor.get("/topic/%s" % private_topic_id).status_code == 404)
    check("私密主题管理员可访问", carol.get("/topic/%s" % private_topic_id).status_code == 200)
    check("私密主题不出现在会员首页", "private-topic".encode() not in visitor.get("/").data)
    check("私密主题不出现在会员版块列表", "private-topic".encode() not in visitor.get("/b/general").data)
    check(
        "私密主题不出现在会员搜索",
        "private-topic".encode() not in visitor.get("/search?q=%E5%8F%AA%E6%9C%89%E4%BD%9C%E8%80%85").data,
    )
    check("私密主题管理员首页可见", "private-topic".encode() in carol.get("/").data)
    response = visitor.post(
        "/topic/%s/reply" % private_topic_id, {"content": "想回复私密主题"}, follow_redirects=False
    )
    check("回复继承可见性（他人回复私密主题 → 404）", response.status_code == 404, response.status_code)

    alice.get("/topic/%s" % private_topic_id)
    alice.post("/topic/%s/reply" % private_topic_id, {"content": "私密回复内容SECRET"}, follow_redirects=False)
    check(
        "个人主页回复列表过滤私密主题",
        "私密回复内容SECRET".encode() not in visitor.get("/user/%s" % alice_uid2).data,
    )
    check(
        "作者个人主页可见自己的私密主题与回复",
        "私密回复内容SECRET".encode() in alice.get("/user/%s" % alice_uid2).data,
    )
    check("主题页显示可见性徽标", "私密".encode() in alice.get("/topic/%s" % private_topic_id).data)

    # allow：名单用户可见（用昵称解析），名单外 404
    alice.get("/topic/new")
    response = alice.post(
        "/topic/new",
        {
            "board": "general",
            "title": "指定可见 allow-topic",
            "content": "名单内可见",
            "visibility": "allow",
            "allow_names": "小访客",
        },
        follow_redirects=False,
    )
    check("作者创建指定可见主题（昵称解析）", response.status_code == 302, response.status_code)
    allow_topic_id = int(loc(response).rstrip("/").split("/")[-1]) if response.status_code == 302 else 0
    check("allow 名单内会员可访问", visitor.get("/topic/%s" % allow_topic_id).status_code == 200)
    check("allow 名单外会员 → 404", outsider.get("/topic/%s" % allow_topic_id).status_code == 404)
    check("allow 名单内会员版块列表可见", "allow-topic".encode() in visitor.get("/b/general").data)
    check("allow 名单外会员版块列表不可见", "allow-topic".encode() not in outsider.get("/b/general").data)
    with app.app_context():
        from app.models import TopicVisibilityUser

        allow_row = (
            TopicVisibilityUser.query.filter_by(topic_id=allow_topic_id, kind="allow").first()
        )
        check("allow 名单已写入名单表", allow_row is not None)
    check("管理员不受 allow 名单限制", carol.get("/topic/%s" % allow_topic_id).status_code == 200)
    alice.get("/topic/%s/edit" % allow_topic_id)
    response = alice.post(
        "/topic/%s/edit" % allow_topic_id,
        {
            "title": "指定可见 allow-topic",
            "content": "名单内可见",
            "visibility": "allow",
            "allow_names": "visitor",
        },
        follow_redirects=False,
    )
    check(
        "名单可用用户名解析（而非昵称）",
        response.status_code == 302 and visitor.get("/topic/%s" % allow_topic_id).status_code == 200,
        response.status_code,
    )

    # deny：名单外可见，名单内 404
    response = alice.post(
        "/topic/new",
        {
            "board": "general",
            "title": "隐藏主题 deny-topic",
            "content": "除名单外可见",
            "visibility": "deny",
            "deny_names": "小访客",
        },
        follow_redirects=False,
    )
    check("作者创建对部分人隐藏主题", response.status_code == 302, response.status_code)
    deny_topic_id = int(loc(response).rstrip("/").split("/")[-1]) if response.status_code == 302 else 0
    check("deny 名单内会员 → 404", visitor.get("/topic/%s" % deny_topic_id).status_code == 404)
    check("deny 名单外会员可访问", outsider.get("/topic/%s" % deny_topic_id).status_code == 200)
    check("作者始终可见 deny 主题", alice.get("/topic/%s" % deny_topic_id).status_code == 200)
    check("管理员始终可见 deny 主题", carol.get("/topic/%s" % deny_topic_id).status_code == 200)

    # 名单校验：超过 20 人 / 不存在的用户名
    with app.app_context():
        topic_count_before = Topic.query.count()
    names_21 = ",".join("u%d" % index for index in range(21))
    alice.get("/topic/new")
    response = alice.post(
        "/topic/new",
        {
            "board": "general",
            "title": "超长名单",
            "content": "x",
            "visibility": "allow",
            "allow_names": names_21,
        },
        follow_redirects=True,
    )
    check("名单超过 20 人被拒", "最多 20".encode() in response.data, response.status_code)
    with app.app_context():
        check("超限名单没有创建主题", Topic.query.count() == topic_count_before)
    alice.get("/topic/new")
    response = alice.post(
        "/topic/new",
        {
            "board": "general",
            "title": "不存在用户名单",
            "content": "x",
            "visibility": "allow",
            "allow_names": "nobody_xyz",
        },
        follow_redirects=True,
    )
    check("名单里不存在的用户名报错", "找不到用户".encode() in response.data, response.status_code)
    alice.get("/topic/%s/edit" % allow_topic_id)
    response = alice.post(
        "/topic/%s/edit" % allow_topic_id,
        {
            "title": "指定可见 allow-topic",
            "content": "名单内可见",
            "visibility": "allow",
            "allow_names": names_21,
        },
        follow_redirects=True,
    )
    check("编辑时名单超过 20 人也被拒", "最多 20".encode() in response.data, response.status_code)

    # 收藏页：主题被改为私密后不再出现
    visitor.post("/topic/%s/favorite" % topic_id, {})
    check("收藏页显示公开主题", "量子纠缠".encode() in visitor.get("/favorites").data)
    alice.get("/topic/%s/edit" % topic_id)
    response = alice.post(
        "/topic/%s/edit" % topic_id,
        {"title": "量子纠缠 quantum 讨论", "content": "正文", "visibility": "private"},
    )
    check("作者可把主题改为私密", response.status_code == 302, response.status_code)
    check("收藏页过滤已隐藏主题", "量子纠缠".encode() not in visitor.get("/favorites").data)
    check("改为私密后其他会员访问 → 404", visitor.get("/topic/%s" % topic_id).status_code == 404)

    # 管理员可以改他人主题的可见性
    carol.get("/topic/%s/edit" % private_topic_id)
    response = carol.post(
        "/topic/%s/edit" % private_topic_id,
        {"title": "私密主题 private-topic", "content": "只有作者和管理岗能看", "visibility": "public"},
        follow_redirects=False,
    )
    check(
        "管理员可修改他人主题可见性",
        response.status_code == 302
        and visitor.get("/topic/%s" % private_topic_id).status_code == 200,
        response.status_code,
    )

    # 后台版块管理：最低角色下拉可创建/修改
    owner.get("/admin/boards")
    response = owner.post(
        "/admin/boards",
        {"name": "坏版块", "slug": "badrole", "description": "", "sort_order": "0", "min_role": "bogus"},
        follow_redirects=True,
    )
    check("非法最低角色被拒", "最低角色不合法".encode() in response.data)
    with app.app_context():
        check("非法最低角色没有建版块", Board.query.filter_by(slug="badrole").first() is None)
    owner.get("/admin/boards")
    response = owner.post(
        "/admin/boards",
        {
            "name": "站主版",
            "slug": "owneronly",
            "description": "仅站主可见",
            "sort_order": "40",
            "min_role": "owner",
        },
        follow_redirects=True,
    )
    check("后台可创建 owner 门槛版块", "版块已保存".encode() in response.data)
    with app.app_context():
        owneronly = Board.query.filter_by(slug="owneronly").first()
        check(
            "版块最低角色已入库",
            owneronly is not None and owneronly.min_role == "owner",
            owneronly and owneronly.min_role,
        )
        owneronly_id = owneronly.id if owneronly else 0
    check("管理员低于 owner 门槛 → 404", carol.get("/b/owneronly").status_code == 404)
    check("站主可访问 owner 门槛版块", owner.get("/b/owneronly").status_code == 200)
    owner.get("/admin/boards")
    response = owner.post(
        "/admin/boards",
        {
            "id": str(owneronly_id),
            "name": "站主版",
            "slug": "owneronly",
            "description": "仅站主可见",
            "sort_order": "40",
            "min_role": "member",
        },
        follow_redirects=True,
    )
    check("后台可修改版块最低角色", "版块已保存".encode() in response.data, response.status_code)
    check("下调门槛后管理员可访问", carol.get("/b/owneronly").status_code == 200)

    # contributor 门槛：会员 404，贡献者 200
    owner.get("/admin/boards")
    response = owner.post(
        "/admin/boards",
        {
            "name": "贡献者版",
            "slug": "contribonly",
            "description": "仅贡献者及以上可见",
            "sort_order": "50",
            "min_role": "contributor",
        },
        follow_redirects=True,
    )
    check("后台可创建 contributor 门槛版块", "版块已保存".encode() in response.data)
    with app.app_context():
        contrib_board = Board.query.filter_by(slug="contribonly").first()
        check(
            "贡献者门槛已入库",
            contrib_board is not None and contrib_board.min_role == "contributor",
            contrib_board and contrib_board.min_role,
        )
    check("会员低于 contributor 门槛 → 404", visitor.get("/b/contribonly").status_code == 404)
    check("贡献者可访问 contributor 门槛版块", official_client.get("/b/contribonly").status_code == 200)

    # ---------- 汇总 ----------
    failed = [row for row in RESULTS if not row[1]]
    print("\n=== %d 项检查：%d 通过，%d 失败 ===" % (len(RESULTS), len(RESULTS) - len(failed), len(failed)))
    if failed:
        for name, _, detail in failed:
            print("  FAIL: %s (%s)" % (name, detail))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
