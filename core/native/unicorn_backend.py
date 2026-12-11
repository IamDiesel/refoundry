# -*- coding: utf-8 -*-
"""core.native.unicorn_backend — Unicorn-ARM64-Backend hinter den Verträgen von arm64mini/iface.

Bietet `UnicornMemory` (kompatibel zu `arm64mini.Mem` + `iface.MemoryBackend`) und
`UnicornCPU` (kompatibel zu `arm64mini.CPU`: `x[0..30]`, `sp`, `lr`, `pc`, `n/z/c/vf`,
`v[0..31]`, `vget`/`vset`, `tpidr_el0`, `stub`, `probes`, `insn_count`, `run`, `run_from`,
`step_block`, `step_insn`).

Design fuer maximalen Durchsatz (Schritt 5a/5b):
  - `CPACR_EL1.FPEN = 3 << 20` beim Init gesetzt (NEON/FP aktiv).
  - `TPIDR_EL0` bitgleich synchronisiert.
  - `cpu.stub` laeuft ueber eine dedizierte `BRK #1`-Trampolin-Mechanik und `UC_HOOK_INTR`
    -> `0` `UC_HOOK_CODE`/`UC_HOOK_BLOCK`-Hooks im 0-Hook-Zeitmesslauf (`count_insns=False`).
  - Einadress-Breakpoints / `probes` nutzen gezielte Einzeladress-Hooks `[pc, pc]`.
"""
from __future__ import annotations

import gc
import struct
import time as _t
from typing import Callable, Dict, Optional

import unicorn
from unicorn import arm64_const as _C

from . import iface

PAGE = 0x1000
M64 = (1 << 64) - 1
_SENT = 0xDEAD0000
_BRK1_INSN = 0xD4200020  # brk #1 (little-endian: 20 00 20 D4)
_DEFAULT_STACK_TOP = 0x7F_FFF0_0000

_GP_REGS = (
    _C.UC_ARM64_REG_X0, _C.UC_ARM64_REG_X1, _C.UC_ARM64_REG_X2, _C.UC_ARM64_REG_X3,
    _C.UC_ARM64_REG_X4, _C.UC_ARM64_REG_X5, _C.UC_ARM64_REG_X6, _C.UC_ARM64_REG_X7,
    _C.UC_ARM64_REG_X8, _C.UC_ARM64_REG_X9, _C.UC_ARM64_REG_X10, _C.UC_ARM64_REG_X11,
    _C.UC_ARM64_REG_X12, _C.UC_ARM64_REG_X13, _C.UC_ARM64_REG_X14, _C.UC_ARM64_REG_X15,
    _C.UC_ARM64_REG_X16, _C.UC_ARM64_REG_X17, _C.UC_ARM64_REG_X18, _C.UC_ARM64_REG_X19,
    _C.UC_ARM64_REG_X20, _C.UC_ARM64_REG_X21, _C.UC_ARM64_REG_X22, _C.UC_ARM64_REG_X23,
    _C.UC_ARM64_REG_X24, _C.UC_ARM64_REG_X25, _C.UC_ARM64_REG_X26, _C.UC_ARM64_REG_X27,
    _C.UC_ARM64_REG_X28, _C.UC_ARM64_REG_FP,
)
_Q_REGS = tuple(getattr(_C, f"UC_ARM64_REG_Q{i}") for i in range(32))
_ALL_SYNC_REGS = list(_GP_REGS) + [
    _C.UC_ARM64_REG_LR,
    _C.UC_ARM64_REG_SP,
    _C.UC_ARM64_REG_PC,
    _C.UC_ARM64_REG_NZCV,
    _C.UC_ARM64_REG_TPIDR_EL0,
]


