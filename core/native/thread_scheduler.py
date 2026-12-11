# -*- coding: utf-8 -*-
"""core.native.thread_scheduler — Kooperativer ARM64-Thread-Scheduler (`pthread`/`clone`/`futex`).

Verwaltet isolierte Register-/Stack-/TLS-Kontexte (`Arm64ThreadContext`) auf einem
gemeinsamen `MemoryBackend` und ermoeglicht echtes kooperatives Thread-Switching zwischen
Haupt- und Worker-Threads bei `FUTEX_WAIT`, `pthread_cond_wait`, `pthread_join` und
`sched_yield` — deterministisch und ohne Host-OS-Thread-Races.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time as _t
from typing import Any, Callable, Dict, List, Optional

_M64 = (1 << 64) - 1
_SENT = 0xDEAD0000

_THREAD_STACK_BYTES = 0x10000  # 64 KiB je Worker-Thread
_THREAD_TLS_BYTES = 0x1000     # 4 KiB TLS-Seite je Worker-Thread


@dataclass
class Arm64ThreadContext:
    tid: int
    entry: int = 0
    arg: int = 0
    stack_base: int = 0
    stack_top: int = 0
    tls_base: int = 0
    state: str = "READY"       # READY | RUNNING | WAIT_FUTEX | WAIT_COND | WAIT_JOIN | EXITED
    wait_key: int = 0
    wait_deadline: float = 0.0
    started: bool = False
    ret_val: int = 0

    x: List[int] = field(default_factory=lambda: [0] * 31)
    sp: int = 0
    lr: int = _SENT
    pc: int = 0
    nzcv: tuple[int, int, int, int] = (0, 0, 0, 0)
    tpidr_el0: int = 0
    v: List[bytes] = field(default_factory=list)

    def save_from_cpu(self, cpu: Any, *, pc_override: Optional[int] = None) -> None:
        self.x = [int(v) & _M64 for v in cpu.x[:31]]
        self.sp = int(getattr(cpu, "sp", 0) or 0) & _M64
        self.lr = int(getattr(cpu, "lr", _SENT) or _SENT) & _M64
        self.pc = (int(pc_override) & _M64) if pc_override is not None else (int(getattr(cpu, "pc", 0) or 0) & _M64)
        self.nzcv = (
            int(getattr(cpu, "n", 0) or 0),
            int(getattr(cpu, "z", 0) or 0),
            int(getattr(cpu, "c", 0) or 0),
            int(getattr(cpu, "vf", 0) or 0),
        )
        self.tpidr_el0 = int(getattr(cpu, "tpidr_el0", 0) or 0) & _M64
        if hasattr(cpu, "v"):
            self.v = [bytes(vb) for vb in cpu.v]

    def restore_to_cpu(self, cpu: Any) -> None:
        n = min(len(self.x), len(cpu.x))
        cpu.x[:n] = [int(v) & _M64 for v in self.x[:n]]
        cpu.sp = int(self.sp) & _M64
        cpu.lr = int(self.lr) & _M64
        cpu.pc = int(self.pc) & _M64
        cpu.n, cpu.z, cpu.c, cpu.vf = self.nzcv
        if self.tpidr_el0:
            cpu.tpidr_el0 = int(self.tpidr_el0) & _M64
        if self.v and hasattr(cpu, "v"):
            for i, vb in enumerate(self.v):
                if i < len(cpu.v):
                    cpu.v[i][:] = vb
        if hasattr(cpu, "_v_dirty"):
            cpu._v_dirty = True


class CooperativeThreadScheduler:
    """Flacher kooperativer Round-Robin-Scheduler fuer ARM64-Threads."""

    def __init__(self, eng: Any, main_tid: int = 1234):
        self.eng = eng
        self.main_tid = int(main_tid)
        self.active_tid = self.main_tid
        self.next_tid = 2001
        self.in_loop = False
        self.threads: Dict[int, Arm64ThreadContext] = {
            self.main_tid: Arm64ThreadContext(tid=self.main_tid, state="RUNNING", started=True)
        }
        self._rr_queue: List[int] = []

    def current(self) -> Arm64ThreadContext:
        ctx = self.threads.get(self.active_tid)
        if ctx is None:
            ctx = Arm64ThreadContext(tid=self.main_tid, state="RUNNING", started=True)
            self.threads[self.main_tid] = ctx
            self.active_tid = self.main_tid
        return ctx

    def _alloc_thread_mem(self) -> tuple[int, int, int]:
        from core.native.libc_stubs import (
            TLS_CANARY_OFF,
            TLS_DEFAULT_CANARY,
            _libc_alloc,
        )
        cpu = self.eng.cpu
        stk_base = _libc_alloc(self.eng, _THREAD_STACK_BYTES, zero=True, align=16)
        stk_top = ((stk_base + _THREAD_STACK_BYTES - 0x200) & ~0xF) if stk_base else 0
        tls_base = _libc_alloc(self.eng, _THREAD_TLS_BYTES, zero=True, align=64)
        if tls_base and cpu is not None:
            try:
                cpu.m.wb(tls_base, tls_base.to_bytes(8, "little"))
                cpu.m.wb(tls_base + TLS_CANARY_OFF, TLS_DEFAULT_CANARY.to_bytes(8, "little"))
            except Exception:
                pass
        return stk_base, stk_top, tls_base

    def spawn(
        self,
        entry: int,
        arg: int = 0,
        *,
        stack_ptr: int = 0,
        tls_ptr: int = 0,
        tid: Optional[int] = None,
    ) -> Arm64ThreadContext:
        if tid is None:
            while self.next_tid in self.threads:
                self.next_tid += 1
            tid = self.next_tid
            self.next_tid += 1
        stk_base = 0
        stk_top = int(stack_ptr) & _M64
        tls_base = int(tls_ptr) & _M64
        if not stk_top or not tls_base:
            ab, atop, atls = self._alloc_thread_mem()
            if not stk_top:
                stk_base, stk_top = ab, atop
            if not tls_base:
                tls_base = atls
        ctx = Arm64ThreadContext(
            tid=int(tid),
            entry=int(entry) & _M64,
            arg=int(arg) & _M64,
            stack_base=stk_base,
            stack_top=stk_top,
            tls_base=tls_base,
            state="READY",
            started=False,
        )
        ctx.x[0] = ctx.arg
        ctx.sp = ctx.stack_top
        ctx.lr = _SENT
        ctx.x[30] = _SENT
        ctx.pc = ctx.entry
        ctx.tpidr_el0 = ctx.tls_base
        self.threads[ctx.tid] = ctx
        if ctx.tid not in self._rr_queue:
            self._rr_queue.append(ctx.tid)
        return ctx

    def wake(self, states: tuple[str, ...], wait_key: int, max_wake: int = 1) -> int:
        woken = 0
        key = int(wait_key) & _M64
        for ctx in self.threads.values():
            if ctx.state in states and (int(ctx.wait_key) & _M64) == key:
                ctx.state = "READY"
                ctx.wait_key = 0
                if ctx.tid != self.main_tid and ctx.tid not in self._rr_queue:
                    self._rr_queue.append(ctx.tid)
                woken += 1
                if woken >= max_wake:
                    break
        return woken

    def has_runnable_worker(self) -> bool:
        return any(
            tid != self.main_tid and self.threads.get(tid) is not None and self.threads[tid].state == "READY"
            for tid in self._rr_queue
        ) or any(
            tid != self.main_tid and ctx.state == "READY"
            for tid, ctx in self.threads.items()
        )

    def _pop_next_ready(self, exclude_tid: Optional[int] = None) -> Optional[Arm64ThreadContext]:
        for _ in range(len(self._rr_queue)):
            tid = self._rr_queue.pop(0)
            if tid == exclude_tid:
                self._rr_queue.append(tid)
                continue
            ctx = self.threads.get(tid)
            if ctx is not None and ctx.state == "READY":
                return ctx
        for tid, ctx in list(self.threads.items()):
            if tid != self.main_tid and tid != exclude_tid and ctx.state == "READY":
                return ctx
        return None

    def schedule_until(
        self,
        cpu: Any,
        wait_state: str,
        wait_key: int = 0,
        *,
        is_ready_fn: Optional[Callable[[], bool]] = None,
        quantum_insns: int = 100_000,
        max_switches: int = 256,
        svc_pc_fixup: bool = False,
    ) -> bool:
        """Speichert aktuellen Thread und schaltet auf bereite Threads um, bis entblockt."""
        cur = self.current()
        # Wenn wir bereits in der Scheduler-Schleife auf einem Worker laufen: nur yielden!
        if self.in_loop and cur.tid != self.main_tid:
            cur.state = wait_state
            cur.wait_key = int(wait_key) & _M64
            if wait_state == "READY" and cur.tid not in self._rr_queue:
                self._rr_queue.append(cur.tid)
            cpu.stopped = True
            cpu.stop_reason = "thread_yield"
            return True

        cur.state = wait_state
        cur.wait_key = int(wait_key) & _M64
        pc_ov = None
        if svc_pc_fixup and getattr(self.eng, "backend", None) == "unicorn":
            pc_ov = (int(getattr(cpu, "pc", 0) or 0) + 4) & _M64
        cur.save_from_cpu(cpu, pc_override=pc_ov)
        saved_stopped = bool(getattr(cpu, "stopped", False))
        saved_reason = getattr(cpu, "stop_reason", None)

        prev_loop = self.in_loop
        self.in_loop = True
        switches = 0
        try:
            while switches < max_switches:
                if cur.state == "READY":
                    break
                if is_ready_fn is not None and is_ready_fn():
                    cur.state = "READY"
                    break
                nxt = self._pop_next_ready(exclude_tid=cur.tid)
                if nxt is None:
                    if cur.state == "READY" or wait_state == "READY":
                        cur.state = "READY"
                    break
                switches += 1
                self.active_tid = nxt.tid
                nxt.state = "RUNNING"
                nxt.restore_to_cpu(cpu)
                cpu.stopped = False
                cpu.stop_reason = None
                try:
                    if not nxt.started:
                        nxt.started = True
                        if nxt.entry:
                            if hasattr(cpu, "run_from"):
                                cpu.run_from(maxins=quantum_insns, max_wall_s=0.35)
                            else:
                                cpu.run(nxt.entry, (nxt.arg,), maxins=quantum_insns, max_wall_s=0.35)
                    else:
                        if hasattr(cpu, "run_from"):
                            cpu.run_from(maxins=quantum_insns, max_wall_s=0.35)
                        else:
                            cpu.run(nxt.pc, (), maxins=quantum_insns, max_wall_s=0.35)
                except Exception as exc:
                    if "maxins@" in str(exc) or "timeout@" in str(exc):
                        nxt.save_from_cpu(cpu)
                        nxt.state = "READY"
                        self._rr_queue.append(nxt.tid)
                        continue
                    nxt.state = "EXITED"
                    self.wake(("WAIT_JOIN",), nxt.tid, max_wake=64)
                    continue

                reason = str(getattr(cpu, "stop_reason", None) or "")
                pc_now = int(getattr(cpu, "pc", _SENT) or _SENT) & _M64
                if getattr(cpu, "stopped", False) and reason == "thread_yield":
                    # Auf Unicorn bei yield aus SVC steht cpu.pc evtl. noch auf `svc #0` -> +4
                    ov = None
                    if getattr(self.eng, "backend", None) == "unicorn":
                        try:
                            if (int(cpu.m.r32(pc_now)) & 0xFFE0001F) == 0xD4000001:
                                ov = (pc_now + 4) & _M64
                        except Exception:
                            pass
                    nxt.save_from_cpu(cpu, pc_override=ov)
                    if nxt.state == "RUNNING":
                        nxt.state = "READY"
                    if nxt.state == "READY" and nxt.tid not in self._rr_queue:
                        self._rr_queue.append(nxt.tid)
                elif pc_now == _SENT or not getattr(cpu, "stopped", False):
                    nxt.ret_val = int(cpu.x[0]) & _M64
                    nxt.state = "EXITED"
                    self.wake(("WAIT_JOIN",), nxt.tid, max_wake=64)
                else:
                    nxt.save_from_cpu(cpu)
                    nxt.state = "EXITED"
                    self.wake(("WAIT_JOIN",), nxt.tid, max_wake=64)

                # Sonderfall: wait_state == "READY" (z.B. sched_yield auf Hauptthread) -> eine Runde reicht
                if wait_state == "READY" and not self.has_runnable_worker():
                    cur.state = "READY"
                    break
        finally:
            self.in_loop = prev_loop
            self.active_tid = cur.tid
            cur.restore_to_cpu(cpu)
            cpu.stopped = saved_stopped
            cpu.stop_reason = saved_reason
        woken = cur.state == "READY"
        cur.state = "RUNNING"
        return woken


def get_thread_scheduler(eng: Any) -> CooperativeThreadScheduler:
    """Liefert oder erzeugt den kooperativen Thread-Scheduler auf `eng`."""
    sched = getattr(eng, "_thread_sched", None)
    if isinstance(sched, CooperativeThreadScheduler):
        return sched
    pid = 1234
    os_st = getattr(eng, "_os", None)
    if os_st is not None and hasattr(os_st, "state"):
        pid = int(os_st.state.config.get("pid", 1234) or 1234)
    sched = CooperativeThreadScheduler(eng, main_tid=pid)
    eng._thread_sched = sched
    return sched
