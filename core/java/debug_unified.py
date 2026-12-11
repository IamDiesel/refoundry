# -*- coding: utf-8 -*-
"""core.java.debug_unified — vereinheitlichte Debug-Sitzung über Java (DalvikVM) UND nativ (arm64mini | unicorn).

Eine `DebugSession` haelt den `JavaDebugger` (Java-Seite) und die native Engine zusammen und bietet
EIN Modell: Breakpoints/Watchpoints/Step/Pause/Inspect/Mutation ueber beide Schichten hinweg.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from core.java.debug import JavaDebugger

_M64 = (1 << 64) - 1


def _disasm_at(eng: Any, pc: int, count: int = 8) -> List[Dict[str, str]]:
    if eng is None or getattr(eng, "mem", None) is None or not pc:
        return []
    n_bytes = max(4, min(64, int(count) * 4))
    try:
        code = bytes(eng.mem.read(int(pc) & _M64, n_bytes))
    except Exception:
        return []
    out: List[Dict[str, str]] = []
    try:
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
        for ins in md.disasm(code, int(pc) & _M64):
            out.append({"addr": hex(ins.address), "mnemonic": ins.mnemonic, "op_str": ins.op_str})
            if len(out) >= count:
                break
        if out:
            return out
    except Exception:
        pass
    for i in range(0, len(code), 4):
        chunk = code[i:i + 4]
        if len(chunk) < 4:
            break
        raw = int.from_bytes(chunk, "little")
        out.append({"addr": hex((int(pc) + i) & _M64), "mnemonic": f".word", "op_str": f"0x{raw:08x}"})
    return out


class DebugSession:
    def __init__(self, eng, jni, vm=None, emu=None):
        self.eng = eng
        self.jni = jni
        from core.java.dalvik import DalvikVM
        from core.java.bridge import JavaToNativeBridge
        self.vm = vm if vm is not None else DalvikVM()
        if self.vm.bridge is None:
            self.vm.bridge = JavaToNativeBridge(eng, jni, emu, vm=self.vm)
        self.jdbg = JavaDebugger(self.vm)
        from services.native_trace_service import NativeTraceService
        self.ntr = NativeTraceService(publish=False)
        self.native_bps: List[Dict[str, Any]] = []        # {"addr": int} oder {"lib": str, "vaddr": int}
        self.native_watchpoints: List[Dict[str, Any]] = [] # {"addr": int, "size": int, "access": "rw"}
        if self.eng is not None:
            try:
                self.eng._debug_session = self
            except Exception:
                pass

    # ---- Java-Seite (Delegation) ------------------------------------------
    def start(self, cls, name, sig, args=(), stop_at_entry=True):
        return self.jdbg.start(cls, name, sig, args, stop_at_entry)

    def step(self):
        return self.jdbg.step()

    def cont(self):
        return self.jdbg.cont()

    def pause(self):
        """Pausiert sowohl Java/Dalvik als auch laufenden Native-ARM64-/Unicorn-Code."""
        st = self.jdbg.pause()
        if self.eng is not None and getattr(self.eng, "cpu", None) is not None:
            c = self.eng.cpu
            try:
                c.stopped = True
                c.stop_reason = "user_pause"
                uc = getattr(c, "uc", None)
                if uc is not None:
                    uc.emu_stop()
            except Exception:
                pass
        return st

    def goto(self, n):
        return self.jdbg.goto(n)

    def step_over(self):
        return self.jdbg.step_over()

    def step_out(self):
        return self.jdbg.step_out()

    def add_java_breakpoint(self, cls, name, sig, pc=None, **kw):
        self.jdbg.add_breakpoint(cls, name, sig, pc, **kw)

    def clear_java_breakpoints(self):
        self.jdbg.clear_breakpoints()

    # ---- Native Breakpoints & Watchpoints ---------------------------------
    def add_native_bp(self, addr: Optional[int] = None, *, lib: str = "", vaddr: Optional[int] = None, name: str = ""):
        if lib and vaddr is not None:
            entry = {"lib": os.path.basename(str(lib)), "vaddr": int(vaddr) & _M64, "name": name or f"0x{int(vaddr):x}"}
            if not any(b.get("lib") == entry["lib"] and b.get("vaddr") == entry["vaddr"] for b in self.native_bps):
                self.native_bps.append(entry)
            return entry
        if addr is None:
            raise ValueError("add_native_bp benoetigt addr oder (lib, vaddr)")
        a = int(addr) & _M64
        entry = {"addr": a, "name": name or f"0x{a:x}"}
        if not any(b.get("addr") == a for b in self.native_bps):
            self.native_bps.append(entry)
        return entry

    def remove_native_bp(self, addr: int) -> bool:
        a = int(addr) & _M64
        before = len(self.native_bps)
        self.native_bps = [b for b in self.native_bps if b.get("addr") != a and b.get("vaddr") != a]
        return len(self.native_bps) < before

    def clear_native_bps(self) -> None:
        self.native_bps.clear()

    def add_native_watchpoint(self, addr: int, size: int = 4, access: str = "rw"):
        a = int(addr) & _M64
        entry = {"addr": a, "size": max(1, int(size)), "access": str(access or "rw").lower()}
        self.native_watchpoints.append(entry)
        return entry

    def clear_native_watchpoints(self) -> None:
        self.native_watchpoints.clear()

    def inspect(self):
        st = self.jdbg.inspect()
        st["native"] = self.native_state()
        st["unified_callstack"] = self.unified_callstack()
        return st

    def set_java_field(self, obj_reg, field, value):
        return self.jdbg.set_field(obj_reg, field, value)

    def set_java_register(self, i, value):
        return self.jdbg.set_register(i, value)

    def set_java_static(self, cls, field, value):
        return self.jdbg.set_static(cls, field, value)

    def unified_callstack(self) -> List[Dict[str, Any]]:
        """Vereinheitlichter Callstack ueber Dalvik-Frames, aktiven ARM64-PC und ggf. Hermes HBC."""
        out: List[Dict[str, Any]] = []
        paused_nat = getattr(self.eng, "_paused_native", None) if self.eng is not None else None
        if self.eng is not None and getattr(self.eng, "cpu", None) is not None:
            pc = int(getattr(self.eng.cpu, "pc", 0) or 0) & _M64
            if paused_nat or (pc and getattr(self.eng.cpu, "stopped", False)):
                loc_lbl = f"0x{pc:x}"
                try:
                    from core.native.linker import get_linker
                    lnk = get_linker(self.eng)
                    for mod in getattr(lnk, "modules", ()) or ():
                        if mod.base <= pc < mod.end:
                            loc_lbl = f"{os.path.basename(mod.name)}+0x{pc - int(mod.load_bias):x}"
                            break
                except Exception:
                    pass
                out.append({
                    "layer": "arm64",
                    "pc": hex(pc),
                    "location": loc_lbl,
                    "reason": (paused_nat or {}).get("reason") if isinstance(paused_nat, dict) else getattr(self.eng.cpu, "stop_reason", ""),
                })
        hermes_dbg = getattr(self.eng, "_hermes_dbg", None) if self.eng is not None else None
        last_hb = getattr(hermes_dbg, "last_stop_snapshot", None) if hermes_dbg is not None else None
        if isinstance(last_hb, dict):
            for fr in last_hb.get("callstack") or ():
                out.append({
                    "layer": "hermes",
                    "func_name": fr.get("func_name"),
                    "bc_offset": fr.get("bc_offset", 0),
                    "depth": fr.get("depth", 0),
                })
        for fr in self.jdbg.callstack():
            out.append({"layer": "dalvik", **fr})
        return out

    # ---- Native Seite -----------------------------------------------------
    def native_state(self):
        if self.eng is None or getattr(self.eng, "cpu", None) is None:
            return {"available": False, "pc": "0x0", "x0": "0x0", "sp": "0x0", "lr": "0x0", "regs": {}, "disasm": []}
        c = self.eng.cpu
        pc = int(getattr(c, "pc", 0) or 0) & _M64
        sp = int(getattr(c, "sp", 0) or 0) & _M64
        lr = int(getattr(c, "lr", 0) or 0) & _M64
        n = int(getattr(c, "n", 0) or 0) & 1
        z = int(getattr(c, "z", 0) or 0) & 1
        cf = int(getattr(c, "c", 0) or 0) & 1
        vf = int(getattr(c, "vf", 0) or 0) & 1
        cpsr = (n << 31) | (z << 30) | (cf << 29) | (vf << 28)
        regs: Dict[str, str] = {f"x{i}": hex(int(c.x[i]) & _M64) for i in range(min(31, len(getattr(c, "x", ()))))}
        regs["x30"] = hex(lr)
        regs["sp"] = hex(sp)
        regs["lr"] = hex(lr)
        regs["pc"] = hex(pc)
        regs["cpsr"] = hex(cpsr)
        v_head: Dict[str, str] = {}
        for vi in range(8):
            try:
                if hasattr(c, "vget"):
                    v_head[f"v{vi}"] = bytes(c.vget(vi, 16)).hex()
                elif hasattr(c, "v") and vi < len(c.v):
                    v_head[f"v{vi}"] = bytes(c.v[vi])[:16].hex()
            except Exception:
                pass
        return {
            "available": True,
            "backend": getattr(self.eng, "backend", getattr(self.eng, "backend_name", "arm64mini")),
            "pc": hex(pc),
            "x0": regs.get("x0", "0x0"),
            "sp": hex(sp),
            "lr": hex(lr),
            "cpsr": hex(cpsr),
            "nzcv": {"N": n, "Z": z, "C": cf, "V": vf},
            "tpidr_el0": hex(int(getattr(c, "tpidr_el0", 0) or 0) & _M64),
            "regs": regs,
            "v_head": v_head,
            "disasm": _disasm_at(self.eng, pc, count=8) if pc else [],
            "paused_native": getattr(self.eng, "_paused_native", None),
        }

    def native_mem_read(self, addr, n=8):
        return bytes(self.eng.cpu.m.rb(int(addr) & _M64, int(n)))

    def native_mem_write(self, addr, data):
        self.eng.cpu.m.wb(int(addr) & _M64, bytes(data))
        return True

    def native_reg(self, i):
        return int(self.eng.cpu.x[int(i)]) & _M64

    def native_set_reg(self, i, value):
        idx = int(i)
        v = int(value) & _M64
        self.eng.cpu.x[idx] = v
        if idx == 30:
            self.eng.cpu.lr = v
        return True

    def native_step_insn(self, n=1):
        """Eine/mehrere native Instruktionen einzeln ausfuehren (bestehende Trace-Infra)."""
        return self.ntr.step_insn(self.eng, int(n))
