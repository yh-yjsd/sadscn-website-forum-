"""站点发布：把论坛里的站点内容推送到 GitHub 私有仓库，由 Cloudflare Pages 构建。

环境变量：
- SITES_GITHUB_TOKEN  必须有 contents:write 的 fine-grained token
- SITES_REPO          默认 yh-yjsd/yh-yjsd-sadscn-sites
- SITES_BRANCH        默认 main
"""

import base64
import io
import json
import os
import re
import urllib.error
import urllib.request

from flask import current_app

from .crypto import aes_decrypt
from .extensions import db
from .helpers import render_markdown
from .models import Attachment, utcnow

ATTACH_RE = re.compile(r"/attachment/(\d+)")

PAGE_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · {site_name}</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ max-width: 820px; margin: 0 auto; padding: 24px 18px 64px;
         font: 16px/1.75 system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; }}
  nav a {{ margin-right: 14px; }}
  img {{ max-width: 100%; height: auto; }}
  pre {{ overflow-x: auto; padding: 12px; border-radius: 8px; background: #f3f4f6; }}
  @media (prefers-color-scheme: dark) {{ pre {{ background: #1f2937; }} }}
</style>
</head>
<body>
<header><h1>{site_name}</h1><p>{site_desc}</p></header>
<nav>{nav}</nav>
<main>
{body}
</main>
<script>
  try {{
    fetch("https://09.sadscn.com/api/whoami", {{ credentials: "include" }})
      .then(function (r) {{ return r.json(); }})
      .then(function (d) {{
        var el = document.getElementById("sso-line");
        if (el) el.textContent = d.logged_in ? ("已登录：" + (d.display_name || d.username)) : "未登录";
      }})
      .catch(function () {{}});
  }} catch (e) {{}}
  try {{
    var img = new Image();
    img.src = "https://09.sadscn.com/api/site-hit?site={slug}&path=" + encodeURIComponent(location.pathname);
  }} catch (e) {{}}
</script>
<footer><p><small>由 {owner} 创建 · <span id="sso-line"></span> · 托管于 Cloudflare Pages</small></p></footer>
</body>
</html>
"""


def _github_request(method, path, payload=None, token=None, repo=None):
    url = "https://api.github.com/repos/%s/contents/%s" % (repo, path)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", "Bearer %s" % token)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("User-Agent", "forum-site-publisher")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def _file_sha(repo, path, token, branch):
    try:
        data = _github_request(
            "GET", "%s?ref=%s" % (path, branch), token=token, repo=repo
        )
        return data.get("sha")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def _put_file(repo, path, content_bytes, message, token, branch):
    sha = _file_sha(repo, path, token, branch)
    payload = {
        "message": message,
        "content": base64.b64encode(content_bytes).decode("ascii"),
        "branch": branch,
    }
    if sha:
        payload["sha"] = sha
    _github_request("PUT", path, payload, token=token, repo=repo)


def _site_asset_bytes(attachment):
    path = current_app.config["UPLOAD_DIR"] / attachment.stored_name
    blob = path.read_bytes()
    return aes_decrypt(blob)


def _render_page(site, page):
    content = page.content or ""
    assets = {}

    def rewrite(match):
        aid = int(match.group(1))
        if aid in assets:
            return assets[aid]
        attachment = db.session.get(Attachment, aid)
        if attachment is None:
            return match.group(0)
        ext = ""
        name = attachment.orig_name or ""
        if "." in name:
            ext = "." + name.rsplit(".", 1)[1].lower()[:8]
        target = "assets/%s%s" % (aid, ext)
        try:
            payload = _site_asset_bytes(attachment)
        except Exception:  # noqa: BLE001 - 资源解不开就保留原链接
            return match.group(0)
        if len(payload) > 5 * 1024 * 1024:
            return match.group(0)
        assets[aid] = target
        assets["__files__"] = assets.get("__files__", {})
        assets["__files__"][target] = payload
        return target

    content = ATTACH_RE.sub(rewrite, content)
    files = assets.pop("__files__", {}) if "__files__" in assets else {}

    nav = "".join(
        '<a href="%s.html">%s</a>' % (item.slug, item.title) for item in site.pages
    )
    if page.mode == "html":
        body = content
    else:
        body = render_markdown(content)
    html = PAGE_TEMPLATE.format(
        title=page.title,
        site_name=site.name,
        site_desc=site.description or "",
        nav=nav,
        body=body,
        owner=site.owner.display_name if site.owner else "",
        slug=site.slug,
    )
    # 站点资源：被页面引用的附件之外，全部也一并发布到 assets/
    for asset in getattr(site, "assets", []) or []:
        attachment = db.session.get(Attachment, asset.attachment_id)
        if attachment is None:
            continue
        name = asset.name or (attachment.orig_name or str(asset.attachment_id))
        target = "assets/%s" % re.sub(r"[^A-Za-z0-9._-]", "_", name)[:100]
        if target in files:
            target = "assets/%s-%s" % (asset.attachment_id, target.split("/", 1)[1])
        try:
            payload = _site_asset_bytes(attachment)
        except Exception:
            continue
        if len(payload) > 5 * 1024 * 1024:
            continue
        files[target] = payload
    return html.encode("utf-8"), files


def publish_site(site):
    """把站点推送到 GitHub 仓库，返回 (repo_path, file_count)。"""
    token = os.environ.get("SITES_GITHUB_TOKEN", "").strip()
    repo = os.environ.get("SITES_REPO", "yh-yjsd/yh-yjsd-sadscn-sites").strip()
    branch = os.environ.get("SITES_BRANCH", "main").strip() or "main"
    if not token:
        raise RuntimeError("未配置 SITES_GITHUB_TOKEN，无法发布站点")
    if not site.pages:
        raise RuntimeError("站点至少需要一个页面才能发布")

    base = "sites/%s" % site.slug
    message = "site(%s): publish from forum" % site.slug
    count = 0
    for page in site.pages:
        html, assets = _render_page(site, page)
        _put_file(repo, "%s/%s.html" % (base, page.slug), html, message, token, branch)
        count += 1
        for name, payload in assets.items():
            _put_file(repo, "%s/%s" % (base, name), payload, message, token, branch)
            count += 1
    first = site.pages[0]
    index_html, assets = _render_page(site, first)
    _put_file(repo, "%s/index.html" % base, index_html, message, token, branch)
    count += 1
    for name, payload in assets.items():
        _put_file(repo, "%s/%s" % (base, name), payload, message, token, branch)
        count += 1
    return base, count


def render_page_html(site, page):
    """预览/发布共用的单页 HTML 字符串。"""
    html, _assets = _render_page(site, page)
    return html.decode("utf-8")
