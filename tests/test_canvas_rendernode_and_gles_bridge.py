# -*- coding: utf-8 -*-
"""Tests fuer Software 2D-Canvas/RenderNode-Rasterizer und native EGL/GLESv2/ANativeWindow Host-FFI-Bridge."""
from __future__ import annotations

import io
import struct

import pytest
from PIL import Image

from core.java.canvas_rasterizer import render_canvas_to_image, render_canvas_to_png
from core.java.canvas_recorder import CanvasRecorder, install_canvas_stubs
from core.java.dalvik import DalvikVM, MethodDef
from core.java.dex_loader import AndroidStubs
from core.java.lifecycle import _StubRuntime
from core.java.objects import JArray, JObject, JString
from core.java.view_breadth_g16 import install_g16_stubs
from core.java.view_tree import ViewNode, install_view_stubs, paint_commands
from core.native.engine_arm64 import Arm64Engine
from core.native.gles_host_bridge import (
    EGL_ALPHA_SIZE,
    EGL_BLUE_SIZE,
    EGL_CONTEXT_CLIENT_VERSION,
    EGL_GREEN_SIZE,
    EGL_NONE,
    EGL_OPENGL_ES2_BIT,
    EGL_OPENGL_ES_API,
    EGL_RED_SIZE,
    EGL_RENDERABLE_TYPE,
    GL_ARRAY_BUFFER,
    GL_COLOR_BUFFER_BIT,
    GL_COMPILE_STATUS,
    GL_FLOAT,
    GL_FRAGMENT_SHADER,
    GL_LINK_STATUS,
    GL_STATIC_DRAW,
    GL_TRIANGLES,
    GL_VERTEX_SHADER,
    WINDOW_FORMAT_RGBA_8888,
    discover_host_gles,
    install_gles_host_stubs,
)
from core.native.libc_stubs import install_libc_stubs
from services.native_ffi_service import NativeFfiService


_M64 = (1 << 64) - 1
_SCRATCH = 0x90000


def _make_java_env():
    stubs = AndroidStubs()
    tree = install_view_stubs(stubs)
    install_g16_stubs(stubs)
    rec = install_canvas_stubs(stubs, CanvasRecorder(120, 120))
    vm = DalvikVM(runtime=_StubRuntime(stubs))
    stubs.vm = vm
    return stubs, tree, vm, rec


def _invoke(vm: DalvikVM, cls: str, name: str, sig: str, args=(), static: bool = False):
    wants = vm._build_wants(cls, cls)
    ok, val = vm._resolve_runtime_invoke(wants, cls, cls, name, sig, list(args), static)
    assert ok, f"Stub resolution failed for {cls}->{name}{sig}"
    return val


def _call_ffi(cpu, ffi: NativeFfiService, eng, name: str, args=(), float_args=()):
    addr = ffi.stub_of(eng, name)
    assert addr, f"Missing FFI stub for {name}"
    for i, v in enumerate(args):
        if i < 8:
            cpu.x[i] = int(v) & _M64
        else:
            sp = int(getattr(cpu, "sp", 0) or 0) & _M64
            cpu.m.wb(sp + (i - 8) * 8, (int(v) & _M64).to_bytes(8, "little"))
    for i, fv in enumerate(float_args):
        cpu.vset(i, struct.pack("<f", float(fv)))
    cpu.lr = 0xDEAD0000
    cpu.stub[addr](cpu)
    return int(cpu.x[0])


