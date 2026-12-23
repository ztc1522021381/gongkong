# Security Policy

## 支持范围
本仓库当前定位为**离线 IEC 61131-3 ST 编写与三态逻辑仿真验收工作台**，默认不连接真机、不直接写入生产 PLC。

## 报告安全漏洞
如果你发现了安全问题（例如越权、鉴权绕过、命令执行、证据哈希篡改或敏感信息泄露）：
1. **不要**在公开 Issue 中直接贴出可利用的 PoC、密钥或内网地址；
2. 请通过仓库维护者的私下联系渠道提交：受影响提交哈希、复现步骤、影响范围与建议修复方向；
3. 涉及判定链（`verdict.py` / `points.py` / `webapp/evidence.py`）、鉴权（`webapp/identity.py` / `webapp/settings.py`）、数据库迁移（`webapp/migrations.py`）的修复必须由第二人复核。

## 部署安全底线
- 内网多人使用请务必设置 `GK_DEPLOY_MODE=intranet`、`DSH_AUTH=required`、`DSH_ALLOWED_HOSTS`、`DSH_TRUSTED_PROXIES`，并置于 TLS 反向代理之后；
- 不要将任何设备写入开关（`GK_ALLOW_LIVE` / `allow_flash`）对生产设备开启。
