#!/usr/bin/env bash
# 离站加密备份：SQLite 在线备份 + uploads + .env，打包后经 rclone 加密上传到对象存储。
#
# 依赖：rclone（已配置 remote，如 `rclone config` 创建 remote 名为 offsite）、sqlite3、tar
# 环境变量（可放 /etc/forum-backup.env）：
#   FORUM_DIR=/opt/forum
#   BACKUP_REMOTE=offsite:sadscn-forum-backup
#   RCLONE_CRYPT_REMOTE=offsite-crypt:sadscn-forum-backup   # 可选：rclone crypt 加密后再传
#   RETAIN_DAYS=30
#
# 建议 systemd timer 每日 03:30 执行一次；日志写 /var/log/forum-backup.log。
set -euo pipefail

FORUM_DIR="${FORUM_DIR:-/opt/forum}"
DB="$FORUM_DIR/forum.db"
UPLOADS="$FORUM_DIR/uploads"
ENVFILE="$FORUM_DIR/.env"
REMOTE="${BACKUP_REMOTE:-}"
CRYPT_REMOTE="${RCLONE_CRYPT_REMOTE:-}"
RETAIN_DAYS="${RETAIN_DAYS:-30}"

[ -n "$REMOTE" ] || { echo "BACKUP_REMOTE 未配置" >&2; exit 1; }
command -v rclone >/dev/null || { echo "缺少 rclone" >&2; exit 1; }

STAMP="$(date +%Y%m%d-%H%M%S)"
WORK="$(mktemp -d /tmp/forum-backup.XXXXXX)"
trap 'rm -rf "$WORK"' EXIT

echo "[$(date -Is)] 开始备份 $STAMP"

# 1) SQLite 在线一致性备份
sqlite3 "$DB" ".backup '$WORK/forum.db'"

# 2) 上传文件（已是密文落盘）
if [ -d "$UPLOADS" ]; then
  tar -C "$FORUM_DIR" -czf "$WORK/uploads.tar.gz" uploads
fi

# 3) 环境变量（含密钥，务必加密传输）
[ -f "$ENVFILE" ] && cp "$ENVFILE" "$WORK/env.txt"

tar -C "$WORK" -czf "$WORK/../forum-$STAMP.tar.gz" .
ARCHIVE="$WORK/../forum-$STAMP.tar.gz"
DEST="${CRYPT_REMOTE:-$REMOTE}/$STAMP"
rclone copyto "$ARCHIVE" "$DEST.tar.gz" --immutable --stats-one-line
rm -f "$ARCHIVE"

# 4) 清理旧备份（按日期目录名过滤）
if command -v python3 >/dev/null; then
  python3 - "$REMOTE" "$CRYPT_REMOTE" "$RETAIN_DAYS" <<'PY'
import subprocess, sys, datetime
remote, crypt, days = sys.argv[1], sys.argv[2], int(sys.argv[3])
base = crypt or remote
out = subprocess.run(["rclone", "lsf", base, "--dirs-only"], capture_output=True, text=True).stdout
cut = datetime.datetime.now() - datetime.timedelta(days=days)
for line in out.splitlines():
    name = line.strip().rstrip("/")
    try:
        stamp = datetime.datetime.strptime(name, "%Y%m%d-%H%M%S")
    except ValueError:
        continue
    if stamp < cut:
        subprocess.run(["rclone", "delete", f"{base}/{name}", "--rmdirs"], check=False)
        print("已删除旧备份", name)
PY
fi

echo "[$(date -Is)] 完成：$DEST.tar.gz"
