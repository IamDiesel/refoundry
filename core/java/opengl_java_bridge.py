# -*- coding: utf-8 -*-
"""core.java.opengl_java_bridge — Java GLES20/GLES30/EGL14/GLSurfaceView/SurfaceTexture-Bridge.

Verbindet Android-Java-OpenGL-ES-APIs direkt mit der Host-SwiftShader-/ANGLE-Pipeline
(`core.native.gles_host_bridge.discover_host_gles`) bzw. dem deterministischen
Pillow-Software-Renderer und publiziert `eglSwapBuffers` / `GLSurfaceView.Renderer`
direkt als PNG in den `ViewTree` (`DisplayTab`). Zielagnostisch.
"""
from __future__ import annotations

import ctypes
import io
import math
import re
import struct
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

from core.java.objects import JArray, JObject, JString
from core.native.gles_host_bridge import (
    EGL_ALPHA_SIZE,
    EGL_BLUE_SIZE,
    EGL_CONTEXT_CLIENT_VERSION,
    EGL_DEPTH_SIZE,
    EGL_GREEN_SIZE,
    EGL_HEIGHT,
    EGL_NONE,
    EGL_OPENGL_ES2_BIT,
    EGL_OPENGL_ES_API,
    EGL_PBUFFER_BIT,
    EGL_RED_SIZE,
    EGL_RENDERABLE_TYPE,
    EGL_SURFACE_TYPE,
    EGL_WIDTH,
    GL_ARRAY_BUFFER,
    GL_COLOR_BUFFER_BIT,
    GL_COMPILE_STATUS,
    GL_ELEMENT_ARRAY_BUFFER,
    GL_FLOAT,
    GL_FRAMEBUFFER_COMPLETE,
    GL_LINK_STATUS,
    GL_LINES,
    GL_POINTS,
    GL_RGBA,
    GL_STATIC_DRAW,
    GL_STREAM_DRAW,
    GL_TRIANGLES,
    GL_TRIANGLE_FAN,
    GL_TRIANGLE_STRIP,
    GL_UNSIGNED_BYTE,
    _encode_rgba_png,
    discover_host_gles,
)

_DEFAULT_W = 380
_DEFAULT_H = 800
_GL_TYPE_SZ = {0x1400: 1, 0x1401: 1, 0x1402: 2, 0x1403: 2, 0x1404: 4, 0x1405: 4, 0x1406: 4}


def _f(v: Any, default: float = 0.0) -> float:
    if isinstance(v, bool):
        return float(int(v))
    if isinstance(v, float):
        return v if v == v else default
    if isinstance(v, int):
        if v == 0:
            return 0.0
        if abs(v) >= 0x01000000:
            try:
                f = struct.unpack("<f", struct.pack("<I", v & 0xFFFFFFFF))[0]
                if f == f:
                    return float(f)
            except Exception:
                pass
        return float(v)
    try:
        return float(v)
    except Exception:
        return default


def _s(v: Any) -> str:
    if isinstance(v, JString):
        return v.text or ""
    if isinstance(v, JObject) and "text" in v.fields:
        return str(v.fields["text"] or "")
    return "" if v is None else str(v)


def _nio_to_bytes(buf: Any) -> bytes:
    """Extrahiert Rohbytes aus Java ByteBuffer/FloatBuffer/IntBuffer/ShortBuffer oder JArray."""
    if buf is None:
        return b""
    if isinstance(buf, (bytes, bytearray)):
        return bytes(buf)
    if isinstance(buf, JArray):
        arr = list(buf.data)
        if not arr:
            return b""
        if isinstance(arr[0], float):
            return struct.pack(f"<{len(arr)}f", *[float(x) for x in arr])
        return bytes(int(x) & 0xFF for x in arr)
    if isinstance(buf, JObject):
        f = buf.fields
        for k in ("buf", "_bytes", "_raw", "hb"):
            val = f.get(k)
            if isinstance(val, (bytes, bytearray)) and val:
                pos = int(f.get("_pos", f.get("pos", f.get("position", 0))) or 0)
                return bytes(val[max(0, pos):])
            if isinstance(val, JArray) and val.data:
                return _nio_to_bytes(val)
        for k in ("_floats", "floats", "fb"):
            val = f.get(k)
            if isinstance(val, (list, tuple, JArray)):
                seq = val.data if isinstance(val, JArray) else val
                return struct.pack(f"<{len(seq)}f", *[_f(x) for x in seq])
        for k in ("_ints", "ints", "_data", "data"):
            val = f.get(k)
            if isinstance(val, (list, tuple, JArray)):
                seq = val.data if isinstance(val, JArray) else val
                if seq and isinstance(seq[0], float):
                    return struct.pack(f"<{len(seq)}f", *[float(x) for x in seq])
                return struct.pack(f"<{len(seq)}i", *[int(x) for x in seq])
        backing = f.get("_backing") or f.get("backing")
        if backing is not None:
            return _nio_to_bytes(backing)
    return b""


