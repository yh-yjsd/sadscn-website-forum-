"""贡献者站点管理：创建站点、编辑页面、提交审核、发布到 Cloudflare Pages。"""

import re
import uuid

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required

from .extensions import db
from .crypto import aes_encrypt
from .models import (
    MAX_SITES_PER_USER,
    Attachment,
    Site,
    SiteAsset,
    SiteHit,
    SitePage,
    utcnow,
)
from .publisher import publish_site

bp = Blueprint("sitehub", __name__, url_prefix="/sites")

SITE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")
PAGE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,58}[a-z0-9]$")


def can_create_sites(user):
    # 贡献者、管理员、站主可以创建
    return user.is_authenticated and user.rank >= 2


def _site_or_404(sid):
    site = db.session.get(Site, sid)
    if site is None:
        abort(404)
    return site


def _can_manage(site):
    ok = current_user.is_admin or site.owner_id == current_user.id
    if not ok:
        import logging

        logging.getLogger(__name__).warning(
            "site_manage_denied site=%s owner=%s user=%s role=%s",
            site.id, site.owner_id, getattr(current_user, "id", None), getattr(current_user, "role", None),
        )
    return ok


@bp.route("/")
@login_required
def index():
    if not can_create_sites(current_user):
        abort(403)
    sites = (
        Site.query.filter_by(owner_id=current_user.id).order_by(Site.created_at.desc()).all()
    )
    limit = None if current_user.is_owner else MAX_SITES_PER_USER
    return render_template("sites.html", sites=sites, limit=limit)


@bp.route("/new", methods=["GET", "POST"])
@login_required
def new():
    if not can_create_sites(current_user):
        abort(403)
    if not current_user.is_owner:
        used = Site.query.filter_by(owner_id=current_user.id).count()
        if used >= MAX_SITES_PER_USER:
            flash("每个账号最多创建 %d 个站点" % MAX_SITES_PER_USER, "error")
            return redirect(url_for("sitehub.index"))
    if request.method == "POST":
        slug = (request.form.get("slug") or "").strip().lower()
        name = (request.form.get("name") or "").strip()
        description = (request.form.get("description") or "").strip()[:200]
        if not SITE_SLUG_RE.match(slug):
            flash("站点标识需为 2~40 位小写字母/数字/连字符，且首尾为字母或数字", "error")
        elif Site.query.filter_by(slug=slug).first() is not None:
            flash("该站点标识已被占用", "error")
        elif not 2 <= len(name) <= 60:
            flash("站点名称需为 2~60 字", "error")
        else:
            site = Site(
                owner_id=current_user.id,
                slug=slug,
                name=name,
                description=description,
                status="draft",
            )
            db.session.add(site)
            db.session.commit()
            current_app.logger.info("site_created id=%s by=%s", site.id, current_user.id)
            flash("站点已创建，先添加页面吧", "success")
            return redirect(url_for("sitehub.manage", sid=site.id))
    return render_template("site_new.html")


@bp.route("/<int:sid>", methods=["GET", "POST"])
@login_required
def manage(sid):
    site = _site_or_404(sid)
    if not _can_manage(site):
        abort(403)
    if request.method == "POST":
        page_slug = (request.form.get("page_slug") or "").strip().lower()
        title = (request.form.get("page_title") or "").strip()
        content = (request.form.get("page_content") or "").strip()
        mode = (request.form.get("mode") or "markdown").strip()
        sort_order = request.form.get("sort_order", type=int) or 0
        upload = request.files.get("page_file")
        if upload is not None and upload.filename:
            name = upload.filename.lower()
            raw = upload.read()
            if len(raw) > 2 * 1024 * 1024:
                flash("页面文件不能超过 2MB", "error")
                return redirect(url_for("sitehub.manage", sid=site.id))
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError:
                flash("页面文件必须是 UTF-8 文本", "error")
                return redirect(url_for("sitehub.manage", sid=site.id))
            mode = "html" if name.endswith((".html", ".htm")) else "markdown"
        if mode not in ("markdown", "html"):
            mode = "markdown"
        if not PAGE_SLUG_RE.match(page_slug):
            flash("页面标识需为 2~60 位小写字母/数字/连字符", "error")
        elif SitePage.query.filter_by(site_id=site.id, slug=page_slug).first():
            flash("该页面标识已存在", "error")
        elif not 1 <= len(title) <= 120:
            flash("页面标题需为 1~120 字", "error")
        else:
            db.session.add(
                SitePage(
                    site_id=site.id,
                    slug=page_slug,
                    title=title,
                    content=content,
                    mode=mode,
                    sort_order=sort_order,
                )
            )
            db.session.commit()
            flash("页面已添加", "success")
        return redirect(url_for("sitehub.manage", sid=site.id))
    hits = SiteHit.query.filter_by(site_id=site.id).order_by(SiteHit.count.desc()).limit(20).all()
    total_hits = sum(item.count for item in hits)
    assets = SiteAsset.query.filter_by(site_id=site.id).all()
    return render_template(
        "site_manage.html",
        site=site,
        can_publish=current_user.is_admin,
        hits=hits,
        total_hits=total_hits,
        assets=assets,
    )


