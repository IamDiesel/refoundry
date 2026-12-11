# -*- coding: utf-8 -*-
"""Schritt-0-Pflichttest (§2.7 Plan_Revision3): Isolierte Positiv-Kontrolle aller 12 Messgrößen + Redaction."""
import pathlib

from core.java.dalvik import DalvikVM, MethodDef, VmBudgetExceeded
from core.java.deviation_journal import DeviationJournal, DebugStop
from core.java.dex_loader import AndroidStubs
from core.java.lifecycle import _StubRuntime
from core.java.net_recorder import NetLog, NetRequest, NetResponse
from core.java.objects import JObject, JString
from core.java.view_tree import ViewTree, ViewNode
from core.native.engine_arm64 import Arm64Engine
from core.native.linker import get_linker
from core.native.loader import ElfImage
from core.util.redactor import redact_obj, sanitize_text_line
from services.native_emu_service import NativeEmuService
from services.native_ffi_service import NativeFfiService
from services.native_jni_env_service import NativeJniEnvService
from core.java.runtime import VmBackedJavaRuntime
from core.java.native_link import NativeMethodTable
from core.java.bridge import JavaToNativeBridge
from core.java.fusion_autoload import harvest_registered_natives, harvest_static_jni
from tools.measure_suite import collect_runner_metrics


def _make_fake_app_elf() -> ElfImage:
    # Minimales AArch64-ELF mit 1 dynsym Java_com_demo_Foo_bar (st_value=0x1000) und RET-Code
    img = ElfImage()
    img.data = b"\x7fELF" + b"\x02\x01\x01\x00" + b"\x00" * 56
    seg = type("Seg", (), {"vaddr": 0x1000, "offset": 0, "memsz": 0x1000, "filesz": 0x100, "flags": 5, "perm_str": lambda self: "r-x"})()
    img.segments = [seg]
    sym = type("Sym", (), {"value": 0x1000, "shndx": 1})()
    img.dynsyms = {"Java_com_demo_Foo_bar": sym}
    return img


