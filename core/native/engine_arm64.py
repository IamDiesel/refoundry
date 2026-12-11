"""engine_arm64 — Adapter, der die generische `arm64mini`-Engine hinter die
iface-Verträge zieht (B2).

`arm64mini` ist ein erprobter, zielagnostischer AArch64-Nutzermodus-Interpreter
(Block-JIT + capstone-Dekodierung + NEON/Crypto-Ext). Hier wird er NICHT neu
geschrieben, sondern über dünne Adapter angebunden:

  Arm64Memory   -> iface.MemoryBackend  (Mem mit optionalem Perms-Overlay, WS-E2)
  Arm64Decoder  -> iface.Decoder        (capstone disasm_lite -> iface.Insn, WS-E1)
  Arm64Engine   -> Ausführungs-Adapter  (run_function, TargetPlugin->stub, probes)

Zonen-Policy (A1, native-studio-impl.md): WELCHE `.so` geladen wird, entscheidet
die Service-Schicht (Original/Analyse-Arbeitsbereich) — dieser Adapter ist
pfad-neutral.
"""
from __future__ import annotations

import importlib.util
import os
from typing import Callable, List, Optional

from . import iface
from .iface import (CoverageReport, Insn, Listener, null_listener,
                    TargetPlugin, UnknownInstructionError, EV_PROGRESS)
from .loader import ElfImage

_PF_X, _PF_W, _PF_R = 0x1, 0x2, 0x4


