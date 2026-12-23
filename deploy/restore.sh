#!/usr/bin/env bash
# gongkong 恢复脚本（阶段 2.10）
# 恢复前先校验 SHA-256，并在目标目录存在旧数据时自动留一份 .pre-restore 备份。
# 建议每季度在独立测试机做一次恢复演练并记录用时。
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "用法：$0 <gongkong-YYYYMMDDTHHMMSSZ.tar.gz> [APP_DIR]" >&2
  exit 2
fi

ARCHIVE="$1"
APP_DIR="${2:-/opt/gongkong}"

if [[ ! -f "${ARCHIVE}" ]]; then
  echo "错误：找不到备份文件 ${ARCHIVE}" >&2
  exit 1
fi

if [[ -f "${ARCHIVE}.sha256" ]]; then
  (cd "$(dirname "${ARCHIVE}")" && sha256sum -c "$(basename "${ARCHIVE}.sha256")")
fi

TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT
tar -xzf "${ARCHIVE}" -C "${TMP}"

mkdir -p "${APP_DIR}/out"
if [[ -f "${APP_DIR}/out/platform.db" ]]; then
  cp -a "${APP_DIR}/out/platform.db" "${APP_DIR}/out/platform.db.pre-restore-$(date -u +%Y%m%dT%H%M%SZ)"
fi

if [[ -f "${TMP}/platform.db" ]]; then
  cp -a "${TMP}/platform.db" "${APP_DIR}/out/platform.db"
  rm -f "${APP_DIR}/out/platform.db-wal" "${APP_DIR}/out/platform.db-shm"
fi

for rel in "out/tenants" "out/audit_archive" "out/accept.jsonl" "config" "projects"; do
  if [[ -e "${TMP}/${rel}" ]]; then
    mkdir -p "${APP_DIR}/$(dirname "${rel}")"
    rm -rf "${APP_DIR:?}/${rel}"
    cp -a "${TMP}/${rel}" "${APP_DIR}/${rel}"
  fi
done

echo "恢复完成：${APP_DIR}（请重启 gongkong 服务并检查 /readyz）"
