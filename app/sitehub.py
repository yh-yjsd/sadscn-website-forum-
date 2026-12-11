"""贡献者站点管理：创建站点、编辑页面、提交审核、发布到 Cloudflare Pages。"""

import re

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
from .models import MAX_SITES_PER_USER, Site, SitePage, utcnow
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
        sort_order = request.form.get("sort_order", type=int) or 0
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
                    sort_order=sort_order,
                )
            )
            db.session.commit()
            flash("页面已添加", "success")
        return redirect(url_for("sitehub.manage", sid=site.id))
    return render_template("site_manage.html", site=site, can_publish=current_user.is_admin)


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
        if not 1 <= len(title) <= 120:
            flash("页面标题需为 1~120 字", "error")
        else:
            page.title = title
            page.content = content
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
