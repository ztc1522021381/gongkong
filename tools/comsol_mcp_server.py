"""COMSOL Multiphysics 本地 stdio MCP Server（零新增端口）。

面向工程工作流（SolidWorks 建模 → 导入 COMSOL 保存 .mph → AI 调试边界条件、网格剖分与电磁场求解）：
  - 零新增端口：由 McpStdioClient 作为子进程拉起，走 stdin/stdout JSON-RPC 2.0
  - 真实能力分层：
      1) .mph 归档直读 & 模型/CAD 扫描（无需 COMSOL 许可即可读模型版本、标题、作者、描述等）
      2) MPh + 底层 model.java（COMSOL Java API）：
         - SolidWorks / STEP / Parasolid CAD 导入与域/边界统计
         - 命名选择（Named Selections）与材料清单查看/赋值
         - 物理场与边界条件（如磁场 mf / 旋转机械 rmm）读取与修改
         - 全局/局部网格剖分（气隙加密等）与单元质量检查（skewness / minQuality）
         - 求解收敛诊断、物理量求值（转矩/磁通/磁能等网格无关性对比）与导出
      3) 授权目录隔离（COMSOL_ALLOWED_ROOTS），防止越权访问工作区外文件
  - 诚实边界：本机未安装 COMSOL 或 Python mph 库时明确报错并给出安装指引，绝不伪造仿真数据。
"""

from __future__ import annotations

import atexit
import importlib.util
import json
import os
import shutil
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "gongkong-comsol-stdio-mcp", "version": "1.1.0"}
CAD_EXTS = frozenset({".sldprt", ".sldasm", ".step", ".stp", ".iges", ".igs", ".x_t", ".x_b", ".sat"})
MODEL_AND_CAD_EXTS = frozenset({".mph", *CAD_EXTS})


# ----------------------------------------------------------------- 路径沙箱 --
def _allowed_roots() -> list[Path]:
    raw = os.environ.get("COMSOL_ALLOWED_ROOTS", "").strip()
    roots: list[Path] = []
    if raw:
        for sep in ("\n", os.pathsep, ";"):
            raw = raw.replace(sep, "\n")
        for line in raw.splitlines():
            p = line.strip()
            if p:
                try:
                    roots.append(Path(p).expanduser().resolve())
                except OSError:
                    pass
    ws = os.environ.get("COMSOL_WORKSPACE", "").strip()
    if ws:
        try:
            roots.append(Path(ws).expanduser().resolve())
        except OSError:
            pass
    if not roots:
        # 绝不默认授权整个仓库根目录，改用独立子目录 out/comsol
        default_dir = (Path(__file__).resolve().parent.parent / "out" / "comsol").resolve()
        roots.append(default_dir)
    uniq: list[Path] = []
    seen: set[str] = set()
    for r in roots:
        k = str(r).lower()
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    return uniq


def _is_within(target: Path, root: Path) -> bool:
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False


def _resolve_authorized_path(raw_path: str, *, must_exist: bool = False) -> Path:
    if not raw_path or not str(raw_path).strip():
        raise ValueError("路径不能为空")
    p = Path(str(raw_path).strip()).expanduser()
    roots = _allowed_roots()
    if not p.is_absolute():
        cand = (roots[0] / p).resolve()
    else:
        cand = p.resolve()
    if not any(_is_within(cand, r) for r in roots):
        allowed_txt = "；".join(str(r) for r in roots)
        raise PermissionError(f"路径越界被拒绝：{cand} 不在授权目录内（{allowed_txt}）")
    if must_exist and not cand.exists():
        raise FileNotFoundError(f"文件不存在：{cand}")
    return cand


# -------------------------------------------------------------- 环境与探测 --
def probe_comsol_environment() -> dict[str, Any]:
    """探测本机 COMSOL 安装、comsolbatch、Python mph / jpype 及授权目录。"""
    configured = os.environ.get("COMSOL_BIN", "").strip()
    comsol_exe: str | None = None
    comsol_batch: str | None = None

    if configured:
        cp = Path(configured).expanduser()
        if cp.is_dir():
            for sub in ("bin/win64/comsol.exe", "bin/comsol.exe", "bin/comsol"):
                if (cp / sub).exists():
                    comsol_exe = str((cp / sub).resolve())
                    break
            for sub in ("bin/win64/comsolbatch.exe", "bin/comsolbatch.exe", "bin/comsolbatch"):
                if (cp / sub).exists():
                    comsol_batch = str((cp / sub).resolve())
                    break
        elif cp.exists():
            comsol_exe = str(cp.resolve())
            sibling = cp.parent / ("comsolbatch.exe" if cp.name.lower().endswith(".exe") else "comsolbatch")
            if sibling.exists():
                comsol_batch = str(sibling.resolve())

    if not comsol_exe:
        comsol_exe = shutil.which("comsol.exe") or shutil.which("comsol")
    if not comsol_batch:
        comsol_batch = shutil.which("comsolbatch.exe") or shutil.which("comsolbatch")

    if not comsol_exe or not comsol_batch:
        for base in (
            Path("C:/Program Files/COMSOL"),
            Path("D:/Program Files/COMSOL"),
            Path("E:/Program Files/COMSOL"),
            Path("C:/COMSOL"),
            Path("D:/COMSOL"),
        ):
            if not base.is_dir():
                continue
            for ver_dir in sorted(base.glob("COMSOL*"), reverse=True):
                for sub in ("Multiphysics/bin/win64/comsol.exe", "bin/win64/comsol.exe", "bin/comsol"):
                    c = ver_dir / sub
                    if not comsol_exe and c.exists():
                        comsol_exe = str(c)
                for sub in ("Multiphysics/bin/win64/comsolbatch.exe", "bin/win64/comsolbatch.exe", "bin/comsolbatch"):
                    cb = ver_dir / sub
                    if not comsol_batch and cb.exists():
                        comsol_batch = str(cb)

    has_mph = importlib.util.find_spec("mph") is not None
    has_jpype = importlib.util.find_spec("jpype") is not None
    java_exe = shutil.which("java.exe") or shutil.which("java")
    roots = [str(r) for r in _allowed_roots()]

    return {
        "comsol_exe": comsol_exe,
        "comsol_batch": comsol_batch,
        "mph_installed": has_mph,
        "jpype_installed": has_jpype,
        "java_exe": java_exe,
        "python": sys.executable,
        "allowed_roots": roots,
        "ready_for_solve": bool(has_mph and (comsol_exe or comsol_batch)),
        "ready_for_archive_inspect": True,
    }


