# -*- coding: utf-8 -*-
"""core.native.ndk_android_stubs — Generische Android-NDK-Stubs (`ALooper_*`, `AAssetManager_*`, `AAsset_*`).

100 % app-unabhängige AOSP-/NDK-Implementierung für `libandroid.so`-Symbole auf `eng`:
  * Thread-lokale `ALooper`-Verwaltung gekoppelt mit `CooperativeThreadScheduler` und `timerfd`.
  * VFS-gestützte `AAssetManager_*`/`AAsset_*`-Dateizugriffe über `get_shared_fs(eng)` + `stubs.vfs`.
"""
from __future__ import annotations

import struct
from typing import Any, Callable, Dict, Optional

from core.native.libc_stubs import _libc_alloc, _read_cstr
from core.native.thread_scheduler import get_thread_scheduler

_M64 = (1 << 64) - 1
_M32 = 0xFFFFFFFF

ALOOPER_POLL_WAKE = -1
ALOOPER_POLL_CALLBACK = -2
ALOOPER_POLL_TIMEOUT = -3

_LOOPER_BASE = 0x50AE_0001
_ASSET_MGR_HANDLE = 0x50AA_0001
_ASSET_BASE = 0x50AA_0100


def _s32(v: int) -> int:
    x = int(v) & _M32
    return x - 0x1_0000_0000 if (x & 0x8000_0000) else x


def _invoke_looper_cb(cpu: Any, cb: int, fd: int, events: int, data: int) -> int:
    """Ruft einen nativen `ALooper_callbackFunc(fd, events, data)` mit vollständigem CPU-State-Save/Restore auf."""
    saved_x = list(cpu.x)
    saved_sp = int(cpu.sp)
    saved_lr = int(cpu.lr)
    saved_pc = int(getattr(cpu, "pc", 0) or 0)
    saved_flags = (cpu.n, cpu.z, cpu.c, cpu.vf)
    saved_stopped = bool(getattr(cpu, "stopped", False))
    saved_reason = getattr(cpu, "stop_reason", None)
    saved_v = [bytes(vb) for vb in cpu.v] if hasattr(cpu, "v") else None
    try:
        cpu.stopped = False
        cpu.stop_reason = None
        cpu.run(int(cb) & _M64, (int(fd) & _M32, int(events) & _M32, int(data) & _M64), maxins=2_000_000, max_wall_s=0.5)
        return int(cpu.x[0]) & _M32
    except Exception:
        return 1
    finally:
        cpu.x[:] = saved_x
        cpu.sp = saved_sp
        cpu.lr = saved_lr
        cpu.pc = saved_pc
        cpu.n, cpu.z, cpu.c, cpu.vf = saved_flags
        cpu.stopped = saved_stopped
        cpu.stop_reason = saved_reason
        if saved_v is not None and hasattr(cpu, "v"):
            for i, vb in enumerate(saved_v):
                if i < len(cpu.v):
                    cpu.v[i][:] = vb
            if hasattr(cpu, "_v_dirty"):
                cpu._v_dirty = True


