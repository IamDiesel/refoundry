# -*- coding: utf-8 -*-
"""Tests fuer Block 2: Dalvik Bitwise Unboxing, invoke-polymorphic/custom, MethodHandles, ContentProvider-Routing, WorkManager & Choreographer."""
from __future__ import annotations

from core.java import smali as _sm
from core.java.dalvik import DalvikVM, MethodDef
from core.java.dex_loader import AndroidStubs
from core.java.lifecycle import _StubRuntime
from core.java.objects import JArray, JObject, JString
from core.java.sdk_breadth_g15 import _intern_class
from core.java.view_tree import ViewNode, install_view_stubs


def _make_vm():
    stubs = AndroidStubs()
    tree = install_view_stubs(stubs)
    vm = DalvikVM(runtime=_StubRuntime(stubs))
    stubs.vm = vm
    vm._stubs_ref = stubs
    # Hook-Install sicherstellen, nachdem vm auf stubs gesetzt wurde
    vm._g15_proxy_hook_attached = False
    from core.java.sdk_breadth_g15 import install_g15_stubs
    stubs._g15_installed = False
    install_g15_stubs(stubs)
    vm.hook_gate_enabled = True
    return stubs, tree, vm


def _call_stub(vm: DalvikVM, cls: str, name: str, sig: str, args=(), static: bool = False):
    wants = vm._build_wants(cls, cls)
    ok, val = vm._resolve_runtime_invoke(wants, cls, cls, name, sig, list(args), static)
    assert ok, f"Stub resolution failed for {cls}->{name}{sig}"
    return val


def test_dalvik_bitwise_boxed_jobject_and_invoke_polymorphic_custom():
    stubs, _, vm = _make_vm()

    # 1. Boxed Integer/Long bitwise Ops (&, |, ^, <<, >>) ohne TypeError
    md_bit = MethodDef(
        "Lcom/example/BitTest;",
        "mask",
        "(Ljava/lang/Object;Ljava/lang/Object;)I",
        [
            ("and-int", 0, 2, 3),
            ("or-int/lit8", 0, 0, 0x20),
            ("shl-int/lit8", 0, 0, 1),
            ("return", 0),
        ],
        4,
        2,
        static=True,
    )
    vm.registry[(md_bit.cls, md_bit.name, md_bit.sig)] = md_bit
    boxed_a = JObject("Ljava/lang/Integer;", {"value": 0x0F})
    boxed_b = JObject("Ljava/lang/Integer;", {"value": 0x03})
    assert vm.invoke(md_bit.cls, "mask", md_bit.sig, [boxed_a, boxed_b]) == ((0x0F & 0x03) | 0x20) << 1

    # 2. MethodHandles.lookup().findVirtual + invoke-polymorphic + bindTo
    smali_calc = """
.class public Lcom/example/Calc;
.super Ljava/lang/Object;

.method public addOne(I)I
    .locals 1
    add-int/lit8 v0, p1, 0x1
    return v0
.end method
"""
    ccls, cmds = _sm.parse_class(smali_calc)
    for md in cmds:
        vm.registry[(md.cls, md.name, md.sig)] = md

    mh_lookup = _call_stub(vm, "Ljava/lang/invoke/MethodHandles;", "lookup", "()Ljava/lang/invoke/MethodHandles$Lookup;", [], static=True)
    int_cls = _intern_class(stubs, "I")
    calc_cls = _intern_class(stubs, ccls)
    mt = _call_stub(vm, "Ljava/lang/invoke/MethodType;", "methodType", "(Ljava/lang/Class;Ljava/lang/Class;)Ljava/lang/invoke/MethodType;", [int_cls, int_cls], static=True)
    mh = _call_stub(
        vm,
        "Ljava/lang/invoke/MethodHandles$Lookup;", "findVirtual",
        "(Ljava/lang/Class;Ljava/lang/String;Ljava/lang/invoke/MethodType;)Ljava/lang/invoke/MethodHandle;",
        [mh_lookup, calc_cls, JString("addOne"), mt],
    )
    calc_inst = JObject(ccls, {})

    md_poly = MethodDef(
        "Lcom/example/PolyCaller;", "call", "(Ljava/lang/invoke/MethodHandle;Lcom/example/Calc;I)I",
        [
            ("invoke-polymorphic", (2, 3, 4), "Ljava/lang/invoke/MethodHandle;", "invoke", "(Lcom/example/Calc;I)I"),
            ("move-result", 0),
            ("return", 0),
        ],
        5, 3, static=True,
    )
    vm.registry[(md_poly.cls, md_poly.name, md_poly.sig)] = md_poly
    assert vm.invoke(md_poly.cls, "call", md_poly.sig, [mh, calc_inst, 41]) == 42

    # 3. invoke-custom liefert getypte Lambda-Proxy-Instanz
    md_cust = MethodDef(
        "Lcom/example/CustCaller;", "make", "()Ljava/lang/Runnable;",
        [
            ("invoke-custom", (), "Ljava/lang/invoke/LambdaMetafactory;", "run", "()Ljava/lang/Runnable;"),
            ("move-result-object", 0),
            ("return-object", 0),
        ],
        1, 0, static=True,
    )
    vm.registry[(md_cust.cls, md_cust.name, md_cust.sig)] = md_cust
    lam = vm.invoke(md_cust.cls, "make", md_cust.sig, [])
    assert isinstance(lam, JObject) and lam.cls == "Ljava/lang/Runnable;"


