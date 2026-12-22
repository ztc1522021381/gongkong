# 内网部署（单人自用）

## 前提

- Linux x86_64（内网服务器）
- 能访问外网（装依赖、下编译器）。离线环境见文末。
- 不想用 root 也能跑；脚本不写系统目录。

## 三步

```bash
# 1. 装依赖 + 拉 Linux 版编译器 + 验证判定链（约 5-15 分钟，主要耗在下载）
bash deploy/setup_linux.sh

# 2. 启动
bash deploy/start.sh                 # 前台，Ctrl+C 退出
bash deploy/start.sh --daemon        # 后台

# 3. 打开
#    http://127.0.0.1:7860
```

管理后台服务：

```bash
bash deploy/start.sh --status        # 看状态
bash deploy/start.sh --stop          # 停掉
bash deploy/start.sh --daemon --port 8080    # 换端口
```

## 认证与模型

**鉴权开关只看环境变量 `DSH_AUTH`（不再因缺或删掉 `config/llm.json` 而关闭登录）。**

| 模式 | 配置 | 行为 |
|---|---|---|
| 本机单人自用（默认） | `DSH_AUTH=off` + `--host 127.0.0.1` | 仅限本机回环访问，无需登录 |
| 内网多人 / 远程访问 | `DSH_AUTH=required` + HTTPS 反代 + `DSH_ALLOWED_HOSTS` | 全部业务接口强制登录（未登录返回 `401`）；未开 `DSH_AUTH=required` 时非本机监听拒绝启动 |

> **安全提示**：`proxy.py`、`config/mcp.json` 与外部写设备能力默认关闭或仅监听 `127.0.0.1`。如启用 TLS 反代（如 Nginx/Caddy），请在反代层终止 HTTPS 并确保请求头带 `X-Forwarded-Proto: https` 以便服务端给会话 Cookie 加 `Secure` 属性。

要配自己的模型：启动后点右上角「模型配置」，填 base_url / model / API key。
保存后 `config/llm.json` 存在，账户 UI 就出现了。

配了自己的模型后要建账户（第一次）：

```bash
.venv/bin/python - <<'EOF'
from webapp import identity as I
I.create_user("default", "我的用户名", "我的口令")
print("账户建好")
EOF
```

然后页面右上角登录。余额靠 `webapp/credits.py` 记账，可充值：

```bash
.venv/bin/python - <<'EOF'
from webapp import identity as I, credits as C
ctx = I.Context("default", "<user_id>", "cli")
print("余额", C.grant(ctx, 500.0, "手动充值"))
EOF
```

## 只在本机用（默认）

默认只监听 `127.0.0.1`，别的机器访问不到。这是最安全的配置。

## 要让内网别的机器访问

**必须同时满足三件事**：① `DSH_AUTH=required` ② `DSH_ALLOWED_HOSTS` 配置本机内网 IP ③ 在前置反代（Nginx/Caddy）上终止 TLS（HTTPS）。

```bash
# 1. 开启强制认证（未开启时非本机监听会直接拒绝启动）
export DSH_AUTH=required

# 2. 把本机 IP 加进 Host 白名单（否则别的机器访问会 403）
export DSH_ALLOWED_HOSTS="192.168.1.50"     # 换成你的内网 IP，逗号分隔多个

# 3. 启动（建议仅让反代访问 127.0.0.1:7860；确需直听 0.0.0.0 时必须已设 DSH_AUTH=required）
bash deploy/start.sh --daemon --host 0.0.0.0
```

**不要放行 `*`** —— 那等于关掉 DNS rebinding 防护。
**不要在不带 TLS 的明文 HTTP 上承载登录口令与 API key**。

为什么必须显式加白名单：Host 白名单是防 DNS rebinding 的。攻击者可以把域名解析到
你的内网 IP，此时 Origin 与 Host 会互等，光比相等拦不住，必须先校验 Host 本身。

## 沙箱

每次运行一个独占工作区（`out/sandbox/`），跑完自动销毁：

- 两个标签页跑同一项目不会互相覆盖候选版
- 上次残留的文件不会污染本次
- 候选版归档到 `out/runs/<run>/`

进程被强杀留下的孤儿工作区，启动时清（超过 6 小时的）：

```bash
.venv/bin/python -c "from webapp import sandbox; print(sandbox.cleanup_orphans())"
```

## 验证部署是否正确

部署完跑一遍，数字应与 Windows 侧一致：

```bash
.venv/bin/python -m pytest tests -q           # 应全绿
.venv/bin/python tools/check_cases.py         # 22 条用例应全绿
.venv/bin/python tools/check_undetermined.py  # 四项目应全部未判定
.venv/bin/python selftest.py                  # 12/12
```

**换编译器不改变结论** —— 这是 v16 阶段 3-A 实测过的护栏：
Windows 与 Linux 的变异数逐项相同（17/40、7/40、12/70、26/67）。

## 嵌入式方向（可选）

需要额外工具链：

```bash
.venv/bin/python -m pip install platformio
# Renode：解压 portable 版到 ~/renode，然后
export RENODE_BIN="$HOME/renode/renode"
```

三个金样例在 `directions/embedded/samples/`，跑一遍验证：

```bash
for s in gpio_blink uart_echo timer_irq; do
  (cd "directions/embedded/samples/$s" && ../../../../.venv/bin/pio test -e native)
done
```

## 离线环境

服务器不能上网时，在能上网的机器上下好再传：

1. `plc-linux-x86_64`（RuSTy v1.0.8）→ 放到 `bin/plc`，`chmod +x`
2. Python 依赖的 Linux wheel：
   ```bash
   # 在能上网的机器上
   pip download --no-deps --dest wheels -r requirements.txt
   pip download --no-deps --dest wheels "llvmlite>=0.50.0" pytest
   # 传到服务器后
   .venv/bin/python -m pip install --no-index --find-links=wheels -r requirements.txt
   ```

**llvmlite 必须 ≥ 0.50.0**（与 `requirements.txt` / `pyproject.toml` 一致，LLVM 15+ 默认 opaque pointers）。
0.42 与 RuSTy 1.0.8 的 IR 不兼容，报
`warning: ptr type is only supported in -opaque-pointers mode`，仿真会失败。

## 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| 仿真子进程失败 + `ptr type is only supported in -opaque-pointers mode` | llvmlite 太旧 | 装 `llvmlite>=0.44` |
| 找不到编译器 | `bin/plc` 不存在或没执行权限 | 跑 `setup_linux.sh`，或 `chmod +x bin/plc` |
| 别的机器访问 403 | Host 不在白名单 | 设 `DSH_ALLOWED_HOSTS` |
| 配了自己的模型后要登录 | 正常 —— 其他模型需要身份 | 建账户后登录 |
| 余额为 0 运行被拒 | 额度预检 | 充值，或改用平台默认模型 |
| `requirements_missing` 未判定 | 嵌入式项目没有 `requirements.json` | 写需求与测试映射（零需求是空真，不算通过） |
