# 豆浆论坛

![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Flask](https://img.shields.io/badge/flask-3.x-black)
![SQLite](https://img.shields.io/badge/db-SQLite-003B57)
![License](https://img.shields.io/badge/license-MIT-green)

一个**私密、全站登录可见**的小型论坛，用 Flask + SQLite 从零实现，服务端渲染，没有前端构建步骤。未登录只能看到登录 / 激活 / 找回、注册说明页等公开入口，且**自助注册后先得到「访客」身份**；`/about` 未登录会跳到公开文档站。

它的重点不是功能多，而是**在小机器上把安全边界做扎实**：所有用户内容以 AES-256-GCM 密文落盘，密文列之外只保留不可逆的 HMAC 盲索引；密钥缺失或与数据库不匹配时拒绝启动；管理岗强制两步验证。

在登录墙之内还有两级内容边界：**版块最低角色**（低于门槛看不到版块）与**主题级可见性**（公开 / 私密 / 指定可见 / 对部分人隐藏），不满足时列表不可见、直连一律 404，不暴露内容是否存在。刚自助注册的**访客（guest）**是登录墙之后、内容边界之前的一道额外限制：除个人设置等少数页面外一律 **403**，站主在后台把角色改为「会员」后才开始正常使用。

- 用户文档（面向普通会员）：[`docs/使用指南.md`](docs/使用指南.md)，与公开文档站的「用户文档」区同源；登录后站内 `/about` 渲染的也是这份文件（未登录访问 `/about` 会 302 到公开文档站）
- 开发者文档（架构 / 参考 / 部署 / 安全）：源码在 [`docs/dev/`](docs/dev/index.html)，与用户文档一起发布在公开文档站 <https://docs90.sadscn.com>（GitHub Pages 托管，无构建、无外部 CDN）
- 设计依据：仓库根目录的 `小型论坛设计与实现方案.md`（v7）

---

## 目录

- [功能一览](#功能一览)
- [技术栈](#技术栈)
- [快速开始](#快速开始)
- [配置项](#配置项)
- [使用说明](#使用说明)
- [文档站](#文档站)
- [项目结构](#项目结构)
- [架构与实现要点](#架构与实现要点)
- [数据模型](#数据模型)
- [路由一览](#路由一览)
- [开发指南](#开发指南)
- [测试与验收](#测试与验收)
- [部署](#部署)
- [安全说明与已知取舍](#安全说明与已知取舍)
- [常见问题](#常见问题)
- [许可证](#许可证)

---

## 功能一览

| 领域 | 能力 |
|------|------|
| 账号 | **自助注册**：未登录访客在 `/register` 填邮箱即创建「访客」账号（用户名由邮箱本地部分自动生成），收到 48 小时有效的激活邮件；点链接设置密码后**自动登录为访客并进入个人设置**。**站主在后台「账号管理」把访客改为「会员」即完成开通**。也保留站主手动开号（SMTP 发激活邮件或一次性临时密码，首登强制改密）；五级角色 `guest / member / contributor / admin / owner`；只读测试账号与站点官方号；封禁（永久 / 按小时定时）与注销（内容保留，显示为「已注销用户」） |
| 安全 | 字段级 AES-256-GCM 加密、HMAC 盲索引、启动密钥自检、TOTP 两步验证（管理岗强制）、一次性恢复码、登录与验证码限速、CSRF 全站开启；**附件防盗链**（仅本站来源页面可加载）与**引用主题可见性**校验；**后台路由越权统一 404**；**访客越权统一 403** |
| 内容 | 版块（可设**最低角色门槛**）、主题、楼层回复（软删除保留楼号）、编辑、置顶、加精、**主题可见性**（公开 / 私密 / 指定可见 / 对部分人隐藏，名单各 ≤20 人，回复继承主题）、每帖协议（跟随站点默认 / CC0 1.0 / CC BY 4.0 / CC BY-SA 4.0 / CC BY-NC-SA 4.0 / CC BY-NC-ND 4.0 / 保留所有权利）、Markdown + 白名单清洗、首页 / 版块**按时间 / 按热度**排序（热度 = 回复×3 + 主题点赞×4 + 精华 25，置顶永远最前） |
| 图片 | 真实格式校验与加密落盘；选择后前端 canvas 裁剪（可「旋转 90°」、可「使用原图」跳过）；Markdown 图片对齐标记 `{align=left}` / `{align=center}` / `{align=right}`；头像统一为 256×256（裁剪过的只缩放 + 白底补方，不再二次裁切） |
| 附件 | **任意文件类型**（含无扩展名、可执行文件），单文件 ≤20MB；上传后自动插入 `[文件名](/attachment/编号)`，可改名文字、移到正文任意位置、放多个；按下载方式返回，不在浏览器内联执行；保存主题 / 回复时记录**附件 → 主题引用**，被引用的附件要求至少能看到一个引用主题才可下载，未引用的附件登录即可 |
| 代码卡片 | 主题页底部创建，`[[card:N]]` 在正文任意位置内嵌（每帖最多 7 个），iframe 沙箱 + 严格 CSP；下架保留原代码 |
| 互动 | @提及（用户名或昵称均可）、站内通知与未读角标、回复点赞与**主题点赞**（计入热度）、收藏、草稿自动保存、应用内解密搜索 |
| 名称 | 用户名（英文数字连字符）+ 昵称（可中文），界面只显示昵称；滚动 5 个月 2 次改名额度，用户名与昵称共用 |
| 治理 | 举报（永久保留，无删除接口）、举报处理备注与结果通知、发帖限额（按用户 × 版面，并支持按版面 / 角色的规则）、头像与代码卡片下架 |
| 展示 | 深色/浅色主题、个人头衔与颜色（蓝色系限管理岗）、贡献者及以上可设背景 |
| 运维 | 密钥在线轮换（含上传文件重加密）、WAL + 外键约束、SQLite 轻量自动迁移、站主 2FA 应急重置 |

---

## 技术栈

| 组件 | 选型 | 说明 |
|------|------|------|
| Web 框架 | Flask 3 | 应用工厂 + 蓝图，SSR |
| ORM | Flask-SQLAlchemy 3 | `Encrypted` 自定义类型实现透明加解密 |
| 认证 | Flask-Login + Flask-WTF | 会话、登录墙、CSRF |
| 数据库 | SQLite（WAL，`foreign_keys=ON`） | 单文件、可备份、够用 |
| 加密 | cryptography（AES-256-GCM） | 字段级加密 + HMAC-SHA256 盲索引 |
| 渲染 | Markdown + bleach | 白名单过滤，`@提及`、图片对齐、`[[card:N]]` 内嵌后处理 |
| 图片 | Pillow | 真实格式校验、头像归一化（256×256，裁剪过的只缩放补方） |
| 2FA | pyotp + qrcode | TOTP，含 ±1 时间窗 |
| WSGI | Waitress | 默认 4 线程，单进程 |

---

## 快速开始

### 环境要求

- Python 3.11+（开发与验收在 3.13 上跑通；若用 3.13，`Pillow==10.4.0` 可能装不上，见[常见问题](#常见问题)）
- 不需要 Node、不需要数据库服务

### 安装

```bash
python -m venv venv
venv/bin/pip install -r requirements.txt      # Windows: venv\Scripts\pip install -r requirements.txt
```

### 配置

```bash
cp .env.example .env
# 三把密钥各生成一次，写进 .env（SECRET_KEY / DATA_ENC_KEY / BIDX_KEY）
python -c "import secrets;print(secrets.token_hex(32))"
```

> **密钥必须离线备份，且与数据库备份分开存放。** 只拿到 `forum.db` 而没有 `DATA_ENC_KEY`，任何内容都读不出来。

### 初始化并启动

```bash
python init_db.py     # 建表 + 唯一站主 + 初始版块（可重复执行）
python run.py         # Waitress，默认 127.0.0.1:8000
```

### 首次登录

1. 用户名 `owner`，密码为 `.env` 里的 `OWNER_INIT_PASSWORD`；
2. 登录墙会强制走完：**改密 → 绑定 TOTP（扫码 + 6 位动态码）→ 抄下 10 个一次性恢复码 → 进入论坛**；
3. 之后在「后台 → 账号管理 → 开新账号」建号。未配置 SMTP 时，页面会显示一次性临时密码（首登强制改密）。

### 可选：本地离线依赖

仓库里曾附带 `.deps/`（`pip install --target .deps`）用于离线环境；`bootstrap.py` 会自动把它加入 `sys.path`。
现在 `.deps/` 已被 `.gitignore` 忽略，克隆后按上面的 `pip install -r requirements.txt` 安装即可；`bootstrap.py` 找不到目录时不会做任何事。

---

## 配置项

全部通过环境变量注入（systemd `EnvironmentFile` 或 `.env`），`.env` 已加入 `.gitignore`。

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `SECRET_KEY` | 随机临时值 | 会话与 CSRF 签名；未设置时启动会警告，仅适合本地调试 |
| `DATA_ENC_KEY` | 无 | 字段加密主密钥（64 位 hex）；缺失或与库内自检值不符则拒绝启动 |
| `BIDX_KEY` | 无 | 盲索引 HMAC 密钥（64 位 hex） |
| `OWNER_INIT_PASSWORD` | 无 | `init_db.py` 创建站主时使用 |
| `SITE_NAME` | `豆浆论坛` | 站名，显示在标题与页眉 |
| `SITE_URL` | `https://90.example.com` | 生成激活/重置链接的基地址；以 `https://` 开头时自动开启 Secure Cookie |
| `DOCS_URL` | `https://docs90.sadscn.com` | 未登录访问 `/about` 时 302 跳转的公开文档站地址（登录后改为站内渲染） |
| `SESSION_COOKIE_SECURE` | 由 `SITE_URL` 推断 | 本地 http 调试可设 `0` |
| `TRUST_PROXY` | `0` | 反向代理后设为 `1`，从 `X-Forwarded-For` 取真实 IP |
| `FORUM_DATA_DIR` | 项目根目录 | 数据目录 |
| `FORUM_DB` | `<DATA_DIR>/forum.db` | 数据库路径 |
| `FORUM_UPLOADS` | `<DATA_DIR>/uploads` | 上传目录 |
| `SMTP_HOST` / `SMTP_PORT` | 空 / `465` | 465 走 SSL，587 走 STARTTLS；留空则降级为线下发临时密码 |
| `SMTP_USER` / `SMTP_PASS` / `MAIL_FROM` | 空 | 发信账号与默认发件人（可带显示名，如 `豆浆论坛 <admin@example.com>`） |
| `MAIL_FROM_NOREPLY` | 空 | 密码类邮件（重置密码）的发件人；留空回退到 `MAIL_FROM` |
| `CODECARD_MIN_ROLE` | `member` | 可用代码卡片的最低角色 |

代码内约定（`app/config.py`）：`POST_INTERVAL_SECONDS=15`、`LOGIN_MAX_FAILURES=5`、`REPORT_DAILY_LIMIT=10`、`NAME_CHANGE_LIMIT=2`、`NAME_CHANGE_WINDOW_MONTHS=5`。

---

## 使用说明

面向普通用户的完整手册在 [`docs/使用指南.md`](docs/使用指南.md)，只讲操作与体验，不涉及实现细节，内容包括：

- 账号与角色（**访客 / 会员 / 贡献者 / 管理员 / 站主**）、**自助注册**与注册说明页（邮箱框会建访客号、按邮箱状态发激活 / 重置邮件，站主在后台把访客改为会员即开通）
- 第一次使用（激活并自动登录 / 改密 / 绑定 2FA / 恢复码）；未登录访问 `/about` 的去向
- 界面导览、浏览与搜索，**按时间 / 按热度排序**，以及**版块访问级别（最低角色）**
- 发帖、Markdown 语法（含图片裁剪与旋转、对齐、正文内嵌代码卡片）、楼层规则、编辑与删除、**帖子可见性（给谁看 / 不给谁看）**、**帖子协议与站点版权**
- 图片上传与头像处理、**任意类型附件（含无扩展名 / 可执行文件，≤20MB，按下载返回）**、**附件防盗链与引用主题可见性**、@提及与通知、收藏 / 草稿 / 点赞（含**主题点赞**）
- 个人主页与设置（头像 / 头衔 / 背景 / 2FA）、**改名规则与额度**、**发帖限额（按用户 / 版面 / 角色）**、举报流程
- 隐私与安全建议、常见问题速查（完整 FAQ 见 [`docs/user/faq.html`](docs/user/faq.html)）

同一份文档由 `/about` 路由渲染成站内「指南」页面（顶栏与页脚都有入口），**改 `docs/使用指南.md` 即改页面**，不需要改模板。未登录访问 `/about` 不会渲染站内页面，而是 302 到公开文档站（`DOCS_URL`）。**论坛站内只渲染用户文档；开发者文档只在公开文档站提供。**

---

## 文档站

公开文档站 <https://docs90.sadscn.com> 是 GitHub Pages 托管的纯静态站（源码在 `docs/`，无构建步骤、无外部 CDN）。站点按读者分成两部分：

- **用户文档**（`docs/user/`）：面向普通会员，只讲操作与体验；`docs/user/guide.html` 与站内 `/about` 渲染的 `docs/使用指南.md` 同源；
- **开发者文档**（`docs/dev/`）：架构、加密与盲索引、权限与可见性判定、数据模型、路由、部署、安全与验收，以仓库当前代码为准。

目录结构：

```text
docs/
  index.html          文档首页：用户 / 开发者两栏入口
  user/
    index.html        用户文档首页 / 目录
    guide.html        使用指南（与 docs/使用指南.md 同源）
    faq.html          用户常见问题
  dev/
    index.html        开发者文档首页：快速开始 / 配置项 / 测试与验收
    architecture.html 架构与实现要点
    reference.html    参考手册（数据模型 / 路由 / 常量）
    deployment.html   部署与运维
    security.html     安全模型
  使用指南.md         站内 /about 渲染的用户手册（唯一真源）
  assets/             site.css / site.js（无构建、无外部 CDN）
  404.html            自定义 404
  CNAME               自定义域名 docs90.sadscn.com
  .nojekyll           关闭 GitHub Pages 的 Jekyll 处理
  architecture.html、deployment.html、reference.html、security.html、
  getting-started.html、guide.html、faq.html
                      拆分前旧路径的跳转页（meta refresh 到 docs/user/ 或 docs/dev/）
```

文档站自检：

```bash
python check_docs.py   # 递归扫描 docs/ 下所有 HTML：标签闭合、样式脚本引用、内部链接与跳转目标
```

---

## 项目结构

```text
app/
  __init__.py     应用工厂：登录墙（首登改密 / 2FA 门禁）、蓝图注册、模板过滤器、
                  错误页、启动密钥自检、SQLite PRAGMA、轻量迁移
  config.py       配置（环境变量优先，其次 .env）
  crypto.py       AES-256-GCM 字段加密、HMAC 盲索引、token 哈希、密钥指纹
  extensions.py   db / login_manager / csrf 单例
  models.py       与 DDL 对应的全部模型 + Encrypted 透明加密列
  names.py        名称规则（用户名/昵称）、5 个月滚动改名额度
  limits.py       发帖限额：按用户 / 版面 / 角色的滚动时间窗配额与计数
  helpers.py      Markdown+bleach 渲染、@提及、限速、头衔颜色校验、分页
  mail.py         SMTP 发信（465 SSL / 587 STARTTLS），未配置时降级
  auth.py         登录/退出、2FA、激活/找回、自助注册、改密、个人设置、改名、注册说明页
  forum.py        版块、主题、楼层、编辑、软删除、收藏、草稿、搜索、主页、沙箱、举报、指南页
  admin.py        举报处理、版块、置顶加精、头像治理、代码卡片下架、发帖限额、站主账号管理、注册页说明编辑
  attachment.py   鉴权解密输出（内联/下载、nosniff）
  api.py          点赞、上传、草稿、代码卡片、通知未读/已读
  templates/      Jinja2 模板（含 base 与宏、深色模式、沙箱卡片）
  static/         style.css / main.js / default-avatar.svg
docs/
  使用指南.md      用户手册唯一真源（同时由站内 /about 渲染）
  index.html       文档首页：用户 / 开发者两栏入口（GitHub Pages 源目录）
  user/            用户文档：index / guide / faq
  dev/             开发者文档：index / architecture / reference / deployment / security
  assets/          site.css / site.js（无构建、无外部 CDN）
  404.html         自定义 404
  CNAME            自定义域名 docs90.sadscn.com
  architecture.html、deployment.html 等
                   拆分前旧路径的跳转页（meta refresh 到 user/ 或 dev/）
init_db.py        建表 + 站主 + 初始版块
init_official.py  创建站点官方号 admin（密码同站主、2FA 独立）
announce.py       以官方号在公告版发一条通知（发版时由部署脚本调用）
run.py            Waitress 启动
bootstrap.py      本地 .deps/ 引导（可选，不存在时无副作用）
rotate_keys.py    密钥在线轮换（全量重加密 + 盲索引重建 + 上传文件重加密）
reset_2fa.py      站主 2FA 应急重置（本机执行，写 audit.log）
verify.py         端到端验收（332 项）
verify_ops.py     运维验收（10 项：轮换 / 旧密钥拒启动 / 初始化幂等）
check_docs.py     文档站自检：递归扫描 docs/ 下所有 HTML 的内部链接、标签闭合与样式脚本引用
```

---

## 架构与实现要点

### 请求流水线

```
请求 → 安全响应头 → 登录墙 before_request → 蓝图视图 → Jinja2 渲染
                     ├─ 未登录：跳 /login（半登录 2FA 会话只放行 /login/2fa）
                     ├─ 需改密：只放行改密页
                     └─ 管理岗未绑 2FA：只放行绑定页
```

登录墙是"默认拒绝"的：`OPEN_ENDPOINTS` 白名单之外的所有路由都要求已登录且账号可用。白名单里是登录 / 2FA / 激活 / 找回、注册说明页 `/register`、使用指南 `/about` 与静态资源；`/about` 视图自身还会判断：未登录时 302 到 `DOCS_URL`（公开文档站），登录后才渲染 `docs/使用指南.md`。登录成功后再过 `GUEST_ALLOWED`（访客白名单）与测试账号只读拦截，访客越权统一 403。

### 字段级加密

`models.Encrypted` 是一个 SQLAlchemy `TypeDecorator`：写入时 `AES-256-GCM(明文)`，读出时解密，业务代码看到的是普通字符串。

加密覆盖：用户名、昵称、邮箱、头衔、TOTP 密钥、主题标题与正文、回复正文、草稿、附件原名、代码卡片代码、举报补充说明与处理备注。

因为密文无法直接比较，用户名/昵称/邮箱额外存一列 `*_bidx`：`HMAC-SHA256(BIDX_KEY, 规范化值)`。它只能回答"是否同一个人"，不能反推原文——登录、@提及、唯一性校验都走盲索引。

启动时校验 `meta.enc_check`：库里存的是固定串的密文，启动时用当前密钥解密并与明文比对，不匹配直接 `RuntimeError` 拒绝启动，避免"用错密钥悄悄写坏数据"。

### 密钥轮换

`rotate_keys.py` 在同一事务里用新密钥重写所有密文列、重建全部盲索引、原子替换加密的上传文件，最后更新密钥指纹。失败不会留下半新半旧的数据；轮换前后都能正常读写。

### 权限模型

角色等级 `ROLE_RANK = guest 0 / member 1 / contributor 2 / admin 3 / owner 4`，`ROLE_LABELS` 对应「访客 / 会员 / 贡献者 / 管理员 / 站主」，“管理岗”指 admin + owner。**访客（guest，rank 0）**是自助注册后的初始角色：登录墙放行后还要过 `GUEST_ALLOWED` 白名单，只允许 `auth.profile`、`auth.change_password`、`auth.setup_2fa`、`auth.delete_account`、`auth.logout` 与 `static`，访问其它任何端点一律返回 **403**；站主在「后台 → 账号管理」把访客改成「会员」即完成开通。站主也可以直接手动开号（可选方式）。

| 能力 | guest | member | contributor | admin | owner |
|------|:-----:|:------:|:-----------:|:-----:|:-----:|
| 个人设置 / 改密 / 绑定 2FA / 注销自己的账号 / 退出 | ✓ | ✓ | ✓ | ✓ | ✓ |
| 浏览 / 发帖 / 回帖 / @提及 / 点赞（主题与回复） / 收藏 | — | ✓ | ✓ | ✓ | ✓ |
| 头衔与颜色 | — | — | ✓ | ✓ | ✓ |
| 全站背景（颜色 / 图片） | — | — | ✓ | ✓ | ✓ |
| 个人主页背景 | — | ✓ | ✓ | ✓ | ✓ |
| 举报处理 / 置顶加精 / 下架卡片 / 发帖限额 | — | — | — | ✓ | ✓ |
| 开号 / 封禁 / 改角色 / 重置密码 | — | — | — | — | ✓ |
| 强制 2FA | — | — | — | ✓ | ✓ |

访客访问白名单外的页面（包括首页、版块、主题、搜索、附件等）一律 **403 错误页**，不是 404；这与后台越权统一 404 的语义不同：访客身份是公开的“已注册未开通”状态，直说没有权限即可，不需要隐藏页面是否存在。

蓝色系（HSV 色相 180°~270° 且饱和度 ≥0.2）头衔只有管理岗可以拥有，服务端校验，不是靠前端隐藏。

后台路由（`/admin` 系列）对越权访问统一返回 **404** 而不是 403：普通会员打不开任何后台页面，管理员也打不开站主专属页面（开号、封禁、改角色、重置 2FA、注销、编辑注册说明等），页面都显示「页面不存在」，不暴露后台结构。

### 列表排序与主题热度

首页「最新主题」与版块列表顶部都有「按时间 / 按热度」切换，对应 URL 参数 `?sort=hot`；缺省或非法值一律回落 `time`。

- **按时间**（`sort=time`）：`is_pinned DESC, last_reply_at DESC`；
- **按热度**（`sort=hot`）：`is_pinned DESC, 热度 DESC, last_reply_at DESC`；
- **置顶永远最前**：两种排序都先按 `is_pinned` 降序，再做主题排序；
- **热度公式**（`app/forum.py::_hot_order()`）：`reply_count × 3 + 主题点赞数 × 4 + (is_digest ? 25 : 0)`；主题点赞存在 `topic_likes`（`(user_id, topic_id)` 复合主键），用关联子查询计数，同分时按最后回复时间兜底。

主题页标题下方有 ♥ 按钮：点击后 `POST /api/topic/<tid>/like` 切换点赞 / 取消（无则创建、有则删除，幂等切换），返回 `{liked, count}`，页面上的计数实时更新；点赞数直接计入上面的热度。看不到或已删除的主题，该接口返回 404。

### 版块访问级别与主题可见性

内容可见性有两道门，**取最严格，版块门槛优先于主题可见性**：先过版块门槛，再过主题可见性。

- **版块门槛**（`boards.min_role`）：取值 `member / contributor / admin / owner`（`ROLE_RANK` 里还有 `guest=0`，后台下拉也会列出，但访客除个人设置外一律 403，实际用不到），按角色 rank 比较。低于门槛时：首页版块列表与发帖页下拉都不出现该版块；直连 `/b/<slug>`、版块内主题、发帖、回帖一律 404。后台「版块管理」可新建 / 修改门槛；初始版块里的「测试版块」（slug `test`）就是 `min_role=admin`，仅管理员及以上可见。
- **主题可见性**（`topics.visibility`）：
  - `public` 公开：所有能进版块的人可见；
  - `private` 私密：仅作者、管理员、站主；
  - `allow` 指定可见：仅作者、管理岗与 `topic_visibility_users(kind=allow)` 名单内的用户；
  - `deny` 对部分人隐藏：作者、管理岗与名单外用户可见。
- **名单**（`topic_visibility_users`）：给谁看 / 不给谁看各最多 `MAX_VISIBILITY_USERS = 20` 人；用用户名或昵称填写（与登录、@提及同一套查找），中英文逗号分隔，重复自动去重；名单里有不存在的用户或超过 20 人会拒绝保存。只有对应的可见性模式使用对应名单，另一个输入框忽略；改回公开 / 私密会清空名单。
- **回复继承主题可见性**：回复没有独立可见性设置，能看见主题才能回帖。
- **判定**：`Topic.is_visible_to()`（管理员 / 站主与作者放行）与 `helpers.can_access_board()` 二者都为真才可见；列表查询统一走 `helpers.visible_to_query()`（首页、版块列表、搜索、收藏、个人主页），不满足时列表不出现、直连 404。管理员不受主题可见性限制，但**仍受版块门槛约束**；作者始终可见自己的主题（前提是仍满足版块门槛）。
- **后台**：发帖 / 编辑主题页都能设置可见性与名单；管理员可以改他人主题的可见性（审核用途）。

### 名称体系

- 用户名：`^[A-Za-z0-9][A-Za-z0-9-]{0,30}[A-Za-z0-9]$`，登录标识；
- 昵称：`^[A-Za-z0-9_\-\u4e00-\u9fa5]{2,20}$`，展示名，可留空；
- 两者**跨表唯一**：昵称不能等于别人的用户名，反之亦然（都在盲索引上查）；
- 界面统一用 `User.display_name`（昵称优先），个人主页与后台额外标 `@用户名`；
- 改名额度按自然月滚动（`minus_months` / `plus_months`），用户名与昵称**共用 2 次/5 个月**，同时改两项消耗 2 次；改名必须验当前密码；`name_changes` 只记"谁、改了哪项、何时"。

### 发帖限额

限额分两层，管理员在「后台 → 发帖限额」设置：

**① 按用户**（`post_limits`）：某人在某版面 / 全站，窗口内最多几帖。
**② 按版面 / 角色**（`board_limits`）：整版对所有人、或整版对某个角色、或全站对某个角色。

- 参数：时间窗（1 分钟 ~ 90 天）+ 窗内最多几帖（1 ~ 10000）；
- 计数：主题 + 回复，**含已软删除内容**（删帖不能重置额度）；
- 优先级：指定用户 > 角色规则 > 全部用户；版面规则 > 全站规则；停用即回落；
- 拦截：发主题 / 回帖时校验，提示规则与"预计何时可再发"；发帖页与回帖框显示剩余额度；
- 豁免：**站点官方号不受任何限额约束**；
- 权限：管理员可设普通账号，管理岗与站主只有站主能设，站主自身不受限。

### 账号类型

| 类型 | 判定方式 | 权限 |
|------|---------|------|
| 会员 / 贡献者 / 管理员 / 站主 | `users.role` | 见上表权限矩阵 |
| **访客（guest，rank 0）** | `users.role = "guest"`（自助注册后的默认角色） | 只能访问个人设置 / 改密 / 2FA / 注销 / 退出，其它任何页面 **403**；站主在后台改为「会员」后即按会员权限使用 |
| **测试账号** | 用户名中含 `test`（不区分大小写） | 只读：可浏览版块、主题、个人主页，不能发帖/回帖/点赞/收藏/举报/改资料（改密码除外） |
| **站点官方号** | `users.is_official = 1`（用户名 `admin`） | 权限同贡献者；发帖不限量；2FA 独立；站主不能封禁/降级/限额/重置它；用于发布版本公告 |

- 测试账号在登录墙处统一拦截写请求（`POST` 等）并禁止打开发帖/编辑页，前端同时隐藏写操作入口；
- 官方号由 `init_official.py` 创建：密码复制站主当前的密码哈希（因此与站主一致），两步验证独立绑定；
- 每次发版由部署脚本调用 `announce.py`，以官方号在「公告与反馈」版发一条加精通知（不置顶，提交信息作为正文）；**每发一篇新公告会自动取消旧公告的加精，精华区只保留最新一篇**。

### 注册说明页、自助注册与开号邮件

`/register` 在登录墙之外（列在 `OPEN_ENDPOINTS` 里）：页面顶部是「加入 <站名>」说明，正文按 Markdown 渲染，由站主在「后台 → 注册页说明」（`/admin/register`）编辑，存在 `meta` 表的 `register_intro` 键里；没有记录或内容留空时回落到 `app/auth.py::DEFAULT_REGISTER_INTRO` 的内置说明。**已登录用户访问 `/register` 直接 404**，站内不会出现「再注册一个」的入口；登录页有「注册说明」链接，未登录时可看。

页面尾部的邮箱框现在是**自助注册入口**，提交后按邮箱状态分支：

| 情况 | 处理 |
|------|------|
| 邮箱格式不合法 | 提示「邮箱格式不正确」，不查库 |
| 邮箱没有对应账号 | 创建 `role="guest"` 的访客账号（用户名由邮箱 `@` 前部分自动生成，重名加随机后缀；`must_change_password=False`），签发 48 小时有效的激活令牌并发送激活邮件 |
| 账号存在但未激活（或还没有密码哈希） | 重新签发 48 小时有效的激活令牌，发送激活邮件（不重复建号） |
| 账号已激活 | 签发 30 分钟有效的重置令牌，发送重置密码邮件 |
| 站点未配置 SMTP | 已有账号：提示直接联系站主；新邮箱：账号会建出来但激活邮件发不出去，页面提示「邮件发送失败」，需站主手动发信或改为手动开号 |
| 同一邮箱重复提交 | 作废同类旧令牌，以最新邮件为准 |
| 同一 IP 每小时超过 5 次 | 提示操作过于频繁（`helpers.limiter`，按 IP 的滑动窗口；只约束“账号已存在、走发信分支”的提交） |

访客在 `/activate/<token>` 设置密码后，`auth.activate()` 把 `is_active` 置真并**自动 `login_user()` 登录为访客**，随后 302 到 `/settings/profile`，页面提示「账号已激活并已登录；当前为访客权限，等待站主开通」。此时除个人设置 / 改密 / 2FA / 注销 / 退出外的页面都会 403，直到站主在「后台 → 账号管理」把角色改为「会员」。站主也可以走手动开号（后台「开新账号」）：配了 SMTP 发激活邮件，没配则显示一次性临时密码并强制首登改密。

两种令牌都复用 `email_tokens`（只存 SHA-256、一次性、签发时作废同类旧令牌），链接分别指向 `/activate/<token>` 与 `/reset/<token>`。

### 内容渲染与 XSS

Markdown → HTML 后经 bleach 白名单（`p/strong/em/blockquote/code/pre/a/ul/ol/li/h1-h6/table/img/span/sup/sub` 等），只允许 `http/https/mailto` 协议；`@提及` 在清洗后的文本节点上替换成站内链接，跳过 `<pre>/<code>/<a>`。

### 图片裁剪与正文语法

**前端 canvas 裁剪**（`app/static/main.js`）：所有带 `data-upload-purpose` 的图片输入（正文图片、头像、背景）在选中文件后先打开裁剪框，用 Pointer Events 在图上拖动框选。点「旋转 90°」把当前图顺时针转 90° 后重新打开裁剪框（可连续点，每次转 90°，旋转后需要重新框选）；点「确认裁剪」时按 `naturalWidth / offsetWidth` 把显示坐标换回原图坐标，画进 `<canvas>` 再 `toBlob` 成 PNG 上传（带上 `cropped=1`）；点「使用原图」直接上传原文件；点「取消」清空本次选择。

**头像归一化**（`app/api.py`）：前端传了 `cropped=1` 时，服务端认为构图已由用户确认，只把图等比缩放到 256 以内，再用白底补成 256×256 方形（不裁切、不丢边缘）；只有没带 `cropped=1` 的旧路径（如直接「使用原图」或非前端上传）才居中裁 256×256。两种结果统一转 JPEG 加密落盘。

**图片对齐标记**：渲染前 `_preprocess_images()` 把 `![alt](url){align=left}`、`{align=center}`、`{align=right}` 转成带 `data-align` 的 `<img>`，bleach 白名单保留该属性；清洗后 `_wrap_aligned_images()` 再包一层 `<span class="img-align-…">`，由 CSS 控制对齐。不写标记的图片不包裹，保持默认行内。

**正文内嵌卡片**：`_inline_cards()` 把 `[[card:N]]` 替换为 `iframe` 沙箱（`sandbox="allow-scripts"`，无 `allow-same-origin`）；不存在或已下架的卡片渲染成 `[代码卡片不可用]`，超出 `MAX_INLINE_CARDS = 7` 的标记按原文保留。保存 / 编辑时 `app/forum.py::_valid_post_text()` 先用 `count_card_markers()` 校验上限，超过即提示「正文最多放 7 个代码卡片（[[card:编号]]）」并拒绝保存。展示主题时，`inline_card_ids()` 汇总主题与当前页回复中引用到的卡片 id，据此把已内嵌的卡片从主题底部 / 楼层底部的卡片列表里剔除，避免重复展示。

### 代码卡片沙箱

用户 HTML/CSS/JS 放在 `iframe sandbox="allow-scripts"`（**没有** `allow-same-origin`）里，同时下发 CSP：

```
default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline';
img-src data: blob:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'
```

即没有网络请求、没有 Cookie、不能跳转。下架只置 `is_disabled`，原代码保留备查。

### 附件上传与输出

编辑器「插入附件」走 `POST /api/upload`（`purpose=file`）。`api.RULES` 里 `file` 一项是 `(None, 20MB, "file")`：**不限制扩展名**，没有扩展名的文件、可执行文件都可以上传，单文件上限 20MB。上传成功后返回 `{id, kind, url}`，前端在光标处插入 `[安全化文件名](/attachment/<id>)`（文件名里的 `[` `]` `(` `)` 会被替换成 `_`）；正文里就是普通 Markdown 链接，可以改显示文字、移到任意位置、放多个。

输出统一走 `/attachment/<aid>`，在登录墙之后：

- `kind=file` 的附件以 `Content-Disposition: attachment` 下载，配合 `X-Content-Type-Options: nosniff`，**不会在浏览器里内联打开或执行**；图片 / 头像 / 背景等 `kind=image/avatar/site_bg/profile_bg` 内联输出；
- 附件需要登录才能下载，并校验同源 Referer（防盗链）；未登录访问先被登录墙 302 到登录页；
- **被主题引用的附件按主题可见性鉴权**：保存 / 编辑主题与回复时，`app/forum.py::_sync_attachment_topics()` 扫描正文里出现的 `/attachment/<id>`，把「附件 → 主题」引用关系重建进 `attachment_topics`。下载时若该附件被至少一个主题引用，要求当前用户**至少能看到其中一个引用它的主题**（主题已删除或不可见都不算），否则 404；没被任何主题引用的附件（如头像、背景、旧帖残留）仍只需登录 + 同源 Referer；
- 防盗链：校验 `Referer` 的 host 必须等于当前站点 host。复制地址直接打开（无 `Referer`）、外站页面引用（跨站 `Referer`）一律 404，不暴露资源是否存在；
- 附件本体用 `DATA_ENC_KEY` 整体加密落盘，库里只存随机 `stored_name`，原名加密保存；
- 但浏览器「另存图像」**技术上无法禁止**：保存的是已经加载并解密到本地的副本，服务端只能在请求层面限制来源。想保护图片，不要上传敏感原图，必要时加可见水印。

### 其他约定

- **楼层**：主题正文即 1 楼，回复从 2 楼开始；楼层号在事务内 `max(floor)+1`，`UNIQUE(topic_id, floor)` 冲突时重试一次；软删除保留占位、楼号不重排。
- **通知**：`UNIQUE(user_id, post_id)` + 代码层查重覆盖"首楼"（主题正文不是 `posts` 行，因此通知表额外有可空 `topic_id`）。
- **搜索**：内容加密，无法建全文索引，改为应用内解密扫描（最新 5000 个主题；命中不足 100 时再扫描最新 5000 条回复，最终最多返回 100 个主题）。
- **限速**：登录失败、TOTP 失败、发帖间隔走单进程内存滑动窗口（窗口长度在 `helpers.py` 的 `LOGIN_WINDOW` / `TOTP_WINDOW`），举报次数则是按自然日查库计数；多进程部署时登录/发帖限速需改用 Nginx `limit_req`。
- **迁移**：`_startup_checks()` 里 `create_all()` → `_ensure_schema()`，老库只做 `ALTER TABLE ADD COLUMN` 和 `CREATE INDEX IF NOT EXISTS`，不重建表、不动数据。

---

## 数据模型

| 表 | 用途 | 关键列 |
|----|------|--------|
| `users` | 账号 | `username_enc` / `username_bidx` / `nickname_enc` / `nickname_bidx` / `email_enc` / `password_hash` / `role`（guest/member/contributor/admin/owner） / `totp_secret_enc` / `is_deleted`、`banned_until`（注销 / 定时封禁） |
| `meta` | 键值元数据 | `enc_check` 密钥指纹；`register_intro` 注册页说明（公开文案，明文 Markdown，不加密） |
| `boards` | 版块 | `slug`、`sort_order`、`min_role`（访问级别：member/contributor/admin/owner） |
| `topics` | 主题 | `board_id`、`author_id`、`title_enc`、`content_enc`、`license`（协议，NULL=跟随站点默认）、`visibility`（public/private/allow/deny）、`is_pinned/is_digest/is_deleted`、`last_reply_at` |
| `topic_visibility_users` | 主题可见性名单 | `topic_id` + `user_id` 唯一、`kind`（allow / deny） |
| `posts` | 回复（楼层） | `topic_id` + `floor` 唯一、`content_enc` |
| `likes` / `topic_likes` / `favorites` | 回复点赞 / 主题点赞 / 收藏 | 复合主键（`likes` 为 `user_id + post_id`，`topic_likes` 为 `user_id + topic_id`）；主题点赞数参与热度计算 |
| `drafts` | 草稿 | `user_id`、`board_id`、加密标题正文 |
| `attachments` | 附件元数据 | `stored_name`（随机名）、`orig_name_enc`、`mime`、`size`、`kind`（image/file/avatar/site_bg/profile_bg） |
| `attachment_topics` | 附件 → 主题引用 | `attachment_id` + `topic_id` 复合主键；保存 / 编辑主题与回复时按正文 `/attachment/<id>` 重建，下载附件时按它判断“至少能看到一个引用主题” |
| `code_cards` | 代码卡片 | `topic_id`、可空 `post_id`、加密 html/css/js、`is_disabled` |
| `reports` | 举报（永不可删） | `target_type` + 逻辑外键 `target_id`、`reason`、`status`、`handle_note_enc` |
| `notifications` | 站内通知 | `kind`（mention/report）、`topic_id` / `post_id` / `report_id` |
| `recovery_codes` | 2FA 恢复码 | 只存 `sha256`，用后置 `used_at` |
| `email_tokens` | 激活 / 重置令牌 | 只存哈希、`expires_at` |
| `name_changes` | 改名记录 | `user_id`、`kind`、`changed_at` |
| `post_limits` | 按用户的发帖限额 | `user_id` + 可空 `board_id`、`max_posts`、`window_seconds`、`is_enabled` |
| `board_limits` | 按版面 / 角色的发帖限额 | 可空 `board_id`、可空 `role`（空=全部用户）、`max_posts`、`window_seconds` |

---

## 路由一览

### 页面

| 路径 | 方法 | 说明 | 权限 |
|------|------|------|------|
| `/` | GET | 首页：版块、最新主题、统计（版块与主题按可见性过滤；`?sort=time\|hot` 切换最新主题排序） | 登录 |
| `/b/<slug>` | GET | 版块主题列表（低于版块最低角色 404；`?sort=time\|hot` 切换排序，置顶始终最前） | 登录 |
| `/topic/<tid>` | GET | 主题与楼层（版块门槛 + 主题可见性不满足时 404） | 登录 |
| `/topic/new` | GET/POST | 发主题（版块低于门槛时 404） | 登录 |
| `/topic/<tid>/reply` | POST | 回帖 | 登录 |
| `/topic/<tid>/edit`、`/post/<pid>/edit` | GET/POST | 编辑 | 作者 / 管理岗 |
| `/topic/<tid>/delete`、`/post/<pid>/delete` | POST | 软删除 | 作者 / 管理岗 |
| `/topic/<tid>/favorite` | POST | 收藏切换 | 登录 |
| `/favorites`、`/drafts`、`/drafts/<did>/delete` | GET/POST | 收藏与草稿 | 登录 |
| `/notifications` | GET | 通知 | 登录 |
| `/search` | GET | 解密搜索 | 登录 |
| `/user/<uid>` | GET | 个人主页 | 登录 |
| `/about` | GET | 使用指南：未登录 302 到 `DOCS_URL`，登录后渲染 `docs/使用指南.md` | 公开 |
| `/report` | POST | 举报 | 登录 |
| `/sandbox/<cid>` | GET | 代码卡片沙箱 | 登录 |
| `/attachment/<aid>` | GET | 解密输出附件（需本站 `Referer`，否则 404；`kind=file` 按下载返回，其余内联）；被主题引用时要求至少能看到一个引用主题 | 登录（访客 403；被引用附件的引用主题需对当前用户可见） |
| `/login`、`/login/2fa` | GET/POST | 登录与两步验证 | 公开 |
| `/register` | GET/POST | 注册说明页 + 自助注册：填邮箱即创建访客账号并发 48 小时激活邮件；已存在邮箱按状态发激活 / 重置邮件 | 公开（已登录访问 404） |
| `/logout` | GET | 退出 | 登录 |
| `/activate/<token>`、`/forgot`、`/reset/<token>` | GET/POST | 激活（设置密码后自动登录为访客并跳到 `/settings/profile`）、找回 | 公开 |
| `/settings/password`、`/settings/profile`、`/settings/name` | GET/POST | 个人设置、改名（`/settings/name` 对访客不开放，访客只能看资料 / 改密 / 2FA / 注销） | 登录 |
| `/settings/2fa` | GET/POST | 绑定 / 重置自己的 2FA | 登录（仅管理岗可提交，普通会员 403） |

表中「登录」对访客不适用：访客只能访问 `/settings/profile`、`/settings/password`、`/settings/2fa`、`/settings/delete`、`/logout` 与 `static`（`GUEST_ALLOWED`），访问其它页面一律 **403**。

### 接口（JSON）

| 路径 | 方法 | 说明 |
|------|------|------|
| `/api/post/<pid>/like` | POST | 回复点赞 / 取消 |
| `/api/topic/<tid>/like` | POST | 主题点赞 / 取消，返回 `liked` 与 `count`，计入热度 |
| `/api/upload` | POST | 上传（图片 / 头像 / 背景 / 任意类型附件；`purpose=file` 不限扩展名、≤20MB） |
| `/api/draft` | POST | 保存草稿 |
| `/api/codecard` | POST | 创建代码卡片 |
| `/api/notifications/unread` | GET | 未读数 |
| `/api/notifications/read` | POST | 标记已读 |

### 管理后台

| 路径 | 方法 | 说明 | 权限 |
|------|------|------|------|
| `/admin` | GET | 后台首页（统计、最近举报、限额数） | 管理岗 |
| `/admin/reports`、`/admin/reports/<rid>/handle` | GET/POST | 举报处理 | 管理岗 |
| `/admin/boards` | GET/POST | 版块管理（含最低角色 `min_role`） | 管理岗 |
| `/admin/topic/<tid>/pin`、`/digest` | POST | 置顶 / 加精 | 管理岗 |
| `/admin/codecard/<cid>/disable` | POST | 下架代码卡片 | 管理岗 |
| `/admin/users/<uid>/avatar/reset` | POST | 重置头像 | 管理岗 |
| `/admin/limits`、`/admin/limits/<uid>` | GET/POST | 发帖限额列表 / 编辑 | 管理岗 |
| `/admin/limits/<uid>/<lid>/toggle`、`/delete` | POST | 启用停用 / 删除限额 | 管理岗 |
| `/admin/users`、`/admin/users/new` | GET/POST | 账号列表 / 手动开号（可选的开号方式） | 站主 |
| `/admin/register` | GET/POST | 编辑注册说明页正文（Markdown，存 `meta.register_intro`） | 站主 |
| `/admin/users/<uid>/{ban,unban,delete,role,title,identity,reset,2fa/reset}` | POST | 封禁 / 解封 / 注销、改角色（下拉含「访客」，改为「会员」即完成开通）与身份、头衔、重置密码与 2FA | 站主 |

非管理岗访问 `/admin` 系列一律 **404**（不是 403）；管理员访问站主专属路由同样 404，不暴露后台结构。

---

## 开发指南

### 本地调试

```bash
python run.py            # Waitress（4 线程）
# 或 Flask 自带服务器（自动重载）
flask --app 'app:create_app' run --debug
```

开发库 `forum.db` 与会话都在项目根目录，`.env` 里已有本地配置（站主密码仅适合本机试跑）。

### 新增一个页面

1. 在对应蓝图（`forum.py` / `auth.py` / `admin.py`）里加 `@bp.route`，注意是否需要 `@login_required`、`@admin_required`、`@owner_required`；
2. 新建模板并 `extends "base.html"`；表单记得带 `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`；
3. 涉及新表/新列时，优先改 `models.py` 并依赖 `create_all`；给**已存在的表**加列要走 `app/__init__.py::_ensure_schema()` 的 `ALTER TABLE`；
4. 在 `verify.py` 里加检查（见下）。

### 新增一条验收检查

```python
check("名字", 条件, 实际值)          # 直接追加；脚本最后统一汇总
```

`verify.py` 用独立数据目录 `verify-out/`，不会碰开发库；`Client` 会自动记忆并带上 CSRF token，写法贴近浏览器行为。需要用真实时间的用例（改名额度、发帖限额）可以直接改数据库里的时间戳来模拟窗口滚动。

### 约定

- 日志只记 id、计数、动作，**不记明文内容、密码、token、密钥**；
- 密文列一律走 `Encrypted`，不要在业务代码里手工调 `aes_encrypt`；
- 用户可见文案统一中文，错误分类用 `flash(..., "error"/"warn"/"success"/"info")`；
- 前端不加构建步骤：样式进 `style.css`，交互进 `main.js`。

---

## 测试与验收

```bash
python verify.py        # 332 项端到端检查
python verify_ops.py    # 10 项运维检查（需先跑 verify.py）
python check_docs.py    # 文档站自检（递归检查 docs/ 下所有 HTML）
```

`verify.py` 覆盖：登录墙与 CSRF、首登改密、TOTP 全流程（错误码 / 恢复码一次性 / 重绑）、角色权限矩阵、头衔颜色、发帖与楼层、编辑删除、举报与通知、上传校验、图片对齐标记、正文内嵌代码卡片及 7 个上限、代码卡片沙箱、搜索、改名额度与昵称登录、发帖限额、测试账号只读、站点官方号、**自助注册与访客权限**（公开访问 / 已登录 404 / 说明可编辑 / 新邮箱自动建访客账号 / 激活邮件 / 激活后自动登录并跳个人设置 / 访客访问首页与版块 403 / 站主改为会员后恢复 / 未配 SMTP 与邮箱格式校验）、指南页渲染、登录限速、密文落库抽样、**版块访问级别**（四种门槛的创建 / 修改 / 越权 404）、**主题可见性**（private / allow / deny、名单上限与不存在用户、回复继承、列表 / 搜索 / 收藏 / 个人主页过滤）、**`/about` 未登录 302 到文档站**、**热度排序**（首页 / 版块 `?sort=hot`、非法参数回退按时间）、**主题点赞**（点赞 / 取消与计数、按钮渲染）、**附件**（任意扩展名 / 无扩展名 / 可执行文件按下载返回、防盗链无 Referer 与跨站 404、**attachment_topics 引用记录与“至少能看到一个引用主题”鉴权**）、**后台越权 404**。

`verify_ops.py` 覆盖：密钥轮换后可读、旧密钥拒绝启动、盲索引可查、上传文件可解密、`init_db.py` 幂等。

---

## 部署

单机 1 核 1G 即可，方案 §11 给的是 systemd + Nginx：

```ini
# /etc/systemd/system/forum.service（节选）
[Service]
User=forum
WorkingDirectory=/opt/forum
EnvironmentFile=/opt/forum/.env      # 权限 600，属主为运行服务的用户（如 forum）
ExecStart=/opt/forum/venv/bin/python /opt/forum/run.py
Restart=always
```

Nginx 负责 TLS 与 `client_max_body_size 21m`，并 `proxy_set_header X-Forwarded-For`；应用侧设 `TRUST_PROXY=1`，`SITE_URL` 用 https 域名（自动开启 Secure Cookie）。

### 备份与应急

```bash
# 数据库（一致性快照）
sqlite3 forum.db ".backup '/backup/forum-$(date +%F).db'"
tar czf /backup/uploads-$(date +%F).tgz uploads/

# 密钥轮换（先备份，新密钥离线留存）
OLD_DATA_ENC_KEY=… NEW_DATA_ENC_KEY=… OLD_BIDX_KEY=… NEW_BIDX_KEY=… python rotate_keys.py

# 站主设备全丢（需服务器控制权，写 audit.log）
python reset_2fa.py owner
```

---

## 安全说明与已知取舍

**已做的边界**

- 字段级加密 + 盲索引，数据库文件泄露不等于内容泄露（前提是密钥未泄露）；
- 启动指纹校验，密钥错误时拒绝启动而不是静默写坏数据；
- 所有写操作走 CSRF；所有输出经 Jinja2 转义或 bleach 白名单；
- 代码卡片无 same-origin、无网络、无表单提交；
- 附件按登录态输出，响应带 `nosniff`，`kind=file` 按下载返回、不内联执行；并校验 `Referer` 必须来自本站（防盗链）；被主题引用的附件还要求当前用户至少能看到一个引用主题（`attachment_topics`），未引用附件登录即可；
- 版块最低角色 + 主题可见性双层过滤，越权时列表不可见、直连 404；
- 刚注册的访客只能访问个人设置等白名单页面，其它端点统一 403；
- 后台路由越权统一 404，不暴露后台存在；
- 管理岗强制 2FA，站主账号行写保护（不能封禁/降级/重置 2FA）；
- 举报记录只增不删。

**已知取舍**

| 项 | 现状 | 影响 |
|----|------|------|
| 限速 | 单进程内存 | 多进程/多机部署需 Nginx `limit_req` |
| 搜索 | 解密扫描 | 数据量大时变慢，非全文检索 |
| 加密字段 | 无法 SQL 模糊查询/排序 | 昵称、邮箱只支持精确匹配 |
| 会话 | Flask 默认签名 Cookie | 没有服务端会话吊销列表，改密后旧会话仍在有效期内（`session_protection=strong` 缓解） |
| 恢复码 | 10 个一次性 | 全部用完只能管理员重置 2FA |
| 附件防盗链 | 校验 `Referer` + 引用主题可见性 | 浏览器「另存图像」无法禁止；复制地址直开 / 外站引用已 404；未被任何主题引用的附件登录即可下载 |
| 访客开通 | 自助注册自动建 guest 账号，需站主手动升级为 member | 站主需人工审核；开通前访客除个人设置外全部 403 |

---

## 常见问题

**Q：数据库文件被人拿走会怎样？**
A：拿不到 `DATA_ENC_KEY` 就读不出任何内容；但上传的图片、`stored_name` 等元数据仍在，所以**密钥必须与数据库分开存放**。

**Q：忘了站主密码？**
A：`init_db.py` 不会覆盖已有站主。可在服务器上用 Flask shell 重置：`python -c "from app import create_app, db; ..."`，或直接用 `reset_2fa.py` 处理 2FA 后走找回流程。

**Q：本地 Python 3.13 装不上 Pillow？**
A：`requirements.txt` 锁定的是方案版本（Pillow 10.4.0 无 3.13 轮子）。可临时放宽 `Pillow` 或换 3.11/3.12 虚拟环境。

**Q：能部署到多进程吗？**
A：可以，但要把内存限速换成 Nginx 或 Redis 级别；SQLite 建议保持单写入者（WAL 已足够小流量）。

**Q：现在的注册流程是怎样的？能改成注册后直接就是会员吗？**
A：`/register` 已经是自助注册入口：未登录访客填邮箱 → 自动创建 `role="guest"` 的访客账号并发 48 小时激活邮件 → 点链接设密码后自动登录并进入个人设置 → 站主在「后台 → 账号管理」把角色改为「会员」后才正常使用。若想让新注册账号直接拿到会员权限，把 `app/auth.py::register()` 里创建用户时的 `role="guest"` 改成 `role="member"` 即可（等同跳过人工审核）；访客 403 的拦截逻辑仍保留给后台手动设为访客的账号。仍建议保留邮箱验证与每 IP 限速，防止批量注册。

**Q：为什么新注册后什么都打不开（全是 403）？**
A：这是访客（guest）角色的正常状态。访客只允许访问个人设置、改密、2FA、注销和退出，其余页面一律 403；等站主在后台「账号管理」把角色改为「会员」后即可正常使用。不是账号坏了，也不需要重新注册。

**Q：访客怎么联系站主开通？**
A：先确认已用激活邮件里的账号名登录成功（能打开 `/settings/profile` 就说明登录正常）；然后在站点公告、注册说明页或页脚里找站主留下的联系方式。站主也可能在后台账号列表里直接看到新注册的访客账号并发起开通。

**Q：为什么我访问 `/about` 被跳到了另一个站点？**
A：未登录访问 `/about` 会 302 到公开文档站（`DOCS_URL`，默认 <https://docs90.sadscn.com>）；登录后同一地址在站内渲染 `docs/使用指南.md`。

**Q：为什么直接打开图片地址是 404？「另存图像」能禁止吗？**
A：附件输出要求 `Referer` 来自本站：复制地址直开（无 Referer）或外站引用都会 404，站内页面内嵌则正常；若附件被主题引用，还要求你能看到至少一个引用它的主题。但「另存图像」无法在技术上禁止——浏览器保存的是已加载到本地的副本。想保护图片请勿上传敏感原图，必要时加水印。

---

## 许可证

站点程序与模板代码：MIT，见 [LICENSE](LICENSE)。Copyright (c) 2026 sad_the_bee。

用户内容：版权归原作者；除帖子内另行声明外，默认按 **CC BY-NC-SA 4.0** 共享（页脚同款声明）。每帖可单独选择跟随站点默认 / CC0 1.0 / CC BY 4.0 / CC BY-SA 4.0 / CC BY-NC-SA 4.0 / CC BY-NC-ND 4.0 / 保留所有权利。

版本公告：由站点官方号发布，统一以 **CC BY 4.0** 授权；每发一篇新公告会自动取消旧公告的加精，精华区只保留最新一篇。