class _JavaGlState:
    """Pro-AndroidStubs Zustand fuer Java GLES20/30 + EGL14 + GLSurfaceView."""

    def __init__(self, stubs: Any, *, force_software: bool = False):
        self.stubs = stubs
        self.host = None if force_software else discover_host_gles()
        self.backend_kind = "host_egl" if self.host is not None else "soft_fb"
        self.host_cfg = 0
        self.host_ctx = 0
        self.host_surf = 0
        self.surf_w = _DEFAULT_W
        self.surf_h = _DEFAULT_H

        # Software Fallback
        self.soft_img: Optional[Image.Image] = None
        self.clear_color = (0.0, 0.0, 0.0, 1.0)
        self.viewport = (0, 0, _DEFAULT_W, _DEFAULT_H)
        self.next_id = 1
        self.shaders: Dict[int, dict] = {}
        self.programs: Dict[int, dict] = {}
        self.buffers: Dict[int, bytes] = {}
        self.bound_array_buf = 0
        self.bound_elem_buf = 0
        self.cur_program = 0
        self.enabled_attribs: set[int] = set()
        self.attribs: Dict[int, dict] = {}
        self._scratch_vbos: Dict[int, int] = {}
        self._scratch_ebo = 0
        self.last_png: bytes = b""
        # AP 5.1: FBO, Renderbuffer, Texture2D, VAO & UBO Zustand
        self.fbos: Dict[int, dict] = {}
        self.bound_fbo = 0
        self.rbos: Dict[int, dict] = {}
        self.bound_rbo = 0
        self.textures: Dict[int, dict] = {}
        self.active_tex_unit = 0x84C0  # GL_TEXTURE0
        self.bound_tex_2d: Dict[int, int] = {}
        self.vaos: Dict[int, dict] = {}
        self.bound_vao = 0
        self.ubo_bindings: Dict[int, int] = {}

    def ensure_surface(self, w: int = _DEFAULT_W, h: int = _DEFAULT_H) -> None:
        w = max(1, min(2048, int(w or _DEFAULT_W)))
        h = max(1, min(2400, int(h or _DEFAULT_H)))
        if self.host is not None:
            with self.host.lock:
                hd = self.host.default_host_dpy
                if not self.host_cfg:
                    attrs = (ctypes.c_int * 15)(
                        EGL_SURFACE_TYPE, EGL_PBUFFER_BIT,
                        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
                        EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8,
                        EGL_DEPTH_SIZE, 16, EGL_NONE,
                    )
                    cfg = ctypes.c_void_p()
                    nc = ctypes.c_int(0)
                    self.host.egl.eglChooseConfig(ctypes.c_void_p(hd), attrs, ctypes.byref(cfg), 1, ctypes.byref(nc))
                    self.host_cfg = int(cfg.value or 0)
                if not self.host_ctx and self.host_cfg:
                    self.host.egl.eglBindAPI(EGL_OPENGL_ES_API)
                    ca = (ctypes.c_int * 3)(EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE)
                    self.host_ctx = int(self.host.egl.eglCreateContext(ctypes.c_void_p(hd), ctypes.c_void_p(self.host_cfg), None, ca) or 0)
                if (not self.host_surf or self.surf_w != w or self.surf_h != h) and self.host_cfg:
                    if self.host_surf:
                        self.host.egl.eglDestroySurface(ctypes.c_void_p(hd), ctypes.c_void_p(self.host_surf))
                    pb = (ctypes.c_int * 5)(EGL_WIDTH, w, EGL_HEIGHT, h, EGL_NONE)
                    self.host_surf = int(self.host.egl.eglCreatePbufferSurface(ctypes.c_void_p(hd), ctypes.c_void_p(self.host_cfg), pb) or 0)
                    self.surf_w, self.surf_h = w, h
                if self.host_surf and self.host_ctx:
                    self.host.egl.eglMakeCurrent(
                        ctypes.c_void_p(hd),
                        ctypes.c_void_p(self.host_surf),
                        ctypes.c_void_p(self.host_surf),
                        ctypes.c_void_p(self.host_ctx),
                    )
                    self.viewport = (0, 0, w, h)
            return
        if self.soft_img is None or (w, h) != self.soft_img.size:
            self.soft_img = Image.new("RGBA", (w, h), (0, 0, 0, 255))
            self.surf_w, self.surf_h = w, h
            self.viewport = (0, 0, w, h)

    def make_current(self) -> None:
        self.ensure_surface(self.surf_w, self.surf_h)

    def swap_and_publish(self, target_node: Any = None) -> bytes:
        w, h = self.surf_w, self.surf_h
        if self.host is not None and self.host_surf and self.host_ctx:
            with self.host.lock:
                self.make_current()
                self.host.gles.glFinish()
                buf = (ctypes.c_ubyte * (w * h * 4))()
                self.host.gles.glPixelStorei(0x0D05, 1)
                self.host.gles.glReadPixels(0, 0, w, h, GL_RGBA, GL_UNSIGNED_BYTE, buf)
                self.host.egl.eglSwapBuffers(ctypes.c_void_p(self.host.default_host_dpy), ctypes.c_void_p(self.host_surf))
            png = _encode_rgba_png(bytes(buf), w, h, flip_y=True)
        else:
            if self.soft_img is None:
                self.soft_img = Image.new("RGBA", (w, h), (0, 0, 0, 255))
            b = io.BytesIO()
            self.soft_img.save(b, format="PNG")
            png = b.getvalue()
        self.last_png = png
        tree = getattr(self.stubs, "view_tree", None)
        if tree is not None:
            nd = target_node
            if nd is None and tree.root is not None:
                for cand in tree.root.walk():
                    if cand.cls in ("GLSurfaceView", "SurfaceView", "TextureView", "GLSurface"):
                        nd = cand
                        break
                if nd is None:
                    from core.java.view_tree import ViewNode
                    nd = ViewNode(cls="GLSurface", vid=0x61E50001, props={"w": w, "h": h, "$fill_max_w": True, "$fill_max_h": True})
                    tree.root.add(nd)
            if nd is not None and hasattr(nd, "props"):
                nd.props["gles_frame_png"] = png
                nd.props["gles_size"] = (w, h)
                try:
                    tree._gles_last_png = png
                    tree._gles_backend = "Java-GLES20"
                    tree.touch()
                except Exception:
                    pass
        return png

    def _soft_target_img(self) -> Optional[Image.Image]:
        self.make_current()
        if self.bound_fbo:
            fbo = self.fbos.get(self.bound_fbo)
            if fbo and fbo.get("color_tex"):
                tex = self.textures.get(int(fbo["color_tex"]))
                if tex and isinstance(tex.get("img"), Image.Image):
                    return tex["img"]
        return self.soft_img

    def _soft_draw_indexed(self, mode: int, indices: List[int]) -> None:
        target = self._soft_target_img()
        if target is None or not indices:
            return
        att = self.attribs.get(0)
        if not att:
            return
        raw = self.buffers.get(int(att.get("vbo", 0) or 0), b"") if att.get("vbo") else bytes(att.get("client_bytes") or b"")
        if not raw:
            return
        ncomp = max(2, min(4, int(att.get("size", 2) or 2)))
        stride = int(att.get("stride", 0) or 0) or (ncomp * 4)
        tw, th = target.size
        vw = max(1, self.viewport[2] or tw)
        vh = max(1, self.viewport[3] or th)
        vx, vy = self.viewport[0], self.viewport[1]
        pts: List[Tuple[float, float]] = []
        for idx in indices:
            off = int(idx) * stride
            if off + 8 <= len(raw):
                nx, ny = struct.unpack_from("<ff", raw, off)
                px = vx + (nx + 1.0) * 0.5 * vw
                py = th - (vy + (ny + 1.0) * 0.5 * vh)
                pts.append((px, py))
        if not pts:
            return
        # Falls 2D-Textur gebunden, diese auf die Bounding-Box blitten
        tex_id = self.bound_tex_2d.get(self.active_tex_unit, 0)
        tex_obj = self.textures.get(tex_id) if tex_id else None
        if tex_obj and isinstance(tex_obj.get("img"), Image.Image) and len(pts) >= 3:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            x0, y0 = max(0, int(round(min(xs)))), max(0, int(round(min(ys))))
            x1, y1 = min(tw, int(round(max(xs)))), min(th, int(round(max(ys))))
            if x1 > x0 and y1 > y0:
                timg = tex_obj["img"].convert("RGBA").resize((x1 - x0, y1 - y0), Image.BILINEAR)
                target.alpha_composite(timg, (x0, y0))
                return
        col = (255, 0, 0, 255)
        prog = self.programs.get(self.cur_program)
        if prog:
            if prog.get("last_vec4"):
                col = tuple(max(0, min(255, int(round(c * 255)))) for c in prog["last_vec4"])  # type: ignore
            else:
                for sid in prog.get("shaders", ()):
                    src = (self.shaders.get(sid) or {}).get("src", "")
                    m = re.search(r"gl_FragColor\s*=\s*vec4\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*\)", src)
                    if m:
                        col = tuple(max(0, min(255, int(round(float(m.group(i)) * 255)))) for i in range(1, 5))  # type: ignore
                        break
        draw = ImageDraw.Draw(target, "RGBA")
        if mode == GL_TRIANGLES:
            for i in range(0, len(pts) - 2, 3):
                draw.polygon([pts[i], pts[i + 1], pts[i + 2]], fill=col)
        elif mode == GL_TRIANGLE_STRIP and len(pts) >= 3:
            for i in range(len(pts) - 2):
                draw.polygon([pts[i], pts[i + 1], pts[i + 2]], fill=col)
        elif mode == GL_TRIANGLE_FAN and len(pts) >= 3:
            for i in range(1, len(pts) - 1):
                draw.polygon([pts[0], pts[i], pts[i + 1]], fill=col)
        elif mode == GL_LINES and len(pts) >= 2:
            for i in range(0, len(pts) - 1, 2):
                draw.line([pts[i], pts[i + 1]], fill=col, width=1)
        elif mode == GL_POINTS:
            for p in pts:
                draw.point(p, fill=col)

    def _soft_draw_arrays(self, mode: int, first: int, count: int) -> None:
        if count <= 0:
            return
        self._soft_draw_indexed(mode, list(range(first, first + count)))

    def _soft_draw_elements(self, mode: int, count: int, typ: int, idx_bytes: Optional[bytes] = None, offset: int = 0) -> None:
        if count <= 0:
            return
        raw = idx_bytes if idx_bytes is not None else self.buffers.get(self.bound_elem_buf, b"")
        if not raw:
            self._soft_draw_indexed(mode, list(range(count)))
            return
        isz = 4 if typ == 0x1405 else (1 if typ == 0x1401 else 2)
        fmt = "<I" if isz == 4 else ("<B" if isz == 1 else "<H")
        indices: List[int] = []
        for i in range(count):
            pos = offset + i * isz
            if pos + isz <= len(raw):
                indices.append(int(struct.unpack_from(fmt, raw, pos)[0]))
        self._soft_draw_indexed(mode, indices)


