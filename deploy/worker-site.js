// Cloudflare Worker：把 <slug>.sadscn.com 映射到 Pages 项目的 /sites/<slug>/
// 并在服务端做访问鉴权（调用论坛 /api/site-auth）。
//
// 部署：Workers → 新建 → 粘贴代码 → 路由 *.sadscn.com/*
// 环境变量：PAGES_ORIGIN=https://sadscn-sites.pages.dev
//           FORUM_ORIGIN=https://09.sadscn.com
//
// 路由规则：
//  1) <slug>.sadscn.com 直接按子域名取 slug（不依赖论坛接口，避免 522/递归）；
//  2) 其它域名（自定义域名）调用 /api/site-resolve 反查；
//  3) 论坛保留子域（09/docs90/ssh 等）或查不到 slug → 交回源站。

const RESERVED = new Set(["09", "www", "docs90", "ssh", "mail", "admin", "api"]);

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const host = url.hostname;
    let slug = "";

    if (host.endsWith(".sadscn.com")) {
      const prefix = host.slice(0, -".sadscn.com".length);
      if (prefix && !prefix.includes(".") && !RESERVED.has(prefix)) {
        slug = prefix;
      }
    } else {
      try {
        const resolved = await fetch(
          env.FORUM_ORIGIN + "/api/site-resolve?host=" + encodeURIComponent(host),
          { cf: { cacheTtl: 0 } }
        );
        if (resolved.ok) {
          const info = await resolved.json();
          slug = info.slug || "";
        }
      } catch (error) {
        slug = "";
      }
    }

    if (!slug) {
      // 不是站点：交回源站（09 / docs90 / ssh 等）
      return fetch(request);
    }

    // 服务端鉴权（失败时按放行处理，避免论坛抖动导致站点全挂）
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
      // 论坛不可达：放行
    }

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
