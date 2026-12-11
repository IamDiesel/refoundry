# -*- coding: utf-8 -*-
"""Generische AOSP-/JDK-Umgebungsstubs (zielagnostisch):
- android:tag im LayoutInflater & ViewTree (`getTag()` auf Root & Child via `getChildAt`)
- DatagramSocket / DatagramPacket & `java.net.SocketException -> IOException`-Hierarchie
- AtomicReference.lazySet, AbstractQueuedSynchronizer, Runtime.addShutdownHook, LinkedList Deque-Ops,
  ConcurrentHashMap.keys()/elements(), Comparable.compareTo (ohne Rekursion), DateFormatSymbols
- Uri.getEncoded*, NetworkRequest$Builder, ConnectivityManager.register*Callback, FileObserver,
  ActivityManager.getHistoricalProcessExitReasons, Activity, Window, ContextThemeWrapper, ValueAnimator
"""
from __future__ import annotations

from core.java.class_provider import TextClassProvider
from core.java.dalvik import DalvikException, DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.layout_inflater import parse_layout_xml
from core.java.net_recorder import NetLog, install_net_stubs
from core.java.objects import JArray, JObject, JString
from core.java.view_tree import ViewNode, install_view_stubs


def _build_env(app_root=None):
    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    vm.runtime = type("_RT", (), {
        "stubs": stubs,
        "resolve_invoke": lambda _s, cls, n, sig, a, virt: stubs.resolve(cls, n, sig, a, virt),
    })()
    tree = install_view_stubs(stubs, app_root=app_root)
    net_log = NetLog()
    install_net_stubs(stubs, net_log=net_log, net_mode="offline")
    return vm, stubs, tree, net_log


def test_layout_xml_android_tag_and_get_tag_root_and_child():
    vm, stubs, _tree, _log = _build_env()
    xml = (
        '<RelativeLayout xmlns:android="http://schemas.android.com/apk/res/android" '
        'android:tag="layout/sample_main_0">'
        '<TextView android:id="@+id/title" android:tag="binding_1" android:text="Hallo" />'
        '</RelativeLayout>'
    )
    root_vn = parse_layout_xml(xml)
    assert root_vn is not None
    assert root_vn.props.get("tag") == "layout/sample_main_0"
    assert root_vn.children[0].props.get("tag") == "binding_1"

    ok, wrap_fn = True, stubs.register
    # Wrap root_vn as JObject like LayoutInflater.inflate does and query via getTag & getChildAt(0).getTag
    root_jo = JObject("Landroid/widget/RelativeLayout;", {"$view": root_vn})
    root_vn._jobj = root_jo
    ok1, tag_root = stubs.resolve("Landroid/view/View;", "getTag", "()Ljava/lang/Object;", [root_jo], True)
    assert ok1 and isinstance(tag_root, JString) and tag_root.text == "layout/sample_main_0"

    ok2, child_jo = stubs.resolve("Landroid/view/ViewGroup;", "getChildAt", "(I)Landroid/view/View;", [root_jo, 0], True)
    assert ok2 and isinstance(child_jo, JObject)
    ok3, tag_child = stubs.resolve("Landroid/view/View;", "getTag", "()Ljava/lang/Object;", [child_jo], True)
    assert ok3 and isinstance(tag_child, JString) and tag_child.text == "binding_1"


def test_datagram_socket_packet_and_ioexception_catch():
    smali = """
.class public Ltest/UdpDriver;
.super Ljava/lang/Object;

.method public constructor <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method

.method public probeUdp()Ljava/lang/String;
    .locals 5
    new-instance v0, Ljava/net/DatagramSocket;
    const/4 v1, 0x0
    check-cast v1, Ljava/net/SocketAddress;
    invoke-direct {v0, v1}, Ljava/net/DatagramSocket;-><init>(Ljava/net/SocketAddress;)V
    const/4 v2, 0x1
    invoke-virtual {v0, v2}, Ljava/net/DatagramSocket;->setReuseAddress(Z)V
    invoke-virtual {v0, v2}, Ljava/net/DatagramSocket;->setBroadcast(Z)V
    new-instance v3, Ljava/net/InetSocketAddress;
    const/16 v4, 0x1f90
    invoke-direct {v3, v4}, Ljava/net/InetSocketAddress;-><init>(I)V
    invoke-virtual {v0, v3}, Ljava/net/DatagramSocket;->bind(Ljava/net/SocketAddress;)V
    const/16 v2, 0x10
    new-array v2, v2, [B
    new-instance v3, Ljava/net/DatagramPacket;
    const/16 v4, 0x10
    invoke-direct {v3, v2, v4}, Ljava/net/DatagramPacket;-><init>([BI)V
    invoke-virtual {v3}, Ljava/net/DatagramPacket;->getData()[B
    move-result-object v4
    :try_start
    invoke-virtual {v0, v3}, Ljava/net/DatagramSocket;->receive(Ljava/net/DatagramPacket;)V
    :try_end
    .catch Ljava/io/IOException; {:try_start .. :try_end} :caught
    const-string v1, "no_exception"
    return-object v1
    :caught
    move-exception v1
    invoke-virtual {v0}, Ljava/net/DatagramSocket;->close()V
    if-eqz v4, :null_buf
    const-string v1, "caught_io_with_buf"
    return-object v1
    :null_buf
    const-string v1, "null_buf"
    return-object v1
.end method
"""
    vm, _stubs, _tree, net_log = _build_env()
    vm.class_provider = TextClassProvider(smali)
    drv = JObject("Ltest/UdpDriver;", {})
    vm.invoke("Ltest/UdpDriver;", "<init>", "()V", [drv])
    res = vm.invoke("Ltest/UdpDriver;", "probeUdp", "()Ljava/lang/String;", [drv])
    assert isinstance(res, JString) and res.text == "caught_io_with_buf"
    assert any(e["req"].method == "UDP_RECV" for e in net_log.entries)


def test_generic_jdk_and_android_stubs_present_and_consistent():
    _vm, stubs, _tree, _log = _build_env()

    # AtomicReference.lazySet
    aref = JObject("Ljava/util/concurrent/atomic/AtomicReference;", {})
    stubs.resolve("Ljava/util/concurrent/atomic/AtomicReference;", "<init>", "()V", [aref], False)
    stubs.resolve("Ljava/util/concurrent/atomic/AtomicReference;", "lazySet", "(Ljava/lang/Object;)V", [aref, JString("ok")], True)
    assert stubs.resolve("Ljava/util/concurrent/atomic/AtomicReference;", "get", "()Ljava/lang/Object;", [aref], True)[1].text == "ok"

    # AbstractQueuedSynchronizer
    aqs = JObject("Ljava/util/concurrent/locks/AbstractQueuedSynchronizer;", {})
    stubs.resolve("Ljava/util/concurrent/locks/AbstractQueuedSynchronizer;", "<init>", "()V", [aqs], False)
    stubs.resolve("Ljava/util/concurrent/locks/AbstractQueuedSynchronizer;", "setState", "(I)V", [aqs, 42], True)
    assert stubs.resolve("Ljava/util/concurrent/locks/AbstractQueuedSynchronizer;", "getState", "()I", [aqs], True)[1] == 42
    assert stubs.resolve("Ljava/util/concurrent/locks/AbstractQueuedSynchronizer;", "compareAndSetState", "(II)Z", [aqs, 42, 7], True)[1] == 1
    assert stubs.resolve("Ljava/util/concurrent/locks/AbstractQueuedSynchronizer;", "getState", "()I", [aqs], True)[1] == 7

    # Runtime.addShutdownHook
    rt = stubs.resolve("Ljava/lang/Runtime;", "getRuntime", "()Ljava/lang/Runtime;", [], False)[1]
    th = JObject("Ljava/lang/Thread;", {})
    assert stubs.resolve("Ljava/lang/Runtime;", "addShutdownHook", "(Ljava/lang/Thread;)V", [rt, th], True)[0] is True
    assert stubs.resolve("Ljava/lang/Runtime;", "removeShutdownHook", "(Ljava/lang/Thread;)Z", [rt, th], True)[1] == 1

    # LinkedList Deque methods
    ll = JObject("Ljava/util/LinkedList;", {})
    stubs.resolve("Ljava/util/LinkedList;", "<init>", "()V", [ll], False)
    stubs.resolve("Ljava/util/LinkedList;", "addFirst", "(Ljava/lang/Object;)V", [ll, JString("a")], True)
    stubs.resolve("Ljava/util/LinkedList;", "addLast", "(Ljava/lang/Object;)V", [ll, JString("b")], True)
    assert stubs.resolve("Ljava/util/LinkedList;", "getFirst", "()Ljava/lang/Object;", [ll], True)[1].text == "a"
    assert stubs.resolve("Ljava/util/LinkedList;", "getLast", "()Ljava/lang/Object;", [ll], True)[1].text == "b"

    # ConcurrentHashMap.keys()
    chm = JObject("Ljava/util/concurrent/ConcurrentHashMap;", {})
    stubs.resolve("Ljava/util/concurrent/ConcurrentHashMap;", "<init>", "()V", [chm], False)
    stubs.resolve("Ljava/util/concurrent/ConcurrentHashMap;", "put", "(Ljava/lang/Object;Ljava/lang/Object;)Ljava/lang/Object;", [chm, JString("k1"), JString("v1")], True)
    ok_k, enum_k = stubs.resolve("Ljava/util/concurrent/ConcurrentHashMap;", "keys", "()Ljava/util/Enumeration;", [chm], True)
    assert ok_k and stubs.resolve("Ljava/util/Enumeration;", "hasMoreElements", "()Z", [enum_k], True)[1] == 1
    assert stubs.resolve("Ljava/util/Enumeration;", "nextElement", "()Ljava/lang/Object;", [enum_k], True)[1].text == "k1"

    # Comparable.compareTo without infinite recursion
    i1 = JObject("Ljava/lang/Integer;", {"value": 10})
    i2 = JObject("Ljava/lang/Integer;", {"value": 20})
    assert stubs.resolve("Ljava/lang/Comparable;", "compareTo", "(Ljava/lang/Object;)I", [i1, i2], True)[1] == -1
    assert stubs.resolve("Ljava/lang/Comparable;", "compareTo", "(Ljava/lang/Object;)I", [i2, i1], True)[1] == 1

    # DateFormatSymbols
    dfs = JObject("Ljava/text/DateFormatSymbols;", {})
    loc = JObject("Ljava/util/Locale;", {"_lang": "en"})
    assert stubs.resolve("Ljava/text/DateFormatSymbols;", "<init>", "(Ljava/util/Locale;)V", [dfs, loc], False)[0]
    for mname, min_len in (
        ("getEras", 2), ("getMonths", 12), ("getShortMonths", 12),
        ("getWeekdays", 8), ("getShortWeekdays", 8), ("getAmPmStrings", 2),
    ):
        ok, arr = stubs.resolve("Ljava/text/DateFormatSymbols;", mname, "()[Ljava/lang/String;", [dfs], True)
        assert ok and isinstance(arr, JArray) and len(arr.data) >= min_len

    # Uri.getEncodedQuery / getEncodedFragment
    uri = stubs.resolve("Landroid/net/Uri;", "parse", "(Ljava/lang/String;)Landroid/net/Uri;", [JString("https://example.org/p?a=1%202#sec%203")], False)[1]
    assert stubs.resolve("Landroid/net/Uri;", "getEncodedQuery", "()Ljava/lang/String;", [uri], True)[1].text == "a=1%202"
    assert stubs.resolve("Landroid/net/Uri;", "getEncodedFragment", "()Ljava/lang/String;", [uri], True)[1].text == "sec%203"

    # NetworkRequest$Builder & ConnectivityManager
    nrb = JObject("Landroid/net/NetworkRequest$Builder;", {})
    stubs.resolve("Landroid/net/NetworkRequest$Builder;", "<init>", "()V", [nrb], False)
    stubs.resolve("Landroid/net/NetworkRequest$Builder;", "addTransportType", "(I)Landroid/net/NetworkRequest$Builder;", [nrb, 1], True)
    req = stubs.resolve("Landroid/net/NetworkRequest$Builder;", "build", "()Landroid/net/NetworkRequest;", [nrb], True)[1]
    assert isinstance(req, JObject)
    cm = JObject("Landroid/net/ConnectivityManager;", {})
    cb = JObject("Landroid/net/ConnectivityManager$NetworkCallback;", {})
    assert stubs.resolve("Landroid/net/ConnectivityManager;", "registerNetworkCallback", "(Landroid/net/NetworkRequest;Landroid/net/ConnectivityManager$NetworkCallback;)V", [cm, req, cb], True)[0]
    assert stubs.resolve("Landroid/net/ConnectivityManager;", "registerDefaultNetworkCallback", "(Landroid/net/ConnectivityManager$NetworkCallback;)V", [cm, cb], True)[0]

    # FileObserver, ActivityManager, Activity, Window, ContextThemeWrapper, ValueAnimator
    fo = JObject("Landroid/os/FileObserver;", {})
    assert stubs.resolve("Landroid/os/FileObserver;", "<init>", "(Ljava/lang/String;)V", [fo, JString("/data/local/tmp")], False)[0]
    assert stubs.resolve("Landroid/os/FileObserver;", "startWatching", "()V", [fo], True)[0]

    am = JObject("Landroid/app/ActivityManager;", {})
    ok_ex, lst = stubs.resolve("Landroid/app/ActivityManager;", "getHistoricalProcessExitReasons", "(Ljava/lang/String;II)Ljava/util/List;", [am, JString("pkg"), 0, 5], True)
    assert ok_ex and isinstance(lst, JObject) and lst.fields.get("__items") == []

    act = JObject("Landroid/app/Activity;", {})
    assert stubs.resolve("Landroid/app/Activity;", "isInMultiWindowMode", "()Z", [act], True)[1] == 0
    stubs.resolve("Landroid/app/Activity;", "setRequestedOrientation", "(I)V", [act, 1], True)
    assert stubs.resolve("Landroid/app/Activity;", "getRequestedOrientation", "()I", [act], True)[1] == 1

    win = JObject("Landroid/view/Window;", {})
    assert isinstance(stubs.resolve("Landroid/view/Window;", "getNavigationBarColor", "()I", [win], True)[1], int)
    ctw = JObject("Landroid/view/ContextThemeWrapper;", {})
    cfg = JObject("Landroid/content/res/Configuration;", {})
    assert stubs.resolve("Landroid/view/ContextThemeWrapper;", "applyOverrideConfiguration", "(Landroid/content/res/Configuration;)V", [ctw, cfg], True)[0]
    assert stubs.resolve("Landroid/animation/ValueAnimator;", "areAnimatorsEnabled", "()Z", [], False)[1] == 1

    # DisplayManager.registerDisplayListener / SensorManager.getDefaultSensor / SQLiteDatabase.setMaxSqlCacheSize
    dm = JObject("Landroid/hardware/display/DisplayManager;", {})
    dl = JObject("Landroid/hardware/display/DisplayManager$DisplayListener;", {})
    assert stubs.resolve("Landroid/hardware/display/DisplayManager;", "registerDisplayListener", "(Landroid/hardware/display/DisplayManager$DisplayListener;Landroid/os/Handler;)V", [dm, dl, None], True)[0]
    assert stubs.resolve("Landroid/hardware/display/DisplayManager;", "unregisterDisplayListener", "(Landroid/hardware/display/DisplayManager$DisplayListener;)V", [dm, dl], True)[0]

    sm = JObject("Landroid/hardware/SensorManager;", {})
    ok_s, sens = stubs.resolve("Landroid/hardware/SensorManager;", "getDefaultSensor", "(I)Landroid/hardware/Sensor;", [sm, 1], True)
    assert ok_s and isinstance(sens, JObject)
    assert stubs.resolve("Landroid/hardware/Sensor;", "getType", "()I", [sens], True)[1] == 1
    assert stubs.resolve("Landroid/hardware/SensorManager;", "getDefaultSensor", "(I)Landroid/hardware/Sensor;", [sm, 9999], True)[1] is None

    ok_db, db = stubs.resolve("Landroid/database/sqlite/SQLiteDatabase;", "openOrCreateDatabase", "(Ljava/lang/String;Landroid/database/sqlite/SQLiteDatabase$CursorFactory;)Landroid/database/sqlite/SQLiteDatabase;", [JString(":memory:"), None], False)
    assert ok_db and isinstance(db, JObject)
    assert stubs.resolve("Landroid/database/sqlite/SQLiteDatabase;", "setMaxSqlCacheSize", "(I)V", [db, 25], True)[0]


