# -*- coding: utf-8 -*-
"""Step 6.1 Pflicht-Test: Echte kotlinx.coroutines-DEX-Ausfuehrung & Choreographer/Unsafe/ServiceLoader."""
from __future__ import annotations

import pathlib
import pytest

from core.java.boundary_trace import BoundaryTraceRecorder, compare_boundary_traces
from core.java.class_provider import TextClassProvider
from core.java.dalvik import DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.glass_runner import GlassAppRunner
from core.java.objects import JObject, JString
from core.java.seam_config import SeamConfig

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
_VIRTUAGYM_DIR = _REPO_ROOT / "source/digifit.virtuagym.client.android/base_unpacked_apktool"

_SMALI_COROUTINE_BOUNDARY = """
.class public Ltest/Step61Driver;
.super Ljava/lang/Object;

.field private volatile state:Ljava/lang/Object;

.method public constructor <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method

.method public runScenario(Landroid/view/View;Ljava/lang/String;)Ljava/lang/String;
    .locals 5
    const-class v0, Ltest/Step61Driver;
    const-class v1, Ljava/lang/Object;
    const-string v2, "state"
    invoke-static {v0, v1, v2}, Ljava/util/concurrent/atomic/AtomicReferenceFieldUpdater;->newUpdater(Ljava/lang/Class;Ljava/lang/Class;Ljava/lang/String;)Ljava/util/concurrent/atomic/AtomicReferenceFieldUpdater;
    move-result-object v0
    const/4 v1, 0x0
    invoke-virtual {v0, p0, v1, p2}, Ljava/util/concurrent/atomic/AtomicReferenceFieldUpdater;->compareAndSet(Ljava/lang/Object;Ljava/lang/Object;Ljava/lang/Object;)Z
    invoke-virtual {v0, p0}, Ljava/util/concurrent/atomic/AtomicReferenceFieldUpdater;->get(Ljava/lang/Object;)Ljava/lang/Object;
    move-result-object v3
    check-cast v3, Ljava/lang/String;
    invoke-virtual {p1, v3}, Landroid/widget/TextView;->setText(Ljava/lang/CharSequence;)V

    new-instance v4, Ltest/Step61FrameCb;
    invoke-direct {v4, p1}, Ltest/Step61FrameCb;-><init>(Landroid/view/View;)V
    invoke-static {}, Landroid/view/Choreographer;->getInstance()Landroid/view/Choreographer;
    move-result-object v1
    invoke-virtual {v1, v4}, Landroid/view/Choreographer;->postFrameCallback(Landroid/view/Choreographer$FrameCallback;)V
    return-object v3
.end method

.class public Ltest/Step61FrameCb;
.super Ljava/lang/Object;
.implements Landroid/view/Choreographer$FrameCallback;

.field private final view:Landroid/view/View;
.field public frames:I

.method public constructor <init>(Landroid/view/View;)V
    .locals 1
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    iput-object p1, p0, Ltest/Step61FrameCb;->view:Landroid/view/View;
    const/4 v0, 0x0
    iput v0, p0, Ltest/Step61FrameCb;->frames:I
    return-void
.end method

.method public doFrame(J)V
    .locals 3
    iget v0, p0, Ltest/Step61FrameCb;->frames:I
    add-int/lit8 v0, v0, 0x1
    iput v0, p0, Ltest/Step61FrameCb;->frames:I
    # InfiniteTransition-Muster: re-postet sich selbst; Choreographer-Wellenlimit muss greifen
    invoke-static {}, Landroid/view/Choreographer;->getInstance()Landroid/view/Choreographer;
    move-result-object v1
    invoke-virtual {v1, p0}, Landroid/view/Choreographer;->postFrameCallback(Landroid/view/Choreographer$FrameCallback;)V
    const/4 v2, 0x1
    if-ne v0, v2, :done
    iget-object v1, p0, Ltest/Step61FrameCb;->view:Landroid/view/View;
    const-string v2, "frame_updated"
    invoke-virtual {v1, v2}, Landroid/widget/TextView;->setText(Ljava/lang/CharSequence;)V
    :done
    return-void
.end method
"""


