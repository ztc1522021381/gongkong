"""COMSOL Multiphysics 本机 stdio MCP（零端口）全链路测试。"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent  # noqa: E402
import mcp_client as MC  # noqa: E402
from webapp import api, runner  # noqa: E402


def _load_comsol_server():
    spec = importlib.util.spec_from_file_location(
        "comsol_mcp_server_test",
        ROOT / "tools" / "comsol_mcp_server.py",
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["comsol_mcp_server_test"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("comsol_mcp_server_test", None)
    return mod


CMS = _load_comsol_server()


def _make_sample_mph(path: Path, *, title: str = "电机温升仿真", version: str = "6.2.0.290") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    xml = (
        f'<modelinfo title="{title}" author="engineer" '
        f'description="定子绕组稳态传热模型" version="1.0" dateModified="2026-12-16"/>'
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("fileversion", version)
        zf.writestr("modelinfo.xml", xml)
        zf.writestr("modelimage.png", b"\x89PNG\r\n\x1a\n")
        zf.writestr("model.xml", "<model/>")
    return path


def _comsol_cfg(allowed_dir: Path) -> MC.McpServerConfig:
    return MC.McpServerConfig.from_dict(
        {
            "id": "comsol-stdio-mcp",
            "transport": "stdio",
            "command": sys.executable,
            "args": [str(ROOT / "tools" / "comsol_mcp_server.py")],
            "cwd": str(ROOT),
            "env": {"COMSOL_ALLOWED_ROOTS": str(allowed_dir)},
            "enabled": True,
            "direction": "*",
            "timeout_s": 30,
        }
    )


def test_stdio_probe_and_env_check(tmp_path):
    all_expected = {
        "comsol_env_check",
        "comsol_scan_models",
        "comsol_inspect_model",
        "comsol_import_cad",
        "comsol_list_selections",
        "comsol_get_parameters",
        "comsol_set_parameters",
        "comsol_inspect_physics",
        "comsol_set_physics_feature",
        "comsol_set_material",
        "comsol_inspect_mesh",
        "comsol_configure_mesh",
        "comsol_solve",
        "comsol_evaluate",
        "comsol_export",
    }
    read_only = {
        "comsol_env_check",
        "comsol_scan_models",
        "comsol_inspect_model",
        "comsol_list_selections",
        "comsol_get_parameters",
        "comsol_inspect_physics",
        "comsol_inspect_mesh",
        "comsol_evaluate",
    }
    # 未显式配置 allowed_tools 时，默认只自动放行纯只读工具（M12）
    cfg_default = _comsol_cfg(tmp_path)
    probe_default = MC.probe_mcp_server(cfg_default)
    assert probe_default["ok"] is True
    assert {t["name"] for t in probe_default["tools"]} == read_only

    # 显式授予 allowed_tools 后挂载全部所需工具
    cfg = MC.McpServerConfig.from_dict({**cfg_default.to_dict(), "allowed_tools": sorted(all_expected)})
    probe = MC.probe_mcp_server(cfg)
    assert probe["ok"] is True
    names = {t["name"] for t in probe["tools"]}
    assert all_expected.issubset(names)

    mgr = MC.McpManager([cfg])
    try:
        mounted = mgr.connect_all()
        assert len(mounted) == len(all_expected)
        res = mgr.call("mcp__comsol-stdio-mcp__comsol_env_check", {})
        assert res["ok"] is True
        payload = json.loads(res["text"])
        assert payload["ready_for_archive_inspect"] is True
        assert str(tmp_path.resolve()) in payload["allowed_roots"]
    finally:
        mgr.close_all()


def test_stdio_scan_cad_inspect_and_sandbox_guard(tmp_path):
    auth_dir = tmp_path / "authorized"
    outside_dir = tmp_path / "outside"
    mph_ok = _make_sample_mph(auth_dir / "motor" / "stator_heat.mph", title="定子电磁测试")
    sw_ok = auth_dir / "motor" / "rotor.SLDPRT"
    sw_ok.parent.mkdir(parents=True, exist_ok=True)
    sw_ok.write_bytes(b"SOLIDWORKS-DUMMY")
    step_ok = auth_dir / "motor" / "stator.step"
    step_ok.write_text("ISO-10303-21;", encoding="utf-8")

    mph_out = _make_sample_mph(outside_dir / "secret.mph", title="越界模型")

    cfg = _comsol_cfg(auth_dir)
    mgr = MC.McpManager([cfg])
    try:
        mgr.connect_all()
        scan = mgr.call("mcp__comsol-stdio-mcp__comsol_scan_models", {})
        assert scan["ok"] is True
        scan_data = json.loads(scan["text"])
        assert len(scan_data["models"]) == 1
        assert len(scan_data["cad_files"]) == 2
        assert Path(scan_data["models"][0]["path"]).resolve() == mph_ok.resolve()

        insp = mgr.call("mcp__comsol-stdio-mcp__comsol_inspect_model", {"model_path": str(mph_ok)})
        assert insp["ok"] is True
        insp_data = json.loads(insp["text"])
        assert insp_data["file_version"] == "6.2.0.290"
        assert insp_data["has_preview_image"] is True
        assert insp_data["model_info"]["title"] == "定子电磁测试"

        # 越界读取与越界相对路径均必须被拒绝
        bad = mgr.call("mcp__comsol-stdio-mcp__comsol_inspect_model", {"model_path": str(mph_out)})
        assert bad["ok"] is False
        assert "授权目录" in bad["text"] or "越界" in bad["text"]

        bad2 = mgr.call("mcp__comsol-stdio-mcp__comsol_inspect_model", {"model_path": "../outside/secret.mph"})
        assert bad2["ok"] is False
        assert "授权目录" in bad2["text"] or "越界" in bad2["text"]
    finally:
        mgr.close_all()


def test_missing_mph_reports_explicit_error_never_fakes_data(tmp_path, monkeypatch):
    auth_dir = tmp_path / "work"
    mph_file = _make_sample_mph(auth_dir / "demo.mph")
    monkeypatch.setenv("COMSOL_ALLOWED_ROOTS", str(auth_dir))
    monkeypatch.setattr(CMS.importlib.util, "find_spec", lambda name: None if name == "mph" else object())

    resp = CMS.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "comsol_get_parameters", "arguments": {"model_path": str(mph_file)}},
        }
    )
    assert resp is not None
    assert resp["result"]["isError"] is True
    assert "mph" in resp["result"]["content"][0]["text"]


def _build_fake_java_mph_classes():
    """构造最小仿真 COMSOL Java API 层对象树（component / geom / selection / physics / mesh / sol）。"""

    class _Container:
        def __init__(self, items=None, factory=None):
            self._items = dict(items or {})
            self._factory = factory

        def tags(self):
            return list(self._items.keys())

        def get(self, tag):
            return self._items[tag]

        def __call__(self, tag):
            return self._items[tag]

        def create(self, tag, *args):
            obj = self._factory(tag, *args)
            self._items[tag] = obj
            return obj

    class _Selection:
        def __init__(self, named="", dim=3, entities=None, is_all=False, label="", stype="Explicit"):
            self._named = named
            self._dim = dim
            self._entities = list(entities or [])
            self._all = is_all
            self._label = label
            self._type = stype

        def named(self, val=None):
            if val is None:
                return self._named
            self._named = val
            self._all = False

        def set(self, vals):
            self._entities = [int(x) for x in vals]
            self._named = ""
            self._all = False

        def all(self):
            self._all = True
            self._named = ""

        def geom(self, _g, dim):
            self._dim = dim

        def dimension(self):
            return self._dim

        def entities(self):
            return list(self._entities)

        def isAll(self):
            return self._all

        def label(self):
            return self._label

        def getType(self):
            return self._type

    class _Feature:
        def __init__(self, tag, ftype="", label="", props=None, sel=None):
            self._tag = tag
            self._type = ftype
            self._label = label or tag
            self._props = dict(props or {})
            self._sel = sel or _Selection()
            self._active = True

        def label(self):
            return self._label

        def getType(self):
            return self._type

        def isActive(self):
            return self._active

        def active(self, v):
            self._active = bool(v)

        def selection(self):
            return self._sel

        def properties(self):
            return list(self._props.keys())

        def getString(self, k):
            v = self._props.get(k)
            return str(v) if isinstance(v, (str, int, float)) else None

        def getStringArray(self, k):
            v = self._props.get(k)
            return list(v) if isinstance(v, list) else None

        def getBoolean(self, k):
            v = self._props.get(k)
            return bool(v) if isinstance(v, bool) else None

        def set(self, k, v):
            self._props[k] = v

    class _Geom:
        def __init__(self, tag="geom1", dim=3):
            self._tag = tag
            self._dim = dim
            self._feats = _Container(factory=lambda t, ft: _Feature(t, ft))

        def feature(self, t=None):
            return self._feats if t is None else self._feats.get(t)

        def run(self):
            pass

        def getNDomains(self):
            return 14

        def getNBoundaries(self):
            return 92

        def getNEdges(self):
            return 210

        def getNVertices(self):
            return 130

    class _Physics:
        def __init__(self, tag, ptype, feats):
            self._tag = tag
            self._type = ptype
            self._sel = _Selection(is_all=True)
            self._feats = _Container(feats, factory=lambda t, ft, d=2: _Feature(t, ft, sel=_Selection(dim=d)))

        def label(self):
            return "旋转机械磁场" if self._tag == "rmm" else self._tag

        def getType(self):
            return self._type

        def selection(self):
            return self._sel

        def feature(self, t=None):
            return self._feats if t is None else self._feats.get(t)

    class _Material:
        def __init__(self, tag, label, sel, props):
            self._tag = tag
            self._label = label
            self._sel = sel
            self._props = dict(props)

        def label(self):
            return self._label

        def selection(self):
            return self._sel

        def propertyGroup(self, _pg="def"):
            return self

        def set(self, k, v):
            self._props[k] = v

    class _Mesh:
        def __init__(self, tag="mesh1"):
            self._tag = tag
            self._num_elem = 24000
            self._min_q = 0.08
            self._mean_q = 0.62
            self._feats = _Container(
                {"size": _Feature("size", "Size", "全局尺寸", {"hauto": 5})},
                factory=lambda t, ft: _Feature(t, ft),
            )

        def feature(self, t=None):
            return self._feats if t is None else self._feats.get(t)

        def run(self):
            if "size_airgap" in self._feats.tags():
                self._num_elem = 68500
                self._min_q = 0.24
                self._mean_q = 0.74

        def getNumElem(self):
            return self._num_elem

        def getMinQuality(self, _m):
            return self._min_q

        def getMeanQuality(self, _m):
            return self._mean_q

    class _Sol:
        def isEmpty(self):
            return False

        def getProblems(self):
            return []

    class _Comp:
        def __init__(self):
            self._geom = _Container({"geom1": _Geom()}, factory=lambda t, d=3: _Geom(t, d))
            self._sel = _Container(
                {
                    "sel_airgap": _Selection(dim=3, entities=[5, 6], label="气隙"),
                    "sel_winding": _Selection(dim=3, entities=[7, 8, 9], label="定子绕组"),
                    "sel_outer": _Selection(dim=2, entities=[1, 2], label="外边界"),
                }
            )
            self._mat = _Container(
                {
                    "mat1": _Material(
                        "mat1", "Copper", _Selection(named="sel_winding", dim=3), {"electricconductivity": "5.998e7"}
                    ),
                }
            )
            self._phys = _Container(
                {
                    "rmm": _Physics(
                        "rmm",
                        "RotatingMachineryMagnetic",
                        {
                            "mi1": _Feature(
                                "mi1", "MagneticInsulation", "磁绝缘", {}, _Selection(named="sel_outer", dim=2)
                            ),
                            "coil1": _Feature(
                                "coil1",
                                "Coil",
                                "定子线圈",
                                {"ICoil": "10[A]", "N": "120"},
                                _Selection(named="sel_winding", dim=3),
                            ),
                        },
                    ),
                }
            )
            self._mesh = _Container({"mesh1": _Mesh()}, factory=lambda t: _Mesh(t))

        def geom(self, t=None):
            return self._geom if t is None else self._geom.get(t)

        def selection(self, t=None):
            return self._sel if t is None else self._sel.get(t)

        def material(self, t=None):
            return self._mat if t is None else self._mat.get(t)

        def physics(self, t=None):
            return self._phys if t is None else self._phys.get(t)

        def mesh(self, t=None):
            return self._mesh if t is None else self._mesh.get(t)

    class _JModel:
        def __init__(self):
            self._comp = _Container({"comp1": _Comp()}, factory=lambda t, _flag=True: _Comp())
            self._sel = _Container()
            self._sol = _Container({"sol1": _Sol()})

        def component(self, t=None):
            return self._comp if t is None else self._comp.get(t)

        def selection(self, t=None):
            return self._sel if t is None else self._sel.get(t)

        def sol(self, t=None):
            return self._sol if t is None else self._sol.get(t)

    class _DummyModel:
        def __init__(self, p: Path):
            self.path = p
            self.java = _JModel()
            self._params = {"I0": "10[A]", "rpm": "1500[rpm]"}

        def name(self):
            return self.path.stem

        def parameters(self, evaluate=True):
            return dict(self._params)

        def parameter(self, k, v):
            self._params[k] = v

        def studies(self):
            return ["Study 1"]

        def physics(self):
            return ["rmm"]

        def meshes(self):
            return ["mesh1"]

        def datasets(self):
            return ["Study 1/Solution 1"]

        def exports(self):
            return ["Data 1"]

        def build(self):
            pass

        def mesh(self):
            self.java.component("comp1").mesh("mesh1").run()

        def solve(self, study=None):
            pass

        def save(self, dst):
            _make_sample_mph(Path(dst), title=self.path.stem)

        def evaluate(self, expr, dataset=None, unit=None):
            if "Tz" in str(expr):
                return 12.45
            return [[1.1, 1.3], [1.4, 1.6]]

        def export(self, *args):
            out = Path(args[-1])
            out.write_text("angle,Tz\n0,12.45\n", encoding="utf-8")

    class _DummyClient:
        def load(self, p):
            return _DummyModel(Path(p))

        def create(self, name):
            return _DummyModel(Path(f"{name}.mph"))

        def remove(self, m):
            pass

        def clear(self):
            pass

    return _DummyClient


def test_mocked_solidworks_to_electromagnetic_workflow(tmp_path, monkeypatch):
    auth_dir = tmp_path / "motor_sim"
    auth_dir.mkdir()
    sw_file = auth_dir / "pmsm_rotor_stator.SLDPRT"
    sw_file.write_bytes(b"SOLIDWORKS-CAD")
    imported_mph = auth_dir / "pmsm_motor.mph"
    solved_mph = auth_dir / "pmsm_motor_solved.mph"
    export_csv = auth_dir / "exports" / "torque.csv"
    outside_cad = tmp_path / "outside.step"
    outside_cad.write_text("STEP", encoding="utf-8")

    ClientCls = _build_fake_java_mph_classes()
    fake_mph = types.ModuleType("mph")
    fake_mph.start = lambda **kw: ClientCls()

    monkeypatch.setenv("COMSOL_ALLOWED_ROOTS", str(auth_dir))
    monkeypatch.setenv("COMSOL_ALLOW_INPROCESS_SOLVE", "1")
    monkeypatch.setitem(sys.modules, "mph", fake_mph)
    orig_find_spec = CMS.importlib.util.find_spec
    monkeypatch.setattr(CMS.importlib.util, "find_spec", lambda n: object() if n == "mph" else orig_find_spec(n))
    CMS._SESSION.close()
    try:
        # 1. 越界 CAD 导入必须被拦截
        with pytest.raises(PermissionError):
            CMS.tool_import_cad({"cad_path": str(outside_cad)})

        # 2. SolidWorks CAD 导入并保存为 .mph
        imp = CMS.tool_import_cad({"cad_path": str(sw_file), "save_path": str(imported_mph)})
        assert imp["ok"] is True
        assert imp["entities"]["domains"] == 14
        assert imp["entities"]["boundaries"] == 92
        assert imported_mph.exists()

        # 3. 列出命名选择与材料
        sels = CMS.tool_list_selections({"model_path": str(imported_mph)})
        assert {s["tag"] for s in sels["selections"]} >= {"sel_airgap", "sel_winding", "sel_outer"}
        assert sels["materials"][0]["tag"] == "mat1"

        # 4. 读取并调试物理场边界条件与材料
        phys = CMS.tool_inspect_physics({"model_path": str(imported_mph)})
        assert phys["physics"][0]["tag"] == "rmm"
        assert any(f["tag"] == "coil1" for f in phys["physics"][0]["features"])

        upd_bc = CMS.tool_set_physics_feature(
            {
                "model_path": str(imported_mph),
                "physics_tag": "rmm",
                "feature_tag": "coil1",
                "selection_named": "sel_winding",
                "properties": {"ICoil": "18[A]", "N": "150"},
            }
        )
        assert upd_bc["created"] is False
        assert upd_bc["applied_properties"]["ICoil"] == "18[A]"

        new_bc = CMS.tool_set_physics_feature(
            {
                "model_path": str(imported_mph),
                "physics_tag": "rmm",
                "feature_tag": "pc1",
                "feature_type": "PeriodicCondition",
                "dimension": 2,
                "selection_entities": [10, 11],
            }
        )
        assert new_bc["created"] is True

        mat = CMS.tool_set_material(
            {
                "model_path": str(imported_mph),
                "material_tag": "mat1",
                "properties": {"electricconductivity": "5.8e7[S/m]"},
            }
        )
        assert mat["applied_properties"]["electricconductivity"] == "5.8e7[S/m]"

        # 5. 检查初始网格质量（发现气隙低质量偏斜度预警）→ 气隙局部加密后质量提升
        m0 = CMS.tool_inspect_mesh({"model_path": str(imported_mph)})
        assert m0["meshes"][0]["stats"]["quality_warning"] is True

        m1 = CMS.tool_configure_mesh(
            {
                "model_path": str(imported_mph),
                "size_tag": "size_airgap",
                "selection_named": "sel_airgap",
                "selection_geom_level": 3,
                "hmax": "0.25[mm]",
                "hmin": "0.05[mm]",
                "save_path": str(imported_mph),
            }
        )
        assert m1["stats"]["num_elements"] == 68500
        assert m1["stats"]["min_quality_skewness"] == pytest.approx(0.24)
        assert m1["stats"]["quality_warning"] is False

        # 6. 求解、诊断与物理量求值/导出
        sol = CMS.tool_solve(
            {"model_path": str(imported_mph), "study": "Study 1", "mode": "mph", "save_path": str(solved_mph)}
        )
        assert sol["ok"] is True
        assert sol["diagnostics"]["solvers"][0]["problems"] == []

        ev = CMS.tool_evaluate({"model_path": str(solved_mph), "expression": "rmm.Tz", "unit": "N*m"})
        assert ev["summary"]["kind"] == "scalar"
        assert ev["summary"]["value"] == pytest.approx(12.45)

        exp = CMS.tool_export({"model_path": str(solved_mph), "output_path": str(export_csv), "export_name": "Data 1"})
        assert exp["exists"] is True and exp["size_bytes"] > 0
    finally:
        CMS._SESSION.close()


def test_api_runner_and_prompt_wire_comsol(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    (tmp_path / "directions" / "embedded" / "skills").mkdir(parents=True)

    saved = api.mcp_config_save(
        {
            "direction": "plc",
            "servers": [
                {
                    "id": "comsol-stdio-mcp",
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": [str(ROOT / "tools" / "comsol_mcp_server.py")],
                    "enabled": True,
                    "direction": "*",
                    "timeout_s": 600,
                }
            ],
            "bridge": {
                "comsol_bin": "",
                "comsol_allowed_roots": [str(tmp_path / "sim")],
            },
        }
    )
    assert "comsol" in saved
    assert any(p["id"] == "comsol-stdio-mcp" for p in saved["presets"])
    assert saved["bridge"]["comsol_allowed_roots"] == [str((tmp_path / "sim").resolve())]

    collected = runner._collect_mcp_configs("plc")
    assert len(collected) == 1
    assert collected[0].env.get("COMSOL_ALLOWED_ROOTS") == str((tmp_path / "sim").resolve())
    assert collected[0].timeout_s == 600.0

    orig_load = MC.load_mcp_servers
    monkeypatch.setattr(MC, "load_mcp_servers", lambda _root: orig_load(tmp_path))
    prompt_plc = agent.system_prompt_for("plc")
    assert "comsol-stdio-mcp" in prompt_plc
    assert "comsol_inspect_physics" in prompt_plc
    assert "comsol_configure_mesh" in prompt_plc
