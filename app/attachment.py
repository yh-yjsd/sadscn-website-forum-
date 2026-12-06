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
    # 防盗链：只拦截明确来自外站的引用；没有 Referer（浏览器隐私设置/直接打开）放行，
    # 否则部分浏览器或隐私插件会导致站内图片全部 403。
    referer = request.headers.get("Referer", "")
    if referer:
        from urllib.parse import urlparse

        if urlparse(referer).netloc and urlparse(referer).netloc != request.host:
            abort(403)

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
