#!/usr/bin/env bash
# 启动工业智能体初级（单人自用）。
#
# 用法：
#   bash deploy/start.sh                  # 前台启动，Ctrl+C 退出
#   bash deploy/start.sh --daemon         # 后台启动
#   bash deploy/start.sh --port 8080      # 指定端口
#   bash deploy/start.sh --stop           # 停掉后台服务
#   bash deploy/start.sh --status         # 看状态
#
# 认证开关只看 DSH_AUTH（不再因缺 config/llm.json 静默关闭登录）。
# 监听非本机地址（--host != 127.0.0.1/localhost/::1）时必须设为 DSH_AUTH=required。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PORT=7860
HOST=127.0.0.1
MODE=foreground
PIDFILE="$ROOT/out/gongkong.pid"
LOGFILE="$ROOT/out/gongkong.log"

while [ $# -gt 0 ]; do
  case "$1" in
    --daemon) MODE=daemon ;;
    --port) PORT="${2:-7860}"; shift ;;
    --host) HOST="${2:-127.0.0.1}"; shift ;;
    --stop) MODE=stop ;;
    --status) MODE=status ;;
    -h|--help)
      # 只打注释块（第 2 行到「认证默认关闭」那段结束），不打印后面的代码
      awk 'NR>=2 && /^#/ {sub(/^# ?/,""); print; next} NR>=2 {exit}' "$0"
      exit 0 ;;
    *) echo "未知参数：$1（--help 看用法）"; exit 2 ;;
  esac
  shift
done

PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"

mkdir -p "$ROOT/out"

stop_service() {
  if [ -f "$PIDFILE" ]; then
    local pid
    pid="$(cat "$PIDFILE" 2>/dev/null || true)"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      echo "停止服务 PID $pid"
      kill "$pid" 2>/dev/null || true
      for _ in 1 2 3 4 5 6 7 8 9 10; do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.5
      done
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$PIDFILE"
    echo "已停止"
  else
    echo "没有运行中的服务（$PIDFILE 不存在）"
  fi
}

case "$MODE" in
  stop) stop_service; exit 0 ;;
  status)
    if [ -f "$PIDFILE" ]; then
      pid="$(cat "$PIDFILE")"
      if kill -0 "$pid" 2>/dev/null; then
        # 端口从日志里读（启动时打印过），不写死默认端口
        addr="$(grep -oE 'http://[0-9.]+:[0-9]+' "$LOGFILE" 2>/dev/null | tail -1)"
        echo "运行中 PID $pid  ${addr:-（地址看日志 $LOGFILE）}"
        exit 0
      fi
      echo "PID 文件在但进程已死（$pid）"
      exit 1
    fi
    echo "未运行"
    exit 1 ;;
esac

echo "############ 启动前检查 ############"
if [ ! -x "$PY" ]; then
  echo "!! 没有 Python 环境。先跑：bash deploy/setup_linux.sh"
  exit 1
fi
echo "  python: $($PY --version)"

# 编译器：没有也能启动（纯 Python 部分可用），但要说清楚
if [ -x "$ROOT/bin/plc" ]; then
  echo "  编译器: bin/plc ($("$ROOT/bin/plc" --version 2>&1 | head -1))"
elif [ -x "$ROOT/bin/plc.exe" ]; then
  echo "  编译器: bin/plc.exe（Windows 版，Linux 上跑不了）"
else
  echo "  !! 没有编译器：仿真与验收跑不了。先跑 bash deploy/setup_linux.sh"
fi

"$PY" -c "import llvmlite, pytest" 2>/dev/null \
  && echo "  llvmlite: $("$PY" -c 'import llvmlite;print(llvmlite.__version__)')" \
  || echo "  !! 缺 llvmlite：仿真跑不了。跑 bash deploy/setup_linux.sh"

echo ""
echo "############ 配置 ############"
# 认证开关只看 DSH_AUTH；监听非本机地址时强制要求 DSH_AUTH=required。
export DSH_AUTH="${DSH_AUTH:-off}"
if [ "$HOST" != "127.0.0.1" ] && [ "$HOST" != "localhost" ] && [ "$HOST" != "::1" ]; then
  if [ "$DSH_AUTH" != "required" ]; then
    echo "!! 拒绝启动：监听非本机地址 ($HOST) 必须设置 DSH_AUTH=required"
    exit 2
  fi
fi
echo "  认证: DSH_AUTH=$DSH_AUTH"
if [ -f "$ROOT/config/llm.json" ]; then
  echo "  模型: 自定义配置（config/llm.json 存在）"
  "$PY" -c "
import json
j=json.load(open('$ROOT/config/llm.json',encoding='utf-8'))
print('        base_url:', j.get('base_url',''))
print('        model   :', j.get('model',''))
" 2>/dev/null || echo "        （配置读不出来）"
else
  echo "  模型: 平台默认（未配置 config/llm.json）"
  echo "        要用自己的 key 或反代：启动后在「模型配置」里填"
fi

echo ""
if [ "$MODE" = "daemon" ]; then
  stop_service >/dev/null 2>&1 || true
  echo "############ 后台启动 ############"
  # 参数格式是 --port=N（等号），见 webapp/server.py 的 main()
  nohup "$PY" "$ROOT/web.py" "--port=$PORT" "--host=$HOST" >"$LOGFILE" 2>&1 &
  pid=$!
  echo "$pid" > "$PIDFILE"
  sleep 2
  if kill -0 "$pid" 2>/dev/null; then
    echo "  已启动 PID $pid"
    echo "  地址: http://$HOST:$PORT"
    echo "  日志: $LOGFILE"
    echo "  停止: bash deploy/start.sh --stop"
  else
    echo "  !! 启动失败，日志尾部："
    tail -20 "$LOGFILE" || true
    rm -f "$PIDFILE"
    exit 1
  fi
else
  echo "############ 前台启动 ############"
  echo "  地址: http://$HOST:$PORT"
  echo "  Ctrl+C 退出"
  echo ""
  exec "$PY" "$ROOT/web.py" "--port=$PORT" "--host=$HOST"
fi