def test_invoke_super_self_descriptor_resolves_superclass_without_recursion():
    smali_base = """
.class public Ltest/BaseApp;
.super Ljava/lang/Object;

.field public calls:I

.method public constructor <init>()V
    .locals 1
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    const/4 v0, 0x0
    iput v0, p0, Ltest/BaseApp;->calls:I
    return-void
.end method

.method public attach(I)I
    .locals 1
    iget v0, p0, Ltest/BaseApp;->calls:I
    add-int/lit8 v0, v0, 0x1
    iput v0, p0, Ltest/BaseApp;->calls:I
    add-int v0, p1, v0
    return v0
.end method
"""
    smali_child = """
.class public Ltest/ChildApp;
.super Ltest/BaseApp;

.method public constructor <init>()V
    .locals 0
    invoke-direct {p0}, Ltest/BaseApp;-><init>()V
    return-void
.end method

.method public attach(I)I
    .locals 1
    # Bytecode-Muster wie Pairip Application: invoke-super zielt auf die eigene Klasse
    invoke-super {p0, p1}, Ltest/ChildApp;->attach(I)I
    move-result v0
    add-int/lit8 v0, v0, 0xa
    return v0
.end method
"""
    from core.java import smali as _sm
    prov = TextClassProvider(smali_base)
    c_cls, c_mds = _sm.parse_class(smali_child)
    prov._by_cls[c_cls] = list(c_mds)
    prov._supers[c_cls] = _sm.parse_super(smali_child)
    vm = DalvikVM()
    vm.class_provider = prov
    child = JObject("Ltest/ChildApp;", {})
    vm.invoke("Ltest/ChildApp;", "<init>", "()V", [child])
    res = vm.invoke("Ltest/ChildApp;", "attach", "(I)I", [child, 5])
    assert res == 16
    assert child.fields["calls"] == 1


def test_alert_dialog_builder_fluent_and_dialog_host_on_empty_tree():
    _vm, stubs, tree, _log = _build_env()
    assert tree.root is None
    bldr = JObject("Landroid/app/AlertDialog$Builder;", {})
    stubs.resolve("Landroid/app/AlertDialog$Builder;", "<init>", "(Landroid/content/Context;)V", [bldr, None], False)
    r1 = stubs.resolve("Landroid/app/AlertDialog$Builder;", "setTitle", "(Ljava/lang/CharSequence;)Landroid/app/AlertDialog$Builder;", [bldr, JString("Hinweis")], True)[1]
    assert r1 is bldr
    r2 = stubs.resolve("Landroid/app/AlertDialog$Builder;", "setMessage", "(Ljava/lang/CharSequence;)Landroid/app/AlertDialog$Builder;", [bldr, JString("Meldung")], True)[1]
    assert r2 is bldr
    r3 = stubs.resolve("Landroid/app/AlertDialog$Builder;", "setCancelable", "(Z)Landroid/app/AlertDialog$Builder;", [bldr, 0], True)[1]
    assert r3 is bldr
    r4 = stubs.resolve("Landroid/app/AlertDialog$Builder;", "setPositiveButton", "(Ljava/lang/CharSequence;Landroid/content/DialogInterface$OnClickListener;)Landroid/app/AlertDialog$Builder;", [bldr, JString("OK"), None], True)[1]
    assert r4 is bldr
    stubs.resolve("Landroid/app/AlertDialog$Builder;", "show", "()Landroid/app/AlertDialog;", [bldr], True)
    assert tree.root is not None
    assert len(tree.nodes()) >= 3


def test_classify_run_exc_includes_str_message_and_pc():
    from services.native_emu_service import _classify_run_exc

    class _UcLike(Exception):
        def __repr__(self):
            return "_UcLike()"
        def __str__(self):
            return "Invalid memory read (UC_ERR_READ_UNMAPPED)"

    fake_eng = type("_E", (), {"cpu": type("_C", (), {"pc": 0x70001234})()})()
    out = _classify_run_exc(_UcLike(), eng=fake_eng)
    assert out["why"] == "error"
    assert out["pc"] == 0x70001234
    assert "UC_ERR_READ_UNMAPPED" in out["error"]


import pytest


@pytest.mark.parametrize("backend", ["arm64mini", "unicorn"])
def test_posix_strspn_strcspn_strpbrk_and_coop_pthread(backend):
    if backend == "unicorn":
        pytest.importorskip("unicorn")
    import struct
    from core.native.engine_arm64 import Arm64Engine
    from core.native import iface
    from core.native.libc_stubs import install_libc_stubs
    from services.native_ffi_service import NativeFfiService

    eng = Arm64Engine(backend=backend)
    ffi = NativeFfiService(publish=False)
    install_libc_stubs(eng, ffi)
    for _snm in ("strspn", "strcspn", "strpbrk", "pthread_create", "pthread_cond_wait"):
        ffi.install_named_stub(eng, _snm)

    eng.mem.map(0x400000, 0x4000, iface.PERM_R | iface.PERM_W | iface.PERM_X)
    s_addr = 0x402000
    eng.mem.write(s_addr, b"abc123xyz\x00")
    acc_addr = 0x402040
    eng.mem.write(acc_addr, b"cab\x00")
    rej_addr = 0x402080
    eng.mem.write(rej_addr, b"123\x00")

    assert eng.run_function(ffi.stub_of(eng, "strspn"), (s_addr, acc_addr), maxins=1000) == 3
    assert eng.run_function(ffi.stub_of(eng, "strcspn"), (s_addr, rej_addr), maxins=1000) == 3
    assert eng.run_function(ffi.stub_of(eng, "strpbrk"), (s_addr, rej_addr), maxins=1000) == s_addr + 3

    # Cooperative pthread_create + pthread_cond_wait:
    # worker(ctx): *(u32*)ctx = 77; pthread_cond_wait(ctx+40, ctx+48); *(u32*)ctx = 99 (nicht erreicht wegen yield)
    worker_va = 0x400200
    worker_code = struct.pack(
        "<IIIIIIII",
        0xA9BF7BFD,  # stp x29, x30, [sp, #-16]!
        0x528009A1,  # mov w1, #77
        0xB9000001,  # str w1, [x0]
        0xF9400809,  # ldr x9, [x0, #16] (pthread_cond_wait stub)
        0xD63F0120,  # blr x9
        0x52800C61,  # mov w1, #99
        0xA8C17BFD,  # ldp x29, x30, [sp], #16
        0xD65F03C0,  # ret
    )
    eng.mem.write(worker_va, worker_code)

    main_va = 0x400000
    main_code = struct.pack(
        "<IIIIIIIIIIIIIIIII",
        0xA9BE7BFD,  # stp x29, x30, [sp, #-32]!
        0xA90153F3,  # stp x19, x20, [sp, #16]
        0xAA0003F3,  # mov x19, x0
        0x91008260,  # add x0, x19, #32  (&tid)
        0xD2800001,  # mov x1, #0
        0xF9400662,  # ldr x2, [x19, #8] (worker_va)
        0xAA1303E3,  # mov x3, x19       (arg=ctx)
        0xF9400E69,  # ldr x9, [x19, #24] (pthread_create stub)
        0xD63F0120,  # blr x9
        0x9100A260,  # add x0, x19, #40  (cond)
        0x9100C261,  # add x1, x19, #48  (mutex)
        0xF9400A6A,  # ldr x10, [x19, #16] (pthread_cond_wait stub)
        0xD63F0140,  # blr x10
        0xB9400260,  # ldr w0, [x19]     (read flag set by worker)
        0xA94153F3,  # ldp x19, x20, [sp, #16]
        0xA8C27BFD,  # ldp x29, x30, [sp], #32
        0xD65F03C0,  # ret
    )
    eng.mem.write(main_va, main_code)
    ctx_va = 0x403000
    eng.mem.write(
        ctx_va,
        struct.pack(
            "<QQQQ",
            0,
            worker_va,
            ffi.stub_of(eng, "pthread_cond_wait"),
            ffi.stub_of(eng, "pthread_create"),
        ) + b"\x00" * 64,
    )
    res_flag = eng.run_function(main_va, (ctx_va,), maxins=50_000, max_wall_s=2.0)
    assert res_flag == 77


def test_display_tab_status_overlay_does_not_shadow_or_fabricate_tree():
    from types import SimpleNamespace
    from ui.tabs.display_tab import DisplayTab

    rendered = []
    drawn_rects = []
    drawn_texts = []

    class _MockCanvas:
        def create_rectangle(self, *args, **kwargs):
            drawn_rects.append((args, kwargs))

        def create_text(self, *args, **kwargs):
            drawn_texts.append((args, kwargs))

    mock_vm = SimpleNamespace(
        steps=1234,
        deviations=SimpleNamespace(to_list=lambda: [{"kind": "native_fail", "site": "Lx;->y"}]),
    )
    mock_jdb = SimpleNamespace(
        vm=mock_vm,
        inspect=lambda: {"mode": "", "reason": "paused_test", "cls": "Lcom/ex/A;", "name": "onCreate", "pc": 4, "step": 1234},
    )
    mock_ctrl = SimpleNamespace(_jdb=mock_jdb, _resolve_pkg=lambda: "com.example.test")
    fake_tab = SimpleNamespace(
        vm="glass",
        tree=SimpleNamespace(root=object()),
        _glass_mode=None,
        app=SimpleNamespace(debugger_tab=SimpleNamespace(ctrl=mock_ctrl)),
        _alive=lambda: True,
        render=lambda: rendered.append((fake_tab.vm, fake_tab._glass_mode, fake_tab.tree)),
    )

    DisplayTab._render_status_overlay(fake_tab, mode="paused")
    assert rendered == [("glass", "paused", None)]
    assert fake_tab.tree is None
    assert fake_tab.vm == "glass"

    c = _MockCanvas()
    DisplayTab._draw_status_overlay(fake_tab, c, 10, 20, 600, 1.0, True)
    assert len(drawn_rects) == 1
    assert any("render_source = none" in str(kw.get("text", "")) for _, kw in drawn_texts)
    assert any("paused" in str(kw.get("text", "")) for _, kw in drawn_texts)


def test_onload_cache_v2_ignores_v1_checks_use_flag_and_writable_segments(tmp_path):
    import hashlib
    import json
    from types import SimpleNamespace
    from core.java import fusion_autoload as fa
    from core.native.engine_arm64 import Arm64Engine
    from core.native import iface
    from core.java.native_link import NativeMethodTable

    sha_v1 = hashlib.sha256(b"dummy-so-v1").hexdigest()
    cdir = tmp_path / "_onload_cache"
    cdir.mkdir()
    v1_file = cdir / f"{sha_v1[:16]}.json"
    v1_file.write_text(json.dumps({
        "sha256": sha_v1,
        "onload_ret": 0x10006,
        "natives": [{"class": "com/ex/A", "name": "f", "sig": "()V", "rva": 0x100}],
    }), encoding="utf-8")

    # 1) Alter v1-Eintrag (ohne cache_version==2 / writable_unchanged==True) und leerer Natives-Eintrag werden ignoriert
    assert fa._load_onload_cache(sha_v1, str(cdir)) is None

    sha_empty = hashlib.sha256(b"dummy-so-empty").hexdigest()
    (cdir / f"{sha_empty[:16]}.json").write_text(json.dumps({
        "cache_version": 2,
        "sha256": sha_empty,
        "onload_ret": 0x10006,
        "writable_unchanged": True,
        "natives": [],
    }), encoding="utf-8")
    assert fa._load_onload_cache(sha_empty, str(cdir)) is None

    # 2) _hash_writable_segments erkennt Mutationen in RW-Segmenten (PF_W = 0x2)
    eng = Arm64Engine(backend="arm64mini")
    rw_va = 0x500000
    eng.mem.map(rw_va, 0x2000, iface.PERM_R | iface.PERM_W)
    eng.mem.write(rw_va, b"\x00" * 64)
    img = SimpleNamespace(
        data=b"elf-bytes-for-hash-test",
        segments=[SimpleNamespace(vaddr=rw_va, filesz=64, memsz=64, flags=0x6)],
    )
    h1 = fa._hash_writable_segments(eng, img, 0)
    assert isinstance(h1, str) and len(h1) == 64
    eng.mem.write(rw_va + 8, b"\x01\x02\x03\x04")
    h2 = fa._hash_writable_segments(eng, img, 0)
    assert h2 != h1

    # 3) use_onload_cache=False mit gesetztem cache_dir darf weder laden noch speichern
    sha_v2 = hashlib.sha256(img.data).hexdigest()
    fa._RAM_ONLOAD_CACHE.pop(sha_v2, None)
    (cdir / f"{sha_v2[:16]}.json").write_text(json.dumps({
        "cache_version": 2,
        "sha256": sha_v2,
        "onload_ret": 0x10006,
        "writable_unchanged": True,
        "natives": [{"class": "com/ex/B", "name": "g", "sig": "()V", "rva": 0x40}],
    }), encoding="utf-8")
    assert fa._load_onload_cache(sha_v2, str(cdir)) is not None

    class _MockSvc:
        def load_image(self, *a, **kw):
            return 0

    tbl = NativeMethodTable()
    jni = SimpleNamespace(st=SimpleNamespace(natives=[]))
    img_call = SimpleNamespace(
        data=img.data,
        segments=img.segments,
        exports={},
        symbols=[],
        init_array=[],
        init_addr=None,
    )
    out = fa.autoload_library(
        _MockSvc(), eng, jni, img_call, tbl,
        run_onload=False,
        apply_relocs=False,
        use_linker=False,
        use_onload_cache=False,
        cache_dir=str(cdir),
    )
    assert out["cached"] is False
    assert tbl.lookup("Lcom/ex/B;", "g", "()V") is None


