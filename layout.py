"""Instance-layout recovery from RuSTy's LLVM IR.

RuSTy emits one struct per POU plus a `<Pou>_instance` global:

    %TON  = type { ptr, i8, i64, i8, i64, i8 }
    define void @TON(ptr %0)

Member names exist only in the ST source, so offsets come from LLVM (always
matching codegen) and names come from declaration order in the source.

Every FUNCTION_BLOCK carries a leading vtable pointer with no ST counterpart;
binding skips those slots.
"""

from __future__ import annotations

import re
import struct as _struct
from dataclasses import dataclass, field

import llvmlite.binding as llvm

# LLVM scalar text -> (byte size, struct format char)
_TYPE_MAP = {
    "i1": (1, "?"),
    "i8": (1, "B"),
    "i16": (2, "h"),
    "i32": (4, "i"),
    "i64": (8, "q"),
    "float": (4, "f"),
    "double": (8, "d"),
}

_STRUCT_RE = re.compile(r"^%(\w+)\s*=\s*type\s*\{(.*?)\}", re.MULTILINE | re.DOTALL)
_INSTANCE_RE = re.compile(r"^@(\w+)_instance\s*=\s*global\s+%(\w+)", re.MULTILINE)
_DEFINE_RE = re.compile(r"^define\s+void\s+@(\w+)\(\s*ptr\s+", re.MULTILINE)


@dataclass
class Field:
    name: str
    llvm_type: str
    offset: int
    size: int
    code: str
    nested: "PouLayout | None" = None


@dataclass
class PouLayout:
    name: str
    struct_name: str
    total_size: int
    fields: list[Field] = field(default_factory=list)

    def read(self, buf, base: int = 0) -> dict:
        out: dict = {}
        for f in self.fields:
            off = base + f.offset
            if f.nested is not None:
                out[f.name] = f.nested.read(buf, off)
                continue
            raw = bytes(buf[off : off + f.size])
            out[f.name] = _struct.unpack("<" + f.code, raw)[0] if len(raw) == f.size else None
        return out

    def write(self, buf: bytearray, values: dict, base: int = 0) -> None:
        by_name = {f.name: f for f in self.fields}
        for name, value in values.items():
            head, _, tail = str(name).partition(".")
            f = by_name.get(head)
            if f is None:
                raise KeyError(f"{self.name} has no variable {name!r}; available: {sorted(by_name)}")
            if tail:
                if f.nested is None:
                    raise KeyError(f"{self.name}.{head} is not a function block")
                f.nested.write(buf, {tail: value}, base + f.offset)
                continue
            if f.nested is not None:
                raise KeyError(f"{self.name}.{head} is a function block; assign its members")
            fmt = "<" + f.code
            if f.code in "fd":
                coerced = float(value)
            else:
                coerced = int(value)
                limits = {
                    "b": (-128, 127),
                    "B": (0, 255),
                    "h": (-32768, 32767),
                    "H": (0, 65535),
                    "i": (-2147483648, 2147483647),
                    "I": (0, 4294967295),
                    "q": (-9223372036854775808, 9223372036854775807),
                    "Q": (0, 18446744073709551615),
                }
                if f.code in limits:
                    lo, hi = limits[f.code]
                    if not (lo <= coerced <= hi):
                        raise ValueError(f"{self.name}.{name}={coerced} 超出类型 {f.code} 范围 [{lo}, {hi}]")
            _struct.pack_into(fmt, buf, base + f.offset, coerced)


def _split_types(body: str) -> list[str]:
    out: list[str] = []
    depth = 0
    cur: list[str] = []
    for ch in body:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        if ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        out.append("".join(cur).strip())
    return [t for t in out if t]


def parse_layouts(ir_text: str, module: llvm.ModuleRef, td: llvm.TargetData) -> dict[str, PouLayout]:
    struct_bodies = {m.group(1): _split_types(m.group(2)) for m in _STRUCT_RE.finditer(ir_text)}
    defined = set(_DEFINE_RE.findall(ir_text))
    pou_to_struct = {pou: sname for pou, sname in _INSTANCE_RE.findall(ir_text) if pou in defined}

    def build(struct_name: str, pou_name: str, seen: frozenset[str]) -> PouLayout | None:
        if struct_name in seen:
            return None
        members = struct_bodies.get(struct_name)
        if members is None:
            return None
        st = module.get_struct_type(struct_name)
        if st is None:
            return None

        fields: list[Field] = []
        for i, t in enumerate(members):
            off = td.get_element_offset(st, i)
            if t.startswith("%"):
                sub = build(t[1:], t[1:], seen | {struct_name})
                if sub is None:
                    raise NotImplementedError(f"{pou_name}: cannot resolve nested type {t!r}")
                fields.append(Field(f"field{i}", t, off, sub.total_size, "", nested=sub))
            elif t in _TYPE_MAP:
                size, code = _TYPE_MAP[t]
                fields.append(Field(f"field{i}", t, off, size, code))
            elif t == "ptr":
                fields.append(Field(f"field{i}", t, off, 8, "Q"))
            else:
                raise NotImplementedError(f"{pou_name}.{i}: unsupported member type {t!r}")

        return PouLayout(pou_name, struct_name, td.get_abi_size(st), fields)

    out: dict[str, PouLayout] = {}
    for pou, sname in pou_to_struct.items():
        lay = build(sname, pou, frozenset())
        if lay is not None:
            out[pou] = lay
    return out


