# -*- coding: utf-8 -*-
"""Tests fuer Block 1: Kooperativer ARM64-Thread-Scheduler, Java-GLES20/GLSurfaceView, Vulkan-Bridge & WebView JS."""
from __future__ import annotations

import io
import struct

import pytest
from PIL import Image

from core.java import smali as _sm
from core.java.dalvik import DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.lifecycle import _StubRuntime
from core.java.objects import JObject, JString
from core.java.opengl_java_bridge import install_opengl_java_stubs
from core.java.view_breadth_g16 import install_g16_stubs
from core.java.view_tree import ViewNode, install_view_stubs, paint_commands
from core.java.webview_bridge import PlaywrightWebViewBackend, eval_webview_js, set_cookie
from core.native import iface
from core.native.engine_arm64 import Arm64Engine
from core.native.libc_stubs import install_libc_stubs
from core.native.vulkan_host_bridge import discover_host_vulkan, install_vulkan_host_stubs
from services.native_ffi_service import NativeFfiService
from services.native_os_service import NativeOsService


_M64 = (1 << 64) - 1
_SCRATCH = 0xA0000


def _call_ffi(cpu, ffi: NativeFfiService, eng, name: str, args=()):
    addr = ffi.stub_of(eng, name)
    assert addr
    for i, v in enumerate(args):
        cpu.x[i] = int(v) & _M64
    cpu.lr = 0xDEAD0000
    cpu.stub[addr](cpu)
    return int(cpu.x[0])


# =============================================================================
# AP 1.1: Cooperative ARM64 Thread Scheduler (pthread + FUTEX + pthread_join)
# =============================================================================
def test_cooperative_pthread_cond_signal_and_join_arm64():
    eng = Arm64Engine(backend="arm64mini")
    ffi = NativeFfiService(publish=False)
    os_svc = NativeOsService(publish=False)
    os_svc.install(eng)
    install_libc_stubs(eng, ffi)
    for nm in ("pthread_create", "pthread_cond_wait", "pthread_cond_signal", "pthread_join"):
        ffi.install_named_stub(eng, nm)

    eng.mem.map(0x400000, 0x4000, iface.PERM_R | iface.PERM_W | iface.PERM_X)
    # worker(ctx): *(u32*)(ctx+0) = 123; pthread_cond_signal(ctx+40); return 777
    worker_va = 0x400200
    worker_code = struct.pack(
        "<IIIIIIII",
        0xA9BF7BFD,  # stp x29, x30, [sp, #-16]!
        0xAA0003F4,  # mov x20, x0
        0x52800F61,  # mov w1, #123
        0xB9000281,  # str w1, [x20]
        0x9100A280,  # add x0, x20, #40 (cond)
        0xF9401289,  # ldr x9, [x20, #32] (pthread_cond_signal)
        0xD63F0120,  # blr x9
        0xD2806120,  # mov x0, #777
    ) + struct.pack("<II", 0xA8C17BFD, 0xD65F03C0)  # ldp x29, x30, [sp], #16; ret
    eng.mem.write(worker_va, worker_code)

    # main(ctx): pthread_create(&tid, 0, worker, ctx); pthread_cond_wait(ctx+40, ctx+48);
    #            pthread_join(tid, &retval); return (*(u32*)ctx) + retval
    main_va = 0x400000
    main_code = struct.pack(
        "<IIIIIIIIIIIIIIIIIIIII",
        0xA9BE7BFD,  # stp x29, x30, [sp, #-32]!
        0xA90153F3,  # stp x19, x20, [sp, #16]
        0xAA0003F3,  # mov x19, x0
        0x91012260,  # add x0, x19, #72 (&tid)
        0xD2800001,  # mov x1, #0
        0xF9400662,  # ldr x2, [x19, #8] (worker_va)
        0xAA1303E3,  # mov x3, x19
        0xF9400E69,  # ldr x9, [x19, #24] (pthread_create)
        0xD63F0120,  # blr x9
        0x9100A260,  # add x0, x19, #40 (cond)
        0x9100C261,  # add x1, x19, #48 (mutex)
        0xF9400A6A,  # ldr x10, [x19, #16] (pthread_cond_wait)
        0xD63F0140,  # blr x10
        0xF9402660,  # ldr x0, [x19, #72] (tid)
        0x91014261,  # add x1, x19, #80 (&retval)
        0xF9401E6B,  # ldr x11, [x19, #56] (pthread_join)
        0xD63F0160,  # blr x11
        0xB9400260,  # ldr w0, [x19] (123)
        0xF9402A61,  # ldr x1, [x19, #80] (777)
        0x8B010000,  # add x0, x0, x1 -> 900
        0xA94153F3,  # ldp x19, x20, [sp, #16]
    ) + struct.pack("<II", 0xA8C27BFD, 0xD65F03C0)
    eng.mem.write(main_va, main_code)

    ctx_va = 0x403000
    eng.mem.write(
        ctx_va,
        struct.pack(
            "<QQQQQQQQ",
            0,
            worker_va,
            ffi.stub_of(eng, "pthread_cond_wait"),
            ffi.stub_of(eng, "pthread_create"),
            ffi.stub_of(eng, "pthread_cond_signal"),
            0,
            0,
            ffi.stub_of(eng, "pthread_join"),
        ) + b"\x00" * 64,
    )
    res = eng.run_function(main_va, (ctx_va,), maxins=50_000, max_wall_s=2.0)
    assert res == 900