def test_reference_queue_remove_blocking_never_returns_none():
    import pytest
    from core.java.dalvik import DalvikException
    from core.java.dex_loader import AndroidStubs, JObject

    stubs = AndroidStubs()
    rq_blk = JObject("Ljava/lang/ref/ReferenceQueue;", {})
    stubs.resolve("Ljava/lang/ref/ReferenceQueue;", "<init>", "()V", [rq_blk], False)

    # remove() ohne Argument: niemals null -> 1. Aufruf InterruptedException, 2. Aufruf ThreadDeath
    with pytest.raises(DalvikException) as e1:
        stubs.resolve("Ljava/lang/ref/ReferenceQueue;", "remove", "()Ljava/lang/ref/Reference;", [rq_blk], True)
    assert "InterruptedException" in str(e1.value)
    with pytest.raises(DalvikException) as e2:
        stubs.resolve("Ljava/lang/ref/ReferenceQueue;", "remove", "()Ljava/lang/ref/Reference;", [rq_blk], True)
    assert "ThreadDeath" in str(e2.value)

    # remove(0) entspricht remove(): niemals null
    rq_zero = JObject("Ljava/lang/ref/ReferenceQueue;", {})
    with pytest.raises(DalvikException) as ez:
        stubs.resolve("Ljava/lang/ref/ReferenceQueue;", "remove", "(J)Ljava/lang/ref/Reference;", [rq_zero, 0], True)
    assert "InterruptedException" in str(ez.value)

    # remove(100) mit positivem Timeout: 1. Aufruf None (Timeout), 2. InterruptedException, 3. ThreadDeath
    rq_timed = JObject("Ljava/lang/ref/ReferenceQueue;", {})
    ok, val = stubs.resolve("Ljava/lang/ref/ReferenceQueue;", "remove", "(J)Ljava/lang/ref/Reference;", [rq_timed, 100], True)
    assert ok and val is None
    with pytest.raises(DalvikException) as et1:
        stubs.resolve("Ljava/lang/ref/ReferenceQueue;", "remove", "(J)Ljava/lang/ref/Reference;", [rq_timed, 100], True)
    assert "InterruptedException" in str(et1.value)
    with pytest.raises(DalvikException) as et2:
        stubs.resolve("Ljava/lang/ref/ReferenceQueue;", "remove", "(J)Ljava/lang/ref/Reference;", [rq_timed, 100], True)
    assert "ThreadDeath" in str(et2.value)


def test_audit_env_stubs_roundtrip():
    import struct as _st
    from core.java.asset_bridge import install_asset_stubs
    from core.java.dalvik import DalvikVM, MethodDef
    from core.java.dex_loader import AndroidStubs, JArray, JObject, JString
    from core.java.net_recorder import NetLog, install_net_stubs
    from core.java.sqlite_prefs_bridge import install_sqlite_and_prefs_grundset
    from core.java.webview_bridge import install_webview_grundset

    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    vm.runtime = type("_RT", (), {"stubs": stubs, "resolve_invoke": lambda self, *a: stubs.resolve(*a)})()
    stubs.vfs.mount("cfg/test.txt", b"hello-asset")
    install_asset_stubs(stubs)
    install_net_stubs(stubs, net_log=NetLog(), net_mode="offline")
    install_webview_grundset(stubs)
    install_sqlite_and_prefs_grundset(stubs)

    # UriMatcher (# / * Wildcards)
    um = JObject("Landroid/content/UriMatcher;", {})
    stubs.resolve("Landroid/content/UriMatcher;", "<init>", "(I)V", [um, -1], False)
    stubs.resolve("Landroid/content/UriMatcher;", "addURI", "(Ljava/lang/String;Ljava/lang/String;I)V", [um, JString("com.ex"), JString("items/#/tag/*"), 42], True)
    u_hit = JObject("Landroid/net/Uri;", {"$uri": "content://com.ex/items/123/tag/abc"})
    u_miss = JObject("Landroid/net/Uri;", {"$uri": "content://com.ex/items/bad/tag/abc"})
    assert stubs.resolve("Landroid/content/UriMatcher;", "match", "(Landroid/net/Uri;)I", [um, u_hit], True)[1] == 42
    assert stubs.resolve("Landroid/content/UriMatcher;", "match", "(Landroid/net/Uri;)I", [um, u_miss], True)[1] == -1

    # Context / PM / ApplicationInfo / Activity / JobScheduler / Database Observable
    ctx = JObject("Landroid/content/Context;", {})
    ok_dbp, dbp = stubs.resolve("Landroid/content/Context;", "getDatabasePath", "(Ljava/lang/String;)Ljava/io/File;", [ctx, JString("main.db")], True)
    assert ok_dbp and "main.db" in dbp.fields["path"]
    ok_dir, ddir = stubs.resolve("Landroid/content/Context;", "getDir", "(Ljava/lang/String;I)Ljava/io/File;", [ctx, JString("work"), 0], True)
    assert ok_dir and "app_work" in ddir.fields["path"]

    ai = JObject("Landroid/content/pm/ApplicationInfo;", {"packageName": JString("com.test.app")})
    assert stubs.resolve("Landroid/content/pm/ApplicationInfo;", "loadLabel", "(Landroid/content/pm/PackageManager;)Ljava/lang/CharSequence;", [ai, None], True)[1].text == "com.test.app"
    pm = JObject("Landroid/content/pm/PackageManager;", {})
    assert stubs.resolve("Landroid/content/pm/PackageManager;", "queryBroadcastReceivers", "(Landroid/content/Intent;I)Ljava/util/List;", [pm, None, 0], True)[1].fields["__items"] == []
    assert stubs.resolve("Landroid/app/ActivityManager;", "isRunningInUserTestHarness", "()Z", [], False)[1] == 0
    act = JObject("Landroid/app/Activity;", {})
    assert stubs.resolve("Landroid/app/Activity;", "overrideActivityTransition", "(III)V", [act, 0, 1, 2], True)[0]
    js_recv = JObject("Landroid/app/job/JobScheduler;", {})
    ok_js, js = stubs.resolve("Landroid/app/job/JobScheduler;", "forNamespace", "(Ljava/lang/String;)Landroid/app/job/JobScheduler;", [js_recv, JString("sync")], True)
    assert ok_js and js.fields["_namespace"] == "sync"

    # WifiManager Locks, WakeLock, Environment, SystemClock, HandlerThread, Message, StatFs, StrictMode, AsyncTask, Telephony
    wm = JObject("Landroid/net/wifi/WifiManager;", {})
    ml = stubs.resolve("Landroid/net/wifi/WifiManager;", "createMulticastLock", "(Ljava/lang/String;)Landroid/net/wifi/WifiManager$MulticastLock;", [wm, JString("m")], True)[1]
    stubs.resolve("Landroid/net/wifi/WifiManager$MulticastLock;", "setReferenceCounted", "(Z)V", [ml, 0], True)
    stubs.resolve("Landroid/net/wifi/WifiManager$MulticastLock;", "acquire", "()V", [ml], True)
    assert stubs.resolve("Landroid/net/wifi/WifiManager$MulticastLock;", "isHeld", "()Z", [ml], True)[1] == 1
    assert stubs.resolve("Landroid/os/Environment;", "getExternalStorageState", "()Ljava/lang/String;", [], False)[1].text == "mounted"
    assert stubs.resolve("Landroid/os/Environment;", "getRootDirectory", "()Ljava/io/File;", [], False)[1].fields["path"] == "/system"
    stubs._clock_ms = 1000
    assert stubs.resolve("Landroid/os/SystemClock;", "sleep", "(J)V", [250], False)[0] and stubs._clock_ms == 1250
    ht = JObject("Landroid/os/HandlerThread;", {})
    assert stubs.resolve("Landroid/os/HandlerThread;", "isAlive", "()Z", [ht], True)[1] == 1
    msg = JObject("Landroid/os/Message;", {})
    hdl = JObject("Landroid/os/Handler;", {})
    assert stubs.resolve("Landroid/os/Message;", "setTarget", "(Landroid/os/Handler;)V", [msg, hdl], True)[0] and msg.fields["target"] is hdl
    sfs = JObject("Landroid/os/StatFs;", {})
    stubs.resolve("Landroid/os/StatFs;", "<init>", "(Ljava/lang/String;)V", [sfs, JString("/data")], False)
    assert stubs.resolve("Landroid/os/StatFs;", "getBlockSizeLong", "()J", [sfs], True)[1] == 4096
    assert stubs.resolve("Landroid/os/StatFs;", "getBlockCountLong", "()J", [sfs], True)[1] > 0
    assert stubs.resolve("Landroid/os/StrictMode;", "noteSlowCall", "(Ljava/lang/String;)V", [JString("io")], False)[0]
    assert stubs.resolve("Landroid/os/AsyncTask;", "onPreExecute", "()V", [JObject("Landroid/os/AsyncTask;", {})], True)[0]
    assert stubs.resolve("Landroid/telephony/TelephonyManager;", "getNetworkOperatorName", "()Ljava/lang/String;", [JObject("Landroid/telephony/TelephonyManager;", {})], True)[1].text == "Android"

    # System, ThreadGroup, Class.getProtectionDomain, Runtime.exec -> Process, Charset.decode, NumberFormat, Properties, Logger, ZipPathValidator
    assert stubs.resolve("Ljava/lang/System;", "getSecurityManager", "()Ljava/lang/SecurityManager;", [], False) == (True, None)
    assert stubs.resolve("Ljava/lang/System;", "exit", "(I)V", [0], False)[0]
    th = JObject("Ljava/lang/Thread;", {})
    tg = stubs.resolve("Ljava/lang/Thread;", "getThreadGroup", "()Ljava/lang/ThreadGroup;", [th], True)[1]
    assert isinstance(tg, JObject) and tg.fields["name"] == "main"
    pd = stubs.resolve("Ljava/lang/Class;", "getProtectionDomain", "()Ljava/security/ProtectionDomain;", [JObject("Ljava/lang/Class;", {})], True)[1]
    assert isinstance(pd, JObject)
    proc = stubs.resolve("Ljava/lang/Runtime;", "exec", "(Ljava/lang/String;)Ljava/lang/Process;", [JObject("Ljava/lang/Runtime;", {}), JString("which su")], True)[1]
    assert stubs.resolve("Ljava/lang/Process;", "waitFor", "()I", [proc], True)[1] == 1

    cs = stubs.resolve("Ljava/nio/charset/Charset;", "forName", "(Ljava/lang/String;)Ljava/nio/charset/Charset;", [JString("UTF-8")], False)[1]
    bb = JObject("Ljava/nio/ByteBuffer;", {"buf": bytearray(b"Hi\xc3\xa4"), "pos": 0, "limit": 4})
    cb = stubs.resolve("Ljava/nio/charset/Charset;", "decode", "(Ljava/nio/ByteBuffer;)Ljava/nio/CharBuffer;", [cs, bb], True)[1]
    assert stubs.resolve("Ljava/nio/CharBuffer;", "toString", "()Ljava/lang/String;", [cb], True)[1].text == "Hiä"

    nf = stubs.resolve("Ljava/text/NumberFormat;", "getPercentInstance", "()Ljava/text/NumberFormat;", [], False)[1]
    bits_025 = _st.unpack("<Q", _st.pack("<d", 0.25))[0]
    assert stubs.resolve("Ljava/text/NumberFormat;", "format", "(D)Ljava/lang/String;", [nf, bits_025], True)[1].text == "25%"

    props = JObject("Ljava/util/Properties;", {"map": {"a": JString("1")}})
    assert stubs.resolve("Ljava/util/Properties;", "containsKey", "(Ljava/lang/Object;)Z", [props, JString("a")], True)[1] == 1
    assert stubs.resolve("Ljava/util/Properties;", "containsKey", "(Ljava/lang/Object;)Z", [props, JString("b")], True)[1] == 0
    assert stubs.resolve("Ljava/util/logging/Logger;", "setUseParentHandlers", "(Z)V", [JObject("Ljava/util/logging/Logger;", {}), 0], True)[0]
    assert stubs.resolve("Ldalvik/system/ZipPathValidator;", "clearCallback", "()V", [], False)[0]

    # ConcurrentHashMap.computeIfAbsent & java.util.Observable mit echtem Dalvik-Callback
    vm.register(MethodDef(
        "Lt/TestFn;", "apply", "(Ljava/lang/Object;)Ljava/lang/Object;",
        [("return-object", 1)], nregs=2, nargs=2, static=False,
    ))
    chm = JObject("Ljava/util/concurrent/ConcurrentHashMap;", {"map": {}, "__raw_keys": {}})
    fn_obj = JObject("Lt/TestFn;", {})
    got = stubs.resolve("Ljava/util/concurrent/ConcurrentHashMap;", "computeIfAbsent",
                        "(Ljava/lang/Object;Ljava/util/function/Function;)Ljava/lang/Object;",
                        [chm, JString("k1"), fn_obj], True)[1]
    assert isinstance(got, JString) and got.text == "k1" and chm.fields["map"][stubs._mkey(JString("k1"))] is got
    assert stubs.resolve("Ljava/util/concurrent/ScheduledThreadPoolExecutor;", "purge", "()V",
                         [JObject("Ljava/util/concurrent/ScheduledThreadPoolExecutor;", {})], True)[0]

    vm.register(MethodDef(
        "Lt/TestObs;", "update", "(Ljava/util/Observable;Ljava/lang/Object;)V",
        [("const/4", 0, 1), ("iput", 0, 1, "Lt/TestObs;", "hit"), ("return-void",)],
        nregs=4, nargs=3, static=False,
    ))
    obs_ble = JObject("Ljava/util/Observable;", {})
    obs_r = JObject("Lt/TestObs;", {})
    stubs.resolve("Ljava/util/Observable;", "<init>", "()V", [obs_ble], False)
    stubs.resolve("Ljava/util/Observable;", "addObserver", "(Ljava/util/Observer;)V", [obs_ble, obs_r], True)
    stubs.resolve("Ljava/util/Observable;", "setChanged", "()V", [obs_ble], True)
    stubs.resolve("Ljava/util/Observable;", "notifyObservers", "()V", [obs_ble], True)
    assert obs_r.fields.get("hit") == 1

    # RandomAccessFile / DataOutput / FileWriter
    raf = JObject("Ljava/io/RandomAccessFile;", {"path": "/data/data/com.test.app/bin.dat", "pos": 0})
    stubs.resolve("Ljava/io/RandomAccessFile;", "writeByte", "(I)V", [raf, 0xFE], True)
    stubs.resolve("Ljava/io/RandomAccessFile;", "writeInt", "(I)V", [raf, 0x12345678], True)
    raf.fields["pos"] = 0
    assert stubs.resolve("Ljava/io/RandomAccessFile;", "readByte", "()B", [raf], True)[1] == -2
    assert stubs.resolve("Ljava/io/RandomAccessFile;", "readInt", "()I", [raf], True)[1] == 0x12345678

    dos = JObject("Ljava/io/DataOutputStream;", {"buf": bytearray()})
    stubs.resolve("Ljava/io/DataOutput;", "writeByte", "(I)V", [dos, 0x7A], True)
    stubs.resolve("Ljava/io/DataOutput;", "writeInt", "(I)V", [dos, 0x01020304], True)
    assert bytes(dos.fields["buf"]) == b"\x7a\x01\x02\x03\x04"

    fw = JObject("Ljava/io/FileWriter;", {})
    stubs.resolve("Ljava/io/FileWriter;", "<init>", "(Ljava/io/File;)V", [fw, JObject("Ljava/io/File;", {"path": "/data/data/com.test.app/log.txt"})], False)
    stubs.resolve("Ljava/io/FileWriter;", "write", "(Ljava/lang/String;)V", [fw, JString("abc")], True)
    assert stubs.vfs.read("/data/data/com.test.app/log.txt") == b"abc"

    # AssetManager.open(String, int), Net (HttpURLConnection/CookieHandler/CookieManager/X509Ext), WebView/CookieSyncManager, KeyGenerator, View/NinePatch
    am = JObject("Landroid/content/res/AssetManager;", {})
    ok_as, ast = stubs.resolve("Landroid/content/res/AssetManager;", "open", "(Ljava/lang/String;I)Ljava/io/InputStream;", [am, JString("cfg/test.txt"), 2], True)
    assert ok_as and bytes(ast.fields["$data"]) == b"hello-asset"

    u = JObject("Ljava/net/URL;", {"$url": "https://example.org/x"})
    conn = stubs.resolve("Ljava/net/URL;", "openConnection", "(Ljava/net/Proxy;)Ljava/net/URLConnection;", [u, None], True)[1]
    assert stubs.resolve("Ljava/net/HttpURLConnection;", "getRequestMethod", "()Ljava/lang/String;", [conn], True)[1].text == "GET"
    cm = JObject("Ljava/net/CookieManager;", {})
    assert stubs.resolve("Ljava/net/CookieManager;", "<init>", "(Ljava/net/CookieStore;Ljava/net/CookiePolicy;)V", [cm, None, None], False)[0]
    assert stubs.resolve("Ljava/net/CookieHandler;", "setDefault", "(Ljava/net/CookieHandler;)V", [cm], False)[0]
    x509 = JObject("Landroid/net/http/X509TrustManagerExtensions;", {})
    assert stubs.resolve("Landroid/net/http/X509TrustManagerExtensions;", "<init>", "(Ljavax/net/ssl/X509TrustManager;)V", [x509, None], False)[0]

    assert "Mozilla/5.0" in stubs.resolve("Landroid/webkit/WebSettings;", "getDefaultUserAgent", "(Landroid/content/Context;)Ljava/lang/String;", [ctx], False)[1].text
    assert stubs.resolve("Landroid/webkit/CookieSyncManager;", "createInstance", "(Landroid/content/Context;)Landroid/webkit/CookieSyncManager;", [ctx], False)[0]

    kg = stubs.resolve("Ljavax/crypto/KeyGenerator;", "getInstance", "(Ljava/lang/String;)Ljavax/crypto/KeyGenerator;", [JString("AES")], False)[1]
    stubs.resolve("Ljavax/crypto/KeyGenerator;", "init", "(I)V", [kg, 128], True)
    sk = stubs.resolve("Ljavax/crypto/KeyGenerator;", "generateKey", "()Ljavax/crypto/SecretKey;", [kg], True)[1]
    assert len(sk.fields["_key_bytes"]) == 16

    pt = JObject("Landroid/graphics/Point;", {})
    stubs.resolve("Landroid/view/Display;", "getSize", "(Landroid/graphics/Point;)V", [JObject("Landroid/view/Display;", {}), pt], True)
    assert pt.fields["x"] == 1080 and pt.fields["y"] == 2280
    lp1 = JObject("Landroid/view/WindowManager$LayoutParams;", {})
    lp2 = JObject("Landroid/view/WindowManager$LayoutParams;", {"width": 100})
    assert stubs.resolve("Landroid/view/WindowManager$LayoutParams;", "copyFrom", "(Landroid/view/WindowManager$LayoutParams;)I", [lp1, lp2], True)[1] == 0 and lp1.fields["width"] == 100
    wv = JObject("Landroid/webkit/WebView;", {})
    stubs.resolve("Landroid/webkit/WebView;", "<init>", "(Landroid/content/Context;)V", [wv, ctx], False)
    al = JObject("Landroid/widget/AbsoluteLayout;", {})
    stubs.resolve("Landroid/widget/AbsoluteLayout;", "<init>", "(Landroid/content/Context;)V", [al, ctx], False)
    assert wv.fields["$view"].cls == "WebView" and al.fields["$view"].cls == "AbsoluteLayout"
    bmp = JObject("Landroid/graphics/Bitmap;", {"_nine_patch_chunk": JArray("[B", [1] + [0] * 31)})
    chunk = stubs.resolve("Landroid/graphics/Bitmap;", "getNinePatchChunk", "()[B", [bmp], True)[1]
    assert stubs.resolve("Landroid/graphics/NinePatch;", "isNinePatchChunk", "([B)Z", [chunk], False)[1] == 1


