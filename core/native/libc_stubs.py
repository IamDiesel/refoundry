# -*- coding: utf-8 -*-
"""core.native.libc_stubs — Generische Standard-libc-/Bionic-/pthread-FFI-Handler fuer arm64mini.

Zielagnostisch und IP-neutral: stellt beim Ausfuehren beliebiger Android-ARM64-`.so`-Bibliotheken
(z. B. `DT_INIT_ARRAY`, `JNI_OnLoad`, JNI-Calls) eine funktionsfaehige Basis-C-/C++-Laufzeit bereit,
ohne dass existierende Custom- oder Plugin-Handler ueberschrieben werden.

Speicherlayout (disjunkt zu JNIEnv/SCRATCH/ThreadStack/MMAP/MODULE_ARENA):
  * TLS_BASE       = 0x60_0000_0000  (4 KiB TLS-Seite fuer TPIDR_EL0, Stack-Canary @ +0x28, errno @ +0x40)
  * LIBC_HEAP_BASE = 0x61_0000_0000 .. 0x6F_0000_0000  (Bump-Allokator fuer malloc/calloc/realloc)
"""
from __future__ import annotations

import os
import struct
import zlib
from typing import Dict

_M64 = (1 << 64) - 1
_M32 = 0xFFFFFFFF

TLS_BASE = 0x60_0000_0000
TLS_CANARY_OFF = 0x28
TLS_ERRNO_OFF = 0x40
TLS_DEFAULT_CANARY = 0x595443414E415259  # "YTRANACY" (non-zero stack protector canary)

LIBC_HEAP_BASE = 0x61_0000_0000
LIBC_HEAP_LIMIT = 0x6F_0000_0000
DEFAULT_STACK_TOP = 0x7F_FFF0_0000

_MAX_COPY = 32 * 1024 * 1024
_MAX_CSTR = 256 * 1024


def ensure_tls_page(eng) -> int:
    """Initialisiert TPIDR_EL0 (TLS-Basis mit Canary + errno) und Stack-Pointer defensiv."""
    cpu = getattr(eng, "cpu", None)
    if cpu is None:
        return TLS_BASE
    tls = int(getattr(cpu, "tpidr_el0", 0) or 0) & _M64
    if tls == 0:
        tls = TLS_BASE
        cpu.tpidr_el0 = tls
    # Stack-Canary (@+0x28 auf AArch64-Bionic/glibc) und errno (@+0x40) einmalig seeden
    try:
        cur_canary = int.from_bytes(cpu.m.rb(tls + TLS_CANARY_OFF, 8), "little")
        if cur_canary == 0:
            cpu.m.wb(tls + TLS_CANARY_OFF, TLS_DEFAULT_CANARY.to_bytes(8, "little"))
        cur_tp_self = int.from_bytes(cpu.m.rb(tls, 8), "little")
        if cur_tp_self == 0:
            cpu.m.wb(tls, tls.to_bytes(8, "little"))
    except Exception:
        pass
    if (int(getattr(cpu, "sp", 0) or 0) & _M64) == 0:
        cpu.sp = DEFAULT_STACK_TOP
    return tls


def _read_cstr(cpu, addr: int, max_len: int = _MAX_CSTR) -> bytes:
    """Liest nullterminierte C-String-Bytes chunk-weise aus `cpu.m`."""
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


def _libc_alloc(eng, size: int, zero: bool = False, align: int = 16) -> int:
    cur = int(getattr(eng, "_libc_heap", 0) or 0)
    if cur < LIBC_HEAP_BASE or cur >= LIBC_HEAP_LIMIT:
        cur = LIBC_HEAP_BASE
    a_mask = max(16, int(align)) - 1
    ptr = (cur + a_mask) & ~a_mask
    sz = max(1, min(int(size), _MAX_COPY))
    nxt = (ptr + sz + 0xF) & ~0xF
    if nxt >= LIBC_HEAP_LIMIT:
        return 0
    eng._libc_heap = nxt
    allocs: Dict[int, int] = getattr(eng, "_libc_allocs", None)
    if allocs is None:
        allocs = {}
        eng._libc_allocs = allocs
    allocs[ptr] = sz
    if zero and sz > 0:
        try:
            eng.cpu.m.wb(ptr, b"\x00" * sz)
        except Exception:
            pass
    return ptr


def _u64_to_signed(v: int) -> int:
    v &= _M64
    return v - (1 << 64) if (v & (1 << 63)) else v


