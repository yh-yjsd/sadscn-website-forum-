"""JSON 接口：点赞 / 上传 / 草稿 / 代码卡片 / 通知未读。"""

import io
import mimetypes
import uuid

from flask import Blueprint, abort, current_app, jsonify, make_response, request, url_for
from flask_login import current_user, login_required
from PIL import Image

from .crypto import aes_encrypt
from .extensions import db
from .helpers import limiter
from .scan import scan_bytes
from .models import (
    Attachment,
    Board,
    CodeCard,
    Draft,
    Like,
    TopicLike,
    Notification,
    Post,
    Report,
    Topic,
    utcnow,
)

bp = Blueprint("api", __name__, url_prefix="/api")

RULES = {  # purpose: (允许扩展名, 大小上限, kind)
    "post": ({"jpg", "jpeg", "png", "gif", "webp"}, 5 * 1024 * 1024, "image"),
    # 附件不限制扩展名（任意文件都可上传）；kind=file 走下载，不会内联执行
    "file": (None, 20 * 1024 * 1024, "file"),
    "avatar": ({"jpg", "jpeg", "png", "webp"}, 2 * 1024 * 1024, "avatar"),
    "site_bg": ({"jpg", "jpeg", "png", "webp"}, 5 * 1024 * 1024, "site_bg"),
    "profile_bg": ({"jpg", "jpeg", "png", "webp"}, 5 * 1024 * 1024, "profile_bg"),
}


def _json_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    return data


# --------------------------------------------------------------------------- #
# 点赞（幂等切换）
# --------------------------------------------------------------------------- #

WHOAMI_ORIGIN_SUFFIXES = (".sadscn.com", ".pages.dev")


def _whoami_cors(resp, origin):
    host = origin.split("//", 1)[-1]
    if any(host.endswith(suffix) or host == suffix.lstrip(".") for suffix in WHOAMI_ORIGIN_SUFFIXES):
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        resp.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Vary"] = "Origin"
    return resp


GIF_PIXEL = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!"
    b"\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00"
    b"\x00\x02\x02D\x01\x00;"
)


@bp.route("/site-hit", methods=["GET"])
def site_hit():
    """站点访问统计：1x1 透明 GIF 信标，无需 CORS。"""
    from .models import Site, SiteHit

    slug = (request.args.get("site") or "")[:40]
    path = (request.args.get("path") or "/")[:120]
    site = Site.query.filter_by(slug=slug).first()
    if site is not None:
        row = SiteHit.query.filter_by(site_id=site.id, path=path).first()
        if row is None:
            row = SiteHit(site_id=site.id, path=path, count=0)
            db.session.add(row)
        row.count = (row.count or 0) + 1
        row.updated_at = utcnow()
        db.session.commit()
    response = make_response(GIF_PIXEL)
    response.headers["Content-Type"] = "image/gif"
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.route("/site-resolve", methods=["GET"])
def site_resolve():
    """把自定义域名解析到站点 slug（供 Cloudflare Worker 使用）。"""
    from .models import Site

    host = (request.args.get("host") or "").strip().lower()[:120]
    site = None
    if host:
        site = Site.query.filter_by(custom_domain=host).first()
        if site is None and host.endswith(".sadscn.com"):
            slug = host.rsplit(".sadscn.com", 1)[0]
            if slug and "." not in slug:
                site = Site.query.filter_by(slug=slug).first()
    if site is None or site.status != "published":
        return jsonify(slug="")
    return jsonify(slug=site.slug, status=site.status)


@bp.route("/site-auth", methods=["GET"])
def site_auth():
    """供 Cloudflare Worker 服务端鉴权：按站点访问级别判断当前登录用户能否访问。"""
    from .models import Site

    slug = (request.args.get("site") or "")[:40]
    site = Site.query.filter_by(slug=slug).first()
    if site is None:
        return jsonify(allowed=False, reason="not_found"), 404
    logged = current_user.is_authenticated
    rank = current_user.rank if logged else -1
    allowed = site.access == "public" or (
        logged
        and (
            site.access == "member"
            or (site.access == "contributor" and rank >= 2)
            or (site.access == "owner" and rank >= 4)
        )
    )
    data = {"allowed": bool(allowed), "access": site.access, "logged_in": logged}
    if logged:
        data.update(display_name=current_user.display_name, role=current_user.role)
    return jsonify(data)