def test_deeper_audit_env_stubs_and_bridge_stopped_return():
    from types import SimpleNamespace
    from core.java.bridge import JavaToNativeBridge
    from core.java.dalvik import DalvikVM, MethodDef
    from core.java.dex_loader import AndroidStubs, JObject, JString
    from core.java.net_recorder import NetLog, install_net_stubs

    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    vm.runtime = type("_RT", (), {"stubs": stubs, "resolve_invoke": lambda self, *a: stubs.resolve(*a)})()
    install_net_stubs(stubs, net_log=NetLog(), net_mode="offline")

    # 1) URLConnection.getRequestProperty (case-insensitive)
    u = JObject("Ljava/net/URL;", {"$url": "https://example.org/p"})
    conn = stubs.resolve("Ljava/net/URL;", "openConnection", "()Ljava/net/URLConnection;", [u], True)[1]
    stubs.resolve("Ljava/net/URLConnection;", "setRequestProperty", "(Ljava/lang/String;Ljava/lang/String;)V", [conn, JString("X-Token"), JString("secret-1")], True)
    assert stubs.resolve("Ljava/net/URLConnection;", "getRequestProperty", "(Ljava/lang/String;)Ljava/lang/String;", [conn, JString("x-token")], True)[1].text == "secret-1"
    assert stubs.resolve("Ljava/net/URLConnection;", "getRequestProperty", "(Ljava/lang/String;)Ljava/lang/String;", [conn, JString("Missing")], True)[1] is None

    # 2) Character.isJavaIdentifierStart / Part & System.lineSeparator
    assert stubs.resolve("Ljava/lang/Character;", "isJavaIdentifierStart", "(C)Z", [ord("A")], False)[1] == 1
    assert stubs.resolve("Ljava/lang/Character;", "isJavaIdentifierStart", "(C)Z", [ord("9")], False)[1] == 0
    assert stubs.resolve("Ljava/lang/Character;", "isJavaIdentifierPart", "(C)Z", [ord("9")], False)[1] == 1
    assert stubs.resolve("Ljava/lang/Character;", "isJavaIdentifierPart", "(C)Z", [ord("-")], False)[1] == 0
    assert stubs.resolve("Ljava/lang/System;", "lineSeparator", "()Ljava/lang/String;", [], False)[1].text == "\n"

    # 3) Collections empty iterators & Comparator
    assert stubs.resolve("Ljava/util/Collections;", "emptyIterator", "()Ljava/util/Iterator;", [], False)[1].fields["__items"] == []
    assert stubs.resolve("Ljava/util/Collections;", "emptyListIterator", "()Ljava/util/ListIterator;", [], False)[1].fields["__items"] == []
    assert stubs.resolve("Ljava/util/Collections;", "emptyEnumeration", "()Ljava/util/Enumeration;", [], False)[1].fields["__items"] == []

    rev_cmp = stubs.resolve("Ljava/util/Comparator;", "reverseOrder", "()Ljava/util/Comparator;", [], False)[1]
    nat_cmp = stubs.resolve("Ljava/util/Comparator;", "reversed", "()Ljava/util/Comparator;", [rev_cmp], True)[1]
    assert stubs.resolve("Ljava/util/Comparator;", "compare", "(Ljava/lang/Object;Ljava/lang/Object;)I", [rev_cmp, JString("a"), JString("b")], True)[1] > 0
    assert stubs.resolve("Ljava/util/Comparator;", "compare", "(Ljava/lang/Object;Ljava/lang/Object;)I", [nat_cmp, JString("a"), JString("b")], True)[1] < 0

    # 4) Timer / TimerTask, Environment.getExternalStoragePublicDirectory, Activity.getReferrer, StatFs.getAvailableBlocks
    vm.register(MethodDef("Lt/TestTT;", "run", "()V", [("return-void",)], nregs=1, nargs=1, static=False))
    tmr = JObject("Ljava/util/Timer;", {})
    tt = JObject("Lt/TestTT;", {})
    stubs.resolve("Ljava/util/TimerTask;", "<init>", "()V", [tt], False)
    assert stubs.resolve("Ljava/util/Timer;", "schedule", "(Ljava/util/TimerTask;J)V", [tmr, tt, 10], True)[0]
    assert stubs.resolve("Ljava/util/TimerTask;", "cancel", "()Z", [tt], True)[1] == 1 and tt.fields["_cancelled"] is True
    pub = stubs.resolve("Landroid/os/Environment;", "getExternalStoragePublicDirectory", "(Ljava/lang/String;)Ljava/io/File;", [JString("Downloads")], False)[1]
    assert pub.fields["path"] == "/storage/emulated/0/Downloads"
    assert stubs.resolve("Landroid/app/Activity;", "getReferrer", "()Landroid/net/Uri;", [JObject("Landroid/app/Activity;", {})], True) == (True, None)
    sfs = JObject("Landroid/os/StatFs;", {})
    assert stubs.resolve("Landroid/os/StatFs;", "getAvailableBlocks", "()I", [sfs], True)[1] > 0

    # 5) DocumentBuilderFactory -> DocumentBuilder.parse(InputStream) -> org.w3c.dom Roundtrip
    dbf = stubs.resolve("Ljavax/xml/parsers/DocumentBuilderFactory;", "newInstance", "()Ljavax/xml/parsers/DocumentBuilderFactory;", [], False)[1]
    assert stubs.resolve("Ljavax/xml/parsers/DocumentBuilderFactory;", "setExpandEntityReferences", "(Z)V", [dbf, 0], True)[0]
    db = stubs.resolve("Ljavax/xml/parsers/DocumentBuilderFactory;", "newDocumentBuilder", "()Ljavax/xml/parsers/DocumentBuilder;", [dbf], True)[1]
    xml_stream = JObject("Ljava/io/ByteArrayInputStream;", {"buf": bytearray(b"<root><item id=\"7\">ok</item></root>"), "pos": 0})
    doc = stubs.resolve("Ljavax/xml/parsers/DocumentBuilder;", "parse", "(Ljava/io/InputStream;)Lorg/w3c/dom/Document;", [db, xml_stream], True)[1]
    root_el = stubs.resolve("Lorg/w3c/dom/Document;", "getDocumentElement", "()Lorg/w3c/dom/Element;", [doc], True)[1]
    assert stubs.resolve("Lorg/w3c/dom/Element;", "getTagName", "()Ljava/lang/String;", [root_el], True)[1].text == "root"
    nl = stubs.resolve("Lorg/w3c/dom/Document;", "getElementsByTagName", "(Ljava/lang/String;)Lorg/w3c/dom/NodeList;", [doc, JString("item")], True)[1]
    assert stubs.resolve("Lorg/w3c/dom/NodeList;", "getLength", "()I", [nl], True)[1] == 1
    item_el = stubs.resolve("Lorg/w3c/dom/NodeList;", "item", "(I)Lorg/w3c/dom/Node;", [nl, 0], True)[1]
    assert stubs.resolve("Lorg/w3c/dom/Element;", "getAttribute", "(Ljava/lang/String;)Ljava/lang/String;", [item_el, JString("id")], True)[1].text == "7"
    assert stubs.resolve("Lorg/w3c/dom/Element;", "getTextContent", "()Ljava/lang/String;", [item_el], True)[1].text == "ok"

    # 6) JavaToNativeBridge liefert bei stopped=True + cond_wait_stall keinen Scratch-x0 (0x6e), sondern 0 + native_fail
    class _FakeEmu:
        def run(self, *a, **kw):
            return {"ok": True, "ret": 110, "stopped": True, "stop_reason": "cond_wait_stall@0x7a001270", "pc": 0x70004d66f0}

    dev_vm = DalvikVM()
    dev_vm.lenient = True
    dev_vm.steps = 15501
    fake_eng = SimpleNamespace(cpu=SimpleNamespace(sp=0x7FFFF00000), _deviations=[])
    br = JavaToNativeBridge(eng=fake_eng, jni=SimpleNamespace(_new_handle=lambda *a, **k: 0x1001), emu=_FakeEmu(), vm=dev_vm)
    ret = br.call_native(0x70004D6000, "Lio/flutter/embedding/engine/FlutterJNI;", (), "J", method_name="nativeAttach", method_sig="()J")
    assert ret == 0
    devs = dev_vm.deviations.to_list()
    assert len(devs) == 1 and devs[0]["kind"] == "native_fail"
    assert "cond_wait_stall@0x7a001270" in devs[0]["detail"] and devs[0]["first_step"] == 15501