# =============================================================================
# Part A: Software 2D-Canvas, Path, Gradient, Bitmap, RenderNode, Custom onDraw
# =============================================================================
def test_canvas_path_gradient_clip_and_bitmap_rasterization():
    stubs, tree, vm, _ = _make_java_env()
    CV = "Landroid/graphics/Canvas;"
    PT = "Landroid/graphics/Paint;"
    PTH = "Landroid/graphics/Path;"
    LG = "Landroid/graphics/LinearGradient;"
    BM = "Landroid/graphics/Bitmap;"
    TM = "Landroid/graphics/Shader$TileMode;"

    # 1. Bitmap-backed Canvas(bmp) + Paint + clipRect + Path + LinearGradient
    cfg = JObject("Landroid/graphics/Bitmap$Config;", {"__ename": "ARGB_8888"})
    bmp = _invoke(vm, BM, "createBitmap", f"(IILandroid/graphics/Bitmap$Config;Z){BM}", [100, 100, cfg, 1], static=True)
    canvas = _invoke(vm, CV, "<init>", f"({BM})V", [JObject(CV, {}), bmp])

    # Hintergrund weiss ueber drawColor
    _invoke(vm, CV, "drawColor", "(I)V", [canvas, 0xFFFFFFFF])

    # Clip auf [10, 10, 50, 50] und grosses rotes Rechteck zeichnen -> nur Clip-Box darf rot sein!
    _invoke(vm, CV, "save", "()I", [canvas])
    _invoke(vm, CV, "clipRect", "(FFFF)Z", [canvas, 10.0, 10.0, 50.0, 50.0])
    p_red = _invoke(vm, PT, "<init>", "()V", [JObject(PT, {})])
    _invoke(vm, PT, "setColor", "(I)V", [p_red, 0xFFFF0000])
    _invoke(vm, CV, "drawRect", "(FFFFLandroid/graphics/Paint;)V", [canvas, 0.0, 0.0, 100.0, 100.0, p_red])
    _invoke(vm, CV, "restore", "()V", [canvas])

    # LinearGradient nach restore() im Bereich [55..95, 10..50] von Gruen -> Blau
    tile = JObject(TM, {"__ename": "CLAMP"})
    cols = JArray("[I", [0xFF00FF00, 0xFF0000FF])
    grad = _invoke(vm, LG, "<init>", f"(FFFF[I[F{TM})V", [JObject(LG, {}), 55.0, 10.0, 95.0, 10.0, cols, None, tile])
    p_grad = _invoke(vm, PT, "<init>", "()V", [JObject(PT, {})])
    _invoke(vm, PT, "setShader", "(Landroid/graphics/Shader;)Landroid/graphics/Shader;", [p_grad, grad])
    _invoke(vm, CV, "drawRect", "(FFFFLandroid/graphics/Paint;)V", [canvas, 55.0, 10.0, 95.0, 50.0, p_grad])

    # Geschlossenes Dreieck per Path im unteren Bereich
    path = _invoke(vm, PTH, "<init>", "()V", [JObject(PTH, {})])
    _invoke(vm, PTH, "moveTo", "(FF)V", [path, 20.0, 90.0])
    _invoke(vm, PTH, "lineTo", "(FF)V", [path, 80.0, 90.0])
    _invoke(vm, PTH, "quadTo", "(FFFF)V", [path, 50.0, 60.0, 20.0, 90.0])
    _invoke(vm, PTH, "close", "()V", [path])
    p_yel = _invoke(vm, PT, "<init>", "()V", [JObject(PT, {})])
    _invoke(vm, PT, "setColor", "(I)V", [p_yel, 0xFFFFFF00])
    _invoke(vm, CV, "drawPath", "(Landroid/graphics/Path;Landroid/graphics/Paint;)V", [canvas, path, p_yel])

    # Bitmap.getPixel synchronisiert automatisch den Canvas-Rasterizer!
    px_clipped_in = _invoke(vm, BM, "getPixel", "(II)I", [bmp, 25, 25]) & 0xFFFFFFFF
    px_clipped_out = _invoke(vm, BM, "getPixel", "(II)I", [bmp, 2, 2]) & 0xFFFFFFFF
    px_grad_left = _invoke(vm, BM, "getPixel", "(II)I", [bmp, 57, 25]) & 0xFFFFFFFF
    px_grad_right = _invoke(vm, BM, "getPixel", "(II)I", [bmp, 93, 25]) & 0xFFFFFFFF
    px_tri = _invoke(vm, BM, "getPixel", "(II)I", [bmp, 50, 82]) & 0xFFFFFFFF

    assert px_clipped_in == 0xFFFF0000
    assert px_clipped_out == 0xFFFFFFFF
    assert ((px_grad_left >> 8) & 0xFF) > ((px_grad_left) & 0xFF)
    assert (px_grad_right & 0xFF) > ((px_grad_right >> 8) & 0xFF)
    assert ((px_tri >> 16) & 0xFF) > 200 and ((px_tri >> 8) & 0xFF) > 200 and (px_tri & 0xFF) < 50
    assert bytes(bmp.fields.get("_bytes", b"")).startswith(b"\x89PNG")

    # ImageView.setImageBitmap uebernimmt gerenderte Bytes
    iv = JObject("Landroid/widget/ImageView;", {})
    _invoke(vm, "Landroid/widget/ImageView;", "setImageBitmap", f"({BM})V", [iv, bmp])
    iv_node = iv.fields.get("$view") or tree.by_id(iv.fields.get("id"))
    if iv_node is not None:
        assert bytes(iv_node.props.get("img_bytes", b"")).startswith(b"\x89PNG")


