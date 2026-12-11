# -*- coding: utf-8 -*-
"""Generische Regressionstests fuer POSIX opendir/fgets (_OsState), Intent.setComponent/ComponentName,
AssetManager.list (VFS 2.0), FragmentManager (platform vs. androidx), OnBackPressedDispatcher
und Z-Stack-Button-Anordnung im ConstraintLayout.
"""
from __future__ import annotations

import os
from core.java.asset_bridge import install_asset_stubs
from core.java.dalvik import DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.objects import JObject, JString
from core.java.sdk_breadth_g15 import install_g15_stubs
from core.java.view_tree import ViewNode, ViewTree, install_view_stubs
from core.native.vfs import VFS
from core.native.libc_stubs import install_libc_stubs
from services.native_emu_service import NativeEmuService
from services.native_ffi_service import NativeFfiService
from services.native_os_service import NativeOsService


def test_libc_opendir_and_fgets_with_native_os_service():
    svc = NativeEmuService(publish=False)
    eng = svc.new_engine(backend="arm64mini")
    ffi_svc = NativeFfiService(publish=False)
    os_svc = NativeOsService(publish=False)
    os_svc.attach_env(eng)
    os_svc.install(eng)
    install_libc_stubs(eng, ffi_svc)

    fs = VFS.from_state(eng._os)
    eng._os.fs = fs
    fs.add_dir("/data/sample")
    fs.add_file("/data/sample/alpha.txt", b"hello\nworld\n")
    fs.add_dir("/data/sample/sub")

    _M64 = (1 << 64) - 1
    fns = eng._ffi.handlers

    def _call(name, *args):
        for i, v in enumerate(args):
            eng.cpu.x[i] = v
        return fns[name](eng.cpu, ffi_svc)

    # opendir("/data/sample")
    p_dir = 0x510000
    eng.mem.map(p_dir, 0x1000)
    eng.mem.write(p_dir, b"/data/sample\x00")
    dp = _call("opendir", p_dir)
    assert dp != 0

    seen = []
    for _ in range(10):
        ent = _call("readdir", dp)
        if ent == 0:
            break
        raw = eng.mem.read(ent + 19, 64)
        seen.append(raw.split(b"\x00", 1)[0].decode("utf-8"))
    assert seen == [".", "..", "alpha.txt", "sub"]
    assert _call("closedir", dp) == 0

    # fopen + fgets
    p_file = p_dir + 0x100
    p_mode = p_dir + 0x180
    p_buf = p_dir + 0x200
    eng.mem.write(p_file, b"/data/sample/alpha.txt\x00")
    eng.mem.write(p_mode, b"r\x00")
    fp = _call("fopen", p_file, p_mode)
    assert fp != 0

    line_ptr = _call("fgets", p_buf, 32, fp)
    assert (line_ptr & _M64) == (p_buf & _M64)
    assert eng.mem.read(p_buf, 16).split(b"\x00", 1)[0] == b"hello\n"
    assert _call("fclose", fp) == 0


def test_intent_set_component_syncs_target_with_and_without_g15():
    for with_g15 in (False, True):
        vm = DalvikVM()
        stubs = AndroidStubs(vm=vm)
        install_view_stubs(stubs)
        if with_g15:
            install_g15_stubs(stubs)

        cn = JObject("Landroid/content/ComponentName;", {})
        ok, _ = stubs.resolve(
            "Landroid/content/ComponentName;",
            "<init>",
            "(Ljava/lang/String;Ljava/lang/String;)V",
            [cn, JString("com.example.app"), JString(".ui.NextActivity")],
            False,
        )
        assert ok
        assert cn.fields.get("cls") == "com.example.app.ui.NextActivity"

        intent = JObject("Landroid/content/Intent;", {})
        stubs.resolve("Landroid/content/Intent;", "<init>", "()V", [intent], False)
        ok_sc, _ = stubs.resolve(
            "Landroid/content/Intent;",
            "setComponent",
            "(Landroid/content/ComponentName;)Landroid/content/Intent;",
            [intent, cn],
            True,
        )
        assert ok_sc
        assert intent.fields.get("$target") == "com.example.app.ui.NextActivity"

        act = JObject("Landroid/app/Activity;", {})
        stubs.resolve(
            "Landroid/app/Activity;",
            "startActivity",
            "(Landroid/content/Intent;Landroid/os/Bundle;)V",
            [act, intent, None],
            True,
        )
        assert stubs._pending_nav_target == "com.example.app.ui.NextActivity"