def install_libc_stubs(eng, ffi) -> int:
    """Registriert generische libc-/C++-/pthread-Handler auf `ffi` fuer `eng`.

    Ueberschreibt NIEMALS bereits registrierte Custom-/Plugin-Handler.
    Rueckgabe: Anzahl neu registrierter Handler.
    """
    ensure_tls_page(eng)
    st = ffi._st(eng)
    added = 0

    def _reg(name: str, fn) -> None:
        nonlocal added
        if name not in st.handlers:
            ffi.set_handler(eng, name, fn)
            added += 1

    # ---- Heap / C++ Operatoren -------------------------------------------
    def _malloc(cpu, _ffi):
        return _libc_alloc(eng, int(cpu.x[0]) & _M64, zero=False)

    def _calloc(cpu, _ffi):
        nmemb = int(cpu.x[0]) & _M64
        size = int(cpu.x[1]) & _M64
        total = min(nmemb * size, _MAX_COPY)
        return _libc_alloc(eng, total, zero=True)

    def _realloc(cpu, _ffi):
        old_p = int(cpu.x[0]) & _M64
        new_sz = int(cpu.x[1]) & _M64
        if new_sz == 0:
            return 0
        if old_p == 0:
            return _libc_alloc(eng, new_sz, zero=False)
        allocs = getattr(eng, "_libc_allocs", {}) or {}
        old_sz = allocs.get(old_p, 0)
        if old_sz and new_sz <= old_sz:
            return old_p
        new_p = _libc_alloc(eng, new_sz, zero=False)
        if new_p and old_sz:
            try:
                copy_n = min(old_sz, new_sz, _MAX_COPY)
                if copy_n > 0:
                    cpu.m.wb(new_p, cpu.m.rb(old_p, copy_n))
            except Exception:
                pass
        return new_p

    def _free(cpu, _ffi):
        return 0

    def _posix_memalign(cpu, _ffi):
        memptr = int(cpu.x[0]) & _M64
        align = max(8, int(cpu.x[1]) & _M64)
        size = int(cpu.x[2]) & _M64
        p = _libc_alloc(eng, size, zero=False, align=align)
        if not p:
            return 12  # ENOMEM
        if memptr:
            cpu.m.wb(memptr, p.to_bytes(8, "little"))
        return 0

    def _memalign(cpu, _ffi):
        return _libc_alloc(eng, int(cpu.x[1]) & _M64, zero=False, align=max(16, int(cpu.x[0]) & _M64))

    def _aligned_alloc(cpu, _ffi):
        return _libc_alloc(eng, int(cpu.x[1]) & _M64, zero=False, align=max(16, int(cpu.x[0]) & _M64))

    for nm, fn in (
        ("malloc", _malloc),
        ("calloc", _calloc),
        ("realloc", _realloc),
        ("free", _free),
        ("posix_memalign", _posix_memalign),
        ("memalign", _memalign),
        ("aligned_alloc", _aligned_alloc),
        ("_Znwm", _malloc),
        ("_Znam", _malloc),
        ("_ZdlPv", _free),
        ("_ZdaPv", _free),
        ("_ZdlPvm", _free),
        ("_ZdaPvm", _free),
    ):
        _reg(nm, fn)

    # ---- Speicher / Strings ----------------------------------------------
    def _memcpy(cpu, _ffi):
        dst = int(cpu.x[0]) & _M64
        src = int(cpu.x[1]) & _M64
        n = min(int(cpu.x[2]) & _M64, _MAX_COPY)
        if dst and src and n > 0:
            cpu.m.wb(dst, cpu.m.rb(src, n))
        return dst

    def _memset(cpu, _ffi):
        dst = int(cpu.x[0]) & _M64
        ch = int(cpu.x[1]) & 0xFF
        n = min(int(cpu.x[2]) & _M64, _MAX_COPY)
        if dst and n > 0:
            cpu.m.wb(dst, bytes((ch,)) * n)
        return dst

    def _memcmp(cpu, _ffi):
        p1 = int(cpu.x[0]) & _M64
        p2 = int(cpu.x[1]) & _M64
        n = min(int(cpu.x[2]) & _M64, _MAX_COPY)
        if n == 0 or p1 == p2:
            return 0
        b1 = cpu.m.rb(p1, n)
        b2 = cpu.m.rb(p2, n)
        if b1 == b2:
            return 0
        for x, y in zip(b1, b2):
            if x != y:
                return (1 if x > y else -1) & _M64
        return 0

    def _memchr(cpu, _ffi):
        p = int(cpu.x[0]) & _M64
        ch = int(cpu.x[1]) & 0xFF
        n = min(int(cpu.x[2]) & _M64, _MAX_COPY)
        if not p or n == 0:
            return 0
        idx = cpu.m.rb(p, n).find(ch)
        return (p + idx) & _M64 if idx >= 0 else 0

    def _strlen(cpu, _ffi):
        return len(_read_cstr(cpu, cpu.x[0]))

    def _strnlen(cpu, _ffi):
        maxlen = min(int(cpu.x[1]) & _M64, _MAX_CSTR)
        return len(_read_cstr(cpu, cpu.x[0], max_len=maxlen))

    def _strcmp(cpu, _ffi):
        s1 = _read_cstr(cpu, cpu.x[0])
        s2 = _read_cstr(cpu, cpu.x[1])
        if s1 == s2:
            return 0
        return (1 if s1 > s2 else -1) & _M64

    def _strncmp(cpu, _ffi):
        n = min(int(cpu.x[2]) & _M64, _MAX_CSTR)
        if n == 0:
            return 0
        s1 = _read_cstr(cpu, cpu.x[0], max_len=n)[:n]
        s2 = _read_cstr(cpu, cpu.x[1], max_len=n)[:n]
        if s1 == s2:
            return 0
        return (1 if s1 > s2 else -1) & _M64

    def _strcpy(cpu, _ffi):
        dst = int(cpu.x[0]) & _M64
        raw = _read_cstr(cpu, cpu.x[1]) + b"\x00"
        if dst:
            cpu.m.wb(dst, raw)
        return dst

    def _strncpy(cpu, _ffi):
        dst = int(cpu.x[0]) & _M64
        n = min(int(cpu.x[2]) & _M64, _MAX_CSTR)
        if dst and n > 0:
            raw = _read_cstr(cpu, cpu.x[1], max_len=n)[:n]
            buf = raw + b"\x00" * max(0, n - len(raw))
            cpu.m.wb(dst, buf)
        return dst

    def _strchr(cpu, _ffi):
        p = int(cpu.x[0]) & _M64
        ch = int(cpu.x[1]) & 0xFF
        raw = _read_cstr(cpu, p)
        if ch == 0:
            return (p + len(raw)) & _M64 if p else 0
        idx = raw.find(ch)
        return (p + idx) & _M64 if (p and idx >= 0) else 0

    def _strrchr(cpu, _ffi):
        p = int(cpu.x[0]) & _M64
        ch = int(cpu.x[1]) & 0xFF
        raw = _read_cstr(cpu, p)
        if ch == 0:
            return (p + len(raw)) & _M64 if p else 0
        idx = raw.rfind(ch)
        return (p + idx) & _M64 if (p and idx >= 0) else 0

    def _strstr(cpu, _ffi):
        p = int(cpu.x[0]) & _M64
        hay = _read_cstr(cpu, p)
        ndl = _read_cstr(cpu, cpu.x[1])
        if not ndl:
            return p
        idx = hay.find(ndl)
        return (p + idx) & _M64 if (p and idx >= 0) else 0

    def _strpbrk(cpu, _ffi):
        p = int(cpu.x[0]) & _M64
        s = _read_cstr(cpu, p)
        accept = set(_read_cstr(cpu, cpu.x[1]))
        if not p or not accept:
            return 0
        for idx, b in enumerate(s):
            if b in accept:
                return (p + idx) & _M64
        return 0

    def _strspn(cpu, _ffi):
        s = _read_cstr(cpu, cpu.x[0])
        accept = set(_read_cstr(cpu, cpu.x[1]))
        n = 0
        for b in s:
            if b not in accept:
                break
            n += 1
        return n

    def _strcspn(cpu, _ffi):
        s = _read_cstr(cpu, cpu.x[0])
        reject = set(_read_cstr(cpu, cpu.x[1]))
        n = 0
        for b in s:
            if b in reject:
                break
            n += 1
        return n

    def _strdup(cpu, _ffi):
        raw = _read_cstr(cpu, cpu.x[0]) + b"\x00"
        p = _libc_alloc(eng, len(raw))
        if p:
            cpu.m.wb(p, raw)
        return p

    def _strndup(cpu, _ffi):
        n = min(int(cpu.x[1]) & _M64, _MAX_CSTR)
        raw = _read_cstr(cpu, cpu.x[0], max_len=n)[:n] + b"\x00"
        p = _libc_alloc(eng, len(raw))
        if p:
            cpu.m.wb(p, raw)
        return p

    def _readlink(cpu, _ffi):
        r = _invoke_os_syscall(
            cpu, 78, (-100) & _M64,
            int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64, int(cpu.x[2]) & _M64,
        )
        if r is not None:
            return r
        _set_errno(22)
        return (-1) & _M64

    for nm, fn in (
        ("memcpy", _memcpy),
        ("__memcpy_chk", _memcpy),
        ("memmove", _memcpy),
        ("__memmove_chk", _memcpy),
        ("memset", _memset),
        ("__memset_chk", _memset),
        ("memcmp", _memcmp),
        ("memchr", _memchr),
        ("strlen", _strlen),
        ("__strlen_chk", _strlen),
        ("strnlen", _strnlen),
        ("strcmp", _strcmp),
        ("strncmp", _strncmp),
        ("strcpy", _strcpy),
        ("__strcpy_chk", _strcpy),
        ("strncpy", _strncpy),
        ("strchr", _strchr),
        ("strrchr", _strrchr),
        ("strstr", _strstr),
        ("strpbrk", _strpbrk),
        ("strspn", _strspn),
        ("strcspn", _strcspn),
        ("strdup", _strdup),
        ("strndup", _strndup),
    ):
        _reg(nm, fn)

    # ---- C++ Guard / pthread / Laufzeit ----------------------------------
    def _cxa_guard_acquire(cpu, _ffi):
        gptr = int(cpu.x[0]) & _M64
        if not gptr:
            return 0
        flag = cpu.m.rb(gptr, 1)[0]
        if (flag & 1) == 0:
            cpu.m.wb(gptr, b"\x02")
            return 1
        return 0

    def _cxa_guard_release(cpu, _ffi):
        gptr = int(cpu.x[0]) & _M64
        if gptr:
            cpu.m.wb(gptr, b"\x01")
        return 0

    def _cxa_guard_abort(cpu, _ffi):
        gptr = int(cpu.x[0]) & _M64
        if gptr:
            cpu.m.wb(gptr, b"\x00")
        return 0

    def _pthread_once(cpu, _ffi):
        once_ptr = int(cpu.x[0]) & _M64
        init_fn = int(cpu.x[1]) & _M64
        if not once_ptr:
            return 0
        cur = int.from_bytes(cpu.m.rb(once_ptr, 4), "little")
        if cur != 0:
            return 0
        cpu.m.wb(once_ptr, struct.pack("<I", 2))
        if init_fn:
            saved_x = list(cpu.x)
            saved_sp = int(cpu.sp)
            saved_lr = int(cpu.lr)
            saved_pc = int(getattr(cpu, "pc", 0) or 0)
            saved_flags = (cpu.n, cpu.z, cpu.c, cpu.vf)
            saved_stopped = bool(getattr(cpu, "stopped", False))
            saved_reason = getattr(cpu, "stop_reason", None)
            try:
                cpu.run(init_fn, (), maxins=50_000, max_wall_s=0.25)
            except Exception:
                pass
            finally:
                cpu.x[:] = saved_x
                cpu.sp = saved_sp
                cpu.lr = saved_lr
                cpu.pc = saved_pc
                cpu.n, cpu.z, cpu.c, cpu.vf = saved_flags
                cpu.stopped = saved_stopped
                cpu.stop_reason = saved_reason
        return 0

    def _cur_tls_tid() -> int:
        sched = getattr(eng, "_thread_sched", None)
        if sched is not None and getattr(sched, "current_tid", None) is not None:
            return int(sched.current_tid)
        return int(getattr(getattr(eng, "cpu", None), "tpidr_el0", 0) or 0)

    def _pthread_key_create(cpu, _ffi):
        kptr = int(cpu.x[0]) & _M64
        nxt = int(getattr(eng, "_tls_next_key", 1) or 1)
        eng._tls_next_key = nxt + 1
        keys = getattr(eng, "_tls_keys", None)
        if keys is None:
            keys = {}
            eng._tls_keys = keys
        tid = _cur_tls_tid()
        keys.setdefault((tid, nxt), 0)
        if kptr:
            cpu.m.wb(kptr, struct.pack("<I", nxt & _M32))
        return 0

    def _pthread_key_delete(cpu, _ffi):
        k = int(cpu.x[0]) & _M32
        keys = getattr(eng, "_tls_keys", None)
        if isinstance(keys, dict):
            for kt in [tkey for tkey in keys if (isinstance(tkey, tuple) and tkey[1] == k) or tkey == k]:
                keys.pop(kt, None)
        return 0

    def _pthread_setspecific(cpu, _ffi):
        k = int(cpu.x[0]) & _M32
        v = int(cpu.x[1]) & _M64
        keys = getattr(eng, "_tls_keys", None)
        if keys is None:
            keys = {}
            eng._tls_keys = keys
        keys[(_cur_tls_tid(), k)] = v
        return 0

    def _pthread_getspecific(cpu, _ffi):
        k = int(cpu.x[0]) & _M32
        keys = getattr(eng, "_tls_keys", None) or {}
        tid = _cur_tls_tid()
        if (tid, k) in keys:
            return int(keys[(tid, k)]) & _M64
        return int(keys.get(k, 0)) & _M64

    def _run_coop_pthread(cpu, entry: int, arg: int) -> None:
        if not entry:
            return
        stk = _libc_alloc(eng, 0x10000)
        if not stk:
            return
        saved_x = list(cpu.x)
        saved_sp = int(cpu.sp)
        saved_lr = int(cpu.lr)
        saved_pc = int(getattr(cpu, "pc", 0) or 0)
        saved_flags = (cpu.n, cpu.z, cpu.c, cpu.vf)
        saved_v = [bytes(vb) for vb in getattr(cpu, "v", ())] if hasattr(cpu, "v") else None
        saved_stopped = bool(getattr(cpu, "stopped", False))
        saved_reason = getattr(cpu, "stop_reason", None)
        eng._in_coop_pthread = int(getattr(eng, "_in_coop_pthread", 0) or 0) + 1
        cpu._in_coop_pthread = int(getattr(cpu, "_in_coop_pthread", 0) or 0) + 1
        try:
            cpu.sp = (stk + 0xF800) & ~0xF
            cpu.run(int(entry) & _M64, (int(arg) & _M64,), maxins=200_000, max_wall_s=0.35)
        except Exception:
            pass
        finally:
            cpu._in_coop_pthread = max(0, int(getattr(cpu, "_in_coop_pthread", 1) or 1) - 1)
            eng._in_coop_pthread = max(0, int(getattr(eng, "_in_coop_pthread", 1) or 1) - 1)
            cpu.x[:] = saved_x
            cpu.sp = saved_sp
            cpu.lr = saved_lr
            cpu.pc = saved_pc
            cpu.n, cpu.z, cpu.c, cpu.vf = saved_flags
            if saved_v is not None and hasattr(cpu, "v"):
                for idx_v, vb in enumerate(saved_v):
                    if idx_v < len(cpu.v):
                        cpu.v[idx_v][:] = vb
            if hasattr(cpu, "_v_dirty"):
                cpu._v_dirty = True
            cpu.stopped = saved_stopped
            cpu.stop_reason = saved_reason

    def _pthread_create(cpu, _ffi):
        tid_ptr = int(cpu.x[0]) & _M64
        start_routine = int(cpu.x[2]) & _M64
        arg = int(cpu.x[3]) & _M64
        from core.native.thread_scheduler import get_thread_scheduler
        sched = get_thread_scheduler(eng)
        nxt = int(getattr(eng, "_libc_next_tid", 2001) or 2001)
        while nxt in sched.threads:
            nxt += 1
        eng._libc_next_tid = nxt + 1
        if tid_ptr:
            cpu.m.wb(tid_ptr, nxt.to_bytes(8, "little"))
        if start_routine:
            sched.spawn(start_routine, arg, tid=nxt)
            q = getattr(eng, "_pending_pthreads", None)
            if q is None:
                q = []
                eng._pending_pthreads = q
            if len(q) < 64:
                q.append((nxt, start_routine, arg))
        return 0

    def _pthread_cond_wait_impl(cpu, _ffi, timed: bool = False):
        cond_ptr = int(cpu.x[0]) & _M64
        from core.native.thread_scheduler import get_thread_scheduler
        sched = get_thread_scheduler(eng)
        streak = getattr(eng, "_cond_wait_streak", None)
        if streak is None:
            streak = {}
            eng._cond_wait_streak = streak

        if sched.in_loop and sched.active_tid != sched.main_tid:
            sched.schedule_until(cpu, "WAIT_COND", wait_key=cond_ptr)
            return 0

        if sched.has_runnable_worker():
            streak[cond_ptr] = 0
            q = getattr(eng, "_pending_pthreads", None)
            if q:
                q.clear()
            sched.schedule_until(cpu, "WAIT_COND", wait_key=cond_ptr)
            return 0

        cnt = int(streak.get(cond_ptr, 0)) + 1
        streak[cond_ptr] = cnt
        if cnt > 64:
            streak[cond_ptr] = 0
            cpu.stopped = True
            cpu.stop_reason = f"cond_wait_stall@0x{int(getattr(cpu, 'pc', 0) or 0) & _M64:x}"
            return 110
        return 0

    def _pthread_cond_signal_impl(cpu, _ffi, broadcast: bool = False):
        cond_ptr = int(cpu.x[0]) & _M64
        from core.native.thread_scheduler import get_thread_scheduler
        sched = get_thread_scheduler(eng)
        sched.wake(("WAIT_COND",), cond_ptr, max_wake=64 if broadcast else 1)
        streak = getattr(eng, "_cond_wait_streak", None)
        if isinstance(streak, dict):
            streak[cond_ptr] = 0
        return 0

    def _pthread_join(cpu, _ffi):
        tid = int(cpu.x[0]) & _M64
        retval_ptr = int(cpu.x[1]) & _M64
        from core.native.thread_scheduler import get_thread_scheduler
        sched = get_thread_scheduler(eng)
        tctx = sched.threads.get(tid)
        if tctx is not None and tctx.state != "EXITED":
            sched.schedule_until(
                cpu,
                "WAIT_JOIN",
                wait_key=tid,
                is_ready_fn=lambda: sched.threads.get(tid) is not None and sched.threads[tid].state == "EXITED",
            )
        if retval_ptr and tctx is not None and tctx.state == "EXITED":
            cpu.m.wb(retval_ptr, (int(tctx.ret_val) & _M64).to_bytes(8, "little"))
        return 0

    def _sched_yield_fn(cpu, _ffi):
        from core.native.thread_scheduler import get_thread_scheduler
        sched = get_thread_scheduler(eng)
        if sched.in_loop or sched.has_runnable_worker():
            sched.schedule_until(cpu, "READY", 0)
        return 0

    def _default_stack_bounds(cpu) -> tuple[int, int, int]:
        sp_now = int(getattr(cpu, "sp", 0x7FF00000) or 0x7FF00000) & _M64
        stack_size = 0x800000  # 8 MiB (Android/Bionic Hauptthread-Standard)
        stack_base = max(0x10000, (sp_now - 0x7E0000) & ~0xFFF)
        return (stack_base, stack_size, 4096)

    def _pthread_attr_setget_store():
        store = getattr(eng, "_pthread_attrs", None)
        if store is None:
            store = {}
            eng._pthread_attrs = store
        return store

    def _pthread_getattr_np(cpu, _ffi):
        attr_ptr = int(cpu.x[1]) & _M64
        if attr_ptr:
            _pthread_attr_setget_store()[attr_ptr] = _default_stack_bounds(cpu)
        return 0

    def _pthread_attr_getstack(cpu, _ffi):
        attr_ptr = int(cpu.x[0]) & _M64
        out_base = int(cpu.x[1]) & _M64
        out_size = int(cpu.x[2]) & _M64
        base, sz, _guard = _pthread_attr_setget_store().get(attr_ptr, _default_stack_bounds(cpu))
        if out_base:
            cpu.m.wb(out_base, int(base).to_bytes(8, "little"))
        if out_size:
            cpu.m.wb(out_size, int(sz).to_bytes(8, "little"))
        return 0

    def _pthread_attr_getstacksize(cpu, _ffi):
        attr_ptr = int(cpu.x[0]) & _M64
        out_size = int(cpu.x[1]) & _M64
        _base, sz, _guard = _pthread_attr_setget_store().get(attr_ptr, _default_stack_bounds(cpu))
        if out_size:
            cpu.m.wb(out_size, int(sz).to_bytes(8, "little"))
        return 0

    def _pthread_attr_getguardsize(cpu, _ffi):
        attr_ptr = int(cpu.x[0]) & _M64
        out_guard = int(cpu.x[1]) & _M64
        _base, _sz, guard = _pthread_attr_setget_store().get(attr_ptr, _default_stack_bounds(cpu))
        if out_guard:
            cpu.m.wb(out_guard, int(guard).to_bytes(8, "little"))
        return 0

    def _errno_fn(cpu, _ffi):
        tls = ensure_tls_page(eng)
        return (tls + TLS_ERRNO_OFF) & _M64

    def _sysconf(cpu, _ffi):
        name = _u64_to_signed(cpu.x[0])
        if name in (30, 39):        # _SC_PAGESIZE (glibc=30, bionic=39)
            return 4096
        if name in (83, 84, 96, 97):  # _SC_NPROCESSORS_CONF / _ONLN
            return 4
        return 0

    def _cfg_val(key: str, default: int) -> int:
        os_ = getattr(eng, "_os", None)
        cfg = getattr(os_, "config", None) or {}
        try:
            return int(cfg.get(key, default)) & _M64
        except Exception:
            return int(default) & _M64

    def _make_stop(reason: str):
        def _stop_fn(cpu, _ffi):
            cpu.stopped = True
            cpu.stop_reason = reason
            return 0
        return _stop_fn

    def _noop_zero(cpu, _ffi):
        return 0

    def _prop_lookup(nm):
        os_st = getattr(eng, "_os", None)
        cfg = (getattr(os_st, "config", None) or {}) if os_st is not None else {}
        custom = cfg.get("sysprops") if isinstance(cfg.get("sysprops"), dict) else {}
        dp = getattr(getattr(eng, "_stubs", None), "_device_profile", None)
        defaults = {
            "ro.build.version.sdk": str(getattr(dp, "sdk_int", 34) if dp else 34),
            "ro.build.version.release": str(getattr(dp, "release", "14") if dp else "14"),
            "ro.product.model": str(getattr(dp, "model", "Pixel 9 Pro") if dp else "Pixel 9 Pro"),
            "ro.product.brand": str(getattr(dp, "brand", "google") if dp else "google"),
            "ro.product.device": str(getattr(dp, "device", "caiman") if dp else "caiman"),
            "ro.product.manufacturer": str(getattr(dp, "manufacturer", "Google") if dp else "Google"),
            "ro.product.cpu.abi": "arm64-v8a",
            "ro.hardware": str(getattr(dp, "hardware", "caiman") if dp else "caiman"),
            "ro.bootloader": "caiman-1.0",
            "ro.build.tags": "release-keys",
            "ro.build.type": "user",
            "ro.boot.verifiedbootstate": "green",
            "ro.secure": "1",
            "ro.debuggable": "0",
        }
        return str(custom.get(nm, defaults.get(nm, "")))

    def _sys_prop_get(cpu, _ffi):
        nm = _read_cstr(cpu, int(cpu.x[0])).decode("utf-8", errors="replace")
        dst = int(cpu.x[1]) & _M64
        val = _prop_lookup(nm)
        enc = val.encode("utf-8", errors="replace")[:91]
        if dst:
            cpu.m.wb(dst, enc + b"\x00")
        return len(enc)

    def _system_property_find(cpu, _ffi):
        nm = _read_cstr(cpu, int(cpu.x[0])).decode("utf-8", errors="replace")
        val = _prop_lookup(nm)
        if not val:
            return 0
        p = _libc_alloc(eng, 128, zero=True)
        if p:
            props_map = getattr(eng, "_prop_infos", None)
            if not isinstance(props_map, dict):
                props_map = {}
                eng._prop_infos = props_map
            props_map[p] = (nm, val)
        return p

    def _system_property_read_cb(cpu, _ffi):
        pi = int(cpu.x[0]) & _M64
        cb = int(cpu.x[1]) & _M64
        cookie = int(cpu.x[2]) & _M64
        info = (getattr(eng, "_prop_infos", None) or {}).get(pi)
        if not info or not cb:
            return 0
        nm, val = info
        np_ = _libc_alloc(eng, len(nm) + 2, zero=True); cpu.m.wb(np_, nm.encode() + b"\x00")
        vp_ = _libc_alloc(eng, len(val) + 2, zero=True); cpu.m.wb(vp_, val.encode() + b"\x00")
        sx = list(cpu.x); spc = int(getattr(cpu, "pc", 0) or 0); slr = int(cpu.lr); ssp = int(cpu.sp)
        try:
            eng.run_function(cb, (cookie, np_, vp_, 1), maxins=20_000)
        finally:
            cpu.x[:] = sx; cpu.pc = spc; cpu.lr = slr; cpu.sp = ssp
        return 0

    def _android_log_write(cpu, _ffi):
        prio = int(cpu.x[0]) & 0xFFFFFFFF
        tag = _read_cstr(cpu, int(cpu.x[1])).decode("utf-8", errors="replace")
        msg = _read_cstr(cpu, int(cpu.x[2])).decode("utf-8", errors="replace")
        logs = getattr(eng, "_android_logs", None)
        if logs is None:
            logs = []
            eng._android_logs = logs
        logs.append({"prio": prio, "tag": tag, "msg": msg})
        return len(msg)

    def _next_rng_seq():
        cur = getattr(eng, "_rng_seq", None)
        if cur is None:
            dseed = getattr(eng, "_deterministic_seed", None)
            cur = int(dseed) & 0xFFFFFFFF if dseed is not None else 0x13572468
        nxt = (int(cur) * 1664525 + 1013904223) & 0xFFFFFFFF
        eng._rng_seq = nxt
        return nxt

    def _getauxval(cpu, _ffi):
        t = int(cpu.x[0]) & _M64
        if t == 6:    # AT_PAGESZ
            return 4096
        if t == 16:   # AT_HWCAP
            is_uc = (getattr(eng, "backend", None) or getattr(eng, "backend_name", "")) == "unicorn"
            return 0xFF if is_uc else 0x8B
        if t == 25:   # AT_RANDOM
            p = _libc_alloc(eng, 16, zero=False)
            if p:
                rnd = b"".join(struct.pack("<I", _next_rng_seq()) for _ in range(4))
                cpu.m.wb(p, rnd)
            return p
        return 0

    def _unused_rng_marker():
        return _next_rng_seq()
        return nxt

    def _arc4random(cpu, _ffi):
        seq = _next_rng_seq()
        return ((seq * 0x9E3779B1) ^ 0xA5A55A5A) & 0xFFFFFFFF

    def _arc4random_buf(cpu, _ffi):
        dst = int(cpu.x[0]) & _M64
        n = min(int(cpu.x[1]) & _M64, _MAX_COPY)
        if dst and n > 0:
            seq = _next_rng_seq()
            seed_b = bytes(((seq + i * 37) & 0xFF) for i in range(min(n, 256)))
            raw = (seed_b * ((n // max(1, len(seed_b))) + 1))[:n]
            cpu.m.wb(dst, raw)
        return 0

    def _getentropy(cpu, _ffi):
        _arc4random_buf(cpu, _ffi)
        return 0

    def _set_errno(err_val: int) -> None:
        tls = ensure_tls_page(eng)
        try:
            eng.cpu.m.wb(tls + TLS_ERRNO_OFF, struct.pack("<I", int(err_val) & _M32))
        except Exception:
            pass

    def _invoke_os_syscall(cpu, nr: int, a0=0, a1=0, a2=0, a3=0, a4=0, a5=0):
        os_st = getattr(eng, "_os", None)
        handler = getattr(os_st, "handler", None) if os_st is not None else None
        if handler is None:
            return None
        saved = ([int(cpu.x[i]) & _M64 for i in range(9)], int(getattr(cpu, "pc", 0) or 0))
        try:
            cpu.x[0] = int(a0) & _M64
            cpu.x[1] = int(a1) & _M64
            cpu.x[2] = int(a2) & _M64
            cpu.x[3] = int(a3) & _M64
            cpu.x[4] = int(a4) & _M64
            cpu.x[5] = int(a5) & _M64
            cpu.x[8] = int(nr) & _M64
            handled = handler.dispatch(int(nr), cpu, eng.mem, os_st.env)
            if not handled:
                return None
            raw_ret = int(cpu.x[0]) & _M64
        finally:
            prev_x, prev_pc = saved
            cpu.x[:9] = prev_x
            cpu.pc = prev_pc
        sret = _u64_to_signed(raw_ret)
        if -4096 < sret < 0:
            _set_errno(-sret)
            return (-1) & _M64
        return raw_ret

    def _rng_fill_bytes(n: int) -> bytes:
        n = min(max(0, int(n)), _MAX_COPY)
        out = bytearray()
        while len(out) < n:
            seq = _next_rng_seq()
            word = ((seq * 0x9E3779B97F4A7C15) ^ 0xBF58476D1CE4E5B9) & _M64
            out.extend(word.to_bytes(8, "little"))
        return bytes(out[:n])

    def _alloc_mmap_region(length: int, zero: bool = True) -> int:
        sz = max(0x1000, ((min(int(length), 32 * 1024 * 1024) + 0xFFF) & ~0xFFF))
        ptr = _libc_alloc(eng, sz, zero=bool(zero), align=0x1000)
        if ptr and getattr(eng, "mem", None) is not None and hasattr(eng.mem, "map"):
            try:
                eng.mem.map(ptr, sz)
            except Exception:
                pass
        return ptr if ptr else ((-1) & _M64)

    def _open_impl(cpu, _ffi, path_arg: int, flags: int):
        path = _read_cstr(cpu, path_arg).decode("utf-8", errors="replace")
        if path in ("/dev/urandom", "/dev/random"):
            fds = getattr(eng, "_urandom_fds", None)
            if fds is None:
                fds = set()
                eng._urandom_fds = fds
            nxt_fd = int(getattr(eng, "_libc_virt_fd", 900) or 900)
            eng._libc_virt_fd = nxt_fd + 1
            fds.add(nxt_fd)
            return nxt_fd
        r = _invoke_os_syscall(cpu, 56, (-100) & _M64, path_arg, flags, 0)
        if r is not None:
            return r
        _set_errno(2)  # ENOENT
        return (-1) & _M64

    def _open(cpu, _ffi):
        return _open_impl(cpu, _ffi, int(cpu.x[0]) & _M64, int(cpu.x[1]) & 0xFFFFFFFF)

    def _openat(cpu, _ffi):
        dirfd = int(cpu.x[0]) & _M64
        path_arg = int(cpu.x[1]) & _M64
        flags = int(cpu.x[2]) & 0xFFFFFFFF
        path = _read_cstr(cpu, path_arg).decode("utf-8", errors="replace")
        if path in ("/dev/urandom", "/dev/random"):
            return _open_impl(cpu, _ffi, path_arg, flags)
        r = _invoke_os_syscall(cpu, 56, dirfd, path_arg, flags, int(cpu.x[3]) & _M32)
        if r is not None:
            return r
        _set_errno(2)
        return (-1) & _M64

    def _read(cpu, _ffi):
        fd = _u64_to_signed(cpu.x[0])
        buf = int(cpu.x[1]) & _M64
        count = min(int(cpu.x[2]) & _M64, _MAX_COPY)
        if fd in (getattr(eng, "_urandom_fds", None) or ()):
            if buf and count > 0:
                cpu.m.wb(buf, _rng_fill_bytes(count))
            return count
        r = _invoke_os_syscall(cpu, 63, int(cpu.x[0]) & _M64, buf, count)
        if r is not None:
            return r
        _set_errno(9)
        return (-1) & _M64

    def _write(cpu, _ffi):
        fd = _u64_to_signed(cpu.x[0])
        buf = int(cpu.x[1]) & _M64
        count = min(int(cpu.x[2]) & _M64, _MAX_COPY)
        r = _invoke_os_syscall(cpu, 64, int(cpu.x[0]) & _M64, buf, count)
        if r is not None:
            return r
        return count if fd in (1, 2) else ((-1) & _M64)

    def _close(cpu, _ffi):
        fd = _u64_to_signed(cpu.x[0])
        fds = getattr(eng, "_urandom_fds", None)
        if isinstance(fds, set) and fd in fds:
            fds.discard(fd)
            return 0
        r = _invoke_os_syscall(cpu, 57, int(cpu.x[0]) & _M64)
        return 0 if r is None else r

    def _lseek(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 62, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64, int(cpu.x[2]) & 0xFFFFFFFF)
        return 0 if r is None else r

    def _fstat(cpu, _ffi):
        fd = _u64_to_signed(cpu.x[0])
        stbuf = int(cpu.x[1]) & _M64
        if fd in (getattr(eng, "_urandom_fds", None) or ()):
            if stbuf:
                cpu.m.wb(stbuf, b"\x00" * 128)
            return 0
        r = _invoke_os_syscall(cpu, 80, int(cpu.x[0]) & _M64, stbuf)
        return r if r is not None else 0

    def _ftruncate(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 46, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64)
        return 0 if r is None else r

    def _fallocate(cpu, _ffi):
        r = _invoke_os_syscall(
            cpu, 47, int(cpu.x[0]) & _M64, int(cpu.x[1]) & 0xFFFFFFFF,
            int(cpu.x[2]) & _M64, int(cpu.x[3]) & _M64,
        )
        return 0 if r is None else r

    def _posix_fallocate(cpu, _ffi):
        off = int(cpu.x[1]) & _M64
        ln = int(cpu.x[2]) & _M64
        if off >= (1 << 63) or ln >= (1 << 63):
            return 22  # EINVAL
        r = _invoke_os_syscall(cpu, 47, int(cpu.x[0]) & _M64, 0, off, ln)
        if r == ((-1) & _M64):
            try:
                tls = ensure_tls_page(eng)
                return int.from_bytes(cpu.m.rb(tls + TLS_ERRNO_OFF, 4), "little") or 9
            except Exception:
                return 9
        return 0

    def _pread(cpu, _ffi):
        r = _invoke_os_syscall(
            cpu, 67, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64,
            int(cpu.x[2]) & _M64, int(cpu.x[3]) & _M64,
        )
        if r is not None:
            return r
        _set_errno(9)
        return (-1) & _M64

    def _pwrite(cpu, _ffi):
        r = _invoke_os_syscall(
            cpu, 68, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64,
            int(cpu.x[2]) & _M64, int(cpu.x[3]) & _M64,
        )
        if r is not None:
            return r
        _set_errno(9)
        return (-1) & _M64

    def _stat(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 79, (-100) & _M64, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64, 0)
        if r is not None:
            return r
        _set_errno(2)
        return (-1) & _M64

    def _fstatat(cpu, _ffi):
        r = _invoke_os_syscall(
            cpu, 79, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64,
            int(cpu.x[2]) & _M64, int(cpu.x[3]) & _M64,
        )
        if r is not None:
            return r
        _set_errno(2)
        return (-1) & _M64

    def _statvfs(cpu, _ffi):
        buf = int(cpu.x[1]) & _M64
        if buf:
            stvfs = struct.pack(
                "<QQQQQQQQQQQ",
                4096, 4096, 1048576, 524288, 524288,
                65536, 32768, 32768, 1, 0, 255,
            ) + (b"\x00" * 24)
            cpu.m.wb(buf, stvfs)
        return 0

    def _flock_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 32, int(cpu.x[0]) & _M64, int(cpu.x[1]) & 0xFFFFFFFF)
        return 0 if r is None else r

    def _fcntl_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 25, int(cpu.x[0]) & _M64, int(cpu.x[1]) & 0xFFFFFFFF, int(cpu.x[2]) & _M64)
        return 0 if r is None else r

    def _fsync_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 82, int(cpu.x[0]) & _M64)
        return 0 if r is None else r

    def _fdatasync_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 83, int(cpu.x[0]) & _M64)
        return 0 if r is None else r

    def _msync_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 227, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64, int(cpu.x[2]) & 0xFFFFFFFF)
        return 0 if r is None else r

    def _mkdir_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 34, (-100) & _M64, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M32)
        return 0 if r is None else r

    def _unlink_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 35, (-100) & _M64, int(cpu.x[0]) & _M64, 0)
        return 0 if r is None else r

    def _rename_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 38, (-100) & _M64, int(cpu.x[0]) & _M64, (-100) & _M64, int(cpu.x[1]) & _M64)
        return 0 if r is None else r

    def _access_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 48, (-100) & _M64, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M32, 0)
        return 0 if r is None else r

    def _mmap(cpu, _ffi):
        addr = int(cpu.x[0]) & _M64
        length = int(cpu.x[1]) & _M64
        prot = int(cpu.x[2]) & 0xFFFFFFFF
        flags = int(cpu.x[3]) & 0xFFFFFFFF
        fd = int(cpu.x[4]) & _M64
        off = int(cpu.x[5]) & _M64
        r = _invoke_os_syscall(cpu, 222, addr, length, prot, flags, fd, off)
        if r is not None and r != ((-1) & _M64) and r != 0:
            return r
        return _alloc_mmap_region(length, zero=True)

    def _munmap(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 215, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64)
        return 0 if r is None else r

    def _mprotect(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 226, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64, int(cpu.x[2]) & 0xFFFFFFFF)
        return 0 if r is None else r

    def _getrandom(cpu, _ffi):
        dst = int(cpu.x[0]) & _M64
        n = min(int(cpu.x[1]) & _M64, _MAX_COPY)
        if dst and n > 0:
            cpu.m.wb(dst, _rng_fill_bytes(n))
        return n

    def _clock_gettime(cpu, _ffi):
        clk_id = int(cpu.x[0]) & _M64
        tp = int(cpu.x[1]) & _M64
        r = _invoke_os_syscall(cpu, 113, clk_id, tp)
        if r is not None:
            return r
        if tp:
            cpu.m.wb(tp, struct.pack("<QQ", 1732276800, 0))
        return 0

    def _gettimeofday(cpu, _ffi):
        tv = int(cpu.x[0]) & _M64
        tz = int(cpu.x[1]) & _M64
        r = _invoke_os_syscall(cpu, 169, tv, tz)
        if r is not None:
            return r
        if tv:
            cpu.m.wb(tv, struct.pack("<QQ", 1732276800, 0))
        return 0

    def _syscall(cpu, _ffi):
        nr = int(cpu.x[0]) & _M64
        a0, a1, a2, a3, a4, a5 = (int(cpu.x[i]) & _M64 for i in range(1, 7))
        if nr == 178:  # __NR_gettid
            return _cfg_val("tid", 1234)
        if nr == 172:  # __NR_getpid
            return _cfg_val("pid", 1234)
        if nr == 278:  # __NR_getrandom
            if a0 and a1 > 0:
                cnt = min(a1, _MAX_COPY)
                cpu.m.wb(a0, _rng_fill_bytes(cnt))
                return cnt
            return 0
        if nr in (130, 131, 240, 270, 271):  # tkill/tgkill/rt_tgsigqueueinfo/process_vm_readv/writev
            return 0
        r = _invoke_os_syscall(cpu, nr, a0, a1, a2, a3, a4, a5)
        if r is not None:
            return r
        _set_errno(38)  # ENOSYS
        return (-1) & _M64

    def _strerror_r(cpu, _ffi):
        errnum = _u64_to_signed(cpu.x[0])
        buf = int(cpu.x[1]) & _M64
        buflen = min(int(cpu.x[2]) & _M64, 4096)
        msg = (os.strerror(errnum) if errnum > 0 else "Success")
        raw = msg.encode("utf-8", errors="replace")[: max(0, buflen - 1)] + b"\x00"
        if buf and buflen > 0:
            cpu.m.wb(buf, raw)
        return 0

    def _format_va(cpu, fmt: str, next_val_fn) -> str:
        out_parts = []
        i = 0
        while i < len(fmt):
            if fmt[i] == "%" and i + 1 < len(fmt):
                if fmt[i + 1] == "%":
                    out_parts.append("%")
                    i += 2
                    continue
                j = i + 1
                while j < len(fmt) and fmt[j] in "-+ #0123456789.*hlLzjt":
                    j += 1
                if j < len(fmt):
                    spec = fmt[j]
                    val = int(next_val_fn()) & _M64
                    if spec in ("d", "i"):
                        if "l" not in fmt[i:j]:
                            sv = val & 0xFFFFFFFF
                            out_parts.append(str(sv - 0x100000000 if sv >= 0x80000000 else sv))
                        else:
                            out_parts.append(str(_u64_to_signed(val)))
                    elif spec == "u":
                        out_parts.append(str(val & 0xFFFFFFFF if "l" not in fmt[i:j] else val))
                    elif spec in ("x", "X", "p"):
                        h = f"{val:x}"
                        out_parts.append(("0x" + h) if spec == "p" else (h.upper() if spec == "X" else h))
                    elif spec == "s":
                        out_parts.append(_read_cstr(cpu, val).decode("utf-8", "replace") if val else "(null)")
                    elif spec == "c":
                        out_parts.append(chr(val & 0x7F))
                    else:
                        out_parts.append(fmt[i : j + 1])
                    i = j + 1
                    continue
            out_parts.append(fmt[i])
            i += 1
        return "".join(out_parts)

    def _snprintf(cpu, _ffi):
        dst = int(cpu.x[0]) & _M64
        sz = min(int(cpu.x[1]) & _M64, 65536)
        fmt_addr = int(cpu.x[2]) & _M64
        fmt = _read_cstr(cpu, fmt_addr).decode("utf-8", errors="replace")
        state = {"arg_idx": 3}
        def _next_reg():
            ai = state["arg_idx"]
            state["arg_idx"] += 1
            return int(cpu.x[ai]) & _M64 if ai < 8 else 0
        txt = _format_va(cpu, fmt, _next_reg)
        raw = txt.encode("utf-8", errors="replace")
        if dst and sz > 0:
            clip = raw[: sz - 1]
            cpu.m.wb(dst, clip + b"\x00")
        return len(raw)

    def _vsnprintf(cpu, _ffi):
        dst = int(cpu.x[0]) & _M64
        sz = min(int(cpu.x[1]) & _M64, 65536)
        fmt = _read_cstr(cpu, int(cpu.x[2]) & _M64).decode("utf-8", errors="replace")
        ap = int(cpu.x[3]) & _M64
        va_st = {"stack": 0, "gr_top": 0, "gr_offs": 0, "step": 0}
        if ap:
            try:
                stk, gr_top, _vr_top, gr_offs, _vr_offs = struct.unpack("<QQQii", cpu.m.rb(ap, 32))
                va_st["stack"] = stk
                va_st["gr_top"] = gr_top
                va_st["gr_offs"] = gr_offs
            except Exception:
                pass
        def _next_va():
            if not ap:
                return 0
            if va_st["gr_top"] and va_st["gr_offs"] < 0:
                addr = (va_st["gr_top"] + va_st["gr_offs"]) & _M64
                va_st["gr_offs"] += 8
                return int.from_bytes(cpu.m.rb(addr, 8), "little")
            if va_st["stack"]:
                addr = (va_st["stack"] + va_st["step"]) & _M64
                va_st["step"] += 8
                return int.from_bytes(cpu.m.rb(addr, 8), "little")
            val = int.from_bytes(cpu.m.rb((ap + va_st["step"]) & _M64, 8), "little")
            va_st["step"] += 8
            return val
        txt = _format_va(cpu, fmt, _next_va)
        raw = txt.encode("utf-8", errors="replace")
        if dst and sz > 0:
            cpu.m.wb(dst, raw[: sz - 1] + b"\x00")
        return len(raw)

    def _dl_iterate_phdr(cpu, _ffi):
        cb = int(cpu.x[0]) & _M64
        udata = int(cpu.x[1]) & _M64
        if not cb:
            return 0
        try:
            from core.native.linker import get_linker
            lnk = get_linker(eng)
            mods = list(getattr(lnk, "modules", ()) or ())
        except Exception:
            mods = []
        info_buf = _libc_alloc(eng, 64, zero=True)
        for mod in mods:
            name_b = (str(getattr(mod, "name", "") or "module.so")).encode("utf-8", "replace") + b"\x00"
            nptr = _libc_alloc(eng, len(name_b), zero=False)
            cpu.m.wb(nptr, name_b)
            segs = getattr(getattr(mod, "image", None), "segments", ()) or ()
            phdr_ptr = _libc_alloc(eng, max(56, len(segs) * 56), zero=True)
            for idx_s, sg in enumerate(segs):
                cpu.m.wb(phdr_ptr + idx_s * 56, struct.pack("<IIQQQQQQ", 1, sg.flags, sg.offset, sg.vaddr, sg.vaddr, sg.filesz, sg.memsz, sg.align or 4096))
            cpu.m.wb(info_buf, struct.pack("<QQQHH", int(getattr(mod, "load_bias", mod.base)) & _M64, nptr, phdr_ptr, len(segs) & 0xFFFF, 0)[:28])
            saved_x = list(cpu.x); saved_pc = int(getattr(cpu, "pc", 0) or 0); saved_lr = int(cpu.lr)
            saved_sp = int(cpu.sp)
            try:
                ret = int(eng.run_function(cb, (info_buf, 40, udata), maxins=50_000))
            finally:
                cpu.x[:] = saved_x; cpu.pc = saved_pc; cpu.lr = saved_lr; cpu.sp = saved_sp
            if ret != 0:
                return ret
        return 0

    def _cxa_alloc_exc(cpu, _ffi):
        sz = max(64, int(cpu.x[0]) & _M32)
        return _libc_alloc(eng, sz + 64, zero=True)

    def _cxa_throw(cpu, _ffi):
        exc_ptr = int(cpu.x[0]) & _M64
        tinfo = int(cpu.x[1]) & _M64
        devs = getattr(eng, "_deviations", None)
        if not isinstance(devs, list):
            devs = []
            eng._deviations = devs
        devs.append({"kind": "cxx_exception", "site": f"0x{int(cpu.lr) & _M64:x}", "detail": f"__cxa_throw(exc=0x{exc_ptr:x}, tinfo=0x{tinfo:x})"})
        cpu.stopped = True
        cpu.stop_reason = "cxx_exception"
        return 0

    def _crc32_fn(cpu, _ffi):
        crc = int(cpu.x[0]) & 0xFFFFFFFF
        buf = int(cpu.x[1]) & _M64
        ln = min(int(cpu.x[2]) & _M64, _MAX_COPY)
        if not buf:
            return 0
        return zlib.crc32(cpu.m.rb(buf, ln), crc) & 0xFFFFFFFF

    def _adler32_fn(cpu, _ffi):
        adl = int(cpu.x[0]) & 0xFFFFFFFF
        buf = int(cpu.x[1]) & _M64
        ln = min(int(cpu.x[2]) & _M64, _MAX_COPY)
        if not buf:
            return 1
        return zlib.adler32(cpu.m.rb(buf, ln), adl) & 0xFFFFFFFF

    def _android_set_abort_message(cpu, _ffi):
        msg = _read_cstr(cpu, cpu.x[0]).decode("utf-8", errors="replace")
        eng._abort_message = msg
        return 0

    def _pipe(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 59, int(cpu.x[0]) & _M64, 0)
        return r if r is not None else ((-1) & _M64)

    def _pipe2(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 59, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M32)
        return r if r is not None else ((-1) & _M64)

    def _eventfd(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 19, int(cpu.x[0]) & _M32, int(cpu.x[1]) & _M32)
        return r if r is not None else ((-1) & _M64)

    def _epoll_create(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 20, 0)
        return r if r is not None else ((-1) & _M64)

    def _epoll_create1(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 20, int(cpu.x[0]) & _M32)
        return r if r is not None else ((-1) & _M64)

    def _epoll_ctl(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 21, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M32, int(cpu.x[2]) & _M64, int(cpu.x[3]) & _M64)
        return r if r is not None else ((-1) & _M64)

    def _epoll_wait(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 22, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64, int(cpu.x[2]) & _M32, int(cpu.x[3]) & _M32, 0, 0)
        return r if r is not None else 0

    def _epoll_pwait_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 22, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64, int(cpu.x[2]) & _M32, int(cpu.x[3]) & _M32, int(cpu.x[4]) & _M64, 8)
        return r if r is not None else 0

    def _timerfd_create_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 85, int(cpu.x[0]) & _M32, int(cpu.x[1]) & _M32)
        return r if r is not None else ((-1) & _M64)

    def _timerfd_settime_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 86, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M32, int(cpu.x[2]) & _M64, int(cpu.x[3]) & _M64)
        return r if r is not None else ((-1) & _M64)

    def _timerfd_gettime_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 87, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64)
        return r if r is not None else ((-1) & _M64)

    def _memfd_create_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 279, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M32)
        return r if r is not None else ((-1) & _M64)

    def _signalfd_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 74, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64, 8, int(cpu.x[2]) & _M32)
        return r if r is not None else ((-1) & _M64)

    def _poll_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 73, int(cpu.x[0]) & _M64, int(cpu.x[1]) & _M64, 0, 0, 0)
        return r if r is not None else 0

    def _sigaction_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 134, int(cpu.x[0]) & _M32, int(cpu.x[1]) & _M64, int(cpu.x[2]) & _M64, 8)
        return r if r is not None else 0

    def _sigprocmask_fn(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 135, int(cpu.x[0]) & _M32, int(cpu.x[1]) & _M64, int(cpu.x[2]) & _M64, 8)
        return r if r is not None else 0

    def _posix_sems():
        s = getattr(eng, "_posix_sems", None)
        if s is None:
            s = {}
            eng._posix_sems = s
        return s

    def _sem_init(cpu, _ffi):
        sem_p = int(cpu.x[0]) & _M64
        val = int(cpu.x[2]) & _M32
        _posix_sems()[sem_p] = val
        if sem_p:
            try:
                cpu.m.wb(sem_p, struct.pack("<I", val))
            except Exception:
                pass
        return 0

    def _sem_destroy(cpu, _ffi):
        _posix_sems().pop(int(cpu.x[0]) & _M64, None)
        return 0

    def _sem_wait(cpu, _ffi):
        sem_p = int(cpu.x[0]) & _M64
        sems = _posix_sems()
        cur = int(sems.get(sem_p, 1))
        if cur <= 0:
            if int(getattr(cpu, "_in_coop_pthread", 0) or 0) > 0:
                cpu.stopped = True
                cpu.stop_reason = "pthread_yield"
            return 0
        nxt = cur - 1
        sems[sem_p] = nxt
        if sem_p:
            try:
                cpu.m.wb(sem_p, struct.pack("<I", nxt))
            except Exception:
                pass
        return 0

    def _sem_trywait(cpu, _ffi):
        sem_p = int(cpu.x[0]) & _M64
        sems = _posix_sems()
        cur = int(sems.get(sem_p, 0))
        if cur <= 0:
            _set_errno(11)  # EAGAIN
            return (-1) & _M64
        nxt = cur - 1
        sems[sem_p] = nxt
        if sem_p:
            try:
                cpu.m.wb(sem_p, struct.pack("<I", nxt))
            except Exception:
                pass
        return 0

    def _sem_timedwait(cpu, _ffi):
        sem_p = int(cpu.x[0]) & _M64
        sems = _posix_sems()
        cur = int(sems.get(sem_p, 0))
        if cur <= 0:
            _set_errno(110)  # ETIMEDOUT
            return (-1) & _M64
        nxt = cur - 1
        sems[sem_p] = nxt
        if sem_p:
            try:
                cpu.m.wb(sem_p, struct.pack("<I", nxt))
            except Exception:
                pass
        return 0

    def _sem_post(cpu, _ffi):
        sem_p = int(cpu.x[0]) & _M64
        sems = _posix_sems()
        nxt = int(sems.get(sem_p, 0)) + 1
        sems[sem_p] = nxt
        if sem_p:
            try:
                cpu.m.wb(sem_p, struct.pack("<I", nxt & _M32))
            except Exception:
                pass
        return 0

    def _sem_getvalue(cpu, _ffi):
        sem_p = int(cpu.x[0]) & _M64
        sval_p = int(cpu.x[1]) & _M64
        val = int(_posix_sems().get(sem_p, 0))
        if sval_p:
            try:
                cpu.m.wb(sval_p, struct.pack("<i", val))
            except Exception:
                pass
        return 0

    def _getaddrinfo(cpu, _ffi):
        import socket as _sock_mod
        node_p = int(cpu.x[0]) & _M64
        svc_p = int(cpu.x[1]) & _M64
        hints_p = int(cpu.x[2]) & _M64
        res_p = int(cpu.x[3]) & _M64
        node = _read_cstr(cpu, node_p).decode("utf-8", "replace").strip() if node_p else ""
        svc = _read_cstr(cpu, svc_p).decode("utf-8", "replace").strip() if svc_p else ""
        socktype = 1
        proto = 6
        if hints_p:
            try:
                _h_fl, _h_fam, _h_st, _h_pr = struct.unpack("<iiii", bytes(cpu.m.rb(hints_p, 16)))
                if _h_st:
                    socktype = _h_st
                if _h_pr:
                    proto = _h_pr
            except Exception:
                pass
        port = 0
        if svc.isdigit():
            port = int(svc) & 0xFFFF
        elif svc.lower() == "https":
            port = 443
        elif svc.lower() == "http":
            port = 80
        ip_bytes = b"\xc0\xa8\x01\x2a"  # 192.168.1.42 (realistisches WiFi statt QEMU 10.0.2.15)
        if not node or node.lower() in ("localhost", "ip6-localhost"):
            ip_bytes = b"\x7f\x00\x00\x01"
        else:
            try:
                ip_bytes = _sock_mod.inet_aton(node)
            except Exception:
                pass
        sa_ptr = _libc_alloc(eng, 16, zero=True, align=8)
        ai_ptr = _libc_alloc(eng, 48, zero=True, align=8)
        if not sa_ptr or not ai_ptr:
            return (-10) & _M64  # EAI_MEMORY
        # struct sockaddr_in: sin_family=AF_INET (LE u16=2), sin_port (BE u16), sin_addr (4B)
        sa = struct.pack("<H", 2) + struct.pack(">H", port) + ip_bytes + (b"\x00" * 8)
        cpu.m.wb(sa_ptr, sa)
        # struct addrinfo (AArch64 48 bytes):
        # 0: ai_flags(i32), 4: ai_family(i32=2), 8: ai_socktype(i32), 12: ai_protocol(i32),
        # 16: ai_addrlen(u32=16), 20: pad(u32), 24: ai_addr(u64), 32: ai_canonname(u64=0), 40: ai_next(u64=0)
        ai = struct.pack("<iiiiIIQQQ", 0, 2, socktype, proto, 16, 0, sa_ptr, 0, 0)
        cpu.m.wb(ai_ptr, ai)
        if res_p:
            cpu.m.wb(res_p, struct.pack("<Q", ai_ptr))
        return 0

    def _gai_strerror(cpu, _ffi):
        p = getattr(eng, "_gai_err_cstr", 0)
        if not p:
            p = _libc_alloc(eng, 64, zero=True, align=8)
            if p:
                cpu.m.wb(p, b"Name resolution error\x00")
                eng._gai_err_cstr = p
        return p

    def _libc_sock_wrap(nr):
        def _w(cpu, _ffi):
            r = _invoke_os_syscall(cpu, nr, cpu.x[0], cpu.x[1], cpu.x[2], cpu.x[3], cpu.x[4], cpu.x[5])
            return r if r is not None else ((-38) & _M64)
        return _w

    def _libc_send(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 206, cpu.x[0], cpu.x[1], cpu.x[2], cpu.x[3], 0, 0)
        return r if r is not None else ((-38) & _M64)

    def _libc_recv(cpu, _ffi):
        r = _invoke_os_syscall(cpu, 207, cpu.x[0], cpu.x[1], cpu.x[2], cpu.x[3], 0, 0)
        return r if r is not None else ((-38) & _M64)

    def _fopen(cpu, _ffi):
        path = _read_cstr(cpu, int(cpu.x[0]) & _M64).decode("utf-8", "replace")
        mode = _read_cstr(cpu, int(cpu.x[1]) & _M64).decode("utf-8", "replace") or "r"
        os_ = getattr(eng, "_os", None)
        if os_ is None:
            return 0
        flags = 0 if "r" in mode else (0x241 if "w" in mode else 0x441)
        fd = _invoke_os_syscall(cpu, 56, (-100) & _M64, int(cpu.x[0]) & _M64, flags, 0o644, 0, 0)
        if fd is None or _u64_to_signed(fd) < 0:
            return 0
        fp = _libc_alloc(eng, 32, zero=True)
        files = getattr(eng, "_stdio_files", None)
        if not isinstance(files, dict):
            files = {}
            eng._stdio_files = files
        files[fp] = {"fd": int(fd) & 0xFFFFFFFF, "eof": False, "path": path}
        return fp

    def _fread(cpu, _ffi):
        dst = int(cpu.x[0]) & _M64
        esz = int(cpu.x[1]) & _M64
        cnt = int(cpu.x[2]) & _M64
        fp = int(cpu.x[3]) & _M64
        finfo = (getattr(eng, "_stdio_files", None) or {}).get(fp)
        if not finfo or esz <= 0 or cnt <= 0:
            return 0
        tot = min(esz * cnt, _MAX_COPY)
        r = _invoke_os_syscall(cpu, 63, finfo["fd"], dst, tot, 0, 0, 0)
        n = _u64_to_signed(r) if r is not None else 0
        if n <= 0:
            finfo["eof"] = True
            return 0
        return n // esz

    def _fwrite(cpu, _ffi):
        src = int(cpu.x[0]) & _M64
        esz = int(cpu.x[1]) & _M64
        cnt = int(cpu.x[2]) & _M64
        fp = int(cpu.x[3]) & _M64
        finfo = (getattr(eng, "_stdio_files", None) or {}).get(fp)
        if not finfo or esz <= 0 or cnt <= 0:
            return 0
        tot = min(esz * cnt, _MAX_COPY)
        r = _invoke_os_syscall(cpu, 64, finfo["fd"], src, tot, 0, 0, 0)
        n = _u64_to_signed(r) if r is not None else 0
        return max(0, n) // esz

    def _fgets(cpu, _ffi):
        dst = int(cpu.x[0]) & _M64
        mx = int(cpu.x[1]) & 0xFFFFFFFF
        fp = int(cpu.x[2]) & _M64
        finfo = (getattr(eng, "_stdio_files", None) or {}).get(fp)
        if not finfo or mx <= 1 or not dst:
            return 0
        os_st = getattr(eng, "_os", None)
        if not os_st:
            return 0
        handler = getattr(os_st, "handler", None)
        fds = getattr(os_st, "fds", None)
        if not isinstance(fds, dict):
            fds = getattr(getattr(handler, "state", None), "fds", None) or {}
        fent = fds.get(finfo["fd"])
        if not fent:
            return 0
        if handler is not None and hasattr(handler, "_resolve_fd_bytes"):
            data = handler._resolve_fd_bytes(fent)
        elif hasattr(os_st, "_resolve_fd_bytes"):
            data = os_st._resolve_fd_bytes(fent)
        else:
            data = bytes(fent.get("data") or b"")
        pos = int(fent.get("pos", 0) or 0)
        if pos >= len(data):
            finfo["eof"] = True
            return 0
        nl = data.find(b"\n", pos)
        end = min(len(data), (nl + 1) if nl >= 0 else len(data), pos + mx - 1)
        chunk = data[pos:end]
        fent["pos"] = pos + len(chunk)
        cpu.m.wb(dst, chunk + b"\x00")
        return dst

    def _feof(cpu, _ffi):
        finfo = (getattr(eng, "_stdio_files", None) or {}).get(int(cpu.x[0]) & _M64)
        return 1 if (finfo and finfo.get("eof")) else 0

    def _fclose(cpu, _ffi):
        fp = int(cpu.x[0]) & _M64
        finfo = (getattr(eng, "_stdio_files", None) or {}).pop(fp, None)
        if finfo:
            _invoke_os_syscall(cpu, 57, finfo["fd"], 0, 0, 0, 0, 0)
        return 0

    def _opendir(cpu, _ffi):
        path = _read_cstr(cpu, int(cpu.x[0]) & _M64).decode("utf-8", "replace")
        os_st = getattr(eng, "_os", None)
        if os_st is None:
            return 0
        handler = getattr(os_st, "handler", None)
        if handler is not None and hasattr(handler, "_fs"):
            fs = handler._fs()
        elif hasattr(os_st, "_fs"):
            fs = os_st._fs()
        else:
            fs = getattr(os_st, "fs", None)
            if fs is None:
                try:
                    from .vfs import VFS
                    fs = VFS.from_state(os_st)
                    os_st.fs = fs
                except Exception:
                    fs = None
        if fs is None:
            return 0
        ino = fs.lookup(path)
        if ino is None or ino.kind != "dir":
            _set_errno(2)
            return 0
        norm_p = fs._norm(path) if hasattr(fs, "_norm") else path.rstrip("/") or "/"
        prefix = "/" if norm_p == "/" else (norm_p + "/")
        kids = set()
        for kp in (getattr(fs, "nodes", None) or {}):
            if kp.startswith(prefix):
                rest = kp[len(prefix):]
                if rest and "/" not in rest:
                    kids.add(rest)
        names = [".", ".."] + sorted(kids)
        dp = _libc_alloc(eng, 32, zero=True)
        dirs = getattr(eng, "_dir_streams", None)
        if not isinstance(dirs, dict):
            dirs = {}
            eng._dir_streams = dirs
        dirs[dp] = {"names": names, "idx": 0}
        return dp

    def _readdir(cpu, _ffi):
        dp = int(cpu.x[0]) & _M64
        st_d = (getattr(eng, "_dir_streams", None) or {}).get(dp)
        if not st_d or st_d["idx"] >= len(st_d["names"]):
            return 0
        nm = st_d["names"][st_d["idx"]]
        st_d["idx"] += 1
        ent_p = _libc_alloc(eng, 280, zero=True)
        nb = nm.encode("utf-8", "replace")[:254] + b"\x00"
        cpu.m.wb(ent_p, struct.pack("<QQHB", st_d["idx"], st_d["idx"] * 24, 24 + len(nb), 4))
        cpu.m.wb(ent_p + 19, nb)
        return ent_p

    def _closedir(cpu, _ffi):
        (getattr(eng, "_dir_streams", None) or {}).pop(int(cpu.x[0]) & _M64, None)
        return 0

    for nm, fn in (
        ("__cxa_guard_acquire", _cxa_guard_acquire),
        ("__cxa_guard_release", _cxa_guard_release),
        ("__system_property_find", _system_property_find),
        ("__system_property_read_callback", _system_property_read_cb),
        ("socket", _libc_sock_wrap(198)),
        ("socketpair", _libc_sock_wrap(199)),
        ("bind", _libc_sock_wrap(200)),
        ("listen", _libc_sock_wrap(201)),
        ("accept", _libc_sock_wrap(202)),
        ("accept4", _libc_sock_wrap(242)),
        ("connect", _libc_sock_wrap(203)),
        ("getsockname", _libc_sock_wrap(204)),
        ("getpeername", _libc_sock_wrap(205)),
        ("sendto", _libc_sock_wrap(206)),
        ("recvfrom", _libc_sock_wrap(207)),
        ("sendmsg", _libc_sock_wrap(211)),
        ("recvmsg", _libc_sock_wrap(212)),
        ("setsockopt", _libc_sock_wrap(208)),
        ("getsockopt", _libc_sock_wrap(209)),
        ("shutdown", _libc_sock_wrap(210)),
        ("send", _libc_send),
        ("recv", _libc_recv),
        ("fopen", _fopen),
        ("fread", _fread),
        ("fwrite", _fwrite),
        ("__fwrite_chk", _fwrite),
        ("fgets", _fgets),
        ("feof", _feof),
        ("fclose", _fclose),
        ("opendir", _opendir),
        ("readdir", _readdir),
        ("closedir", _closedir),
        ("__cxa_guard_abort", _cxa_guard_abort),
        ("__cxa_atexit", _noop_zero),
        ("__cxa_finalize", _noop_zero),
        ("atexit", _noop_zero),
        ("pthread_once", _pthread_once),
        ("pthread_mutex_init", _noop_zero),
        ("pthread_mutex_lock", _noop_zero),
        ("pthread_mutex_trylock", _noop_zero),
        ("pthread_mutex_unlock", _noop_zero),
        ("pthread_mutex_destroy", _noop_zero),
        ("pthread_mutexattr_init", _noop_zero),
        ("pthread_mutexattr_settype", _noop_zero),
        ("pthread_mutexattr_destroy", _noop_zero),
        ("pthread_rwlock_init", _noop_zero),
        ("pthread_rwlock_rdlock", _noop_zero),
        ("pthread_rwlock_wrlock", _noop_zero),
        ("pthread_rwlock_unlock", _noop_zero),
        ("pthread_rwlock_destroy", _noop_zero),
        ("pthread_cond_init", _noop_zero),
        ("pthread_cond_wait", lambda c, f: _pthread_cond_wait_impl(c, f, timed=False)),
        ("pthread_cond_timedwait", lambda c, f: _pthread_cond_wait_impl(c, f, timed=True)),
        ("pthread_cond_signal", lambda c, f: _pthread_cond_signal_impl(c, f, broadcast=False)),
        ("pthread_cond_broadcast", lambda c, f: _pthread_cond_signal_impl(c, f, broadcast=True)),
        ("sched_yield", _sched_yield_fn),
        ("pthread_cond_destroy", _noop_zero),
        ("pthread_condattr_init", _noop_zero),
        ("pthread_condattr_destroy", _noop_zero),
        ("pthread_condattr_setclock", _noop_zero),
        ("pthread_attr_init", _noop_zero),
        ("pthread_attr_setdetachstate", _noop_zero),
        ("pthread_attr_destroy", _noop_zero),
        ("pthread_getattr_np", _pthread_getattr_np),
        ("pthread_attr_getstack", _pthread_attr_getstack),
        ("pthread_attr_getstacksize", _pthread_attr_getstacksize),
        ("pthread_attr_getguardsize", _pthread_attr_getguardsize),
        ("pthread_detach", _noop_zero),
        ("pthread_join", _pthread_join),
        ("pthread_key_create", _pthread_key_create),
        ("pthread_key_delete", _pthread_key_delete),
        ("pthread_setspecific", _pthread_setspecific),
        ("pthread_getspecific", _pthread_getspecific),
        ("pthread_self", lambda _c, _f: (int(getattr(getattr(eng, "_thread_sched", None), "active_tid", 0) or 0) or _cfg_val("tid", 1234))),
        ("pthread_create", _pthread_create),
        ("__errno", _errno_fn),
        ("__errno_location", _errno_fn),
        ("getpagesize", lambda _c, _f: 4096),
        ("sysconf", _sysconf),
        ("getpid", lambda _c, _f: _cfg_val("pid", 1234)),
        ("gettid", lambda _c, _f: (int(getattr(getattr(eng, "_thread_sched", None), "active_tid", 0) or 0) or _cfg_val("tid", 1234))),
        ("getuid", lambda _c, _f: _cfg_val("uid", 10234)),
        ("geteuid", lambda _c, _f: _cfg_val("uid", 10234)),
        ("__system_property_get", _sys_prop_get),
        ("getauxval", _getauxval),
        ("arc4random", _arc4random),
        ("arc4random_buf", _arc4random_buf),
        ("getentropy", _getentropy),
        ("getrandom", _getrandom),
        ("syscall", _syscall),
        ("open", _open),
        ("open64", _open),
        ("openat", _openat),
        ("read", _read),
        ("__read_chk", _read),
        ("write", _write),
        ("__write_chk", _write),
        ("close", _close),
        ("lseek", _lseek),
        ("readlink", _readlink),
        ("__readlink_chk", _readlink),
        ("fstat", _fstat),
        ("fstat64", _fstat),
        ("stat", _stat),
        ("stat64", _stat),
        ("lstat", _stat),
        ("lstat64", _stat),
        ("fstatat", _fstatat),
        ("fstatat64", _fstatat),
        ("ftruncate", _ftruncate),
        ("ftruncate64", _ftruncate),
        ("fallocate", _fallocate),
        ("fallocate64", _fallocate),
        ("posix_fallocate", _posix_fallocate),
        ("posix_fallocate64", _posix_fallocate),
        ("pread", _pread),
        ("__pread_chk", _pread),
        ("pread64", _pread),
        ("pwrite", _pwrite),
        ("pwrite64", _pwrite),
        ("statvfs", _statvfs),
        ("fstatvfs", _statvfs),
        ("statfs", _statvfs),
        ("fstatfs", _statvfs),
        ("flock", _flock_fn),
        ("fcntl", _fcntl_fn),
        ("fsync", _fsync_fn),
        ("fdatasync", _fdatasync_fn),
        ("msync", _msync_fn),
        ("mkdir", _mkdir_fn),
        ("unlink", _unlink_fn),
        ("remove", _unlink_fn),
        ("rename", _rename_fn),
        ("access", _access_fn),
        ("mmap", _mmap),
        ("mmap64", _mmap),
        ("munmap", _munmap),
        ("mprotect", _mprotect),
        ("madvise", _noop_zero),
        ("prctl", _noop_zero),
        ("sched_yield", _noop_zero),
        ("nanosleep", _noop_zero),
        ("usleep", _noop_zero),
        ("clock_gettime", _clock_gettime),
        ("gettimeofday", _gettimeofday),
        ("strerror_r", _strerror_r),
        ("__gnu_strerror_r", _strerror_r),
        ("snprintf", _snprintf),
        ("vsnprintf", _vsnprintf),
        ("__vsnprintf_chk", _vsnprintf),
        ("crc32", _crc32_fn),
        ("adler32", _adler32_fn),
        ("android_set_abort_message", _android_set_abort_message),
        ("abort", _make_stop("abort")),
        ("__stack_chk_fail", _make_stop("stack_chk_fail")),
        ("_exit", _make_stop("_exit")),
        ("exit", _make_stop("exit")),
        ("dl_iterate_phdr", _dl_iterate_phdr),
        ("__cxa_allocate_exception", _cxa_alloc_exc),
        ("__cxa_throw", _cxa_throw),
        ("__android_log_print", _android_log_write),
        ("__android_log_write", _android_log_write),
        ("__android_log_vprint", _android_log_write),
        ("pipe", _pipe),
        ("pipe2", _pipe2),
        ("eventfd", _eventfd),
        ("epoll_create", _epoll_create),
        ("epoll_create1", _epoll_create1),
        ("epoll_ctl", _epoll_ctl),
        ("epoll_wait", _epoll_wait),
        ("epoll_pwait", _epoll_pwait_fn),
        ("timerfd_create", _timerfd_create_fn),
        ("timerfd_settime", _timerfd_settime_fn),
        ("timerfd_gettime", _timerfd_gettime_fn),
        ("memfd_create", _memfd_create_fn),
        ("signalfd", _signalfd_fn),
        ("poll", _poll_fn),
        ("__poll_chk", _poll_fn),
        ("ppoll", _poll_fn),
        ("sigaction", _sigaction_fn),
        ("sigprocmask", _sigprocmask_fn),
        ("signal", _noop_zero),
        ("sem_init", _sem_init),
        ("sem_destroy", _sem_destroy),
        ("sem_wait", _sem_wait),
        ("sem_trywait", _sem_trywait),
        ("sem_timedwait", _sem_timedwait),
        ("sem_post", _sem_post),
        ("sem_getvalue", _sem_getvalue),
        ("getaddrinfo", _getaddrinfo),
        ("freeaddrinfo", _noop_zero),
        ("gai_strerror", _gai_strerror),
    ):
        _reg(nm, fn)

    return added


