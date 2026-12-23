# Contributing

## 基本原则
1. **先写会失败的测试，再改代码**：修复问题或新增治理不变量前，先用 pytest 复现红灯，再做最小修改变绿。
2. **每条改动单独提交**：避免把多个不相关模块混在同一个大提交里。
3. **关键路径双人复核**：改动判定链（`verdict.py`、`points.py`、`webapp/evidence.py`）、权限/鉴权（`webapp/identity.py`、`webapp/api.py`）、数据库迁移（`webapp/migrations.py`）或治理检查器（`tools/check_governance.py`）时，必须由另一位开发者审阅。

## 本地验证命令
```powershell
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe tools\check_governance.py
.\.venv\Scripts\python.exe -m pytest tests -q
```

## 变更说明
提交重要变更时，请同步更新 `CHANGELOG.md` 的 `Unreleased` 章节。
