#!/usr/bin/env bash
# Linux 服务器部署：装依赖 + 拉 Linux 版编译器 + 验证判定链。
#
# 用法：
#   bash deploy/setup_linux.sh                # 全流程
#   bash deploy/setup_linux.sh --skip-verify  # 只装不验
#
# 前提：能访问外网（装依赖、下编译器）。内网离线环境见文末说明。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

RUSTY_TAG="${RUSTY_TAG:-v1.0.8}"
RUSTY_ASSET="${RUSTY_ASSET:-plc-linux-x86_64}"
PY="${PYTHON:-python3.12}"
SKIP_VERIFY=0
[ "${1:-}" = "--skip-verify" ] && SKIP_VERIFY=1

echo "############ 1. 环境检查 ############"
uname -m | grep -q x86_64 || { echo "!! 只支持 x86_64（当前 $(uname -m)）"; exit 1; }

# 找 Python 3.12：系统装 / uv 装 / pyenv 装 都认
find_python() {
  for c in "$PY" python3.12 python3; do
    command -v "$c" >/dev/null 2>&1 || continue
    v="$("$c" -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || true)"
    [ "$v" = "3.12" ] && { echo "$c"; return 0; }
  done
  # uv 装的 python 不在 PATH 里，去它的安装目录找
  for d in "$HOME/.local/share/uv/python"/cpython-3.12*/bin/python3.12 \
           "$HOME/.local/bin/python3.12"; do
    [ -x "$d" ] && { echo "$d"; return 0; }
  done
  return 1
}

if ! PY="$(find_python)"; then
  echo "!! 没有 Python 3.12。装一个："
  echo "   Debian/Ubuntu: apt-get install -y python3.12 python3.12-venv"
  echo "   或用 uv:       curl -LsSf https://astral.sh/uv/install.sh | sh && uv python install 3.12"
  exit 1
fi
echo "  python: $PY ($("$PY" --version))"
echo "  磁盘:   $(df -h . | tail -1 | awk '{print $4}') 可用"

echo ""
echo "############ 2. venv ############"
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/python -m pip install -q --upgrade pip
echo "  venv: $(.venv/bin/python -c 'import sys;print(sys.version.split()[0])')"

echo ""
echo "############ 3. 依赖 ############"
# llvmlite 必须 >= 0.50.0（与 requirements.txt / pyproject.toml 口径一致；LLVM 15+ opaque pointers）
if ! .venv/bin/python -c "import llvmlite" 2>/dev/null; then
  echo "  装依赖（requirements.txt）"
  .venv/bin/python -m pip install -q -r requirements.txt
fi
.venv/bin/python -m pip install -q pytest 2>&1 | tail -2 || true
.venv/bin/python -c "import llvmlite, pytest; print('  llvmlite', llvmlite.__version__, '| pytest', pytest.__version__)"

echo ""
echo "############ 4. 编译器（RuSTy ${RUSTY_TAG}，Linux 版）############"
mkdir -p bin
if [ ! -x bin/plc ]; then
  URL="https://github.com/PLC-lang/rusty/releases/download/${RUSTY_TAG}/${RUSTY_ASSET}"
  echo "  下载 $URL"
  curl -fL --progress-bar -o bin/plc "$URL" || {
    echo "!! 下载失败。内网离线环境请手动放："
    echo "   把 ${RUSTY_ASSET} 放到 $ROOT/bin/plc 并 chmod +x"
    exit 1
  }
  chmod +x bin/plc
fi
echo "  bin/plc: $(stat -c%s bin/plc) 字节"
ACTUAL_SHA="$(sha256sum bin/plc | cut -d' ' -f1)"
echo "  sha256:  ${ACTUAL_SHA}"
if [ -n "${GK_LINUX_PLC_SHA256:-}" ]; then
  if [ "${ACTUAL_SHA}" != "${GK_LINUX_PLC_SHA256}" ]; then
    echo "!! 编译器 SHA-256 校验失败（期望 ${GK_LINUX_PLC_SHA256}，实际 ${ACTUAL_SHA}）"
    exit 1
  fi
  echo "  校验通过（与 GK_LINUX_PLC_SHA256 一致）"
elif [ "${GK_REQUIRE_COMPILER_HASH:-0}" = "1" ]; then
  echo "!! GK_REQUIRE_COMPILER_HASH=1 但未设置 GK_LINUX_PLC_SHA256，拒绝继续"
  exit 1
else
  echo "  !! 未设置 GK_LINUX_PLC_SHA256：生产环境务必设置并配合 GK_REQUIRE_COMPILER_HASH=1！"
fi
chmod +x bin/plc
bin/plc --version 2>&1 | head -1

echo ""
echo "############ 5. 编译器可用性探测 ############"
.venv/bin/python -c "
import sys; sys.path.insert(0, '.')
import compiler_probe
from pathlib import Path
p = compiler_probe.find_compiler(Path('.'))
st = compiler_probe.compiler_status(p)
print('  路径:', p)
print('  ok:', st['ok'], '| reason:', st.get('reason'))
print('  sha256:', (st.get('sha256') or '')[:32])
sys.exit(0 if st['ok'] else 1)
"

if [ "$SKIP_VERIFY" = "1" ]; then
  echo ""
  echo "装完了（--skip-verify，跳过验证）"
  exit 0
fi

echo ""
echo "############ 6. 判定链验证（结论必须与 Windows 一致）############"
echo "--- pytest ---"
.venv/bin/python -m pytest tests -q 2>&1 | tail -4
echo "--- 22 条用例实跑 ---"
.venv/bin/python tools/check_cases.py 2>&1 | tail -6
echo "--- 无激励必须未判定 ---"
.venv/bin/python tools/check_undetermined.py 2>&1 | tail -4
echo "--- 自检 ---"
.venv/bin/python selftest.py 2>&1 | tail -4

echo ""
echo "############ 完成 ############"
echo "启动控制台：.venv/bin/python web.py"
echo "期望：pytest 全绿 / 22 条用例全绿 / 四项目全未判定 / selftest 12/12"
echo "（数字与 Windows 侧一致；不一致说明判定链被改动过）"