def test_generic_graphics_and_round2_env_fixes():
    import json as _json
    from core.java.dalvik import DalvikException, DalvikVM, _i32, _u32, _i64, _u64
    from core.java.dex_loader import AndroidStubs, JArray, JObject, JString
    from core.java.engine_stubs_g14 import install_g14_stubs
    from core.java.net_recorder import NetLog, NetResponse, ReplayResponder, install_net_stubs
    from core.java.view_tree import ViewNode, ViewTree, paint_commands
    from core.java.webview_bridge import install_webview_grundset

    # 1) Generisches ImageView-Rendering: leeres non-clickable ImageView malt kein "IMG", explizites img schon
    tree = ViewTree()
    root = ViewNode("LinearLayout", vid="root", props={"xml_w_mode": "match", "xml_h_mode": "match"})
    empty_iv = ViewNode("ImageView", vid="emptySearchResultsImage", clickable=False,
                        props={"xml_w_mode": "wrap", "xml_h_mode": "wrap"})
    empty_fixed_iv = ViewNode("ImageView", vid="bg_only", clickable=False,
                              props={"w": 40, "h": 40})
    unresolved_iv = ViewNode("ImageView", vid="missing_pic", clickable=False,
                             props={"img": "pic_missing", "w": 40, "h": 40})
    vector_iv = ViewNode("ImageView", vid="vec_pic", clickable=False,
                         props={"drawable": {"kind": "vector", "vw": 24, "vh": 24, "paths": [{"points": [(2, 2), (22, 2), (12, 22)], "closed": True, "fill": "#112233"}]},
                                "w": 32, "h": 32})
    nav_btn = ViewNode("Button", vid="tab_home", text="Home", clickable=True,
                       props={
                           "role": "navitem",
                           "selected": True,
                           "w": 100,
                           "h": 56,
                           "compound_drawable": {"kind": "vector", "vw": 24, "vh": 24, "paths": [{"points": [(2, 2), (22, 2), (12, 22)], "closed": True, "fill": "#000000"}]},
                       })
    root.add(empty_iv)
    root.add(empty_fixed_iv)
    root.add(unresolved_iv)
    root.add(vector_iv)
    root.add(nav_btn)
    tree.set_root(root)
    cmds = paint_commands(tree)
    img_texts = [c for c in cmds if c.get("op") == "text" and c.get("text") in ("IMG", "pic_missing")]
    assert len(img_texts) == 1 and img_texts[0]["text"] == "pic_missing"
    assert sum(1 for c in cmds if c.get("op") in ("image", "polygon")) >= 2
    assert any(c.get("op") == "text" and c.get("text") == "Home" for c in cmds)

    # 2) JSONObject.<init>(JObject) ohne ValueError bei nicht-dict / String-JObject
    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    vm.runtime = type("_RT", (), {"stubs": stubs, "resolve_invoke": lambda self, *a: stubs.resolve(*a)})()
    install_g14_stubs(stubs)
    nlog = NetLog()
    install_net_stubs(
        stubs,
        responder=ReplayResponder({"/hdr": NetResponse(200, {"X-Custom": "abc", "Content-Type": "application/json"}, b"{}", "OK")}),
        net_log=nlog,
        net_mode="replay",
    )
    install_webview_grundset(stubs)

    jo_from_txt = JObject("Lorg/json/JSONObject;", {})
    tok_like = JObject("Lorg/json/JSONTokener;", {"$text": '{"a": 12}'})
    stubs.resolve("Lorg/json/JSONObject;", "<init>", "(Ljava/util/Map;)V", [jo_from_txt, tok_like], False)
    assert isinstance(jo_from_txt.fields.get("$jmap"), dict)

    jo_plain = JObject("Lorg/json/JSONObject;", {})
    stubs.resolve("Lorg/json/JSONObject;", "<init>", "(Ljava/util/Map;)V", [jo_plain, JObject("Ljava/lang/Object;", {})], False)
    assert jo_plain.fields.get("$jmap") == {}

    # 3) _i32/_u32/_i64/_u64 sichere Coercion fuer geboxte oder nackte JObjects
    boxed = JObject("Ljava/lang/Long;", {"value": 1234567890123})
    plain = JObject("Ljava/lang/Object;", {})
    assert _i64(boxed) == 1234567890123 and _u64(boxed) == 1234567890123
    assert _i64(plain) == 0 and _i32(plain) == 0 and _u32(boxed) == (1234567890123 & 0xFFFFFFFF)

    # 4) WebView & AppCompatButton Superklassen-Vererbung auf View/TextView ueber echten Dalvik invoke-virtual
    inh_smali = """
.class public Ltest/InhDriver;
.super Ljava/lang/Object;

.method public constructor <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method

.method public runChecks(Landroid/webkit/WebView;Landroidx/appcompat/widget/AppCompatButton;)I
    .locals 2
    const/4 v0, 0x0
    invoke-virtual {p1, v0}, Landroid/webkit/WebView;->setHorizontalScrollBarEnabled(Z)V
    const/4 v0, 0x1
    invoke-virtual {p1, v0}, Landroid/webkit/WebView;->setClickable(Z)V
    invoke-virtual {p1}, Landroid/webkit/WebView;->isHorizontalScrollBarEnabled()Z
    move-result v0
    const/16 v1, 0xc
    invoke-virtual {p2, v1}, Landroidx/appcompat/widget/AppCompatButton;->setCompoundDrawablePadding(I)V
    invoke-virtual {p2}, Landroidx/appcompat/widget/AppCompatButton;->getCompoundDrawablePadding()I
    move-result v1
    add-int/2addr v1, v0
    return v1
.end method
"""
    vm.class_provider = TextClassProvider(inh_smali)
    drv = JObject("Ltest/InhDriver;", {})
    vm.invoke("Ltest/InhDriver;", "<init>", "()V", [drv])
    wv_obj = JObject("Landroid/webkit/WebView;", {})
    ac_btn = JObject("Landroidx/appcompat/widget/AppCompatButton;", {})
    res_inh = vm.invoke("Ltest/InhDriver;", "runChecks", "(Landroid/webkit/WebView;Landroidx/appcompat/widget/AppCompatButton;)I", [drv, wv_obj, ac_btn])
    assert res_inh == 12
    assert not any(k[0] in ("Landroid/webkit/WebView;", "Landroidx/appcompat/widget/AppCompatButton;") for k in stubs.missing)

    # 5) UDP_RECV Status 0 + Per-(Host,Port)-Deduplikation + URLConnection.getHeaderFields()
    for _ in range(3):
        ds = JObject("Ljava/net/DatagramSocket;", {})
        stubs.resolve("Ljava/net/DatagramSocket;", "<init>", "(I)V", [ds, 51011], False)
        pkt = JObject("Ljava/net/DatagramPacket;", {"$buf": JArray("[B", [0] * 64), "$len": 64})
        with pytest.raises(DalvikException):
            stubs.resolve("Ljava/net/DatagramSocket;", "receive", "(Ljava/net/DatagramPacket;)V", [ds, pkt], True)
    udp_recv_recs = [e for e in nlog.entries if e["req"].method == "UDP_RECV"]
    assert len(udp_recv_recs) == 1 and udp_recv_recs[0]["resp"].code == 0

    conn = stubs.resolve("Ljava/net/URL;", "openConnection", "()Ljava/net/URLConnection;",
                         [JObject("Ljava/net/URL;", {"$url": "https://api.example/hdr"})], True)[1]
    hmap = stubs.resolve("Ljava/net/URLConnection;", "getHeaderFields", "()Ljava/util/Map;", [conn], True)[1]
    assert isinstance(hmap, JObject) and "X-Custom" in hmap.fields.get("map", {})
    assert hmap.fields["map"]["X-Custom"].fields["__items"][0].text == "abc"

    # 6) WebKit-Ergaenzungen
    cm_inst = stubs.resolve("Landroid/webkit/CookieManager;", "getInstance", "()Landroid/webkit/CookieManager;", [], False)[1]
    assert stubs.resolve("Landroid/webkit/CookieManager;", "removeExpiredCookie", "()V", [cm_inst], True)[0]
    assert stubs.resolve("Landroid/webkit/WebView;", "setDownloadListener", "(Landroid/webkit/DownloadListener;)V", [wv_obj, None], True)[0]
    assert stubs.resolve("Landroid/webkit/WebView;", "removeJavascriptInterface", "(Ljava/lang/String;)V", [wv_obj, JString("br")], True)[0]
    assert stubs.resolve("Landroid/webkit/WebView;", "getWebViewClassLoader", "()Ljava/lang/ClassLoader;", [], False)[1].cls == "Ljava/lang/ClassLoader;"

    # 7) JDK/OS/Util: Locale, Character$UnicodeBlock, Stack.insertElementAt, Normalizer, AccessController, IntentFilter, Telephony, JsonReader
    locs = stubs.resolve("Ljava/util/Locale;", "getAvailableLocales", "()[Ljava/util/Locale;", [], False)[1]
    assert isinstance(locs, JArray) and len(locs.data) >= 2
    ub1 = stubs.resolve("Ljava/lang/Character$UnicodeBlock;", "of", "(C)Ljava/lang/Character$UnicodeBlock;", [ord("A")], False)[1]
    ub2 = stubs.resolve("Ljava/lang/Character$UnicodeBlock;", "of", "(I)Ljava/lang/Character$UnicodeBlock;", [ord("Z")], False)[1]
    assert ub1 is ub2 and ub1 is vm.statics["Ljava/lang/Character$UnicodeBlock;"]["BASIC_LATIN"]
    ub_cjk = stubs.resolve("Ljava/lang/Character$UnicodeBlock;", "of", "(C)Ljava/lang/Character$UnicodeBlock;", [0x4E2D], False)[1]
    assert ub_cjk is vm.statics["Ljava/lang/Character$UnicodeBlock;"]["CJK_UNIFIED_IDEOGRAPHS"]

    stk = JObject("Ljava/util/Stack;", {})
    stubs.resolve("Ljava/util/Stack;", "<init>", "()V", [stk], False)
    stubs.resolve("Ljava/util/Stack;", "push", "(Ljava/lang/Object;)Ljava/lang/Object;", [stk, JString("b")], True)
    stubs.resolve("Ljava/util/Stack;", "insertElementAt", "(Ljava/lang/Object;I)V", [stk, JString("a"), 0], True)
    assert stubs.resolve("Ljava/util/Stack;", "elementAt", "(I)Ljava/lang/Object;", [stk, 0], True)[1].text == "a"
    stubs.resolve("Ljava/util/Stack;", "setElementAt", "(Ljava/lang/Object;I)V", [stk, JString("a2"), 0], True)
    assert stubs.resolve("Ljava/util/Stack;", "elementAt", "(I)Ljava/lang/Object;", [stk, 0], True)[1].text == "a2"
    stubs.resolve("Ljava/util/Stack;", "removeElementAt", "(I)V", [stk, 0], True)
    assert stubs.resolve("Ljava/util/Stack;", "pop", "()Ljava/lang/Object;", [stk], True)[1].text == "b"

    nfd_form = vm.statics["Ljava/text/Normalizer$Form;"]["NFD"]
    norm_s = stubs.resolve("Ljava/text/Normalizer;", "normalize", "(Ljava/lang/CharSequence;Ljava/text/Normalizer$Form;)Ljava/lang/String;", [JString("é"), nfd_form], False)[1]
    assert norm_s.text == "e\u0301"
    assert stubs.resolve("Ljava/text/Normalizer;", "isNormalized", "(Ljava/lang/CharSequence;Ljava/text/Normalizer$Form;)Z", [norm_s, nfd_form], False)[1] == 1

    assert stubs.resolve("Ljava/security/AccessController;", "checkPermission", "(Ljava/security/Permission;)V", [None], False)[0]
    flt = JObject("Landroid/content/IntentFilter;", {})
    stubs.resolve("Landroid/content/IntentFilter;", "setPriority", "(I)V", [flt, 999], True)
    assert stubs.resolve("Landroid/content/IntentFilter;", "getPriority", "()I", [flt], True)[1] == 999
    assert stubs.resolve("Landroid/telephony/TelephonyManager;", "getPhoneType", "()I", [JObject("Landroid/telephony/TelephonyManager;", {})], True)[1] == 1

    sr = JObject("Ljava/io/StringReader;", {})
    payload = _json.dumps({"id": 7, "ok": True, "empty": None, "tags": ["x", "y"], "skip": {"nested": [1, 2]}})
    stubs.resolve("Ljava/io/StringReader;", "<init>", "(Ljava/lang/String;)V", [sr, JString(payload)], False)
    jr = JObject("Landroid/util/JsonReader;", {})
    stubs.resolve("Landroid/util/JsonReader;", "<init>", "(Ljava/io/Reader;)V", [jr, sr], False)
    assert stubs.resolve("Landroid/util/JsonReader;", "peek", "()Landroid/util/JsonToken;", [jr], True)[1] is vm.statics["Landroid/util/JsonToken;"]["BEGIN_OBJECT"]
    stubs.resolve("Landroid/util/JsonReader;", "beginObject", "()V", [jr], True)
    parsed = {}
    while stubs.resolve("Landroid/util/JsonReader;", "hasNext", "()Z", [jr], True)[1]:
        k = stubs.resolve("Landroid/util/JsonReader;", "nextName", "()Ljava/lang/String;", [jr], True)[1].text
        tok = stubs.resolve("Landroid/util/JsonReader;", "peek", "()Landroid/util/JsonToken;", [jr], True)[1]
        if k == "id":
            parsed[k] = stubs.resolve("Landroid/util/JsonReader;", "nextInt", "()I", [jr], True)[1]
        elif k == "ok":
            parsed[k] = stubs.resolve("Landroid/util/JsonReader;", "nextBoolean", "()Z", [jr], True)[1]
        elif k == "empty":
            assert tok is vm.statics["Landroid/util/JsonToken;"]["NULL"]
            stubs.resolve("Landroid/util/JsonReader;", "nextNull", "()V", [jr], True)
            parsed[k] = None
        elif k == "tags":
            stubs.resolve("Landroid/util/JsonReader;", "beginArray", "()V", [jr], True)
            arr_vals = []
            while stubs.resolve("Landroid/util/JsonReader;", "hasNext", "()Z", [jr], True)[1]:
                arr_vals.append(stubs.resolve("Landroid/util/JsonReader;", "nextString", "()Ljava/lang/String;", [jr], True)[1].text)
            stubs.resolve("Landroid/util/JsonReader;", "endArray", "()V", [jr], True)
            parsed[k] = arr_vals
        else:
            stubs.resolve("Landroid/util/JsonReader;", "skipValue", "()V", [jr], True)
    stubs.resolve("Landroid/util/JsonReader;", "endObject", "()V", [jr], True)
    assert stubs.resolve("Landroid/util/JsonReader;", "peek", "()Landroid/util/JsonToken;", [jr], True)[1] is vm.statics["Landroid/util/JsonToken;"]["END_DOCUMENT"]
    assert parsed == {"id": 7, "ok": 1, "empty": None, "tags": ["x", "y"]}

    # 8) View / ViewGroup / TextView / OvershootInterpolator / LengthFilter / PasswordTransformationMethod / InsetDrawable
    vw = JObject("Landroid/view/View;", {})
    stubs.resolve("Landroid/view/View;", "setScrollBarStyle", "(I)V", [vw, 0x2000000], True)
    assert stubs.resolve("Landroid/view/View;", "getScrollBarStyle", "()I", [vw], True)[1] == 0x2000000
    assert stubs.resolve("Landroid/view/View;", "getWindowId", "()Landroid/view/WindowId;", [vw], True)[1].cls == "Landroid/view/WindowId;"
    vg = JObject("Landroid/view/ViewGroup;", {})
    stubs.resolve("Landroid/view/ViewGroup;", "setDescendantFocusability", "(I)V", [vg, 0x40000], True)
    assert stubs.resolve("Landroid/view/ViewGroup;", "getDescendantFocusability", "()I", [vg], True)[1] == 0x40000

    oi = JObject("Landroid/view/animation/OvershootInterpolator;", {})
    stubs.resolve("Landroid/view/animation/OvershootInterpolator;", "<init>", "()V", [oi], False)
    import struct as _st2
    f_05 = _st2.unpack("<I", _st2.pack("<f", 0.5))[0]
    f_10 = _st2.unpack("<I", _st2.pack("<f", 1.0))[0]
    assert abs(stubs.resolve("Landroid/view/animation/OvershootInterpolator;", "getInterpolation", "(F)F", [oi, f_10], True)[1] - 1.0) < 1e-6
    assert stubs.resolve("Landroid/view/animation/OvershootInterpolator;", "getInterpolation", "(F)F", [oi, f_05], True)[1] > 0.5

    tv = JObject("Landroid/widget/TextView;", {})
    assert stubs.resolve("Landroid/widget/TextView;", "getFilters", "()[Landroid/text/InputFilter;", [tv], True)[1].eltype == "[Landroid/text/InputFilter;"
    stubs.resolve("Landroid/widget/TextView;", "setOnEditorActionListener", "(Landroid/widget/TextView$OnEditorActionListener;)V", [tv, None], True)
    stubs.resolve("Landroid/widget/TextView;", "setHintTextColor", "(I)V", [tv, 0xFF888888], True)
    stubs.resolve("Landroid/widget/TextView;", "setInputType", "(I)V", [tv, 0x81], True)
    assert stubs.resolve("Landroid/widget/TextView;", "getInputType", "()I", [tv], True)[1] == 0x81
    stubs.resolve("Landroid/widget/TextView;", "setHighlightColor", "(I)V", [tv, 0xFF00AAFF], True)
    assert stubs.resolve("Landroid/widget/TextView;", "getHighlightColor", "()I", [tv], True)[1] == 0xFF00AAFF

    lf = JObject("Landroid/text/InputFilter$LengthFilter;", {})
    stubs.resolve("Landroid/text/InputFilter$LengthFilter;", "<init>", "(I)V", [lf, 5], False)
    assert stubs.resolve("Landroid/text/InputFilter$LengthFilter;", "getMax", "()I", [lf], True)[1] == 5
    ptm = stubs.resolve("Landroid/text/method/PasswordTransformationMethod;", "getInstance", "()Landroid/text/method/PasswordTransformationMethod;", [], False)[1]
    assert ptm.cls == "Landroid/text/method/PasswordTransformationMethod;"
    ins_drv = JObject("Landroid/graphics/drawable/InsetDrawable;", {})
    inner_drv = JObject("Landroid/graphics/drawable/ColorDrawable;", {})
    stubs.resolve("Landroid/graphics/drawable/InsetDrawable;", "<init>", "(Landroid/graphics/drawable/Drawable;IIII)V", [ins_drv, inner_drv, 4, 4, 4, 4], False)
    assert stubs.resolve("Landroid/graphics/drawable/InsetDrawable;", "getDrawable", "()Landroid/graphics/drawable/Drawable;", [ins_drv], True)[1] is inner_drv