def test_rendernode_recording_canvas_and_custom_view_ondraw():
    stubs, tree, vm, _ = _make_java_env()
    CV = "Landroid/graphics/Canvas;"
    RN = "Landroid/graphics/RenderNode;"
    RCV = "Landroid/graphics/RecordingCanvas;"
    PT = "Landroid/graphics/Paint;"

    rn = _invoke(vm, RN, "<init>", "(Ljava/lang/String;)V", [JObject(RN, {}), JString("badge")])
    assert _invoke(vm, RN, "setPosition", "(IIII)Z", [rn, 10, 20, 70, 80]) == 1
    assert _invoke(vm, RN, "setTranslationX", "(F)Z", [rn, 10.0]) == 1
    assert _invoke(vm, RN, "setAlpha", "(F)Z", [rn, 0.5]) == 1

    rcanvas = _invoke(vm, RN, "beginRecording", f"(){RCV}", [rn])
    assert rcanvas.cls == RCV
    p_grn = _invoke(vm, PT, "<init>", "()V", [JObject(PT, {})])
    _invoke(vm, PT, "setColor", "(I)V", [p_grn, 0xFF00FF00])
    _invoke(vm, RCV, "drawRect", f"(FFFF{PT})V", [rcanvas, 0.0, 0.0, 60.0, 60.0, p_grn])
    _invoke(vm, RN, "endRecording", "()V", [rn])
    assert _invoke(vm, RN, "hasDisplayList", "()Z", [rn]) == 1

    parent_rec = CanvasRecorder(120, 120)
    parent_cv = JObject(CV, {"$rec": parent_rec, "_w": 120, "_h": 120})
    _invoke(vm, CV, "drawColor", "(I)V", [parent_cv, 0xFF000000])
    _invoke(vm, CV, "drawRenderNode", f"({RN})V", [parent_cv, rn])

    im = Image.open(io.BytesIO(render_canvas_to_png(parent_rec, 120, 120))).convert("RGBA")
    # TranslationX=10 + Left=10 => x=20..80, y=20..80 mit alpha=0.5 Gruen auf Schwarz => ~(0, 128, 0, 255)
    r, g, b, _a = im.getpixel((40, 40))
    assert r == 0 and 115 <= g <= 140 and b == 0
    assert im.getpixel((5, 5))[:3] == (0, 0, 0)

    # Custom View mit echtem Smali onDraw(Canvas) -> _perform_view_traversals & paint_commands
    from core.java import smali as _sm
    smali_view = """
.class public Lcom/example/CustomBadgeView;
.super Landroid/view/View;

.method protected onDraw(Landroid/graphics/Canvas;)V
    .locals 4
    new-instance v0, Landroid/graphics/Paint;
    invoke-direct {v0}, Landroid/graphics/Paint;-><init>()V
    const v1, -0xff0100
    invoke-virtual {v0, v1}, Landroid/graphics/Paint;->setColor(I)V
    const/high16 v2, 0x41f00000
    const/high16 v3, 0x41a00000
    invoke-virtual {p1, v2, v2, v3, v0}, Landroid/graphics/Canvas;->drawCircle(FFFLandroid/graphics/Paint;)V
    return-void
.end method
"""
    cls_custom, mds = _sm.parse_class(smali_view)
    sup = _sm.parse_super(smali_view)
    vm._super_cache[cls_custom] = sup
    for md in mds:
        vm.registry[(md.cls, md.name, md.sig)] = md
    vm.hook_gate_enabled = True

    root = ViewNode("FrameLayout", vid=1, props={"w": 120, "h": 120})
    custom_node = ViewNode("View", vid=42, props={"w": 80, "h": 80, "full_cls": "com.example.CustomBadgeView"})
    custom_node._jobj = JObject(cls_custom, {"$view": custom_node})
    root.add(custom_node)
    tree.set_root(root)
    assert stubs._perform_view_traversals(vm) is True
    assert custom_node.props.get("_canvas_rec") is not None
    pcmds = paint_commands(tree)
    assert any(c.get("op") == "oval" for c in pcmds)