def _load_arm64mini():
    """arm64mini neben diesem Modul laden (vendored core/native/arm64mini.py)."""
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "arm64mini.py")
    spec = importlib.util.spec_from_file_location("core.native._arm64mini", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_AM = None


def _am():
    global _AM
    if _AM is None:
        _AM = _load_arm64mini()
    return _AM


# ---------------------------------------------------------------------------
class Arm64Memory(iface.MemoryBackend):
    """iface.MemoryBackend ueber `arm64mini.Mem` oder `UnicornMemory` (1 Backend pro Lauf)."""
    PAGE = 0x1000

    def __init__(self, mem=None, *, backend: str = "arm64mini"):
        if mem is not None:
            self.m = mem
            self.backend = "unicorn" if hasattr(mem, "uc") else "arm64mini"
        elif backend == "arm64mini":
            self.m = _am().Mem()
            self.backend = "arm64mini"
        elif backend == "unicorn":
            from .unicorn_backend import UnicornMemory
            self.m = UnicornMemory()
            self.backend = "unicorn"
        else:
            raise ValueError(f"Unbekanntes ARM64-Backend: {backend!r}")
        self._perms = {}  # page_base -> perms (arm64mini Overlay)
        self._vma_ranges = []

    def map(self, addr, size, perms=iface.PERM_RW):
        if size <= 0:
            return
        if hasattr(self.m, "map"):
            self.m.map(addr, size, perms)
            return
        base = addr & ~(self.PAGE - 1)
        end = (addr + size + self.PAGE - 1) & ~(self.PAGE - 1)
        if end - base > 4 * 1024 * 1024:
            self._vma_ranges.append((base, end, perms))
            return
        for p in range(base, end, self.PAGE):
            self._perms[p] = perms

    def protect(self, addr, size, perms):
        if hasattr(self.m, "protect"):
            self.m.protect(addr, size, perms)
            return
        self.map(addr, size, perms)

    def perms(self, addr):
        if hasattr(self.m, "perms"):
            return self.m.perms(addr)
        p = addr & ~(self.PAGE - 1)
        if p in self._perms:
            return self._perms[p]
        for s, e, pm in reversed(self._vma_ranges):
            if s <= p < e:
                return pm
        return iface.PERM_RWX

    def read(self, addr, size):
        return self.m.rb(addr, size)

    def write(self, addr, data):
        self.m.wb(addr, bytes(data))

    def dirty_pages(self) -> List[int]:
        dp = getattr(self.m, "_dirty_pages", None)
        return sorted(int(p) for p in dp) if dp else []


# ---------------------------------------------------------------------------
class Arm64Decoder(iface.Decoder):
    """capstone-Dekoder -> iface.Insn (für die Disassembly-Ansicht, WS-E1)."""

    def __init__(self):
        import capstone
        arch = getattr(capstone, "CS_ARCH_ARM64", None)
        if arch is None:
            arch = getattr(capstone, "CS_ARCH_AARCH64")
        mode = getattr(capstone, "CS_MODE_LITTLE_ENDIAN", 0)
        self._md = capstone.Cs(arch, mode)

    def decode(self, raw, pc):
        code = (int(raw) & 0xFFFFFFFF).to_bytes(4, "little")
        for addr, size, mnem, ops in self._md.disasm_lite(code, pc):
            return Insn(pc=pc, raw=int(raw) & 0xFFFFFFFF,
                        mnemonic=mnem, op_str=ops, size=size or 4)
        raise UnknownInstructionError(pc, int(raw) & 0xFFFFFFFF,
                                      encoding="capstone: not decodable")


# ---------------------------------------------------------------------------
class Arm64Engine:
    """Einheitlicher AArch64-Ausfuehrungs-Adapter fuer ``arm64mini`` oder ``unicorn``.

    Es laeuft pro App-/Analyse-Lauf stets **genau ein** CPU-Backend (kein Mischen);
    Plugin-Hooks haengen am gemeinsamen ``cpu.stub``-Vertrag, Breakpoints an ``cpu.probes``.
    """

    def __init__(
        self,
        listener: Listener = null_listener,
        *,
        backend: str = "arm64mini",
        count_insns: bool = True,
    ):
        bname = str(backend or "arm64mini").strip().lower()
        if bname not in ("arm64mini", "unicorn"):
            raise ValueError(
                f"Unbekanntes ARM64-Backend {backend!r}; erwartet 'arm64mini' oder 'unicorn' "
                "(genau 1 Backend pro Lauf)."
            )
        self.backend = bname
        self.mem = Arm64Memory(backend=bname)
        if bname == "unicorn":
            from .unicorn_backend import UnicornCPU
            self.cpu = UnicornCPU(self.mem.m)
            self.cpu.set_count_insns(bool(count_insns))
        else:
            self.cpu = _am().CPU(self.mem.m)
        self.listener = listener
        self.coverage = CoverageReport()
        self.plugins: List[TargetPlugin] = []
        self.decoder = Arm64Decoder  # Klasse; lazy-Instanz bei Bedarf
        self._dec = None

    def set_count_insns(self, enabled: bool) -> None:
        if hasattr(self.cpu, "set_count_insns"):
            self.cpu.set_count_insns(bool(enabled))

    def enable_write_tracking(self, enabled: bool = True) -> None:
        if hasattr(self.cpu, "enable_write_tracking"):
            self.cpu.enable_write_tracking(bool(enabled))

    def dirty_pages(self) -> List[int]:
        return self.mem.dirty_pages()

    # ---- Laden ------------------------------------------------------------
    def load_blob(self, addr: int, data: bytes, perms: int = iface.PERM_RX):
        self.mem.map(addr, max(len(data), 1), perms)
        self.mem.write(addr, data)

    def load_image(self, image: ElfImage, load_bias: int = 0):
        m64 = (1 << 64) - 1
        bias = int(load_bias) & m64
        for seg in image.segments:
            perms = 0
            if seg.flags & _PF_R: perms |= iface.PERM_R
            if seg.flags & _PF_W: perms |= iface.PERM_W
            if seg.flags & _PF_X: perms |= iface.PERM_X
            va = (seg.vaddr + bias) & m64
            if hasattr(self.cpu, "invalidate_code"):
                self.cpu.invalidate_code(va, max(seg.memsz, seg.filesz, 1))
            self.mem.map(va, max(seg.memsz, 1), perms or iface.PERM_R)
            if seg.filesz:
                self.mem.write(va, image.data[seg.offset:seg.offset + seg.filesz])
            if seg.memsz > seg.filesz and self.backend == "arm64mini":
                # Unicorn-Seiten sind frisch genullt; kleine BSS-Bloecke auf arm64mini ggf. nullen
                bss_n = int(seg.memsz - seg.filesz)
                if bss_n <= 0x200000:
                    self.mem.write((va + seg.filesz) & m64, b"\x00" * bss_n)
        self.listener(EV_PROGRESS, {"stage": "loaded", "segments": len(image.segments), "load_bias": bias})

    # ---- Plugins / Beobachtung -------------------------------------------
    def attach_plugin(self, plugin: TargetPlugin):
        for addr, hook in plugin.address_hooks().items():
            self.cpu.stub[addr] = (lambda h: (lambda cpu: h(self)))(hook)
        plugin.on_load(self)
        self.plugins.append(plugin)
        self.listener(EV_PROGRESS, {"stage": "plugin", "name": plugin.name})

    def set_probe(self, pc: int, fn: Callable):
        """Nicht-invasiver Beobachtungs-Hook (läuft vor der Instruktion an pc)."""
        self.cpu.probes[pc] = fn

    def apply_relocations(self, image, load_bias: int = 0) -> int:
        """Wendet die vom Loader geparsten Relocations an: schreibt je (site, target) den
        8-Byte-Zeiger `target` nach `site`. Fuellt die in der Datei NULL-Dispatch-/Call-Zeiger
        obfuskierter Libs (z. B. OLLVM-Flattening). Additiv; wird nur auf Wunsch aufgerufen
        (load_image ruft sie NICHT automatisch -> Kontrakt bleibt bit-exakt)."""
        m64 = (1 << 64) - 1
        bias = int(load_bias) & m64
        n = 0
        for row in (getattr(image, "relocs", None) or []):
            try:
                site = (int(row[0]) + bias) & m64
                tgt = (int(row[1]) + bias) & m64
                self.mem.write(site, tgt.to_bytes(8, "little"))
                n += 1
            except Exception:
                pass
        return n

    def decode_at(self, pc: int) -> Insn:
        if self._dec is None:
            self._dec = Arm64Decoder()
        raw = self.mem.read(pc, 4)
        return self._dec.decode(int.from_bytes(raw, "little"), pc)

    # ---- Ausführung -------------------------------------------------------
    def run_function(self, entry: int, args=(), maxins: int = 2_000_000_000,
                     max_wall_s: Optional[float] = None) -> int:
        if max_wall_s is not None:
            ret = self.cpu.run(entry, tuple(args), maxins, max_wall_s=max_wall_s)
        else:
            ret = self.cpu.run(entry, tuple(args), maxins)
        self.listener(EV_PROGRESS, {"stage": "ran", "entry": entry, "ret": ret})
        return ret

    # bequeme Register-Sicht
    def reg(self, i: int) -> int:
        return self.cpu.x[i]