@bp.route("/whoami", methods=["GET", "OPTIONS"])
def whoami():
    """站点（*.pages.sadscn.com）读取当前登录态用；CORS 白名单仅限站点域名。"""
    origin = request.headers.get("Origin", "")
    if request.method == "OPTIONS":
        return _whoami_cors(make_response("", 204), origin)
    from .sitehub import can_create_sites

    data = {"logged_in": current_user.is_authenticated}
    if current_user.is_authenticated:
        data.update(
            username=current_user.username,
            nickname=current_user.nickname,
            display_name=current_user.display_name,
            role=current_user.role,
            role_label=current_user.role_label,
            is_admin=current_user.is_admin,
            can_create_sites=can_create_sites(current_user),
        )
    return _whoami_cors(jsonify(data), origin)


@bp.route("/topic/<int:tid>/like", methods=["POST"])
@login_required
def topic_like(tid):
    topic_obj = db.session.get(Topic, tid)
    if topic_obj is None or topic_obj.is_deleted:
        abort(404)
    from .forum import _can_view_topic

    if not _can_view_topic(topic_obj):
        abort(404)
    row = TopicLike.query.filter_by(user_id=current_user.id, topic_id=tid).first()
    if row is None:
        db.session.add(TopicLike(user_id=current_user.id, topic_id=tid))
        liked = True
    else:
        db.session.delete(row)
        liked = False
    db.session.commit()
    count = TopicLike.query.filter_by(topic_id=tid).count()
    return jsonify(liked=liked, count=count)


@bp.route("/post/<int:pid>/like", methods=["POST"])
@login_required
def like(pid):
    post = db.session.get(Post, pid)
    if post is None or post.is_deleted:
        abort(404)
    topic_obj = db.session.get(Topic, post.topic_id)
    if topic_obj is None or topic_obj.is_deleted:
        abort(404)

    row = Like.query.filter_by(user_id=current_user.id, post_id=pid).first()
    if row is None:
        db.session.add(Like(user_id=current_user.id, post_id=pid))
        liked = True
    else:
        db.session.delete(row)
        liked = False
    db.session.commit()
    count = Like.query.filter_by(post_id=pid).count()
    return jsonify(liked=liked, count=count)


# --------------------------------------------------------------------------- #
# 上传：按用途校验 + 加密落盘
# --------------------------------------------------------------------------- #