# =============================================================================
# Part B: Native EGL + GLESv2 + ANativeWindow Host-FFI-Bridge
# =============================================================================
def _run_egl_triangle_pipeline(force_software: bool):
    eng = Arm64Engine(backend="arm64mini")
    ffi = NativeFfiService(publish=False)
    install_libc_stubs(eng, ffi)
    stubs = AndroidStubs()
    tree = install_view_stubs(stubs)
    root = ViewNode("FrameLayout", vid=1, props={"w": 64, "h": 64})
    sv = ViewNode("SurfaceView", vid=2, props={"w": 64, "h": 64})
    root.add(sv)
    tree.set_root(root)
    eng._stubs = stubs

    state = install_gles_host_stubs(eng, ffi, stubs=stubs, force_software=force_software)
    cpu = eng.cpu
    cpu.sp = 0x7FFF0000

    # 1. ANativeWindow setup (64x64)
    anw = _call_ffi(cpu, ffi, eng, "ANativeWindow_fromSurface", [0x1234])
    assert _call_ffi(cpu, ffi, eng, "ANativeWindow_setBuffersGeometry", [anw, 64, 64, WINDOW_FORMAT_RGBA_8888]) == 0
    assert _call_ffi(cpu, ffi, eng, "ANativeWindow_getWidth", [anw]) == 64

    # 2. EGL Init + Config + WindowSurface + Context + MakeCurrent
    dpy = _call_ffi(cpu, ffi, eng, "eglGetDisplay", [0])
    maj_ptr = _SCRATCH
    min_ptr = _SCRATCH + 8
    assert _call_ffi(cpu, ffi, eng, "eglInitialize", [dpy, maj_ptr, min_ptr]) == 1
    assert _call_ffi(cpu, ffi, eng, "eglBindAPI", [EGL_OPENGL_ES_API]) == 1

    attrs_ptr = _SCRATCH + 0x20
    attrs = [
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
        EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8,
        EGL_NONE,
    ]
    cpu.m.wb(attrs_ptr, struct.pack(f"<{len(attrs)}i", *attrs))
    cfgs_ptr = _SCRATCH + 0x80
    ncfg_ptr = _SCRATCH + 0x90
    assert _call_ffi(cpu, ffi, eng, "eglChooseConfig", [dpy, attrs_ptr, cfgs_ptr, 1, ncfg_ptr]) == 1
    assert struct.unpack("<i", bytes(cpu.m.rb(ncfg_ptr, 4)))[0] >= 1
    cfg = int.from_bytes(cpu.m.rb(cfgs_ptr, 8), "little")

    surf = _call_ffi(cpu, ffi, eng, "eglCreateWindowSurface", [dpy, cfg, anw, 0])
    assert surf != 0
    ctx_attrs_ptr = _SCRATCH + 0xA0
    cpu.m.wb(ctx_attrs_ptr, struct.pack("<3i", EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE))
    ctx = _call_ffi(cpu, ffi, eng, "eglCreateContext", [dpy, cfg, 0, ctx_attrs_ptr])
    assert ctx != 0
    assert _call_ffi(cpu, ffi, eng, "eglMakeCurrent", [dpy, surf, surf, ctx]) == 1

    # eglGetProcAddress pruefen
    proc_name_ptr = _SCRATCH + 0xC0
    cpu.m.wb(proc_name_ptr, b"glClearColor\x00")
    assert _call_ffi(cpu, ffi, eng, "eglGetProcAddress", [proc_name_ptr]) != 0

    # 3. Shaders kompilieren & Programm linken
    vs_src = b"attribute vec2 aPos;\nvoid main() { gl_Position = vec4(aPos, 0.0, 1.0); }\n\x00"
    fs_src = b"precision mediump float;\nvoid main() { gl_FragColor = vec4(1.0, 0.0, 0.0, 1.0); }\n\x00"
    vs_ptr = _SCRATCH + 0x100
    fs_ptr = _SCRATCH + 0x200
    vs_arr = _SCRATCH + 0x300
    fs_arr = _SCRATCH + 0x310
    status_ptr = _SCRATCH + 0x320
    cpu.m.wb(vs_ptr, vs_src)
    cpu.m.wb(fs_ptr, fs_src)
    cpu.m.wb(vs_arr, vs_ptr.to_bytes(8, "little"))
    cpu.m.wb(fs_arr, fs_ptr.to_bytes(8, "little"))

    vs = _call_ffi(cpu, ffi, eng, "glCreateShader", [GL_VERTEX_SHADER])
    _call_ffi(cpu, ffi, eng, "glShaderSource", [vs, 1, vs_arr, 0])
    _call_ffi(cpu, ffi, eng, "glCompileShader", [vs])
    _call_ffi(cpu, ffi, eng, "glGetShaderiv", [vs, GL_COMPILE_STATUS, status_ptr])
    assert struct.unpack("<i", bytes(cpu.m.rb(status_ptr, 4)))[0] == 1

    fs = _call_ffi(cpu, ffi, eng, "glCreateShader", [GL_FRAGMENT_SHADER])
    _call_ffi(cpu, ffi, eng, "glShaderSource", [fs, 1, fs_arr, 0])
    _call_ffi(cpu, ffi, eng, "glCompileShader", [fs])
    _call_ffi(cpu, ffi, eng, "glGetShaderiv", [fs, GL_COMPILE_STATUS, status_ptr])
    assert struct.unpack("<i", bytes(cpu.m.rb(status_ptr, 4)))[0] == 1

    prog = _call_ffi(cpu, ffi, eng, "glCreateProgram", [])
    _call_ffi(cpu, ffi, eng, "glAttachShader", [prog, vs])
    _call_ffi(cpu, ffi, eng, "glAttachShader", [prog, fs])
    aname_ptr = _SCRATCH + 0x340
    cpu.m.wb(aname_ptr, b"aPos\x00")
    _call_ffi(cpu, ffi, eng, "glBindAttribLocation", [prog, 0, aname_ptr])
    _call_ffi(cpu, ffi, eng, "glLinkProgram", [prog])
    _call_ffi(cpu, ffi, eng, "glGetProgramiv", [prog, GL_LINK_STATUS, status_ptr])
    assert struct.unpack("<i", bytes(cpu.m.rb(status_ptr, 4)))[0] == 1
    _call_ffi(cpu, ffi, eng, "glUseProgram", [prog])

    # 4. VBO + Dreieck zeichnen (rotes Dreieck auf blauem Hintergrund)
    vbo_ptr = _SCRATCH + 0x360
    _call_ffi(cpu, ffi, eng, "glGenBuffers", [1, vbo_ptr])
    vbo = struct.unpack("<I", bytes(cpu.m.rb(vbo_ptr, 4)))[0]
    assert vbo > 0
    _call_ffi(cpu, ffi, eng, "glBindBuffer", [GL_ARRAY_BUFFER, vbo])
    verts = struct.pack("<6f", -0.6, -0.6, 0.6, -0.6, 0.0, 0.6)
    verts_ptr = _SCRATCH + 0x400
    cpu.m.wb(verts_ptr, verts)
    _call_ffi(cpu, ffi, eng, "glBufferData", [GL_ARRAY_BUFFER, len(verts), verts_ptr, GL_STATIC_DRAW])
    _call_ffi(cpu, ffi, eng, "glEnableVertexAttribArray", [0])
    _call_ffi(cpu, ffi, eng, "glVertexAttribPointer", [0, 2, GL_FLOAT, 0, 8, 0])

    _call_ffi(cpu, ffi, eng, "glViewport", [0, 0, 64, 64])
    _call_ffi(cpu, ffi, eng, "glClearColor", [], float_args=[0.0, 0.0, 1.0, 1.0])
    _call_ffi(cpu, ffi, eng, "glClear", [GL_COLOR_BUFFER_BIT])
    _call_ffi(cpu, ffi, eng, "glDrawArrays", [GL_TRIANGLES, 0, 3])
    assert _call_ffi(cpu, ffi, eng, "glGetError", []) == 0

    # 5. SwapBuffers -> PNG Readback & ViewTree Publish
    assert _call_ffi(cpu, ffi, eng, "eglSwapBuffers", [dpy, surf]) == 1
    assert state.last_png.startswith(b"\x89PNG")
    assert sv.props.get("gles_frame_png") == state.last_png

    im = Image.open(io.BytesIO(state.last_png)).convert("RGBA")
    assert im.size == (64, 64)
    # Ecke muss Blau (0, 0, 255) sein, Zentrum im Dreieck Rot (255, 0, 0)
    corner = im.getpixel((2, 2))
    center = im.getpixel((32, 32))
    assert corner[:3] == (0, 0, 255), f"Unexpected corner pixel: {corner}"
    assert center[:3] == (255, 0, 0), f"Unexpected center pixel: {center}"

    pcmds = paint_commands(tree)
    assert any(c.get("op") == "image" and c.get("data") == state.last_png for c in pcmds)
    return state