# ----------------------------------------------------------- MPh 懒加载会话 --
class _MphSession:
    """按需启动并复用单个 COMSOL MPh 会话，避免每次工具调用重复拉起 JVM。"""

    def __init__(self) -> None:
        self._client: Any = None
        self._models: dict[str, Any] = {}

    def _require_mph(self):
        if importlib.util.find_spec("mph") is None:
            raise RuntimeError(
                "未安装 Python 库 `mph`（以及 COMSOL Multiphysics 本机软件）。"
                "请先安装 COMSOL Multiphysics，并在当前 Python 环境执行：pip install mph"
            )
        import mph  # type: ignore[import-not-found]

        return mph

    def client(self) -> Any:
        if self._client is not None:
            return self._client
        mph = self._require_mph()
        cores_raw = os.environ.get("COMSOL_CORES", "").strip()
        kwargs: dict[str, Any] = {}
        if cores_raw.isdigit() and int(cores_raw) > 0:
            kwargs["cores"] = int(cores_raw)
        try:
            self._client = mph.start(**kwargs)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"启动 COMSOL MPh 内核失败（请确认本机已安装 COMSOL 且许可有效）：{e}") from e
        return self._client

    def load_model(self, path: Path, reload: bool = False) -> Any:
        key = str(path.resolve())
        cl = self.client()
        if reload and key in self._models:
            try:
                cl.remove(self._models[key])
            except Exception:
                pass
            self._models.pop(key, None)
        if key not in self._models:
            self._models[key] = cl.load(str(path))
        return self._models[key]

    def create_model(self, name: str, key_path: Path | None = None) -> Any:
        cl = self.client()
        m = cl.create(name)
        if key_path is not None:
            self._models[str(key_path.resolve())] = m
        return m

    def register_model(self, path: Path, model: Any) -> None:
        self._models[str(path.resolve())] = model

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.clear()
            except Exception:
                pass
            self._client = None
            self._models.clear()


_SESSION = _MphSession()
atexit.register(_SESSION.close)


# ----------------------------------------------------------- Java API 辅助 --
def _jstr(v: Any) -> str:
    if v is None:
        return ""
    return str(v)


def _jtags(node: Any) -> list[str]:
    if node is None or not hasattr(node, "tags"):
        return []
    try:
        return [str(t) for t in node.tags()]
    except Exception:
        return []