def render_gl_surface_view(stubs: Any, node: Any, jo: Any, w: int, h: int, vm: Any = None) -> bool:
    """Fuehrt `GLSurfaceView.Renderer`-Callbacks aus und publiziert den Frame auf `node`."""
    if not isinstance(jo, JObject):
        return False
    rend = jo.fields.get("_renderer")
    if not isinstance(rend, JObject):
        return False
    st: Optional[_JavaGlState] = getattr(stubs, "_java_gl_state", None)
    if st is None:
        st = _JavaGlState(stubs)
        stubs._java_gl_state = st
    st.ensure_surface(w, h)
    gl10 = JObject("Ljavax/microedition/khronos/opengles/GL10;", {"_gl_state": st})
    egl_cfg = JObject("Ljavax/microedition/khronos/egl/EGLConfig;", {})
    vm_obj = vm or getattr(stubs, "vm", None)

    def _call(mname: str, msig: str, args: tuple) -> None:
        if vm_obj is not None and hasattr(vm_obj, "_resolve_method"):
            md = vm_obj._resolve_method(rend.cls, rend.cls, mname, msig)
            if md is not None:
                vm_obj._run_mdef(md, list(args))
                return
        stubs.resolve(rend.cls, mname, msig, list(args), False)

    if not jo.fields.get("_gl_created"):
        jo.fields["_gl_created"] = True
        _call("onSurfaceCreated", "(Ljavax/microedition/khronos/opengles/GL10;Ljavax/microedition/khronos/egl/EGLConfig;)V", (rend, gl10, egl_cfg))
    if jo.fields.get("_gl_size") != (w, h):
        jo.fields["_gl_size"] = (w, h)
        _call("onSurfaceChanged", "(Ljavax/microedition/khronos/opengles/GL10;II)V", (rend, gl10, int(w), int(h)))
    _call("onDrawFrame", "(Ljavax/microedition/khronos/opengles/GL10;)V", (rend, gl10))
    st.swap_and_publish(target_node=node)
    return True


