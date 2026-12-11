"""附件输出：登录墙 → 读密文 → 解密 → 按类型内联/下载。UPLOAD_DIR 不被 Nginx 直接映射。"""

from urllib.parse import quote

from flask import Blueprint, abort, current_app, make_response, request
from flask_login import login_required

from .crypto import aes_decrypt
from .extensions import db
from .models import Attachment

bp = Blueprint("attachment", __name__)

INLINE_KINDS = {"image", "avatar", "site_bg", "profile_bg"}


@bp.route("/attachment/<int:aid>")
@login_required
def serve(aid):
    att = db.session.get(Attachment, aid)
    if att is None:
        abort(404)
    # 防盗链：必须来自本站页面；直接打开或外站引用一律 404（不暴露资源存在）
    from urllib.parse import urlparse

    referer = request.headers.get("Referer", "")
    ref_host = urlparse(referer).netloc if referer else ""
    if not ref_host or ref_host != request.host:
        abort(404)

    # 若该附件被主题引用：必须至少能看到其中一个引用它的主题
    from .models import AttachmentTopic, Topic

    links = AttachmentTopic.query.filter_by(attachment_id=att.id).all()
    if links:
        from .forum import _can_view_topic

        allowed = False
        for link in links:
            linked = db.session.get(Topic, link.topic_id)
            if linked is not None and not linked.is_deleted and _can_view_topic(linked):
                allowed = True
                break
        if not allowed:
            abort(404)

    path = current_app.config["UPLOAD_DIR"] / att.stored_name
    try:
        blob = path.read_bytes()
    except OSError:
        current_app.logger.warning("attachment_missing id=%s", aid)
        abort(404)

    try:
        data = aes_decrypt(blob)
    except Exception:
        current_app.logger.error("attachment_decrypt_failed id=%s", aid)
        abort(500)

    resp = make_response(data)
    resp.headers["Content-Type"] = att.mime or "application/octet-stream"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, max-age=600"
    filename = quote(att.orig_name or "file")
    if att.kind == "file":
        resp.headers["Content-Disposition"] = "attachment; filename*=UTF-8''%s" % filename
    else:
        resp.headers["Content-Disposition"] = "inline; filename*=UTF-8''%s" % filename
    return resp