def test_cooperative_futex_wait_wake_between_threads():
    eng = Arm64Engine(backend="arm64mini")
    ffi = NativeFfiService(publish=False)
    os_svc = NativeOsService(publish=False)
    os_svc.install(eng)
    install_libc_stubs(eng, ffi)
    ffi.install_named_stub(eng, "pthread_create")

    eng.mem.map(0x410000, 0x4000, iface.PERM_R | iface.PERM_W | iface.PERM_X)
    # worker(uaddr): *uaddr = 42; svc #0 (FUTEX_WAKE(uaddr, 1)); ret 0
    worker_va = 0x410200
    worker_code = struct.pack(
        "<IIIIIIIII",
        0x52800541,  # mov w1, #42
        0xB9000001,  # str w1, [x0]
        0xD2800021,  # mov x1, #1 (FUTEX_WAKE)
        0xD2800022,  # mov x2, #1
        0xD2800C48,  # mov x8, #98 (NR_FUTEX)
        0xD4000001,  # svc #0
        0xD2800000,  # mov x0, #0
        0xD65F03C0,  # ret
        0xD503201F,  # nop
    )
    eng.mem.write(worker_va, worker_code)

    # main(ctx): spawn worker(ctx); *ctx=0; FUTEX_WAIT(ctx, 0); return *ctx
    main_va = 0x410000
    main_code = struct.pack(
        "<IIIIIIIIIIIIIIIII",
        0xA9BE7BFD,  # stp x29, x30, [sp, #-32]!
        0xAA0003F3,  # mov x19, x0
        0x91008260,  # add x0, x19, #32
        0xD2800001,  # mov x1, #0
        0xF9400662,  # ldr x2, [x19, #8] (worker_va)
        0xAA1303E3,  # mov x3, x19
        0xF9400E69,  # ldr x9, [x19, #24] (pthread_create)
        0xD63F0120,  # blr x9
        0xB900027F,  # str wzr, [x19]
        0xAA1303E0,  # mov x0, x19
        0xD2800001,  # mov x1, #0 (FUTEX_WAIT)
        0xD2800002,  # mov x2, #0
        0xD2800C48,  # mov x8, #98 (NR_FUTEX)
        0xD4000001,  # svc #0
        0xB9400260,  # ldr w0, [x19]
        0xA8C27BFD,  # ldp x29, x30, [sp], #32
        0xD65F03C0,  # ret
    )
    eng.mem.write(main_va, main_code)
    ctx_va = 0x413000
    eng.mem.write(ctx_va, struct.pack("<QQQQQ", 0, worker_va, 0, ffi.stub_of(eng, "pthread_create"), 0))
    assert eng.run_function(main_va, (ctx_va,), maxins=50_000, max_wall_s=2.0) == 42


