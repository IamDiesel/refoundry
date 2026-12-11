# -*- coding: utf-8 -*-
"""core.java.bridge — J0 Thin Vertical Slice: Java→JNI→native→Java (Rückgabe).

Ein minimaler „Java-Aufrufer": nimmt eine registrierte native Methode (Funktionszeiger im
geladenen `.so`/Blob), marshallt die Java-seitigen Argumente in die **JNI-Konvention**
(`env`, `this`-jref, dann die Argumente) über die bestehende JNIEnv-Fassade
(`native_jni_env_service`), führt die native Methode in `arm64mini` aus und marshallt die Rückgabe
zurück (jint direkt; jstring-Handle → Python-str über die Fassade).

Damit ist das **Rückgrat** (Java-Seite ⟷ JNIEnv-Fassade ⟷ `arm64mini`) als wiederverwendbare
Komponente belegt — der volle Dalvik-Register-Interpreter (J1) baut darauf auf; native→Java-
Callbacks (J2) sind die Gegenrichtung. Zielagnostisch: keine libdb0c-Spezifika.
"""
from __future__ import annotations

from services import native_jni_env_service as J

_M64 = (1 << 64) - 1


class JavaToNativeBridge:
    """Marshalling + Aufruf einer nativen Methode über die JNIEnv-Fassade.

    ``eng`` = Engine mit geladenem Code; ``jni`` = installierte ``NativeJniEnvService``-Fassade
    (``jni.install(eng, ffi, ...)``)."""

    def __init__(self, eng, jni, emu=None, vm=None):
        self.eng = eng
        self.jni = jni
        if emu is None:
            from services.native_emu_service import NativeEmuService
            emu = NativeEmuService(publish=False)
        self.emu = emu
        self.vm = vm
        self.errors = []
        self.calls_java_to_native = 0

    # ---- Argument-Marshalling (Java-Wert -> JNI-Wert) ----------------------
    def _runtime_h2py(self):
        rt = getattr(self.jni, "java_runtime", None)
        h2py = getattr(rt, "_h2py", None) if rt is not None else None
        return h2py if isinstance(h2py, dict) else None

    def _marshal_arg(self, a, *, writebacks=None, h2py=None) -> int:
        from core.java.objects import JArray, JObject, JString
        if a is None:
            return 0
        if isinstance(a, bool):
            return 1 if a else 0
        if isinstance(a, str):
            return int(self.jni._new_handle("jstring", text=a)) & _M64
        if isinstance(a, JString):
            h = int(self.jni._new_handle("jstring", text=a.text)) & _M64
            if h2py is not None:
                h2py[h] = a
            return h
        if isinstance(a, JArray):
            el = str(getattr(a, "eltype", "B") or "B")
            if el in ("B", "[B"):
                buf = bytearray(int(x) & 0xFF for x in a.data)
                h = int(self.jni._new_handle("jbyteArray", eltype=el, data=buf, length=len(buf))) & _M64
            elif el.startswith("[") or el.startswith("L"):
                elems = [self._marshal_arg(x, h2py=h2py) for x in a.data]
                h = int(self.jni._new_handle("jarray", eltype=el, data=elems, length=len(elems))) & _M64
            else:
                elems = [int(x) if not isinstance(x, float) else x for x in a.data]
                h = int(self.jni._new_handle("jarray", eltype=el, data=elems, length=len(elems))) & _M64
            if writebacks is not None:
                writebacks.append((h, a, el))
            if h2py is not None:
                h2py[h] = a
            return h
        if isinstance(a, (bytes, bytearray)):
            buf = bytearray(a)
            h = int(self.jni._new_handle("jbyteArray", eltype="B", data=buf, length=len(buf))) & _M64
            if isinstance(a, bytearray) and writebacks is not None:
                writebacks.append((h, a, "bytearray"))
            return h
        if isinstance(a, JObject):
            if h2py is not None:
                for kh, kv in h2py.items():
                    if kv is a:
                        return int(kh) & _M64
            h = int(self.jni._new_handle("jobject", cls=a.cls, fields=dict(a.fields))) & _M64
            if h2py is not None:
                h2py[h] = a
            return h
        if isinstance(a, float):
            import struct as _st
            return int.from_bytes(_st.pack("<d", a), "little")
        return int(a) & _M64

    def _apply_writebacks(self, writebacks) -> None:
        from core.java.objects import JArray
        handles = getattr(getattr(self.jni, "st", None), "handles", None) or {}
        for h, target, kind in writebacks:
            rec = handles.get(h)
            if not isinstance(rec, dict):
                continue
            data = rec.get("data")
            if data is None:
                continue
            if kind == "bytearray" and isinstance(target, bytearray):
                target[:] = bytearray(data)
            elif isinstance(target, JArray):
                if kind in ("B", "[B"):
                    target.data[:] = [int(b) & 0xFF for b in data]
                elif isinstance(data, list):
                    target.data[:] = list(data)
        dbs = getattr(self.jni, "_direct_buffers", None)
        cpu = getattr(self.eng, "cpu", None)
        if isinstance(dbs, dict) and dbs and cpu is not None:
            for _bh, (bb_obj, ptr, cap) in list(dbs.items()):
                if ptr and cap > 0 and hasattr(bb_obj, "fields"):
                    try:
                        mem_b = bytearray(cpu.m.rb(int(ptr), int(cap)))
                        bb_obj.fields["buf"] = mem_b
                        bb_obj.fields["_buf"] = mem_b
                    except Exception:
                        pass

    def _unmarshal_ret(self, x0: int, ret: str, method_sig: str = None, run_res: dict = None):
        import struct as _st
        from core.java.objects import JArray, JObject, JString
        from core.java.runtime import sig_ret_type
        rtype = sig_ret_type(method_sig) if method_sig else ""
        if ret == "void" or rtype == "V":
            return None
        if ret == "float" or rtype == "F":
            v0b = (run_res or {}).get("v0") if isinstance(run_res, dict) else None
            if isinstance(v0b, (bytes, bytearray)) and len(v0b) >= 4:
                return _st.unpack("<f", bytes(v0b[:4]))[0]
            cpu = getattr(self.eng, "cpu", None)
            if cpu is not None and hasattr(cpu, "vget"):
                return _st.unpack("<f", cpu.vget(0, 4))[0]
            return _st.unpack("<f", _st.pack("<I", x0 & 0xFFFFFFFF))[0]
        if ret == "double" or rtype == "D":
            v0b = (run_res or {}).get("v0") if isinstance(run_res, dict) else None
            if isinstance(v0b, (bytes, bytearray)) and len(v0b) >= 8:
                return _st.unpack("<d", bytes(v0b[:8]))[0]
            cpu = getattr(self.eng, "cpu", None)
            if cpu is not None and hasattr(cpu, "vget"):
                return _st.unpack("<d", cpu.vget(0, 8))[0]
            return _st.unpack("<d", _st.pack("<Q", x0 & _M64))[0]
        if ret == "string":
            h = self.jni.st.handles.get(x0)
            return h.get("text") if (h and h.get("kind") == "jstring") else None
        if ret == "jref":
            if not method_sig:
                return x0
            if x0 == 0:
                return None
            h2py = self._runtime_h2py()
            if h2py is not None and x0 in h2py and not rtype.startswith("[") and rtype != "Ljava/lang/String;":
                return h2py[x0]
            rec = self.jni.st.handles.get(x0)
            if not isinstance(rec, dict):
                return None if rtype.startswith(("L", "[")) else x0
            k = rec.get("kind")
            if k == "jstring" or rtype == "Ljava/lang/String;":
                return JString(rec.get("text", ""))
            if k in ("jbyteArray", "jarray") or rtype.startswith("["):
                el = rec.get("eltype") or (rtype[1:] if len(rtype) > 1 else "B")
                return JArray(el, list(rec.get("data") or ()))
            return JObject(rec.get("cls") or rtype or "Ljava/lang/Object;", rec.get("fields"))
        if rtype == "Z":
            return 1 if (x0 & 1) else 0
        if rtype == "B":
            v = x0 & 0xFF
            return v - 256 if (v & 0x80) else v
        if rtype == "S":
            v = x0 & 0xFFFF
            return v - 65536 if (v & 0x8000) else v
        if rtype == "C":
            return x0 & 0xFFFF
        if rtype == "I":
            v = x0 & 0xFFFFFFFF
            return v - 0x100000000 if (v & 0x80000000) else v
        if rtype == "J":
            v = x0 & _M64
            return v - (1 << 64) if (v & (1 << 63)) else v
        return x0

    def _record_native_failure(self, vm, fnptr: int, this_cls: str,
                               method_name, method_sig, run_res: dict) -> tuple[str, str]:
        """Protokolliert einen fehlgeschlagenen nativen Lauf an Bridge, VM, Deviations und Debugger."""
        why = run_res.get("why") or ("stopped" if run_res.get("stopped") else "error")
        pc = run_res.get("pc")
        detail = (run_res.get("error") or run_res.get("mnem")
                  or run_res.get("stop_reason") or why)
        self.errors.append({
            "fnptr": int(fnptr) & _M64,
            "cls": this_cls,
            "method": method_name,
            "sig": method_sig,
            "why": why,
            "pc": pc,
            "error": detail,
        })
        if vm is not None:
            le = getattr(vm, "lenient_errors", None)
            if isinstance(le, list):
                le.append({
                    "cls": this_cls,
                    "name": method_name or f"native@0x{int(fnptr) & _M64:x}",
                    "sig": method_sig or "",
                    "error": f"{why}: {detail}",
                    "fnptr": int(fnptr) & _M64,
                    "why": why,
                    "pc": pc,
                })
            dev = getattr(vm, "deviations", None)
            if dev is not None and callable(getattr(dev, "record", None)):
                site = f"{this_cls}->{method_name or hex(int(fnptr) & _M64)}"
                step_now = int(getattr(vm, "steps", 0) or 0)
                try:
                    dev.record("native_fail", site=site, detail=f"{why}: {detail}", step=step_now)
                except TypeError:
                    try:
                        dev.record("native_fail", site, f"{why}: {detail}")
                    except Exception:
                        pass
                except Exception:
                    pass
            dbg = getattr(vm, "_dbg", None)
            if dbg is not None and isinstance(getattr(dbg, "markers", None), list):
                try:
                    step = int(getattr(dbg, "step_count", len(getattr(dbg, "timeline", []))) or 0)
                    dbg.markers.append({
                        "step": step,
                        "kind": "native_fail",
                        "label": f"native_fail@0x{int(fnptr) & _M64:x} ({why}): {detail}",
                    })
                except Exception:
                    pass
        return why, str(detail)

    # ---- Aufruf ------------------------------------------------------------
    def call_native(self, fnptr, this_cls: str = "Ljava/lang/Object;", args=(),
                    ret: str = "int", sp=None, maxins: int = 200000,
                    method_name: str = None, method_sig: str = None,
                    this_obj=None):
        """Ruft die native Methode ``fnptr(env, this, *args)`` auf. ``ret`` ∈
        {'int','string','jref','void','float','double'}. Rückgabe: Python-Wert (marshallt)."""
        self.calls_java_to_native += 1
        args = list(args)
        # --- Grenz-Hook (beobachtbar + manipulierbar): Eingangs-Args VOR dem Aufruf ---
        hook = getattr(self, "boundary_hook", None)
        has_ext_hook = getattr(hook, "check_skip", None) is not None
        skip_native = False
        if hook is not None:
            try:
                if has_ext_hook:
                    args = hook.before(int(fnptr), this_cls, args,
                                       method_name=method_name, method_sig=method_sig)
                    skip_native = bool(hook.check_skip(
                        int(fnptr), this_cls, args,
                        method_name=method_name, method_sig=method_sig))
                else:
                    args = hook.before(int(fnptr), this_cls, args)
            except Exception:
                pass
        if skip_native:
            result = None if ret == "void" else 0
        else:
            h2py = self._runtime_h2py()
            if this_obj is not None:
                this_h = self._marshal_arg(this_obj, h2py=h2py)
            else:
                this_h = int(self.jni._new_handle("jobject", cls=this_cls)) & _M64
            writebacks = []
            ptypes = []
            if method_sig:
                try:
                    from core.java.runtime import sig_param_types
                    ptypes = sig_param_types(method_sig)
                except Exception:
                    ptypes = []
            int_args = []
            fp_args = []
            fp_idx = 0
            import struct as _st
            for idx_a, a in enumerate(args):
                pt = ptypes[idx_a] if idx_a < len(ptypes) else None
                if pt in ("F", "D"):
                    raw_fp = _st.pack("<f" if pt == "F" else "<d", float(a))
                    fp_args.append((fp_idx, raw_fp))
                    fp_idx += 1
                else:
                    int_args.append(self._marshal_arg(a, writebacks=writebacks, h2py=h2py))
            jargs = [J.ENV_OBJ & _M64, this_h] + int_args
            vm_ref = (self.vm if self.vm is not None
                      else getattr(getattr(self.jni, "java_runtime", None), "vm", None))
            _is_uc = (getattr(self.eng, "backend", None) or getattr(self.eng, "backend_name", "")) == "unicorn"
            eff_maxins = 35_000_000 if (int(maxins) == 200000 and _is_uc) else int(maxins)
            rem_wall = None
            w_dl = getattr(vm_ref, "wall_deadline", None) if vm_ref is not None else None
            if w_dl is not None:
                import time as _time
                now_m = _time.monotonic()
                if now_m >= float(w_dl):
                    from core.java.dalvik import VmBudgetExceeded
                    raise VmBudgetExceeded("WallBudget ueberschritten")
                if getattr(self.eng, "_deterministic_seed", None) is None:
                    rem_wall = max(0.05, min(4.0, float(w_dl) - now_m))
                else:
                    rem_wall = max(0.05, float(w_dl) - now_m)
            # Aktive Native-BPs (LibCarve / DebugSession) & Range-Trace / Watchpoints verdrahten
            _installed_probes = []
            _installed_uc_hooks = []
            _dbg_sess = getattr(self.eng, "_debug_session", None) if self.eng is not None else None
            _raw_bps = list(getattr(_dbg_sess, "native_bps", ()) or ()) + list(getattr(self.eng, "_native_bps", ()) or ())
            if _raw_bps and self.eng is not None and hasattr(self.eng, "set_probe"):
                _resolved_bps = set()
                try:
                    from core.native.linker import get_linker
                    _lnk = get_linker(self.eng)
                    _mods = list(getattr(_lnk, "modules", ()) or ())
                except Exception:
                    _mods = []
                for _b in _raw_bps:
                    if isinstance(_b, int):
                        _resolved_bps.add(int(_b) & _M64)
                    elif isinstance(_b, dict):
                        if _b.get("addr") is not None:
                            _resolved_bps.add(int(_b["addr"]) & _M64)
                        elif _b.get("lib") and _b.get("vaddr") is not None:
                            import os as _os
                            _bn = _os.path.basename(str(_b["lib"]))
                            _va = int(_b["vaddr"])
                            for _m in _mods:
                                if _os.path.basename(str(getattr(_m, "name", ""))) == _bn:
                                    _resolved_bps.add((int(getattr(_m, "load_bias", 0) or 0) + _va) & _M64)
                for _bp_addr in sorted(_resolved_bps):
                    def _mk_nat_probe(pa):
                        def _nat_probe(c):
                            c.stopped = True
                            c.stop_reason = f"native_bp:0x{pa:x}"
                            _uc = getattr(c, "uc", None)
                            if _uc is not None:
                                _uc.emu_stop()
                        return _nat_probe
                    if _bp_addr not in getattr(self.eng.cpu, "probes", {}):
                        self.eng.set_probe(_bp_addr, _mk_nat_probe(_bp_addr))
                        _installed_probes.append(_bp_addr)

            # Native Watchpoints + Range-Trace (Unicorn)
            _rt_cfg = getattr(self.eng, "_range_trace_cfg", None) if self.eng is not None else None
            if _is_uc and self.eng is not None and getattr(self.eng.cpu, "uc", None) is not None:
                import unicorn as _uc_mod
                _uc_obj = self.eng.cpu.uc
                _nwps = list(getattr(_dbg_sess, "native_watchpoints", ()) or ())
                for _wp in _nwps:
                    _wa = int(_wp.get("addr", 0) or 0) & _M64
                    _wsz = max(1, int(_wp.get("size", 4) or 4))
                    _wacc = str(_wp.get("access", "rw") or "rw").lower()
                    _htype = (
                        _uc_mod.UC_HOOK_MEM_VALID
                        if ("r" in _wacc and "w" in _wacc)
                        else (_uc_mod.UC_HOOK_MEM_WRITE if "w" in _wacc else _uc_mod.UC_HOOK_MEM_READ)
                    )
                    def _mk_wp_cb(base_a):
                        def _wp_cb(u, access, address, size, value, ud):
                            self.eng.cpu.stopped = True
                            self.eng.cpu.stop_reason = f"native_watchpoint:0x{int(address) & _M64:x}"
                            u.emu_stop()
                        return _wp_cb
                    _hid = _uc_obj.hook_add(_htype, _mk_wp_cb(_wa), begin=_wa, end=_wa + _wsz - 1)
                    _installed_uc_hooks.append(_hid)
                if isinstance(_rt_cfg, dict) and _rt_cfg.get("enabled"):
                    _rt_s = int(_rt_cfg.get("start") or 0) & _M64
                    _rt_e = int(_rt_cfg.get("end") or _M64) & _M64
                    _rt_buf = self.eng._range_trace if isinstance(getattr(self.eng, "_range_trace", None), list) else []
                    self.eng._range_trace = _rt_buf
                    def _rt_cb(u, address, size, ud):
                        if len(_rt_buf) < 4096:
                            _rt_buf.append(int(address) & _M64)
                    _hid_rt = _uc_obj.hook_add(_uc_mod.UC_HOOK_CODE, _rt_cb, begin=_rt_s, end=_rt_e)
                    _installed_uc_hooks.append(_hid_rt)

            try:
                if rem_wall is not None:
                    try:
                        run_res = self.emu.run(
                            self.eng, int(fnptr), tuple(jargs), None, sp, eff_maxins,
                            max_wall_s=rem_wall, fp_args=fp_args,
                        )
                    except TypeError:
                        if fp_args and getattr(self.eng, "cpu", None) is not None and hasattr(self.eng.cpu, "vset"):
                            for fidx, rfp in fp_args:
                                self.eng.cpu.vset(fidx, rfp)
                        run_res = self.emu.run(self.eng, int(fnptr), tuple(jargs), None, sp, eff_maxins)
                else:
                    try:
                        run_res = self.emu.run(self.eng, int(fnptr), tuple(jargs), None, sp, eff_maxins, fp_args=fp_args)
                    except TypeError:
                        if fp_args and getattr(self.eng, "cpu", None) is not None and hasattr(self.eng.cpu, "vset"):
                            for fidx, rfp in fp_args:
                                self.eng.cpu.vset(fidx, rfp)
                        run_res = self.emu.run(self.eng, int(fnptr), tuple(jargs), None, sp, eff_maxins)
            finally:
                for _pa in _installed_probes:
                    try:
                        del self.eng.cpu.probes[_pa]
                    except Exception:
                        pass
                if _installed_uc_hooks and getattr(self.eng.cpu, "uc", None) is not None:
                    for _hid in _installed_uc_hooks:
                        try:
                            self.eng.cpu.uc.hook_del(_hid)
                        except Exception:
                            pass
            if w_dl is not None and isinstance(run_res, dict) and run_res.get("why") == "timeout":
                import time as _time
                if _time.monotonic() >= float(w_dl):
                    from core.java.dalvik import VmBudgetExceeded
                    raise VmBudgetExceeded("WallBudget ueberschritten")
            eng_devs = getattr(self.eng, "_deviations", None)
            if isinstance(eng_devs, list) and eng_devs:
                pending_devs = list(eng_devs)
                eng_devs.clear()
                dev_j = getattr(vm_ref, "deviations", None) if vm_ref is not None else None
                step_now = int(getattr(vm_ref, "steps", 0) or 0) if vm_ref is not None else 0
                for d in pending_devs:
                    if isinstance(d, dict) and dev_j is not None and callable(getattr(dev_j, "record", None)):
                        dev_j.record(
                            str(d.get("kind") or "ffi_exc"),
                            site=str(d.get("site") or ""),
                            detail=str(d.get("detail") or ""),
                            step=step_now,
                        )
            _stop_rsn = str(run_res.get("stop_reason") or "") if isinstance(run_res, dict) else ""
            _is_debug_pause = (
                (isinstance(run_res, dict) and run_res.get("why") == "bp")
                or _stop_rsn.startswith(("hermes_bp", "native_bp", "native_watchpoint", "user_pause"))
            )
            if _is_debug_pause and self.eng is not None:
                self.eng._paused_native = {
                    "fnptr": int(fnptr) & _M64,
                    "pc": int(getattr(self.eng.cpu, "pc", 0) or 0) & _M64,
                    "reason": _stop_rsn or "bp",
                }
                dbg_ref = getattr(vm_ref, "_dbg", None) if vm_ref is not None else None
                if dbg_ref is not None:
                    try:
                        dbg_ref._pause_requested = True
                    except Exception:
                        pass
                if dbg_ref is not None and isinstance(getattr(dbg_ref, "markers", None), list):
                    try:
                        dbg_ref._append_marker({
                            "step": int(getattr(dbg_ref, "step_count", 0) or 0),
                            "kind": "native_bp",
                            "label": f"{_stop_rsn or 'bp'}@0x{self.eng._paused_native['pc']:x}",
                        })
                    except Exception:
                        pass
            failed = isinstance(run_res, dict) and not _is_debug_pause and (
                not run_res.get("ok", True)
                or run_res.get("why") in ("maxins", "timeout", "unknown_instr", "error", "stopped")
                or (
                    bool(run_res.get("stopped"))
                    and _stop_rsn.startswith(("cond_wait_stall", "abort", "futex_stall", "exit"))
                )
            )
            if failed:
                vm = vm_ref
                why, detail = self._record_native_failure(
                    vm, int(fnptr), this_cls, method_name, method_sig, run_res
                )
                if getattr(self, "strict", False) or (vm is not None and not getattr(vm, "lenient", True)):
                    msg = f"native call failed ({why}) at 0x{int(fnptr) & _M64:x}: {detail}"
                    if vm is not None:
                        from core.java.dalvik import DalvikException
                        raise DalvikException(msg)
                    raise RuntimeError(msg)
                result = None if ret in ("void", "string") else 0
            else:
                self._apply_writebacks(writebacks)
                pend = getattr(getattr(self.jni, "st", None), "pending_exc", None)
                if pend is not None:
                    try:
                        self.jni._clear_pending()
                    except Exception:
                        self.jni.st.pending_exc = None
                        self.jni.st.exc_handle = 0
                    from core.java.dalvik import DalvikException
                    from core.java.objects import JObject, JString
                    from core.java.runtime import _norm_jni_cls
                    ecls = _norm_jni_cls(str(pend.get("type") or "Ljava/lang/RuntimeException;"))
                    edet = str(pend.get("detail") or "")
                    exc_obj = JObject(ecls, {"detailMessage": JString(edet)})
                    raise DalvikException(f"{ecls}: {edet}" if edet else ecls, payload=exc_obj)
                if isinstance(run_res, dict) and "ret" in run_res:
                    x0 = int(run_res["ret"]) & _M64
                else:
                    x0 = int(self.eng.cpu.x[0]) & _M64
                result = self._unmarshal_ret(x0, ret, method_sig=method_sig, run_res=run_res)
        # --- Grenz-Hook: Rueckgabe NACH dem Aufruf (+ Aufzeichnung/Event/Marker) ---
        if hook is not None:
            try:
                if has_ext_hook:
                    result = hook.after(int(fnptr), this_cls, args, result,
                                        method_name=method_name, method_sig=method_sig)
                else:
                    result = hook.after(int(fnptr), this_cls, args, result)
            except Exception:
                pass
        return result
