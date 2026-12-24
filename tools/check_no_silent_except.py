"""AST guard preventing new silent ``except ...: pass`` handlers (H5).

Enforces two rules across all production Python files:
  1. Zero silent ``except ...: pass`` handlers inside ``gk/``.
  2. Total silent ``except ...: pass`` count across the repository must never
     exceed ``MAX_SILENT_EXCEPT`` (currently 39, down from 48).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXCLUDED_TOP = {".venv", "out", "tests", "tools", "dsh-plugin", "__pycache__", ".git", "node_modules"}
MAX_SILENT_EXCEPT = 30


def scan(root: Path = ROOT) -> tuple[list[str], list[str]]:
    gk_hits: list[str] = []
    all_hits: list[str] = []
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root)
        if any(part in EXCLUDED_TOP for part in rel.parts):
            continue
        tree = ast.parse(p.read_text(encoding="utf-8", errors="ignore"), filename=rel.as_posix())
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                loc = f"{rel.as_posix()}:{node.lineno}"
                all_hits.append(loc)
                if rel.parts[0] == "gk":
                    gk_hits.append(loc)
    return sorted(all_hits), sorted(gk_hits)


def main() -> int:
    all_hits, gk_hits = scan(ROOT)
    errs: list[str] = []
    if gk_hits:
        errs.append(f"gk/ must have 0 silent except:pass handlers, found {len(gk_hits)}: {gk_hits}")
    if len(all_hits) > MAX_SILENT_EXCEPT:
        errs.append(
            f"silent except:pass count grew: {len(all_hits)} > {MAX_SILENT_EXCEPT}. Log or handle the error explicitly."
        )
    if errs:
        for e in errs:
            print(f"SILENT EXCEPT CHECK FAILED: {e}", file=sys.stderr)
        return 1
    print(f"SILENT EXCEPT CHECK OK: {len(all_hits)}/{MAX_SILENT_EXCEPT} (0 in gk/).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