@bp.route("/upload", methods=["POST"])
@login_required
def upload():
    purpose = request.form.get("purpose", "post")
    if purpose not in RULES:
        abort(400)
    exts, max_size, kind = RULES[purpose]
    file = request.files.get("file")
    filename = file.filename if file is not None else ""
    if file is None or not filename:
        abort(400)
    ext = filename.rsplit(".", 1)[1].lower() if "." in filename else ""
    if exts is not None and ext not in exts:
        abort(400)
    data = file.read()
    if not data:
        abort(400)
    if len(data) > max_size:
        abort(413)

    if kind != "file":
        try:
            probe = Image.open(io.BytesIO(data))
            probe.verify()
        except Exception:
            abort(400)  # 伪装扩展名的非图片文件在这一步被拒
        if kind == "avatar":
            image = Image.open(io.BytesIO(data)).convert("RGB")
            width, height = image.size
            if request.form.get("cropped") == "1":
                # 用户已在前端裁剪过：只等比缩放到 256 以内并补成方形，不再二次裁切
                scale = min(256.0 / width, 256.0 / height, 1.0)
                new_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
                image = image.resize(new_size)
                square = Image.new("RGB", (256, 256), (255, 255, 255))
                square.paste(image, ((256 - new_size[0]) // 2, (256 - new_size[1]) // 2))
                image = square
            else:
                side = min(width, height)
                image = image.crop(
                    ((width - side) // 2, (height - side) // 2,
                     (width + side) // 2, (height + side) // 2)
                ).resize((256, 256))
            buf = io.BytesIO()
            image.save(buf, "JPEG", quality=88)
            data = buf.getvalue()
            mime = "image/jpeg"
        else:
            image = Image.open(io.BytesIO(data))
            mime = Image.MIME.get(image.format, "application/octet-stream")
    else:
        mime = mimetypes.guess_type("x." + ext)[0] or "application/octet-stream"

    verdict = scan_bytes(data)
    if verdict == "infected":
        current_app.logger.warning("upload_infected purpose=%s", purpose)
        abort(400)
    if verdict == "error":
        current_app.logger.warning("virus_scan_error purpose=%s", purpose)

    stored = uuid.uuid4().hex
    target = current_app.config["UPLOAD_DIR"] / stored
    with open(target, "wb") as handle:
        handle.write(aes_encrypt(data))  # 加密落盘：磁盘上无明文

    topic_id = request.form.get("topic_id", type=int)
    att = Attachment(
        uploader_id=current_user.id,
        topic_id=topic_id,
        orig_name=file.filename,
        stored_name=stored,
        mime=mime,
        size=len(data),
        kind=kind,
    )
    db.session.add(att)
    db.session.commit()
    current_app.logger.info("upload_ok id=%s kind=%s size=%s", att.id, kind, att.size)
    return jsonify(id=att.id, kind=kind, url=url_for("attachment.serve", aid=att.id))


# --------------------------------------------------------------------------- #
# 草稿（30s 自动保存，仅本人可见）
# --------------------------------------------------------------------------- #

@bp.route("/draft", methods=["POST"])
@login_required
def save_draft():
    data = _json_body()
    draft_id = data.get("id")
    title = (data.get("title") or "")[:120]
    content = (data.get("content") or "")[:20000]
    board_id = data.get("board_id")
    if board_id is not None and not isinstance(board_id, int):
        board_id = None
    if board_id is not None and db.session.get(Board, board_id) is None:
        board_id = None

    if not title.strip() and not content.strip():
        return jsonify(id=draft_id, saved_at=None)  # 空草稿不落库

    draft = None
    if draft_id:
        draft = Draft.query.filter_by(id=draft_id, user_id=current_user.id).first()
        if draft is None:
            abort(403)
    if draft is None:
        draft = Draft(user_id=current_user.id)
        db.session.add(draft)
    draft.board_id = board_id
    draft.title = title or None
    draft.content = content or None
    draft.updated_at = utcnow()
    db.session.commit()
    return jsonify(id=draft.id, saved_at=draft.updated_at.strftime("%Y-%m-%d %H:%M:%S"))


# --------------------------------------------------------------------------- #
# 代码卡片
# --------------------------------------------------------------------------- #

@bp.route("/codecard", methods=["POST"])
@login_required
def create_codecard():
    min_role = current_app.config["CODECARD_MIN_ROLE"]
    if not current_user.can_use_codecard(min_role):
        abort(403)
    if limiter.too_many("card:%s" % current_user.id, 5, 60):
        abort(429)

    data = _json_body()
    html = data.get("html") or ""
    css = data.get("css") or ""
    js = data.get("js") or ""
    if not isinstance(html, str) or not isinstance(css, str) or not isinstance(js, str):
        abort(400)
    if not any(part.strip() for part in (html, css, js)):
        abort(400)
    if len((html + css + js).encode("utf-8")) > current_app.config["CODECARD_MAX_BYTES"]:
        abort(413)

    topic_id = data.get("topic_id")
    post_id = data.get("post_id")
    topic_obj = db.session.get(Topic, topic_id) if isinstance(topic_id, int) else None
    if topic_obj is None or topic_obj.is_deleted:
        abort(404)
    post = None
    if post_id is not None:
        post = db.session.get(Post, post_id) if isinstance(post_id, int) else None
        if post is None or post.topic_id != topic_obj.id or post.is_deleted:
            abort(400)
    owner_id = post.author_id if post is not None else topic_obj.author_id
    if owner_id != current_user.id and not current_user.is_admin:
        abort(403)

    card = CodeCard(
        author_id=current_user.id,
        topic_id=topic_obj.id,
        post_id=post.id if post is not None else None,
        html=html,
        css=css,
        js=js,
    )
    db.session.add(card)
    db.session.commit()
    limiter.hit("card:%s" % current_user.id, 60)
    current_app.logger.info("codecard_created id=%s topic=%s", card.id, topic_obj.id)
    return jsonify(id=card.id, url=url_for("forum.sandbox", cid=card.id))


# --------------------------------------------------------------------------- #
# 通知
# --------------------------------------------------------------------------- #

@bp.route("/notifications/unread")
@login_required
def unread():
    count = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
    payload = {"count": count}
    if current_user.is_admin:
        payload["reports_pending"] = Report.query.filter_by(status="pending").count()
    return jsonify(payload)


@bp.route("/notifications/read", methods=["POST"])
@login_required
def mark_read():
    data = _json_body()
    if data.get("all"):
        Notification.query.filter_by(user_id=current_user.id, is_read=False).update(
            {"is_read": True}
        )
    else:
        ids = data.get("ids") or []
        if not isinstance(ids, list):
            abort(400)
        ids = [int(i) for i in ids if isinstance(i, (int, str)) and str(i).isdigit()]
        if ids:
            Notification.query.filter(
                Notification.user_id == current_user.id, Notification.id.in_(ids)
            ).update({"is_read": True}, synchronize_session=False)
    db.session.commit()
    return jsonify(ok=True)
