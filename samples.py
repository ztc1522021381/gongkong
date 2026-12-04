"""自检 / demo 用的 ST 样例。

单独放一个文件，是因为在命令行里内联 ST 字符串会撞上 shell 转义
（PowerShell 的 here-string 会吃掉 `T#0s`），单独文件最稳。
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name: str) -> str:
    """读取 samples 目录下的样例；不存在则返回内置 fallback。

    用 utf-8-sig 剥掉 BOM —— BOM 会让 `FUNCTION_BLOCK` 前多一个 U+FEFF，
    RuSTy 会把它当成标识符的一部分，导致第一个 POU 静默丢失。
    """
    p = HERE / "samples" / name
    if p.exists():
        return p.read_text(encoding="utf-8-sig")
    return _FALLBACK.get(name, "")


_FALLBACK: dict[str, str] = {
    "ok.st": """PROGRAM Main
VAR
    Start : BOOL;
    Stop  : BOOL;
    Motor : BOOL;
END_VAR
    Motor := Start AND NOT Stop;
END_PROGRAM
""",
    "bad.st": """PROGRAM Bad
VAR
    a : INT;
END_VAR
    IF a > THEN
        a := 0;
    END_IF
END_PROGRAM
""",
}