def test_asset_manager_list_returns_direct_children_with_vfs2():
    svc = NativeEmuService(publish=False)
    eng = svc.new_engine(backend="arm64mini")
    os_svc = NativeOsService(publish=False)
    os_svc.attach_env(eng)
    os_svc.install(eng)
    fs = VFS.from_state(eng._os)
    eng._os.fs = fs
    fs.add_file("/data/app/assets/bundle/common/1.0/common.bundle", b"JS")
    fs.add_file("/data/app/assets/bundle/common/1.0/assets/icon.png", b"PNG")

    stubs = AndroidStubs()
    install_asset_stubs(stubs, eng=eng)
    stubs.vfs.mount("bundle/common/1.0/common.bundle", b"JS")

    ok, arr = stubs.resolve(
        "Landroid/content/res/AssetManager;",
        "list",
        "(Ljava/lang/String;)[Ljava/lang/String;",
        [JObject("Landroid/content/res/AssetManager;"), JString("bundle/common")],
        True,
    )
    assert ok
    assert [s.text for s in arr.data] == ["1.0"]


def test_platform_fragment_manager_and_obfuscated_back_dispatcher():
    from core.java.class_provider import TextClassProvider

    smali = """
.class public Ltest/HostActivity;
.super Landroidx/appcompat/app/AppCompatActivity;

.method public constructor <init>()V
    .locals 0
    invoke-direct {p0}, Landroidx/appcompat/app/AppCompatActivity;-><init>()V
    return-void
.end method

.method public probePlatformFm()Z
    .locals 2
    invoke-virtual {p0}, Landroid/app/Activity;->getFragmentManager()Landroid/app/FragmentManager;
    move-result-object v0
    invoke-virtual {v0}, Landroid/app/FragmentManager;->beginTransaction()Landroid/app/FragmentTransaction;
    move-result-object v1
    invoke-virtual {v0}, Landroid/app/FragmentManager;->executePendingTransactions()Z
    move-result v0
    return v0
.end method

.method public getPlatformFm()Landroid/app/FragmentManager;
    .locals 1
    invoke-virtual {p0}, Landroid/app/Activity;->getFragmentManager()Landroid/app/FragmentManager;
    move-result-object v0
    return-object v0
.end method

.method public getSupportFm()Landroidx/fragment/app/FragmentManager;
    .locals 1
    invoke-virtual {p0}, Landroidx/fragment/app/FragmentActivity;->getSupportFragmentManager()Landroidx/fragment/app/FragmentManager;
    move-result-object v0
    return-object v0
.end method

.method public registerBack(Landroidx/activity/OnBackPressedCallback;)Ljava/lang/Object;
    .locals 1
    invoke-virtual {p0}, Landroidx/activity/ComponentActivity;->getOnBackPressedDispatcher()Landroidx/activity/OnBackPressedDispatcher;
    move-result-object v0
    invoke-virtual {v0, p0, p1}, Landroidx/activity/OnBackPressedDispatcher;->i(Landroidx/lifecycle/LifecycleOwner;Landroidx/activity/OnBackPressedCallback;)V
    return-object v0
.end method
"""
    vm = DalvikVM()
    vm.class_provider = TextClassProvider(smali)
    stubs = AndroidStubs(vm=vm)
    vm.runtime = type("_RT", (), {
        "stubs": stubs,
        "resolve_invoke": lambda _s, cls, n, sig, a, virt: stubs.resolve(cls, n, sig, a, virt),
    })()
    install_view_stubs(stubs)

    act = JObject("Ltest/HostActivity;", {})
    stubs._current_activity = act
    vm.invoke("Ltest/HostActivity;", "<init>", "()V", [act])

    fm = vm.invoke("Ltest/HostActivity;", "getPlatformFm", "()Landroid/app/FragmentManager;", [act])
    assert isinstance(fm, JObject)
    assert fm.cls == "Landroid/app/FragmentManager;"
    assert fm.fields.get("$synth_fm") is True
    assert fm.fields.get("_is_platform_fm") is True
    assert vm.invoke("Ltest/HostActivity;", "probePlatformFm", "()Z", [act]) in (0, 1)

    sfm = vm.invoke("Ltest/HostActivity;", "getSupportFm", "()Landroidx/fragment/app/FragmentManager;", [act])
    assert isinstance(sfm, JObject) and sfm is not fm
    assert sfm.cls == "Landroidx/fragment/app/FragmentManager;"

    cb = JObject("Landroidx/activity/OnBackPressedCallback;", {"$enabled": True})
    vm.invoke("Ltest/HostActivity;", "registerBack", "(Landroidx/activity/OnBackPressedCallback;)Ljava/lang/Object;", [act, cb])
    assert cb in act.fields.get("_back_callbacks", [])