def st_var_decls(st_text: str, pou: str) -> list[tuple[str, str]]:
    """[(name, type)] for one POU's VAR sections, in declaration order."""
    body = re.search(
        rf"(?:PROGRAM|FUNCTION_BLOCK|FUNCTION)\s+{re.escape(pou)}\b(.*?)"
        rf"(?:END_PROGRAM|END_FUNCTION_BLOCK|END_FUNCTION)",
        st_text,
        re.IGNORECASE | re.DOTALL,
    )
    if not body:
        raise ValueError(f"POU {pou!r} not found in the source")

    decls: list[tuple[str, str]] = []
    for block in re.finditer(
        r"\bVAR(?:_INPUT|_OUTPUT|_IN_OUT|_GLOBAL|_TEMP)?\b(.*?)\bEND_VAR\b",
        body.group(1),
        re.IGNORECASE | re.DOTALL,
    ):
        for chunk in block.group(1).split(";"):
            chunk = chunk.strip()
            if not chunk or ":" not in chunk:
                continue
            lhs, rhs = chunk.split(":", 1)
            token = lhs.strip().split()[0] if lhs.strip().split() else ""
            # 去掉紧贴类型名的初始化赋值（如 `x : UINT:=5;`），避免解析成 `UINT:=5`
            rhs_type_part = rhs.split(":=", 1)[0].strip()
            type_token = rhs_type_part.split()[0] if rhs_type_part.split() else ""
            if re.fullmatch(r"[A-Za-z_]\w*", token) and type_token:
                decls.append((token, type_token))
    return decls


_UNSIGNED_ST_TYPES = frozenset({"BYTE", "USINT", "UINT", "WORD", "UDINT", "DWORD", "ULINT", "LWORD"})
_SIGNED_ST_TYPES = frozenset({"SINT", "INT", "DINT", "LINT", "TIME"})


def _struct_code_for_st_type(llvm_type: str, st_type: str, fallback: str) -> str:
    st_u = (st_type or "").strip().upper()
    if llvm_type == "i8":
        if st_u in _SIGNED_ST_TYPES:
            return "b"
        return "B"
    if llvm_type == "i16":
        return "H" if st_u in _UNSIGNED_ST_TYPES else "h"
    if llvm_type == "i32":
        return "I" if st_u in _UNSIGNED_ST_TYPES else "i"
    if llvm_type == "i64":
        return "Q" if st_u in _UNSIGNED_ST_TYPES else "q"
    return fallback


def bind_names(layout: PouLayout, ordered_names: list[str], ordered_types: list[str] | None = None) -> None:
    vtable = 0
    for f in layout.fields:
        if f.llvm_type == "ptr" and f.name.startswith("field"):
            vtable += 1
        else:
            break

    if len(ordered_names) == len(layout.fields) - vtable:
        targets = layout.fields[vtable:]
        for f in layout.fields[:vtable]:
            f.name = "__vtable"
    elif len(ordered_names) == len(layout.fields):
        targets = layout.fields
    else:
        raise ValueError(f"{layout.name}: {len(ordered_names)} ST vars vs {len(layout.fields)} IR members")
    types = ordered_types or [""] * len(ordered_names)
    for f, n, t in zip(targets, ordered_names, types, strict=False):
        f.name = n
        if t and f.nested is None:
            f.code = _struct_code_for_st_type(f.llvm_type, t, f.code)


def bind_tree(layout: PouLayout, st_text: str, _seen: frozenset[int] = frozenset()) -> None:
    """Bind names top-down, descending into nested FUNCTION_BLOCK members."""
    if id(layout) in _seen:
        return
    seen = _seen | {id(layout)}
    decls = st_var_decls(st_text, layout.name)
    bind_names(layout, [n for n, _ in decls], [t for _, t in decls])
    for f in layout.fields:
        if f.nested is not None:
            try:
                bind_tree(f.nested, st_text, seen)
            except ValueError:
                # Declared in another unit: keep positional names.
                pass