def test_reflection_proxy_content_provider_workmanager_and_choreographer():
    stubs, tree, vm = _make_vm()

    # 1. Proxy.newProxyInstance -> InvocationHandler.invoke
    smali_ih = """
.class public Lcom/example/MyIH;
.super Ljava/lang/Object;

.method public invoke(Ljava/lang/Object;Ljava/lang/reflect/Method;[Ljava/lang/Object;)Ljava/lang/Object;
    .locals 1
    const-string v0, "proxy-ok"
    return-object v0
.end method
"""
    icls, imds = _sm.parse_class(smali_ih)
    vm._super_cache[icls] = "Ljava/lang/Object;"
    for md in imds:
        vm.registry[(md.cls, md.name, md.sig)] = md
    ih_obj = JObject(icls, {})
    px = _call_stub(vm, "Ljava/lang/reflect/Proxy;", "newProxyInstance",
                    "(Ljava/lang/ClassLoader;[Ljava/lang/Class;Ljava/lang/reflect/InvocationHandler;)Ljava/lang/Object;",
                    [None, JArray("[Ljava/lang/Class;", [_intern_class(stubs, "Lcom/example/Greeter;")]), ih_obj], static=True)
    px_res = vm.invoke_virtual(px, "greet", "()Ljava/lang/String;", [px])
    assert isinstance(px_res, JString) and px_res.text == "proxy-ok"

    # 2. ContentProvider attachInfo -> onCreate + resolveContentProvider + ContentResolver.query
    smali_cp = """
.class public Lcom/example/DemoProvider;
.super Landroid/content/ContentProvider;
.field public created:I

.method public onCreate()Z
    .locals 1
    const/4 v0, 0x1
    iput v0, p0, Lcom/example/DemoProvider;->created:I
    return v0
.end method

.method public query(Landroid/net/Uri;[Ljava/lang/String;Ljava/lang/String;[Ljava/lang/String;Ljava/lang/String;)Landroid/database/Cursor;
    .locals 1
    const/4 v0, 0x2
    iput v0, p0, Lcom/example/DemoProvider;->created:I
    const/4 v0, 0x0
    return-object v0
.end method
"""
    cp_cls, cp_mds = _sm.parse_class(smali_cp)
    vm._super_cache[cp_cls] = "Landroid/content/ContentProvider;"
    for md in cp_mds:
        vm.registry[(md.cls, md.name, md.sig)] = md
    cp_obj = JObject(cp_cls, {})
    pinfo = JObject("Landroid/content/pm/ProviderInfo;", {"authority": JString("com.example.demo.provider")})
    stubs.resolve("Landroid/content/ContentProvider;", "attachInfo", "(Landroid/content/Context;Landroid/content/pm/ProviderInfo;)V", [cp_obj, JObject("Landroid/app/Application;", {}), pinfo], True)
    assert cp_obj.fields.get("created") == 1

    pm = JObject("Landroid/content/pm/PackageManager;", {})
    got_pi = _call_stub(vm, "Landroid/content/pm/PackageManager;", "resolveContentProvider", "(Ljava/lang/String;I)Landroid/content/pm/ProviderInfo;", [pm, JString("com.example.demo.provider"), 0])
    assert got_pi is pinfo

    cr = JObject("Landroid/content/ContentResolver;", {})
    uri = JObject("Landroid/net/Uri;", {"$uri": "content://com.example.demo.provider/items"})
    _call_stub(vm, "Landroid/content/ContentResolver;", "query", "(Landroid/net/Uri;[Ljava/lang/String;Ljava/lang/String;[Ljava/lang/String;Ljava/lang/String;)Landroid/database/Cursor;", [cr, uri, None, None, None, None])
    assert cp_obj.fields.get("created") == 2

    # 3. WorkManager.enqueue -> Worker.doWork()
    smali_wrk = """
.class public Lcom/example/SyncWorker;
.super Landroidx/work/Worker;
.field public static ran:I

.method public constructor <init>(Landroid/content/Context;Landroidx/work/WorkerParameters;)V
    .locals 0
    return-void
.end method

.method public doWork()Landroidx/work/ListenableWorker$Result;
    .locals 1
    const/16 v0, 0x2a
    sput v0, Lcom/example/SyncWorker;->ran:I
    invoke-static {}, Landroidx/work/ListenableWorker$Result;->success()Landroidx/work/ListenableWorker$Result;
    move-result-object v0
    return-object v0
.end method
"""
    wcls, wmds = _sm.parse_class(smali_wrk)
    vm._super_cache[wcls] = "Landroidx/work/Worker;"
    for md in wmds:
        vm.registry[(md.cls, md.name, md.sig)] = md
    wm = _call_stub(vm, "Landroidx/work/WorkManager;", "getInstance", "(Landroid/content/Context;)Landroidx/work/WorkManager;", [None], static=True)
    wb = _call_stub(vm, "Landroidx/work/OneTimeWorkRequest$Builder;", "<init>", "(Ljava/lang/Class;)V", [JObject("Landroidx/work/OneTimeWorkRequest$Builder;", {}), _intern_class(stubs, wcls)])
    wreq = _call_stub(vm, "Landroidx/work/OneTimeWorkRequest$Builder;", "build", "()Landroidx/work/OneTimeWorkRequest;", [wb])
    _call_stub(vm, "Landroidx/work/WorkManager;", "enqueue", "(Landroidx/work/WorkRequest;)Landroidx/work/Operation;", [wm, wreq])
    assert vm.statics.get(wcls, {}).get("ran") == 42

    # 4. PendingIntent.getBroadcast().send() -> BroadcastReceiver.onReceive
    smali_br = """
.class public Lcom/example/MyRec;
.super Landroid/content/BroadcastReceiver;
.field public got:I

.method public onReceive(Landroid/content/Context;Landroid/content/Intent;)V
    .locals 1
    const/16 v0, 0x7
    iput v0, p0, Lcom/example/MyRec;->got:I
    return-void
.end method
"""
    bcls, bmds = _sm.parse_class(smali_br)
    vm._super_cache[bcls] = "Landroid/content/BroadcastReceiver;"
    for md in bmds:
        vm.registry[(md.cls, md.name, md.sig)] = md
    rec_jo = JObject(bcls, {"got": 0})
    flt = JObject("Landroid/content/IntentFilter;", {"_actions": ["com.example.PING"]})
    ctx = JObject("Landroid/app/Activity;", {})
    _call_stub(vm, "Landroid/content/Context;", "registerReceiver", "(Landroid/content/BroadcastReceiver;Landroid/content/IntentFilter;)Landroid/content/Intent;", [ctx, rec_jo, flt])
    it = JObject("Landroid/content/Intent;", {"action": "com.example.PING"})
    pi = _call_stub(vm, "Landroid/app/PendingIntent;", "getBroadcast", "(Landroid/content/Context;ILandroid/content/Intent;I)Landroid/app/PendingIntent;", [ctx, 1, it, 0], static=True)
    _call_stub(vm, "Landroid/app/PendingIntent;", "send", "()V", [pi])
    assert rec_jo.fields.get("got") == 7

    # 5. Choreographer.postFrameCallback + tick_choreographer_frame()
    smali_fc = """
.class public Lcom/example/MyFrameCb;
.super Ljava/lang/Object;
.field public frame_ts:J

.method public doFrame(J)V
    .locals 0
    iput-wide p1, p0, Lcom/example/MyFrameCb;->frame_ts:J
    return-void
.end method
"""
    fcls, fmds = _sm.parse_class(smali_fc)
    vm._super_cache[fcls] = "Ljava/lang/Object;"
    for md in fmds:
        vm.registry[(md.cls, md.name, md.sig)] = md
    fc = JObject(fcls, {"frame_ts": 0})
    ch = _call_stub(vm, "Landroid/view/Choreographer;", "getInstance", "()Landroid/view/Choreographer;", [], static=True)
    _call_stub(vm, "Landroid/view/Choreographer;", "postFrameCallback", "(Landroid/view/Choreographer$FrameCallback;)V", [ch, fc])
    ran = stubs.tick_choreographer_frame(max_frames=1)
    assert ran == 1
    assert fc.fields.get("frame_ts", 0) > 0
