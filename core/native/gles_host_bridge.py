# -*- coding: utf-8 -*-
"""core.native.gles_host_bridge — Native EGL + GLESv2/v3 + ANativeWindow Host-FFI-Bridge.

Bindet native Android-ARM64-Grafikaufrufe (`libEGL.so`, `libGLESv2.so`, `libGLESv3.so`,
`libandroid.so`, `libnativewindow.so`) ohne ADB direkt in unserem Glas-Simulator:
  1. Primaeres Backend (`host_egl`): Sucht automatisch eine ladbare 64-Bit-Host-Bibliothek
     von Google SwiftShader / ANGLE (`libEGL.dll` + `libGLESv2.dll` unter Windows bzw.
     `libEGL.so.1` + `libGLESv2.so.2` unter Linux), initialisiert ein Offscreen-Pbuffer-Display,
     fuehrt echte Shader-Kompilierung, Draw-Calls und FBO-Operationen auf dem Host aus
     und liest den fertigen RGBA-Framebuffer bei `eglSwapBuffers` als PNG zurueck.
  2. Deterministisches Software-Fallback (`soft_fb`): Reine Python+Pillow-Pipeline
     (EGL + GLES2-State-Machine + Software-Dreieck-/Clear-Rasterizer), falls keine Host-DLL
     gefunden wird oder `force_software=True` gesetzt ist.
  3. `ANativeWindow_*` + `AChoreographer_*`: Direktes Lock/UnlockAndPost-Pixel-Publishing
     in den Simulator-`ViewTree` (`DisplayTab`).

Zielagnostisch, idempotent, schuetzt vorhandene Custom-/Plugin-Handler.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import io
import os
import struct
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

_M64 = (1 << 64) - 1
_M32 = 0xFFFFFFFF

_DEFAULT_W = 380
_DEFAULT_H = 800
_MAX_SURF_W = 2048
_MAX_SURF_H = 2400

# --- EGL Constants ---
EGL_FALSE = 0
EGL_TRUE = 1
EGL_SUCCESS = 0x3000
EGL_NOT_INITIALIZED = 0x3001
EGL_BAD_CONFIG = 0x3005
EGL_BAD_CONTEXT = 0x3006
EGL_BAD_PARAMETER = 0x300C
EGL_BAD_SURFACE = 0x300D
EGL_BUFFER_SIZE = 0x3020
EGL_ALPHA_SIZE = 0x3021
EGL_BLUE_SIZE = 0x3022
EGL_GREEN_SIZE = 0x3023
EGL_RED_SIZE = 0x3024
EGL_DEPTH_SIZE = 0x3025
EGL_STENCIL_SIZE = 0x3026
EGL_CONFIG_ID = 0x3028
EGL_MAX_PBUFFER_WIDTH = 0x302C
EGL_MAX_PBUFFER_HEIGHT = 0x302A
EGL_NATIVE_VISUAL_ID = 0x302E
EGL_SURFACE_TYPE = 0x3033
EGL_NONE = 0x3038
EGL_RENDERABLE_TYPE = 0x3040
EGL_PBUFFER_BIT = 0x0001
EGL_WINDOW_BIT = 0x0004
EGL_OPENGL_ES2_BIT = 0x0004
EGL_OPENGL_ES3_BIT = 0x0040
EGL_VENDOR = 0x3053
EGL_VERSION = 0x3054
EGL_EXTENSIONS = 0x3055
EGL_HEIGHT = 0x3056
EGL_WIDTH = 0x3057
EGL_DRAW = 0x3059
EGL_READ = 0x305A
EGL_CLIENT_APIS = 0x308D
EGL_CONTEXT_CLIENT_VERSION = 0x3098
EGL_OPENGL_ES_API = 0x30A0

# --- GLES Constants ---
GL_NO_ERROR = 0
GL_INVALID_ENUM = 0x0500
GL_INVALID_VALUE = 0x0501
GL_INVALID_OPERATION = 0x0502
GL_POINTS = 0x0000
GL_LINES = 0x0001
GL_LINE_LOOP = 0x0002
GL_LINE_STRIP = 0x0003
GL_TRIANGLES = 0x0004
GL_TRIANGLE_STRIP = 0x0005
GL_TRIANGLE_FAN = 0x0006
GL_BYTE = 0x1400
GL_UNSIGNED_BYTE = 0x1401
GL_SHORT = 0x1402
GL_UNSIGNED_SHORT = 0x1403
GL_INT = 0x1404
GL_UNSIGNED_INT = 0x1405
GL_FLOAT = 0x1406
GL_RGBA = 0x1908
GL_VENDOR = 0x1F00
GL_RENDERER = 0x1F01
GL_VERSION = 0x1F02
GL_SHADING_LANGUAGE_VERSION = 0x8B8C
GL_EXTENSIONS = 0x1F03
GL_COLOR_BUFFER_BIT = 0x4000
GL_VIEWPORT = 0x0BA2
GL_MAX_TEXTURE_SIZE = 0x0D33
GL_MAX_VIEWPORT_DIMS = 0x0D3A
GL_ARRAY_BUFFER = 0x8892
GL_ELEMENT_ARRAY_BUFFER = 0x8893
GL_STREAM_DRAW = 0x88E0
GL_STATIC_DRAW = 0x88E4
GL_FRAGMENT_SHADER = 0x8B30
GL_VERTEX_SHADER = 0x8B31
GL_COMPILE_STATUS = 0x8B81
GL_LINK_STATUS = 0x8B82
GL_FRAMEBUFFER_COMPLETE = 0x8CD5
GL_MAX_VERTEX_ATTRIBS = 0x8869
GL_CURRENT_PROGRAM = 0x8B8D
GL_ARRAY_BUFFER_BINDING = 0x8894
GL_FRAMEBUFFER_BINDING = 0x8CA6
GL_NUM_EXTENSIONS = 0x821D
GL_MAJOR_VERSION = 0x821B
GL_MINOR_VERSION = 0x821C

# ANativeWindow PixelFormats
WINDOW_FORMAT_RGBA_8888 = 1
WINDOW_FORMAT_RGBX_8888 = 2
WINDOW_FORMAT_RGB_565 = 4

_GL_TYPE_SIZE = {
    GL_BYTE: 1,
    GL_UNSIGNED_BYTE: 1,
    GL_SHORT: 2,
    GL_UNSIGNED_SHORT: 2,
    GL_INT: 4,
    GL_UNSIGNED_INT: 4,
    GL_FLOAT: 4,
}


def _u64(cpu, idx: int) -> int:
    if idx < 8:
        return int(cpu.x[idx]) & _M64
    sp = int(getattr(cpu, "sp", 0) or 0) & _M64
    if not sp:
        return 0
    return int.from_bytes(cpu.m.rb(sp + (idx - 8) * 8, 8), "little") & _M64


def _i32(cpu, idx: int) -> int:
    v = _u64(cpu, idx) & _M32
    return v - 0x100000000 if (v & 0x80000000) else v


def _u32(cpu, idx: int) -> int:
    return _u64(cpu, idx) & _M32


def _f32(cpu, idx: int) -> float:
    try:
        raw = cpu.vget(idx, 4)
        return float(struct.unpack("<f", bytes(raw))[0])
    except Exception:
        return 0.0


def _read_cstr(cpu, addr: int, max_len: int = 65536) -> bytes:
    a = int(addr) & _M64
    if a == 0:
        return b""
    out = bytearray()
    while len(out) < max_len:
        chunk = bytes(cpu.m.rb(a + len(out), min(256, max_len - len(out))))
        z = chunk.find(0)
        if z >= 0:
            out.extend(chunk[:z])
            break
        out.extend(chunk)
    return bytes(out)


def _read_bytes(cpu, addr: int, nbytes: int) -> bytes:
    a = int(addr) & _M64
    if a == 0 or nbytes <= 0:
        return b""
    return bytes(cpu.m.rb(a, min(int(nbytes), 32 * 1024 * 1024)))


def _write_i32(cpu, addr: int, val: int) -> None:
    a = int(addr) & _M64
    if a:
        cpu.m.wb(a, struct.pack("<i", int(val)))


def _write_u32(cpu, addr: int, val: int) -> None:
    a = int(addr) & _M64
    if a:
        cpu.m.wb(a, struct.pack("<I", int(val) & _M32))


def _write_u64(cpu, addr: int, val: int) -> None:
    a = int(addr) & _M64
    if a:
        cpu.m.wb(a, (int(val) & _M64).to_bytes(8, "little"))


def _read_attr_list(cpu, addr: int, max_items: int = 64) -> List[int]:
    a = int(addr) & _M64
    if a == 0:
        return []
    out: List[int] = []
    for i in range(0, max_items, 2):
        key = struct.unpack("<i", bytes(cpu.m.rb(a + i * 4, 4)))[0]
        if key == EGL_NONE:
            out.append(EGL_NONE)
            break
        val = struct.unpack("<i", bytes(cpu.m.rb(a + (i + 1) * 4, 4)))[0]
        out.extend((key, val))
    return out


def _encode_rgba_png(rgba: bytes, width: int, height: int, flip_y: bool = False) -> bytes:
    w = max(1, min(_MAX_SURF_W, int(width)))
    h = max(1, min(_MAX_SURF_H, int(height)))
    need = w * h * 4
    if len(rgba) < need:
        rgba = rgba + bytes(need - len(rgba))
    elif len(rgba) > need:
        rgba = rgba[:need]
    im = Image.frombytes("RGBA", (w, h), rgba)
    if flip_y:
        im = im.transpose(Image.FLIP_TOP_BOTTOM)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _candidate_host_dirs() -> List[str]:
    """Liefert priorisierte Verzeichnis-Kandidaten fuer Host SwiftShader/ANGLE DLLs."""
    dirs: List[str] = []
    for env_k in ("AGY_EGL_DIR", "SWIFTSHADER_DIR"):
        v = os.environ.get(env_k)
        if v and os.path.isdir(v):
            dirs.append(v)

    if os.name == "nt":
        for root_env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
            rv = os.environ.get(root_env)
            if rv:
                for sub in (r"emulator\lib64\gles_swiftshader", r"emulator\lib64\gles_angle"):
                    p = os.path.join(rv, sub)
                    if os.path.isdir(p):
                        dirs.append(p)
        local_sdk = os.path.join(os.path.expanduser("~"), "AppData", "Local", "Android", "Sdk")
        for sub in (r"emulator\lib64\gles_swiftshader", r"emulator\lib64\gles_angle"):
            p = os.path.join(local_sdk, sub)
            if os.path.isdir(p):
                dirs.append(p)
        jb_dirs = [
            r"C:\Program Files\Android\Android Studio\jbr\bin",
        ]
        jb_root = r"C:\Program Files\JetBrains"
        if os.path.isdir(jb_root):
            try:
                for ent in sorted(os.listdir(jb_root), reverse=True):
                    p = os.path.join(jb_root, ent, "jbr", "bin")
                    if os.path.isdir(p):
                        jb_dirs.append(p)
            except OSError:
                pass
        dirs.extend(jb_dirs)
        for browser_base in (
            r"C:\Program Files\Google\Chrome\Application",
            r"C:\Program Files (x86)\Microsoft\Edge\Application",
            r"C:\Program Files\Microsoft\Edge\Application",
        ):
            if os.path.isdir(browser_base):
                try:
                    for sub in sorted(os.listdir(browser_base), reverse=True):
                        p = os.path.join(browser_base, sub)
                        if os.path.isfile(os.path.join(p, "libEGL.dll")):
                            dirs.append(p)
                            break
                except OSError:
                    pass
    seen = set()
    uniq: List[str] = []
    for d in dirs:
        norm = os.path.normcase(os.path.abspath(d))
        if norm not in seen and os.path.isdir(d):
            seen.add(norm)
            uniq.append(d)
    return uniq


class _HostEglLibrary:
    """Kapselt die geladene Host-SwiftShader/ANGLE `libEGL` + `libGLESv2` via ctypes."""

    def __init__(self, egl_lib: Any, gles_lib: Any, source_dir: str):
        self.egl = egl_lib
        self.gles = gles_lib
        self.source_dir = source_dir
        self._bind_prototypes()
        dpy = self.egl.eglGetDisplay(None)
        if not dpy:
            raise RuntimeError("eglGetDisplay(DEFAULT) returned NULL")
        maj = ctypes.c_int(0)
        minv = ctypes.c_int(0)
        if not self.egl.eglInitialize(dpy, ctypes.byref(maj), ctypes.byref(minv)):
            raise RuntimeError("eglInitialize failed")
        self.default_host_dpy = int(dpy)
        self.egl_version_tuple = (int(maj.value), int(minv.value))
        self.lock = threading.RLock()

    def _proto(self, lib, name, restype, argtypes):
        fn = getattr(lib, name, None)
        if fn is not None:
            fn.restype = restype
            fn.argtypes = argtypes
        return fn

    def _bind_prototypes(self) -> None:
        p = self._proto
        vp = ctypes.c_void_p
        ci = ctypes.c_int
        cu = ctypes.c_uint
        cf = ctypes.c_float
        cp = ctypes.c_char_p

        # EGL
        p(self.egl, "eglGetDisplay", vp, [vp])
        p(self.egl, "eglInitialize", cu, [vp, ctypes.POINTER(ci), ctypes.POINTER(ci)])
        p(self.egl, "eglTerminate", cu, [vp])
        p(self.egl, "eglGetError", ci, [])
        p(self.egl, "eglQueryString", cp, [vp, ci])
        p(self.egl, "eglBindAPI", cu, [cu])
        p(self.egl, "eglQueryAPI", cu, [])
        p(self.egl, "eglGetConfigs", cu, [vp, ctypes.POINTER(vp), ci, ctypes.POINTER(ci)])
        p(self.egl, "eglChooseConfig", cu, [vp, ctypes.POINTER(ci), ctypes.POINTER(vp), ci, ctypes.POINTER(ci)])
        p(self.egl, "eglGetConfigAttrib", cu, [vp, vp, ci, ctypes.POINTER(ci)])
        p(self.egl, "eglCreatePbufferSurface", vp, [vp, vp, ctypes.POINTER(ci)])
        p(self.egl, "eglDestroySurface", cu, [vp, vp])
        p(self.egl, "eglQuerySurface", cu, [vp, vp, ci, ctypes.POINTER(ci)])
        p(self.egl, "eglCreateContext", vp, [vp, vp, vp, ctypes.POINTER(ci)])
        p(self.egl, "eglDestroyContext", cu, [vp, vp])
        p(self.egl, "eglMakeCurrent", cu, [vp, vp, vp, vp])
        p(self.egl, "eglSwapBuffers", cu, [vp, vp])
        p(self.egl, "eglSwapInterval", cu, [vp, ci])
        p(self.egl, "eglWaitGL", cu, [])
        p(self.egl, "eglWaitNative", cu, [ci])
        p(self.egl, "eglWaitClient", cu, [])

        # GLESv2/v3
        p(self.gles, "glGetError", cu, [])
        p(self.gles, "glGetString", cp, [cu])
        p(self.gles, "glGetStringi", cp, [cu, cu])
        p(self.gles, "glGetIntegerv", None, [cu, ctypes.POINTER(ci)])
        p(self.gles, "glGetFloatv", None, [cu, ctypes.POINTER(cf)])
        p(self.gles, "glGetBooleanv", None, [cu, ctypes.POINTER(ctypes.c_ubyte)])
        p(self.gles, "glViewport", None, [ci, ci, ci, ci])
        p(self.gles, "glScissor", None, [ci, ci, ci, ci])
        p(self.gles, "glEnable", None, [cu])
        p(self.gles, "glDisable", None, [cu])
        p(self.gles, "glIsEnabled", ctypes.c_ubyte, [cu])
        p(self.gles, "glClearColor", None, [cf, cf, cf, cf])
        p(self.gles, "glClearDepthf", None, [cf])
        p(self.gles, "glClearStencil", None, [ci])
        p(self.gles, "glClear", None, [cu])
        p(self.gles, "glColorMask", None, [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte])
        p(self.gles, "glDepthMask", None, [ctypes.c_ubyte])
        p(self.gles, "glDepthFunc", None, [cu])
        p(self.gles, "glDepthRangef", None, [cf, cf])
        p(self.gles, "glBlendFunc", None, [cu, cu])
        p(self.gles, "glBlendFuncSeparate", None, [cu, cu, cu, cu])
        p(self.gles, "glBlendEquation", None, [cu])
        p(self.gles, "glBlendEquationSeparate", None, [cu, cu])
        p(self.gles, "glBlendColor", None, [cf, cf, cf, cf])
        p(self.gles, "glCullFace", None, [cu])
        p(self.gles, "glFrontFace", None, [cu])
        p(self.gles, "glLineWidth", None, [cf])
        p(self.gles, "glPolygonOffset", None, [cf, cf])
        p(self.gles, "glStencilFunc", None, [cu, ci, cu])
        p(self.gles, "glStencilOp", None, [cu, cu, cu])
        p(self.gles, "glStencilMask", None, [cu])
        p(self.gles, "glPixelStorei", None, [cu, ci])
        p(self.gles, "glFinish", None, [])
        p(self.gles, "glFlush", None, [])
        p(self.gles, "glHint", None, [cu, cu])

        p(self.gles, "glCreateShader", cu, [cu])
        p(self.gles, "glShaderSource", None, [cu, ci, ctypes.POINTER(cp), ctypes.POINTER(ci)])
        p(self.gles, "glCompileShader", None, [cu])
        p(self.gles, "glGetShaderiv", None, [cu, cu, ctypes.POINTER(ci)])
        p(self.gles, "glGetShaderInfoLog", None, [cu, ci, ctypes.POINTER(ci), ctypes.c_void_p])
        p(self.gles, "glDeleteShader", None, [cu])

        p(self.gles, "glCreateProgram", cu, [])
        p(self.gles, "glAttachShader", None, [cu, cu])
        p(self.gles, "glDetachShader", None, [cu, cu])
        p(self.gles, "glLinkProgram", None, [cu])
        p(self.gles, "glValidateProgram", None, [cu])
        p(self.gles, "glGetProgramiv", None, [cu, cu, ctypes.POINTER(ci)])
        p(self.gles, "glGetProgramInfoLog", None, [cu, ci, ctypes.POINTER(ci), ctypes.c_void_p])
        p(self.gles, "glUseProgram", None, [cu])
        p(self.gles, "glDeleteProgram", None, [cu])
        p(self.gles, "glGetAttribLocation", ci, [cu, cp])
        p(self.gles, "glBindAttribLocation", None, [cu, cu, cp])
        p(self.gles, "glGetUniformLocation", ci, [cu, cp])

        p(self.gles, "glUniform1i", None, [ci, ci])
        p(self.gles, "glUniform2i", None, [ci, ci, ci])
        p(self.gles, "glUniform3i", None, [ci, ci, ci, ci])
        p(self.gles, "glUniform4i", None, [ci, ci, ci, ci, ci])
        p(self.gles, "glUniform1f", None, [ci, cf])
        p(self.gles, "glUniform2f", None, [ci, cf, cf])
        p(self.gles, "glUniform3f", None, [ci, cf, cf, cf])
        p(self.gles, "glUniform4f", None, [ci, cf, cf, cf, cf])
        p(self.gles, "glUniform1fv", None, [ci, ci, vp])
        p(self.gles, "glUniform2fv", None, [ci, ci, vp])
        p(self.gles, "glUniform3fv", None, [ci, ci, vp])
        p(self.gles, "glUniform4fv", None, [ci, ci, vp])
        p(self.gles, "glUniform1iv", None, [ci, ci, vp])
        p(self.gles, "glUniformMatrix2fv", None, [ci, ci, ctypes.c_ubyte, vp])
        p(self.gles, "glUniformMatrix3fv", None, [ci, ci, ctypes.c_ubyte, vp])
        p(self.gles, "glUniformMatrix4fv", None, [ci, ci, ctypes.c_ubyte, vp])

        p(self.gles, "glGenBuffers", None, [ci, ctypes.POINTER(cu)])
        p(self.gles, "glDeleteBuffers", None, [ci, ctypes.POINTER(cu)])
        p(self.gles, "glBindBuffer", None, [cu, cu])
        p(self.gles, "glBufferData", None, [cu, ctypes.c_ssize_t, vp, cu])
        p(self.gles, "glBufferSubData", None, [cu, ctypes.c_ssize_t, ctypes.c_ssize_t, vp])
        p(self.gles, "glGenVertexArrays", None, [ci, ctypes.POINTER(cu)])
        p(self.gles, "glDeleteVertexArrays", None, [ci, ctypes.POINTER(cu)])
        p(self.gles, "glBindVertexArray", None, [cu])

        p(self.gles, "glEnableVertexAttribArray", None, [cu])
        p(self.gles, "glDisableVertexAttribArray", None, [cu])
        p(self.gles, "glVertexAttribPointer", None, [cu, ci, cu, ctypes.c_ubyte, ci, vp])
        p(self.gles, "glVertexAttrib1f", None, [cu, cf])
        p(self.gles, "glVertexAttrib2f", None, [cu, cf, cf])
        p(self.gles, "glVertexAttrib3f", None, [cu, cf, cf, cf])
        p(self.gles, "glVertexAttrib4f", None, [cu, cf, cf, cf, cf])
        p(self.gles, "glVertexAttribDivisor", None, [cu, cu])

        p(self.gles, "glActiveTexture", None, [cu])
        p(self.gles, "glGenTextures", None, [ci, ctypes.POINTER(cu)])
        p(self.gles, "glDeleteTextures", None, [ci, ctypes.POINTER(cu)])
        p(self.gles, "glBindTexture", None, [cu, cu])
        p(self.gles, "glTexImage2D", None, [cu, ci, ci, ci, ci, ci, cu, cu, vp])
        p(self.gles, "glTexSubImage2D", None, [cu, ci, ci, ci, ci, ci, cu, cu, vp])
        p(self.gles, "glTexParameteri", None, [cu, cu, ci])
        p(self.gles, "glTexParameterf", None, [cu, cu, cf])
        p(self.gles, "glGenerateMipmap", None, [cu])

        p(self.gles, "glGenFramebuffers", None, [ci, ctypes.POINTER(cu)])
        p(self.gles, "glDeleteFramebuffers", None, [ci, ctypes.POINTER(cu)])
        p(self.gles, "glBindFramebuffer", None, [cu, cu])
        p(self.gles, "glFramebufferTexture2D", None, [cu, cu, cu, cu, ci])
        p(self.gles, "glCheckFramebufferStatus", cu, [cu])
        p(self.gles, "glGenRenderbuffers", None, [ci, ctypes.POINTER(cu)])
        p(self.gles, "glDeleteRenderbuffers", None, [ci, ctypes.POINTER(cu)])
        p(self.gles, "glBindRenderbuffer", None, [cu, cu])
        p(self.gles, "glRenderbufferStorage", None, [cu, cu, ci, ci])
        p(self.gles, "glFramebufferRenderbuffer", None, [cu, cu, cu, cu])

        p(self.gles, "glDrawArrays", None, [cu, ci, ci])
        p(self.gles, "glDrawElements", None, [cu, ci, cu, vp])
        p(self.gles, "glDrawArraysInstanced", None, [cu, ci, ci, ci])
        p(self.gles, "glDrawElementsInstanced", None, [cu, ci, cu, vp, ci])
        p(self.gles, "glReadPixels", None, [ci, ci, ci, ci, cu, cu, vp])


_HOST_LIB_CACHE: Optional[_HostEglLibrary] = None
_HOST_LIB_TRIED = False
_HOST_LIB_LOCK = threading.Lock()


def discover_host_gles() -> Optional[_HostEglLibrary]:
    """Sucht und initialisiert einmalig ein 64-Bit Host-SwiftShader/ANGLE-Backend."""
    global _HOST_LIB_CACHE, _HOST_LIB_TRIED
    with _HOST_LIB_LOCK:
        if _HOST_LIB_TRIED:
            return _HOST_LIB_CACHE
        _HOST_LIB_TRIED = True
        for d in _candidate_host_dirs():
            ep = os.path.join(d, "libEGL.dll") if os.name == "nt" else os.path.join(d, "libEGL.so.1")
            gp = os.path.join(d, "libGLESv2.dll") if os.name == "nt" else os.path.join(d, "libGLESv2.so.2")
            if not (os.path.isfile(ep) and os.path.isfile(gp)):
                continue
            try:
                if hasattr(os, "add_dll_directory"):
                    os.add_dll_directory(d)
                egl_lib = ctypes.CDLL(ep)
                gles_lib = ctypes.CDLL(gp)
                _HOST_LIB_CACHE = _HostEglLibrary(egl_lib, gles_lib, d)
                return _HOST_LIB_CACHE
            except Exception:
                continue
        if os.name != "nt":
            try:
                en = ctypes.util.find_library("EGL")
                gn = ctypes.util.find_library("GLESv2")
                if en and gn:
                    _HOST_LIB_CACHE = _HostEglLibrary(ctypes.CDLL(en), ctypes.CDLL(gn), "system")
                    return _HOST_LIB_CACHE
            except Exception:
                pass
        return None


class GlesBridgeState:
    """Pro-Engine-Zustand der native EGL/GLES/ANativeWindow-Bridge."""

    def __init__(self, eng: Any, host: Optional[_HostEglLibrary], stubs: Any = None):
        self.eng = eng
        self.host = host
        self.stubs = stubs
        self.backend_kind = "host_egl" if host is not None else "soft_fb"
        self.next_handle = 0x5000_0001
        self.displays: Dict[int, int] = {}         # guest_dpy -> host_dpy
        self.configs: Dict[int, int] = {}          # guest_cfg -> host_cfg
        self.surfaces: Dict[int, dict] = {}        # guest_surf -> {host_surf, w, h, dpy, img}
        self.contexts: Dict[int, dict] = {}        # guest_ctx -> {host_ctx, dpy, cfg, version}
        self.native_windows: Dict[int, dict] = {}  # guest_anw -> {w, h, fmt, stride, guest_buf, view_node}
        self.str_cache: Dict[str, int] = {}

        self.egl_error = EGL_SUCCESS
        self.egl_api = EGL_OPENGL_ES_API
        self.cur_dpy = 0
        self.cur_draw = 0
        self.cur_read = 0
        self.cur_ctx = 0

        # GLES Client-State (fuer VBO-Offsets vs. Client-Side Pointer & Software-Fallback)
        self.gl_error = GL_NO_ERROR
        self.viewport = (0, 0, _DEFAULT_W, _DEFAULT_H)
        self.clear_color = (0.0, 0.0, 0.0, 1.0)
        self.bound_array_buf = 0
        self.bound_elem_buf = 0
        self.bound_fbo = 0
        self.bound_tex = 0
        self.cur_program = 0
        self.enabled_attribs: set[int] = set()
        self.attribs: Dict[int, dict] = {}          # idx -> {size, typ, norm, stride, ptr, vbo}
        self._scratch_vbos: Dict[int, int] = {}     # attrib idx -> host VBO id
        self._scratch_ebo = 0
        self.buffers: Dict[int, bytes] = {}         # guest/soft buffer id -> bytes
        self.shaders: Dict[int, dict] = {}
        self.programs: Dict[int, dict] = {}
        self.textures: Dict[int, dict] = {}
        self.fbos: Dict[int, dict] = {}
        self.rbos: Dict[int, dict] = {}
        self.vaos: Dict[int, dict] = {}
        self._next_gl_id = 1
        self._uniform_colors: Dict[int, Tuple[int, int, int, int]] = {}
        self.handler_map: Dict[str, Callable] = {}

        self.last_png: bytes = b""
        self.frames: List[bytes] = []

    def alloc_handle(self) -> int:
        h = self.next_handle
        self.next_handle += 1
        return h

    def active_surface(self) -> Optional[dict]:
        return self.surfaces.get(self.cur_draw)

    def cstr_ptr(self, text: str) -> int:
        cached = self.str_cache.get(text)
        if cached:
            return cached
        from core.native.libc_stubs import _libc_alloc
        raw = text.encode("utf-8", errors="replace") + b"\x00"
        ptr = _libc_alloc(self.eng, len(raw), zero=False, align=8)
        if ptr:
            self.eng.cpu.m.wb(ptr, raw)
            self.str_cache[text] = ptr
        return ptr


def _publish_frame_to_view_tree(state: GlesBridgeState, png_bytes: bytes, w: int, h: int, view_node: Any = None) -> None:
    if not png_bytes:
        return
    state.last_png = png_bytes
    state.frames.append(png_bytes)
    if len(state.frames) > 16:
        del state.frames[:-16]
    try:
        state.eng._gles_last_png = png_bytes
    except Exception:
        pass
    stubs = state.stubs if state.stubs is not None else getattr(state.eng, "_stubs", None)
    tree = getattr(stubs, "view_tree", None) if stubs is not None else None
    if tree is None:
        return
    target = view_node
    if target is None and tree.root is not None:
        for nd in tree.root.walk():
            if nd.cls in (
                "SurfaceView", "GLSurfaceView", "TextureView",
                "FlutterView", "FlutterSurfaceView", "FlutterTextureView", "GLSurface",
            ):
                target = nd
                break
        if target is None:
            from core.java.view_tree import ViewNode
            target = ViewNode(
                cls="GLSurface",
                vid=0x61E50001,
                props={"w": w, "h": h, "$fill_max_w": True, "$fill_max_h": True},
            )
            tree.root.add(target)
    if target is not None and hasattr(target, "props"):
        target.props["gles_frame_png"] = png_bytes
        target.props["native_frame_png"] = png_bytes
        target.props["gles_size"] = (int(w), int(h))
        try:
            bk = str(getattr(state, "backend_kind", "") or "GLES/SwiftShader")
            tree._gles_last_png = png_bytes
            if bk in ("host_vk", "soft_vk") or "vk" in bk.lower():
                tree._vulkan_last_png = png_bytes
                tree._vulkan_backend = "Vulkan/SwiftShader" if bk == "host_vk" else f"Vulkan({bk})"
            else:
                tree._gles_backend = "GLES/SwiftShader" if bk == "host_egl" else f"GLES({bk})"
            tree.touch()
        except Exception:
            pass


def _soft_ensure_surf_img(surf: dict) -> Image.Image:
    w = max(1, min(_MAX_SURF_W, int(surf.get("w", _DEFAULT_W))))
    h = max(1, min(_MAX_SURF_H, int(surf.get("h", _DEFAULT_H))))
    im = surf.get("img")
    if im is None or im.size != (w, h):
        im = Image.new("RGBA", (w, h), (0, 0, 0, 255))
        surf["img"] = im
    return im


def _soft_extract_vertices(state: GlesBridgeState, cpu, first: int, count: int, indices: Optional[List[int]] = None) -> List[Tuple[float, float]]:
    att = state.attribs.get(0)
    if not att:
        return []
    ncomp = max(1, min(4, int(att.get("size", 2) or 2)))
    typ = int(att.get("typ", GL_FLOAT) or GL_FLOAT)
    comp_sz = _GL_TYPE_SIZE.get(typ, 4)
    stride = int(att.get("stride", 0) or 0) or (ncomp * comp_sz)
    vbo_id = int(att.get("vbo", 0) or 0)
    ptr = int(att.get("ptr", 0) or 0)
    if vbo_id:
        buf = state.buffers.get(vbo_id, b"")
    else:
        max_idx = max(indices) if indices else (first + max(0, count) - 1)
        need = max(0, (max_idx + 1) * stride + ncomp * comp_sz)
        buf = _read_bytes(cpu, ptr, min(need, 4 * 1024 * 1024))
        ptr = 0
    order = indices if indices is not None else list(range(first, first + count))
    pts: List[Tuple[float, float]] = []
    for vi in order:
        off = ptr + vi * stride
        if off < 0 or off + 2 * comp_sz > len(buf):
            continue
        if typ == GL_FLOAT:
            vx, vy = struct.unpack_from("<ff", buf, off)
        elif typ == GL_SHORT:
            vx, vy = struct.unpack_from("<hh", buf, off)
        else:
            vx, vy = 0.0, 0.0
        pts.append((float(vx), float(vy)))
    return pts


def _soft_infer_draw_color(state: GlesBridgeState) -> Tuple[int, int, int, int]:
    """Ermittelt Zeichenfarbe aus Fragment-Shader-Quelle oder gesetztem vec4-Uniform."""
    prog = state.programs.get(state.cur_program)
    if prog:
        if prog.get("last_vec4"):
            r, g, b, a = prog["last_vec4"]
            return (
                max(0, min(255, int(round(r * 255)))),
                max(0, min(255, int(round(g * 255)))),
                max(0, min(255, int(round(b * 255)))),
                max(0, min(255, int(round(a * 255)))),
            )
        for sid in prog.get("shaders", ()):
            sh = state.shaders.get(sid)
            if not sh:
                continue
            src = sh.get("src", "")
            # Einfache Heuristik fuer `gl_FragColor = vec4(r, g, b, a)` im Software-Fallback
            import re
            m = re.search(r"gl_FragColor\s*=\s*vec4\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*\)", src)
            if m:
                return tuple(max(0, min(255, int(round(float(m.group(i)) * 255)))) for i in range(1, 5))
    return (255, 0, 0, 255)


def _soft_draw(state: GlesBridgeState, cpu, mode: int, first: int, count: int, indices: Optional[List[int]] = None) -> None:
    surf = state.active_surface()
    if surf is None or count <= 0:
        return
    im = _soft_ensure_surf_img(surf)
    w, h = im.size
    vx, vy, vw, vh = state.viewport
    vw = max(1, vw or w)
    vh = max(1, vh or h)
    pts_ndc = _soft_extract_vertices(state, cpu, first, count, indices=indices)
    if not pts_ndc:
        return

    def _to_px(nx: float, ny: float) -> Tuple[float, float]:
        px = vx + (nx + 1.0) * 0.5 * vw
        py = h - (vy + (ny + 1.0) * 0.5 * vh)
        return (px, py)

    px_pts = [_to_px(nx, ny) for nx, ny in pts_ndc]
    col = _soft_infer_draw_color(state)
    draw = ImageDraw.Draw(im, "RGBA")
    if mode == GL_TRIANGLES:
        for i in range(0, len(px_pts) - 2, 3):
            draw.polygon([px_pts[i], px_pts[i + 1], px_pts[i + 2]], fill=col)
    elif mode == GL_TRIANGLE_STRIP and len(px_pts) >= 3:
        for i in range(len(px_pts) - 2):
            draw.polygon([px_pts[i], px_pts[i + 1], px_pts[i + 2]], fill=col)
    elif mode == GL_TRIANGLE_FAN and len(px_pts) >= 3:
        for i in range(1, len(px_pts) - 1):
            draw.polygon([px_pts[0], px_pts[i], px_pts[i + 1]], fill=col)
    elif mode in (GL_LINES, GL_LINE_STRIP, GL_LINE_LOOP) and len(px_pts) >= 2:
        step = 2 if mode == GL_LINES else 1
        for i in range(0, len(px_pts) - 1, step):
            draw.line([px_pts[i], px_pts[i + 1]], fill=col, width=1)
        if mode == GL_LINE_LOOP and len(px_pts) >= 3:
            draw.line([px_pts[-1], px_pts[0]], fill=col, width=1)
    elif mode == GL_POINTS:
        for px, py in px_pts:
            draw.point((px, py), fill=col)


def _sync_client_arrays_to_host(state: GlesBridgeState, cpu, max_verts: int, host: _HostEglLibrary) -> Optional[int]:
    """Laedt Client-Side Vertex-Arrays (vbo==0) bei Bedarf in temporaere Host-VBOs."""
    uploaded_any = False
    mv = max(1, min(65536, int(max_verts)))
    for idx in sorted(state.enabled_attribs):
        att = state.attribs.get(idx)
        if not att or int(att.get("vbo", 0) or 0) != 0:
            continue
        ptr = int(att.get("ptr", 0) or 0)
        if ptr == 0:
            continue
        size = int(att.get("size", 4) or 4)
        typ = int(att.get("typ", GL_FLOAT) or GL_FLOAT)
        norm = 1 if att.get("norm") else 0
        csz = _GL_TYPE_SIZE.get(typ, 4)
        stride = int(att.get("stride", 0) or 0) or (size * csz)
        nbytes = mv * stride
        raw = _read_bytes(cpu, ptr, nbytes)
        if not raw:
            continue
        vbo = state._scratch_vbos.get(idx)
        if not vbo:
            arr = (ctypes.c_uint * 1)()
            host.gles.glGenBuffers(1, arr)
            vbo = int(arr[0])
            state._scratch_vbos[idx] = vbo
        host.gles.glBindBuffer(GL_ARRAY_BUFFER, vbo)
        buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
        host.gles.glBufferData(GL_ARRAY_BUFFER, len(raw), buf, GL_STREAM_DRAW)
        host.gles.glVertexAttribPointer(idx, size, typ, norm, stride, None)
        uploaded_any = True
    if uploaded_any:
        host.gles.glBindBuffer(GL_ARRAY_BUFFER, state.bound_array_buf)
    return 0


def install_gles_host_stubs(
    eng: Any,
    ffi: Any,
    stubs: Any = None,
    *,
    force_software: bool = False,
) -> GlesBridgeState:
    """Registriert native `libEGL.so`-, `libGLESv2.so`-, `libGLESv3.so`- & `libandroid.so`-Handler."""
    existing = getattr(eng, "_gles_bridge", None)
    if isinstance(existing, GlesBridgeState) and (not force_software or existing.backend_kind == "soft_fb"):
        if stubs is not None and existing.stubs is None:
            existing.stubs = stubs
        return existing

    host = None if force_software else discover_host_gles()
    state = GlesBridgeState(eng, host, stubs=stubs if stubs is not None else getattr(eng, "_stubs", None))
    eng._gles_bridge = state
    st_ffi = ffi._st(eng)
    handlers: Dict[str, Callable] = {}

    def _reg(name: str, fn: Callable) -> None:
        handlers[name] = fn
        if name not in st_ffi.handlers:
            ffi.install_named_stub(eng, name)
            ffi.set_handler(eng, name, fn)

    def _ensure_host_current() -> None:
        if host is None:
            return
        hs = state.surfaces.get(state.cur_draw, {}).get("host_surf")
        hr = state.surfaces.get(state.cur_read, {}).get("host_surf") or hs
        hc = state.contexts.get(state.cur_ctx, {}).get("host_ctx")
        hd = state.displays.get(state.cur_dpy) or host.default_host_dpy
        if hd and hc and hs:
            host.egl.eglMakeCurrent(ctypes.c_void_p(hd), ctypes.c_void_p(hs), ctypes.c_void_p(hr), ctypes.c_void_p(hc))

    # =========================================================================
    # 1. libEGL.so
    # =========================================================================
    def _eglGetDisplay(cpu, _f):
        state.egl_error = EGL_SUCCESS
        gd = state.alloc_handle()
        state.displays[gd] = host.default_host_dpy if host else 1
        return gd

    def _eglGetPlatformDisplay(cpu, _f):
        return _eglGetDisplay(cpu, _f)

    def _eglInitialize(cpu, _f):
        dpy = _u64(cpu, 0)
        if dpy not in state.displays:
            state.displays[dpy] = host.default_host_dpy if host else 1
        maj, minv = host.egl_version_tuple if host else (1, 5)
        _write_i32(cpu, _u64(cpu, 1), maj)
        _write_i32(cpu, _u64(cpu, 2), minv)
        state.egl_error = EGL_SUCCESS
        return EGL_TRUE

    def _eglTerminate(cpu, _f):
        state.cur_dpy = state.cur_draw = state.cur_read = state.cur_ctx = 0
        state.egl_error = EGL_SUCCESS
        return EGL_TRUE

    def _eglGetError(cpu, _f):
        err = host.egl.eglGetError() if host else state.egl_error
        state.egl_error = EGL_SUCCESS
        return int(err)

    def _eglQueryString(cpu, _f):
        dpy = _u64(cpu, 0)
        name = _i32(cpu, 1)
        if host is not None:
            hd = state.displays.get(dpy) or host.default_host_dpy
            raw = host.egl.eglQueryString(ctypes.c_void_p(hd), name)
            txt = raw.decode("utf-8", errors="replace") if raw else ""
        else:
            txt = {
                EGL_VENDOR: "Android-RE-Simulator",
                EGL_VERSION: "1.5 SwiftShader-Fallback",
                EGL_CLIENT_APIS: "OpenGL_ES",
                EGL_EXTENSIONS: "EGL_KHR_create_context EGL_KHR_surfaceless_context",
            }.get(name, "")
        return state.cstr_ptr(txt)

    def _eglBindAPI(cpu, _f):
        api = _u32(cpu, 0)
        state.egl_api = api
        if host is not None:
            return int(host.egl.eglBindAPI(api))
        return EGL_TRUE

    def _eglQueryAPI(cpu, _f):
        return int(state.egl_api)

    def _egl_pick_configs(dpy: int, max_cfg: int, host_attrs=None) -> List[int]:
        if max_cfg <= 0:
            max_cfg = 1
        out: List[int] = []
        if host is not None:
            hd = state.displays.get(dpy) or host.default_host_dpy
            if host_attrs is None:
                arr_t = ctypes.c_int * 15
                host_attrs = arr_t(
                    EGL_SURFACE_TYPE, EGL_PBUFFER_BIT,
                    EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
                    EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8,
                    EGL_DEPTH_SIZE, 16, EGL_NONE,
                )
            cfgs_c = (ctypes.c_void_p * max_cfg)()
            num_c = ctypes.c_int(0)
            ok = host.egl.eglChooseConfig(ctypes.c_void_p(hd), host_attrs, cfgs_c, max_cfg, ctypes.byref(num_c))
            if (not ok or num_c.value == 0):
                # Fallback auf minimale Pbuffer-Config auf Host
                min_a = (ctypes.c_int * 5)(EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT, EGL_NONE)
                host.egl.eglChooseConfig(ctypes.c_void_p(hd), min_a, cfgs_c, max_cfg, ctypes.byref(num_c))
            for i in range(min(max_cfg, int(num_c.value))):
                hcfg = int(cfgs_c[i] or 0)
                if hcfg:
                    gcfg = state.alloc_handle()
                    state.configs[gcfg] = hcfg
                    out.append(gcfg)
        else:
            gcfg = state.alloc_handle()
            state.configs[gcfg] = 1
            out.append(gcfg)
        return out

    def _eglChooseConfig(cpu, _f):
        dpy = _u64(cpu, 0)
        attr_ptr = _u64(cpu, 1)
        configs_ptr = _u64(cpu, 2)
        config_size = _i32(cpu, 3)
        num_ptr = _u64(cpu, 4)
        # Guest-Attribute uebersetzen: WINDOW_BIT -> PBUFFER_BIT fuer Offscreen-Host
        g_attrs = _read_attr_list(cpu, attr_ptr)
        cleaned: List[int] = []
        has_surf_type = False
        i = 0
        while i < len(g_attrs):
            k = g_attrs[i]
            if k == EGL_NONE:
                break
            v = g_attrs[i + 1] if i + 1 < len(g_attrs) else 0
            i += 2
            if k == EGL_SURFACE_TYPE:
                v = (v & ~EGL_WINDOW_BIT) | EGL_PBUFFER_BIT
                has_surf_type = True
            cleaned.extend((k, v))
        if not has_surf_type:
            cleaned = [EGL_SURFACE_TYPE, EGL_PBUFFER_BIT] + cleaned
        cleaned.append(EGL_NONE)
        c_attrs = (ctypes.c_int * len(cleaned))(*cleaned)
        if configs_ptr == 0 or config_size <= 0:
            picked = _egl_pick_configs(dpy, 4, host_attrs=c_attrs)
            _write_i32(cpu, num_ptr, len(picked))
            return EGL_TRUE
        picked = _egl_pick_configs(dpy, min(16, config_size), host_attrs=c_attrs)
        for idx, gcfg in enumerate(picked):
            _write_u64(cpu, configs_ptr + idx * 8, gcfg)
        _write_i32(cpu, num_ptr, len(picked))
        state.egl_error = EGL_SUCCESS
        return EGL_TRUE if picked else EGL_FALSE

    def _eglGetConfigs(cpu, _f):
        dpy = _u64(cpu, 0)
        configs_ptr = _u64(cpu, 1)
        config_size = _i32(cpu, 2)
        num_ptr = _u64(cpu, 3)
        picked = _egl_pick_configs(dpy, max(1, min(16, config_size if configs_ptr else 4)))
        if configs_ptr and config_size > 0:
            for idx, gcfg in enumerate(picked[:config_size]):
                _write_u64(cpu, configs_ptr + idx * 8, gcfg)
        _write_i32(cpu, num_ptr, len(picked))
        return EGL_TRUE

    def _eglGetConfigAttrib(cpu, _f):
        dpy, cfg, attr, val_ptr = _u64(cpu, 0), _u64(cpu, 1), _i32(cpu, 2), _u64(cpu, 3)
        if host is not None and cfg in state.configs:
            hd = state.displays.get(dpy) or host.default_host_dpy
            out_v = ctypes.c_int(0)
            ok = host.egl.eglGetConfigAttrib(ctypes.c_void_p(hd), ctypes.c_void_p(state.configs[cfg]), attr, ctypes.byref(out_v))
            if ok:
                val = int(out_v.value)
                if attr == EGL_SURFACE_TYPE:
                    val |= EGL_WINDOW_BIT
                _write_i32(cpu, val_ptr, val)
                return EGL_TRUE
        defaults = {
            EGL_RED_SIZE: 8, EGL_GREEN_SIZE: 8, EGL_BLUE_SIZE: 8, EGL_ALPHA_SIZE: 8,
            EGL_DEPTH_SIZE: 16, EGL_STENCIL_SIZE: 8, EGL_BUFFER_SIZE: 32,
            EGL_SURFACE_TYPE: EGL_WINDOW_BIT | EGL_PBUFFER_BIT,
            EGL_RENDERABLE_TYPE: EGL_OPENGL_ES2_BIT,
            EGL_NATIVE_VISUAL_ID: WINDOW_FORMAT_RGBA_8888,
            EGL_CONFIG_ID: 1,
        }
        _write_i32(cpu, val_ptr, defaults.get(attr, 0))
        return EGL_TRUE

    def _create_pbuffer_internal(dpy: int, cfg: int, w: int, h: int, view_node: Any = None) -> int:
        w = max(1, min(_MAX_SURF_W, int(w or _DEFAULT_W)))
        h = max(1, min(_MAX_SURF_H, int(h or _DEFAULT_H)))
        hs = 0
        if host is not None:
            hd = state.displays.get(dpy) or host.default_host_dpy
            hc = state.configs.get(cfg)
            if not hc:
                hc = state.configs.get(_egl_pick_configs(dpy, 1)[0], 0)
            pb_a = (ctypes.c_int * 5)(EGL_WIDTH, w, EGL_HEIGHT, h, EGL_NONE)
            hs = int(host.egl.eglCreatePbufferSurface(ctypes.c_void_p(hd), ctypes.c_void_p(hc), pb_a) or 0)
            if not hs:
                state.egl_error = int(host.egl.eglGetError())
                return 0
        gs = state.alloc_handle()
        state.surfaces[gs] = {"host_surf": hs, "dpy": dpy, "w": w, "h": h, "view_node": view_node}
        state.egl_error = EGL_SUCCESS
        return gs

    def _eglCreateWindowSurface(cpu, _f):
        dpy, cfg, win_ptr = _u64(cpu, 0), _u64(cpu, 1), _u64(cpu, 2)
        anw = state.native_windows.get(win_ptr)
        w = anw["w"] if anw else _DEFAULT_W
        h = anw["h"] if anw else _DEFAULT_H
        vn = anw.get("view_node") if anw else None
        return _create_pbuffer_internal(dpy, cfg, w, h, view_node=vn)

    def _eglCreatePbufferSurface(cpu, _f):
        dpy, cfg, attr_ptr = _u64(cpu, 0), _u64(cpu, 1), _u64(cpu, 2)
        attrs = _read_attr_list(cpu, attr_ptr)
        w, h = _DEFAULT_W, _DEFAULT_H
        for i in range(0, len(attrs) - 1, 2):
            if attrs[i] == EGL_WIDTH:
                w = int(attrs[i + 1])
            elif attrs[i] == EGL_HEIGHT:
                h = int(attrs[i + 1])
        return _create_pbuffer_internal(dpy, cfg, w, h)

    def _eglDestroySurface(cpu, _f):
        dpy, gs = _u64(cpu, 0), _u64(cpu, 1)
        info = state.surfaces.pop(gs, None)
        if info and host is not None and info.get("host_surf"):
            hd = state.displays.get(dpy) or host.default_host_dpy
            host.egl.eglDestroySurface(ctypes.c_void_p(hd), ctypes.c_void_p(info["host_surf"]))
        return EGL_TRUE

    def _eglQuerySurface(cpu, _f):
        gs, attr, val_ptr = _u64(cpu, 1), _i32(cpu, 2), _u64(cpu, 3)
        info = state.surfaces.get(gs)
        if not info:
            state.egl_error = EGL_BAD_SURFACE
            return EGL_FALSE
        if attr == EGL_WIDTH:
            _write_i32(cpu, val_ptr, info["w"])
            return EGL_TRUE
        if attr == EGL_HEIGHT:
            _write_i32(cpu, val_ptr, info["h"])
            return EGL_TRUE
        _write_i32(cpu, val_ptr, 0)
        return EGL_TRUE

    def _eglCreateContext(cpu, _f):
        dpy, cfg, share_ctx, attr_ptr = _u64(cpu, 0), _u64(cpu, 1), _u64(cpu, 2), _u64(cpu, 3)
        attrs = _read_attr_list(cpu, attr_ptr)
        ver = 2
        for i in range(0, len(attrs) - 1, 2):
            if attrs[i] == EGL_CONTEXT_CLIENT_VERSION:
                ver = max(2, int(attrs[i + 1]))
        hctx = 0
        if host is not None:
            hd = state.displays.get(dpy) or host.default_host_dpy
            hc = state.configs.get(cfg)
            if not hc:
                hc = state.configs.get(_egl_pick_configs(dpy, 1)[0], 0)
            hshare = state.contexts.get(share_ctx, {}).get("host_ctx", 0)
            ca = (ctypes.c_int * 3)(EGL_CONTEXT_CLIENT_VERSION, ver, EGL_NONE)
            hctx = int(host.egl.eglCreateContext(ctypes.c_void_p(hd), ctypes.c_void_p(hc), ctypes.c_void_p(hshare) if hshare else None, ca) or 0)
            if not hctx and ver > 2:
                ca2 = (ctypes.c_int * 3)(EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE)
                hctx = int(host.egl.eglCreateContext(ctypes.c_void_p(hd), ctypes.c_void_p(hc), ctypes.c_void_p(hshare) if hshare else None, ca2) or 0)
            if not hctx:
                state.egl_error = int(host.egl.eglGetError())
                return 0
        gctx = state.alloc_handle()
        state.contexts[gctx] = {"host_ctx": hctx, "dpy": dpy, "cfg": cfg, "version": ver}
        state.egl_error = EGL_SUCCESS
        return gctx

    def _eglDestroyContext(cpu, _f):
        dpy, gctx = _u64(cpu, 0), _u64(cpu, 1)
        info = state.contexts.pop(gctx, None)
        if info and host is not None and info.get("host_ctx"):
            hd = state.displays.get(dpy) or host.default_host_dpy
            host.egl.eglDestroyContext(ctypes.c_void_p(hd), ctypes.c_void_p(info["host_ctx"]))
        return EGL_TRUE

    def _eglMakeCurrent(cpu, _f):
        dpy, draw_s, read_s, ctx = _u64(cpu, 0), _u64(cpu, 1), _u64(cpu, 2), _u64(cpu, 3)
        if host is not None:
            hd = state.displays.get(dpy) or host.default_host_dpy
            hs = state.surfaces.get(draw_s, {}).get("host_surf", 0) if draw_s else 0
            hr = state.surfaces.get(read_s, {}).get("host_surf", 0) if read_s else hs
            hc = state.contexts.get(ctx, {}).get("host_ctx", 0) if ctx else 0
            ok = host.egl.eglMakeCurrent(
                ctypes.c_void_p(hd),
                ctypes.c_void_p(hs) if hs else None,
                ctypes.c_void_p(hr) if hr else None,
                ctypes.c_void_p(hc) if hc else None,
            )
            if not ok:
                state.egl_error = int(host.egl.eglGetError())
                return EGL_FALSE
        state.cur_dpy, state.cur_draw, state.cur_read, state.cur_ctx = dpy, draw_s, read_s, ctx
        surf = state.surfaces.get(draw_s)
        if surf:
            state.viewport = (0, 0, surf["w"], surf["h"])
        state.egl_error = EGL_SUCCESS
        return EGL_TRUE

    def _eglGetCurrentDisplay(cpu, _f):
        return state.cur_dpy

    def _eglGetCurrentContext(cpu, _f):
        return state.cur_ctx

    def _eglGetCurrentSurface(cpu, _f):
        readdraw = _i32(cpu, 0)
        return state.cur_read if readdraw == EGL_READ else state.cur_draw

    def _eglSwapBuffers(cpu, _f):
        dpy, gs = _u64(cpu, 0), _u64(cpu, 1)
        surf = state.surfaces.get(gs)
        if not surf:
            state.egl_error = EGL_BAD_SURFACE
            return EGL_FALSE
        w, h = int(surf["w"]), int(surf["h"])
        if host is not None:
            with host.lock:
                _ensure_host_current()
                host.gles.glFinish()
                buf = (ctypes.c_ubyte * (w * h * 4))()
                prev_fbo = ctypes.c_int(0)
                host.gles.glGetIntegerv(GL_FRAMEBUFFER_BINDING, ctypes.byref(prev_fbo))
                if prev_fbo.value != 0:
                    host.gles.glBindFramebuffer(0x8D40, 0)
                host.gles.glPixelStorei(0x0D05, 1)  # GL_PACK_ALIGNMENT = 1
                host.gles.glReadPixels(0, 0, w, h, GL_RGBA, GL_UNSIGNED_BYTE, buf)
                if prev_fbo.value != 0:
                    host.gles.glBindFramebuffer(0x8D40, prev_fbo.value)
                hd = state.displays.get(dpy) or host.default_host_dpy
                host.egl.eglSwapBuffers(ctypes.c_void_p(hd), ctypes.c_void_p(surf["host_surf"]))
            png = _encode_rgba_png(bytes(buf), w, h, flip_y=True)
        else:
            im = _soft_ensure_surf_img(surf)
            b = io.BytesIO()
            im.save(b, format="PNG")
            png = b.getvalue()
        _publish_frame_to_view_tree(state, png, w, h, view_node=surf.get("view_node"))
        state.egl_error = EGL_SUCCESS
        return EGL_TRUE

    def _eglGetProcAddress(cpu, _f):
        name = _read_cstr(cpu, _u64(cpu, 0)).decode("utf-8", errors="ignore")
        if not name:
            return 0
        fn = handlers.get(name)
        if fn is not None:
            addr = ffi.stub_of(eng, name) or ffi.install_named_stub(eng, name)
            if name not in st_ffi.handlers:
                ffi.set_handler(eng, name, fn)
            return int(addr) & _M64
        # Unbekannter Extension-Name: sicheren No-Op-Stub erzeugen statt NULL, wenn gl/egl-Symbol
        if name.startswith(("gl", "egl")):
            return int(ffi.stub_of(eng, name) or ffi.install_named_stub(eng, name)) & _M64
        return 0

    for _nm, _fn in (
        ("eglGetDisplay", _eglGetDisplay),
        ("eglGetPlatformDisplay", _eglGetPlatformDisplay),
        ("eglInitialize", _eglInitialize),
        ("eglTerminate", _eglTerminate),
        ("eglGetError", _eglGetError),
        ("eglQueryString", _eglQueryString),
        ("eglBindAPI", _eglBindAPI),
        ("eglQueryAPI", _eglQueryAPI),
        ("eglGetConfigs", _eglGetConfigs),
        ("eglChooseConfig", _eglChooseConfig),
        ("eglGetConfigAttrib", _eglGetConfigAttrib),
        ("eglCreateWindowSurface", _eglCreateWindowSurface),
        ("eglCreatePbufferSurface", _eglCreatePbufferSurface),
        ("eglDestroySurface", _eglDestroySurface),
        ("eglQuerySurface", _eglQuerySurface),
        ("eglCreateContext", _eglCreateContext),
        ("eglDestroyContext", _eglDestroyContext),
        ("eglMakeCurrent", _eglMakeCurrent),
        ("eglGetCurrentDisplay", _eglGetCurrentDisplay),
        ("eglGetCurrentContext", _eglGetCurrentContext),
        ("eglGetCurrentSurface", _eglGetCurrentSurface),
        ("eglSwapBuffers", _eglSwapBuffers),
        ("eglSwapInterval", lambda c, _f: EGL_TRUE),
        ("eglWaitGL", lambda c, _f: EGL_TRUE),
        ("eglWaitNative", lambda c, _f: EGL_TRUE),
        ("eglWaitClient", lambda c, _f: EGL_TRUE),
        ("eglGetProcAddress", _eglGetProcAddress),
    ):
        _reg(_nm, _fn)

    # =========================================================================
    # 2. libGLESv2.so / libGLESv3.so
    # =========================================================================
    def _glGetError(cpu, _f):
        if host is not None:
            with host.lock:
                _ensure_host_current()
                return int(host.gles.glGetError())
        err = state.gl_error
        state.gl_error = GL_NO_ERROR
        return err

    def _glGetString(cpu, _f):
        name = _u32(cpu, 0)
        if host is not None:
            with host.lock:
                _ensure_host_current()
                raw = host.gles.glGetString(name)
                txt = raw.decode("utf-8", errors="replace") if raw else ""
        else:
            txt = {
                GL_VENDOR: "Android-RE-Simulator",
                GL_RENDERER: "SoftGLESv2",
                GL_VERSION: "OpenGL ES 3.0 SoftFB",
                GL_SHADING_LANGUAGE_VERSION: "OpenGL ES GLSL ES 3.00",
                GL_EXTENSIONS: "GL_OES_EGL_image GL_OES_vertex_array_object",
            }.get(name, "")
        return state.cstr_ptr(txt)

    def _glGetStringi(cpu, _f):
        name, idx = _u32(cpu, 0), _u32(cpu, 1)
        if host is not None and getattr(host.gles, "glGetStringi", None) is not None:
            with host.lock:
                _ensure_host_current()
                raw = host.gles.glGetStringi(name, idx)
                txt = raw.decode("utf-8", errors="replace") if raw else ""
                return state.cstr_ptr(txt) if txt else 0
        exts = ["GL_OES_EGL_image", "GL_OES_vertex_array_object"]
        return state.cstr_ptr(exts[idx]) if idx < len(exts) else 0

    def _glGetIntegerv(cpu, _f):
        pname, ptr = _u32(cpu, 0), _u64(cpu, 1)
        if not ptr:
            return 0
        if host is not None:
            with host.lock:
                _ensure_host_current()
                buf = (ctypes.c_int * 16)()
                host.gles.glGetIntegerv(pname, buf)
                cnt = 4 if pname == GL_VIEWPORT else (2 if pname == GL_MAX_VIEWPORT_DIMS else 1)
                for i in range(cnt):
                    _write_i32(cpu, ptr + i * 4, int(buf[i]))
                return 0
        if pname == GL_VIEWPORT:
            for i, v in enumerate(state.viewport):
                _write_i32(cpu, ptr + i * 4, v)
        elif pname == GL_MAX_VIEWPORT_DIMS:
            _write_i32(cpu, ptr, _MAX_SURF_W)
            _write_i32(cpu, ptr + 4, _MAX_SURF_H)
        elif pname == GL_MAX_TEXTURE_SIZE:
            _write_i32(cpu, ptr, 4096)
        elif pname == GL_MAX_VERTEX_ATTRIBS:
            _write_i32(cpu, ptr, 16)
        elif pname == GL_CURRENT_PROGRAM:
            _write_i32(cpu, ptr, state.cur_program)
        elif pname == GL_ARRAY_BUFFER_BINDING:
            _write_i32(cpu, ptr, state.bound_array_buf)
        elif pname == GL_FRAMEBUFFER_BINDING:
            _write_i32(cpu, ptr, state.bound_fbo)
        elif pname == GL_NUM_EXTENSIONS:
            _write_i32(cpu, ptr, 2)
        elif pname == GL_MAJOR_VERSION:
            _write_i32(cpu, ptr, 3)
        elif pname == GL_MINOR_VERSION:
            _write_i32(cpu, ptr, 0)
        else:
            _write_i32(cpu, ptr, 0)
        return 0

    def _glGetFloatv(cpu, _f):
        pname, ptr = _u32(cpu, 0), _u64(cpu, 1)
        if ptr and host is not None:
            with host.lock:
                _ensure_host_current()
                buf = (ctypes.c_float * 4)()
                host.gles.glGetFloatv(pname, buf)
                cpu.m.wb(ptr, struct.pack("<f", float(buf[0])))
        elif ptr:
            cpu.m.wb(ptr, struct.pack("<f", 0.0))
        return 0

    def _glGetBooleanv(cpu, _f):
        pname, ptr = _u32(cpu, 0), _u64(cpu, 1)
        if ptr and host is not None:
            with host.lock:
                _ensure_host_current()
                buf = (ctypes.c_ubyte * 4)()
                host.gles.glGetBooleanv(pname, buf)
                cpu.m.wb(ptr, bytes([int(buf[0])]))
        elif ptr:
            cpu.m.wb(ptr, b"\x01")
        return 0

    def _glViewport(cpu, _f):
        vx, vy, vw, vh = _i32(cpu, 0), _i32(cpu, 1), _i32(cpu, 2), _i32(cpu, 3)
        state.viewport = (vx, vy, vw, vh)
        if host is not None:
            with host.lock:
                _ensure_host_current()
                host.gles.glViewport(vx, vy, vw, vh)
        return 0

    def _glScissor(cpu, _f):
        if host is not None:
            with host.lock:
                _ensure_host_current()
                host.gles.glScissor(_i32(cpu, 0), _i32(cpu, 1), _i32(cpu, 2), _i32(cpu, 3))
        return 0

    def _glClearColor(cpu, _f):
        r, g, b, a = _f32(cpu, 0), _f32(cpu, 1), _f32(cpu, 2), _f32(cpu, 3)
        state.clear_color = (r, g, b, a)
        if host is not None:
            with host.lock:
                _ensure_host_current()
                host.gles.glClearColor(r, g, b, a)
        return 0

    def _glClear(cpu, _f):
        mask = _u32(cpu, 0)
        if host is not None:
            with host.lock:
                _ensure_host_current()
                host.gles.glClear(mask)
        elif mask & GL_COLOR_BUFFER_BIT:
            surf = state.active_surface()
            if surf is not None:
                im = _soft_ensure_surf_img(surf)
                col = tuple(max(0, min(255, int(round(c * 255)))) for c in state.clear_color)
                im.paste(col, (0, 0, im.width, im.height))
        return 0

    def _glCreateShader(cpu, _f):
        styp = _u32(cpu, 0)
        if host is not None:
            with host.lock:
                _ensure_host_current()
                return int(host.gles.glCreateShader(styp))
        sid = state._next_gl_id
        state._next_gl_id += 1
        state.shaders[sid] = {"type": styp, "src": "", "compiled": True}
        return sid

    def _glShaderSource(cpu, _f):
        sid, count, str_arr_ptr, len_arr_ptr = _u32(cpu, 0), _i32(cpu, 1), _u64(cpu, 2), _u64(cpu, 3)
        if count <= 0 or not str_arr_ptr:
            return 0
        srcs: List[bytes] = []
        lens: List[int] = []
        for i in range(min(64, count)):
            sptr = int.from_bytes(cpu.m.rb(str_arr_ptr + i * 8, 8), "little") & _M64
            slen = -1
            if len_arr_ptr:
                slen = struct.unpack("<i", bytes(cpu.m.rb(len_arr_ptr + i * 4, 4)))[0]
            if slen >= 0:
                sb = _read_bytes(cpu, sptr, slen)
            else:
                sb = _read_cstr(cpu, sptr)
            srcs.append(sb)
            lens.append(len(sb))
        if host is not None:
            with host.lock:
                _ensure_host_current()
                c_strs = (ctypes.c_char_p * len(srcs))(*srcs)
                c_lens = (ctypes.c_int * len(lens))(*lens)
                host.gles.glShaderSource(sid, len(srcs), c_strs, c_lens)
        else:
            if sid in state.shaders:
                state.shaders[sid]["src"] = b"".join(srcs).decode("utf-8", errors="replace")
        return 0

    def _glCompileShader(cpu, _f):
        sid = _u32(cpu, 0)
        if host is not None:
            with host.lock:
                _ensure_host_current()
                host.gles.glCompileShader(sid)
        return 0

    def _glGetShaderiv(cpu, _f):
        sid, pname, ptr = _u32(cpu, 0), _u32(cpu, 1), _u64(cpu, 2)
        if not ptr:
            return 0
        if host is not None:
            with host.lock:
                _ensure_host_current()
                val = ctypes.c_int(0)
                host.gles.glGetShaderiv(sid, pname, ctypes.byref(val))
                _write_i32(cpu, ptr, int(val.value))
        else:
            _write_i32(cpu, ptr, 1 if pname == 0x8B81 else (0 if pname == 0x8B84 else 0))
        return 0

    def _glGetShaderInfoLog(cpu, _f):
        sid, max_len, len_ptr, log_ptr = _u32(cpu, 0), _i32(cpu, 1), _u64(cpu, 2), _u64(cpu, 3)
        if host is not None and max_len > 0 and log_ptr:
            with host.lock:
                _ensure_host_current()
                out_len = ctypes.c_int(0)
                buf = (ctypes.c_char * min(65536, max_len))()
                host.gles.glGetShaderInfoLog(sid, min(65536, max_len), ctypes.byref(out_len), buf)
                raw = bytes(buf[:out_len.value]) + b"\x00"
                cpu.m.wb(log_ptr, raw[:max_len])
                if len_ptr:
                    _write_i32(cpu, len_ptr, int(out_len.value))
        else:
            if len_ptr:
                _write_i32(cpu, len_ptr, 0)
            if log_ptr and max_len > 0:
                cpu.m.wb(log_ptr, b"\x00")
        return 0

    def _glCreateProgram(cpu, _f):
        if host is not None:
            with host.lock:
                _ensure_host_current()
                return int(host.gles.glCreateProgram())
        pid = state._next_gl_id
        state._next_gl_id += 1
        state.programs[pid] = {"shaders": [], "uniforms": {}, "attribs": {}, "linked": True}
        return pid

    def _glAttachShader(cpu, _f):
        pid, sid = _u32(cpu, 0), _u32(cpu, 1)
        if host is not None:
            with host.lock:
                _ensure_host_current()
                host.gles.glAttachShader(pid, sid)
        elif pid in state.programs:
            state.programs[pid]["shaders"].append(sid)
        return 0

    def _glLinkProgram(cpu, _f):
        pid = _u32(cpu, 0)
        if host is not None:
            with host.lock:
                _ensure_host_current()
                host.gles.glLinkProgram(pid)
        return 0

    def _glGetProgramiv(cpu, _f):
        pid, pname, ptr = _u32(cpu, 0), _u32(cpu, 1), _u64(cpu, 2)
        if not ptr:
            return 0
        if host is not None:
            with host.lock:
                _ensure_host_current()
                val = ctypes.c_int(0)
                host.gles.glGetProgramiv(pid, pname, ctypes.byref(val))
                _write_i32(cpu, ptr, int(val.value))
        else:
            _write_i32(cpu, ptr, 1 if pname in (0x8B82, 0x8B83) else 0)
        return 0

    def _glGetProgramInfoLog(cpu, _f):
        pid, max_len, len_ptr, log_ptr = _u32(cpu, 0), _i32(cpu, 1), _u64(cpu, 2), _u64(cpu, 3)
        if host is not None and max_len > 0 and log_ptr:
            with host.lock:
                _ensure_host_current()
                out_len = ctypes.c_int(0)
                buf = (ctypes.c_char * min(65536, max_len))()
                host.gles.glGetProgramInfoLog(pid, min(65536, max_len), ctypes.byref(out_len), buf)
                cpu.m.wb(log_ptr, bytes(buf[:out_len.value]) + b"\x00")
                if len_ptr:
                    _write_i32(cpu, len_ptr, int(out_len.value))
        else:
            if len_ptr:
                _write_i32(cpu, len_ptr, 0)
            if log_ptr and max_len > 0:
                cpu.m.wb(log_ptr, b"\x00")
        return 0

    def _glUseProgram(cpu, _f):
        pid = _u32(cpu, 0)
        state.cur_program = pid
        if host is not None:
            with host.lock:
                _ensure_host_current()
                host.gles.glUseProgram(pid)
        return 0

    def _glGetAttribLocation(cpu, _f):
        pid, nm = _u32(cpu, 0), _read_cstr(cpu, _u64(cpu, 1))
        if host is not None:
            with host.lock:
                _ensure_host_current()
                return int(host.gles.glGetAttribLocation(pid, nm))
        prog = state.programs.get(pid)
        if prog is None:
            return -1
        locs = prog["attribs"]
        k = nm.decode("utf-8", errors="ignore")
        if k not in locs:
            locs[k] = len(locs)
        return locs[k]

    def _glBindAttribLocation(cpu, _f):
        pid, idx, nm = _u32(cpu, 0), _u32(cpu, 1), _read_cstr(cpu, _u64(cpu, 2))
        if host is not None:
            with host.lock:
                _ensure_host_current()
                host.gles.glBindAttribLocation(pid, idx, nm)
        elif pid in state.programs:
            state.programs[pid]["attribs"][nm.decode("utf-8", errors="ignore")] = idx
        return 0

    def _glGetUniformLocation(cpu, _f):
        pid, nm = _u32(cpu, 0), _read_cstr(cpu, _u64(cpu, 1))
        if host is not None:
            with host.lock:
                _ensure_host_current()
                return int(host.gles.glGetUniformLocation(pid, nm))
        prog = state.programs.get(pid)
        if prog is None:
            return -1
        locs = prog["uniforms"]
        k = nm.decode("utf-8", errors="ignore")
        if k not in locs:
            locs[k] = len(locs) + 1
        return locs[k]

    def _make_gen_ids(host_fn_name: str):
        def _fn(cpu, _f):
            n, ptr = _i32(cpu, 0), _u64(cpu, 1)
            if n <= 0 or not ptr:
                return 0
            if host is not None:
                with host.lock:
                    _ensure_host_current()
                    arr = (ctypes.c_uint * min(256, n))()
                    getattr(host.gles, host_fn_name)(len(arr), arr)
                    for i in range(len(arr)):
                        _write_u32(cpu, ptr + i * 4, int(arr[i]))
            else:
                for i in range(min(256, n)):
                    gid = state._next_gl_id
                    state._next_gl_id += 1
                    _write_u32(cpu, ptr + i * 4, gid)
            return 0
        return _fn

    def _make_del_ids(host_fn_name: str):
        def _fn(cpu, _f):
            n, ptr = _i32(cpu, 0), _u64(cpu, 1)
            if n <= 0 or not ptr or host is None:
                return 0
            cnt = min(256, n)
            vals = [struct.unpack("<I", bytes(cpu.m.rb(ptr + i * 4, 4)))[0] for i in range(cnt)]
            with host.lock:
                _ensure_host_current()
                arr = (ctypes.c_uint * cnt)(*vals)
                getattr(host.gles, host_fn_name)(cnt, arr)
            return 0
        return _fn

    def _glBindBuffer(cpu, _f):
        tgt, bid = _u32(cpu, 0), _u32(cpu, 1)
        if tgt == GL_ARRAY_BUFFER:
            state.bound_array_buf = bid
        elif tgt == GL_ELEMENT_ARRAY_BUFFER:
            state.bound_elem_buf = bid
        if host is not None:
            with host.lock:
                _ensure_host_current()
                host.gles.glBindBuffer(tgt, bid)
        return 0

    def _glBufferData(cpu, _f):
        tgt, sz, data_ptr, usage = _u32(cpu, 0), _i32(cpu, 1), _u64(cpu, 2), _u32(cpu, 3)
        raw = _read_bytes(cpu, data_ptr, sz) if (data_ptr and sz > 0) else (bytes(max(0, sz)) if sz > 0 else b"")
        if host is not None:
            with host.lock:
                _ensure_host_current()
                buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw) if raw else None
                host.gles.glBufferData(tgt, sz, buf, usage)
        else:
            bid = state.bound_array_buf if tgt == GL_ARRAY_BUFFER else state.bound_elem_buf
            if bid:
                state.buffers[bid] = raw
        return 0

    def _glBufferSubData(cpu, _f):
        tgt, off, sz, data_ptr = _u32(cpu, 0), _i32(cpu, 1), _i32(cpu, 2), _u64(cpu, 3)
        if sz <= 0 or not data_ptr:
            return 0
        raw = _read_bytes(cpu, data_ptr, sz)
        if host is not None:
            with host.lock:
                _ensure_host_current()
                buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
                host.gles.glBufferSubData(tgt, off, sz, buf)
        else:
            bid = state.bound_array_buf if tgt == GL_ARRAY_BUFFER else state.bound_elem_buf
            if bid and bid in state.buffers:
                cur = bytearray(state.buffers[bid])
                if off + len(raw) > len(cur):
                    cur.extend(bytes(off + len(raw) - len(cur)))
                cur[off:off + len(raw)] = raw
                state.buffers[bid] = bytes(cur)
        return 0

    def _glVertexAttribPointer(cpu, _f):
        idx, size, typ, norm, stride, ptr = _u32(cpu, 0), _i32(cpu, 1), _u32(cpu, 2), _u32(cpu, 3), _i32(cpu, 4), _u64(cpu, 5)
        state.attribs[idx] = {
            "size": size, "typ": typ, "norm": norm, "stride": stride,
            "ptr": ptr, "vbo": state.bound_array_buf,
        }
        if host is not None and state.bound_array_buf != 0:
            with host.lock:
                _ensure_host_current()
                host.gles.glVertexAttribPointer(idx, size, typ, 1 if norm else 0, stride, ctypes.c_void_p(ptr))
        return 0

    def _glDrawArrays(cpu, _f):
        mode, first, count = _u32(cpu, 0), _i32(cpu, 1), _i32(cpu, 2)
        if host is not None:
            with host.lock:
                _ensure_host_current()
                _sync_client_arrays_to_host(state, cpu, first + count, host)
                host.gles.glDrawArrays(mode, first, count)
        else:
            _soft_draw(state, cpu, mode, first, count)
        return 0

    def _glDrawElements(cpu, _f):
        mode, count, typ, indices_ptr = _u32(cpu, 0), _i32(cpu, 1), _u32(cpu, 2), _u64(cpu, 3)
        isz = _GL_TYPE_SIZE.get(typ, 2)
        if host is not None:
            with host.lock:
                _ensure_host_current()
                use_ptr = ctypes.c_void_p(indices_ptr)
                idx_list: List[int] = []
                if state.bound_elem_buf == 0 and indices_ptr != 0 and count > 0:
                    raw = _read_bytes(cpu, indices_ptr, count * isz)
                    if typ == GL_UNSIGNED_SHORT:
                        idx_list = list(struct.unpack_from(f"<{len(raw)//2}H", raw))
                    elif typ == GL_UNSIGNED_INT:
                        idx_list = list(struct.unpack_from(f"<{len(raw)//4}I", raw))
                    elif typ == GL_UNSIGNED_BYTE:
                        idx_list = list(raw)
                    if not state._scratch_ebo:
                        arr = (ctypes.c_uint * 1)()
                        host.gles.glGenBuffers(1, arr)
                        state._scratch_ebo = int(arr[0])
                    host.gles.glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, state._scratch_ebo)
                    cb = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
                    host.gles.glBufferData(GL_ELEMENT_ARRAY_BUFFER, len(raw), cb, GL_STREAM_DRAW)
                    use_ptr = None
                mv = (max(idx_list) + 1) if idx_list else max(1, count)
                _sync_client_arrays_to_host(state, cpu, mv, host)
                host.gles.glDrawElements(mode, count, typ, use_ptr)
                if state.bound_elem_buf == 0 and indices_ptr != 0:
                    host.gles.glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, 0)
        else:
            idx_list = []
            if count > 0:
                if state.bound_elem_buf:
                    eb = state.buffers.get(state.bound_elem_buf, b"")[indices_ptr:]
                else:
                    eb = _read_bytes(cpu, indices_ptr, count * isz)
                if typ == GL_UNSIGNED_SHORT and len(eb) >= count * 2:
                    idx_list = list(struct.unpack_from(f"<{count}H", eb))
                elif typ == GL_UNSIGNED_INT and len(eb) >= count * 4:
                    idx_list = list(struct.unpack_from(f"<{count}I", eb))
                elif typ == GL_UNSIGNED_BYTE and len(eb) >= count:
                    idx_list = list(eb[:count])
            _soft_draw(state, cpu, mode, 0, count, indices=idx_list or None)
        return 0

    def _glTexImage2D(cpu, _f):
        tgt, level, ifmt, w, h, border, fmt, typ, pixels = (
            _u32(cpu, 0), _i32(cpu, 1), _i32(cpu, 2), _i32(cpu, 3),
            _i32(cpu, 4), _i32(cpu, 5), _u32(cpu, 6), _u32(cpu, 7), _u64(cpu, 8),
        )
        if host is not None:
            buf = None
            if pixels and w > 0 and h > 0:
                bpp = 4 * _GL_TYPE_SIZE.get(typ, 1)
                raw = _read_bytes(cpu, pixels, w * h * bpp)
                if raw:
                    buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
            with host.lock:
                _ensure_host_current()
                host.gles.glTexImage2D(tgt, level, ifmt, w, h, border, fmt, typ, buf)
        return 0

    def _glTexSubImage2D(cpu, _f):
        tgt, level, xo, yo, w, h, fmt, typ, pixels = (
            _u32(cpu, 0), _i32(cpu, 1), _i32(cpu, 2), _i32(cpu, 3),
            _i32(cpu, 4), _i32(cpu, 5), _u32(cpu, 6), _u32(cpu, 7), _u64(cpu, 8),
        )
        if host is not None and pixels and w > 0 and h > 0:
            bpp = 4 * _GL_TYPE_SIZE.get(typ, 1)
            raw = _read_bytes(cpu, pixels, w * h * bpp)
            if raw:
                buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
                with host.lock:
                    _ensure_host_current()
                    host.gles.glTexSubImage2D(tgt, level, xo, yo, w, h, fmt, typ, buf)
        return 0

    def _glReadPixels(cpu, _f):
        rx, ry, rw, rh, fmt, typ, ptr = (
            _i32(cpu, 0), _i32(cpu, 1), _i32(cpu, 2), _i32(cpu, 3),
            _u32(cpu, 4), _u32(cpu, 5), _u64(cpu, 6),
        )
        if not ptr or rw <= 0 or rh <= 0:
            return 0
        need = min(rw * rh * 4, 16 * 1024 * 1024)
        if host is not None:
            buf = (ctypes.c_ubyte * need)()
            with host.lock:
                _ensure_host_current()
                host.gles.glPixelStorei(0x0D05, 1)
                host.gles.glReadPixels(rx, ry, rw, rh, fmt, typ, buf)
            cpu.m.wb(ptr, bytes(buf))
        else:
            surf = state.active_surface()
            if surf is not None:
                im = _soft_ensure_surf_img(surf).transpose(Image.FLIP_TOP_BOTTOM)
                sub = im.crop((rx, ry, rx + rw, ry + rh)).tobytes()
                cpu.m.wb(ptr, sub[:need])
        return 0

    def _glUniformVec(cpu, k: int, is_float: bool):
        loc = _i32(cpu, 0)
        vals = [_f32(cpu, i) if is_float else _i32(cpu, i + 1) for i in range(k)]
        if is_float and k == 4 and state.cur_program in state.programs:
            state.programs[state.cur_program]["last_vec4"] = tuple(vals)
        if host is not None:
            fn = getattr(host.gles, f"glUniform{k}{'f' if is_float else 'i'}")
            with host.lock:
                _ensure_host_current()
                fn(loc, *vals)
        return 0

    def _glUniformArr(cpu, k: int, is_float: bool):
        loc, cnt, ptr = _i32(cpu, 0), _i32(cpu, 1), _u64(cpu, 2)
        if cnt <= 0 or not ptr:
            return 0
        raw = _read_bytes(cpu, ptr, min(cnt, 256) * k * 4)
        if host is not None and raw:
            buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
            fn = getattr(host.gles, f"glUniform{k}{'fv' if is_float else 'iv'}")
            with host.lock:
                _ensure_host_current()
                fn(loc, len(raw) // (k * 4), buf)
        return 0

    def _glUniformMat(cpu, dim: int):
        loc, cnt, transp, ptr = _i32(cpu, 0), _i32(cpu, 1), _u32(cpu, 2), _u64(cpu, 3)
        if cnt <= 0 or not ptr:
            return 0
        raw = _read_bytes(cpu, ptr, min(cnt, 64) * dim * dim * 4)
        if host is not None and raw:
            buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
            fn = getattr(host.gles, f"glUniformMatrix{dim}fv")
            with host.lock:
                _ensure_host_current()
                fn(loc, min(cnt, 64), 1 if transp else 0, buf)
        return 0

    def _gl_pass_u(name: str, arg_kinds: str):
        """Erzeugt kompakten Wrapper fuer direkte Host-GLES-Weiterleitung (`u`=u32, `i`=i32, `f`=f32)."""
        def _fn(cpu, _f):
            if host is None:
                return 0
            args = []
            fi = 0
            gi = 0
            for ch in arg_kinds:
                if ch == "f":
                    args.append(_f32(cpu, fi))
                    fi += 1
                elif ch == "i":
                    args.append(_i32(cpu, gi))
                    gi += 1
                else:
                    args.append(_u32(cpu, gi))
                    gi += 1
            fn = getattr(host.gles, name, None)
            if fn is None:
                return 0
            with host.lock:
                _ensure_host_current()
                res = fn(*args)
            return int(res) if isinstance(res, int) else 0
        return _fn

    for _nm, _fn in (
        ("glGetError", _glGetError),
        ("glGetString", _glGetString),
        ("glGetStringi", _glGetStringi),
        ("glGetIntegerv", _glGetIntegerv),
        ("glGetFloatv", _glGetFloatv),
        ("glGetBooleanv", _glGetBooleanv),
        ("glViewport", _glViewport),
        ("glScissor", _glScissor),
        ("glEnable", _gl_pass_u("glEnable", "u")),
        ("glDisable", _gl_pass_u("glDisable", "u")),
        ("glIsEnabled", _gl_pass_u("glIsEnabled", "u")),
        ("glClearColor", _glClearColor),
        ("glClearDepthf", _gl_pass_u("glClearDepthf", "f")),
        ("glClearStencil", _gl_pass_u("glClearStencil", "i")),
        ("glClear", _glClear),
        ("glColorMask", _gl_pass_u("glColorMask", "uuuu")),
        ("glDepthMask", _gl_pass_u("glDepthMask", "u")),
        ("glDepthFunc", _gl_pass_u("glDepthFunc", "u")),
        ("glDepthRangef", _gl_pass_u("glDepthRangef", "ff")),
        ("glBlendFunc", _gl_pass_u("glBlendFunc", "uu")),
        ("glBlendFuncSeparate", _gl_pass_u("glBlendFuncSeparate", "uuuu")),
        ("glBlendEquation", _gl_pass_u("glBlendEquation", "u")),
        ("glBlendEquationSeparate", _gl_pass_u("glBlendEquationSeparate", "uu")),
        ("glBlendColor", _gl_pass_u("glBlendColor", "ffff")),
        ("glCullFace", _gl_pass_u("glCullFace", "u")),
        ("glFrontFace", _gl_pass_u("glFrontFace", "u")),
        ("glLineWidth", _gl_pass_u("glLineWidth", "f")),
        ("glPolygonOffset", _gl_pass_u("glPolygonOffset", "ff")),
        ("glStencilFunc", _gl_pass_u("glStencilFunc", "uiu")),
        ("glStencilOp", _gl_pass_u("glStencilOp", "uuu")),
        ("glStencilMask", _gl_pass_u("glStencilMask", "u")),
        ("glPixelStorei", _gl_pass_u("glPixelStorei", "ui")),
        ("glFinish", _gl_pass_u("glFinish", "")),
        ("glFlush", _gl_pass_u("glFlush", "")),
        ("glHint", _gl_pass_u("glHint", "uu")),
        ("glCreateShader", _glCreateShader),
        ("glShaderSource", _glShaderSource),
        ("glCompileShader", _glCompileShader),
        ("glGetShaderiv", _glGetShaderiv),
        ("glGetShaderInfoLog", _glGetShaderInfoLog),
        ("glDeleteShader", _gl_pass_u("glDeleteShader", "u")),
        ("glCreateProgram", _glCreateProgram),
        ("glAttachShader", _glAttachShader),
        ("glDetachShader", _gl_pass_u("glDetachShader", "uu")),
        ("glLinkProgram", _glLinkProgram),
        ("glValidateProgram", _gl_pass_u("glValidateProgram", "u")),
        ("glGetProgramiv", _glGetProgramiv),
        ("glGetProgramInfoLog", _glGetProgramInfoLog),
        ("glUseProgram", _glUseProgram),
        ("glDeleteProgram", _gl_pass_u("glDeleteProgram", "u")),
        ("glGetAttribLocation", _glGetAttribLocation),
        ("glBindAttribLocation", _glBindAttribLocation),
        ("glGetUniformLocation", _glGetUniformLocation),
        ("glUniform1i", lambda c, _f: _glUniformVec(c, 1, False)),
        ("glUniform2i", lambda c, _f: _glUniformVec(c, 2, False)),
        ("glUniform3i", lambda c, _f: _glUniformVec(c, 3, False)),
        ("glUniform4i", lambda c, _f: _glUniformVec(c, 4, False)),
        ("glUniform1f", lambda c, _f: _glUniformVec(c, 1, True)),
        ("glUniform2f", lambda c, _f: _glUniformVec(c, 2, True)),
        ("glUniform3f", lambda c, _f: _glUniformVec(c, 3, True)),
        ("glUniform4f", lambda c, _f: _glUniformVec(c, 4, True)),
        ("glUniform1fv", lambda c, _f: _glUniformArr(c, 1, True)),
        ("glUniform2fv", lambda c, _f: _glUniformArr(c, 2, True)),
        ("glUniform3fv", lambda c, _f: _glUniformArr(c, 3, True)),
        ("glUniform4fv", lambda c, _f: _glUniformArr(c, 4, True)),
        ("glUniform1iv", lambda c, _f: _glUniformArr(c, 1, False)),
        ("glUniformMatrix2fv", lambda c, _f: _glUniformMat(c, 2)),
        ("glUniformMatrix3fv", lambda c, _f: _glUniformMat(c, 3)),
        ("glUniformMatrix4fv", lambda c, _f: _glUniformMat(c, 4)),
        ("glGenBuffers", _make_gen_ids("glGenBuffers")),
        ("glDeleteBuffers", _make_del_ids("glDeleteBuffers")),
        ("glBindBuffer", _glBindBuffer),
        ("glBufferData", _glBufferData),
        ("glBufferSubData", _glBufferSubData),
        ("glGenVertexArrays", _make_gen_ids("glGenVertexArrays")),
        ("glDeleteVertexArrays", _make_del_ids("glDeleteVertexArrays")),
        ("glBindVertexArray", _gl_pass_u("glBindVertexArray", "u")),
        ("glEnableVertexAttribArray", lambda c, _f: (state.enabled_attribs.add(_u32(c, 0)), _gl_pass_u("glEnableVertexAttribArray", "u")(c, _f))[1]),
        ("glDisableVertexAttribArray", lambda c, _f: (state.enabled_attribs.discard(_u32(c, 0)), _gl_pass_u("glDisableVertexAttribArray", "u")(c, _f))[1]),
        ("glVertexAttribPointer", _glVertexAttribPointer),
        ("glVertexAttrib1f", _gl_pass_u("glVertexAttrib1f", "uf")),
        ("glVertexAttrib2f", _gl_pass_u("glVertexAttrib2f", "uff")),
        ("glVertexAttrib3f", _gl_pass_u("glVertexAttrib3f", "ufff")),
        ("glVertexAttrib4f", _gl_pass_u("glVertexAttrib4f", "uffff")),
        ("glVertexAttribDivisor", _gl_pass_u("glVertexAttribDivisor", "uu")),
        ("glActiveTexture", _gl_pass_u("glActiveTexture", "u")),
        ("glGenTextures", _make_gen_ids("glGenTextures")),
        ("glDeleteTextures", _make_del_ids("glDeleteTextures")),
        ("glBindTexture", _gl_pass_u("glBindTexture", "uu")),
        ("glTexImage2D", _glTexImage2D),
        ("glTexSubImage2D", _glTexSubImage2D),
        ("glTexParameteri", _gl_pass_u("glTexParameteri", "uui")),
        ("glTexParameterf", _gl_pass_u("glTexParameterf", "uuf")),
        ("glGenerateMipmap", _gl_pass_u("glGenerateMipmap", "u")),
        ("glGenFramebuffers", _make_gen_ids("glGenFramebuffers")),
        ("glDeleteFramebuffers", _make_del_ids("glDeleteFramebuffers")),
        ("glBindFramebuffer", lambda c, _f: (setattr(state, "bound_fbo", _u32(c, 1)), _gl_pass_u("glBindFramebuffer", "uu")(c, _f))[1]),
        ("glFramebufferTexture2D", _gl_pass_u("glFramebufferTexture2D", "uuuui")),
        ("glCheckFramebufferStatus", lambda c, _f: _gl_pass_u("glCheckFramebufferStatus", "u")(c, _f) if host is not None else GL_FRAMEBUFFER_COMPLETE),
        ("glGenRenderbuffers", _make_gen_ids("glGenRenderbuffers")),
        ("glDeleteRenderbuffers", _make_del_ids("glDeleteRenderbuffers")),
        ("glBindRenderbuffer", _gl_pass_u("glBindRenderbuffer", "uu")),
        ("glRenderbufferStorage", _gl_pass_u("glRenderbufferStorage", "uuii")),
        ("glFramebufferRenderbuffer", _gl_pass_u("glFramebufferRenderbuffer", "uuuu")),
        ("glDrawArrays", _glDrawArrays),
        ("glDrawElements", _glDrawElements),
        ("glDrawArraysInstanced", _glDrawArrays),
        ("glDrawElementsInstanced", _glDrawElements),
        ("glReadPixels", _glReadPixels),
    ):
        _reg(_nm, _fn)

    # =========================================================================
    # 3. libandroid.so / libnativewindow.so — ANativeWindow + AChoreographer
    # =========================================================================
    def _anw_fromSurface(cpu, _f):
        h = state.alloc_handle()
        state.native_windows[h] = {
            "w": _DEFAULT_W, "h": _DEFAULT_H, "fmt": WINDOW_FORMAT_RGBA_8888,
            "stride": _DEFAULT_W, "guest_buf": 0, "refs": 1, "view_node": None,
        }
        return h

    def _anw_acquire(cpu, _f):
        info = state.native_windows.get(_u64(cpu, 0))
        if info:
            info["refs"] += 1
        return 0

    def _anw_release(cpu, _f):
        h = _u64(cpu, 0)
        info = state.native_windows.get(h)
        if info:
            info["refs"] -= 1
            if info["refs"] <= 0:
                state.native_windows.pop(h, None)
        return 0

    def _anw_setBuffersGeometry(cpu, _f):
        h, w, hh, fmt = _u64(cpu, 0), _i32(cpu, 1), _i32(cpu, 2), _i32(cpu, 3)
        info = state.native_windows.get(h)
        if not info:
            return -1
        if w > 0:
            info["w"] = min(_MAX_SURF_W, w)
            info["stride"] = info["w"]
        if hh > 0:
            info["h"] = min(_MAX_SURF_H, hh)
        if fmt > 0:
            info["fmt"] = fmt
        return 0

    def _anw_lock(cpu, _f):
        h, out_buf_ptr = _u64(cpu, 0), _u64(cpu, 1)
        info = state.native_windows.get(h)
        if not info or not out_buf_ptr:
            return -1
        w, hh, fmt = int(info["w"]), int(info["h"]), int(info["fmt"])
        bpp = 2 if fmt == WINDOW_FORMAT_RGB_565 else 4
        need = w * hh * bpp
        gbuf = int(info.get("guest_buf") or 0)
        if not gbuf or int(info.get("buf_cap", 0)) < need:
            from core.native.libc_stubs import _libc_alloc
            gbuf = _libc_alloc(eng, need, zero=True, align=16)
            info["guest_buf"] = gbuf
            info["buf_cap"] = need
        # AArch64 ANativeWindow_Buffer: width(+0), height(+4), stride(+8), format(+12), bits(+16)
        _write_i32(cpu, out_buf_ptr + 0, w)
        _write_i32(cpu, out_buf_ptr + 4, hh)
        _write_i32(cpu, out_buf_ptr + 8, w)
        _write_i32(cpu, out_buf_ptr + 12, fmt)
        _write_u64(cpu, out_buf_ptr + 16, gbuf)
        return 0

    def _anw_unlockAndPost(cpu, _f):
        h = _u64(cpu, 0)
        info = state.native_windows.get(h)
        if not info or not info.get("guest_buf"):
            return 0
        w, hh, fmt = int(info["w"]), int(info["h"]), int(info["fmt"])
        bpp = 2 if fmt == WINDOW_FORMAT_RGB_565 else 4
        raw = _read_bytes(cpu, info["guest_buf"], w * hh * bpp)
        if fmt == WINDOW_FORMAT_RGB_565:
            rgba = bytearray(w * hh * 4)
            for i in range(min(w * hh, len(raw) // 2)):
                px = struct.unpack_from("<H", raw, i * 2)[0]
                o = i * 4
                rgba[o] = ((px >> 11) & 0x1F) * 255 // 31
                rgba[o + 1] = ((px >> 5) & 0x3F) * 255 // 63
                rgba[o + 2] = (px & 0x1F) * 255 // 31
                rgba[o + 3] = 255
            raw_rgba = bytes(rgba)
        elif fmt == WINDOW_FORMAT_RGBX_8888:
            rgba = bytearray(raw)
            for o in range(3, len(rgba), 4):
                rgba[o] = 255
            raw_rgba = bytes(rgba)
        else:
            raw_rgba = raw
        png = _encode_rgba_png(raw_rgba, w, hh, flip_y=False)
        _publish_frame_to_view_tree(state, png, w, hh, view_node=info.get("view_node"))
        return 0

    for _nm, _fn in (
        ("ANativeWindow_fromSurface", _anw_fromSurface),
        ("ANativeWindow_acquire", _anw_acquire),
        ("ANativeWindow_release", _anw_release),
        ("ANativeWindow_getWidth", lambda c, _f: int((state.native_windows.get(_u64(c, 0)) or {}).get("w", _DEFAULT_W))),
        ("ANativeWindow_getHeight", lambda c, _f: int((state.native_windows.get(_u64(c, 0)) or {}).get("h", _DEFAULT_H))),
        ("ANativeWindow_getFormat", lambda c, _f: int((state.native_windows.get(_u64(c, 0)) or {}).get("fmt", WINDOW_FORMAT_RGBA_8888))),
        ("ANativeWindow_setBuffersGeometry", _anw_setBuffersGeometry),
        ("ANativeWindow_lock", _anw_lock),
        ("ANativeWindow_unlockAndPost", _anw_unlockAndPost),
        ("AChoreographer_getInstance", lambda c, _f: 0x50FE_0001),
        ("AChoreographer_postFrameCallback", lambda c, _f: 0),
        ("AChoreographer_postFrameCallbackDelayed", lambda c, _f: 0),
        ("AChoreographer_postFrameCallback64", lambda c, _f: 0),
    ):
        _reg(_nm, _fn)

    state.handler_map = handlers
    return state