@bp.route("/<int:sid>/pages/<int:pid>", methods=["GET", "POST"])
@login_required
def edit_page(sid, pid):
    site = _site_or_404(sid)
    if not _can_manage(site):
        abort(403)
    page = db.session.get(SitePage, pid)
    if page is None or page.site_id != site.id:
        abort(404)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "delete":
            db.session.delete(page)
            db.session.commit()
            flash("页面已删除", "success")
            return redirect(url_for("sitehub.manage", sid=site.id))
        title = (request.form.get("page_title") or "").strip()
        content = (request.form.get("page_content") or "").strip()
        mode = (request.form.get("mode") or page.mode or "markdown").strip()
        upload = request.files.get("page_file")
        if upload is not None and upload.filename:
            name = upload.filename.lower()
            raw = upload.read()
            if len(raw) > 2 * 1024 * 1024:
                flash("页面文件不能超过 2MB", "error")
                return redirect(url_for("sitehub.edit_page", sid=site.id, pid=page.id))
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError:
                flash("页面文件必须是 UTF-8 文本", "error")
                return redirect(url_for("sitehub.edit_page", sid=site.id, pid=page.id))
            mode = "html" if name.endswith((".html", ".htm")) else "markdown"
        if mode not in ("markdown", "html"):
            mode = "markdown"
        if not 1 <= len(title) <= 120:
            flash("页面标题需为 1~120 字", "error")
        else:
            page.title = title
            page.content = content
            page.mode = mode
            page.updated_at = utcnow()
            db.session.commit()
            flash("页面已保存", "success")
            return redirect(url_for("sitehub.manage", sid=site.id))
    return render_template("site_page.html", site=site, page=page)


@bp.route("/<int:sid>/submit", methods=["POST"])
@login_required
def submit(sid):
    site = _site_or_404(sid)
    if not _can_manage(site):
        abort(403)
    if not site.pages:
        flash("至少添加一个页面后再提交", "error")
    elif site.status == "published":
        flash("站点已发布", "info")
    else:
        site.status = "review"
        db.session.commit()
        flash("已提交审核，等待站主/管理员通过", "success")
    return redirect(url_for("sitehub.manage", sid=site.id))


def publish_or_flash(site):
    try:
        repo_path, count = publish_site(site)
    except Exception as exc:  # noqa: BLE001 - 发布失败原因需要回显
        current_app.logger.warning("site_publish_failed id=%s error=%s", site.id, exc)
        flash("发布失败：%s" % exc, "error")
        return False
    site.status = "published"
    site.repo_path = repo_path
    site.domain = "%s.pages.sadscn.com" % site.slug
    site.published_at = utcnow()
    db.session.commit()
    current_app.logger.info(
        "site_published id=%s files=%s repo=%s", site.id, count, repo_path
    )
    flash("站点已发布：https://%s/（构建约 1 分钟后生效）" % site.domain, "success")
    return True


@bp.route("/<int:sid>/publish", methods=["POST"])
@login_required
def publish(sid):
    site = _site_or_404(sid)
    if not _can_manage(site):
        abort(403)
    if not current_user.is_admin and site.status != "published":
        # 贡献者必须先由管理员审核
        abort(403)
    publish_or_flash(site)
    return redirect(url_for("sitehub.manage", sid=site.id))

# --------------------------------------------------------------------------- #
# 站点资源 / 设置 / 预览
# --------------------------------------------------------------------------- #

@bp.route("/<int:sid>/assets", methods=["POST"])
@login_required
def upload_asset(sid):
    site = _site_or_404(sid)
    if not _can_manage(site):
        abort(403)
    file = request.files.get("asset")
    if file is None or not file.filename:
        abort(400)
    data = file.read()
    if not data or len(data) > 20 * 1024 * 1024:
        flash("资源文件需在 20MB 以内", "error")
        return redirect(url_for("sitehub.manage", sid=site.id))
    stored = uuid.uuid4().hex
    target = current_app.config["UPLOAD_DIR"] / stored
    with open(target, "wb") as handle:
        handle.write(aes_encrypt(data))
    attachment = Attachment(
        uploader_id=current_user.id,
        topic_id=None,
        kind="file",
        stored_name=stored,
        orig_name=file.filename[:200],
        mime=file.mimetype or "application/octet-stream",
        size=len(data),
    )
    db.session.add(attachment)
    db.session.flush()
    name = file.filename[:100]
    db.session.add(SiteAsset(site_id=site.id, attachment_id=attachment.id, name=name))
    db.session.commit()
    flash("资源已上传：%s（在页面里可引用 /attachment/%s）" % (name, attachment.id), "success")
    return redirect(url_for("sitehub.manage", sid=site.id))


@bp.route("/<int:sid>/assets/<int:aid>/delete", methods=["POST"])
@login_required
def delete_asset(sid, aid):
    site = _site_or_404(sid)
    if not _can_manage(site):
        abort(403)
    row = SiteAsset.query.filter_by(site_id=site.id, attachment_id=aid).first()
    if row is None:
        abort(404)
    db.session.delete(row)
    db.session.commit()
    flash("资源已移除", "success")
    return redirect(url_for("sitehub.manage", sid=site.id))


@bp.route("/<int:sid>/settings", methods=["POST"])
@login_required
def settings(sid):
    site = _site_or_404(sid)
    if not _can_manage(site):
        abort(403)
    access = (request.form.get("access") or "public").strip()
    if access not in ("public", "member", "contributor", "owner"):
        abort(400)
    domain = (request.form.get("custom_domain") or "").strip().lower()
    if domain and not re.match(r"^[a-z0-9][a-z0-9.-]{2,118}[a-z0-9]$", domain):
        flash("自定义域名格式不正确", "error")
    else:
        site.access = access
        site.custom_domain = domain or None
        db.session.commit()
        flash("站点设置已保存", "success")
    return redirect(url_for("sitehub.manage", sid=site.id))


@bp.route("/<int:sid>/preview/<int:pid>")
@login_required
def preview(sid, pid):
    site = _site_or_404(sid)
    if not _can_manage(site):
        abort(403)
    page = db.session.get(SitePage, pid)
    if page is None or page.site_id != site.id:
        abort(404)
    from .publisher import render_page_html

    return render_page_html(site, page)
