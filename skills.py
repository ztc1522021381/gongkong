"""Skill 加载器：发现并解析方向包及全局目录下的 SKILL.md。

兼容标准 Agent Skills 格式（YAML frontmatter `name`/`description` + 正文指令）：
  - directions/<direction_id>/skills/<skill-name>/SKILL.md
  - skills/<skill-name>/SKILL.md
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_FM_RE = re.compile(r"^---\s*\r?\n(.*?)\r?\n---\s*\r?\n(.*)$", re.S)


@dataclass
class SkillDoc:
    id: str
    name: str
    description: str
    body: str
    path: Path
    source: str

    def public(self) -> dict[str, str]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "path": str(self.path),
            "source": self.source,
        }


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    m = _FM_RE.match(text.lstrip("\ufeff"))
    if not m:
        return {}, text
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" not in line or line.strip().startswith("#"):
            continue
        k, v = line.split(":", 1)
        meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta, m.group(2).strip()


def discover_skills(root: Path, direction_id: str | None = None) -> list[SkillDoc]:
    """扫描方向专用 skills/ 与全局 skills/。"""
    root = Path(root)
    roots: list[tuple[str, Path]] = []
    if direction_id:
        roots.append((f"direction:{direction_id}", root / "directions" / direction_id / "skills"))
    roots.append(("global", root / "skills"))

    out: list[SkillDoc] = []
    seen: set[str] = set()
    for src, base in roots:
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if not child.is_dir() or child.name.startswith((".", "_")):
                continue
            sf = child / "SKILL.md"
            if not sf.exists():
                continue
            try:
                raw = sf.read_text(encoding="utf-8")
            except OSError:
                continue
            meta, body = _parse_frontmatter(raw)
            sid = child.name
            if sid in seen:
                continue
            seen.add(sid)
            out.append(
                SkillDoc(
                    id=sid,
                    name=meta.get("name") or sid,
                    description=meta.get("description") or "",
                    body=body,
                    path=sf,
                    source=src,
                )
            )
    return out


def format_skills_prompt(skills: list[SkillDoc], max_chars: int = 8000) -> str:
    """把方向已装载的 Skill 拼装成可直接注入系统提示词的片段。"""
    if not skills:
        return ""
    blocks = ["\n\n## 已装载技能（Skills）\n"]
    used = len(blocks[0])
    for sk in skills:
        header = f"### Skill: {sk.name}\n"
        if sk.description:
            header += f"> {sk.description}\n\n"
        chunk = header + sk.body.strip() + "\n\n"
        if used + len(chunk) > max_chars:
            # 超过预算时退化为摘要，避免挤爆上下文
            brief = f"- **{sk.name}**：{sk.description or '(见 SKILL.md)'}\n"
            if used + len(brief) <= max_chars:
                blocks.append(brief)
                used += len(brief)
            continue
        blocks.append(chunk)
        used += len(chunk)
    return "".join(blocks).rstrip()