def _jcall(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def _require_java_model(model: Any) -> Any:
    jmodel = getattr(model, "java", None)
    if jmodel is None:
        raise RuntimeError("当前 MPh 模型对象未暴露 .java 接口，无法访问 COMSOL 物理场/网格 API")
    return jmodel


def _pick_component(jmodel: Any, comp_tag: str | None = None) -> tuple[str, Any]:
    tags = _jtags(jmodel.component()) if hasattr(jmodel, "component") else []
    if comp_tag:
        if comp_tag not in tags:
            raise ValueError(f"组件 {comp_tag!r} 不存在（现有组件：{tags}）")
        return comp_tag, jmodel.component(comp_tag)
    if not tags:
        raise ValueError("模型中还没有组件（component），请先在 COMSOL 建组件或用 comsol_import_cad 导入几何")
    return tags[0], jmodel.component(tags[0])


def _read_selection_info(sel_obj: Any) -> dict[str, Any]:
    info: dict[str, Any] = {}
    if sel_obj is None:
        return info
    named = _jcall(lambda: _jstr(sel_obj.named()))
    if named:
        info["named"] = named
    dim = _jcall(lambda: int(sel_obj.dimension()))
    if dim is not None:
        info["dimension"] = dim
    ents = _jcall(lambda: [int(x) for x in sel_obj.entities()])
    if ents is not None:
        info["entity_count"] = len(ents)
        info["entities_sample"] = ents[:20]
    if _jcall(lambda: bool(sel_obj.isAll())):
        info["all"] = True
    return info


def _apply_selection(
    sel_obj: Any, *, named: str | None = None, entities: list[int] | None = None, all_entities: bool = False
) -> None:
    if sel_obj is None:
        return
    if all_entities and hasattr(sel_obj, "all"):
        sel_obj.all()
    elif named:
        sel_obj.named(str(named))
    elif entities is not None:
        sel_obj.set([int(x) for x in entities])


def _read_feature_props(feat: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if feat is None or not hasattr(feat, "properties"):
        return out
    try:
        props = [str(p) for p in feat.properties()]
    except Exception:
        return out
    for pname in props[:40]:
        val = _jcall(lambda p=pname: feat.getString(p))
        if val is None:
            val = _jcall(lambda p=pname: feat.getStringArray(p))
            if val is not None:
                val = [str(x) for x in val]
        if val is None:
            val = _jcall(lambda p=pname: feat.getBoolean(p))
        if val is not None and val != "":
            out[pname] = val
    return out


# -------------------------------------------------------- .mph ZIP 直读工具 --
def _read_mph_archive(path: Path) -> dict[str, Any]:
    """无需 COMSOL 内核即可从 .mph（ZIP 归档）中提取模型元信息。"""
    if not zipfile.is_zipfile(path):
        raise ValueError(f"不是有效的 .mph（ZIP）归档文件：{path}")
    info: dict[str, Any] = {
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "entries_count": 0,
        "has_preview_image": False,
        "file_version": None,
        "model_info": {},
    }
    with zipfile.ZipFile(path, "r") as zf:
        names = zf.namelist()
        info["entries_count"] = len(names)
        info["has_preview_image"] = any(n.lower().endswith(("modelimage.png", "thumbnail.png")) for n in names)
        info["sample_entries"] = names[:30]
        for fv_name in ("fileversion", "comsolversion"):
            if fv_name in names:
                try:
                    info["file_version"] = zf.read(fv_name).decode("utf-8", errors="replace").strip()
                except OSError:
                    pass
                break
        if "modelinfo.xml" in names:
            try:
                raw_xml = zf.read("modelinfo.xml").decode("utf-8", errors="replace")
                if "<!doctype" in raw_xml.lower() or "<!entity" in raw_xml.lower():
                    raise ValueError("modelinfo.xml 含禁止的 DTD/ENTITY 声明")
                root = ET.fromstring(raw_xml)
                meta: dict[str, str] = {}
                for k in ("title", "description", "author", "version", "lastModifiedBy", "dateModified", "dateCreated"):
                    val = root.attrib.get(k)
                    if val is None:
                        node = root.find(f".//{k}")
                        if node is not None and node.text:
                            val = node.text
                    if val:
                        meta[k] = val.strip()
                if not meta:
                    for child in list(root)[:12]:
                        txt = (child.text or "").strip()
                        if txt:
                            meta[child.tag] = txt
                info["model_info"] = meta
            except (ET.ParseError, OSError) as e:
                info["model_info_error"] = str(e)
    return info


# -------------------------------------------------------------- 工具实现集合 --
def tool_env_check(_args: dict[str, Any]) -> dict[str, Any]:
    env = probe_comsol_environment()
    env["note"] = (
        "当前就绪：可直接导入 SolidWorks/STEP 模型、调试边界条件与网格并求解"
        if env["ready_for_solve"]
        else "仅支持 .mph 归档元信息检查与模型扫描；如需读取/调试物理场边界与求解，请安装 COMSOL Multiphysics 与 pip install mph"
    )
    return env


def tool_scan_models(args: dict[str, Any]) -> dict[str, Any]:
    subdir = str(args.get("subdir") or "").strip()
    include_cad = bool(args.get("include_cad", True))
    limit = max(1, min(int(args.get("max_results") or 50), 200))
    search_roots = [_resolve_authorized_path(subdir, must_exist=True)] if subdir else _allowed_roots()
    exts = MODEL_AND_CAD_EXTS if include_cad else frozenset({".mph"})
    models: list[dict[str, Any]] = []
    cad_files: list[dict[str, Any]] = []
    for root in search_roots:
        if not root.exists():
            continue
        candidates = [root] if root.is_file() else root.rglob("*")
        for p in candidates:
            if not p.is_file():
                continue
            suf = p.suffix.lower()
            if suf not in exts:
                continue
            st = p.stat()
            item = {
                "path": str(p),
                "name": p.name,
                "ext": suf,
                "size_bytes": st.st_size,
                "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
            }
            if suf == ".mph":
                models.append(item)
            else:
                cad_files.append(item)
            if len(models) + len(cad_files) >= limit:
                break
        if len(models) + len(cad_files) >= limit:
            break
    return {
        "count": len(models) + len(cad_files),
        "roots": [str(r) for r in search_roots],
        "models": models,
        "cad_files": cad_files,
    }


def tool_inspect_model(args: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_authorized_path(str(args.get("model_path") or ""), must_exist=True)
    out = _read_mph_archive(path)
    if bool(args.get("deep", False)):
        model = _SESSION.load_model(path, reload=bool(args.get("reload", False)))
        jmodel = getattr(model, "java", None)
        details: dict[str, Any] = {
            "name": model.name() if hasattr(model, "name") else path.stem,
            "parameters": model.parameters(evaluate=True) if hasattr(model, "parameters") else {},
            "studies": list(model.studies()) if hasattr(model, "studies") else [],
            "physics": list(model.physics()) if hasattr(model, "physics") else [],
            "meshes": list(model.meshes()) if hasattr(model, "meshes") else [],
            "datasets": list(model.datasets()) if hasattr(model, "datasets") else [],
            "exports": list(model.exports()) if hasattr(model, "exports") else [],
        }
        if jmodel is not None and hasattr(jmodel, "component"):
            details["components"] = _jtags(jmodel.component())
        out["mph_details"] = details
    return out


def tool_import_cad(args: dict[str, Any]) -> dict[str, Any]:
    """将 SolidWorks（.sldprt/.sldasm）或 STEP/Parasolid 几何导入到 COMSOL .mph。"""
    cad_path = _resolve_authorized_path(str(args.get("cad_path") or ""), must_exist=True)
    if cad_path.suffix.lower() not in CAD_EXTS:
        raise ValueError(f"不支持的 CAD 文件格式：{cad_path.suffix}（支持：{sorted(CAD_EXTS)}）")

    mph_raw = str(args.get("model_path") or "").strip()
    save_raw = str(args.get("save_path") or "").strip()
    comp_tag = str(args.get("component") or "comp1").strip()
    geom_tag = str(args.get("geom") or "geom1").strip()
    feat_tag = str(args.get("feature_tag") or "imp1").strip()
    cad_type = str(args.get("import_type") or "auto").strip()
    dim = int(args.get("dimension") or 3)

    if mph_raw:
        mph_path = _resolve_authorized_path(mph_raw, must_exist=True)
        model = _SESSION.load_model(mph_path, reload=bool(args.get("reload", False)))
        save_target = _resolve_authorized_path(save_raw, must_exist=False) if save_raw else mph_path
    else:
        if not save_raw:
            save_target = cad_path.with_suffix(".mph")
        else:
            save_target = _resolve_authorized_path(save_raw, must_exist=False)
        model = _SESSION.create_model(cad_path.stem, key_path=save_target)

    jmodel = _require_java_model(model)
    if comp_tag not in _jtags(jmodel.component()):
        jmodel.component().create(comp_tag, True)
    comp = jmodel.component(comp_tag)
    if geom_tag not in _jtags(comp.geom()):
        comp.geom().create(geom_tag, dim)
    geom = comp.geom(geom_tag)
    if feat_tag not in _jtags(geom.feature()):
        imp = geom.feature().create(feat_tag, "Import")
    else:
        imp = geom.feature(feat_tag)
    imp.set("filename", str(cad_path))
    if cad_type and cad_type != "auto":
        imp.set("type", cad_type)
    else:
        imp.set("type", "auto")
    geom.run()

    n_dom = _jcall(lambda: int(geom.getNDomains()))
    n_bnd = _jcall(lambda: int(geom.getNBoundaries()))
    n_edge = _jcall(lambda: int(geom.getNEdges()))
    n_pt = _jcall(lambda: int(geom.getNVertices()))

    if save_target is not None:
        save_target.parent.mkdir(parents=True, exist_ok=True)
        model.save(str(save_target))
        _SESSION.register_model(save_target, model)

    return {
        "ok": True,
        "cad_path": str(cad_path),
        "component": comp_tag,
        "geom": geom_tag,
        "feature_tag": feat_tag,
        "saved_to": str(save_target) if save_target else None,
        "entities": {
            "domains": n_dom,
            "boundaries": n_bnd,
            "edges": n_edge,
            "points": n_pt,
        },
        "note": "SolidWorks 直读 .SLDPRT/.SLDASM 需要 COMSOL CAD Import Module / LiveLink；若报错可先从 SolidWorks 导出 .step 或 .x_t。",
    }


def tool_list_selections(args: dict[str, Any]) -> dict[str, Any]:
    """列出模型里的命名选择（Named Selections）、材料与几何域/边界统计。"""
    path = _resolve_authorized_path(str(args.get("model_path") or ""), must_exist=True)
    model = _SESSION.load_model(path, reload=bool(args.get("reload", False)))
    jmodel = _require_java_model(model)
    comp_tag, comp = _pick_component(jmodel, str(args.get("component") or "").strip() or None)

    selections: list[dict[str, Any]] = []
    # 组件级选择与全局选择都采集
    for scope_name, container in (
        ("component", _jcall(lambda: comp.selection())),
        ("global", _jcall(lambda: jmodel.selection())),
    ):
        if container is None:
            continue
        for stag in _jtags(container):
            s = container.get(stag) if hasattr(container, "get") else container(stag)
            info = _read_selection_info(s)
            info["tag"] = stag
            info["scope"] = scope_name
            info["label"] = _jcall(lambda x=s: _jstr(x.label())) or stag
            info["type"] = _jcall(lambda x=s: _jstr(x.getType())) or ""
            selections.append(info)

    materials: list[dict[str, Any]] = []
    mat_container = _jcall(lambda: comp.material())
    for mtag in _jtags(mat_container):
        mat = mat_container.get(mtag) if hasattr(mat_container, "get") else mat_container(mtag)
        materials.append(
            {
                "tag": mtag,
                "label": _jcall(lambda x=mat: _jstr(x.label())) or mtag,
                "selection": _read_selection_info(_jcall(lambda x=mat: x.selection())),
            }
        )

    geoms: dict[str, Any] = {}
    geom_container = _jcall(lambda: comp.geom())
    for gtag in _jtags(geom_container):
        g = geom_container.get(gtag) if hasattr(geom_container, "get") else geom_container(gtag)
        geoms[gtag] = {
            "domains": _jcall(lambda x=g: int(x.getNDomains())),
            "boundaries": _jcall(lambda x=g: int(x.getNBoundaries())),
            "edges": _jcall(lambda x=g: int(x.getNEdges())),
            "points": _jcall(lambda x=g: int(x.getNVertices())),
        }

    return {
        "model_path": str(path),
        "component": comp_tag,
        "geometries": geoms,
        "selections": selections,
        "materials": materials,
    }


def tool_get_parameters(args: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_authorized_path(str(args.get("model_path") or ""), must_exist=True)
    model = _SESSION.load_model(path, reload=bool(args.get("reload", False)))
    evaluate = bool(args.get("evaluate", True))
    params = model.parameters(evaluate=evaluate)
    if isinstance(params, dict):
        clean = {str(k): (v if isinstance(v, (int, float, str, bool)) else str(v)) for k, v in params.items()}
    else:
        clean = {"raw": str(params)}
    return {"model_path": str(path), "evaluate": evaluate, "count": len(clean), "parameters": clean}


def tool_set_parameters(args: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_authorized_path(str(args.get("model_path") or ""), must_exist=True)
    updates = args.get("parameters")
    if not isinstance(updates, dict) or not updates:
        raise ValueError('parameters 必须是非空对象，例如 {"V0": "5[V]"}')
    save_raw = str(args.get("save_path") or "").strip()
    save_path = _resolve_authorized_path(save_raw, must_exist=False) if save_raw else None
    model = _SESSION.load_model(path)
    applied: dict[str, str] = {}
    for k, v in updates.items():
        expr = str(v)
        model.parameter(str(k), expr)
        applied[str(k)] = expr
    if save_path is not None:
        if save_path.suffix.lower() != ".mph":
            raise PermissionError(f"model.save 仅允许 .mph 文件，拒绝：{save_path.suffix!r}")
        save_path.parent.mkdir(parents=True, exist_ok=True)
        model.save(str(save_path))
    return {"model_path": str(path), "applied": applied, "saved_to": str(save_path) if save_path else None}


def tool_inspect_physics(args: dict[str, Any]) -> dict[str, Any]:
    """读取物理场（mf / rmm 等）及下面所有边界条件/域特征节点的参数与选区。"""
    path = _resolve_authorized_path(str(args.get("model_path") or ""), must_exist=True)
    model = _SESSION.load_model(path, reload=bool(args.get("reload", False)))
    jmodel = _require_java_model(model)
    comp_tag, comp = _pick_component(jmodel, str(args.get("component") or "").strip() or None)
    phys_filter = str(args.get("physics_tag") or "").strip()

    phys_container = _jcall(lambda: comp.physics())
    phys_list: list[dict[str, Any]] = []
    for ptag in _jtags(phys_container):
        if phys_filter and ptag != phys_filter:
            continue
        pnode = phys_container.get(ptag) if hasattr(phys_container, "get") else phys_container(ptag)
        feats: list[dict[str, Any]] = []
        f_container = _jcall(lambda x=pnode: x.feature())
        for ftag in _jtags(f_container):
            fnode = f_container.get(ftag) if hasattr(f_container, "get") else f_container(ftag)
            feats.append(
                {
                    "tag": ftag,
                    "label": _jcall(lambda x=fnode: _jstr(x.label())) or ftag,
                    "type": _jcall(lambda x=fnode: _jstr(x.getType())) or "",
                    "active": _jcall(lambda x=fnode: bool(x.isActive()), True),
                    "selection": _read_selection_info(_jcall(lambda x=fnode: x.selection())),
                    "properties": _read_feature_props(fnode),
                }
            )
        phys_list.append(
            {
                "tag": ptag,
                "label": _jcall(lambda x=pnode: _jstr(x.label())) or ptag,
                "type": _jcall(lambda x=pnode: _jstr(x.getType())) or "",
                "selection": _read_selection_info(_jcall(lambda x=pnode: x.selection())),
                "features": feats,
            }
        )
    return {"model_path": str(path), "component": comp_tag, "physics": phys_list}


def tool_set_physics_feature(args: dict[str, Any]) -> dict[str, Any]:
    """创建或修改物理场边界条件/域特征（如电流激励、匝数、磁绝缘、周期性条件、启用状态与选区）。"""
    path = _resolve_authorized_path(str(args.get("model_path") or ""), must_exist=True)
    phys_tag = str(args.get("physics_tag") or "").strip()
    feat_tag = str(args.get("feature_tag") or "").strip()
    if not phys_tag or not feat_tag:
        raise ValueError("physics_tag 和 feature_tag 必填")
    save_raw = str(args.get("save_path") or "").strip()
    save_path = _resolve_authorized_path(save_raw, must_exist=False) if save_raw else None

    model = _SESSION.load_model(path)
    jmodel = _require_java_model(model)
    comp_tag, comp = _pick_component(jmodel, str(args.get("component") or "").strip() or None)
    phys_container = comp.physics()
    if phys_tag not in _jtags(phys_container):
        raise ValueError(f"物理场 {phys_tag!r} 不存在（现有：{_jtags(phys_container)}）")
    pnode = phys_container.get(phys_tag) if hasattr(phys_container, "get") else phys_container(phys_tag)
    f_container = pnode.feature()

    created = False
    if feat_tag not in _jtags(f_container):
        ftype = str(args.get("feature_type") or "").strip()
        if not ftype:
            raise ValueError(
                f"特征 {feat_tag!r} 不存在，新建时必须传 feature_type（如 'Coil' / 'PeriodicCondition' / 'MagneticInsulation'）"
            )
        fdim = int(args.get("dimension") if args.get("dimension") is not None else 2)
        fnode = f_container.create(feat_tag, ftype, fdim)
        created = True
    else:
        fnode = f_container.get(feat_tag) if hasattr(f_container, "get") else f_container(feat_tag)

    if args.get("active") is not None and hasattr(fnode, "active"):
        fnode.active(bool(args["active"]))

    if args.get("selection_named") or args.get("selection_entities") is not None or args.get("selection_all"):
        _apply_selection(
            _jcall(lambda: fnode.selection()),
            named=args.get("selection_named"),
            entities=args.get("selection_entities"),
            all_entities=bool(args.get("selection_all", False)),
        )

    applied_props: dict[str, Any] = {}
    props = args.get("properties")
    if isinstance(props, dict):
        for k, v in props.items():
            fnode.set(str(k), v)
            applied_props[str(k)] = v

    if save_path is not None:
        if save_path.suffix.lower() != ".mph":
            raise PermissionError(f"model.save 仅允许 .mph 文件，拒绝：{save_path.suffix!r}")
        save_path.parent.mkdir(parents=True, exist_ok=True)
        model.save(str(save_path))

    return {
        "ok": True,
        "model_path": str(path),
        "component": comp_tag,
        "physics_tag": phys_tag,
        "feature_tag": feat_tag,
        "created": created,
        "active": _jcall(lambda: bool(fnode.isActive()), True),
        "selection": _read_selection_info(_jcall(lambda: fnode.selection())),
        "applied_properties": applied_props,
        "saved_to": str(save_path) if save_path else None,
    }


def tool_set_material(args: dict[str, Any]) -> dict[str, Any]:
    """修改材料属性（如电导率、相对磁导率、剩磁）或重新绑定材料域选区。"""
    path = _resolve_authorized_path(str(args.get("model_path") or ""), must_exist=True)
    mat_tag = str(args.get("material_tag") or "").strip()
    if not mat_tag:
        raise ValueError("material_tag 必填")
    save_raw = str(args.get("save_path") or "").strip()
    save_path = _resolve_authorized_path(save_raw, must_exist=False) if save_raw else None

    model = _SESSION.load_model(path)
    jmodel = _require_java_model(model)
    comp_tag, comp = _pick_component(jmodel, str(args.get("component") or "").strip() or None)
    mat_container = comp.material()
    if mat_tag not in _jtags(mat_container):
        raise ValueError(f"材料 {mat_tag!r} 不存在（现有：{_jtags(mat_container)}）")
    mat = mat_container.get(mat_tag) if hasattr(mat_container, "get") else mat_container(mat_tag)

    if args.get("selection_named") or args.get("selection_entities") is not None or args.get("selection_all"):
        _apply_selection(
            _jcall(lambda: mat.selection()),
            named=args.get("selection_named"),
            entities=args.get("selection_entities"),
            all_entities=bool(args.get("selection_all", False)),
        )

    pg_tag = str(args.get("property_group") or "def").strip()
    applied: dict[str, Any] = {}
    props = args.get("properties")
    if isinstance(props, dict) and props:
        pg = mat.propertyGroup(pg_tag) if hasattr(mat, "propertyGroup") else mat
        for k, v in props.items():
            pg.set(str(k), v)
            applied[str(k)] = v

    if save_path is not None:
        if save_path.suffix.lower() != ".mph":
            raise PermissionError(f"model.save 仅允许 .mph 文件，拒绝：{save_path.suffix!r}")
        save_path.parent.mkdir(parents=True, exist_ok=True)
        model.save(str(save_path))

    return {
        "ok": True,
        "model_path": str(path),
        "component": comp_tag,
        "material_tag": mat_tag,
        "property_group": pg_tag,
        "selection": _read_selection_info(_jcall(lambda: mat.selection())),
        "applied_properties": applied,
        "saved_to": str(save_path) if save_path else None,
    }


def _collect_mesh_stats(mnode: Any) -> dict[str, Any]:
    stats: dict[str, Any] = {}
    num_elem = _jcall(lambda: int(mnode.getNumElem()))
    if num_elem is not None:
        stats["num_elements"] = num_elem
    min_q = _jcall(lambda: float(mnode.getMinQuality("skewness")))
    if min_q is None:
        min_q = _jcall(lambda: float(mnode.getQuality("skewness")))
    if min_q is not None:
        stats["min_quality_skewness"] = min_q
        stats["quality_warning"] = min_q < 0.1
    mean_q = _jcall(lambda: float(mnode.getMeanQuality("skewness")))
    if mean_q is not None:
        stats["mean_quality_skewness"] = mean_q
    return stats


def tool_inspect_mesh(args: dict[str, Any]) -> dict[str, Any]:
    """查看网格序列特征、全局/局部尺寸及单元数量与偏斜度质量统计。"""
    path = _resolve_authorized_path(str(args.get("model_path") or ""), must_exist=True)
    model = _SESSION.load_model(path, reload=bool(args.get("reload", False)))
    jmodel = _require_java_model(model)
    comp_tag, comp = _pick_component(jmodel, str(args.get("component") or "").strip() or None)
    mesh_filter = str(args.get("mesh_tag") or "").strip()

    mesh_container = _jcall(lambda: comp.mesh()) or _jcall(lambda: jmodel.mesh())
    meshes: list[dict[str, Any]] = []
    for mtag in _jtags(mesh_container):
        if mesh_filter and mtag != mesh_filter:
            continue
        mnode = mesh_container.get(mtag) if hasattr(mesh_container, "get") else mesh_container(mtag)
        feats: list[dict[str, Any]] = []
        f_container = _jcall(lambda x=mnode: x.feature())
        for ftag in _jtags(f_container):
            fnode = f_container.get(ftag) if hasattr(f_container, "get") else f_container(ftag)
            feats.append(
                {
                    "tag": ftag,
                    "label": _jcall(lambda x=fnode: _jstr(x.label())) or ftag,
                    "type": _jcall(lambda x=fnode: _jstr(x.getType())) or "",
                    "selection": _read_selection_info(_jcall(lambda x=fnode: x.selection())),
                    "properties": _read_feature_props(fnode),
                }
            )
        meshes.append(
            {
                "tag": mtag,
                "stats": _collect_mesh_stats(mnode),
                "features": feats,
            }
        )
    return {"model_path": str(path), "component": comp_tag, "meshes": meshes}


def tool_configure_mesh(args: dict[str, Any]) -> dict[str, Any]:
    """设置全局网格尺寸或针对局部选区（如电机气隙/齿槽）做加密，重新剖分并报告质量。"""
    path = _resolve_authorized_path(str(args.get("model_path") or ""), must_exist=True)
    save_raw = str(args.get("save_path") or "").strip()
    save_path = _resolve_authorized_path(save_raw, must_exist=False) if save_raw else None

    model = _SESSION.load_model(path)
    jmodel = _require_java_model(model)
    comp_tag, comp = _pick_component(jmodel, str(args.get("component") or "").strip() or None)
    mesh_container = comp.mesh()
    mtags = _jtags(mesh_container)
    mesh_tag = str(args.get("mesh_tag") or (mtags[0] if mtags else "mesh1")).strip()
    if mesh_tag not in mtags:
        mnode = mesh_container.create(mesh_tag)
    else:
        mnode = mesh_container.get(mesh_tag) if hasattr(mesh_container, "get") else mesh_container(mesh_tag)

    f_container = mnode.feature()
    size_tag = str(args.get("size_tag") or "size").strip()
    if size_tag not in _jtags(f_container):
        snode = f_container.create(size_tag, "Size")
    else:
        snode = f_container.get(size_tag) if hasattr(f_container, "get") else f_container(size_tag)

    if args.get("selection_named") or args.get("selection_entities") is not None:
        sel = _jcall(lambda: snode.selection())
        if sel is not None and args.get("selection_geom_level") is not None:
            _jcall(lambda: sel.geom("geom1", int(args["selection_geom_level"])))
        _apply_selection(
            sel,
            named=args.get("selection_named"),
            entities=args.get("selection_entities"),
        )

    applied: dict[str, Any] = {}
    if args.get("hpreset") is not None:
        # COMSOL 网格预设：1=极细化 .. 5=常规 .. 9=极粗化
        snode.set("hauto", int(args["hpreset"]))
        applied["hauto"] = int(args["hpreset"])
    for key in ("hmax", "hmin", "hgrad", "hcurve", "hnarrow"):
        if args.get(key) is not None:
            snode.set("custom", "on")
            snode.set(f"{key}active", True)
            snode.set(key, args[key])
            applied[key] = args[key]

    t0 = time.time()
    if bool(args.get("run_mesh", True)):
        mnode.run()
    elapsed = round(time.time() - t0, 2)

    if save_path is not None:
        if save_path.suffix.lower() != ".mph":
            raise PermissionError(f"model.save 仅允许 .mph 文件，拒绝：{save_path.suffix!r}")
        save_path.parent.mkdir(parents=True, exist_ok=True)
        model.save(str(save_path))

    return {
        "ok": True,
        "model_path": str(path),
        "component": comp_tag,
        "mesh_tag": mesh_tag,
        "size_tag": size_tag,
        "applied": applied,
        "elapsed_s": elapsed,
        "stats": _collect_mesh_stats(mnode),
        "saved_to": str(save_path) if save_path else None,
    }


def _solve_via_batch(path: Path, study: str | None, out_path: Path | None) -> dict[str, Any]:
    sys_root = str(Path(__file__).resolve().parent.parent)
    if sys_root not in sys.path:
        sys.path.insert(0, sys_root)
    import runtime as _rt

    env_info = probe_comsol_environment()
    batch = env_info.get("comsol_batch")
    if not batch:
        raise RuntimeError("未找到 comsolbatch 可执行文件，无法使用 batch 模式求解")
    target = out_path or path
    if target.suffix.lower() != ".mph":
        raise PermissionError(f"COMSOL 求解输出仅允许 .mph 文件，拒绝：{target.suffix!r}")
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [batch, "-inputfile", str(path), "-outputfile", str(target)]
    if study:
        cmd.extend(["-study", study])
    res = _rt.exec_cmd(cmd, cwd=target.parent, timeout=600.0, env=_rt.minimal_env())
    return {
        "mode": "batch",
        "ok": (not res.timed_out) and res.returncode == 0,
        "returncode": res.returncode,
        "timed_out": res.timed_out,
        "elapsed_s": round(res.duration_ms / 1000.0, 2),
        "output_path": str(target),
        "stdout": (res.stdout or "")[-2000:],
        "stderr": (res.stderr or "")[-2000:],
    }


def _collect_solver_diagnostics(model: Any) -> dict[str, Any]:
    jmodel = getattr(model, "java", None)
    if jmodel is None or not hasattr(jmodel, "sol"):
        return {}
    sols: list[dict[str, Any]] = []
    for stag in _jtags(jmodel.sol()):
        snode = jmodel.sol().get(stag) if hasattr(jmodel.sol(), "get") else jmodel.sol(stag)
        info: dict[str, Any] = {
            "tag": stag,
            "is_empty": _jcall(lambda x=snode: bool(x.isEmpty())),
        }
        probs = _jcall(lambda x=snode: [str(p) for p in x.getProblems()])
        if probs is not None:
            info["problems"] = probs
        sols.append(info)
    return {"solvers": sols}


def tool_solve(args: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_authorized_path(str(args.get("model_path") or ""), must_exist=True)
    study = str(args.get("study") or "").strip() or None
    save_raw = str(args.get("save_path") or "").strip()
    save_path = _resolve_authorized_path(save_raw, must_exist=False) if save_raw else None
    mode = str(args.get("mode") or "batch").strip().lower()
    if mode == "batch":
        res = _solve_via_batch(path, study, save_path)
        if not res["ok"]:
            raise RuntimeError(f"comsolbatch 求解失败（exit={res['returncode']}）：{res['stderr'] or res['stdout']}")
        return res
    if os.environ.get("COMSOL_ALLOW_INPROCESS_SOLVE", "").strip().lower() not in ("1", "true", "yes"):
        raise PermissionError(
            "出于进程隔离与可硬终止考量，默认仅允许 mode='batch' 求解；"
            "确需进程内 MPh 求解请显式设置 COMSOL_ALLOW_INPROCESS_SOLVE=1"
        )

    t0 = time.time()
    timeout_s = max(5.0, min(float(args.get("timeout_s") or 600.0), 600.0))

    def _run_mph() -> dict[str, Any]:
        model = _SESSION.load_model(path, reload=bool(args.get("reload", False)))
        if bool(args.get("build_geometry", True)) and hasattr(model, "build"):
            model.build()
        if bool(args.get("build_mesh", True)) and hasattr(model, "mesh"):
            model.mesh()
        if study:
            model.solve(study)
        else:
            model.solve()
        if save_path is not None:
            if save_path.suffix.lower() != ".mph":
                raise PermissionError(f"model.save 仅允许 .mph 文件，拒绝：{save_path.suffix!r}")
            save_path.parent.mkdir(parents=True, exist_ok=True)
            model.save(str(save_path))
        res_out: dict[str, Any] = {
            "mode": "mph",
            "ok": True,
            "model_path": str(path),
            "study": study or "(default)",
            "elapsed_s": round(time.time() - t0, 2),
            "saved_to": str(save_path) if save_path else None,
            "studies": list(model.studies()) if hasattr(model, "studies") else [],
        }
        diag = _collect_solver_diagnostics(model)
        if diag:
            res_out["diagnostics"] = diag
        return res_out

    import threading as _threading

    holder: dict[str, Any] = {}

    def _worker() -> None:
        try:
            holder["result"] = _run_mph()
        except Exception as exc:  # noqa: BLE001
            holder["error"] = exc

    th = _threading.Thread(target=_worker, daemon=True)
    th.start()
    th.join(timeout=timeout_s)
    if th.is_alive():
        raise TimeoutError(f"COMSOL MPh 求解超过 {timeout_s:.0f}s 未返回（建议改用 mode='batch' 以便硬杀进程）")
    if "error" in holder:
        raise holder["error"]
    return holder["result"]


def _summarize_values(val: Any) -> dict[str, Any]:
    if isinstance(val, (int, float)):
        return {"kind": "scalar", "value": float(val)}
    try:
        flat: list[float] = []
        stack = [val]
        while stack and len(flat) < 200000:
            cur = stack.pop()
            if isinstance(cur, (int, float)):
                flat.append(float(cur))
            elif hasattr(cur, "tolist"):
                stack.append(cur.tolist())
            elif isinstance(cur, (list, tuple)):
                stack.extend(reversed(cur))
        shape = list(getattr(val, "shape", (len(flat),)))
        if not flat:
            return {"kind": "empty", "shape": shape, "count": 0}
        return {
            "kind": "array",
            "shape": shape,
            "count": len(flat),
            "min": min(flat),
            "max": max(flat),
            "mean": sum(flat) / len(flat),
            "sample_head": flat[:10],
            "sample_tail": flat[-5:] if len(flat) > 10 else [],
        }
    except Exception:
        return {"kind": "text", "value": str(val)[:1000]}


def tool_evaluate(args: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_authorized_path(str(args.get("model_path") or ""), must_exist=True)
    expr = args.get("expression")
    if not expr:
        raise ValueError("expression 不能为空，例如 'rmm.Tz'（转矩）或 'mf.normB'（磁通密度）")
    dataset = str(args.get("dataset") or "").strip() or None
    unit = str(args.get("unit") or "").strip() or None
    model = _SESSION.load_model(path)
    kw: dict[str, Any] = {}
    if dataset:
        kw["dataset"] = dataset
    if unit:
        kw["unit"] = unit
    val = model.evaluate(expr, **kw)
    return {
        "model_path": str(path),
        "expression": expr,
        "dataset": dataset,
        "unit": unit,
        "summary": _summarize_values(val),
    }


_EXPORT_EXTS = frozenset({".mph", ".csv", ".txt", ".png", ".svg", ".pdf", ".vtu", ".vtk", ".dat", ".xlsx"})


def tool_export(args: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_authorized_path(str(args.get("model_path") or ""), must_exist=True)
    out_path = _resolve_authorized_path(str(args.get("output_path") or ""), must_exist=False)
    if out_path.suffix.lower() not in _EXPORT_EXTS:
        raise PermissionError(f"禁止导出不支持的文件扩展名 {out_path.suffix!r}（仅允许 {sorted(_EXPORT_EXTS)}）")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    export_name = str(args.get("export_name") or "").strip() or None
    model = _SESSION.load_model(path)
    if export_name:
        model.export(export_name, str(out_path))
    else:
        model.export(str(out_path))
    return {
        "model_path": str(path),
        "export_name": export_name,
        "output_path": str(out_path),
        "exists": out_path.exists(),
        "size_bytes": out_path.stat().st_size if out_path.exists() else 0,
    }


TOOLS: list[dict[str, Any]] = [
    {
        "name": "comsol_env_check",
        "description": "检查本机 COMSOL 安装、comsolbatch、Python mph 库与授权目录状态。",
        "inputSchema": {"type": "object", "properties": {}},
        "fn": tool_env_check,
    },
    {
        "name": "comsol_scan_models",
        "description": "扫描授权目录内的 .mph 模型及 SolidWorks/STEP/Parasolid CAD 文件。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "subdir": {"type": "string", "description": "可选子目录（必须在授权目录内）"},
                "include_cad": {
                    "type": "boolean",
                    "description": "是否同时扫描 .sldprt/.sldasm/.step/.x_t 等 CAD 文件，默认 true",
                },
                "max_results": {"type": "integer", "description": "最多返回条数，默认 50"},
            },
        },
        "fn": tool_scan_models,
    },
    {
        "name": "comsol_inspect_model",
        "description": "读取 .mph 模型元信息（无需 COMSOL 许可即可读 ZIP/modelinfo.xml；deep=true 时通过 mph 读参数/研究/物理场/网格/组件）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string", "description": ".mph 文件路径"},
                "deep": {"type": "boolean", "description": "是否调用 mph 加载模型详情，默认 false"},
                "reload": {"type": "boolean", "description": "是否强制重新加载，默认 false"},
            },
            "required": ["model_path"],
        },
        "fn": tool_inspect_model,
    },
    {
        "name": "comsol_import_cad",
        "description": "将 SolidWorks（.sldprt/.sldasm）或 STEP/Parasolid 几何导入 COMSOL .mph 并重建几何，返回域/边界数量。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cad_path": {"type": "string", "description": "SolidWorks / STEP / x_t 几何文件路径"},
                "model_path": {"type": "string", "description": "可选目标 .mph；留空则新建模型"},
                "save_path": {"type": "string", "description": "可选保存 .mph 路径（必须在授权目录内）"},
                "component": {"type": "string", "description": "组件 tag，默认 comp1"},
                "geom": {"type": "string", "description": "几何序列 tag，默认 geom1"},
                "feature_tag": {"type": "string", "description": "导入节点 tag，默认 imp1"},
                "import_type": {"type": "string", "description": "'auto'（默认）或 'solidworks'/'step' 等"},
                "dimension": {"type": "integer", "description": "空间维度 2 或 3，默认 3"},
            },
            "required": ["cad_path"],
        },
        "fn": tool_import_cad,
    },
    {
        "name": "comsol_list_selections",
        "description": "读取模型中的命名选择（Named Selections）、材料绑定及几何域/边界数量，用于精确设定边界条件与局部加密。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string", "description": ".mph 文件路径"},
                "component": {"type": "string", "description": "可选组件 tag，默认第一个组件"},
                "reload": {"type": "boolean", "description": "是否强制重新加载，默认 false"},
            },
            "required": ["model_path"],
        },
        "fn": tool_list_selections,
    },
    {
        "name": "comsol_get_parameters",
        "description": "通过 mph 读取 COMSOL 模型中的全局参数与计算值。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string", "description": ".mph 文件路径"},
                "evaluate": {"type": "boolean", "description": "是否求值，默认 true"},
                "reload": {"type": "boolean", "description": "是否重新加载，默认 false"},
            },
            "required": ["model_path"],
        },
        "fn": tool_get_parameters,
    },
    {
        "name": "comsol_set_parameters",
        "description": "通过 mph 修改 COMSOL 模型全局参数并可选另存为新 .mph 文件。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string", "description": "源 .mph 文件路径"},
                "parameters": {"type": "object", "description": '要设置的参数键值，如 {"I0": "15[A]"}'},
                "save_path": {"type": "string", "description": "可选保存路径（必须在授权目录内）"},
            },
            "required": ["model_path", "parameters"],
        },
        "fn": tool_set_parameters,
    },
    {
        "name": "comsol_inspect_physics",
        "description": "读取模型物理场（如 mf 磁场 / rmm 旋转机械）下所有边界条件/域特征、激活状态、选区与参数值。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string", "description": ".mph 文件路径"},
                "component": {"type": "string", "description": "可选组件 tag"},
                "physics_tag": {"type": "string", "description": "可选物理场 tag，如 'mf' 或 'rmm'"},
                "reload": {"type": "boolean", "description": "是否强制重新加载"},
            },
            "required": ["model_path"],
        },
        "fn": tool_inspect_physics,
    },
    {
        "name": "comsol_set_physics_feature",
        "description": "创建或修改物理场边界条件/激励特征（绑定 Named Selection 或编号、设电流/匝数/磁绝缘/周期性边界参数、启用/禁用）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string", "description": ".mph 文件路径"},
                "component": {"type": "string", "description": "可选组件 tag"},
                "physics_tag": {"type": "string", "description": "物理场 tag，如 'mf' / 'rmm'"},
                "feature_tag": {"type": "string", "description": "特征节点 tag，如 'coil1' / 'mi1' / 'pc1'"},
                "feature_type": {
                    "type": "string",
                    "description": "新建特征时的 COMSOL 类型名，如 'Coil' / 'PeriodicCondition'",
                },
                "dimension": {"type": "integer", "description": "新建特征适用维度（域=3或2，边界=2或1）"},
                "active": {"type": "boolean", "description": "可选启用或禁用该特征"},
                "selection_named": {"type": "string", "description": "绑定的 Named Selection 名称"},
                "selection_entities": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "显式实体编号列表",
                },
                "selection_all": {"type": "boolean", "description": "是否绑定全部实体"},
                "properties": {"type": "object", "description": "要设置的特征属性键值"},
                "save_path": {"type": "string", "description": "可选保存 .mph 路径"},
            },
            "required": ["model_path", "physics_tag", "feature_tag"],
        },
        "fn": tool_set_physics_feature,
    },
    {
        "name": "comsol_set_material",
        "description": "修改材料电磁/热属性（如相对磁导率、电导率）或重新绑定材料域选区。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string", "description": ".mph 文件路径"},
                "component": {"type": "string", "description": "可选组件 tag"},
                "material_tag": {"type": "string", "description": "材料节点 tag，如 'mat1'"},
                "property_group": {"type": "string", "description": "属性组 tag，默认 'def'"},
                "selection_named": {"type": "string", "description": "可选绑定的 Named Selection"},
                "selection_entities": {"type": "array", "items": {"type": "integer"}, "description": "可选实体编号"},
                "selection_all": {"type": "boolean", "description": "是否绑定全部域"},
                "properties": {
                    "type": "object",
                    "description": '材料属性键值，如 {"electricconductivity": "5.998e7[S/m]"}',
                },
                "save_path": {"type": "string", "description": "可选保存路径"},
            },
            "required": ["model_path", "material_tag"],
        },
        "fn": tool_set_material,
    },
    {
        "name": "comsol_inspect_mesh",
        "description": "查看模型网格序列配置、总单元数与单元质量（skewness 最小值/均值），诊断导入几何碎面导致的低质量单元。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string", "description": ".mph 文件路径"},
                "component": {"type": "string", "description": "可选组件 tag"},
                "mesh_tag": {"type": "string", "description": "可选网格 tag，如 'mesh1'"},
                "reload": {"type": "boolean", "description": "是否强制重新加载"},
            },
            "required": ["model_path"],
        },
        "fn": tool_inspect_mesh,
    },
    {
        "name": "comsol_configure_mesh",
        "description": "调整全局网格精细度或对气隙/永磁体/绕组等局部选区做 Size 加密，重新剖分并返回单元数与最小网格质量。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string", "description": ".mph 文件路径"},
                "component": {"type": "string", "description": "可选组件 tag"},
                "mesh_tag": {"type": "string", "description": "网格 tag，默认第一个网格或 mesh1"},
                "size_tag": {
                    "type": "string",
                    "description": "尺寸特征 tag，默认 'size'（局部加密可传 'size_airgap' 等）",
                },
                "selection_named": {"type": "string", "description": "局部加密绑定的 Named Selection，如 'airgap'"},
                "selection_entities": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "局部加密显式实体编号",
                },
                "selection_geom_level": {"type": "integer", "description": "局部选区维度（3=域，2=边界，1=边）"},
                "hpreset": {"type": "integer", "description": "预设精细度 1(极细化)~9(极粗化)，5=常规"},
                "hmax": {"type": "string", "description": "最大单元尺寸，如 '0.5[mm]'"},
                "hmin": {"type": "string", "description": "最小单元尺寸，如 '0.05[mm]'"},
                "hgrad": {"type": "number", "description": "最大单元增长率，如 1.3"},
                "hcurve": {"type": "number", "description": "曲率因子，如 0.3"},
                "hnarrow": {"type": "number", "description": "狭窄区域分辨率，如 1.0"},
                "run_mesh": {"type": "boolean", "description": "是否立即重剖网格，默认 true"},
                "save_path": {"type": "string", "description": "可选保存 .mph 路径"},
            },
            "required": ["model_path"],
        },
        "fn": tool_configure_mesh,
    },
    {
        "name": "comsol_solve",
        "description": "构建几何/网格并求解 COMSOL 研究（返回求解耗时、研究清单与求解器问题诊断）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string", "description": ".mph 文件路径"},
                "study": {"type": "string", "description": "可选研究名称，如 'Study 1'"},
                "save_path": {"type": "string", "description": "求解后可选保存路径"},
                "mode": {
                    "type": "string",
                    "description": "'batch'（默认，可硬终止）或 'mph'（需 COMSOL_ALLOW_INPROCESS_SOLVE=1）",
                },
                "build_geometry": {"type": "boolean", "description": "是否先构建几何，默认 true"},
                "build_mesh": {"type": "boolean", "description": "是否先划分网格，默认 true"},
                "reload": {"type": "boolean", "description": "是否强制重新加载模型"},
            },
            "required": ["model_path"],
        },
        "fn": tool_solve,
    },
    {
        "name": "comsol_evaluate",
        "description": "通过 mph 对已求解模型求值（如电磁转矩、气隙磁密、磁能、损耗）并返回统计摘要，用于网格无关性与精度验证。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string", "description": ".mph 文件路径"},
                "expression": {"type": "string", "description": "COMSOL 物理量表达式，如 'rmm.Tz' / 'mf.normB'"},
                "dataset": {"type": "string", "description": "可选数据集名称"},
                "unit": {"type": "string", "description": "可选目标单位，如 'N*m' / 'T'"},
            },
            "required": ["model_path", "expression"],
        },
        "fn": tool_evaluate,
    },
    {
        "name": "comsol_export",
        "description": "通过 mph 导出 COMSOL 模型里的结果表/图像到授权输出路径。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model_path": {"type": "string", "description": ".mph 文件路径"},
                "output_path": {"type": "string", "description": "导出文件保存路径（必须在授权目录内）"},
                "export_name": {"type": "string", "description": "可选导出节点名称"},
            },
            "required": ["model_path", "output_path"],
        },
        "fn": tool_export,
    },
]

_TOOL_MAP = {t["name"]: t for t in TOOLS}


# --------------------------------------------------------------- MCP 主循环 --
def _send(obj: dict[str, Any]) -> None:
    raw = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


def handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    mid = req.get("id")
    method = str(req.get("method") or "")
    params = req.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "serverInfo": SERVER_INFO,
                "capabilities": {"tools": {}},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "tools": [
                    {
                        "name": t["name"],
                        "description": t["description"],
                        "inputSchema": t["inputSchema"],
                    }
                    for t in TOOLS
                ]
            },
        }
    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        spec = _TOOL_MAP.get(name)
        if spec is None:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "content": [{"type": "text", "text": f"未知 COMSOL 工具：{name}"}],
                    "isError": True,
                },
            }
        try:
            data = spec["fn"](args if isinstance(args, dict) else {})
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                    "isError": True,
                },
            }

    if mid is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": mid,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    try:
        while True:
            line_b = sys.stdin.buffer.readline()
            if not line_b:
                break
            line = line_b.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as e:
                _send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {e}"}})
                continue
            if isinstance(req, dict):
                resp = handle_request(req)
                if resp is not None:
                    _send(resp)
    finally:
        _SESSION.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
