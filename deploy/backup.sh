#!/usr/bin/env bash
# gongkong 在线备份脚本（阶段 2.10）
# 使用 SQLite 在线备份接口导出 platform.db，并打包租户目录、config、审计归档与 projects。
# 备份文件权限设为 0600，保留 14 天。
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/gongkong}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/gongkong}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
STAGE="$(mktemp -d "${BACKUP_DIR}/.stage-${TS}-XXXXXX")"
trap 'rm -rf "${STAGE}"' EXIT

mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"

if [[ -f "${APP_DIR}/out/platform.db" ]]; then
  python3 - "${APP_DIR}/out/platform.db" "${STAGE}/platform.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1], timeout=30)
dst = sqlite3.connect(sys.argv[2], timeout=30)
try:
    src.backup(dst)
finally:
    dst.close()
    src.close()
PY
fi

for rel in "out/tenants" "out/audit_archive" "out/accept.jsonl" "config" "projects"; do
  if [[ -e "${APP_DIR}/${rel}" ]]; then
    mkdir -p "${STAGE}/$(dirname "${rel}")"
    cp -a "${APP_DIR}/${rel}" "${STAGE}/${rel}"
  fi
done

ARCHIVE="${BACKUP_DIR}/gongkong-${TS}.tar.gz"
umask 077
tar -czf "${ARCHIVE}" -C "${STAGE}" .
sha256sum "${ARCHIVE}" > "${ARCHIVE}.sha256"

# 若配置了 GPG_RECIPIENT，则加密备份并删除明文包
if [[ -n "${GPG_RECIPIENT:-}" ]]; then
  gpg --batch --yes --encrypt --recipient "${GPG_RECIPIENT}" -o "${ARCHIVE}.gpg" "${ARCHIVE}"
  rm -f "${ARCHIVE}" "${ARCHIVE}.sha256"
  sha256sum "${ARCHIVE}.gpg" > "${ARCHIVE}.gpg.sha256"
  echo "备份完成（已加密）：${ARCHIVE}.gpg"
else
  echo "备份完成：${ARCHIVE}（提示：生产环境建议设置 GPG_RECIPIENT 启用加密备份）"
fi

find "${BACKUP_DIR}" -maxdepth 1 -type f \( -name 'gongkong-*.tar.gz*' \) -mtime "+${RETENTION_DAYS}" -delete
