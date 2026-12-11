# -*- coding: utf-8 -*-
"""Pflichttest Schritt 4h: Echte AOSP-Exceptions ClassNotFoundException und UnsatisfiedLinkError."""
from __future__ import annotations

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core.java.dalvik import DalvikException, DalvikVM
from core.java.debug import JavaDebugger
from core.java.dex_loader import AndroidStubs
from core.java.fusion_loader import NativeFusionLoader
from core.java.lifecycle import _StubRuntime
from core.java.native_link import NativeMethodTable, install_native_link
from core.java.objects import JObject
from services.native_emu_service import NativeEmuService
from services.native_jni_env_service import NativeJniEnvService
from services.native_os_service import NativeOsService


def _make_vm(*, watchpoints=None):
    vm = DalvikVM()
    vm.lenient = False
    stubs = AndroidStubs(vm=vm)
    vm.runtime = _StubRuntime(stubs)
    dbg = JavaDebugger(vm, max_steps=10000)
    vm.deviations.watchpoint_kinds = set(watchpoints or ())
    return vm, stubs, dbg


def test_class_forname_throws_cnfe_on_missing_and_resolves_present():
    vm, _stubs, _dbg = _make_vm()
    vm.register_method(
        "Lcom/app/PresentCls;",
        "ping",
        "()I",
        insns=[("const", 0, 77), ("return", 0)],
        nregs=1,
        nargs=0,
        static=True,
    )
    vm.register_method(
        "Lcom/app/Caller;",
        "checkMissing",
        "()I",
        insns=[
            ("const-string", 0, "com.missing.Fake"),
            ("invoke-static", (0,), "Ljava/lang/Class;", "forName", "(Ljava/lang/String;)Ljava/lang/Class;"),
            ("const", 1, 0),
            ("return", 1),
            ("move-exception", 2),
            ("instance-of", 3, 2, "Ljava/lang/ClassNotFoundException;"),
            ("return", 3),
        ],
        nregs=4,
        nargs=0,
        static=True,
        handlers=[(1, 2, "Ljava/lang/ClassNotFoundException;", 4)],
    )
    assert vm.invoke("Lcom/app/Caller;", "checkMissing", "()I") == 1

    vm.register_method(
        "Lcom/app/Caller;",
        "checkPresent",
        "()Ljava/lang/Class;",
        insns=[
            ("const-string", 0, "com.app.PresentCls"),
            ("invoke-static", (0,), "Ljava/lang/Class;", "forName", "(Ljava/lang/String;)Ljava/lang/Class;"),
            ("move-result-object", 1),
            ("return-object", 1),
        ],
        nregs=2,
        nargs=0,
        static=True,
    )
    cls_obj = vm.invoke("Lcom/app/Caller;", "checkPresent", "()Ljava/lang/Class;")
    assert isinstance(cls_obj, JObject)
    assert cls_obj.fields.get("name") == "com.app.PresentCls"


def test_unbound_native_pauses_at_watchpoint_then_throws_unsatisfied_link_error():
    vm, _stubs, dbg = _make_vm(watchpoints={"unbound_native"})
    vm.register_method(
        "Lcom/app/MissingNat;",
        "secret",
        "()I",
        insns=[],
        nregs=1,
        nargs=0,
        static=True,
        is_native=True,
    )
    vm.register_method(
        "Lcom/app/NatCaller;",
        "callIt",
        "()I",
        insns=[
            ("invoke-static", (), "Lcom/app/MissingNat;", "secret", "()I"),
            ("const", 0, 0),
            ("return", 0),
            ("move-exception", 1),
            ("instance-of", 2, 1, "Ljava/lang/UnsatisfiedLinkError;"),
            ("return", 2),
        ],
        nregs=3,
        nargs=0,
        static=True,
        handlers=[(0, 1, "Ljava/lang/UnsatisfiedLinkError;", 3)],
    )

    st1 = dbg.start_app(lambda: vm.invoke("Lcom/app/NatCaller;", "callIt", "()I"), wait_timeout=2.0)
    assert st1["mode"] == "paused"
    assert st1["reason"] == "watchpoint:unbound_native"
    assert st1["pc"] == 0

    st2 = dbg.cont(wait_timeout=2.0)
    assert st2["mode"] == "done"
    assert st2["result"] == 1


def test_system_loadlibrary_nonexistent_throws_unsatisfied_link_error(tmp_path):
    vm, stubs, _dbg = _make_vm()
    svc = NativeEmuService(publish=False)
    eng = svc.new_engine()
    os_svc = NativeOsService(publish=False)
    os_svc.attach_env(eng)
    os_svc.install(eng)
    jni = NativeJniEnvService(publish=False)
    tbl = NativeMethodTable()
    loader = NativeFusionLoader(
        svc=svc,
        eng=eng,
        jni=jni,
        table=tbl,
        stubs=stubs,
        app_root=str(tmp_path),
        pkg="com.test.ule",
        base_dir=str(tmp_path),
    )
    install_native_link(
        vm,
        eng,
        jni,
        table=tbl,
        on_load_library=loader.load_library,
        on_load_path=loader.load_path,
    )

    vm.register_method(
        "Lcom/app/LibLoader;",
        "tryLoad",
        "()I",
        insns=[
            ("const-string", 0, "nonexistent_lib_4h"),
            ("invoke-static", (0,), "Ljava/lang/System;", "loadLibrary", "(Ljava/lang/String;)V"),
            ("const", 1, 0),
            ("return", 1),
            ("move-exception", 2),
            ("instance-of", 3, 2, "Ljava/lang/UnsatisfiedLinkError;"),
            ("return", 3),
        ],
        nregs=4,
        nargs=0,
        static=True,
        handlers=[(1, 2, "Ljava/lang/UnsatisfiedLinkError;", 4)],
    )
    assert vm.invoke("Lcom/app/LibLoader;", "tryLoad", "()I") == 1
    assert "invalid_native_load" in vm.deviations.counts_by_kind()