def test_zstack_constraintlayout_bottom_buttons_do_not_overlap():
    tree = ViewTree()
    root = ViewNode(cls="ConstraintLayout", props={"xml_w_mode": "match", "xml_h_mode": "match"})
    bg = ViewNode(cls="VideoView", props={"xml_w_mode": "match", "xml_h_mode": "match", "$cl_top_parent": True, "$cl_bot_parent": True})
    btn_login = ViewNode(cls="TextView", text="Sign In", clickable=True, props={"$cl_bot_parent": True})
    btn_create = ViewNode(cls="TextView", text="Create Account", clickable=True, props={"$cl_bot_parent": True})
    root.add(bg)
    root.add(btn_login)
    root.add(btn_create)
    tree.root = root
    tree.layout()

    assert btn_login.bounds is not None and btn_create.bounds is not None
    y_login, h_login = btn_login.bounds[1], btn_login.bounds[3]
    y_create, h_create = btn_create.bounds[1], btn_create.bounds[3]
    assert h_login > 0 and h_create > 0
    assert y_login < y_create
    assert y_login + h_login <= y_create


def test_videoview_and_notification_manager_cancel_all():
    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    install_view_stubs(stubs)
    install_g15_stubs(stubs)

    vv = JObject("Landroid/widget/VideoView;", {})
    uri = JObject("Landroid/net/Uri;", {"$uri": "android.resource://com.example.app/1"})
    ok, _ = stubs.resolve("Landroid/widget/VideoView;", "setVideoURI", "(Landroid/net/Uri;)V", [vv, uri], True)
    assert ok and vv.fields.get("_video_uri") is uri
    stubs.resolve("Landroid/widget/VideoView;", "start", "()V", [vv], True)
    assert stubs.resolve("Landroid/widget/VideoView;", "isPlaying", "()Z", [vv], True)[1] == 1
    stubs.resolve("Landroid/widget/VideoView;", "seekTo", "(I)V", [vv, 1500], True)
    assert stubs.resolve("Landroid/widget/VideoView;", "getCurrentPosition", "()I", [vv], True)[1] == 1500

    stubs._notifications = {1: {"id": 1}}
    nm = JObject("Landroid/app/NotificationManager;", {})
    ok_nm, _ = stubs.resolve("Landroid/app/NotificationManager;", "cancelAll", "()V", [nm], True)
    assert ok_nm and stubs._notifications == {}
