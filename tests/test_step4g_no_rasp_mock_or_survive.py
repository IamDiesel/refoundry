# -*- coding: utf-8 -*-
"""Pflichttest Schritt 4g: RASP-Mock-Policy ('clean') & survive_enable abgeklemmt."""
from __future__ import annotations

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from services import native_jni_env_service as Jm
from services.native_emu_service import NativeEmuService
from services.native_ffi_service import NativeFfiService
from services.native_jni_env_service import NativeJniEnvService
from services.native_trace_service import NativeTraceService

_SENT = 0xDEAD0000


def test_missing_java_runtime_never_returns_clean_rasp_fake(tmp_path):
    # Smali mit RASP-Muster (/system/bin/su + frida), aber ohne java_runtime
    pkg_dir = tmp_path / "smali" / "com" / "sec"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "Probe.smali").write_text(
        """.class public Lcom/sec/Probe;
.super Ljava/lang/Object;
.method public static isRootedOrFrida()Z
    .registers 2
    const-string v0, "/system/bin/su"
    const-string v1, "frida-gadget"
    invoke-static {}, Lcom/sec/Other;->check()Z
    move-result v0
    return v0
.end method
""",
        encoding="utf-8",
    )

    svc = NativeEmuService(publish=False)
    eng = svc.new_engine()
    ffi = NativeFfiService(publish=False)
    jni = NativeJniEnvService(publish=False, app_base=str(tmp_path))
    jni.install(eng, ffi)
    tr = NativeTraceService(publish=False)

    # FindClass("com/sec/Probe")
    eng.cpu.m.wb(0x70000, b"com/sec/Probe\x00")
    eng.cpu.x[1] = 0x70000
    eng.cpu.pc = ffi.stub_of(eng, "JNIEnv::FindClass")
    eng.cpu.lr = _SENT
    tr.step_block(eng)
    clsh = int(eng.cpu.x[0])
    assert clsh != 0

    # GetStaticMethodID -> darf keine 'clean'-RASP-Kategorie mehr erfinden
    eng.cpu.m.wb(0x70100, b"isRootedOrFrida\x00")
    eng.cpu.m.wb(0x70200, b"()Z\x00")
    eng.cpu.x[1] = clsh
    eng.cpu.x[2] = 0x70100
    eng.cpu.x[3] = 0x70200
    eng.cpu.pc = ffi.stub_of(eng, "JNIEnv::GetStaticMethodID")
    eng.cpu.lr = _SENT
    tr.step_block(eng)
    mid = int(eng.cpu.x[0])
    assert mid != 0
    mid_call = jni.get_calls()[-1]
    assert mid_call["category"] is None
    assert mid_call["propsrc"] != "clean"

    # CallStaticBooleanMethod ohne java_runtime -> setzt Pending-Exception statt fake 0/'clean'
    eng.cpu.x[1] = clsh
    eng.cpu.x[2] = mid
    eng.cpu.pc = ffi.stub_of(eng, "JNIEnv::CallStaticBooleanMethod")
    eng.cpu.lr = _SENT
    tr.step_block(eng)
    call_rec = jni.get_calls()[-1]
    assert call_rec.get("propsrc") != "clean"
    assert call_rec.get("category") is None
    assert call_rec.get("unhandled_jni_call") is True

    # ExceptionCheck() == 1
    eng.cpu.pc = ffi.stub_of(eng, "JNIEnv::ExceptionCheck")
    eng.cpu.lr = _SENT
    tr.step_block(eng)
    assert int(eng.cpu.x[0]) == 1


def test_survive_enable_does_not_redirect_fault_to_lr():
    svc = NativeEmuService(publish=False)
    eng = svc.new_engine()
    tr = NativeTraceService(publish=False)
    res_en = tr.survive_enable(eng, min_pc=0x1000, cap=100)
    assert res_en.get("ok") is False or res_en.get("disabled") is True
    assert getattr(eng, "_survive", None) is None

    # Sprung auf tote Adresse 0x0 darf NICHT nach lr=_SENT umbiegen, sondern muss abbrechen!
    eng.cpu.pc = 0x0
    eng.cpu.lr = _SENT
    r = tr.run(eng, breakpoints=[], maxins=50, mode="block")
    assert r.get("ok") is False
    assert not r.get("survived_end")
    assert not r.get("done")
    assert int(r.get("pc", -1)) == 0