def test_apk_sdk_info_and_round3_env_stubs(tmp_path):
    from types import SimpleNamespace
    from core.java.dalvik import DalvikVM
    from core.java.dex_loader import AndroidStubs, JArray, JObject, JString
    from core.java.engine_stubs_g14 import install_g14_stubs
    from core.java.fs_bridge import install_fs_stubs
    from core.native.vfs import VFS

    app1 = tmp_path / "apk1"
    app1.mkdir()
    (app1 / "apktool.yml").write_text(
        "version: 2.9.3\nsdkInfo:\n  minSdkVersion: 30\n  targetSdkVersion: 36\n",
        encoding="utf-8",
    )

    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    vm.runtime = type("_RT", (), {"stubs": stubs, "resolve_invoke": lambda self, *a: stubs.resolve(*a)})()
    install_fs_stubs(stubs, SimpleNamespace(_os=SimpleNamespace(fs=VFS())), pkg="com.test.libre")
    install_g14_stubs(stubs)

    # _app_root NACH install_fs_bridge setzen -> prueft Lazy-Aufloesung
    stubs._app_root = str(app1)
    assert stubs._apk_sdk_info() == (36, 30)

    ctx_ai = stubs.resolve("Landroid/content/Context;", "getApplicationInfo", "()Landroid/content/pm/ApplicationInfo;", [JObject("Landroid/content/Context;", {})], True)[1]
    assert ctx_ai.fields["targetSdkVersion"] == 36
    assert ctx_ai.fields["minSdkVersion"] == 30

    pm_ai = stubs.resolve("Landroid/content/pm/PackageManager;", "getApplicationInfo", "(Ljava/lang/String;I)Landroid/content/pm/ApplicationInfo;", [JObject("Landroid/content/pm/PackageManager;", {}), JString("com.test.libre"), 0], True)[1]
    assert pm_ai.fields["targetSdkVersion"] == 36
    assert pm_ai.fields["minSdkVersion"] == 30

    mk_ai = stubs._mk_appinfo()
    assert mk_ai.fields["targetSdkVersion"] == 36
    assert mk_ai.fields["minSdkVersion"] == 30

    app2 = tmp_path / "apk2"
    app2.mkdir()
    (app2 / "AndroidManifest.xml").write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android"><uses-sdk android:minSdkVersion="26" android:targetSdkVersion="35"/></manifest>',
        encoding="utf-8",
    )
    stubs._app_root = str(app2)
    assert stubs._apk_sdk_info() == (35, 26)

    # View / ImageView / SimpleDateFormat / Context / FileReader / PushbackInputStream
    vw = JObject("Landroid/view/View;", {})
    assert stubs.resolve("Landroid/view/View;", "refreshDrawableState", "()V", [vw], True)[0]
    iv = JObject("Landroid/widget/ImageView;", {})
    mx = JObject("Landroid/graphics/Matrix;", {"_tag": 1})
    assert stubs.resolve("Landroid/widget/ImageView;", "setImageMatrix", "(Landroid/graphics/Matrix;)V", [iv, mx], True)[0]
    assert stubs.resolve("Landroid/widget/ImageView;", "getImageMatrix", "()Landroid/graphics/Matrix;", [iv], True)[1] is mx

    sdf = JObject("Ljava/text/SimpleDateFormat;", {})
    stubs.resolve("Ljava/text/SimpleDateFormat;", "applyPattern", "(Ljava/lang/String;)V", [sdf, JString("dd.MM.yyyy")], True)
    assert stubs.resolve("Ljava/text/SimpleDateFormat;", "toPattern", "()Ljava/lang/String;", [sdf], True)[1].text == "dd.MM.yyyy"

    ctx = JObject("Landroid/content/Context;", {})
    assert "apk" in stubs.resolve("Landroid/content/Context;", "getPackageCodePath", "()Ljava/lang/String;", [ctx], True)[1].text
    fsp = stubs.resolve("Landroid/content/Context;", "getFileStreamPath", "(Ljava/lang/String;)Ljava/io/File;", [ctx, JString("cfg.json")], True)[1]
    assert fsp.fields["path"].endswith("/files/cfg.json")

    stubs._shared_fs.add_file(fsp.fields["path"], b"hello-json")
    fr = JObject("Ljava/io/FileReader;", {})
    stubs.resolve("Ljava/io/FileReader;", "<init>", "(Ljava/io/File;)V", [fr, fsp], False)
    cbuf = JArray("[C", [0] * 16)
    nread = stubs.resolve("Ljava/io/Reader;", "read", "([CII)I", [fr, cbuf, 0, 16], True)[1]
    assert nread == 10 and "".join(chr(c) for c in cbuf.data[:nread]) == "hello-json"

    bais = JObject("Ljava/io/ByteArrayInputStream;", {})
    stubs.resolve("Ljava/io/ByteArrayInputStream;", "<init>", "([B)V", [bais, JArray("[B", [ord("C"), ord("D")])], False)
    pb = JObject("Ljava/io/PushbackInputStream;", {})
    stubs.resolve("Ljava/io/PushbackInputStream;", "<init>", "(Ljava/io/InputStream;I)V", [pb, bais, 8], False)
    stubs.resolve("Ljava/io/PushbackInputStream;", "unread", "([BII)V", [pb, JArray("[B", [ord("A"), ord("B")]), 0, 2], True)
    bbuf = JArray("[B", [0] * 4)
    n_pb = stubs.resolve("Ljava/io/PushbackInputStream;", "read", "([BII)I", [pb, bbuf, 0, 4], True)[1]
    assert n_pb == 4 and bytes(int(x) & 0xFF for x in bbuf.data) == b"ABCD"


def test_activity_transition_find_view_by_id_and_babycam_stubs():
    import tempfile
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        vm = DalvikVM()
        stubs = AndroidStubs(vm=vm)
        vm.runtime = type("_RT", (), {
            "stubs": stubs,
            "resolve_invoke": lambda _s, cls, n, sig, a, virt: stubs.resolve(cls, n, sig, a, virt),
        })()
        tree = install_view_stubs(stubs, app_root=td)
        win = stubs.resolve("Landroid/view/Window;", "<init>", "()V", [JObject("Landroid/view/Window;", {})], False)[1]
        act1 = JObject("Landroid/app/Activity;", {"_window": win})
        act2 = JObject("Landroid/app/Activity;", {"_window": win})

        root1 = ViewNode("FrameLayout", vid="act1_root")
        tree.set_root(root1)
        deco = stubs.resolve("Landroid/view/Window;", "getDecorView", "()Landroid/view/View;", [win], True)[1]
        assert deco.fields.get("$view") is root1

        # Uebergang auf Activity 2: neuer Baum mit settings_container
        root2 = ViewNode("LinearLayout", vid="act2_root")
        cont = ViewNode("FrameLayout", vid="settings_container", props={"res_id": 0x7F0A0301})
        root2.add(cont)
        tree.set_root(root2)

        v_act = stubs.resolve("Landroid/app/Activity;", "findViewById", "(I)Landroid/view/View;", [act2, 0x7F0A0301], True)[1]
        v_win = stubs.resolve("Landroid/view/Window;", "findViewById", "(I)Landroid/view/View;", [win, 0x7F0A0301], True)[1]
        v_dec = stubs.resolve("Landroid/view/View;", "findViewById", "(I)Landroid/view/View;", [deco, 0x7F0A0301], True)[1]
        assert isinstance(v_act, JObject) and v_act.fields.get("$view") is cont
        assert isinstance(v_win, JObject) and v_win.fields.get("$view") is cont
        assert isinstance(v_dec, JObject) and v_dec.fields.get("$view") is cont

        # Babycam generische AOSP/JDK-Stubs
        assert stubs.resolve("Landroid/net/wifi/WifiManager;", "is5GHzBandSupported", "()Z", [JObject("Landroid/net/wifi/WifiManager;", {})], True)[1] == 1
        assert stubs.resolve("Landroid/net/wifi/WifiInfo;", "getFrequency", "()I", [JObject("Landroid/net/wifi/WifiInfo;", {})], True)[1] == 5180

        hm = JObject("Ljava/util/HashMap;", {"map": {stubs._mkey(JString("k")): JString("val1")}})
        assert stubs.resolve("Ljava/util/HashMap;", "containsValue", "(Ljava/lang/Object;)Z", [hm, JString("val1")], True)[1] == 1
        assert stubs.resolve("Ljava/util/HashMap;", "containsValue", "(Ljava/lang/Object;)Z", [hm, JString("miss")], True)[1] == 0

        vg = JObject("Landroid/view/ViewGroup;", {})
        assert stubs.resolve("Landroid/view/ViewGroup;", "getLayoutTransition", "()Landroid/animation/LayoutTransition;", [vg], True)[1] is None
        lt = JObject("Landroid/animation/LayoutTransition;", {})
        stubs.resolve("Landroid/view/ViewGroup;", "setLayoutTransition", "(Landroid/animation/LayoutTransition;)V", [vg, lt], True)
        assert stubs.resolve("Landroid/view/ViewGroup;", "getLayoutTransition", "()Landroid/animation/LayoutTransition;", [vg], True)[1] is lt
        assert stubs.resolve("Landroid/view/ViewGroup;", "focusableViewAvailable", "(Landroid/view/View;)V", [vg, v_act], True)[0]
        assert stubs.resolve("Landroid/view/View;", "setOnCreateContextMenuListener", "(Landroid/view/View$OnCreateContextMenuListener;)V", [v_act, None], True)[0]
        stubs.resolve("Landroid/view/View;", "setScrollContainer", "(Z)V", [v_act, 1], False)
        assert stubs.resolve("Landroid/view/View;", "isScrollContainer", "()Z", [v_act], False)[1] == 1

        parent_vn = ViewNode("LinearLayout", vid="dyn_parent")
        parent_jo = JObject("Landroid/widget/LinearLayout;", {"$view": parent_vn})
        parent_vn._jobj = parent_jo
        child_vn = ViewNode("TextView", vid="dyn_child", text="Item")
        child_jo = JObject("Landroid/widget/TextView;", {"$view": child_vn})
        child_vn._jobj = child_jo
        stubs.resolve("Landroid/view/ViewGroup;", "attachViewToParent", "(Landroid/view/View;ILandroid/view/ViewGroup$LayoutParams;)V", [parent_jo, child_jo, 0, None], False)
        assert len(parent_vn.children) == 1 and parent_vn.children[0] is child_vn
        stubs.resolve("Landroid/view/ViewGroup;", "detachViewFromParent", "(Landroid/view/View;)V", [parent_jo, child_jo], False)
        assert len(parent_vn.children) == 0


def test_view_measure_layout_virtual_dispatch_and_traversals():
    smali = """
.class public Ltest/DynListView;
.super Landroid/view/ViewGroup;

.field public attached:I

.method public constructor <init>(Landroid/content/Context;Landroid/util/AttributeSet;)V
    .locals 0
    invoke-direct {p0, p1, p2}, Landroid/view/ViewGroup;-><init>(Landroid/content/Context;Landroid/util/AttributeSet;)V
    return-void
.end method

.method public setAdapter(Ljava/lang/Object;)V
    .locals 0
    invoke-virtual {p0}, Landroid/view/View;->requestLayout()V
    return-void
.end method

.method public onAttachedToWindow()V
    .locals 1
    invoke-super {p0}, Landroid/view/ViewGroup;->onAttachedToWindow()V
    const/4 v0, 0x1
    iput v0, p0, Ltest/DynListView;->attached:I
    return-void
.end method

.method public onMeasure(II)V
    .locals 2
    const/16 v0, 0x168
    const/16 v1, 0x280
    invoke-virtual {p0, v0, v1}, Landroid/view/View;->setMeasuredDimension(II)V
    return-void
.end method

.method public onLayout(ZIIII)V
    .locals 3
    if-eqz p1, :done
    new-instance v0, Landroid/widget/TextView;
    const/4 v1, 0x0
    invoke-direct {v0, v1}, Landroid/widget/TextView;-><init>(Landroid/content/Context;)V
    const-string v2, "Row 1"
    invoke-virtual {v0, v2}, Landroid/widget/TextView;->setText(Ljava/lang/CharSequence;)V
    invoke-virtual {p0, v0}, Landroid/view/ViewGroup;->addView(Landroid/view/View;)V
    :done
    return-void
.end method
"""
    vm, stubs, tree, _net = _build_env()
    vm.class_provider = TextClassProvider(smali)
    vm.hook_gate_enabled = True

    root_vn = ViewNode("FrameLayout", vid="root")
    dyn_vn = ViewNode("DynListView", vid="dyn_list", props={"full_cls": "test.DynListView"})
    root_vn.add(dyn_vn)
    tree.set_root(root_vn)

    dyn_jo = JObject("Ltest/DynListView;", {"$view": dyn_vn})
    dyn_vn._jobj = dyn_jo
    ctx = JObject("Landroid/app/Activity;", {})
    vm.invoke("Ltest/DynListView;", "<init>", "(Landroid/content/Context;Landroid/util/AttributeSet;)V", [dyn_jo, ctx, None])
    vm.invoke_virtual(dyn_jo, "setAdapter", "(Ljava/lang/Object;)V", (dyn_jo, None))
    assert dyn_jo.fields.get("_layout_req") is True

    assert stubs._perform_view_traversals(vm) is True
    assert dyn_jo.fields.get("attached") == 1
    assert dyn_jo.fields.get("_m_w") == 360 and dyn_jo.fields.get("_m_h") == 640
    assert dyn_jo.fields.get("_layout_req") is False
    assert dyn_jo.fields.get("_laid_out") is True
    assert len(dyn_vn.children) == 1
    assert dyn_vn.children[0].text == "Row 1"

    # Zweiter Traversals-Lauf ohne requestLayout dupliziert keine Kinder
    assert stubs._perform_view_traversals(vm) is False
    assert len(dyn_vn.children) == 1