class NdkAndroidState:
    """Zustand für NDK `ALooper` und `AAssetManager`/`AAsset` pro Engine."""

    def __init__(self, eng: Any, stubs: Any = None) -> None:
        self.eng = eng
        self.stubs = stubs
        self.loopers_by_tid: Dict[int, int] = {}
        self.loopers_by_handle: Dict[int, dict] = {}
        self.fd_to_looper: Dict[int, int] = {}
        self._next_looper: int = _LOOPER_BASE
        self.assets: Dict[int, dict] = {}
        self._next_asset: int = _ASSET_BASE
        self.handler_map: Dict[str, Callable] = {}

    def _cur_tid(self) -> int:
        try:
            return int(getattr(get_thread_scheduler(self.eng), "active_tid", 1) or 1)
        except Exception:
            return 1

    def alloc_looper(self, tid: Optional[int] = None) -> int:
        t = self._cur_tid() if tid is None else int(tid)
        h = self.loopers_by_tid.get(t)
        if not h:
            h = self._next_looper
            self._next_looper += 8
            self.loopers_by_tid[t] = h
            self.loopers_by_handle[h] = {"tid": t, "refs": 1, "fds": {}, "woken": False}
        return h

    def notify_fd_ready(self, fd: int) -> None:
        """Markiert einen überwachten FD als bereit und weckt ggf. den wartenden Thread-Looper."""
        ifd = int(fd) & _M32
        h = self.fd_to_looper.get(ifd)
        if not h:
            return
        info = self.loopers_by_handle.get(h)
        if not info:
            return
        ent = info["fds"].get(ifd)
        if ent is None:
            return
        ent["ready"] = True
        os_st = getattr(self.eng, "_os", None)
        f = getattr(os_st, "fds", {}).get(ifd) if os_st is not None else None
        if isinstance(f, dict) and f.get("kind") == "timerfd":
            f["expirations"] = max(1, int(f.get("expirations", 0)))
            if not int(f.get("interval_ns", 0)):
                f["armed"] = False
        try:
            get_thread_scheduler(self.eng).wake(("WAIT_COND",), h, max_wake=4)
        except Exception:
            pass

    def read_asset_bytes(self, name: str) -> Optional[bytes]:
        clean = (name or "").lstrip("/")
        if not clean:
            return None
        try:
            from core.java.fs_bridge import get_shared_fs
            fs = get_shared_fs(self.eng)
        except Exception:
            fs = None
        if fs is not None:
            for vp in (f"/data/app/assets/{clean}", f"/assets/{clean}"):
                try:
                    ino = fs.lookup(vp)
                    if ino is not None:
                        data = fs.read(ino)
                        if data is not None:
                            return bytes(data)
                except Exception:
                    pass
        st = self.stubs if self.stubs is not None else getattr(self.eng, "_stubs", None)
        vfs = getattr(st, "vfs", None) if st is not None else None
        if vfs is not None and hasattr(vfs, "read"):
            for cand in (clean, name):
                try:
                    data = vfs.read(cand)
                    if data is not None:
                        return bytes(data)
                except Exception:
                    pass
        return None