# =============================================================================
# AP 1.2: Java GLES20 / GLSurfaceView / SurfaceHolder.Callback -> ViewTree
# =============================================================================
def test_java_glsurfaceview_and_surfaceholder_auto_dispatch():
    stubs = AndroidStubs()
    tree = install_view_stubs(stubs)
    install_g16_stubs(stubs)
    gl_st = install_opengl_java_stubs(stubs, force_software=False)
    vm = DalvikVM(runtime=_StubRuntime(stubs))
    stubs.vm = vm
    vm.hook_gate_enabled = True

    smali_rend = """
.class public Lcom/example/MyRenderer;
.super Ljava/lang/Object;

.method public constructor <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method

.method public onSurfaceCreated(Ljavax/microedition/khronos/opengles/GL10;Ljavax/microedition/khronos/egl/EGLConfig;)V
    .locals 4
    const/4 v0, 0x0
    const/high16 v1, 0x3f800000
    invoke-static {v0, v1, v0, v1}, Landroid/opengl/GLES20;->glClearColor(FFFF)V
    return-void
.end method

.method public onSurfaceChanged(Ljavax/microedition/khronos/opengles/GL10;II)V
    .locals 1
    const/4 v0, 0x0
    invoke-static {v0, v0, p2, p3}, Landroid/opengl/GLES20;->glViewport(IIII)V
    return-void
.end method

.method public onDrawFrame(Ljavax/microedition/khronos/opengles/GL10;)V
    .locals 1
    const/16 v0, 0x4000
    invoke-static {v0}, Landroid/opengl/GLES20;->glClear(I)V
    return-void
.end method
"""
    rcls, rmds = _sm.parse_class(smali_rend)
    vm._super_cache[rcls] = "Ljava/lang/Object;"
    for md in rmds:
        vm.registry[(md.cls, md.name, md.sig)] = md

    root = ViewNode("FrameLayout", vid=1, props={"w": 64, "h": 64})
    gln = ViewNode("GLSurfaceView", vid=10, props={"w": 64, "h": 64})
    gl_jo = JObject("Landroid/opengl/GLSurfaceView;", {"$view": gln})
    gln._jobj = gl_jo
    root.add(gln)
    tree.set_root(root)

    rend_jo = JObject(rcls, {})
    stubs.resolve("Landroid/opengl/GLSurfaceView;", "setRenderer", "(Landroid/opengl/GLSurfaceView$Renderer;)V", [gl_jo, rend_jo], True)
    assert stubs._perform_view_traversals(vm) is True

    png = gln.props.get("gles_frame_png")
    assert png and png.startswith(b"\x89PNG")
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    assert im.getpixel((10, 10))[:3] == (0, 255, 0)
    assert any(c.get("op") == "image" and c.get("data") == png for c in paint_commands(tree))

    # SurfaceHolder.Callback -> surfaceCreated + surfaceChanged auto-dispatch
    smali_cb = """
.class public Lcom/example/MyShCb;
.super Ljava/lang/Object;
.field public called:I

.method public surfaceCreated(Landroid/view/SurfaceHolder;)V
    .locals 1
    const/4 v0, 0x1
    iput v0, p0, Lcom/example/MyShCb;->called:I
    return-void
.end method

.method public surfaceChanged(Landroid/view/SurfaceHolder;III)V
    .locals 1
    const/4 v0, 0x2
    iput v0, p0, Lcom/example/MyShCb;->called:I
    return-void
.end method
"""
    ccls, cmds = _sm.parse_class(smali_cb)
    vm._super_cache[ccls] = "Ljava/lang/Object;"
    for md in cmds:
        vm.registry[(md.cls, md.name, md.sig)] = md

    sv = ViewNode("SurfaceView", vid=20, props={"w": 64, "h": 64})
    sv_jo = JObject("Landroid/view/SurfaceView;", {"$view": sv})
    sv._jobj = sv_jo
    root.add(sv)
    _, holder = stubs.resolve("Landroid/view/SurfaceView;", "getHolder", "()Landroid/view/SurfaceHolder;", [sv_jo], True)
    cb_jo = JObject(ccls, {"called": 0})
    stubs.resolve("Landroid/view/SurfaceHolder;", "addCallback", "(Landroid/view/SurfaceHolder$Callback;)V", [holder, cb_jo], True)
    assert stubs._perform_view_traversals(vm) is True
    assert cb_jo.fields.get("called") == 2