def test_view_get_id_res_id_and_xml_fragment_manager_mount():
    import os
    import tempfile
    from core.java.class_provider import StudioClassProvider
    from core.java.sqlite_prefs_bridge import install_sqlite_and_prefs_grundset

    smali_classes = {
        "androidx/fragment/app/FragmentActivity.smali": """
.class public Landroidx/fragment/app/FragmentActivity;
.super Landroid/app/Activity;
.field public fm:Landroidx/fragment/app/FragmentManager;
.method public constructor <init>()V
    .locals 0
    invoke-direct {p0}, Landroid/app/Activity;-><init>()V
    return-void
.end method
.method public getSupportFragmentManager()Landroidx/fragment/app/FragmentManager;
    .locals 1
    iget-object v0, p0, Landroidx/fragment/app/FragmentActivity;->fm:Landroidx/fragment/app/FragmentManager;
    return-object v0
.end method
""",
        "androidx/fragment/app/FragmentManager.smali": """
.class public Landroidx/fragment/app/FragmentManager;
.super Ljava/lang/Object;
.field public mHost:Ljava/lang/Object;
.field public lastFrag:Landroidx/fragment/app/Fragment;
.method public constructor <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method
.method public addFragment(Landroidx/fragment/app/Fragment;)Landroidx/fragment/app/FragmentStateManager;
    .locals 1
    iput-object p1, p0, Landroidx/fragment/app/FragmentManager;->lastFrag:Landroidx/fragment/app/Fragment;
    new-instance v0, Landroidx/fragment/app/FragmentStateManager;
    invoke-direct {v0, p1}, Landroidx/fragment/app/FragmentStateManager;-><init>(Landroidx/fragment/app/Fragment;)V
    return-object v0
.end method
.method public findFragmentById(I)Landroidx/fragment/app/Fragment;
    .locals 1
    iget-object v0, p0, Landroidx/fragment/app/FragmentManager;->lastFrag:Landroidx/fragment/app/Fragment;
    return-object v0
.end method
""",
        "androidx/fragment/app/FragmentStateManager.smali": """
.class public Landroidx/fragment/app/FragmentStateManager;
.super Ljava/lang/Object;
.field public frag:Landroidx/fragment/app/Fragment;
.method public constructor <init>(Landroidx/fragment/app/Fragment;)V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    iput-object p1, p0, Landroidx/fragment/app/FragmentStateManager;->frag:Landroidx/fragment/app/Fragment;
    return-void
.end method
.method public moveToExpectedState()V
    .locals 0
    return-void
.end method
.method public ensureInflatedView()V
    .locals 3
    new-instance v0, Landroid/widget/TextView;
    const/4 v1, 0x0
    invoke-direct {v0, v1}, Landroid/widget/TextView;-><init>(Landroid/content/Context;)V
    const-string v2, "Frag Content"
    invoke-virtual {v0, v2}, Landroid/widget/TextView;->setText(Ljava/lang/CharSequence;)V
    iget-object v1, p0, Landroidx/fragment/app/FragmentStateManager;->frag:Landroidx/fragment/app/Fragment;
    iput-object v0, v1, Landroidx/fragment/app/Fragment;->mView:Landroid/view/View;
    return-void
.end method
""",
        "test/SampleFragment.smali": """
.class public Ltest/SampleFragment;
.super Landroidx/fragment/app/Fragment;
.method public constructor <init>()V
    .locals 0
    invoke-direct {p0}, Landroidx/fragment/app/Fragment;-><init>()V
    return-void
.end method
""",
    }
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        for rel, body in smali_classes.items():
            fp = os.path.join(td, "smali", rel)
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            with open(fp, "w", encoding="utf-8") as f:
                f.write(body)
        os.makedirs(os.path.join(td, "res", "values"), exist_ok=True)
        os.makedirs(os.path.join(td, "res", "layout"), exist_ok=True)
        with open(os.path.join(td, "res", "values", "public.xml"), "w", encoding="utf-8") as f:
            f.write(
                '<resources>'
                '<public type="layout" name="act_frag" id="0x7f0d0001" />'
                '<public type="id" name="frag_slot" id="0x7f0a0042" />'
                '<public type="id" name="slot_root" id="0x7f0a0043" />'
                '</resources>'
            )
        with open(os.path.join(td, "res", "layout", "act_frag.xml"), "w", encoding="utf-8") as f:
            f.write(
                '<LinearLayout xmlns:android="http://schemas.android.com/apk/res/android" android:id="@id/slot_root">'
                '<fragment android:name="test.SampleFragment" android:id="@id/frag_slot" />'
                '</LinearLayout>'
            )

        vm = DalvikVM()
        stubs = AndroidStubs(vm=vm)
        vm.runtime = type("_RT", (), {
            "stubs": stubs,
            "resolve_invoke": lambda _s, cls, n, sig, a, virt: stubs.resolve(cls, n, sig, a, virt),
        })()
        vm.class_provider = StudioClassProvider(td)
        vm.hook_gate_enabled = True
        tree = install_view_stubs(stubs, app_root=td)
        install_sqlite_and_prefs_grundset(stubs)

        fm = JObject("Landroidx/fragment/app/FragmentManager;", {"mHost": JObject("Ljava/lang/Object;", {})})
        act = JObject("Landroidx/fragment/app/FragmentActivity;", {"fm": fm})
        stubs._current_activity = act

        stubs.resolve("Landroid/app/Activity;", "setContentView", "(I)V", [act, 0x7F0D0001], False)

        # FragmentManager hat SampleFragment registriert, mHost/mFragmentId gesetzt und View gemountet
        found = vm.invoke_virtual(fm, "findFragmentById", "(I)Landroidx/fragment/app/Fragment;", (fm, 0x7F0A0042))
        assert isinstance(found, JObject) and found.cls == "Ltest/SampleFragment;"
        assert found.fields.get("mHost") is fm.fields["mHost"]
        assert found.fields.get("mFragmentManager") is fm
        assert found.fields.get("mFragmentId") == 0x7F0A0042
        assert any(n.text == "Frag Content" for n in tree.nodes())

        # View.getId() liefert echte Resource-ID fuer XML-Nodes, -1 nur ohne ID
        root_jo = JObject("Landroid/widget/LinearLayout;", {"$view": tree.root})
        tree.root._jobj = root_jo
        assert stubs.resolve("Landroid/view/View;", "getId", "()I", [root_jo], False)[1] == 0x7F0A0043
        ch_jo = stubs.resolve("Landroid/view/ViewGroup;", "getChildAt", "(I)Landroid/view/View;", [root_jo, 0], False)[1]
        assert stubs.resolve("Landroid/view/View;", "getId", "()I", [ch_jo], False)[1] == 0x7F0A0042
        no_id_jo = JObject("Landroid/view/View;", {"$view": ViewNode("View", vid="anon")})
        assert stubs.resolve("Landroid/view/View;", "getId", "()I", [no_id_jo], False)[1] == -1

        # Ergaenzte AOSP-View/Gravity/SQLite-Basismethoden
        no_id_jo.fields["_min_w"] = 48
        no_id_jo.fields["_min_h"] = 32
        assert stubs.resolve("Landroid/view/View;", "getSuggestedMinimumWidth", "()I", [no_id_jo], False)[1] == 48
        assert stubs.resolve("Landroid/view/View;", "getSuggestedMinimumHeight", "()I", [no_id_jo], False)[1] == 32
        assert stubs.resolve("Landroid/view/View;", "onScrollChanged", "(IIII)V", [no_id_jo, 0, 10, 0, 0], False)[0]
        stubs.resolve("Landroid/view/View;", "setSaveEnabled", "(Z)V", [no_id_jo, 0], False)
        assert stubs.resolve("Landroid/view/View;", "isSaveEnabled", "()Z", [no_id_jo], False)[1] == 0

        r_in = JObject("Landroid/graphics/Rect;", {"left": 10, "top": 20, "right": 100, "bottom": 200})
        r_out = JObject("Landroid/graphics/Rect;", {"left": 0, "top": 0, "right": 0, "bottom": 0})
        assert stubs.resolve("Landroid/view/Gravity;", "apply", "(IIILandroid/graphics/Rect;Landroid/graphics/Rect;)V", [0, 50, 30, r_in, r_out], True)[0]
        assert r_out.fields["left"] == 10 and r_out.fields["right"] == 60

        helper = JObject("Landroid/database/sqlite/SQLiteOpenHelper;", {})
        assert stubs.resolve("Landroid/database/sqlite/SQLiteOpenHelper;", "onOpen", "(Landroid/database/sqlite/SQLiteDatabase;)V", [helper, None], False)[0]


def test_appcompat_full_height_viewpager_active_page_and_stubs():
    from core.java.view_tree import paint_commands

    vm, stubs, tree, _net = _build_env()

    # Synthetischer AppCompat-Baum: FitWindowsLinearLayout -> [ViewStubCompat, merge -> ContentFrameLayout -> ConstraintLayout]
    root = ViewNode("FitWindowsLinearLayout", vid="action_bar_root", props={"xml_h_mode": "match"})
    stub = ViewNode("ViewStubCompat", vid="action_mode_bar_stub", props={"xml_h_mode": "wrap"})
    mrg = ViewNode("merge")
    content = ViewNode("ContentFrameLayout", vid="content", props={"xml_h_mode": "match"})
    screen_cl = ViewNode("ConstraintLayout", vid="screen_container", props={"xml_h_mode": "match"})
    frag_cl = ViewNode("ConstraintLayout", props={"xml_h_mode": "match"})

    carousel_holder = ViewNode(
        "FrameLayout",
        vid="carousel_fragment_holder",
        props={"xml_h_mode": "zero", "$cl_top_parent": True, "$cl_bot_parent": True},
    )
    carousel_root = ViewNode("ConstraintLayout", vid="root", props={"xml_h_mode": "match"})
    pager = ViewNode("DisableableViewPager", vid="pager", props={"xml_h_mode": "match"})
    pager._jobj = JObject("Landroidx/viewpager/widget/ViewPager;", {"$view": pager, "mCurItem": 0})
    page0 = ViewNode("RelativeLayout", props={"xml_h_mode": "match"})
    page0.add(ViewNode("TextView", vid="title_view", text="Page A"))
    page1 = ViewNode("RelativeLayout", props={"xml_h_mode": "match"})
    page1.add(ViewNode("TextView", vid="title_view", text="Page B"))
    pager.add(page0)
    pager.add(page1)

    ind_holder = ViewNode("RelativeLayout", vid="indicator_holder", props={"xml_h_mode": "wrap", "$cl_bot_parent": True})
    dots = [
        ViewNode("ImageView", props={"drawable": {"kind": "shape", "shape": "oval", "fill": "#ffffff"}})
        for _ in range(3)
    ]
    for d in dots:
        ind_holder.add(d)

    carousel_root.add(pager)
    carousel_root.add(ind_holder)
    carousel_holder.add(carousel_root)

    overlay_cl = ViewNode("ConstraintLayout", vid="constraint_layout", props={"xml_h_mode": "match"})
    login_tv = ViewNode("TextView", vid="log_in_text_button", text="Log in", props={"$cl_bot_parent": True})
    overlay_cl.add(login_tv)

    frag_cl.add(carousel_holder)
    frag_cl.add(overlay_cl)
    screen_cl.add(frag_cl)
    content.add(screen_cl)
    mrg.add(content)
    root.add(stub)
    root.add(mrg)

    tree.set_root(root)
    cmds0 = paint_commands(tree)
    texts0 = [c.get("text") for c in cmds0 if c.get("op") == "text"]

    assert root.bounds[3] >= tree.height
    assert carousel_holder.bounds[3] >= tree.height
    assert overlay_cl.bounds[3] >= tree.height
    assert "Page A" in texts0 and "Page B" not in texts0
    assert "Log in" in texts0
    assert all(d.bounds[3] <= 18 for d in dots)

    # Aktive ViewPager-Seite auf 1 umschalten
    pager._jobj.fields["mCurItem"] = 1
    tree.touch()
    cmds1 = paint_commands(tree)
    texts1 = [c.get("text") for c in cmds1 if c.get("op") == "text"]
    assert "Page B" in texts1 and "Page A" not in texts1

    # 8 ergaenzte generische AOSP-/JDK-Stubs
    vg = JObject("Landroid/view/ViewGroup;", {})
    assert stubs.resolve("Landroid/view/ViewGroup;", "setChildrenDrawingOrderEnabled", "(Z)V", [vg, 1], False)[0]
    assert stubs.resolve("Landroid/view/ViewGroup;", "isChildrenDrawingOrderEnabled", "()Z", [vg], False)[1] == 1
    assert stubs.resolve("Landroid/os/ext/SdkExtensions;", "getExtensionVersion", "(I)I", [30], True)[1] == 10
    assert stubs.resolve("Landroid/view/View;", "awakenScrollBars", "()Z", [JObject("Landroid/view/View;", {})], False)[1] == 0

    rllp = JObject("Landroid/widget/RelativeLayout$LayoutParams;", {})
    assert stubs.resolve("Landroid/widget/RelativeLayout$LayoutParams;", "addRule", "(I)V", [rllp, 12], False)[0]
    assert stubs.resolve("Landroid/widget/RelativeLayout$LayoutParams;", "getRule", "(I)I", [rllp, 12], False)[1] == -1

    nf = stubs.resolve("Ljava/text/NumberFormat;", "getNumberInstance", "(Ljava/util/Locale;)Ljava/text/NumberFormat;", [None], True)[1]
    assert isinstance(nf, JObject)
    formatted = stubs.resolve("Ljava/text/Format;", "format", "(Ljava/lang/Object;)Ljava/lang/String;", [nf, JObject("Ljava/lang/Integer;", {"value": 42})], False)[1]
    assert isinstance(formatted, JString) and formatted.text == "42"

    vpa = JObject("Landroid/view/ViewPropertyAnimator;", {})
    r_cb = JObject("Ljava/lang/Runnable;", {})
    assert stubs.resolve("Landroid/view/ViewPropertyAnimator;", "withStartAction", "(Ljava/lang/Runnable;)Landroid/view/ViewPropertyAnimator;", [vpa, r_cb], False)[1] is vpa
    assert vpa.fields.get("_start_action") is r_cb

    lay = JObject("Landroid/text/StaticLayout;", {"_lines": [("Hello", 44.5)]})
    assert abs(stubs.resolve("Landroid/text/Layout;", "getLineWidth", "(I)F", [lay, 0], False)[1] - 44.5) < 1e-4


