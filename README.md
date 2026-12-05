# 豆浆论坛（Flask + SQLite）实现说明

按仓库根目录的 `小型论坛设计与实现方案.md`（v7）从零实现的可运行私密论坛，站点名为 **豆浆论坛**。
所有代码都在**根目录**；实现过程中没有修改任何子文件夹里的内容。

---

## 1. 快速开始（本地）

```bash
python -m venv venv
venv/bin/pip install -r requirements.txt        # Windows: venv\Scripts\pip install -r requirements.txt

cp .env.example .env                            # 已生成过 .env 可跳过
# 三把密钥各生成一次并写进 .env：
python -c "import secrets;print(secrets.token_hex(32))"

python init_db.py                               # 建表 + 唯一站主 + 初始版块
python run.py                                   # Waitress，默认 127.0.0.1:8000
```

1. 站主首登：用户名 `owner`，密码取自 `.env` 的 `OWNER_INIT_PASSWORD`；
2. 首登流程被登录墙强制引导：**改密 → 绑定 TOTP（扫码 + 6 位动态码）→ 一次性恢复码 → 进入论坛**；
3. 之后在“后台 → 账号管理 → 开新账号”建号。未配置 SMTP 时页面会显示一次性临时密码（首登强制改密）。

本仓库还带了一份本地离线依赖 `.deps/`（`pip install --target .deps`），入口脚本会通过
`bootstrap.py` 自动把它加入 `sys.path`，所以在这台机器上 `python run.py` 无需额外配置即可跑；
生产环境请按 `requirements.txt` 装进虚拟环境，`.deps/` 可以直接删掉，不产生任何影响。

本仓库已带一份本地调试用的 `.env`、`forum.db`、`uploads/`（均被 `.gitignore` 忽略）：
站主密码是 `OwnerInit#2026`，**只适合本机试跑**；正式部署请重新生成三把密钥与站主密码。

---

## 2. 目录结构

```text
app/
  __init__.py     应用工厂：登录墙（含 2FA/首登门禁）、蓝图注册、模板过滤器、
                  错误页、启动密钥自检、SQLite PRAGMA（WAL + 外键）
  config.py       配置（环境变量优先，其次 .env）
  crypto.py       AES-256-GCM 字段加密、HMAC 盲索引、token 哈希、密钥指纹
  extensions.py   db / login_manager / csrf 单例
  models.py       与 DDL 对应的全部模型 + Encrypted 透明加密列
  names.py        名称规则（用户名/昵称）、5 个月滚动改名额度
  limits.py       发帖限额：按「用户 × 版面」的滚动时间窗配额与计数
  helpers.py      Markdown+bleach 渲染、@提及、限速、头衔颜色校验、分页
  mail.py         SMTP 发信（465 SSL / 587 STARTTLS），未配置时降级
  auth.py         登录/退出、2FA、激活/找回、改密、个人设置
  forum.py        版块、主题、楼层、编辑、软删除、收藏、草稿、搜索、主页、沙箱、举报
  admin.py        举报处理、版块、置顶加精、头像治理、代码卡片下架、发帖限额、站主账号管理
  attachment.py   鉴权解密输出（内联/下载、nosniff）
  api.py          点赞、上传、草稿、代码卡片、通知未读/已读
  templates/      29 个 Jinja2 模板（含 base 与宏，服务端渲染、深色模式、沙箱卡片）
  static/         style.css / main.js / default-avatar.svg
init_db.py        建表 + 站主 + 初始版块
run.py            Waitress 启动（1 核 1G 用 4 线程）
rotate_keys.py    密钥在线轮换（全量重加密 + 盲索引重建 + 上传文件重加密）
reset_2fa.py      站主 2FA 应急重置（本机执行，写 audit.log）
verify.py         端到端验收（155 项，覆盖 §12 走查清单关键路径）
verify_ops.py     运维验收（10 项：轮换 / 旧密钥拒启动 / init_db 幂等）
```

### 名称体系（用户名 / 昵称）

| 项目 | 规则 |
|------|------|
| 用户名 | 英文字母、数字、连字符；2~32 位，首尾须为字母或数字；唯一，用于登录与 @提及 |
| 昵称 | 中文、字母、数字、下划线、连字符；2~20 位，不能有空格；唯一，可留空 |
| 展示 | 全站正常只显示昵称（未设昵称回退用户名）；个人主页与后台额外显示 `@用户名` |
| 登录 / @提及 | 用户名或昵称都可以 |
| 改名额度 | 滚动 5 个月内最多 2 次，用户名与昵称**共用**额度；同时改两项消耗 2 次 |
| 改名入口 | `/settings/name`（个人设置页顶部“修改用户名 / 昵称”）；需输入当前密码 |
| 冲突保护 | 昵称与用户名跨表互斥：不能让两个账号叫同一个名字 |
| 审计 | `name_changes` 只记录“谁 / 改的是用户名还是昵称 / 时间”，用于额度与追溯 |

老库升级时 `create_app()` 会做一次轻量迁移（`ALTER TABLE users ADD COLUMN nickname_enc / nickname_bidx` + 唯一索引 + 建 `name_changes`），不重建表、不动数据；昵称同样加密落盘，并已纳入密钥轮换。