# =============================================================================
# AP 1.3: Native libvulkan.so (vk_swiftshader + soft_vk) -> Swapchain -> ViewTree
# =============================================================================
def _run_vulkan_pipeline(force_software: bool):
    eng = Arm64Engine(backend="arm64mini")
    ffi = NativeFfiService(publish=False)
    install_libc_stubs(eng, ffi)
    stubs = AndroidStubs()
    tree = install_view_stubs(stubs)
    root = ViewNode("FrameLayout", vid=1, props={"w": 48, "h": 48})
    sv = ViewNode("SurfaceView", vid=2, props={"w": 48, "h": 48})
    root.add(sv)
    tree.set_root(root)
    eng._stubs = stubs

    st = install_vulkan_host_stubs(eng, ffi, stubs=stubs, force_software=force_software)
    cpu = eng.cpu
    cpu.sp = 0x7FFF0000

    ver_ptr = _SCRATCH
    assert _call_ffi(cpu, ffi, eng, "vkEnumerateInstanceVersion", [ver_ptr]) == 0
    assert struct.unpack("<I", bytes(cpu.m.rb(ver_ptr, 4)))[0] >= (1 << 22)

    inst_ptr = _SCRATCH + 0x10
    assert _call_ffi(cpu, ffi, eng, "vkCreateInstance", [0, 0, inst_ptr]) == 0
    inst = int.from_bytes(cpu.m.rb(inst_ptr, 8), "little")
    assert inst != 0

    cnt_ptr = _SCRATCH + 0x20
    pds_ptr = _SCRATCH + 0x30
    _call_ffi(cpu, ffi, eng, "vkEnumeratePhysicalDevices", [inst, cnt_ptr, 0])
    assert struct.unpack("<I", bytes(cpu.m.rb(cnt_ptr, 4)))[0] >= 1
    _call_ffi(cpu, ffi, eng, "vkEnumeratePhysicalDevices", [inst, cnt_ptr, pds_ptr])
    pd = int.from_bytes(cpu.m.rb(pds_ptr, 8), "little")
    assert pd != 0

    props_ptr = _SCRATCH + 0x100
    _call_ffi(cpu, ffi, eng, "vkGetPhysicalDeviceProperties", [pd, props_ptr])
    dev_name = bytes(cpu.m.rb(props_ptr + 20, 64)).split(b"\x00", 1)[0]
    assert len(dev_name) > 0

    dev_ptr = _SCRATCH + 0x500
    assert _call_ffi(cpu, ffi, eng, "vkCreateDevice", [pd, 0, 0, dev_ptr]) == 0
    dev = int.from_bytes(cpu.m.rb(dev_ptr, 8), "little")
    assert dev != 0

    q_ptr = _SCRATCH + 0x510
    _call_ffi(cpu, ffi, eng, "vkGetDeviceQueue", [dev, 0, 0, q_ptr])
    queue = int.from_bytes(cpu.m.rb(q_ptr, 8), "little")
    assert queue != 0

    surf_ptr = _SCRATCH + 0x520
    assert _call_ffi(cpu, ffi, eng, "vkCreateAndroidSurfaceKHR", [inst, 0, 0, surf_ptr]) == 0

    sw_ci = _SCRATCH + 0x600
    cpu.m.wb(sw_ci + 44, struct.pack("<II", 48, 48))
    sw_ptr = _SCRATCH + 0x700
    assert _call_ffi(cpu, ffi, eng, "vkCreateSwapchainKHR", [dev, sw_ci, 0, sw_ptr]) == 0
    sw = int.from_bytes(cpu.m.rb(sw_ptr, 8), "little")

    img_idx_ptr = _SCRATCH + 0x710
    assert _call_ffi(cpu, ffi, eng, "vkAcquireNextImageKHR", [dev, sw, 0xFFFF_FFFF, 0, 0, img_idx_ptr]) == 0

    # VkPresentInfoKHR: swapchainCount@+32=1, pSwapchains@+40, pImageIndices@+48
    pi_ptr = _SCRATCH + 0x740
    sws_arr = _SCRATCH + 0x790
    cpu.m.wb(sws_arr, sw.to_bytes(8, "little"))
    cpu.m.wb(pi_ptr + 32, struct.pack("<I", 1))
    cpu.m.wb(pi_ptr + 40, sws_arr.to_bytes(8, "little"))
    cpu.m.wb(pi_ptr + 48, img_idx_ptr.to_bytes(8, "little"))
    assert _call_ffi(cpu, ffi, eng, "vkQueuePresentKHR", [queue, pi_ptr]) == 0

    assert st.last_png.startswith(b"\x89PNG")
    assert sv.props.get("gles_frame_png") == st.last_png
    return st