def test_all_12_measurement_counters_react_accurately(tmp_path: pathlib.Path):
    # 1. Dalvik-Schritte + 2. stop_reason/stop_site + 6. deviations + 7/8. hooks
    vm = DalvikVM()
    vm.steps = 0
    vm.deviations = DeviationJournal()
    assert vm.deviations.counts_by_kind() == {}

    md = MethodDef("Lcom/demo/Main;", "run", "()V", [("const", 0, 1), ("return-void",)], 1, 0, static=True)
    vm.register(md)
    vm.invoke("Lcom/demo/Main;", "run", "()V", [])
    assert vm.steps == 2

    # 2. stop_reason / stop_site (Budget vs DebugStop vs lifecycle_done)
    m_idle = collect_runner_metrics(app_id="t", vm=vm)
    assert m_idle["dalvik_steps"] == 2
    assert m_idle["stop_reason"] == "lifecycle_done"
    assert m_idle["stop_site"] == "idle"

    vm.deviations.record("invalid_native_load", "Lcom/demo/Main;->run()V@1", "bad", step=2)
    stop_exc = DebugStop("watchpoint:invalid_native_load")
    stop_exc.reason = "watchpoint:invalid_native_load"
    stop_exc.site = "Lcom/demo/Main;->run()V@1"
    m_wp = collect_runner_metrics(app_id="t", vm=vm, stop_exc=stop_exc)
    assert m_wp["stop_reason"] == "watchpoint:invalid_native_load"
    assert m_wp["stop_site"] == "Lcom/demo/Main;->run()V@1"
    assert m_wp["deviations_by_kind"] == {"invalid_native_load": {"unique": 1, "total": 1}}

    # 7 & 8: hook_hits_by_pkg & allowed_hook_packages
    vm.hook_hits_by_pkg["Lokhttp3/"] = 3
    vm.hook_gate_enabled = True
    vm.allowed_hook_packages = {"Lokhttp3/"}
    m_hk = collect_runner_metrics(app_id="t", vm=vm)
    assert m_hk["hook_hits_by_pkg"] == {"Lokhttp3/": 3}
    assert m_hk["allowed_hook_packages"] == ["Lokhttp3/"]

    # 3, 4, 5, 11: Native Linker (System vs App .so), Bound Natives, JNI Transitions, ARM64 Insns
    svc = NativeEmuService(publish=False)
    eng = Arm64Engine()
    ffi = NativeFfiService(publish=False)
    jni = NativeJniEnvService(publish=False)
    jni.install(eng, ffi)
    rt = VmBackedJavaRuntime(vm, jni)
    jni.java_runtime = rt
    table = NativeMethodTable()
    bridge = JavaToNativeBridge(eng, jni)
    vm.bridge = bridge
    vm.native_table = table

    # System-SONAME (soll nicht als App-Lib zählen) + App-SONAME (soll zählen)
    lnk = get_linker(eng)
    sys_img = _make_fake_app_elf()
    sys_img.data = b"\x7fELF" + b"\x01" * 60
    lnk.load_module(svc, eng, sys_img, name="libc.so", apply_relocs=False, ffi=ffi)
    app_img = _make_fake_app_elf()
    mod = lnk.load_module(svc, eng, app_img, name="libdemo_app.so", apply_relocs=False, ffi=ffi)
    harvest_static_jni(app_img, table, load_bias=mod.load_bias)
    jni.st.natives.append({"class": "Lcom/demo/Foo;", "name": "reg", "sig": "()I", "fnptr": 0x70001000})
    harvest_registered_natives(jni, table)

    # 1 native RET-Instruktion (0xD65F03C0) + 1 MOV X0, #42 (0xD2800540) auf arm64mini ausführen
    code_addr = mod.base
    eng.mem.write(code_addr, (0xD2800540).to_bytes(4, "little") + (0xD65F03C0).to_bytes(4, "little"))
    eng.cpu.insn_count = 0
    bridge.call_native(code_addr, "Lcom/demo/Foo;", [], ret="int")
    assert bridge.calls_java_to_native == 1
    rt.call_from_native("Lcom/demo/Main;", "run", "()V", [], True)
    assert rt.calls_native_to_java == 1
    assert eng.cpu.insn_count == 2

    # 9: ViewTree (none -> executed -> reconstructed)
    tree = ViewTree(380, 800)
    m_none = collect_runner_metrics(app_id="t", vm=vm, tree=tree)
    assert m_none["render_source"] == "none" and m_none["viewtree_nodes"] == 0

    root = ViewNode("LinearLayout")
    root.bounds = (0, 0, 380, 800)
    root.children.append(ViewNode("TextView", text="Echt"))
    tree.set_root(root)
    m_exec = collect_runner_metrics(app_id="t", vm=vm, tree=tree)
    assert m_exec["render_source"] == "executed" and m_exec["viewtree_nodes"] == 2

    tree2 = ViewTree(380, 800)
    rnode = ViewNode("TextView", text="Rekonstruiert")
    tree2.set_root(rnode)
    tree2.render_source = "reconstructed"
    m_rec = collect_runner_metrics(app_id="t", vm=vm, tree=tree2)
    assert m_rec["render_source"] == "reconstructed" and m_rec["viewtree_nodes"] > 0

    # 10: net_requests_by_origin
    nlog = NetLog()
    nlog.record(NetRequest("GET", "https://api.example/a", origin="java_httpurlconnection"), NetResponse(200))
    nlog.record(NetRequest("POST", "https://api.example/b", origin="framework_producer"), NetResponse(200))
    nlog.record(NetRequest("GET", "https://api.example/c", origin="java_hook_okhttp"), NetResponse(200))

    # 12: wall_time_s & Gesamtauswertung
    m_full = collect_runner_metrics(
        app_id="demo.app",
        vm=vm,
        tree=tree,
        net_log=nlog,
        fusion={"eng": eng, "jni": jni, "table": table},
        run_wall_s=0.125,
        native_wall_s=0.000001,
        max_steps=500_000,
    )
    assert m_full["loaded_libs"] == ["libdemo_app.so"]
    assert m_full["loaded_libs_count"] == 1
    assert m_full["bound_natives_register"] == 1
    assert m_full["bound_natives_static"] == 1
    assert m_full["jni_java_to_native"] == 1
    assert m_full["jni_native_to_java"] == 1
    assert m_full["net_requests_by_origin"] == {
        "framework_producer": 1,
        "java_hook_okhttp": 1,
        "java_httpurlconnection": 1,
    }
    assert m_full["arm64_instructions"] == 2
    assert m_full["arm64_mips"] > 0.0
    assert m_full["wall_time_s"] == 0.125


def test_redactor_and_body_free_disk_persistence():
    req = NetRequest("POST", "https://api.example/login", headers={"Authorization": "Bearer secret_tok_12345"}, body=b'{"password":"pw"}')
    d = req.to_dict()  # Default: include_body=False
    assert "body" not in d and "body_preview" not in d
    assert d["body_len"] == len(b'{"password":"pw"}')

    red = redact_obj({
        "Authorization": "Bearer abcdefghijk12345",
        "access_token": "tok_xyz_999",
        "url": "https://api.example/v1?api_key=secret_key_777&page=1",
        "safe_field": "ok",
    })
    assert "abcdefghijk12345" not in str(red)
    assert "tok_xyz_999" not in str(red)
    assert "secret_key_777" not in str(red)
    assert red["safe_field"] == "ok"

    line = sanitize_text_line("GET https://a.b/x?access_token=my_secret_123 Authorization: Basic QWxhZGRpbjpvcGVu")
    assert "my_secret_123" not in line
    assert "QWxhZGRpbjpvcGVu" not in line