class _WatchedDict(dict):
    """Dict, das bei Mutation ein Schmutzig-Flag/Callback triggert."""

    def __init__(self, initial=(), on_change: Optional[Callable[[], None]] = None):
        super().__init__(initial or {})
        self._on_change = on_change

    def _notify(self) -> None:
        cb = getattr(self, "_on_change", None)
        if cb is not None:
            cb()

    def __setitem__(self, k, v):
        super().__setitem__(k, v)
        self._notify()

    def __delitem__(self, k):
        super().__delitem__(k)
        self._notify()

    def pop(self, *args):
        existed = args and args[0] in self
        res = super().pop(*args)
        if existed:
            self._notify()
        return res

    def popitem(self):
        res = super().popitem()
        self._notify()
        return res

    def clear(self):
        if len(self):
            super().clear()
            self._notify()

    def update(self, *args, **kwargs):
        super().update(*args, **kwargs)
        self._notify()

    def setdefault(self, k, default=None):
        absent = k not in self
        res = super().setdefault(k, default)
        if absent:
            self._notify()
        return res


class UnicornMemory(iface.MemoryBackend):
    """Seitenbasierter Speicher-Adapter ueber Unicorn `uc.mem_*`, API-kompatibel zu `arm64mini.Mem`."""

    PAGE = PAGE

    def __init__(self, uc: Optional[unicorn.Uc] = None):
        self.uc = uc if uc is not None else unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
        self._mapped: Dict[int, int] = {}   # page_base -> perms
        self._vma_ranges: list[tuple[int, int, int]] = []  # (start, end, perms) fuer grosse mmap-Bereiche
        self._dirty_pages: set[int] = set()
        self._code_pages: set[int] = set()
        self._cpus: list = []

    def _ensure_page(self, page_base: int, perms: int = iface.PERM_RWX) -> None:
        if page_base not in self._mapped:
            self.uc.mem_map(page_base, PAGE, unicorn.UC_PROT_ALL)
            self._mapped[page_base] = perms

    def _map_span(self, start: int, end: int, perms: int) -> None:
        """Mappt zusammenhaengende ungemappte Seiten als moeglichst wenige UC-Bloecke."""
        cur = start
        run_start = None
        while cur < end:
            is_mapped = cur in self._mapped
            if not is_mapped:
                if run_start is None:
                    run_start = cur
            else:
                if run_start is not None:
                    self.uc.mem_map(run_start, cur - run_start, unicorn.UC_PROT_ALL)
                    run_start = None
            self._mapped[cur] = perms
            cur += PAGE
        if run_start is not None:
            self.uc.mem_map(run_start, end - run_start, unicorn.UC_PROT_ALL)

    def map(self, addr: int, size: int, perms: int = iface.PERM_RW) -> None:
        if size <= 0:
            return
        a = int(addr) & M64
        base = a & ~(PAGE - 1)
        end = (a + int(size) + PAGE - 1) & ~(PAGE - 1)
        span = end - base
        if span > 2 * 1024 * 1024:
            # Grosse Reservierungen (z. B. Hermes 4-GiB-Pointer-Cage) O(1) merken, Demand-Paging ueber _on_unmapped
            self._vma_ranges.append((base, end, perms))
            return
        self._map_span(base, end, perms)

    def protect(self, addr: int, size: int, perms: int) -> None:
        a = int(addr) & M64
        base = a & ~(PAGE - 1)
        end = (a + max(int(size), 1) + PAGE - 1) & ~(PAGE - 1)
        if end - base > 2 * 1024 * 1024:
            self._vma_ranges.append((base, end, perms))
            return
        self.map(addr, size, perms)

    def perms(self, addr: int) -> int:
        p = int(addr) & ~(PAGE - 1)
        if p in self._mapped:
            return self._mapped[p]
        for s, e, pm in reversed(self._vma_ranges):
            if s <= p < e:
                return pm
        return iface.PERM_RWX

    def read(self, addr: int, size: int) -> bytes:
        return self.rb(addr, size)

    def write(self, addr: int, data: bytes) -> None:
        self.wb(addr, data)

    def wb(self, a: int, data) -> None:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            data = bytes(data)
        else:
            data = bytes(data)
        n = len(data)
        if n == 0:
            return
        addr = int(a) & M64
        p = addr & ~(PAGE - 1)
        end = (addr + n + PAGE - 1) & ~(PAGE - 1)
        cur = p
        run_start = None
        while cur < end:
            if cur not in self._mapped:
                if run_start is None:
                    run_start = cur
                self._mapped[cur] = self.perms(cur)
            else:
                if run_start is not None:
                    self.uc.mem_map(run_start, cur - run_start, unicorn.UC_PROT_ALL)
                    run_start = None
            self._dirty_pages.add(cur)
            cur += PAGE
        if run_start is not None:
            self.uc.mem_map(run_start, end - run_start, unicorn.UC_PROT_ALL)
        self.uc.mem_write(addr, data)
        # Falls Code-Seite modifiziert wurde, Cache/Stub-Sync an CUs melden
        if self._code_pages and self._cpus:
            p0 = addr >> 12
            p1 = (addr + max(n, 1) - 1) >> 12
            if any(pg in self._code_pages for pg in range(p0, p1 + 1)):
                for c in self._cpus:
                    if hasattr(c, "invalidate_code"):
                        c.invalidate_code(addr, n)

    def rb(self, a: int, n: int) -> bytes:
        if n <= 0:
            return b""
        addr = int(a) & M64
        p = addr & ~(PAGE - 1)
        o = addr - p
        if o + n <= PAGE:
            if p not in self._mapped:
                return b"\x00" * n
            return bytes(self.uc.mem_read(addr, n))
        out = bytearray(n)
        i = 0
        while i < n:
            chunk = min(PAGE - o, n - i)
            if p in self._mapped:
                out[i : i + chunk] = self.uc.mem_read(p + o, chunk)
            i += chunk
            p += PAGE
            o = 0
        return bytes(out)

    def r(self, a: int, sz: int) -> int:
        if sz <= 0:
            return 0
        return int.from_bytes(self.rb(a, sz), "little")

    def w(self, a: int, v: int, sz: int) -> None:
        if sz <= 0:
            return
        self.wb(a, (int(v) & ((1 << (8 * sz)) - 1)).to_bytes(sz, "little"))

    def r8(self, a: int) -> int:
        return self.r(a, 1)

    def w8(self, a: int, v: int) -> None:
        self.wb(a, bytes((int(v) & 0xFF,)))

    def r32(self, a: int) -> int:
        return self.r(a, 4)

    def w32(self, a: int, v: int) -> None:
        self.w(a, v, 4)

    def r64(self, a: int) -> int:
        return self.r(a, 8)

    def w64(self, a: int, v: int) -> None:
        self.w(a, v, 8)