def test_vulkan_host_swiftshader_and_software_fallback():
    st_soft = _run_vulkan_pipeline(force_software=True)
    assert st_soft.backend_kind == "soft_vk"
    if discover_host_vulkan() is not None:
        st_host = _run_vulkan_pipeline(force_software=False)
        assert st_host.backend_kind == "host_vk"


# =============================================================================
# AP 1.4: WebView JS/DOM (IIFE, Cookies, OAuth Redirect, ValueCallback)
# =============================================================================
def test_webview_js_eval_cookies_oauth_and_playwright_probe():
    stubs = AndroidStubs()
    tree = install_view_stubs(stubs)
    vm = DalvikVM(runtime=_StubRuntime(stubs))
    stubs.vm = vm

    wv_node = ViewNode("WebView", vid=99, props={"web_url": "https://auth.example.org/login"})
    recv = JObject("Landroid/webkit/WebView;", {"$view": wv_node})
    set_cookie(stubs, "https://auth.example.org/login", "session=abc123; Path=/")

    got_cb = []
    # Mock ValueCallback via lambda stub
    cb_cls = "Lcom/example/ValCb;"
    cb_jo = JObject(cb_cls, {})
    stubs.register(cb_cls, "onReceiveValue", "(Ljava/lang/Object;)V", lambda a: got_cb.append(a[1].text if isinstance(a[1], JString) else str(a[1])))

    ck = eval_webview_js(stubs, vm, tree, wv_node, recv, "(function(){ return document.cookie; })()", value_cb=cb_jo)
    assert "session=abc123" in str(ck)
    assert len(got_cb) == 1 and "session=abc123" in got_cb[0]

    arith = eval_webview_js(stubs, vm, tree, wv_node, recv, "return 21 * 2;")
    assert arith == 42

    eval_webview_js(stubs, vm, tree, wv_node, recv, "window.location.href = 'myapp://oauth/callback?code=xyz999';")
    assert "myapp://oauth/callback?code=xyz999" in (stubs.__dict__.get("_oauth_redirects") or [])
    assert isinstance(PlaywrightWebViewBackend.is_available(), bool)