def test_native_egl_gles_host_swiftshader_angle():
    if discover_host_gles() is None:
        pytest.skip("Kein 64-Bit Host-SwiftShader/ANGLE-Backend installiert")
    st = _run_egl_triangle_pipeline(force_software=False)
    assert st.backend_kind == "host_egl"


def test_native_egl_gles_software_fallback():
    st = _run_egl_triangle_pipeline(force_software=True)
    assert st.backend_kind == "soft_fb"


def test_anativewindow_lock_and_unlock_post_publishes_to_view_tree():
    eng = Arm64Engine(backend="arm64mini")
    ffi = NativeFfiService(publish=False)
    install_libc_stubs(eng, ffi)
    stubs = AndroidStubs()
    tree = install_view_stubs(stubs)
    root = ViewNode("FrameLayout", vid=1, props={"w": 32, "h": 24})
    root.add(ViewNode("SurfaceView", vid=2, props={"w": 32, "h": 24}))
    tree.set_root(root)
    eng._stubs = stubs

    state = install_gles_host_stubs(eng, ffi, stubs=stubs, force_software=True)
    cpu = eng.cpu
    cpu.sp = 0x7FFF0000

    anw = _call_ffi(cpu, ffi, eng, "ANativeWindow_fromSurface", [0x55])
    assert _call_ffi(cpu, ffi, eng, "ANativeWindow_setBuffersGeometry", [anw, 32, 24, WINDOW_FORMAT_RGBA_8888]) == 0
    buf_struct = _SCRATCH + 0x500
    assert _call_ffi(cpu, ffi, eng, "ANativeWindow_lock", [anw, buf_struct, 0]) == 0
    bw, bh, bstr, bfmt, bits_ptr = struct.unpack("<iiiiQ", bytes(cpu.m.rb(buf_struct, 24)))
    assert (bw, bh, bstr, bfmt) == (32, 24, 32, WINDOW_FORMAT_RGBA_8888)
    assert bits_ptr != 0

    green_rgba = bytes([0, 255, 0, 255]) * (bw * bh)
    cpu.m.wb(bits_ptr, green_rgba)
    assert _call_ffi(cpu, ffi, eng, "ANativeWindow_unlockAndPost", [anw]) == 0

    im = Image.open(io.BytesIO(state.last_png)).convert("RGBA")
    assert im.size == (32, 24)
    assert im.getpixel((10, 10)) == (0, 255, 0, 255)