def install_ndk_android_stubs(eng: Any, ffi: Any, stubs: Any = None) -> NdkAndroidState:
    """Registriert `ALooper_*`, `AAssetManager_*` und `AAsset_*` auf der FFI-Brücke der Engine."""
    existing = getattr(eng, "_ndk_android_state", None)
    if isinstance(existing, NdkAndroidState):
        if stubs is not None and existing.stubs is None:
            existing.stubs = stubs
        os_st = getattr(eng, "_os", None)
        if os_st is not None:
            try:
                os_st.eng = eng
                if getattr(os_st, "handler", None) is not None:
                    os_st.handler._eng = eng
            except Exception:
                pass
        return existing

    state = NdkAndroidState(eng, stubs=stubs if stubs is not None else getattr(eng, "_stubs", None))
    eng._ndk_android_state = state

    os_st = getattr(eng, "_os", None)
    if os_st is not None:
        try:
            os_st.eng = eng
            if getattr(os_st, "handler", None) is not None:
                os_st.handler._eng = eng
        except Exception:
            pass

    st_ffi = ffi._st(eng)
    handlers: Dict[str, Callable] = {}

    def _reg(name: str, fn: Callable) -> None:
        handlers[name] = fn
        if name not in st_ffi.handlers:
            ffi.install_named_stub(eng, name)
            ffi.set_handler(eng, name, fn)

    # ------------------------------------------------------------------
    # ALooper_*
    # ------------------------------------------------------------------
    def _alooper_for_thread(_cpu, _f):
        return state.loopers_by_tid.get(state._cur_tid(), 0)

    def _alooper_prepare(_cpu, _f):
        return state.alloc_looper()

    def _alooper_acquire(cpu, _f):
        h = int(cpu.x[0]) & _M64
        info = state.loopers_by_handle.get(h)
        if info is not None:
            info["refs"] = int(info.get("refs", 1)) + 1
        return 0

    def _alooper_release(cpu, _f):
        h = int(cpu.x[0]) & _M64
        info = state.loopers_by_handle.get(h)
        if info is not None:
            info["refs"] = max(0, int(info.get("refs", 1)) - 1)
        return 0

    def _alooper_add_fd(cpu, _f):
        h = int(cpu.x[0]) & _M64
        fd = int(cpu.x[1]) & _M32
        ident = int(cpu.x[2]) & _M32
        events = int(cpu.x[3]) & _M32
        cb = int(cpu.x[4]) & _M64
        data = int(cpu.x[5]) & _M64
        info = state.loopers_by_handle.get(h)
        if info is None:
            return (-1) & _M64
        info["fds"][fd] = {
            "ident": ident,
            "events": events,
            "cb": cb,
            "data": data,
            "ready": False,
        }
        state.fd_to_looper[fd] = h
        return 1

    def _alooper_remove_fd(cpu, _f):
        h = int(cpu.x[0]) & _M64
        fd = int(cpu.x[1]) & _M32
        info = state.loopers_by_handle.get(h)
        existed = False
        if info is not None and fd in info["fds"]:
            info["fds"].pop(fd, None)
            existed = True
        if state.fd_to_looper.get(fd) == h:
            state.fd_to_looper.pop(fd, None)
        return 1 if existed else 0

    def _alooper_wake(cpu, _f):
        h = int(cpu.x[0]) & _M64
        info = state.loopers_by_handle.get(h)
        if info is not None:
            info["woken"] = True
            try:
                get_thread_scheduler(eng).wake(("WAIT_COND",), h, max_wake=4)
            except Exception:
                pass
        return 0

    def _alooper_poll(cpu, _f):
        timeout_ms = _s32(cpu.x[0])
        out_fd_ptr = int(cpu.x[1]) & _M64
        out_events_ptr = int(cpu.x[2]) & _M64
        out_data_ptr = int(cpu.x[3]) & _M64
        tid = state._cur_tid()
        h = state.loopers_by_tid.get(tid)
        info = state.loopers_by_handle.get(h) if h else None
        if info is not None:
            os_fds = getattr(getattr(eng, "_os", None), "fds", {}) or {}
            for fd, ent in list(info["fds"].items()):
                if not ent.get("ready"):
                    continue
                ent["ready"] = False
                f = os_fds.get(fd)
                if isinstance(f, dict) and f.get("kind") == "timerfd":
                    f["expirations"] = max(1, int(f.get("expirations", 0)))
                cb = int(ent.get("cb", 0) or 0)
                dt = int(ent.get("data", 0) or 0)
                if cb:
                    keep = _invoke_looper_cb(cpu, cb, fd, 1, dt)
                    if isinstance(f, dict) and f.get("kind") == "timerfd":
                        f["expirations"] = 0
                    if keep == 0:
                        info["fds"].pop(fd, None)
                        if state.fd_to_looper.get(fd) == h:
                            state.fd_to_looper.pop(fd, None)
                    return ALOOPER_POLL_CALLBACK & _M64
                if out_fd_ptr:
                    cpu.m.wb(out_fd_ptr, struct.pack("<i", fd if fd < 0x80000000 else fd - 0x100000000))
                if out_events_ptr:
                    cpu.m.wb(out_events_ptr, struct.pack("<i", 1))
                if out_data_ptr:
                    cpu.m.wb(out_data_ptr, struct.pack("<Q", dt))
                return int(ent.get("ident", fd)) & _M64
            if info.get("woken"):
                info["woken"] = False
                return ALOOPER_POLL_WAKE & _M64
        sc = get_thread_scheduler(eng)
        if sc.in_loop and sc.active_tid != sc.main_tid and h and timeout_ms != 0:
            sc.schedule_until(cpu, "WAIT_COND", wait_key=h)
            return ALOOPER_POLL_WAKE & _M64
        return ALOOPER_POLL_TIMEOUT & _M64

    # ------------------------------------------------------------------
    # AAssetManager_* & AAsset_*
    # ------------------------------------------------------------------
    def _aasset_mgr_from_java(_cpu, _f):
        return _ASSET_MGR_HANDLE

    def _aasset_mgr_open(cpu, _f):
        raw_name = _read_cstr(cpu, int(cpu.x[1]) & _M64)
        name = raw_name.decode("utf-8", "replace")
        blob = state.read_asset_bytes(name)
        if blob is None:
            return 0
        ah = state._next_asset
        state._next_asset += 8
        state.assets[ah] = {"data": blob, "pos": 0, "buf_ptr": 0}
        return ah

    def _aasset_close(cpu, _f):
        ah = int(cpu.x[0]) & _M64
        state.assets.pop(ah, None)
        return 0

    def _aasset_get_length(cpu, _f):
        ent = state.assets.get(int(cpu.x[0]) & _M64)
        return len(ent["data"]) if ent is not None else 0

    def _aasset_get_remaining(cpu, _f):
        ent = state.assets.get(int(cpu.x[0]) & _M64)
        if ent is None:
            return 0
        return max(0, len(ent["data"]) - int(ent["pos"]))

    def _aasset_get_buffer(cpu, _f):
        ent = state.assets.get(int(cpu.x[0]) & _M64)
        if ent is None:
            return 0
        bp = int(ent.get("buf_ptr", 0) or 0)
        if not bp:
            blob = ent["data"]
            bp = _libc_alloc(eng, max(1, len(blob)), zero=False, align=16)
            if not bp:
                return 0
            if blob:
                cpu.m.wb(bp, blob)
            ent["buf_ptr"] = bp
        return bp

    def _aasset_is_allocated(cpu, _f):
        ent = state.assets.get(int(cpu.x[0]) & _M64)
        return 1 if (ent is not None and int(ent.get("buf_ptr", 0) or 0) != 0) else 0

    def _aasset_read(cpu, _f):
        ent = state.assets.get(int(cpu.x[0]) & _M64)
        buf = int(cpu.x[1]) & _M64
        cnt = int(cpu.x[2]) & _M64
        if ent is None:
            return (-1) & _M64
        if cnt == 0:
            return 0
        pos = int(ent["pos"])
        blob = ent["data"]
        chunk = blob[pos : pos + cnt]
        if chunk and buf:
            cpu.m.wb(buf, chunk)
        ent["pos"] = pos + len(chunk)
        return len(chunk)

    def _aasset_seek(cpu, _f):
        ent = state.assets.get(int(cpu.x[0]) & _M64)
        if ent is None:
            return (-1) & _M64
        off = int(cpu.x[1]) & _M64
        if off >= (1 << 63):
            off -= (1 << 64)
        whence = _s32(cpu.x[2])
        ln = len(ent["data"])
        if whence == 0:  # SEEK_SET
            target = off
        elif whence == 1:  # SEEK_CUR
            target = int(ent["pos"]) + off
        elif whence == 2:  # SEEK_END
            target = ln + off
        else:
            return (-1) & _M64
        if target < 0:
            return (-1) & _M64
        target = min(target, ln)
        ent["pos"] = target
        return target & _M64

    for nm, fn in (
        ("ALooper_forThread", _alooper_for_thread),
        ("ALooper_prepare", _alooper_prepare),
        ("ALooper_acquire", _alooper_acquire),
        ("ALooper_release", _alooper_release),
        ("ALooper_addFd", _alooper_add_fd),
        ("ALooper_removeFd", _alooper_remove_fd),
        ("ALooper_wake", _alooper_wake),
        ("ALooper_pollOnce", _alooper_poll),
        ("ALooper_pollAll", _alooper_poll),
        ("AAssetManager_fromJava", _aasset_mgr_from_java),
        ("AAssetManager_open", _aasset_mgr_open),
        ("AAsset_close", _aasset_close),
        ("AAsset_getLength", _aasset_get_length),
        ("AAsset_getLength64", _aasset_get_length),
        ("AAsset_getRemainingLength", _aasset_get_remaining),
        ("AAsset_getRemainingLength64", _aasset_get_remaining),
        ("AAsset_getBuffer", _aasset_get_buffer),
        ("AAsset_isAllocated", _aasset_is_allocated),
        ("AAsset_read", _aasset_read),
        ("AAsset_seek", _aasset_seek),
        ("AAsset_seek64", _aasset_seek),
    ):
        _reg(nm, fn)

    state.handler_map = handlers
    return state
