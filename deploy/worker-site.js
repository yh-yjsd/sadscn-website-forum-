// Cloudflare Worker：把 <slug>.pages.sadscn.com 的请求映射到 Pages 项目的 /sites/<slug>/
// 并在服务端做访问鉴权：public 直接放行，其它级别向论坛 /api/site-auth 校验登录态。
//
// 部署：Cloudflare Dashboard → Workers → 新建 → 粘贴代码 → 路由 `*.sadscn.com/*`
// 环境变量（Worker Settings → Variables）：
//   PAGES_ORIGIN  = https://sadscn-sites.pages.dev
//   FORUM_ORIGIN  = https://09.sadscn.com

const AUTH_TIMEOUT_MS = 4000;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const host = url.hostname;
    // 论坛自身/文档/邮件等保留子域，直接交给源站处理
    const RESERVED = new Set(["09", "www", "docs90", "ssh", "mail", "admin", "api"]);
    let slug = "";
    if (host.endsWith(".sadscn.com")) {
      slug = host.split(".")[0];
      if (RESERVED.has(slug)) {
        return fetch(request);
      }
    } else {
      // 自定义域名：向论坛查询映射
      try {
        const resolved = await fetch(
          env.FORUM_ORIGIN + "/api/site-resolve?host=" + encodeURIComponent(host)
        );
        const info = await resolved.json();
        slug = info.slug || "";
      } catch (error) {
        slug = "";
      }
    }
    if (!slug || slug === "www") {
      return new Response("Not found", { status: 404 });
    }

    // 1) 服务端鉴权：把访客 Cookie 转给论坛（同源 Cookie 由浏览器发给 Worker 的域名）
    try {
      const authUrl =
        env.FORUM_ORIGIN + "/api/site-auth?site=" + encodeURIComponent(slug) +
        "&host=" + encodeURIComponent(host);
      const authResponse = await fetch(authUrl, {
        headers: {
          cookie: request.headers.get("cookie") || "",
          "user-agent": request.headers.get("user-agent") || "pages-worker",
        },
        cf: { cacheTtl: 0 },
      });
      if (authResponse.ok) {
        const data = await authResponse.json();
        if (data.allowed === false) {
          return new Response(renderDenied(data), {
            status: 403,
            headers: { "content-type": "text/html; charset=utf-8" },
          });
        }
      }
    } catch (error) {
      // 论坛不可达时按站点默认放行（public 站点不至于全挂）；如需严格可改成 403
    }

    // 2) 映射到 Pages 项目里的站点目录
    const target = new URL(env.PAGES_ORIGIN);
    target.pathname = "/sites/" + slug + url.pathname;
    target.search = url.search;
    const proxied = new Request(target.toString(), request);
    proxied.headers.set("x-forwarded-host", host);
    return fetch(proxied);
  },
};

function renderDenied(data) {
  const reason =
    data.access === "owner"
      ? "该站点仅站主可见"
      : data.access === "contributor"
        ? "该站点仅贡献者及以上可见"
        : "该站点需要登录后才能访问";
  return (
    "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">" +
    "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">" +
    "<title>403 · 无访问权限</title></head><body style=\"font-family:system-ui;max-width:560px;margin:12vh auto;padding:0 20px\">" +
    "<h1>403 · 无访问权限</h1><p>" + reason + "</p>" +
    "<p><a href=\"https://09.sadscn.com/login\">前往豆浆论坛登录</a></p></body></html>"
  );
}