def install_opengl_java_stubs(stubs: Any, *, force_software: bool = False) -> _JavaGlState:
    """Registriert Java `GLES20`/`GLES30`/`EGL14`/`GLSurfaceView`/`SurfaceTexture`-Stubs."""
    existing = getattr(stubs, "_java_gl_state", None)
    if isinstance(existing, _JavaGlState):
        if force_software and existing.backend_kind != "soft_fb":
            existing.host = None
            existing.backend_kind = "soft_fb"
        return existing

    st = _JavaGlState(stubs, force_software=force_software)
    stubs._java_gl_state = st

    def _add(cls: str, name: str, sig: str, fn) -> None:
        if (cls, name, sig) not in stubs._stubs:
            stubs.register(cls, name, sig, fn)

    # ---- 1. GLES20 & GLES30 ----
    for _gcls in ("Landroid/opengl/GLES20;", "Landroid/opengl/GLES30;"):
        _add(_gcls, "glViewport", "(IIII)V",
             lambda a: (st.make_current(), setattr(st, "viewport", (int(a[0]), int(a[1]), int(a[2]), int(a[3]))), st.host.gles.glViewport(int(a[0]), int(a[1]), int(a[2]), int(a[3])) if st.host else None) and None)
        _add(_gcls, "glScissor", "(IIII)V",
             lambda a: (st.make_current(), st.host.gles.glScissor(int(a[0]), int(a[1]), int(a[2]), int(a[3])) if st.host else None) and None)
        _add(_gcls, "glEnable", "(I)V", lambda a: (st.make_current(), st.host.gles.glEnable(int(a[0])) if st.host else None) and None)
        _add(_gcls, "glDisable", "(I)V", lambda a: (st.make_current(), st.host.gles.glDisable(int(a[0])) if st.host else None) and None)

        def _j_clear_color(a):
            r, g, b, al = _f(a[0]), _f(a[1]), _f(a[2]), _f(a[3])
            st.clear_color = (r, g, b, al)
            if st.host is not None:
                with st.host.lock:
                    st.make_current()
                    st.host.gles.glClearColor(r, g, b, al)
            return None
        _add(_gcls, "glClearColor", "(FFFF)V", _j_clear_color)

        def _j_clear(a):
            mask = int(a[0])
            st.make_current()
            if st.host is not None:
                with st.host.lock:
                    st.host.gles.glClear(mask)
            elif mask & GL_COLOR_BUFFER_BIT and st.soft_img is not None:
                col = tuple(max(0, min(255, int(round(c * 255)))) for c in st.clear_color)
                st.soft_img.paste(col, (0, 0, st.soft_img.width, st.soft_img.height))
            return None
        _add(_gcls, "glClear", "(I)V", _j_clear)
        _add(_gcls, "glFlush", "()V", lambda a: (st.host.gles.glFlush() if st.host else None) and None)
        _add(_gcls, "glFinish", "()V", lambda a: (st.host.gles.glFinish() if st.host else None) and None)
        _add(_gcls, "glGetError", "()I", lambda a: (int(st.host.gles.glGetError()) if st.host else 0))

        def _j_get_string(a):
            nm = int(a[0])
            if st.host is not None:
                with st.host.lock:
                    st.make_current()
                    raw = st.host.gles.glGetString(nm)
                    return JString(raw.decode("utf-8", errors="replace") if raw else "")
            return JString({0x1F00: "Android-RE-Simulator", 0x1F01: "SoftGLESv2", 0x1F02: "OpenGL ES 2.0"}.get(nm, ""))
        _add(_gcls, "glGetString", "(I)Ljava/lang/String;", _j_get_string)

        def _j_create_shader(a):
            typ = int(a[0])
            if st.host is not None:
                with st.host.lock:
                    st.make_current()
                    return int(st.host.gles.glCreateShader(typ))
            sid = st.next_id; st.next_id += 1
            st.shaders[sid] = {"type": typ, "src": ""}
            return sid
        _add(_gcls, "glCreateShader", "(I)I", _j_create_shader)

        def _j_shader_source(a):
            sid = int(a[0]); sb = _s(a[1]).encode("utf-8")
            if st.host is not None:
                with st.host.lock:
                    st.make_current()
                    cs = (ctypes.c_char_p * 1)(sb)
                    cl = (ctypes.c_int * 1)(len(sb))
                    st.host.gles.glShaderSource(sid, 1, cs, cl)
            elif sid in st.shaders:
                st.shaders[sid]["src"] = sb.decode("utf-8", errors="replace")
            return None
        _add(_gcls, "glShaderSource", "(ILjava/lang/String;)V", _j_shader_source)

        _add(_gcls, "glCompileShader", "(I)V", lambda a: (st.make_current(), st.host.gles.glCompileShader(int(a[0])) if st.host else None) and None)
        _add(_gcls, "glDeleteShader", "(I)V", lambda a: (st.make_current(), st.host.gles.glDeleteShader(int(a[0])) if st.host else None) and None)

        def _j_get_shaderiv(a):
            sid, pname, arr = int(a[0]), int(a[1]), a[2]
            off = int(a[3]) if len(a) > 3 else 0
            val = 1 if pname == GL_COMPILE_STATUS else 0
            if st.host is not None:
                with st.host.lock:
                    st.make_current()
                    iv = ctypes.c_int(0)
                    st.host.gles.glGetShaderiv(sid, pname, ctypes.byref(iv))
                    val = int(iv.value)
            if isinstance(arr, JArray) and 0 <= off < len(arr.data):
                arr.data[off] = val
            return None
        _add(_gcls, "glGetShaderiv", "(II[II)V", _j_get_shaderiv)
        _add(_gcls, "glGetShaderInfoLog", "(I)Ljava/lang/String;", lambda a: JString(""))

        def _j_create_program(a):
            if st.host is not None:
                with st.host.lock:
                    st.make_current()
                    return int(st.host.gles.glCreateProgram())
            pid = st.next_id; st.next_id += 1
            st.programs[pid] = {"shaders": [], "uniforms": {}, "attribs": {}}
            return pid
        _add(_gcls, "glCreateProgram", "()I", _j_create_program)

        _add(_gcls, "glAttachShader", "(II)V", lambda a: (st.make_current(), st.host.gles.glAttachShader(int(a[0]), int(a[1])) if st.host else st.programs.get(int(a[0]), {}).get("shaders", []).append(int(a[1]))) and None)
        _add(_gcls, "glLinkProgram", "(I)V", lambda a: (st.make_current(), st.host.gles.glLinkProgram(int(a[0])) if st.host else None) and None)
        _add(_gcls, "glUseProgram", "(I)V", lambda a: (setattr(st, "cur_program", int(a[0])), st.make_current(), st.host.gles.glUseProgram(int(a[0])) if st.host else None) and None)
        _add(_gcls, "glDeleteProgram", "(I)V", lambda a: (st.make_current(), st.host.gles.glDeleteProgram(int(a[0])) if st.host else None) and None)

        def _j_get_programiv(a):
            pid, pname, arr = int(a[0]), int(a[1]), a[2]
            off = int(a[3]) if len(a) > 3 else 0
            val = 1 if pname == GL_LINK_STATUS else 0
            if st.host is not None:
                with st.host.lock:
                    st.make_current()
                    iv = ctypes.c_int(0)
                    st.host.gles.glGetProgramiv(pid, pname, ctypes.byref(iv))
                    val = int(iv.value)
            if isinstance(arr, JArray) and 0 <= off < len(arr.data):
                arr.data[off] = val
            return None
        _add(_gcls, "glGetProgramiv", "(II[II)V", _j_get_programiv)
        _add(_gcls, "glGetProgramInfoLog", "(I)Ljava/lang/String;", lambda a: JString(""))
        _add(_gcls, "glGetAttribLocation", "(ILjava/lang/String;)I",
             lambda a: int(st.host.gles.glGetAttribLocation(int(a[0]), _s(a[1]).encode())) if st.host else st.programs.get(int(a[0]), {}).setdefault("attribs", {}).setdefault(_s(a[1]), len(st.programs.get(int(a[0]), {}).get("attribs", {}))))
        _add(_gcls, "glBindAttribLocation", "(IILjava/lang/String;)V",
             lambda a: (st.make_current(), st.host.gles.glBindAttribLocation(int(a[0]), int(a[1]), _s(a[2]).encode()) if st.host else st.programs.get(int(a[0]), {}).setdefault("attribs", {}).__setitem__(_s(a[2]), int(a[1]))) and None)
        _add(_gcls, "glGetUniformLocation", "(ILjava/lang/String;)I",
             lambda a: int(st.host.gles.glGetUniformLocation(int(a[0]), _s(a[1]).encode())) if st.host else st.programs.get(int(a[0]), {}).setdefault("uniforms", {}).setdefault(_s(a[1]), len(st.programs.get(int(a[0]), {}).get("uniforms", {})) + 1))

        _add(_gcls, "glUniform1i", "(II)V", lambda a: (st.make_current(), st.host.gles.glUniform1i(int(a[0]), int(a[1])) if st.host else None) and None)
        _add(_gcls, "glUniform1f", "(IF)V", lambda a: (st.make_current(), st.host.gles.glUniform1f(int(a[0]), _f(a[1])) if st.host else None) and None)
        _add(_gcls, "glUniform4f", "(IFFFF)V", lambda a: (st.make_current(), (st.host.gles.glUniform4f(int(a[0]), _f(a[1]), _f(a[2]), _f(a[3]), _f(a[4])) if st.host else st.programs.get(st.cur_program, {}).__setitem__("last_vec4", (_f(a[1]), _f(a[2]), _f(a[3]), _f(a[4]))))) and None)

        def _j_gen_ids(host_fn: str):
            def _fn(a):
                n, arr = int(a[0]), a[1]
                off = int(a[2]) if len(a) > 2 else 0
                if n <= 0:
                    return None
                if st.host is not None:
                    with st.host.lock:
                        st.make_current()
                        c_arr = (ctypes.c_uint * min(128, n))()
                        getattr(st.host.gles, host_fn)(len(c_arr), c_arr)
                        if isinstance(arr, JArray):
                            for i in range(min(len(c_arr), len(arr.data) - off)):
                                arr.data[off + i] = int(c_arr[i])
                elif isinstance(arr, JArray):
                    for i in range(min(n, len(arr.data) - off)):
                        gid = st.next_id; st.next_id += 1
                        arr.data[off + i] = gid
                return None
            return _fn

        _add(_gcls, "glGenBuffers", "(I[II)V", _j_gen_ids("glGenBuffers"))
        _add(_gcls, "glGenTextures", "(I[II)V", _j_gen_ids("glGenTextures"))
        _add(_gcls, "glGenFramebuffers", "(I[II)V", _j_gen_ids("glGenFramebuffers"))

        def _j_bind_buf(a):
            tgt, bid = int(a[0]), int(a[1])
            if tgt == GL_ARRAY_BUFFER:
                st.bound_array_buf = bid
            elif tgt == GL_ELEMENT_ARRAY_BUFFER:
                st.bound_elem_buf = bid
            if st.host is not None:
                with st.host.lock:
                    st.make_current()
                    st.host.gles.glBindBuffer(tgt, bid)
            return None
        _add(_gcls, "glBindBuffer", "(II)V", _j_bind_buf)

        def _j_buf_data(a):
            tgt, sz, buf, usage = int(a[0]), int(a[1]), a[2], int(a[3])
            raw = _nio_to_bytes(buf)
            if sz > 0 and len(raw) > sz:
                raw = raw[:sz]
            if st.host is not None:
                with st.host.lock:
                    st.make_current()
                    cb = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw) if raw else None
                    st.host.gles.glBufferData(tgt, sz, cb, usage)
            else:
                bid = st.bound_array_buf if tgt == GL_ARRAY_BUFFER else st.bound_elem_buf
                if bid:
                    st.buffers[bid] = raw
            return None
        _add(_gcls, "glBufferData", "(IILjava/nio/Buffer;I)V", _j_buf_data)

        _add(_gcls, "glEnableVertexAttribArray", "(I)V",
             lambda a: (st.enabled_attribs.add(int(a[0])), st.make_current(), st.host.gles.glEnableVertexAttribArray(int(a[0])) if st.host else None) and None)
        _add(_gcls, "glDisableVertexAttribArray", "(I)V",
             lambda a: (st.enabled_attribs.discard(int(a[0])), st.make_current(), st.host.gles.glDisableVertexAttribArray(int(a[0])) if st.host else None) and None)

        def _j_vattrib_ptr(a, with_offset: bool = False):
            idx, size, typ, norm, stride = int(a[0]), int(a[1]), int(a[2]), 1 if a[3] else 0, int(a[4])
            if with_offset:
                off = int(a[5])
                st.attribs[idx] = {"size": size, "typ": typ, "norm": norm, "stride": stride, "vbo": st.bound_array_buf, "off": off}
                if st.host is not None and st.bound_array_buf != 0:
                    with st.host.lock:
                        st.make_current()
                        st.host.gles.glVertexAttribPointer(idx, size, typ, norm, stride, ctypes.c_void_p(off))
            else:
                raw = _nio_to_bytes(a[5])
                st.attribs[idx] = {"size": size, "typ": typ, "norm": norm, "stride": stride, "vbo": 0, "client_bytes": raw}
                if st.host is not None and raw:
                    with st.host.lock:
                        st.make_current()
                        vbo = st._scratch_vbos.get(idx)
                        if not vbo:
                            ca = (ctypes.c_uint * 1)()
                            st.host.gles.glGenBuffers(1, ca)
                            vbo = int(ca[0])
                            st._scratch_vbos[idx] = vbo
                        st.host.gles.glBindBuffer(GL_ARRAY_BUFFER, vbo)
                        cb = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
                        st.host.gles.glBufferData(GL_ARRAY_BUFFER, len(raw), cb, GL_STREAM_DRAW)
                        st.host.gles.glVertexAttribPointer(idx, size, typ, norm, stride, None)
                        st.host.gles.glBindBuffer(GL_ARRAY_BUFFER, st.bound_array_buf)
            return None
        _add(_gcls, "glVertexAttribPointer", "(IIIZII)V", lambda a: _j_vattrib_ptr(a, True))
        _add(_gcls, "glVertexAttribPointer", "(IIIZILjava/nio/Buffer;)V", lambda a: _j_vattrib_ptr(a, False))

        def _j_draw_arrays(a):
            mode, first, cnt = int(a[0]), int(a[1]), int(a[2])
            if st.host is not None:
                with st.host.lock:
                    st.make_current()
                    st.host.gles.glDrawArrays(mode, first, cnt)
            else:
                st._soft_draw_arrays(mode, first, cnt)
            return None
        _add(_gcls, "glDrawArrays", "(III)V", _j_draw_arrays)

        def _j_read_pixels(a):
            rx, ry, rw, rh, fmt, typ, buf = int(a[0]), int(a[1]), int(a[2]), int(a[3]), int(a[4]), int(a[5]), a[6]
            if rw <= 0 or rh <= 0 or not isinstance(buf, JObject):
                return None
            need = min(rw * rh * 4, 4 * 1024 * 1024)
            if st.host is not None:
                cb = (ctypes.c_ubyte * need)()
                with st.host.lock:
                    st.make_current()
                    st.host.gles.glPixelStorei(0x0D05, 1)
                    st.host.gles.glReadPixels(rx, ry, rw, rh, fmt, typ, cb)
                raw = bytes(cb)
            else:
                st.make_current()
                raw = st.soft_img.transpose(Image.FLIP_TOP_BOTTOM).crop((rx, ry, rx + rw, ry + rh)).tobytes()[:need] if st.soft_img else bytes(need)
            buf.fields["_bytes"] = raw
            return None
        _add(_gcls, "glReadPixels", "(IIIIIIILjava/nio/Buffer;)V", _j_read_pixels)

        def _j_gen_ids(store: Dict[int, dict], a) -> None:
            cnt = int(a[0]) if a else 0
            arr = a[1] if len(a) > 1 else None
            off = int(a[2]) if len(a) > 2 else 0
            for i in range(max(0, cnt)):
                gid = st.next_id
                st.next_id += 1
                store[gid] = {}
                if isinstance(arr, JArray):
                    while off + i >= len(arr.data):
                        arr.data.append(0)
                    arr.data[off + i] = gid

        def _j_del_ids(store: Dict[int, dict], a) -> None:
            cnt = int(a[0]) if a else 0
            arr = a[1] if len(a) > 1 else None
            off = int(a[2]) if len(a) > 2 else 0
            if isinstance(arr, JArray):
                for i in range(max(0, cnt)):
                    if off + i < len(arr.data):
                        store.pop(int(arr.data[off + i]), None)

        def _j_tex_image_2d(a):
            if len(a) < 9:
                return None
            w, h = max(1, min(2048, int(a[3]))), max(1, min(2048, int(a[4])))
            raw = _nio_to_bytes(a[8])
            tid = st.bound_tex_2d.get(st.active_tex_unit, 0)
            if tid:
                tex = st.textures.setdefault(tid, {})
                tex["w"], tex["h"] = w, h
                if raw and len(raw) >= w * h * 4:
                    tex["img"] = Image.frombytes("RGBA", (w, h), raw[:w * h * 4])
                elif raw and len(raw) >= w * h * 3:
                    tex["img"] = Image.frombytes("RGB", (w, h), raw[:w * h * 3]).convert("RGBA")
                else:
                    tex["img"] = Image.new("RGBA", (w, h), (180, 200, 220, 255))
            return None

        def _j_tex_sub_image_2d(a):
            if len(a) < 9:
                return None
            xoff, yoff, w, h = int(a[2]), int(a[3]), max(1, int(a[4])), max(1, int(a[5]))
            raw = _nio_to_bytes(a[8])
            tid = st.bound_tex_2d.get(st.active_tex_unit, 0)
            tex = st.textures.get(tid) if tid else None
            if tex and isinstance(tex.get("img"), Image.Image) and raw and len(raw) >= w * h * 4:
                sub = Image.frombytes("RGBA", (w, h), raw[:w * h * 4])
                tex["img"].paste(sub, (max(0, xoff), max(0, yoff)))
            return None

        def _j_fbo_tex2d(a):
            # glFramebufferTexture2D(target, attachment, textarget, texture, level)
            if len(a) < 5:
                return None
            tid = int(a[3])
            if st.bound_fbo:
                st.fbos.setdefault(st.bound_fbo, {})["color_tex"] = tid
                if tid and tid in st.textures and "img" not in st.textures[tid]:
                    st.textures[tid]["img"] = Image.new("RGBA", (st.surf_w, st.surf_h), (0, 0, 0, 255))
            return None

        def _j_draw_elements(a):
            if len(a) < 4:
                return None
            mode, cnt, typ = int(a[0]), int(a[1]), int(a[2])
            if isinstance(a[3], int):
                off = int(a[3])
                if st.host is not None:
                    fn = getattr(st.host.gles, "glDrawElements", None)
                    if fn:
                        with st.host.lock:
                            st.make_current()
                            fn(mode, cnt, typ, ctypes.c_void_p(off))
                        return None
                st._soft_draw_elements(mode, cnt, typ, None, off)
            else:
                raw = _nio_to_bytes(a[3])
                st._soft_draw_elements(mode, cnt, typ, raw, 0)
            return None

        _add(_gcls, "glDrawElements", "(IIII)V", _j_draw_elements)
        _add(_gcls, "glDrawElements", "(IIILjava/nio/Buffer;)V", _j_draw_elements)
        _add(_gcls, "glActiveTexture", "(I)V", lambda a: (setattr(st, "active_tex_unit", int(a[0])), st.make_current(), getattr(st.host.gles, "glActiveTexture", lambda *_: None)(int(a[0])) if st.host else None) and None)
        _add(_gcls, "glGenTextures", "(I[II)V", lambda a: _j_gen_ids(st.textures, a))
        _add(_gcls, "glDeleteTextures", "(I[II)V", lambda a: _j_del_ids(st.textures, a))
        _add(_gcls, "glBindTexture", "(II)V", lambda a: (st.bound_tex_2d.__setitem__(st.active_tex_unit, int(a[1])), st.make_current(), getattr(st.host.gles, "glBindTexture", lambda *_: None)(int(a[0]), int(a[1])) if st.host else None) and None)
        _add(_gcls, "glTexParameteri", "(III)V", lambda a: (st.make_current(), getattr(st.host.gles, "glTexParameteri", lambda *_: None)(int(a[0]), int(a[1]), int(a[2])) if st.host else None) and None)
        _add(_gcls, "glTexImage2D", "(IIIIIIIILjava/nio/Buffer;)V", _j_tex_image_2d)
        _add(_gcls, "glTexSubImage2D", "(IIIIIIIILjava/nio/Buffer;)V", _j_tex_sub_image_2d)
        _add(_gcls, "glGenFramebuffers", "(I[II)V", lambda a: _j_gen_ids(st.fbos, a))
        _add(_gcls, "glDeleteFramebuffers", "(I[II)V", lambda a: _j_del_ids(st.fbos, a))
        _add(_gcls, "glBindFramebuffer", "(II)V", lambda a: (setattr(st, "bound_fbo", int(a[1])), st.make_current(), getattr(st.host.gles, "glBindFramebuffer", lambda *_: None)(int(a[0]), int(a[1])) if st.host else None) and None)
        _add(_gcls, "glFramebufferTexture2D", "(IIIII)V", _j_fbo_tex2d)
        _add(_gcls, "glCheckFramebufferStatus", "(I)I", lambda a: int(getattr(st.host.gles, "glCheckFramebufferStatus", lambda *_: GL_FRAMEBUFFER_COMPLETE)(int(a[0]))) if st.host else GL_FRAMEBUFFER_COMPLETE)
        _add(_gcls, "glGenRenderbuffers", "(I[II)V", lambda a: _j_gen_ids(st.rbos, a))
        _add(_gcls, "glDeleteRenderbuffers", "(I[II)V", lambda a: _j_del_ids(st.rbos, a))
        _add(_gcls, "glBindRenderbuffer", "(II)V", lambda a: setattr(st, "bound_rbo", int(a[1])) if len(a) > 1 else None)
        _add(_gcls, "glRenderbufferStorage", "(IIII)V", lambda a: st.rbos.setdefault(st.bound_rbo, {}).update({"fmt": int(a[1]), "w": int(a[2]), "h": int(a[3])}) if st.bound_rbo else None)
        _add(_gcls, "glFramebufferRenderbuffer", "(IIII)V", lambda a: st.fbos.setdefault(st.bound_fbo, {}).update({"rbo": int(a[3])}) if st.bound_fbo else None)
        _add(_gcls, "glGenVertexArrays", "(I[II)V", lambda a: _j_gen_ids(st.vaos, a))
        _add(_gcls, "glDeleteVertexArrays", "(I[II)V", lambda a: _j_del_ids(st.vaos, a))
        _add(_gcls, "glBindVertexArray", "(I)V", lambda a: setattr(st, "bound_vao", int(a[0])) if a else None)
        _add(_gcls, "glBindBufferBase", "(III)V", lambda a: st.ubo_bindings.__setitem__(int(a[1]), int(a[2])) if len(a) > 2 else None)
        _add(_gcls, "glGetUniformBlockIndex", "(ILjava/lang/String;)I", lambda a: 0)
        _add(_gcls, "glUniformBlockBinding", "(III)V", lambda a: None)

    # ---- 2. EGL14 ----
    E14 = "Landroid/opengl/EGL14;"
    ED = "Landroid/opengl/EGLDisplay;"
    EC = "Landroid/opengl/EGLContext;"
    ES = "Landroid/opengl/EGLSurface;"
    ECF = "Landroid/opengl/EGLConfig;"

    _add(E14, "eglGetDisplay", f"(I){ED}", lambda a: JObject(ED, {"_h": 1}))
    _add(E14, "eglInitialize", f"({ED}[II[II)Z", lambda a: (st.make_current(), 1)[1])
    _add(E14, "eglChooseConfig", f"({ED}[II[{ECF}II[II)Z",
         lambda a: (a[3].data.__setitem__(int(a[4]), JObject(ECF, {"_h": 1})) if len(a) > 4 and isinstance(a[3], JArray) and a[3].data else None,
                    a[6].data.__setitem__(int(a[7]), 1) if len(a) > 7 and isinstance(a[6], JArray) and a[6].data else None, 1)[2])
    _add(E14, "eglCreateWindowSurface", f"({ED}{ECF}Ljava/lang/Object;[II){ES}",
         lambda a: JObject(ES, {"_w": st.surf_w, "_h": st.surf_h, "_view": a[2].fields.get("$view") if len(a) > 2 and isinstance(a[2], JObject) else None}))
    _add(E14, "eglCreatePbufferSurface", f"({ED}{ECF}[II){ES}", lambda a: JObject(ES, {"_w": st.surf_w, "_h": st.surf_h}))
    _add(E14, "eglCreateContext", f"({ED}{ECF}{EC}[II){EC}", lambda a: JObject(EC, {"_h": 1}))
    _add(E14, "eglMakeCurrent", f"({ED}{ES}{ES}{EC})Z", lambda a: (st.make_current(), 1)[1])
    _add(E14, "eglSwapBuffers", f"({ED}{ES})Z",
         lambda a: (st.swap_and_publish(target_node=(a[1].fields.get("_view") if len(a) > 1 and isinstance(a[1], JObject) else None)), 1)[1])
    _add(E14, "eglGetError", "()I", lambda a: 0x3000)

    # ---- 3. GLSurfaceView & SurfaceTexture ----
    GLSV = "Landroid/opengl/GLSurfaceView;"
    GLSVR = "Landroid/opengl/GLSurfaceView$Renderer;"
    for _init_sig in ("(Landroid/content/Context;)V", "(Landroid/content/Context;Landroid/util/AttributeSet;)V"):
        _add(GLSV, "<init>", _init_sig, lambda a: a[0] if a else None)
    _add(GLSV, "setEGLContextClientVersion", "(I)V",
         lambda a: a[0].fields.__setitem__("_egl_ver", int(a[1])) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(GLSV, "setRenderer", f"({GLSVR})V",
         lambda a: a[0].fields.__setitem__("_renderer", a[1]) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(GLSV, "setRenderMode", "(I)V",
         lambda a: a[0].fields.__setitem__("_render_mode", int(a[1])) if len(a) > 1 and isinstance(a[0], JObject) else None)

    def _glsv_req_render(a):
        if a and isinstance(a[0], JObject):
            nd = a[0].fields.get("$view")
            bx, by, bw, bh = getattr(nd, "bounds", (0, 0, _DEFAULT_W, _DEFAULT_H)) if nd is not None else (0, 0, _DEFAULT_W, _DEFAULT_H)
            render_gl_surface_view(stubs, nd, a[0], max(1, int(bw or _DEFAULT_W)), max(1, int(bh or _DEFAULT_H)))
        return None
    _add(GLSV, "requestRender", "()V", _glsv_req_render)
    _add(GLSV, "onResume", "()V", lambda a: None)
    _add(GLSV, "onPause", "()V", lambda a: None)

    STX = "Landroid/graphics/SurfaceTexture;"
    _add(STX, "<init>", "(I)V", lambda a: a[0] if a else None)
    _add(STX, "setDefaultBufferSize", "(II)V",
         lambda a: a[0].fields.update({"_w": int(a[1]), "_h": int(a[2])}) if len(a) > 2 and isinstance(a[0], JObject) else None)
    _add(STX, "updateTexImage", "()V", lambda a: None)
    _add(STX, "release", "()V", lambda a: None)
    _add(STX, "getTransformMatrix", "([F)V",
         lambda a: (a[1].data.__setslice__(0, 16, [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]) if len(a) > 1 and isinstance(a[1], JArray) and len(a[1].data) >= 16 else None))
    _add(STX, "setOnFrameAvailableListener", "(Landroid/graphics/SurfaceTexture$OnFrameAvailableListener;)V",
         lambda a: a[0].fields.__setitem__("_frame_listener", a[1]) if len(a) > 1 and isinstance(a[0], JObject) else None)
    return st