def install_unicorn_leaf_trampolines(eng, ffi) -> int:
    """Installiert heisse AArch64-Leaf-Funktionen (pthread_mutex/cond/rwlock, memcpy, memset)
    als direkten Maschinencode auf einer System-Trampolin-Seite unter Unicorn (ohne BRK-Exits)."""
    _bname = getattr(eng, "backend", None) or getattr(eng, "backend_name", "")
    if eng is None or ffi is None or _bname != "unicorn":
        return 0
    tbase = 0x7A200000
    if not getattr(eng, "_leaf_trampolines_mapped", False):
        try:
            eng.mem.map(tbase, 0x1000, 7)
        except Exception:
            pass
        ret0_va = tbase
        eng.mem.write(ret0_va, struct.pack("<II", 0xD2800000, 0xD65F03C0))
        memcpy_va = tbase + 0x20
        eng.mem.write(
            memcpy_va,
            struct.pack(
                "<IIIIIII",
                0xAA0003E3,  # mov x3, x0
                0xB40000A2,  # cbz x2, done
                0x38401424,  # ldrb w4, [x1], #1
                0x38001464,  # strb w4, [x3], #1
                0xF1000442,  # subs x2, x2, #1
                0x54FFFFA1,  # b.ne loop
                0xD65F03C0,  # ret
            ),
        )
        memset_va = tbase + 0x60
        eng.mem.write(
            memset_va,
            struct.pack(
                "<IIIIII",
                0xAA0003E3,  # mov x3, x0
                0xB4000082,  # cbz x2, done
                0x38001461,  # strb w1, [x3], #1
                0xF1000442,  # subs x2, x2, #1
                0x54FFFFC1,  # b.ne loop
                0xD65F03C0,  # ret
            ),
        )
        eng._leaf_trampolines_mapped = True
    ret0_va = tbase
    memcpy_va = tbase + 0x20
    memset_va = tbase + 0x60
    targets = {
        "pthread_mutex_lock": ret0_va,
        "pthread_mutex_unlock": ret0_va,
        "pthread_mutex_trylock": ret0_va,
        "pthread_rwlock_rdlock": ret0_va,
        "pthread_rwlock_wrlock": ret0_va,
        "pthread_rwlock_unlock": ret0_va,
        "memcpy": memcpy_va,
        "__memcpy_chk": memcpy_va,
        "memset": memset_va,
        "__memset_chk": memset_va,
    }
    patched_set = getattr(eng, "_leaf_trampolines_patched", None)
    if not isinstance(patched_set, set):
        patched_set = set()
        eng._leaf_trampolines_patched = patched_set
    patched = 0
    stub_orig = getattr(eng.cpu, "_stub_orig", None)
    for nm, tva in targets.items():
        if nm in patched_set:
            continue
        sa = ffi.stub_of(eng, nm)
        if not sa or abs(tva - sa) >= (1 << 27):
            continue
        eng.cpu.stub.pop(sa, None)
        if isinstance(stub_orig, dict):
            stub_orig.pop(sa, None)
        insn = 0x14000000 | (((tva - sa) >> 2) & 0x03FFFFFF)
        eng.mem.write(sa, struct.pack("<I", insn))
        if hasattr(eng.cpu, "invalidate_code"):
            eng.cpu.invalidate_code(sa, 4)
        patched_set.add(nm)
        patched += 1
    if patched_set:
        eng._leaf_trampolines_installed = True
    return patched