### 发帖限额（管理员设置）

| 项目 | 说明 |
|------|------|
| 入口 | 后台首页“发帖限额”→ `/admin/limits`；账号管理列表每行也有“发帖限额”按钮 |
| 粒度 | 「某用户 × 某版面」；另可设“全站”规则作为兜底 |
| 参数 | 时间窗（分钟 / 小时 / 天，1 分钟 ~ 90 天）+ 该窗口内最多发几帖（1 ~ 10000） |
| 计数 | 主题与回复都算 1 帖；**已软删除的内容同样计数**，避免“发完就删”绕过 |
| 优先级 | 版面规则 > 全站规则；规则停用后不生效，自动回落到全站规则 |
| 拦截点 | 发新主题、发回复时校验；超限时提示规则内容与“预计何时可再发” |
| 界面提示 | 发帖页（选中版块后）与主题页回帖框显示当前窗口剩余额度 |
| 权限 | 管理员可给普通账号设置；给管理员/站主设限只有站主可以；站主自身不受限 |
| 运维 | 列表页可一键启用/停用、删除；新增与变更只写日志（操作者、目标、参数），不删帖不动内容 |

老库升级时 `post_limits` 表由 `db.create_all()` 自动补建（新表，无需 ALTER），旧数据不受影响。

---

## 3. 与方案逐项对应

| 方案章节 | 落点 |
|---------|------|
| §5 加密 | `crypto.py` + `models.Encrypted`：用户名/邮箱/头衔/TOTP 密钥/标题/正文/草稿/附件原名/卡片代码/举报说明与备注全部密文入库；用户名邮箱盲索引；启动自检 `meta.enc_check`，密钥不匹配拒绝启动 |
| §6 数据库 | `models.py` 与 DDL 一一对应（含 `PRAGMA foreign_keys=ON`、`journal_mode=WAL`）；举报无删除接口，target 为逻辑外键 |
| §7 角色 | `owner/admin/contributor/member` 四级；`admin_required` / `owner_required` / `can_modify`；站主行写保护；降级清头衔；蓝色系服务端 HSV 校验 |
| §8 路由 | 页面路由与 §8.1 对齐；JSON 接口与 §8.2 对齐（点赞/上传/草稿/卡片/通知未读） |
| §9.4 上传 | 按用途白名单 + 大小上限 + Pillow 真实格式校验 + 头像 256×256 裁剪 + UUID 随机名 + AES-GCM 加密落盘 + 鉴权输出 |
| §9.6 代码卡片 | `iframe sandbox="allow-scripts"` + 响应头与 meta 双 CSP（`default-src 'none'`，断网）；下架只置 `is_disabled`，原代码留存 |
| §9.7 2FA | 半登录会话（仅 pending uid）、±1 时间窗、6 位码、10 个一次性恢复码（只存 SHA-256、常数时间比较）、错 5 次锁 10 分钟、站主可重置管理员 2FA |
| §9.9 举报 | 理由枚举 + ≤500 字补充说明、每人每日 ≤10、同目标 pending 查重、提交即通知全部在职管理岗、处理必填备注、记录永久保留 |
| §9.10 轮换 | `rotate_keys.py` 单事务重加密 + 盲索引重建 + 上传文件原子替换 + 新密钥指纹 |
| §11 部署 | `run.py` 只监听 127.0.0.1，Nginx 终结 TLS；`.env` 由 systemd `EnvironmentFile` 注入（配置见方案 §11） |

### 两处实现取舍（已在代码注释中标明）

1. **`notifications` 增加 `topic_id`**：方案 DDL 里通知只挂 `post_id`，但“首楼”（主题正文）不是 `posts` 行。
   为使首楼的 @提及 也能去重与跳转，加了可空 `topic_id`，并用 `UNIQUE(user_id, post_id)` + 代码层查重覆盖首楼场景。
2. **楼层从 2 开始**：主题正文即 1 楼；回复楼层号 = 已有最大楼层 + 1（事务内取号，`UNIQUE(topic_id, floor)` 兜底重试）。
   软删除的回复保留楼层占位（显示“已被删除”），楼号不重排。

---

## 4. 运维

```bash
# 密钥轮换：先备份数据库与 uploads/，新密钥先离线备份
OLD_DATA_ENC_KEY=… NEW_DATA_ENC_KEY=… OLD_BIDX_KEY=… NEW_BIDX_KEY=… python rotate_keys.py

# 站主设备全丢（需服务器控制权，写 audit.log）
python reset_2fa.py owner

# 备份（方案 §11.5）
sqlite3 forum.db ".backup '/backup/forum-$(date +%F).db'"
tar czf /backup/uploads-$(date +%F).tgz uploads/
```

密钥与备份必须分开存放：只拿到 `forum.db` 与 `uploads/` 而没有 `DATA_ENC_KEY`，任何内容都读不出来。

---

## 5. 自测

```bash
python verify.py        # 155 项：登录墙/CSRF/2FA/角色/举报/上传/沙箱/@通知/改名额度/发帖限额/密文落库…
python verify_ops.py    # 10 项：密钥轮换、旧密钥拒绝启动、init_db 幂等
```

两个脚本都在 `verify-out/` 下用独立数据库与上传目录，不影响 `forum.db`。