def test_pkg1_pkg2_attributeset_theme_font_and_viewtree_owners():
    import os
    import tempfile
    from core.java.dalvik import MethodDef
    from core.java.layout_inflater import inflate_res
    from core.java.objects import JArray

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        res_v = os.path.join(td, "res", "values")
        res_f = os.path.join(td, "res", "font")
        res_l = os.path.join(td, "res", "layout")
        os.makedirs(res_v, exist_ok=True)
        os.makedirs(res_f, exist_ok=True)
        os.makedirs(res_l, exist_ok=True)

        with open(os.path.join(res_f, "inter_regular.ttf"), "wb") as f:
            f.write(b"\x00\x01\x00\x00font")
        with open(os.path.join(res_v, "public.xml"), "w", encoding="utf-8") as f:
            f.write(
                "<resources>"
                "<public type='id' name='view_tree_lifecycle_owner' id='0x7f0a0001'/>"
                "<public type='id' name='view_tree_saved_state_registry_owner' id='0x7f0a0002'/>"
                "<public type='id' name='view_tree_view_model_store_owner' id='0x7f0a0003'/>"
                "<public type='id' name='custom_box' id='0x7f0a0004'/>"
                "<public type='attr' name='colorPrimary' id='0x7f040001'/>"
                "<public type='attr' name='isMaterialTheme' id='0x7f040002'/>"
                "<public type='attr' name='customCount' id='0x7f040003'/>"
                "<public type='attr' name='customLabel' id='0x7f040004'/>"
                "<public type='color' name='brand_blue' id='0x7f060001'/>"
                "<public type='font' name='inter_regular' id='0x7f090001'/>"
                "<public type='layout' name='merged_part' id='0x7f0d0001'/>"
                "<public type='layout' name='act_main' id='0x7f0d0002'/>"
                "</resources>"
            )
        with open(os.path.join(res_v, "colors.xml"), "w", encoding="utf-8") as f:
            f.write("<resources><color name='brand_blue'>#112233</color></resources>")
        with open(os.path.join(res_v, "styles.xml"), "w", encoding="utf-8") as f:
            f.write(
                "<resources>"
                "<style name='AppTheme'>"
                "<item name='colorPrimary'>@color/brand_blue</item>"
                "<item name='isMaterialTheme'>true</item>"
                "</style>"
                "</resources>"
            )
        with open(os.path.join(res_l, "merged_part.xml"), "w", encoding="utf-8") as f:
            f.write("<merge xmlns:android='http://schemas.android.com/apk/res/android'><TextView android:id='@+id/inner_tv' android:text='FromMerge'/></merge>")
        with open(os.path.join(res_l, "act_main.xml"), "w", encoding="utf-8") as f:
            f.write(
                "<LinearLayout xmlns:android='http://schemas.android.com/apk/res/android' "
                "xmlns:app='http://schemas.android.com/apk/res-auto'>"
                "<com.demo.CustomBox android:id='@+id/custom_box' app:customCount='7' app:customLabel='HelloAttr'/>"
                "<include layout='@layout/merged_part'/>"
                "</LinearLayout>"
            )

        vm, stubs, tree, _net = _build_env(app_root=td)

        # Custom View + AttachStateChangeListener im Dalvik-VM pruefen
        seen_attach = []
        vm.register(MethodDef("Lcom/demo/CustomBox;", "<init>", "(Landroid/content/Context;Landroid/util/AttributeSet;)V", [
            ("invoke-static", (2,), "Lcom/demo/CustomBox;", "recordInit", "(Landroid/util/AttributeSet;)V"),
            ("return-void",),
        ], 3, 3))
        recorded_attrs = []
        stubs.register("Lcom/demo/CustomBox;", "recordInit", "(Landroid/util/AttributeSet;)V",
                       lambda a: recorded_attrs.append(a[0]))

        lst_cls = "Lcom/demo/MyAttachListener;"
        vm.register(MethodDef(lst_cls, "onViewAttachedToWindow", "(Landroid/view/View;)V", [
            ("invoke-static", (1,), lst_cls, "onHit", "(Landroid/view/View;)V"),
            ("return-void",),
        ], 2, 2))
        stubs.register(lst_cls, "onHit", "(Landroid/view/View;)V", lambda a: seen_attach.append(a[0]))

        act = JObject("Landroid/app/Activity;", {})
        stubs._current_activity = act
        win = stubs.resolve("Landroid/app/Activity;", "getWindow", "()Landroid/view/Window;", [act], True)[1]
        decor = stubs.resolve("Landroid/view/Window;", "getDecorView", "()Landroid/view/View;", [win], True)[1]

        # <merge> wird beim Inflaten direkt ausgepackt
        infl = inflate_res(td, 0x7F0D0002)
        assert infl is not None
        assert [c.cls for c in infl.children] == ["CustomBox", "TextView"]
        assert infl.children[1].text == "FromMerge"

        # setContentView ruft CustomBox.<init>(Context, AttributeSet) + setzt ViewTree*Owner-Tags
        stubs.resolve("Landroid/app/Activity;", "setContentView", "(I)V", [act, 0x7F0D0002], True)
        assert len(recorded_attrs) == 1
        aset = recorded_attrs[0]
        assert stubs.resolve("Landroid/util/AttributeSet;", "getAttributeValue", "(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;",
                             [aset, JString("http://schemas.android.com/apk/res-auto"), JString("customLabel")], True)[1].text == "HelloAttr"
        ta = stubs.resolve("Landroid/content/Context;", "obtainStyledAttributes",
                           "(Landroid/util/AttributeSet;[III)Landroid/content/res/TypedArray;",
                           [act, aset, JArray("[I", [0x7F040003, 0x7F040004, 0x7F040001]), 0, 0], True)[1]
        assert stubs.resolve("Landroid/content/res/TypedArray;", "getInt", "(II)I", [ta, 0, -1], True)[1] == 7
        assert stubs.resolve("Landroid/content/res/TypedArray;", "getString", "(I)Ljava/lang/String;", [ta, 1], True)[1].text == "HelloAttr"
        assert stubs.resolve("Landroid/content/res/TypedArray;", "hasValue", "(I)Z", [ta, 2], True)[1] == 1

        # Theme.resolveAttribute + Resources.getValue fuer Fonts
        tv = JObject("Landroid/util/TypedValue;", {})
        thm = stubs.resolve("Landroid/content/res/Resources;", "newTheme", "()Landroid/content/res/Resources$Theme;",
                            [JObject("Landroid/content/res/Resources;", {})], True)[1]
        assert stubs.resolve("Landroid/content/res/Resources$Theme;", "resolveAttribute", "(ILandroid/util/TypedValue;Z)Z",
                             [thm, 0x7F040002, tv, 1], True)[1] == 1
        assert tv.fields["type"] == 18 and tv.fields["data"] == 1
        stubs.resolve("Landroid/content/res/Resources;", "getValue", "(ILandroid/util/TypedValue;Z)V",
                      [JObject("Landroid/content/res/Resources;", {}), 0x7F090001, tv, 1], True)
        assert tv.fields["string"].text.endswith("res/font/inter_regular.ttf")

        # Package 2: ViewTreeLifecycleOwner + SavedState + ViewModelStore auf DecorView & root + getParent + attach
        for owner_tid in (0x7F0A0001, 0x7F0A0002, 0x7F0A0003):
            assert stubs.resolve("Landroid/view/View;", "getTag", "(I)Ljava/lang/Object;", [decor, owner_tid], True)[1] is act
        root_v = stubs.resolve("Landroid/app/Activity;", "findViewById", "(I)Landroid/view/View;", [act, 0x7F0A0004], True)[1]
        assert isinstance(root_v, JObject)
        assert stubs.resolve("Landroid/view/View;", "isAttachedToWindow", "()Z", [root_v], True)[1] == 1
        p1 = stubs.resolve("Landroid/view/View;", "getParent", "()Landroid/view/ViewParent;", [root_v], True)[1]
        assert isinstance(p1, JObject)
        p2 = stubs.resolve("Landroid/view/View;", "getParent", "()Landroid/view/ViewParent;", [p1], True)[1]
        assert p2 is decor
        assert stubs.resolve("Landroid/view/View;", "getTag", "(I)Ljava/lang/Object;", [p1, 0x7F0A0001], True)[1] is act
        dyn_child = JObject("Landroid/view/View;", {"$view": ViewNode("TextView", vid="dyn_tv")})
        dyn_child.fields["$view"]._jobj = dyn_child
        lst_obj = JObject(lst_cls, {})
        stubs.resolve("Landroid/view/View;", "addOnAttachStateChangeListener", "(Landroid/view/View$OnAttachStateChangeListener;)V", [dyn_child, lst_obj], True)
        stubs.resolve("Landroid/view/ViewGroup;", "addView", "(Landroid/view/View;)V", [p1, dyn_child], True)
        assert len(seen_attach) >= 1 and seen_attach[-1] is dyn_child


def test_pkg4_pkg5_jdk8_nio_ipc_deviations_and_dalvik_opt():
    from core.java.dalvik import DalvikException, MethodDef
    from core.java.deviation_journal import DeviationJournal, classify_deviation
    from core.java.ipc_oauth_g10 import install_g10_stubs
    from core.java.objects import JArray
    from core.java.sqlite_prefs_bridge import install_sqlite_and_prefs_grundset

    vm, stubs, _tree, net = _build_env()
    install_g10_stubs(stubs)
    install_sqlite_and_prefs_grundset(stubs)

    # Optional & Stream + Collectors
    opt = stubs.resolve("Ljava/util/Optional;", "ofNullable", "(Ljava/lang/Object;)Ljava/util/Optional;", [JString("abc")], True)[1]
    assert stubs.resolve("Ljava/util/Optional;", "isPresent", "()Z", [opt], True)[1] == 1
    assert stubs.resolve("Ljava/util/Optional;", "get", "()Ljava/lang/Object;", [opt], True)[1].text == "abc"
    emp = stubs.resolve("Ljava/util/Optional;", "empty", "()Ljava/util/Optional;", [], False)[1]
    assert stubs.resolve("Ljava/util/Optional;", "orElse", "(Ljava/lang/Object;)Ljava/lang/Object;", [emp, JString("fb")], True)[1].text == "fb"

    lst = JObject("Ljava/util/ArrayList;", {"__items": [JString("a"), JString("b"), JString("a")]})
    strm = stubs.resolve("Ljava/util/List;", "stream", "()Ljava/util/stream/Stream;", [lst], True)[1]
    dst_s = stubs.resolve("Ljava/util/stream/Stream;", "distinct", "()Ljava/util/stream/Stream;", [strm], True)[1]
    j_col = stubs.resolve("Ljava/util/stream/Collectors;", "joining", "(Ljava/lang/CharSequence;)Ljava/util/stream/Collector;", [JString(",")], False)[1]
    joined = stubs.resolve("Ljava/util/stream/Stream;", "collect", "(Ljava/util/stream/Collector;)Ljava/lang/Object;", [dst_s, j_col], True)[1]
    assert joined.text == "a,b"
    is_r = stubs.resolve("Ljava/util/stream/IntStream;", "rangeClosed", "(II)Ljava/util/stream/IntStream;", [1, 4], False)[1]
    assert stubs.resolve("Ljava/util/stream/IntStream;", "sum", "()I", [is_r], True)[1] == 10

    # NIO SocketChannel (offline gate throws ConnectException + records NetLog) + Selector + SelectionKey
    sc = stubs.resolve("Ljava/nio/channels/SocketChannel;", "open", "()Ljava/nio/channels/SocketChannel;", [], False)[1]
    isa = JObject("Ljava/net/InetSocketAddress;", {"$host": "127.0.0.1", "$port": 8080})
    with pytest.raises(DalvikException):
        stubs.resolve("Ljava/nio/channels/SocketChannel;", "connect", "(Ljava/net/SocketAddress;)Z", [sc, isa], True)
    sel = stubs.resolve("Ljava/nio/channels/Selector;", "open", "()Ljava/nio/channels/Selector;", [], False)[1]
    sk = stubs.resolve("Ljava/nio/channels/SocketChannel;", "register", "(Ljava/nio/channels/Selector;I)Ljava/nio/channels/SelectionKey;", [sc, sel, 1], True)[1]
    assert stubs.resolve("Ljava/nio/channels/Selector;", "select", "()I", [sel], True)[1] == 1
    assert stubs.resolve("Ljava/nio/channels/SelectionKey;", "isReadable", "()Z", [sk], True)[1] == 1
    assert any(r["req"].url == "tcp://127.0.0.1:8080" for r in net.entries)

    # bindService -> onCreate -> onBind -> ServiceConnection.onServiceConnected
    svc_cls = "Lcom/demo/BoundService;"
    conn_cls = "Lcom/demo/MySvcConn;"
    bound_events = []
    vm.register(MethodDef(svc_cls, "<init>", "()V", [("return-void",)], 1, 1))
    vm.register(MethodDef(svc_cls, "onCreate", "()V", [("return-void",)], 1, 1))
    vm.register(MethodDef(svc_cls, "onBind", "(Landroid/content/Intent;)Landroid/os/IBinder;", [
        ("new-instance", 0, "Landroid/os/Binder;"),
        ("return-object", 0),
    ], 2, 2))
    vm.register(MethodDef(conn_cls, "onServiceConnected", "(Landroid/content/ComponentName;Landroid/os/IBinder;)V", [
        ("invoke-static", (1, 2), conn_cls, "hit", "(Landroid/content/ComponentName;Landroid/os/IBinder;)V"),
        ("return-void",),
    ], 3, 3))
    vm.register(MethodDef(conn_cls, "onServiceDisconnected", "(Landroid/content/ComponentName;)V", [("return-void",)], 2, 2))
    stubs.register(conn_cls, "hit", "(Landroid/content/ComponentName;Landroid/os/IBinder;)V", lambda a: bound_events.append(a))

    ctx = JObject("Landroid/content/Context;", {})
    it = JObject("Landroid/content/Intent;", {"$target": svc_cls})
    conn = JObject(conn_cls, {})
    assert stubs.resolve("Landroid/content/Context;", "bindService", "(Landroid/content/Intent;Landroid/content/ServiceConnection;I)Z", [ctx, it, conn, 1], True)[1] == 1
    assert len(bound_events) == 1
    stubs.resolve("Landroid/content/Context;", "unbindService", "(Landroid/content/ServiceConnection;)V", [ctx, conn], True)

    # BiometricManager, MediaStore, AndroidKeyStore
    bm = stubs.resolve("Landroidx/biometric/BiometricManager;", "from", "(Landroid/content/Context;)Landroidx/biometric/BiometricManager;", [ctx], False)[1]
    assert stubs.resolve("Landroidx/biometric/BiometricManager;", "canAuthenticate", "(I)I", [bm, 255], True)[1] in (0, 11)
    bm_plat = stubs.resolve("Landroid/hardware/biometrics/BiometricManager;", "from", "(Landroid/content/Context;)Landroid/hardware/biometrics/BiometricManager;", [ctx], False)[1]
    assert stubs.resolve("Landroid/hardware/biometrics/BiometricManager;", "canAuthenticate", "(I)I", [bm_plat, 255], True)[1] == 11
    ms_u = stubs.resolve("Landroid/provider/MediaStore$Images$Media;", "getContentUri", "(Ljava/lang/String;)Landroid/net/Uri;", [JString("external")], False)[1]
    assert ms_u.fields["$uri"] == "content://media/external/images/media"
    ks1 = stubs.resolve("Ljava/security/KeyStore;", "getInstance", "(Ljava/lang/String;)Ljava/security/KeyStore;", [JString("AndroidKeyStore")], False)[1]
    kobj = JObject("Ljavax/crypto/SecretKey;", {"_tag": "k1"})
    stubs.resolve("Ljava/security/KeyStore;", "setKeyEntry", "(Ljava/lang/String;Ljava/security/Key;[C[Ljava/security/cert/Certificate;)V", [ks1, JString("alias1"), kobj, None, None], True)
    ks2 = stubs.resolve("Ljava/security/KeyStore;", "getInstance", "(Ljava/lang/String;)Ljava/security/KeyStore;", [JString("AndroidKeyStore")], False)[1]
    assert stubs.resolve("Ljava/security/KeyStore;", "getKey", "(Ljava/lang/String;[C)Ljava/security/Key;", [ks2, JString("alias1"), None], True)[1] is kobj

    # Package 5: DeviationJournal classification + Dalvik _OP_CODE hotpath loop
    jnl = DeviationJournal()
    jnl.record("missing_stub", "Landroid/view/Foo;->bar()V", "", 10)
    jnl.record("lenient_vm", "Lcom/google/firebase/FirebaseApp;->c()Lcom/google/firebase/FirebaseApp;", "NPE", 20)
    jnl.record("hook_intercept", "Landroidx/lifecycle/X;->y()V", "Landroidx/lifecycle/", 30)
    assert classify_deviation("missing_stub", "Landroid/view/Foo;->bar()V") == "blocker"
    assert classify_deviation("lenient_vm", "Lcom/google/firebase/FirebaseApp;->c()Lcom/google/firebase/FirebaseApp;") == "sdk_noise"
    assert classify_deviation("hook_intercept", "Landroidx/lifecycle/X;->y()V") == "info"
    assert jnl.summary()["by_tier"] == {"blocker": 1, "sdk_noise": 1, "info": 1}

    vm.register(MethodDef("Lcom/demo/Loop;", "sumTo", "(I)I", [
        ("const/4", 0, 0),
        ("const/4", 1, 0),
        ("if-ge", 1, 2, 6),
        ("add-int/2addr", 0, 1),
        ("add-int/lit8", 1, 1, 1),
        ("goto", 2),
        ("return", 0),
    ], 3, 1, static=True))
    assert vm.invoke("Lcom/demo/Loop;", "sumTo", "(I)I", (6,)) == 15








