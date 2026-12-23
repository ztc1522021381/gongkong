"""AST-based six-layer dependency checker (A4).

Validates the target architecture layers defined in the gongkong construction plan:
  0  kernel      gk/kernel, io_util, runtime
  1  governance  gk/governance, policy, verdict
  2  bus         tools, mcp_client, plugins, directions
  3  engine      agent, llm, skills
  4  packs       PLC & embedded modules (no cross-pack imports)
  5  shell       webapp/*, cli, web, mcp_server, proxy, selftest, test_bridge

Checks:
  1. Every production .py file is registered in LAYERS.
  2. No upward imports (layer(src) < layer(dst)) — including imports inside functions
     and literal importlib.import_module("...") calls.
  3. No cross-pack imports (pack A -> pack B).
  4. No circular imports among modules.

Legacy exceptions listed in ALLOWLIST may only shrink; no exception may point to
``webapp/`` or ``web.py``.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

EXCLUDED_TOP = {".venv", "out", "tests", "tools", "dsh-plugin", "__pycache__", ".git", "node_modules"}

# rel_posix_path -> (layer_number, pack_name_or_None)
LAYERS: dict[str, tuple[int, str | None]] = {
    # Layer 0: kernel
    "gk/__init__.py": (0, None),
    "gk/kernel/__init__.py": (0, None),
    "gk/kernel/paths.py": (0, None),
    "gk/kernel/scope.py": (0, None),
    "io_util.py": (0, None),
    "runtime.py": (0, None),
    # Layer 1: governance
    "gk/governance/__init__.py": (1, None),
    "gk/governance/approvals.py": (1, None),
    "gk/governance/evidence.py": (1, None),
    "policy.py": (1, None),
    "verdict.py": (1, None),
    # Layer 2: bus
    "gk/bus/__init__.py": (2, None),
    "gk/bus/packs.py": (2, None),
    "gk/bus/tools.py": (2, None),
    "directions.py": (2, None),
    "mcp_client.py": (2, None),
    "plugins.py": (2, None),
    "tools.py": (2, None),
    # Layer 3: engine
    "gk/engine/__init__.py": (3, None),
    "gk/engine/runs.py": (3, None),
    "agent.py": (3, None),
    "llm.py": (3, None),
    "skills.py": (3, None),
    # Layer 4: packs (common)
    "gk/packs/__init__.py": (4, None),
    # Layer 4: packs (plc)
    "gk/packs/plc/__init__.py": (4, "plc"),
    "gk/packs/plc/pack.py": (4, "plc"),
    "compiler_probe.py": (4, "plc"),
    "directions/plc/judge.py": (4, "plc"),
    "eval.py": (4, "plc"),
    "exporters/__init__.py": (4, "plc"),
    "exporters/tia_scl.py": (4, "plc"),
    "layout.py": (4, "plc"),
    "points.py": (4, "plc"),
    "registry.py": (4, "plc"),
    "replay.py": (4, "plc"),
    "results.py": (4, "plc"),
    "run_plc.py": (4, "plc"),
    "specgen.py": (4, "plc"),
    "threshold_search.py": (4, "plc"),
    "trend.py": (4, "plc"),
    # Layer 4: packs (embedded)
    "gk/packs/embedded/__init__.py": (4, "embedded"),
    "gk/packs/embedded/pack.py": (4, "embedded"),
    "directions/embedded/desktop_bridge.py": (4, "embedded"),
    "directions/embedded/judge.py": (4, "embedded"),
    "directions/embedded/renode.py": (4, "embedded"),
    "directions/embedded/tools.py": (4, "embedded"),
    # Layer 5: shell
    "cli.py": (5, None),
    "mcp_server.py": (5, None),
    "proxy.py": (5, None),
    "selftest.py": (5, None),
    "test_bridge.py": (5, None),
    "web.py": (5, None),
    "webapp/__init__.py": (5, None),
    "webapp/accounts.py": (5, None),
    "webapp/api.py": (5, None),
    "webapp/common.py": (5, None),
    "webapp/credits.py": (5, None),
    "webapp/errors.py": (5, None),
    "webapp/evidence.py": (5, None),
    "webapp/executor.py": (5, None),
    "webapp/flash_approvals.py": (5, None),
    "webapp/history.py": (5, None),
    "webapp/identity.py": (5, None),
    "webapp/jobs.py": (5, None),
    "webapp/llm_scope.py": (5, None),
    "webapp/log.py": (5, None),
    "webapp/migrations.py": (5, None),
    "webapp/retention.py": (5, None),
    "webapp/runner.py": (5, None),
    "webapp/sandbox.py": (5, None),
    "webapp/security.py": (5, None),
    "webapp/server.py": (5, None),
    "webapp/settings.py": (5, None),
    "webapp/state.py": (5, None),
    "webapp/store.py": (5, None),
    "webapp/vendor_balance.py": (5, None),
}

# Legacy known exceptions: (src, dst) -> remediation package.
# RULE: NO entry may have dst starting with "webapp/" or equal to "web.py".
ALLOWLIST: dict[tuple[str, str], str] = {
    ("tools.py", "points.py"): "F2 (split PLC tools from gk/bus/tools.py)",
    ("tools.py", "registry.py"): "F2 (split PLC tools from gk/bus/tools.py)",
    ("tools.py", "specgen.py"): "F2 (split PLC tools from gk/bus/tools.py)",
    ("tools.py", "compiler_probe.py"): "F2 (split PLC tools from gk/bus/tools.py)",
    ("tools.py", "layout.py"): "F2 (split PLC tools from gk/bus/tools.py)",
    ("tools.py", "run_plc.py"): "F2 (split PLC tools from gk/bus/tools.py)",
}


def _module_map() -> dict[str, str]:
    """Build dotted module name -> rel posix path mapping for registered files."""
    mod_to_path: dict[str, str] = {}
    for rel in LAYERS:
        if rel.endswith("/__init__.py"):
            mod = rel[: -len("/__init__.py")].replace("/", ".")
        else:
            mod = rel[: -len(".py")].replace("/", ".")
        mod_to_path[mod] = rel
    return mod_to_path


def _resolve_relative(src_rel: str, level: int, module: str | None) -> str | None:
    parts = src_rel.split("/")
    base = parts[:-level]
    if module:
        base.extend(module.split("."))
    return ".".join(base) if base else None


def _extract_imports(tree: ast.AST, src_rel: str, mod_map: dict[str, str]) -> set[str]:
    targets: set[str] = set()

    def _add_mod(name: str | None) -> None:
        if not name:
            return
        if name in mod_map:
            targets.add(mod_map[name])
            return
        # Try parent package prefix (e.g., from gk.kernel.paths import repo_root -> gk.kernel.paths)
        cur = name
        while "." in cur:
            cur = cur.rsplit(".", 1)[0]
            if cur in mod_map:
                targets.add(mod_map[cur])
                return

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _add_mod(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base_mod = _resolve_relative(src_rel, node.level, node.module)
                if base_mod:
                    _add_mod(base_mod)
                    for alias in node.names:
                        _add_mod(f"{base_mod}.{alias.name}")
            elif node.module:
                _add_mod(node.module)
                for alias in node.names:
                    cand = f"{node.module}.{alias.name}"
                    if cand in mod_map:
                        targets.add(mod_map[cand])
        elif isinstance(node, ast.Call):
            fn = node.func
            if (
                isinstance(fn, ast.Attribute)
                and fn.attr == "import_module"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                _add_mod(node.args[0].value)
    targets.discard(src_rel)
    return targets


def _find_cycles(edges: dict[str, set[str]]) -> list[list[str]]:
    state: dict[str, int] = {}
    stack: list[str] = []
    cycles: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()

    def dfs(u: str) -> None:
        state[u] = 1
        stack.append(u)
        for v in sorted(edges.get(u, ())):
            st = state.get(v, 0)
            if st == 0:
                dfs(v)
            elif st == 1:
                idx = stack.index(v)
                cyc = stack[idx:] + [v]
                canon = tuple(sorted(cyc[:-1]))
                if canon not in seen:
                    seen.add(canon)
                    cycles.append(cyc)
        stack.pop()
        state[u] = 2

    for node in sorted(edges):
        if state.get(node, 0) == 0:
            dfs(node)
    return cycles


def check(root: Path = ROOT, extra_edges: dict[str, set[str]] | None = None) -> list[str]:
    errors: list[str] = []

    # Rule 0: no allowlist entry may point to webapp/ or web.py
    for (src, dst), reason in ALLOWLIST.items():
        if dst.startswith("webapp/") or dst == "web.py":
            errors.append(f"allowlist forbids webapp/web target: {src} -> {dst} ({reason})")

    # Rule 1: every production .py file must be registered
    found_files: set[str] = set()
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root)
        if any(part in EXCLUDED_TOP for part in rel.parts):
            continue
        found_files.add(rel.as_posix())

    for rel in sorted(found_files - set(LAYERS)):
        errors.append(f"unregistered file: {rel} (assign it a layer in tools/check_layers.py)")

    mod_map = _module_map()
    edges: dict[str, set[str]] = {}
    for rel in sorted(found_files & set(LAYERS)):
        text = (root / rel).read_text(encoding="utf-8", errors="ignore")
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as exc:
            errors.append(f"syntax error in {rel}: {exc}")
            continue
        edges[rel] = _extract_imports(tree, rel, mod_map)

    if extra_edges:
        for k, vals in extra_edges.items():
            edges.setdefault(k, set()).update(vals)

    used_allow: set[tuple[str, str]] = set()
    for src, dsts in sorted(edges.items()):
        if src not in LAYERS:
            continue
        sl, sp = LAYERS[src]
        for dst in sorted(dsts):
            if dst not in LAYERS:
                continue
            dl, dp = LAYERS[dst]
            if dl > sl:
                if (src, dst) in ALLOWLIST:
                    used_allow.add((src, dst))
                else:
                    errors.append(f"upward import: {src} (L{sl}) -> {dst} (L{dl})")
            elif sl == 4 and dl == 4 and sp and dp and sp != dp:
                if (src, dst) in ALLOWLIST:
                    used_allow.add((src, dst))
                else:
                    errors.append(f"cross-pack import: {src} ({sp}) -> {dst} ({dp})")

    for cyc in _find_cycles(edges):
        # Allow cycles fully covered by allowlist
        pairs = list(zip(cyc, cyc[1:], strict=False))
        if all(pair in ALLOWLIST for pair in pairs):
            continue
        errors.append("circular import: " + " -> ".join(cyc))

    return errors


def main() -> int:
    errs = check(ROOT)
    if errs:
        print(f"LAYER CHECK FAILED ({len(errs)} issues):", file=sys.stderr)
        for e in errs:
            print(f"  - {e}", file=sys.stderr)
        return 1
    print(f"LAYER CHECK OK: {len(LAYERS)} files mapped, {len(ALLOWLIST)} allowlisted legacy edges.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