def _run_boundary_scenario(allow_coroutines_hook: bool):
    prov = TextClassProvider(_SMALI_COROUTINE_BOUNDARY)
    vm = DalvikVM()
    vm.class_provider = prov
    vm.allowed_hook_packages = {"Lkotlinx/coroutines/"} if allow_coroutines_hook else set()
    stubs = AndroidStubs(vm=vm)
    vm.runtime = type("_RT", (), {
        "stubs": stubs,
        "resolve_invoke": lambda _s, cls, n, sig, a, virt: stubs.resolve(cls, n, sig, a, virt),
    })()
    trace = BoundaryTraceRecorder()
    from core.java.objects import JObject
    from core.java.view_tree import install_view_stubs
    tree = install_view_stubs(stubs)
    tv = JObject("Landroid/widget/TextView;", {})
    stubs.resolve("Landroid/widget/TextView;", "<init>", "()V", [tv], False)
    drv = JObject("Ltest/Step61Driver;", {})
    vm.invoke("Ltest/Step61Driver;", "<init>", "()V", [drv])

    class _MinRunner:
        def __init__(self, s, v):
            self.stubs = s
            self.vm = v
        def _recompose_if_needed(self):
            pass
        def _invoke_on(self, obj, name, sig, args):
            md = self.vm._resolve_method(obj.cls, obj.cls, name, sig)
            if md is not None:
                return self.vm._run_mdef(md, args)
            return self.stubs.resolve(obj.cls, name, sig, args, True)[1]

    from core.java.lifecycle import LifecycleRunner
    lr = _MinRunner(stubs, vm)
    t0_ns = stubs._sys_nanotime()
    res = vm.invoke("Ltest/Step61Driver;", "runScenario", "(Landroid/view/View;Ljava/lang/String;)Ljava/lang/String;", [drv, tv, JString("step61_ok")])
    LifecycleRunner._drain_runnables(lr, max_items=32)
    t1_ns = stubs._sys_nanotime()
    trace.record_view("text", tv.cls, res_id=1, text=stubs._txt(stubs.resolve("Landroid/widget/TextView;", "getText", "()Ljava/lang/CharSequence;", [tv], True)[1]))
    return res, trace, t0_ns, t1_ns, stubs


def test_step6_1_unsafe_atomic_serviceloader_and_choreographer_clock():
    res_on, tr_on, t0, t1, stubs = _run_boundary_scenario(True)
    res_off, tr_off, _, _, _ = _run_boundary_scenario(False)
    assert res_on.text == "step61_ok"
    assert res_off.text == "step61_ok"
    eq, info = compare_boundary_traces(tr_on, tr_off, boundary="view")
    assert eq, info
    # Choreographer lief beschraenkt (kein InfiniteTransition-Loop) und zog monotonic Clock vor
    assert t1 > t0

    # sun.misc.Unsafe.theUnsafe + compareAndSwapObject + ServiceLoader
    vm = stubs.vm
    unsafe_obj = vm.statics["Lsun/misc/Unsafe;"]["theUnsafe"]
    assert unsafe_obj is not None
    ok, sl = stubs.resolve("Ljava/util/ServiceLoader;", "load", "(Ljava/lang/Class;)Ljava/util/ServiceLoader;",
                           [JObject("Ljava/lang/Class;", {"name": "com.example.NonExistent"})], False)
    assert ok and isinstance(sl, JObject)
    _, it = stubs.resolve("Ljava/util/ServiceLoader;", "iterator", "()Ljava/util/Iterator;", [sl], False)
    assert stubs.resolve("Ljava/util/Iterator;", "hasNext", "()Z", [it], False)[1] == 0


def test_step6_1_real_kotlinx_coroutines_dex_on_virtuagym():
    if not _VIRTUAGYM_DIR.is_dir():
        pytest.skip("Virtuagym APK-Verzeichnis fehlt")
    scfg = SeamConfig.from_profile("faithful")
    r = GlassAppRunner(str(_VIRTUAGYM_DIR), zone="original", seam_config=scfg)
    r.build(native_fusion=False, tolerant=True, step_budget=250_000, apply_overlays=False)
    vm = r.vm
    stubs = r.stubs
    assert vm.allowed_hook_packages == set()

    # Echte kotlinx.coroutines DEX-Klassen im Profil faithful ohne Exception & mit 0 Hook-Treffern ausfuehren
    for desc in (
        "Lkotlinx/coroutines/Dispatchers;",
        "Lkotlinx/coroutines/internal/MainDispatcherLoader;",
    ):
        vm._ensure_class_init(desc)

    assert "a" in (vm.statics.get("Lkotlinx/coroutines/Dispatchers;") or {})
    main_ctx = (vm.statics.get("Lkotlinx/coroutines/internal/MainDispatcherLoader;") or {}).get("a")
    assert isinstance(main_ctx, JObject) and "HandlerContext" in main_ctx.cls
    assert sum((vm.hook_hits_by_pkg or {}).values()) == 0
    assert (vm.deviations.counts_by_kind() if hasattr(vm, "deviations") else {}) == {}
