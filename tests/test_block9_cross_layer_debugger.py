# -*- coding: utf-8 -*-
"""AP 9.4 — Cross-Layer-Debugger, Smali-Power-Features, Unicorn-Snapshot-Parität & MCP-Debug-Tests."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.java.dalvik import DalvikException, DalvikVM, MethodDef
from core.java.debug import JavaDebugger, build_object_node, safe_eval
from core.java.debug_unified import DebugSession
from core.java.deviation_journal import DeviationJournal
from core.java.objects import JArray, JObject, JString
from core.native.engine_arm64 import Arm64Engine
from mcp_server import tools as mcp_tools
from services.native_emu_service import NativeEmuService
from services.native_ffi_service import NativeFfiService
from services.native_jni_env_service import NativeJniEnvService
from ui.controllers.debugger_controller import DebuggerController


def test_build_object_node_collections_and_safe_eval():
    hm = JObject("Ljava/util/HashMap;", {"$map": {"token": JString("abc"), "count": 3}})
    al = JObject("Ljava/util/ArrayList;", {"__items": [10, 20, 30]})
    arr = JArray("[I", [7, 8, 9])

    t_hm = build_object_node("v0", hm)
    assert any(c["label"] == "$map" and len(c["children"]) == 2 for c in t_hm["children"])
    t_al = build_object_node("v1", al)
    assert any(c["label"] == "__items" and len(c["children"]) == 3 for c in t_al["children"])

    env = {"v0": hm, "v1": arr, "v2": JString("hello")}
    assert safe_eval("v1[1] + 5", env) == 13
    assert safe_eval("v1.length", env) == 3
    assert safe_eval("v2.length", env) == 5
    with pytest.raises(ValueError):
        safe_eval("v0.__class__", env)


def test_java_debugger_power_features_caller_watchpoints_logpoints_force_ret():
    vm = DalvikVM()
    vm.deviations = DeviationJournal()

    # <clinit>-Fehler wird ins DeviationJournal protokolliert
    vm.register(MethodDef("Ltest/BrokenInit;", "<clinit>", "()V", [
        ("new-instance", 0, "Ljava/lang/RuntimeException;"),
        ("throw", 0),
    ], nregs=1, nargs=0, static=True))
    vm._ensure_class_init("Ltest/BrokenInit;")
    assert any(d["kind"] == "clinit_error" and d["site"] == "Ltest/BrokenInit;" for d in vm.deviations.to_list())

    # Methode mit Objekt-Feldzugriff + Subcall fuer Caller-Frame/ForceReturn/RunToCursor
    vm.register(MethodDef("Ltest/Calc;", "helper", "(I)I", [
        ("add-int/lit8", 0, 0, 10),
        ("return", 0),
    ], nregs=2, nargs=1, static=True))
    vm.register(MethodDef("Ltest/Calc;", "main", "(Ltest/Box;)I", [
        ("iget", 0, 2, "Ltest/Box;", "val", "I"),
        ("add-int/lit8", 1, 0, 1),
        ("iput", 1, 2, "Ltest/Box;", "val", "I"),
        ("invoke-static", (1,), "Ltest/Calc;", "helper", "(I)I"),
        ("move-result", 0),
        ("return", 0),
    ], nregs=3, nargs=1, static=True))

    box = JObject("Ltest/Box;", {"val": 41})
    dbg = JavaDebugger(vm)
    vm._dbg = dbg

    # Logpoint auf pc=1 (ohne Halt) + Feld-Watchpoint auf Ltest/Box;->val (Write)
    dbg.add_breakpoint("Ltest/Calc;", "main", "(Ltest/Box;)I", pc=1, log_msg="val={v0}")
    dbg.add_field_watchpoint("Ltest/Box;", "val", access="w")

    st = dbg.start("Ltest/Calc;", "main", "(Ltest/Box;)I", args=(box,), stop_at_entry=False)
    assert st["mode"] == "paused"
    assert st["reason"] == "field_watchpoint"
    assert any(m["kind"] == "logpoint" and "val=41" in m["label"] for m in dbg.markers)

    # Breakpoint in helper() setzen und bis dort laufen -> Caller-Frame #1 pruefen + Force-Return(99)
    dbg.clear_field_watchpoints()
    dbg.add_breakpoint("Ltest/Calc;", "helper", "(I)I", pc=0)
    st = dbg.cont()
    assert st["mode"] == "paused"
    assert st["name"] == "helper"
    assert dbg.eval_in_frame("v1.val", frame_idx=1) == 42 or dbg.eval_in_frame("v2.val", frame_idx=1) == 42
    assert len(dbg.objects(frame_idx=1)) >= 3

    st = dbg.force_return(99, pause_caller=True)
    # Nach Force-Return pausiert der Caller auf move-result / return; Ergebnis im Caller = 99
    assert st["mode"] in ("paused", "done")
    if st["mode"] == "paused":
        st_end = dbg.cont()
        assert st_end["result"] == 99
    else:
        assert st["result"] == 99


@pytest.mark.parametrize("backend", ["arm64mini", "unicorn"])
def test_cross_layer_native_bp_pause_and_snapshot_parity(tmp_path, backend):
    svc = NativeEmuService(publish=False)
    eng = svc.new_engine(backend=backend)
    ffi = NativeFfiService(publish=False)
    jni = NativeJniEnvService(publish=False)
    jni.install(eng, ffi)
    sess = DebugSession(eng, jni)

    # Kleine ARM64-Funktion @0x400000: mov x0, #7; add x0, x0, #5; ret
    code = (
        bytes.fromhex("e00080d2")  # mov x0, #7
        + bytes.fromhex("00140091")  # add x0, x0, #5
        + bytes.fromhex("c0035fd6")  # ret
    )
    eng.load_blob(0x400000, code)
    eng.mem.map(0x500000, 0x1000)
    eng.mem.write(0x500000, b"SNAP_TEST")

    # 1) Native Breakpoint auf 0x400004 (nach mov x0, #7) ueber bridge.call_native verdrahtet
    sess.add_native_bp(0x400004, name="mid_fn")
    res = sess.vm.bridge.call_native(0x400000, args=(), ret="int")
    ns = sess.native_state()
    assert ns["available"] is True
    assert ns["backend"] == backend
    assert int(ns["x0"], 16) == 7
    assert "x29" in ns["regs"] and "pc" in ns["regs"] and "cpsr" in ns["regs"]
    assert isinstance(ns["disasm"], list) and len(ns["disasm"]) >= 1
    uc_stack = sess.unified_callstack()
    assert any(f.get("layer") == "arm64" for f in uc_stack)

    # 2) Snapshot save + mutate + load (funktioniert jetzt fuer BOTH arm64mini UND unicorn)
    snap_path = tmp_path / f"snap_{backend}.xz"
    svc.save_snapshot(eng, str(snap_path))
    eng.mem.write(0x500000, b"MUTATED!!")
    eng.cpu.x[0] = 0xDEAD
    svc.load_snapshot(eng, str(snap_path))
    assert eng.mem.read(0x500000, 9) == b"SNAP_TEST"
    assert int(eng.cpu.x[0]) == 7

    # 3) pause() Methode existiert & stoppt Engine sauber
    sess.pause()
    assert eng.cpu.stopped is True


def test_controller_typed_set_reg_os_reader_and_mcp_heap_bp(tmp_path):
    assert DebuggerController._parse_typed_dbg_value('"abc"').text == "abc"
    assert DebuggerController._parse_typed_dbg_value("0x10") == 16
    assert DebuggerController._parse_typed_dbg_value("null") is None
    assert DebuggerController._parse_typed_dbg_value("true") == 1
    assert hasattr(DebuggerController, "read_file")
    assert hasattr(DebuggerController, "read_bytes")
    assert hasattr(DebuggerController, "patch_bytes")

    # MCP native_glass_inspect("heap") + native_glass_control("set_bp", ...) + set_reg
    vm = DalvikVM()
    vm.register(MethodDef("Ltest/Mcp;", "go", "(I)I", [
        ("add-int/lit8", 0, 0, 2),
        ("return", 0),
    ], nregs=2, nargs=1, static=True))
    dbg = JavaDebugger(vm)
    vm._dbg = dbg
    dbg.start("Ltest/Mcp;", "go", "(I)I", args=(5,), stop_at_entry=True)

    saved = dict(mcp_tools._LAST_GLASS)
    try:
        mcp_tools._LAST_GLASS.clear()
        mcp_tools._LAST_GLASS.update({"vm": vm, "jdb": dbg, "stubs": None, "runner": None})
        ctx = SimpleNamespace(cfg=SimpleNamespace(config={"BASE_DIR": str(tmp_path)}))

        bp_res = mcp_tools.native_glass_control(
            ctx,
            "set_bp",
            json.dumps({"cls": "Ltest/Mcp;", "name": "go", "sig": "(I)I", "pc": 1, "cond": "v0 == 7", "log_msg": "hit7"}),
            target="headless",
        )
        assert bp_res["headless"]["log_msg"] == "hit7"

        sr = mcp_tools.native_glass_control(ctx, "set_reg", json.dumps({"reg": 0, "value": 40}), target="headless")
        assert sr["headless"]["ok"] is True

        hp = mcp_tools.native_glass_inspect(ctx, section="heap")
        assert hp["ok"] is True
        assert isinstance(hp["objects"], list) and len(hp["objects"]) >= 1
    finally:
        dbg.stop(wait_timeout=0.5)
        mcp_tools._LAST_GLASS.clear()
        mcp_tools._LAST_GLASS.update(saved)