class UnicornCPU:
    """AArch64-CPU auf Unicorn-Basis mit identischer Oberflaeche zu `arm64mini.CPU`."""

    def __init__(self, mem: Optional[UnicornMemory] = None, stub=None, *, count_insns: bool = True):
        if mem is None:
            mem = UnicornMemory()
        self.m = mem
        self.uc = mem.uc
        if self not in mem._cpus:
            mem._cpus.append(self)

        # CPACR_EL1.FPEN = 3 << 20 direkt schreiben (reg_read auf Systemreg loest unter Windows SEH aus)
        self.uc.reg_write(_C.UC_ARM64_REG_CPACR_EL1, 3 << 20)

        self.x = [0] * 31
        self.sp = 0
        self.lr = 0
        self.pc = 0
        self.n = self.z = self.c = self.vf = 0
        self._v = [bytearray(16) for _ in range(32)]
        self._v_dirty = True
        self._v_synced = True
        self._in_run_loop = False
        self.tpidr_el0 = 0
        self.insn_count = 0
        self.stopped = False
        self.stop_reason = None

        self._stubs_dirty = True
        self._probes_dirty = True
        self._stub_orig: Dict[int, bytes] = {}
        self._probe_hook_ids: list[int] = []
        self._block_hook_id: Optional[int] = None
        self._count_insns = bool(count_insns)

        self.stub = _WatchedDict(stub or {}, on_change=self._mark_stubs_dirty)
        self.probes = _WatchedDict({}, on_change=self._mark_probes_dirty)
        self._svc_hook = None
        self.bb = {}
        self.cache = {}
        self.tcache = {}

        # Laufzustand waehrend emu_start
        self._pending_exc: Optional[BaseException] = None
        self._intr_event: Optional[tuple] = None
        self._probes_changed_in_cb = False
        self._skip_probe_once: Optional[int] = None

        # Sentinel-Seite fuer sauber terminierende Returns mappen
        self.m._ensure_page(_SENT, iface.PERM_RX)
        self.m.wb(_SENT, _BRK1_INSN.to_bytes(4, "little"))

        # Pflicht-Hooks (0 Code-Hooks wenn probes leer!):
        self._intr_hook_id = self.uc.hook_add(unicorn.UC_HOOK_INTR, self._on_intr)
        self._unmapped_hook_id = self.uc.hook_add(
            unicorn.UC_HOOK_MEM_READ_UNMAPPED | unicorn.UC_HOOK_MEM_WRITE_UNMAPPED | unicorn.UC_HOOK_MEM_FETCH_UNMAPPED,
            self._on_unmapped,
        )
        if self._count_insns:
            self._block_hook_id = self.uc.hook_add(unicorn.UC_HOOK_BLOCK, self._on_block)

    # ---- Hook-/Konfigurationshelfer ---------------------------------------
    def _mark_stubs_dirty(self) -> None:
        self._stubs_dirty = True

    def _mark_probes_dirty(self) -> None:
        self._probes_dirty = True
        self._probes_changed_in_cb = True

    def set_count_insns(self, enabled: bool) -> None:
        want = bool(enabled)
        if want == self._count_insns:
            return
        self._count_insns = want
        if want and self._block_hook_id is None:
            self._block_hook_id = self.uc.hook_add(unicorn.UC_HOOK_BLOCK, self._on_block)
        elif not want and self._block_hook_id is not None:
            self.uc.hook_del(self._block_hook_id)
            self._block_hook_id = None

    def _on_mem_write(self, uc, access, address, size, value, user_data) -> None:
        a = int(address) & M64
        p0 = a & ~(PAGE - 1)
        p1 = (a + max(int(size), 1) - 1) & ~(PAGE - 1)
        dp = self.m._dirty_pages
        if p0 == p1:
            dp.add(p0)
        else:
            for p in range(p0, p1 + 1, PAGE):
                dp.add(p)

    def enable_write_tracking(self, enabled: bool = True) -> None:
        """Opt-in Speicher-Schreibverfolgung (fuer Backend-Differenztests)."""
        want = bool(enabled)
        hid = getattr(self, "_write_hook_id", None)
        if want and hid is None:
            self._write_hook_id = self.uc.hook_add(unicorn.UC_HOOK_MEM_WRITE, self._on_mem_write)
        elif not want and hid is not None:
            try:
                self.uc.hook_del(hid)
            except Exception:
                pass
            self._write_hook_id = None

    def invalidate_code(self, start=0, size=None) -> None:
        if hasattr(self.uc, "ctl_remove_cache"):
            try:
                if size is None:
                    self.uc.ctl_remove_cache(0, 1 << 48)
                else:
                    s_raw = int(start) & M64
                    e_raw = (s_raw + max(int(size), 4)) & M64
                    # Unicorn ctl_remove_cache erfordert 4-KiB-ausgerichtete Grenzen.
                    s = s_raw & ~0xFFF
                    e = (e_raw + 0xFFF) & ~0xFFF
                    if e > s:
                        self.uc.ctl_remove_cache(s, e)
            except Exception:
                pass

    # ---- SIMD/FP- und Registerhelfer --------------------------------------
    @property
    def v(self):
        if self._in_run_loop:
            self._ensure_neon_pulled()
            self._v_dirty = True
        return self._v

    @v.setter
    def v(self, value) -> None:
        self._v = [bytearray(b) for b in value]
        self._v_dirty = True

    def _ensure_neon_pulled(self) -> None:
        if not self._v_synced:
            qvals = self.uc.reg_read_batch(_Q_REGS)
            mask128 = (1 << 128) - 1
            for idx, qv in enumerate(qvals):
                self._v[idx][:] = (int(qv) & mask128).to_bytes(16, "little")
            self._v_synced = True

    def _push_neon(self) -> None:
        q_pairs = [
            (reg_id, int.from_bytes(bytes(self._v[idx][:16]), "little"))
            for idx, reg_id in enumerate(_Q_REGS)
        ]
        self.uc.reg_write_batch(q_pairs)
        self._v_dirty = False

    def vget(self, idx: int, nb: int) -> bytes:
        self._ensure_neon_pulled()
        return bytes(self._v[int(idx)][: int(nb)])

    def vset(self, idx: int, data) -> None:
        self._ensure_neon_pulled()
        buf = bytearray(16)
        b = bytes(data)
        buf[: len(b)] = b[:16]
        self._v[int(idx)] = buf
        self._v_dirty = True

    def rd(self, nm: str) -> int:
        s = nm.strip().lower()
        if s in ("xzr", "wzr"):
            return 0
        if s in ("sp", "wsp", "xsp"):
            return int(self.sp) & (0xFFFFFFFF if s == "wsp" else M64)
        n = int(s[1:])
        v = self.lr if n == 30 else self.x[n]
        return int(v) & (0xFFFFFFFF if s[0] == "w" else M64)

    def wr(self, nm: str, val: int) -> None:
        s = nm.strip().lower()
        if s in ("xzr", "wzr"):
            return
        if s in ("sp", "xsp"):
            self.sp = int(val) & M64
            return
        if s == "wsp":
            self.sp = int(val) & 0xFFFFFFFF
            return
        n = int(s[1:])
        v = int(val) & (0xFFFFFFFF if s[0] == "w" else M64)
        if n == 30:
            self.lr = v
            self.x[30] = v
        else:
            self.x[n] = v

    # ---- Register-Synchronisation Python <-> Unicorn ----------------------
    def _push_regs(self) -> None:
        nzcv = ((self.n & 1) << 31) | ((self.z & 1) << 30) | ((self.c & 1) << 29) | ((self.vf & 1) << 28)
        lr_val = int(self.lr) & M64
        self.x[30] = lr_val
        gp = [(int(v) & M64) for v in self.x[:30]]
        vals = gp + [
            lr_val,
            int(self.sp) & M64,
            int(self.pc) & M64,
            nzcv,
            int(self.tpidr_el0) & M64,
        ]
        self.uc.reg_write_batch(list(zip(_ALL_SYNC_REGS, vals)))
        if self._v_dirty or not self._in_run_loop:
            self._push_neon()

    def _pull_regs(self) -> None:
        vals = self.uc.reg_read_batch(_ALL_SYNC_REGS)
        for i in range(30):
            self.x[i] = int(vals[i]) & M64
        lr_val = int(vals[30]) & M64
        self.x[30] = lr_val
        self.lr = lr_val
        self.sp = int(vals[31]) & M64
        self.pc = int(vals[32]) & M64
        nzcv = int(vals[33]) & 0xFFFFFFFF
        self.n = (nzcv >> 31) & 1
        self.z = (nzcv >> 30) & 1
        self.c = (nzcv >> 29) & 1
        self.vf = (nzcv >> 28) & 1
        self.tpidr_el0 = int(vals[34]) & M64
        self._v_synced = False
        if not self._in_run_loop:
            self._ensure_neon_pulled()

    # ---- Stub- und Probe-Synchronisation ----------------------------------
    def _sync_stubs(self) -> None:
        if not self._stubs_dirty:
            return
        self._stubs_dirty = False
        stub = self.stub
        # Geloeschte Stubs ggf. restaurieren
        for addr in list(self._stub_orig.keys()):
            if addr not in stub:
                orig = self._stub_orig.pop(addr)
                self.m.wb(addr, orig)
                self.invalidate_code(addr, 4)
        # Neue Stubs mit `brk #1` belegen
        brk_bytes = _BRK1_INSN.to_bytes(4, "little")
        for addr in stub.keys():
            a = int(addr) & M64
            if a in self._stub_orig:
                continue
            pg = a & ~(PAGE - 1)
            was_mapped = pg in self.m._mapped
            if was_mapped:
                orig = self.m.rb(a, 4)
            else:
                orig = b"\x00\x00\x00\x00"
            if orig != brk_bytes:
                self._stub_orig[a] = orig
                self.m.wb(a, brk_bytes)
                self.invalidate_code(a, 4)
            else:
                self._stub_orig[a] = orig

    def _sync_probe_hooks(self) -> None:
        if not self._probes_dirty:
            return
        self._probes_dirty = False
        prev_addrs = set(getattr(self, "_prev_probe_addrs", ()))
        for hid in self._probe_hook_ids:
            try:
                self.uc.hook_del(hid)
            except Exception:
                pass
        self._probe_hook_ids.clear()
        cur_addrs = {int(addr) & M64 for addr in list(self.probes.keys())}
        for a in sorted(cur_addrs):
            hid = self.uc.hook_add(unicorn.UC_HOOK_CODE, self._on_probe_code, begin=a, end=a)
            self._probe_hook_ids.append(hid)
        changed = cur_addrs ^ prev_addrs
        for a in sorted(changed):
            cur_pg = a & ~0xFFF
            self.invalidate_code(cur_pg, 0x1000)
            prev_pg = cur_pg - 0x1000
            if prev_pg >= 0 and prev_pg in self.m._mapped:
                self.invalidate_code(prev_pg, 0x1000)
        self._prev_probe_addrs = cur_addrs

    # ---- Unicorn-Callbacks ------------------------------------------------
    def _on_block(self, uc, address, size, user_data) -> None:
        sz = int(size)
        if sz > 0:
            a = int(address) & M64
            self._last_tb_start = a
            self._last_tb_end = a + sz
            self.insn_count += sz >> 2

    def _on_intr(self, uc, intno, user_data) -> None:
        pc = int(uc.reg_read(_C.UC_ARM64_REG_PC)) & M64
        self._intr_event = (int(intno), pc)
        uc.emu_stop()

    def _on_probe_code(self, uc, address, size, user_data) -> None:
        addr = int(address) & M64
        if self._skip_probe_once == addr:
            return
        fn = self.probes.get(addr)
        if fn is None:
            return
        self._pull_regs()
        self.pc = addr
        self._probes_changed_in_cb = False
        try:
            fn(self)
        except BaseException as exc:
            self._pending_exc = exc
            uc.emu_stop()
            return
        if self.stopped or self._probes_changed_in_cb:
            uc.emu_stop()

    def _on_unmapped(self, uc, access, address, size, value, user_data) -> bool:
        a = int(address) & M64
        if a < PAGE:
            return False
        if len(self.m._mapped) >= 131072:  # 512 MiB Sicherheitsgrenze
            return False
        base = a & ~(PAGE - 1)
        end = (a + max(int(size), 1) + PAGE - 1) & ~(PAGE - 1)
        is_write = (access == unicorn.UC_MEM_WRITE_UNMAPPED)
        for p in range(base, end, PAGE):
            pm = self.m.perms(p)
            self.m._ensure_page(p, pm)
            if is_write:
                self.m._dirty_pages.add(p)
        return True

    # ---- Ausfuehrungsschleife --------------------------------------------
    def _run_loop(self, sent: int, maxins: int, max_wall_s: Optional[float]) -> int:
        deadline = (_t.monotonic() + float(max_wall_s)) if (max_wall_s is not None and float(max_wall_s) > 0) else 0.0
        uc = self.uc
        use_insn_budget = (maxins is not None and int(maxins) > 0 and int(maxins) < 2_000_000_000)
        rem_ins = int(maxins) if use_insn_budget else 0
        start_insns = int(self.insn_count)
        step_insns_fallback = 0
        direct_stubs = 0
        intr_exits = 0

        def _charge_and_check(est_insns: int, cur_pc: int) -> None:
            nonlocal rem_ins
            if cur_pc == sent:
                return
            if deadline and _t.monotonic() >= deadline:
                raise Exception(f"timeout@0x{cur_pc:x}")
            if use_insn_budget:
                if int(maxins) >= 1_000_000 and intr_exits >= 15_000:
                    raise Exception(f"maxins@0x{cur_pc:x}")
                if self._count_insns:
                    spent = (int(self.insn_count) - start_insns) + direct_stubs
                    if spent >= int(maxins):
                        raise Exception(f"maxins@0x{cur_pc:x}")
                    rem_ins = max(1, int(maxins) - spent)
                else:
                    rem_ins -= max(1, int(est_insns))
                    if rem_ins <= 0:
                        raise Exception(f"maxins@0x{cur_pc:x}")

        gcwas = gc.isenabled()
        if gcwas:
            gc.disable()
        prev_in_loop = bool(self._in_run_loop)
        self._v_dirty = True
        self._in_run_loop = True
        try:
            while True:
                pc = int(self.pc) & M64
                if pc == sent or self.stopped:
                    return int(self.x[0]) & M64

                # Pruefe direkte Stub-Treffer (z. B. nach direktem Branch/Entry)
                fn = self.stub.get(pc)
                if fn is not None:
                    nxt = fn(self)
                    self.pc = (int(nxt) & M64) if isinstance(nxt, int) else (int(self.lr) & M64)
                    if self.stopped:
                        return int(self.x[0]) & M64
                    direct_stubs += 1
                    intr_exits += 1
                    _charge_and_check(4, int(self.pc) & M64)
                    continue

                if deadline and _t.monotonic() > deadline:
                    raise Exception(f"timeout@0x{pc:x}")

                self._sync_stubs()
                self._sync_probe_hooks()
                self._pending_exc = None
                self._intr_event = None
                self._probes_changed_in_cb = False

                # Auf Windows startet Unicorn bei `timeout != 0` je Slice einen Timer-Thread
                # (~15,6 ms Overhead pro BRK/SVC-Exit!). Stattdessen ueber bounded `count`-Slices
                # (`timeout=0`) gegen `deadline` pruefen -> <10 us je Slice auch bei FFI-Calls.
                _SLICE_INSNS = 500_000
                if self._skip_probe_once == pc:
                    cnt_arg = 1
                elif use_insn_budget:
                    cnt_arg = min(rem_ins, _SLICE_INSNS) if deadline else rem_ins
                elif deadline:
                    cnt_arg = _SLICE_INSNS
                else:
                    cnt_arg = 0

                self._last_tb_start = 0
                self._last_tb_end = 0
                if self._skip_probe_once == pc:
                    before_ic = int(self.insn_count)
                    self._push_regs()
                    uc.emu_start(pc, sent, timeout=0, count=1)
                    self._skip_probe_once = None
                    self._pull_regs()
                    step_insns_fallback += 1
                    if self._pending_exc is None and self._intr_event is None:
                        self.insn_count = before_ic + 1
                else:
                    self._push_regs()
                    uc.emu_start(pc, sent, timeout=0, count=cnt_arg)
                    self._pull_regs()
                    if self._count_insns and self._intr_event is None:
                        npc = int(self.pc) & M64
                        tbs = int(getattr(self, "_last_tb_start", 0))
                        tbe = int(getattr(self, "_last_tb_end", 0))
                        if npc != sent and tbe > tbs and tbs <= npc < tbe:
                            self.insn_count -= (tbe - npc) >> 2

                if self._pending_exc is not None:
                    exc = self._pending_exc
                    self._pending_exc = None
                    raise exc

                if self._probes_changed_in_cb:
                    self._probes_changed_in_cb = False
                    self._skip_probe_once = int(self.pc) & M64
                    _charge_and_check(1, int(self.pc) & M64)
                    continue

                if self.stopped:
                    return int(self.x[0]) & M64

                ev = self._intr_event
                self._intr_event = None
                if ev is not None:
                    intno, intr_pc = ev
                    if intno == 2:  # SVC -> QEMU setzt PC auf insn_pc + 4
                        insn_pc = (intr_pc - 4) & M64
                        self.pc = insn_pc
                        hk = getattr(self, "_svc_hook", None)
                        if hk is not None:
                            try:
                                hk(self)
                            except Exception:
                                pass
                        if self.stopped:
                            return int(self.x[0]) & M64
                        self.pc = intr_pc
                        intr_exits += 1
                        _charge_and_check(16, intr_pc)
                        continue
                    if intno == 7:  # BRK -> PC zeigt auf die BRK-Instruktion
                        if intr_pc == sent:
                            self.pc = sent
                            return int(self.x[0]) & M64
                        sfn = self.stub.get(intr_pc)
                        if sfn is not None:
                            self.pc = intr_pc
                            nxt = sfn(self)
                            self.pc = (int(nxt) & M64) if isinstance(nxt, int) else (int(self.lr) & M64)
                            if self.stopped:
                                return int(self.x[0]) & M64
                            intr_exits += 1
                            _charge_and_check(16, int(self.pc) & M64)
                            continue
                        # Echtes BRK #imm in App-Code -> wie arm64mini weitersteppen
                        self.pc = (intr_pc + 4) & M64
                        intr_exits += 1
                        _charge_and_check(16, int(self.pc) & M64)
                        continue
                    raise RuntimeError(f"unhandled AArch64 interrupt intno={intno} @0x{intr_pc:x}")

                new_pc = int(self.pc) & M64
                if new_pc == sent:
                    return int(self.x[0]) & M64

                _charge_and_check(cnt_arg if cnt_arg > 0 else step_insns_fallback, new_pc)
        finally:
            self._in_run_loop = prev_in_loop
            self._v_synced = False
            try:
                self._ensure_neon_pulled()
            except Exception:
                pass
            if prev_in_loop:
                self._v_dirty = True
            if gcwas:
                gc.enable()

    def run(self, entry: int, args=(), maxins: int = 2_000_000_000, max_wall_s: Optional[float] = None) -> int:
        for i, a in enumerate(args):
            if i < 31:
                self.x[i] = int(a) & M64
        if (int(self.sp) & M64) == 0:
            self.sp = _DEFAULT_STACK_TOP
        # Stack-Bereich defensiv mappen
        sp_page = int(self.sp) & ~(PAGE - 1)
        for p in range(max(PAGE, sp_page - 0x40000), sp_page + 0x4000, PAGE):
            self.m._ensure_page(p, iface.PERM_RW)
        self.lr = _SENT
        self.x[30] = _SENT
        self.pc = int(entry) & M64
        self.stopped = False
        self.stop_reason = None
        return self._run_loop(_SENT, maxins, max_wall_s)

    def run_from(self, maxins: int = 2_000_000_000, max_wall_s: Optional[float] = None) -> int:
        self.stopped = False
        self.stop_reason = None
        return self._run_loop(_SENT, maxins, max_wall_s)

    def step_insn(self) -> int:
        """Fuehrt genau EINE Instruktion (oder einen Stub) am aktuellen PC aus (Probes ignoriert)."""
        pc = int(self.pc) & M64
        if pc == _SENT:
            return _SENT
        self._sync_stubs()
        fn = self.stub.get(pc)
        if fn is not None:
            nxt = fn(self)
            self.pc = (int(nxt) & M64) if isinstance(nxt, int) else (int(self.lr) & M64)
            return self.pc
        self._sync_probe_hooks()
        before_ic = int(self.insn_count)
        old_skip = self._skip_probe_once
        self._skip_probe_once = pc
        self._intr_event = None
        self._pending_exc = None
        self._push_regs()
        try:
            self.uc.emu_start(pc, _SENT, count=1)
        finally:
            self._skip_probe_once = old_skip
        self._pull_regs()
        if self._pending_exc is None:
            self.insn_count = before_ic + 1
        ev = self._intr_event
        self._intr_event = None
        if ev is not None:
            intno, intr_pc = ev
            if intno == 2:
                self.pc = (intr_pc - 4) & M64
                hk = getattr(self, "_svc_hook", None)
                if hk is not None:
                    try:
                        hk(self)
                    except Exception:
                        pass
                self.pc = intr_pc
            elif intno == 7:
                self.pc = intr_pc if intr_pc == _SENT else (intr_pc + 4) & M64
        return int(self.pc) & M64

    def step_block(self) -> int:
        """Expliziter Schritt ueber die aktuelle Instruktion/Stub (Probes ignoriert, A2)."""
        return self.step_insn()
