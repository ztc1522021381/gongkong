"""阶段 1 验收：新增一个方向只加目录、不改内核。

这个脚本在**不改任何内核代码**的前提下，往 directions/ 里放一个临时方向包，
然后验证：
  1. 加载器认得它
  2. 它没有 judge.py 就不能标 available（硬规则）
  3. 补上 judge.py 后变成 available，提示词与工具清单都读得到
  4. 删掉它之后内核行为不变

跑完自动清理，不留痕迹。
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import directions as D  # noqa: E402

TMP_ID = "probe"
TMP = D.DIRECTIONS_DIR / TMP_ID

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def write_manifest(extra: dict) -> None:
    TMP.mkdir(parents=True, exist_ok=True)
    m = {"id": TMP_ID, "name": "探针方向", "status": "building"}
    m.update(extra)
    (TMP / "direction.yaml").write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    try:
        # 1. 只加目录就能被扫到（状态 building，不需要 judge）
        write_manifest({"unavailable_reason": "探针"})
        D._cache = None
        dirs = D.load_all(refresh=True)
        check("只加目录就被扫描到", TMP_ID in dirs, f"已有方向 {sorted(dirs)}")
        check("building 状态不需要验收器", dirs[TMP_ID].available is False)

        # 2. 硬规则：标 available 但没有 judge → 拒绝
        write_manifest({"status": "available", "prompt": "prompt.md"})
        (TMP / "prompt.md").write_text("探针提示词", encoding="utf-8")
        D._cache = None
        try:
            D.load_all(refresh=True)
            check("available 但无 judge 被拒", False, "放行了")
        except D.DirectionError as e:
            check("available 但无 judge 被拒", "验收器" in str(e) or "judge" in str(e), str(e)[:80])

        # 3. 补上 judge → 变成 available
        write_manifest(
            {
                "status": "available",
                "prompt": "prompt.md",
                "judge": "judge.py",
                "icon": "◆",
                "theme": {"primary": "#123456"},
                "welcome": "探针欢迎语",
                "suggestions": ["试一下"],
                "disclaimer": "探针免责声明",
                "tools": [{"name": "probe_tool"}],
                "views": [{"id": "probe_view", "name": "探针视图", "renderer": "table"}],
                "renderers": ["table", "verdict"],
            }
        )
        (TMP / "judge.py").write_text(
            "import sys, pathlib\n"
            "_R = pathlib.Path(__file__).resolve().parents[2]\n"
            "sys.path.insert(0, str(_R))\n"
            "import verdict as V\n"
            "def decide(**kw):\n"
            "    return V.decide_verdict(**kw)\n",
            encoding="utf-8",
        )
        D._cache = None
        dirs = D.load_all(refresh=True)
        d = dirs[TMP_ID]
        check("补上 judge 后变 available", d.available is True)
        check("提示词读得到", d.prompt_text().strip() == "探针提示词")
        check("工具清单读得到", d.tool_names == ["probe_tool"])
        check("视图声明读得到", d.view_ids == ["probe_view"])
        pub = d.public()
        check("展示字段齐全", all(k in pub for k in ("icon", "theme", "welcome", "suggestions", "disclaimer")))

        # 4. 探针的 judge 能调用统一三态
        import importlib.util

        spec = importlib.util.spec_from_file_location("_probe_judge", TMP / "judge.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        r = mod.decide(
            rules=[{"name": "r", "state": "executed_pass"}],
            scenes={
                "ran": True,
                "results": [{"name": "t", "verdict": "pass", "killed": 1}],
                "mutants": {"ran": True, "killed": 1, "tried": 3},
            },
            validate_ok=True,
            consistency_ok=True,
            compiler={"ok": True, "sha256": "ab" * 32},
            expected_rule_count=1,
        )
        check("探针 judge 走统一三态", r["verdict"] == "pass", str(r))

        # 5. 默认方向不受影响
        check("默认方向仍是 plc", D.default_id() == "plc")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
        D._cache = None

    print("=" * 68)
    if fails:
        print(f"阶段 1 验收 FAILED: {len(fails)} 项 -> " + "、".join(fails))
        return 1
    print("阶段 1 验收 OK：新增方向只加目录，未改内核一行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
