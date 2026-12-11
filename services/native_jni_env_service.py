# -*- coding: utf-8 -*-
"""native_jni_env_service — Fake-JNIEnv/JavaVM-Fassade fuer die arm64mini-Emulation (A3.2).

Setzt additiv auf der FFI-Trap-Schicht (A3.1, ``NativeFfiService``) auf: Wir uebernehmen die Rolle
von ART und stellen die **vollstaendige JNI-Schnittstelle** als Fassade bereit, damit ``libdb0c``
ueber den ersten ``env->FindClass`` hinaus laeuft und die RASP-Logik beobachtbar wird.

Drei Stufen in einer kohaerenten Schicht:
  Stufe 1 — Struktur + Resolver + Log: volle 233-Slot-JNINativeInterface + 8-Slot-JNIInvokeInterface
            als FFI-Stubs; Handle-Registry (jclass/jmethodID/...); ``FindClass``/``GetMethodID``/
            ``RegisterNatives`` werden gegen das **echte App-Smali** (datei-basiert, 4 Roots) aufgeloest;
            jeder Call wird protokolliert.
  Stufe 2 — Klassifikator + Trivial-Evaluator: der Smali-Body der aufgeloesten Methode wird klassifiziert
            (root/debug/signature/proc/exec/frida/emulator/file) und ein **Vorschlags-Rueckgabewert**
            je Rueckgabetyp bestimmt; triviale Bodies (const/return) direkt ausgewertet.
  Stufe 3 — Policy: Default auto-pass mit Vorschlag; Watchlist markiert ``pending``; Overrides pro
            ``Klasse->Methode(Sig)`` erzwingen einen Wert (manipulieren).

Engine-Kontrakt bleibt bit-exakt: nur additive Nutzung von ``cpu.stub`` (via FFI) + Writes in einen
eigenen Fassaden-Speicherbereich. SOA: der Zustand (Handles, Call-Log, RegisterNatives-Map, Policy)
liegt an der Service-Instanz (1:1 pro ``install``) und zusaetzlich an ``eng._jni`` fuer Leser.
"""
from __future__ import annotations

import os
import re
import struct
from typing import Dict, List, Optional

_M64 = (1 << 64) - 1

# ---- Fassaden-Speicherlayout (weit ausserhalb der Lib, <0x15b958) --------------
ENV_OBJ = 0x66000000       # JNIEnv*  -> *(ENV_OBJ) = ENV_TABLE
ENV_TABLE = 0x66001000     # JNINativeInterface (233 Slots)
VM_OBJ = 0x66010000        # JavaVM*  -> *(VM_OBJ) = VM_TABLE
VM_TABLE = 0x66011000      # JNIInvokeInterface (8 Slots)
HANDLE_BASE = 0x55000000   # getaggte Fake-Handles (jclass/jmethodID/...)
SCRATCH = 0x67000000       # Bump-Allocator fuer Rueckgabe-Puffer (GetStringUTFChars ...)

# JNINativeInterface in fester ABI-Reihenfolge (Index == Offset/8). FindClass=6 (0x30) bestaetigt.
JNI_FUNCS = [
    "reserved0", "reserved1", "reserved2", "reserved3",
    "GetVersion", "DefineClass", "FindClass",
    "FromReflectedMethod", "FromReflectedField", "ToReflectedMethod",
    "GetSuperclass", "IsAssignableFrom", "ToReflectedField",
    "Throw", "ThrowNew", "ExceptionOccurred", "ExceptionDescribe", "ExceptionClear",
    "FatalError", "PushLocalFrame", "PopLocalFrame",
    "NewGlobalRef", "DeleteGlobalRef", "DeleteLocalRef", "IsSameObject",
    "NewLocalRef", "EnsureLocalCapacity",
    "AllocObject", "NewObject", "NewObjectV", "NewObjectA",
    "GetObjectClass", "IsInstanceOf", "GetMethodID",
    "CallObjectMethod", "CallObjectMethodV", "CallObjectMethodA",
    "CallBooleanMethod", "CallBooleanMethodV", "CallBooleanMethodA",
    "CallByteMethod", "CallByteMethodV", "CallByteMethodA",
    "CallCharMethod", "CallCharMethodV", "CallCharMethodA",
    "CallShortMethod", "CallShortMethodV", "CallShortMethodA",
    "CallIntMethod", "CallIntMethodV", "CallIntMethodA",
    "CallLongMethod", "CallLongMethodV", "CallLongMethodA",
    "CallFloatMethod", "CallFloatMethodV", "CallFloatMethodA",
    "CallDoubleMethod", "CallDoubleMethodV", "CallDoubleMethodA",
    "CallVoidMethod", "CallVoidMethodV", "CallVoidMethodA",
    "CallNonvirtualObjectMethod", "CallNonvirtualObjectMethodV", "CallNonvirtualObjectMethodA",
    "CallNonvirtualBooleanMethod", "CallNonvirtualBooleanMethodV", "CallNonvirtualBooleanMethodA",
    "CallNonvirtualByteMethod", "CallNonvirtualByteMethodV", "CallNonvirtualByteMethodA",
    "CallNonvirtualCharMethod", "CallNonvirtualCharMethodV", "CallNonvirtualCharMethodA",
    "CallNonvirtualShortMethod", "CallNonvirtualShortMethodV", "CallNonvirtualShortMethodA",
    "CallNonvirtualIntMethod", "CallNonvirtualIntMethodV", "CallNonvirtualIntMethodA",
    "CallNonvirtualLongMethod", "CallNonvirtualLongMethodV", "CallNonvirtualLongMethodA",
    "CallNonvirtualFloatMethod", "CallNonvirtualFloatMethodV", "CallNonvirtualFloatMethodA",
    "CallNonvirtualDoubleMethod", "CallNonvirtualDoubleMethodV", "CallNonvirtualDoubleMethodA",
    "CallNonvirtualVoidMethod", "CallNonvirtualVoidMethodV", "CallNonvirtualVoidMethodA",
    "GetFieldID",
    "GetObjectField", "GetBooleanField", "GetByteField", "GetCharField", "GetShortField",
    "GetIntField", "GetLongField", "GetFloatField", "GetDoubleField",
    "SetObjectField", "SetBooleanField", "SetByteField", "SetCharField", "SetShortField",
    "SetIntField", "SetLongField", "SetFloatField", "SetDoubleField",
    "GetStaticMethodID",
    "CallStaticObjectMethod", "CallStaticObjectMethodV", "CallStaticObjectMethodA",
    "CallStaticBooleanMethod", "CallStaticBooleanMethodV", "CallStaticBooleanMethodA",
    "CallStaticByteMethod", "CallStaticByteMethodV", "CallStaticByteMethodA",
    "CallStaticCharMethod", "CallStaticCharMethodV", "CallStaticCharMethodA",
    "CallStaticShortMethod", "CallStaticShortMethodV", "CallStaticShortMethodA",
    "CallStaticIntMethod", "CallStaticIntMethodV", "CallStaticIntMethodA",
    "CallStaticLongMethod", "CallStaticLongMethodV", "CallStaticLongMethodA",
    "CallStaticFloatMethod", "CallStaticFloatMethodV", "CallStaticFloatMethodA",
    "CallStaticDoubleMethod", "CallStaticDoubleMethodV", "CallStaticDoubleMethodA",
    "CallStaticVoidMethod", "CallStaticVoidMethodV", "CallStaticVoidMethodA",
    "GetStaticFieldID",
    "GetStaticObjectField", "GetStaticBooleanField", "GetStaticByteField", "GetStaticCharField",
    "GetStaticShortField", "GetStaticIntField", "GetStaticLongField", "GetStaticFloatField",
    "GetStaticDoubleField",
    "SetStaticObjectField", "SetStaticBooleanField", "SetStaticByteField", "SetStaticCharField",
    "SetStaticShortField", "SetStaticIntField", "SetStaticLongField", "SetStaticFloatField",
    "SetStaticDoubleField",
    "NewString", "GetStringLength", "GetStringChars", "ReleaseStringChars",
    "NewStringUTF", "GetStringUTFLength", "GetStringUTFChars", "ReleaseStringUTFChars",
    "GetArrayLength",
    "NewObjectArray", "GetObjectArrayElement", "SetObjectArrayElement",
    "NewBooleanArray", "NewByteArray", "NewCharArray", "NewShortArray", "NewIntArray",
    "NewLongArray", "NewFloatArray", "NewDoubleArray",
    "GetBooleanArrayElements", "GetByteArrayElements", "GetCharArrayElements",
    "GetShortArrayElements", "GetIntArrayElements", "GetLongArrayElements",
    "GetFloatArrayElements", "GetDoubleArrayElements",
    "ReleaseBooleanArrayElements", "ReleaseByteArrayElements", "ReleaseCharArrayElements",
    "ReleaseShortArrayElements", "ReleaseIntArrayElements", "ReleaseLongArrayElements",
    "ReleaseFloatArrayElements", "ReleaseDoubleArrayElements",
    "GetBooleanArrayRegion", "GetByteArrayRegion", "GetCharArrayRegion", "GetShortArrayRegion",
    "GetIntArrayRegion", "GetLongArrayRegion", "GetFloatArrayRegion", "GetDoubleArrayRegion",
    "SetBooleanArrayRegion", "SetByteArrayRegion", "SetCharArrayRegion", "SetShortArrayRegion",
    "SetIntArrayRegion", "SetLongArrayRegion", "SetFloatArrayRegion", "SetDoubleArrayRegion",
    "RegisterNatives", "UnregisterNatives", "MonitorEnter", "MonitorExit", "GetJavaVM",
    "GetStringRegion", "GetStringUTFRegion",
    "GetPrimitiveArrayCritical", "ReleasePrimitiveArrayCritical",
    "GetStringCritical", "ReleaseStringCritical",
    "NewWeakGlobalRef", "DeleteWeakGlobalRef", "ExceptionCheck",
    "NewDirectByteBuffer", "GetDirectBufferAddress", "GetDirectBufferCapacity",
    "GetObjectRefType",
]  # 233 Eintraege

VM_FUNCS = ["reserved0", "reserved1", "reserved2", "DestroyJavaVM", "AttachCurrentThread",
            "DetachCurrentThread", "GetEnv", "AttachCurrentThreadAsDaemon"]

# Klassifikations-Muster (Smali-Body-Substrings) -> Kategorie
_CLASS_PATTERNS = [
    ("root", ("/system/xbin/su", "/system/bin/su", "/sbin/su", "magisk", "superuser",
              "Superuser.apk", "busybox", "/su/bin")),
    ("exec", ("Ljava/lang/Runtime;->exec", "Ljava/lang/ProcessBuilder;", "/system/bin/sh")),
    ("debug", ("Landroid/os/Debug;->isDebuggerConnected", "TracerPid", "waitForDebugger",
               "Landroid/os/Debug;->isDebuggerConnected()Z")),
    ("signature", ("GET_SIGNATURES", "GET_SIGNING_CERTIFICATES", "Landroid/content/pm/Signature;",
                   "getPackageInfo", "signatures")),
    ("frida", ("frida", "gum-js-loop", "gmain", "linjector", "27042", "re.frida", "gadget")),
    ("emulator", ("goldfish", "ranchu", "generic_x86", "vbox", "Genymotion",
                  "Landroid/os/Build;->FINGERPRINT", "ro.kernel.qemu", "sdk_gphone")),
    ("proc", ("/proc/self/", "/proc/", "/proc/net/tcp", "maps")),
    ("file-exists", ("Ljava/io/File;->exists", "Ljava/io/File;->canRead")),
    ("xposed", ("de/robv/android/xposed", "XposedBridge", "EdXposed", "LSPosed")),
]


class _JniState:
    __slots__ = ("handles", "next_handle", "calls", "natives", "classes", "max_calls",
                 "pending_exc", "exc_handle", "exc_events")

    def __init__(self):
        self.handles: Dict[int, dict] = {}   # id -> {kind, cls, name, sig, category, proposed, ret}
        self.next_handle = HANDLE_BASE
        self.calls: List[dict] = []          # geordnetes Call-Log
        self.natives: List[dict] = []        # RegisterNatives-Landkarte
        self.classes: Dict[int, str] = {}    # jclass-handle -> classname
        self.max_calls = 100000
        self.pending_exc: Optional[dict] = None  # {type, detail, handle} oder None (ART-Pending-Exception)
        self.exc_handle = 0                  # aktuelles jthrowable-Handle (0 == keins)
        self.exc_events: List[dict] = []     # Historie gesetzter/gecleareter Exceptions (Beobachtung)


class NativeJniEnvService:
    def __init__(self, publish: bool = True, app_base: Optional[str] = None):
        self.publish = publish
        self.app_base = app_base or ""
        if self.app_base and os.path.isdir(self.app_base):
            import glob as _glob
            self.smali_roots = sorted(d for d in _glob.glob(os.path.join(self.app_base, "smali*")) if os.path.isdir(d))
        else:
            self.smali_roots = []
        self.st = _JniState()
        self.scratch_next = SCRATCH
        self.overrides: Dict[str, int] = {}   # "cls->name(sig)" -> forced return
        self.watchlist = set()                # Kategorien, die pending markieren
        self.default_watch_categories = {"root", "debug", "signature", "frida", "emulator",
                                         "exec", "proc", "file-exists", "xposed"}

    # ================= Installation =================
    def install(self, eng, ffi, set_entry_reg: Optional[int] = 0) -> dict:
        """Baut JNIEnv+JavaVM im Emulator-Speicher, haengt alle Slots als FFI-Stubs ein.
        set_entry_reg: wenn nicht None, wird x[set_entry_reg] = ENV_OBJ gesetzt (Default x0)."""
        m = eng.cpu.m
        m.wb(ENV_OBJ, ENV_TABLE.to_bytes(8, "little"))
        for i, name in enumerate(JNI_FUNCS):
            stub = ffi.install_named_stub(eng, "JNIEnv::" + name)
            m.wb(ENV_TABLE + i * 8, stub.to_bytes(8, "little"))
            ffi.set_handler(eng, "JNIEnv::" + name, self._mk(name, "env"))
        m.wb(VM_OBJ, VM_TABLE.to_bytes(8, "little"))
        for i, name in enumerate(VM_FUNCS):
            stub = ffi.install_named_stub(eng, "JavaVM::" + name)
            m.wb(VM_TABLE + i * 8, stub.to_bytes(8, "little"))
            ffi.set_handler(eng, "JavaVM::" + name, self._mk(name, "vm"))
        if set_entry_reg is not None:
            eng.cpu.x[set_entry_reg] = ENV_OBJ
        eng._jni = self.st
        self.watchlist = set(self.default_watch_categories)
        return {"ok": True, "env": ENV_OBJ, "vm": VM_OBJ, "slots": len(JNI_FUNCS)}

    def _mk(self, name, kind):
        def h(cpu, ffi):
            return self._dispatch(cpu, name, kind)
        return h

    # ================= Hilfen: Speicher / Strings =================
    @staticmethod
    def _cstr(cpu, addr, maxn=512):
        if not addr:
            return ""
        out = bytearray()
        a = int(addr) & _M64
        for _ in range(maxn):
            b = cpu.m.rb(a, 1)
            if not b or b[0] == 0:
                break
            out.append(b[0])
            a += 1
        return out.decode("utf-8", "replace")

    def _alloc(self, cpu, data: bytes) -> int:
        a = self.scratch_next
        cpu.m.wb(a, bytes(data))
        self.scratch_next = (a + len(data) + 8) & ~0x7
        return a

    def _new_handle(self, kind, **kw) -> int:
        hid = self.st.next_handle
        self.st.next_handle += 0x10
        d = {"kind": kind}
        d.update(kw)
        self.st.handles[hid] = d
        return hid

    def _resolve_jclass_desc(self, clsh: int) -> Optional[str]:
        if not clsh:
            return None
        from core.java.runtime import _norm_jni_cls
        raw = self.st.classes.get(clsh)
        if not raw:
            hr = self.st.handles.get(clsh) or {}
            raw = hr.get("cls")
            if not raw and getattr(self, "java_runtime", None) is not None:
                po = (getattr(self.java_runtime, "_h2py", None) or {}).get(clsh)
                if po is not None and hasattr(po, "fields"):
                    raw = po.fields.get("descriptor") or po.fields.get("name")
        return _norm_jni_cls(raw) if raw else None

    # ================= JNI-Exception-Zustand (ART-treu) =================
    def _set_pending(self, kind: str, detail: str = "", handle: Optional[int] = None) -> int:
        """Setzt eine Pending-Exception (wie ART nach einem fehlgeschlagenen Lookup) und gibt das
        jthrowable-Handle zurueck. ExceptionCheck/Occurred spiegeln den Zustand bis ExceptionClear."""
        h = int(handle) if handle else self._new_handle("jthrowable", exc=kind, detail=detail)
        self.st.pending_exc = {"type": kind, "detail": detail, "handle": h}
        self.st.exc_handle = h
        self.st.exc_events.append({"set": kind, "detail": detail, "handle": hex(h)})
        return h

    def _clear_pending(self):
        if self.st.pending_exc is not None:
            self.st.exc_events.append({"clear": self.st.pending_exc.get("type")})
        self.st.pending_exc = None
        self.st.exc_handle = 0

    # ================= Smali-Resolver (Stufe 1) =================
    def _class_file(self, classname: str) -> Optional[str]:
        """classname in Slash-Form ('com/foo/Bar') -> .smali-Pfad oder None."""
        rel = classname.strip()
        if rel.startswith("L") and rel.endswith(";"):
            rel = rel[1:-1]
        rel = rel.replace(".", "/")
        for root in self.smali_roots:
            p = os.path.join(root, rel + ".smali")
            if os.path.isfile(p):
                return p
        return None

    def _method_body(self, classfile: str, name: str, sig: str):
        """Body-Zeilen der Methode name+sig im .smali oder None."""
        try:
            with open(classfile, encoding="utf-8", errors="replace") as f:
                txt = f.read()
        except Exception:
            return None
        pat = re.compile(r"^\.method\b.*?\b" + re.escape(name) + re.escape(sig) + r"\s*$",
                         re.MULTILINE)
        m = pat.search(txt)
        if not m:
            return None
        start = m.end()
        end = txt.find(".end method", start)
        body = txt[start:end if end >= 0 else len(txt)]
        return body

    # ================= Klassifikator + Evaluator (Stufe 2) =================
    @staticmethod
    def _ret_char(sig: str) -> str:
        i = sig.rfind(")")
        r = sig[i + 1:] if i >= 0 else "V"
        return r[0] if r else "V"

    def _classify(self, body: Optional[str]) -> Optional[str]:
        # Schritt 4g: RASP-Substring-Klassifikator (_CLASS_PATTERNS) ist abgeklemmt.
        return None

    def _trivial_eval(self, body: Optional[str], ret_char: str):
        """Einfache Bodies direkt auswerten: const vX, n; return vX  /  return-void. Sonst None."""
        if body is None:
            return None
        lines = [ln.strip() for ln in body.splitlines() if ln.strip()
                 and not ln.strip().startswith(("#", ".line", ".prologue", ".registers", ".locals",
                                                ".param", ".annotation", ".end"))]
        if not lines:
            return None
        if ret_char == "V" and lines and lines[-1].startswith("return-void"):
            return 0
        # Muster: ... const(/4|/16|-wide)? vR, LIT ; return(-wide)? vR
        m = re.match(r"return(?:-wide|-object)?\s+([vp]\d+)", lines[-1])
        if not m:
            return None
        reg = m.group(1)
        for ln in reversed(lines[:-1]):
            cm = re.match(r"const(?:/4|/16|/high16|-wide(?:/16|/high16|/32)?)?\s+" +
                          re.escape(reg) + r",\s*(-?0x[0-9a-fA-F]+|-?\d+)", ln)
            if cm:
                try:
                    return int(cm.group(1), 0) & _M64
                except Exception:
                    return None
            if reg in ln:  # Register wird anders geschrieben -> nicht trivial
                return None
        return None

    def _propose(self, ret_char: str, category: Optional[str], trivial):
        """Ehrlicher Vorschlag ohne RASP-'clean'-Faelschung."""
        if trivial is not None:
            return trivial, "trivial"
        return 0, "unresolved"

    # ================= Policy (nur explizite Debugger-Overrides) ==========
    def set_override(self, cls, name, sig, value):
        self.overrides["%s->%s%s" % (cls, name, sig)] = int(value) & _M64

    def _apply_policy(self, cls, name, sig, proposed, category):
        key = "%s->%s%s" % (cls, name, sig)
        if key in self.overrides:
            return self.overrides[key], True, False
        return 0, False, True

    def _extract_jni_args(self, cpu, ptypes: List[str], arg_reg0: int,
                          is_va: bool, is_arr: bool) -> list:
        """Extrahiert JNI-Argumente fuer Call*Method / MethodV / MethodA nach AAPCS64."""
        x = cpu.x
        out = []
        if is_arr:
            jval_ptr = int(x[arg_reg0]) & _M64
            for i, pt in enumerate(ptypes):
                slot = int(cpu.m.r64((jval_ptr + 8 * i) & _M64)) & _M64 if jval_ptr else 0
                if pt == "F":
                    out.append(struct.unpack("<f", struct.pack("<I", slot & 0xffffffff))[0])
                elif pt == "D":
                    out.append(struct.unpack("<d", struct.pack("<Q", slot & _M64))[0])
                else:
                    out.append(slot)
            return out
        if is_va:
            va_ptr = int(x[arg_reg0]) & _M64
            if not va_ptr:
                return [0.0 if pt in ("F", "D") else 0 for pt in ptypes]
            stack = int(cpu.m.r64(va_ptr)) & _M64
            gr_top = int(cpu.m.r64((va_ptr + 8) & _M64)) & _M64
            vr_top = int(cpu.m.r64((va_ptr + 16) & _M64)) & _M64
            gr_raw = int(cpu.m.r32((va_ptr + 24) & _M64))
            vr_raw = int(cpu.m.r32((va_ptr + 28) & _M64))
            gr_offs = gr_raw - 0x100000000 if (gr_raw & 0x80000000) else gr_raw
            vr_offs = vr_raw - 0x100000000 if (vr_raw & 0x80000000) else vr_raw
            for pt in ptypes:
                if pt in ("F", "D"):
                    if vr_offs < 0 and vr_offs + 16 <= 0:
                        addr = (vr_top + vr_offs) & _M64
                        vr_offs += 16
                    else:
                        vr_offs = 0
                        addr = stack
                        stack = (stack + 8) & _M64
                    if pt == "F":
                        out.append(struct.unpack("<f", struct.pack("<I", int(cpu.m.r32(addr)) & 0xffffffff))[0])
                    else:
                        out.append(struct.unpack("<d", struct.pack("<Q", int(cpu.m.r64(addr)) & _M64))[0])
                else:
                    if gr_offs < 0 and gr_offs + 8 <= 0:
                        addr = (gr_top + gr_offs) & _M64
                        gr_offs += 8
                    else:
                        gr_offs = 0
                        addr = stack
                        stack = (stack + 8) & _M64
                    out.append(int(cpu.m.r64(addr)) & _M64)
            cpu.m.w64(va_ptr, stack & _M64)
            cpu.m.w32((va_ptr + 24) & _M64, gr_offs & 0xffffffff)
            cpu.m.w32((va_ptr + 28) & _M64, vr_offs & 0xffffffff)
            return out
        gp_idx = arg_reg0
        fp_idx = 0
        stack_off = 0
        for pt in ptypes:
            if pt in ("F", "D"):
                nb = 4 if pt == "F" else 8
                if fp_idx < 8:
                    raw_b = cpu.vget(fp_idx, nb) if hasattr(cpu, "vget") else (b"\x00" * nb)
                    fp_idx += 1
                    out.append(struct.unpack("<f" if pt == "F" else "<d", raw_b)[0])
                else:
                    addr = (int(cpu.sp) + stack_off) & _M64
                    stack_off += 8
                    if pt == "F":
                        out.append(struct.unpack("<f", struct.pack("<I", int(cpu.m.r32(addr)) & 0xffffffff))[0])
                    else:
                        out.append(struct.unpack("<d", struct.pack("<Q", int(cpu.m.r64(addr)) & _M64))[0])
            else:
                if gp_idx < 8:
                    out.append(int(x[gp_idx]) & _M64)
                    gp_idx += 1
                else:
                    addr = (int(cpu.sp) + stack_off) & _M64
                    stack_off += 8
                    out.append(int(cpu.m.r64(addr)) & _M64)
        return out

    @staticmethod
    def _marshal_fp_ret(cpu, val, rchar: str) -> int:
        if rchar == "F":
            if isinstance(val, float):
                raw = struct.pack("<f", val)
                bits = int.from_bytes(raw, "little")
            else:
                bits = int(val or 0) & 0xffffffff
                raw = struct.pack("<I", bits)
            if hasattr(cpu, "vset"):
                cpu.vset(0, raw)
            return bits
        if rchar == "D":
            if isinstance(val, float):
                raw = struct.pack("<d", val)
                bits = int.from_bytes(raw, "little")
            else:
                bits = int(val or 0) & _M64
                raw = struct.pack("<Q", bits)
            if hasattr(cpu, "vset"):
                cpu.vset(0, raw)
            return bits
        return int(val or 0) & _M64

    # ================= Dispatcher =================
    def _log(self, entry):
        if len(self.st.calls) < self.st.max_calls:
            self.st.calls.append(entry)

    def _dispatch(self, cpu, name, kind):
        x = cpu.x
        ret = 0
        info = {"fn": name, "kind": kind}

        if kind == "vm":
            if name == "GetEnv":                       # (vm, void** penv, version) -> 0
                cpu.m.wb(int(x[1]) & _M64, ENV_OBJ.to_bytes(8, "little"))
                ret = 0
            elif name in ("AttachCurrentThread", "AttachCurrentThreadAsDaemon"):
                cpu.m.wb(int(x[1]) & _M64, ENV_OBJ.to_bytes(8, "little"))
                ret = 0
            else:
                ret = 0
            self._log({**info, "ret": ret})
            return ret & _M64

        # ---- env ----
        if name == "GetVersion":
            ret = 0x00010006
        elif name == "FindClass":
            cls = self._cstr(cpu, x[1])
            cf = self._class_file(cls)
            if not cls:
                self._set_pending("NoClassDefFoundError", "(empty name)")
                self._log({**info, "class": "", "resolved": False, "handle": "0x0", "null": True,
                           "exception": "NoClassDefFoundError", "name_ptr": hex(int(x[1]) & _M64),
                           "lr": hex(int(cpu.lr) & _M64), "x23": hex(int(x[23]) & _M64)})
                return 0
            # RASP/AOSP-konform: existenzpruefung fuer Xposed/Frida-Sonden & fehlende APK-Klassen
            rt = getattr(self, "java_runtime", None)
            vm_ref = getattr(rt, "vm", None) if rt is not None else None
            _probe_bad = any(tok in cls.lower() for tok in ("xposedbridge", "de/robv/android/xposed", "frida/gadget", "saurik/substrate"))
            _in_prov = False
            if not cf and vm_ref is not None and getattr(vm_ref, "class_provider", None) is not None:
                try:
                    _desc = cls if (cls.startswith("L") and cls.endswith(";")) else ("L" + cls.replace(".", "/") + ";")
                    _in_prov = bool(vm_ref.class_provider.get_class(_desc) or _desc in getattr(vm_ref, "registry", {}))
                except Exception:
                    _in_prov = False
            _std_ok = cls.startswith(("java/", "javax/", "android/", "androidx/", "dalvik/", "kotlin/", "kotlinx/", "com/android/", "org/json/", "["))
            if _probe_bad or ((self.app_base or (vm_ref is not None and getattr(vm_ref, "class_provider", None) is not None)) and not cf and not _in_prov and not _std_ok):
                self._set_pending("java/lang/ClassNotFoundException", cls)
                self._log({**info, "class": cls, "resolved": False, "handle": "0x0", "null": True,
                           "exception": "ClassNotFoundException", "name_ptr": hex(int(x[1]) & _M64),
                           "lr": hex(int(cpu.lr) & _M64), "x23": hex(int(x[23]) & _M64)})
                return 0
            hid = self._new_handle("jclass", cls=cls, file=cf)
            self.st.classes[hid] = cls
            ret = hid
            self._log({**info, "class": cls, "resolved": bool(cf or _in_prov), "handle": hex(hid),
                       "name_ptr": hex(int(x[1]) & _M64), "lr": hex(int(cpu.lr) & _M64),
                       "x23": hex(int(x[23]) & _M64)})
            return ret & _M64
        elif name in ("GetMethodID", "GetStaticMethodID"):
            clsh = int(x[1]) & _M64
            mname = self._cstr(cpu, x[2])
            sig = self._cstr(cpu, x[3])
            cls = self.st.classes.get(clsh) or (self.st.handles.get(clsh, {}) or {}).get("cls", "?")
            cf = self._class_file(cls) if cls and cls != "?" else None
            body = self._method_body(cf, mname, sig) if cf else None
            rchar = self._ret_char(sig)
            cat = self._classify(body)
            triv = self._trivial_eval(body, rchar)
            proposed, psrc = self._propose(rchar, cat, triv)
            hid = self._new_handle("jmethodID", cls=cls, name=mname, sig=sig, static=(name[3] == "S"),
                                   category=cat, proposed=proposed, propsrc=psrc, retchar=rchar,
                                   resolved=bool(body))
            ret = hid
            self._log({**info, "class": cls, "method": mname, "sig": sig, "category": cat,
                       "proposed": proposed, "propsrc": psrc, "resolved": bool(body),
                       "handle": hex(hid)})
            return ret & _M64
        elif name in ("GetFieldID", "GetStaticFieldID"):
            clsh = int(x[1]) & _M64
            fname = self._cstr(cpu, x[2])
            sig = self._cstr(cpu, x[3])
            cls = self.st.classes.get(clsh) or (self.st.handles.get(clsh, {}) or {}).get("cls", "?")
            hid = self._new_handle("jfieldID", cls=cls, name=fname, sig=sig)
            ret = hid
            self._log({**info, "class": cls, "field": fname, "sig": sig, "handle": hex(hid)})
            return ret & _M64
        elif name == "RegisterNatives":
            clsh = int(x[1]) & _M64
            arr = int(x[2]) & _M64
            cnt = int(x[3]) & 0xffffffff
            cls = self.st.classes.get(clsh) or (self.st.handles.get(clsh, {}) or {}).get("cls", "?")
            recs = []
            for i in range(min(cnt, 4096)):
                base = arr + i * 24
                np= int.from_bytes(cpu.m.rb(base, 8), "little")
                sp = int.from_bytes(cpu.m.rb(base + 8, 8), "little")
                fp = int.from_bytes(cpu.m.rb(base + 16, 8), "little")
                rec = {"class": cls, "name": self._cstr(cpu, np), "sig": self._cstr(cpu, sp),
                       "fnptr": hex(fp & _M64)}
                recs.append(rec)
                self.st.natives.append(rec)
            self._log({**info, "class": cls, "count": int(cnt), "registered": recs})
            return 0
        elif name.startswith("Call") and ("Method" in name):
            is_static = "Static" in name
            is_nonvirtual = "Nonvirtual" in name
            is_va = name.endswith("MethodV")
            is_arr = name.endswith("MethodA")
            if is_nonvirtual:
                obj_h = int(x[1]) & _M64
                clazz_h = int(x[2]) & _M64
                mid = int(x[3]) & _M64
                arg_reg0 = 4
                h = self.st.handles.get(mid, {})
                cls = (self.st.classes.get(clazz_h)
                       or (self.st.handles.get(clazz_h, {}) or {}).get("cls")
                       or h.get("cls", "?"))
            else:
                mid = int(x[2]) & _M64
                arg_reg0 = 3
                obj_h = (int(x[1]) & _M64) if not is_static else None
                h = self.st.handles.get(mid, {})
                cls = h.get("cls", "?")
            mname = h.get("name", "?"); sig = h.get("sig", "?")
            rchar = h.get("retchar") or (
                self._ret_char(sig) if sig and sig != "?"
                else ("F" if "Float" in name else ("D" if "Double" in name else "I"))
            )
            # --- J2: native->Java-Rueckruf, falls eine JavaRuntime eine registrierte Dalvik-Methode
            #     bereitstellt. Default-off (keine Runtime -> unveraenderter RASP-Policy-Pfad). ---
            rt = getattr(self, "java_runtime", None)
            target_cls = cls
            if not is_static and not is_nonvirtual and rt is not None and obj_h:
                oh = self.st.handles.get(obj_h) or {}
                ocls = oh.get("cls")
                if not ocls or ocls == "?":
                    py_obj = getattr(rt, "_h2py", {}).get(obj_h)
                    ocls = getattr(py_obj, "cls", None) or ("Ljava/lang/String;" if type(py_obj).__name__ == "JString" else None)
                if ocls and ocls != "?" and rt.has_method(ocls, mname, sig):
                    target_cls = ocls
            if (rt is not None and target_cls not in (None, "?") and mname not in (None, "?")
                    and sig not in (None, "?") and rt.has_method(target_cls, mname, sig)):
                try:
                    from core.java.runtime import sig_param_types
                    ptypes = sig_param_types(sig)
                    extracted = self._extract_jni_args(cpu, ptypes, arg_reg0, is_va, is_arr)
                    call_args = ([obj_h] + extracted) if not is_static else extracted
                    co = getattr(rt.call_from_native, "__code__", None)
                    if co is not None and "param_types" in getattr(co, "co_varnames", ()):
                        jret = rt.call_from_native(target_cls, mname, sig, call_args, is_static,
                                                   param_types=ptypes, ret_type=rchar,
                                                   nonvirtual=is_nonvirtual)
                    else:
                        jret = rt.call_from_native(target_cls, mname, sig, call_args, is_static)
                    jret_i = self._marshal_fp_ret(cpu, jret, rchar)
                    self._log({**info, "class": target_cls, "method": mname, "sig": sig,
                               "j2": True, "ret": jret_i})
                    return jret_i
                except Exception as e:
                    if e.__class__.__name__ == "DalvikException":
                        pl = getattr(e, "payload", None)
                        exc_c = getattr(pl, "cls", None) or "java/lang/RuntimeException"
                        self._set_pending(exc_c, str(e))
                        self._log({**info, "class": target_cls, "method": mname, "sig": sig,
                                   "j2": True, "j2_exc": repr(e), "pending": True})
                        return 0
                    self._log({**info, "class": target_cls, "method": mname, "sig": sig,
                               "j2_error": repr(e)})   # Fallthrough auf die RASP-Policy
            proposed = h.get("proposed", 0); cat = h.get("category")
            final, overridden, pending = self._apply_policy(cls, mname, sig, proposed, cat)
            if not overridden:
                # Schritt 4g: Ohne java_runtime und ohne manuellen Override keine RASP-'clean'-Antwort
                # vortaeuschen, sondern ehrliche JNI-Pending-Exception setzen.
                self._set_pending("java/lang/NoSuchMethodError", f"{cls}->{mname}{sig}")
                self._log({**info, "class": cls, "method": mname, "sig": sig, "category": None,
                           "proposed": 0, "final": 0, "overridden": False, "pending": True,
                           "unhandled_jni_call": True, "propsrc": "unresolved"})
                return 0
            ret_i = self._marshal_fp_ret(cpu, final, rchar)
            self._log({**info, "class": cls, "method": mname, "sig": sig, "category": cat,
                       "proposed": proposed, "final": final, "overridden": overridden,
                       "pending": pending})
            return ret_i & _M64
        elif name in ("AllocObject", "NewObject", "NewObjectV", "NewObjectA"):
            from core.java.objects import JObject
            from core.java.runtime import _norm_jni_cls, sig_param_types
            clsh = int(x[1]) & _M64
            raw_cls = self.st.classes.get(clsh) or (self.st.handles.get(clsh, {}) or {}).get("cls", "java/lang/Object")
            ncls = _norm_jni_cls(raw_cls)
            rt = getattr(self, "java_runtime", None)
            if rt is not None and getattr(rt, "vm", None) is not None and hasattr(rt.vm, "_maybe_clinit_apk"):
                rt.vm._maybe_clinit_apk(ncls)
            py_obj = JObject(ncls, {})
            obj_h = self._new_handle("jobject", cls=ncls, fields=py_obj.fields)
            if rt is not None and isinstance(getattr(rt, "_h2py", None), dict):
                rt._h2py[obj_h] = py_obj
            if name != "AllocObject" and rt is not None:
                mid = int(x[2]) & _M64
                mh = self.st.handles.get(mid, {})
                sig = mh.get("sig", "()V")
                ptypes = sig_param_types(sig) if sig and sig != "?" else []
                extracted = self._extract_jni_args(cpu, ptypes, 3, name == "NewObjectV", name == "NewObjectA")
                try:
                    rt.call_from_native(
                        ncls, "<init>", sig, [obj_h] + extracted, False,
                        param_types=ptypes, ret_type="V", nonvirtual=True,
                    )
                except Exception as e:
                    if e.__class__.__name__ == "DalvikException":
                        pl = getattr(e, "payload", None)
                        self._set_pending(getattr(pl, "cls", "java/lang/RuntimeException"), str(e))
                    self._log({**info, "class": ncls, "sig": sig, "j2_init_error": repr(e)})
            self._log({**info, "class": ncls, "handle": hex(obj_h)})
            return obj_h & _M64
        elif name == "ExceptionCheck":
            ret = 1 if self.st.pending_exc else 0
        elif name == "ExceptionOccurred":
            ret = self.st.exc_handle if self.st.pending_exc else 0
        elif name == "ExceptionClear":
            self._clear_pending()
            ret = 0
        elif name == "ExceptionDescribe":
            ret = 0  # ART loggt die Exception (ohne zu clearen); wir protokollieren nur
        elif name == "Throw":
            th = int(x[1]) & _M64
            hr = self.st.handles.get(th, {})
            ecls = hr.get("cls") or "Ljava/lang/RuntimeException;"
            detail = hr.get("msg") or ""
            self._set_pending(ecls, detail, handle=th or None)
            ret = 0
        elif name == "ThrowNew":
            clsh = int(x[1]) & _M64
            ecls = self.st.classes.get(clsh) or (self.st.handles.get(clsh, {}) or {}).get("cls") or "Ljava/lang/RuntimeException;"
            detail = self._cstr(cpu, x[2]) if x[2] else ""
            th = self._new_handle("jthrowable", cls=ecls, msg=detail)
            self._set_pending(ecls, detail, handle=th)
            ret = 0
        elif name == "PopLocalFrame":
            ret = int(x[1]) & _M64
        elif name == "GetJavaVM":                       # (env, JavaVM** vm) -> 0
            cpu.m.wb(int(x[1]) & _M64, VM_OBJ.to_bytes(8, "little"))
            ret = 0
        elif name == "GetObjectClass":
            oh = self.st.handles.get(int(x[1]) & _M64, {})
            ocls = oh.get("cls") or "?"
            if ocls == "?" and self.java_runtime is not None:
                po = getattr(self.java_runtime, "_h2py", {}).get(int(x[1]) & _M64)
                ocls = getattr(po, "cls", None) or ocls
            ret = self._new_handle("jclass", cls=ocls)
        elif name in ("NewGlobalRef", "NewLocalRef", "NewWeakGlobalRef"):
            ret = int(x[1]) & _M64 or self._new_handle("jobject")
        elif name == "NewString":
            ptr = int(x[1]) & _M64
            n = int(x[2]) & 0xffffffff
            raw16 = cpu.m.rb(ptr, n * 2) if ptr and n > 0 else b""
            s = raw16.decode("utf-16-le", errors="replace")
            ret = self._new_handle("jstring", text=s)
        elif name == "GetStringLength":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            ret = len(h.get("text", "") or "")
        elif name in ("GetStringChars", "GetStringCritical"):
            h = self.st.handles.get(int(x[1]) & _M64, {})
            data = (h.get("text", "") or "").encode("utf-16-le") + b"\x00\x00"
            ret = self._alloc(cpu, data)
            if x[2]:
                cpu.m.wb(int(x[2]) & _M64, (0).to_bytes(1, "little"))
        elif name == "GetStringRegion":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            txt = h.get("text", "") or ""
            start = max(0, int(x[2]) & 0xFFFFFFFF)
            ln = max(0, int(x[3]) & 0xFFFFFFFF)
            buf = int(x[4]) & _M64
            if buf and ln > 0:
                cpu.m.wb(buf, txt[start:start + ln].encode("utf-16-le", errors="replace"))
            ret = 0
        elif name == "GetStringUTFRegion":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            txt = h.get("text", "") or ""
            start = max(0, int(x[2]) & 0xFFFFFFFF)
            ln = max(0, int(x[3]) & 0xFFFFFFFF)
            buf = int(x[4]) & _M64
            if buf:
                cpu.m.wb(buf, txt[start:start + ln].encode("utf-8", errors="replace") + b"\x00")
            ret = 0
        elif name == "NewStringUTF":
            s = self._cstr(cpu, x[1])
            ret = self._new_handle("jstring", text=s)
        elif name == "GetStringUTFChars":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            data = (h.get("text", "") or "").encode("utf-8") + b"\x00"
            ret = self._alloc(cpu, data)
            if x[2]:
                cpu.m.wb(int(x[2]) & _M64, (0).to_bytes(1, "little"))  # isCopy=false
        elif name == "GetStringUTFLength":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            ret = len((h.get("text", "") or "").encode("utf-8"))
        elif name == "NewByteArray":
            n = int(x[1]) & 0xffffffff
            ret = self._new_handle("jbyteArray", eltype="B", data=bytearray(n), length=n)
        elif name in ("NewBooleanArray", "NewCharArray", "NewShortArray", "NewIntArray",
                      "NewLongArray", "NewFloatArray", "NewDoubleArray"):
            _et_map = {
                "NewBooleanArray": "Z", "NewCharArray": "C", "NewShortArray": "S",
                "NewIntArray": "I", "NewLongArray": "J", "NewFloatArray": "F",
                "NewDoubleArray": "D",
            }
            n = int(x[1]) & 0xffffffff
            ret = self._new_handle("jarray", eltype=_et_map[name], data=[0] * n, length=n)
        elif name == "NewObjectArray":
            n = int(x[1]) & 0xffffffff
            init_h = int(x[3]) & _M64
            ret = self._new_handle("jarray", eltype="Ljava/lang/Object;",
                                   data=[init_h] * n, length=n)
        elif name == "GetObjectArrayElement":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            idx = int(x[2]) & 0xffffffff
            d = h.get("data") or []
            ret = int(d[idx]) & _M64 if idx < len(d) else 0
        elif name == "SetObjectArrayElement":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            idx = int(x[2]) & 0xffffffff
            val_h = int(x[3]) & _M64
            d = h.get("data")
            if isinstance(d, list) and idx < len(d):
                d[idx] = val_h
            ret = 0
        elif name == "GetArrayLength":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            d = h.get("data")
            ret = len(d) if d is not None else int(h.get("length", 0))
        elif name == "GetByteArrayElements":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            d = h.get("data") or bytearray()
            ptr = self._alloc(cpu, bytes(d))
            h["elem_ptr"] = ptr
            if x[2]:
                cpu.m.wb(int(x[2]) & _M64, (0).to_bytes(1, "little"))  # isCopy=false
            ret = ptr
        elif name == "ReleaseByteArrayElements":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            d = h.get("data")
            mode = int(x[3]) & 0xffffffff
            ptr = int(x[2]) & _M64
            if d is not None and mode != 2 and ptr:      # 2 = JNI_ABORT
                h["data"] = bytearray(cpu.m.rb(ptr, len(d)))
            ret = 0
        elif name == "GetByteArrayRegion":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            d = h.get("data") or bytearray()
            start = int(x[2]) & 0xffffffff
            n = int(x[3]) & 0xffffffff
            buf = int(x[4]) & _M64
            if buf:
                cpu.m.wb(buf, bytes(d[start:start + n]))
            ret = 0
        elif name == "SetByteArrayRegion":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            d = h.get("data")
            if d is None:
                d = bytearray(); h["data"] = d
            start = int(x[2]) & 0xffffffff
            n = int(x[3]) & 0xffffffff
            buf = int(x[4]) & _M64
            if buf:
                chunk = cpu.m.rb(buf, n)
                if start + n > len(d):
                    d.extend(b"\x00" * (start + n - len(d)))
                d[start:start + n] = chunk
            ret = 0
        elif name == "GetPrimitiveArrayCritical":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            d = h.get("data")
            if isinstance(d, (bytes, bytearray)):
                raw = bytes(d)
            elif isinstance(d, list):
                kind = str(h.get("kind") or "")
                esz = 8 if any(t in kind for t in ("Long", "Double")) else (4 if any(t in kind for t in ("Int", "Float")) else (2 if any(t in kind for t in ("Short", "Char")) else 1))
                raw = b"".join(int(v & ((1 << (8 * esz)) - 1)).to_bytes(esz, "little") for v in d)
            else:
                raw = b""
            ptr = self._alloc(cpu, raw or b"\x00")
            h["crit_ptr"] = ptr
            h["elem_ptr"] = ptr
            if x[2]:
                cpu.m.wb(int(x[2]) & _M64, (0).to_bytes(1, "little"))
            ret = ptr
        elif name == "ReleasePrimitiveArrayCritical":
            h = self.st.handles.get(int(x[1]) & _M64, {})
            d = h.get("data")
            ptr = int(x[2]) & _M64
            mode = int(x[3]) & 0xffffffff
            if d is not None and mode != 2 and ptr:
                if isinstance(d, (bytes, bytearray)):
                    h["data"] = bytearray(cpu.m.rb(ptr, len(d)))
                elif isinstance(d, list):
                    kind = str(h.get("kind") or "")
                    esz = 8 if any(t in kind for t in ("Long", "Double")) else (4 if any(t in kind for t in ("Int", "Float")) else (2 if any(t in kind for t in ("Short", "Char")) else 1))
                    raw = cpu.m.rb(ptr, len(d) * esz)
                    h["data"] = [int.from_bytes(raw[k:k + esz], "little", signed=True) for k in range(0, len(raw), esz)]
            ret = 0
        elif name in ("GetIntArrayElements", "GetLongArrayElements", "GetBooleanArrayElements", "GetCharArrayElements", "GetShortArrayElements", "GetFloatArrayElements", "GetDoubleArrayElements"):
            import struct as _st
            esz = 8 if ("Long" in name or "Double" in name) else (4 if ("Int" in name or "Float" in name) else (2 if ("Char" in name or "Short" in name) else 1))
            h = self.st.handles.get(int(x[1]) & _M64, {})
            d = h.get("data") or []
            if "Float" in name:
                raw = b"".join(_st.pack("<f", float(v)) for v in d)
            elif "Double" in name:
                raw = b"".join(_st.pack("<d", float(v)) for v in d)
            else:
                raw = b"".join(int(v & ((1 << (8 * esz)) - 1)).to_bytes(esz, "little") for v in d)
            ptr = self._alloc(cpu, raw or b"\x00")
            h["elem_ptr"] = ptr
            if x[2]:
                cpu.m.wb(int(x[2]) & _M64, (0).to_bytes(1, "little"))
            ret = ptr
        elif name in ("ReleaseIntArrayElements", "ReleaseLongArrayElements", "ReleaseBooleanArrayElements", "ReleaseCharArrayElements", "ReleaseShortArrayElements", "ReleaseFloatArrayElements", "ReleaseDoubleArrayElements"):
            import struct as _st
            esz = 8 if ("Long" in name or "Double" in name) else (4 if ("Int" in name or "Float" in name) else (2 if ("Char" in name or "Short" in name) else 1))
            h = self.st.handles.get(int(x[1]) & _M64, {})
            d = h.get("data")
            mode = int(x[3]) & 0xffffffff
            ptr = int(x[2]) & _M64
            if isinstance(d, list) and mode != 2 and ptr:
                raw = cpu.m.rb(ptr, len(d) * esz)
                if "Float" in name:
                    h["data"] = [_st.unpack_from("<f", raw, k)[0] for k in range(0, len(raw), 4)]
                elif "Double" in name:
                    h["data"] = [_st.unpack_from("<d", raw, k)[0] for k in range(0, len(raw), 8)]
                else:
                    signed = not ("Boolean" in name or "Char" in name)
                    h["data"] = [int.from_bytes(raw[k:k + esz], "little", signed=signed)
                                 for k in range(0, len(raw), esz)]
            ret = 0
        elif name in ("GetIntArrayRegion", "GetLongArrayRegion", "GetBooleanArrayRegion", "GetCharArrayRegion", "GetShortArrayRegion", "GetFloatArrayRegion", "GetDoubleArrayRegion"):
            import struct as _st
            esz = 8 if ("Long" in name or "Double" in name) else (4 if ("Int" in name or "Float" in name) else (2 if ("Char" in name or "Short" in name) else 1))
            h = self.st.handles.get(int(x[1]) & _M64, {})
            d = h.get("data") or []
            start = int(x[2]) & 0xffffffff
            n = int(x[3]) & 0xffffffff
            buf = int(x[4]) & _M64
            if buf and n > 0:
                sl = d[start:start + n]
                if "Float" in name:
                    raw = b"".join(_st.pack("<f", float(v)) for v in sl)
                elif "Double" in name:
                    raw = b"".join(_st.pack("<d", float(v)) for v in sl)
                else:
                    raw = b"".join(int(v & ((1 << (8 * esz)) - 1)).to_bytes(esz, "little") for v in sl)
                cpu.m.wb(buf, raw)
            ret = 0
        elif name in ("SetIntArrayRegion", "SetLongArrayRegion", "SetBooleanArrayRegion", "SetCharArrayRegion", "SetShortArrayRegion", "SetFloatArrayRegion", "SetDoubleArrayRegion"):
            import struct as _st
            esz = 8 if ("Long" in name or "Double" in name) else (4 if ("Int" in name or "Float" in name) else (2 if ("Char" in name or "Short" in name) else 1))
            h = self.st.handles.get(int(x[1]) & _M64, {})
            d = h.get("data")
            if not isinstance(d, list):
                d = []; h["data"] = d
            start = int(x[2]) & 0xffffffff
            n = int(x[3]) & 0xffffffff
            buf = int(x[4]) & _M64
            if buf and n > 0:
                raw = cpu.m.rb(buf, n * esz)
                if "Float" in name:
                    vals = [_st.unpack_from("<f", raw, k)[0] for k in range(0, len(raw), 4)]
                elif "Double" in name:
                    vals = [_st.unpack_from("<d", raw, k)[0] for k in range(0, len(raw), 8)]
                else:
                    signed = not ("Boolean" in name or "Char" in name)
                    vals = [int.from_bytes(raw[k:k + esz], "little", signed=signed)
                            for k in range(0, len(raw), esz)]
                if start + n > len(d):
                    d.extend([0] * (start + n - len(d)))
                d[start:start + n] = vals
            ret = 0
        elif name == "GetSuperclass":
            c1 = self._resolve_jclass_desc(int(x[1]) & _M64)
            rt = getattr(self, "java_runtime", None)
            vm_ref = getattr(rt, "vm", None) if rt is not None else None
            if not c1 or c1 == "Ljava/lang/Object;" or vm_ref is None:
                ret = 0
            else:
                if hasattr(vm_ref, "_lazy_class"):
                    vm_ref._lazy_class(c1)
                sup = vm_ref._superclass(c1) if hasattr(vm_ref, "_superclass") else None
                if not sup:
                    sup = "Ljava/lang/Object;"
                hid = self._new_handle("jclass", cls=sup)
                self.st.classes[hid] = sup
                ret = hid
        elif name == "IsAssignableFrom":
            c1 = self._resolve_jclass_desc(int(x[1]) & _M64)
            c2 = self._resolve_jclass_desc(int(x[2]) & _M64)
            if not c1 or not c2:
                ret = 0
            elif c1 == c2 or c2 == "Ljava/lang/Object;":
                ret = 1
            else:
                rt = getattr(self, "java_runtime", None)
                vm_ref = getattr(rt, "vm", None) if rt is not None else None
                if vm_ref is not None:
                    if hasattr(vm_ref, "_lazy_class"):
                        vm_ref._lazy_class(c1)
                    if hasattr(vm_ref, "_is_subclass"):
                        ret = 1 if vm_ref._is_subclass(c1, c2) else 0
                    elif hasattr(vm_ref, "_implements_iface"):
                        ret = 1 if vm_ref._implements_iface(c1, c2) else 0
                    else:
                        ret = 0
                else:
                    ret = 0
        elif name == "IsSameObject":
            h1 = int(x[1]) & _M64
            h2 = int(x[2]) & _M64
            if h1 == h2:
                ret = 1
            elif h1 == 0 or h2 == 0:
                ret = 0
            else:
                rt = getattr(self, "java_runtime", None)
                h2py = getattr(rt, "_h2py", None) if rt is not None else None
                o1 = h2py.get(h1) if isinstance(h2py, dict) else None
                o2 = h2py.get(h2) if isinstance(h2py, dict) else None
                ret = 1 if (o1 is not None and o1 is o2) else 0
        elif name == "IsInstanceOf":
            oh = int(x[1]) & _M64
            ch = int(x[2]) & _M64
            if oh == 0:
                ret = 1
            else:
                from core.java.runtime import _norm_jni_cls
                from core.java.objects import JObject, JString
                raw_cls = self.st.classes.get(ch) or (self.st.handles.get(ch, {}) or {}).get("cls", "?")
                ncls = _norm_jni_cls(raw_cls)
                rt = getattr(self, "java_runtime", None)
                vm_ref = getattr(rt, "vm", None) if rt is not None else None
                po = (getattr(rt, "_h2py", None) or {}).get(oh) if rt is not None else None
                if po is None:
                    hr = self.st.handles.get(oh, {})
                    if hr.get("kind") == "jstring":
                        po = JString(hr.get("text", ""))
                    elif hr.get("cls"):
                        po = JObject(_norm_jni_cls(hr["cls"]), hr.get("fields"))
                if vm_ref is not None and po is not None and hasattr(vm_ref, "_instance_of"):
                    ret = 1 if vm_ref._instance_of(po, ncls) else 0
                else:
                    ret = 1 if (po is not None and getattr(po, "cls", None) == ncls) else 0
        elif name == "GetObjectRefType":
            oh = int(x[1]) & _M64
            ret = 1 if oh else 0
        elif name == "FromReflectedMethod":
            mh = int(x[1]) & _M64
            rt = getattr(self, "java_runtime", None)
            pm = (getattr(rt, "_h2py", None) or {}).get(mh) if rt is not None else None
            if pm is not None and hasattr(pm, "fields"):
                owner = pm.fields.get("owner")
                cls_d = (
                    owner.fields.get("descriptor") or owner.fields.get("name") or "java/lang/Object"
                    if hasattr(owner, "fields")
                    else "java/lang/Object"
                )
                mname = pm.fields.get("name", "")
                msig = pm.fields.get("sig", "()V")
                md_obj = pm.fields.get("_md")
                is_st = bool(getattr(md_obj, "static", False))
                ret = self._new_handle(
                    "jmethodID", cls=cls_d, name=mname, sig=msig,
                    static=is_st, retchar=self._ret_char(msig),
                )
            else:
                ret = self._new_handle("jmethodID", cls="?", name="?", sig="()V", static=False, retchar="V")
        elif name == "NewDirectByteBuffer":
            from core.java.objects import JObject
            addr = int(x[1]) & _M64
            cap = max(0, int(x[2]) & 0xFFFFFFFFFFFFFFFF)
            raw = bytearray(cpu.m.rb(addr, min(cap, 4 * 1024 * 1024))) if (addr and cap) else bytearray()
            bb = JObject("Ljava/nio/DirectByteBuffer;", {
                "buf": raw, "_buf": raw, "_direct_ptr": addr, "capacity": cap, "limit": cap, "position": 0,
            })
            ret = self._new_handle("jobject", cls="Ljava/nio/DirectByteBuffer;", fields=bb.fields)
            rt = getattr(self, "java_runtime", None)
            if rt is not None and isinstance(getattr(rt, "_h2py", None), dict):
                rt._h2py[ret] = bb
            dbs = getattr(self, "_direct_buffers", None)
            if not isinstance(dbs, dict):
                dbs = {}
                self._direct_buffers = dbs
            dbs[ret] = (bb, addr, min(cap, 4 * 1024 * 1024))
        elif name == "GetDirectBufferAddress":
            bh = int(x[1]) & _M64
            rt = getattr(self, "java_runtime", None)
            po = (getattr(rt, "_h2py", None) or {}).get(bh) if rt is not None else None
            if po is not None and hasattr(po, "fields"):
                ptr = int(po.fields.get("_direct_ptr") or 0) & _M64
                ba = po.fields.get("buf") or po.fields.get("_buf") or po.fields.get("data")
                if ba is None and hasattr(po.fields.get("hb"), "data"):
                    ba = bytes(int(b) & 0xFF for b in po.fields["hb"].data)
                if not ptr:
                    if ba is not None:
                        ptr = self._alloc(cpu, bytes(ba))
                        po.fields["_direct_ptr"] = ptr
                elif ba is not None:
                    try:
                        cpu.m.wb(ptr, bytes(ba))
                    except Exception:
                        pass
                if ptr:
                    dbs = getattr(self, "_direct_buffers", None)
                    if not isinstance(dbs, dict):
                        dbs = {}
                        self._direct_buffers = dbs
                    cap = int(po.fields.get("capacity") or (len(ba) if ba is not None else 0))
                    dbs[bh] = (po, ptr, min(cap, 4 * 1024 * 1024))
                ret = ptr
            else:
                ret = 0
        elif name == "GetDirectBufferCapacity":
            bh = int(x[1]) & _M64
            rt = getattr(self, "java_runtime", None)
            po = (getattr(rt, "_h2py", None) or {}).get(bh) if rt is not None else None
            if po is not None and hasattr(po, "fields"):
                ba = po.fields.get("buf") or po.fields.get("_buf") or po.fields.get("data")
                ret = int(po.fields["capacity"]) if "capacity" in po.fields else (len(ba) if ba is not None else -1)
            else:
                ret = -1
        elif name.endswith("Field") and (name.startswith("Get") or name.startswith("Set")):
            from core.java.runtime import _norm_jni_cls, _sx
            is_static_f = "Static" in name
            is_set = name.startswith("Set")
            target_h = int(x[1]) & _M64
            fid = int(x[2]) & _M64
            fh = self.st.handles.get(fid, {})
            fname = fh.get("name", "")
            fsig = fh.get("sig", "I")
            raw_fcls = fh.get("cls") or self.st.classes.get(target_h) or (self.st.handles.get(target_h, {}) or {}).get("cls", "java/lang/Object")
            fcls = _norm_jni_cls(raw_fcls)
            rt = getattr(self, "java_runtime", None)
            h2py = getattr(rt, "_h2py", None) if rt is not None else None
            th = self.st.handles.get(target_h) if target_h else None
            py_obj = h2py.get(target_h) if (isinstance(h2py, dict) and target_h) else None
            vm_ref = getattr(rt, "vm", None) if rt is not None else None
            pt0 = fsig[0] if fsig else "I"
            if is_set:
                vals = self._extract_jni_args(cpu, [fsig], 3, False, False)
                raw_v = vals[0] if vals else 0
                if pt0 in ("L", "["):
                    py_val = rt._to_py(raw_v, fsig) if rt is not None else (None if raw_v == 0 else raw_v)
                elif pt0 in ("F", "D"):
                    py_val = float(raw_v)
                elif pt0 == "Z":
                    py_val = 1 if (int(raw_v) & 0xFF) else 0
                elif pt0 == "B":
                    py_val = _sx(raw_v, 8)
                elif pt0 == "S":
                    py_val = _sx(raw_v, 16)
                elif pt0 == "C":
                    py_val = int(raw_v) & 0xFFFF
                elif pt0 == "I":
                    py_val = _sx(raw_v, 32)
                elif pt0 == "J":
                    py_val = _sx(raw_v, 64)
                else:
                    py_val = int(raw_v) & _M64
                if is_static_f:
                    if vm_ref is not None and hasattr(vm_ref, "_sput"):
                        vm_ref._sput(fcls, fname, py_val)
                    elif isinstance(th, dict):
                        th.setdefault("fields", {})[fname] = py_val
                else:
                    if py_obj is not None and hasattr(py_obj, "fields"):
                        py_obj.fields[fname] = py_val
                    if isinstance(th, dict):
                        th.setdefault("fields", {})[fname] = py_val
                ret = 0
            else:
                default_val = None if pt0 in ("L", "[") else (0.0 if pt0 in ("F", "D") else 0)
                if is_static_f:
                    if vm_ref is not None and hasattr(vm_ref, "_sget"):
                        py_val = vm_ref._sget(fcls, fname)
                        if pt0 in ("L", "[") and py_val == 0:
                            py_val = None
                    elif isinstance(th, dict):
                        py_val = (th.get("fields") or {}).get(fname, default_val)
                    else:
                        py_val = default_val
                else:
                    if py_obj is not None and hasattr(py_obj, "fields") and fname in py_obj.fields:
                        py_val = py_obj.fields[fname]
                    elif isinstance(th, dict):
                        py_val = (th.get("fields") or {}).get(fname, default_val)
                    else:
                        py_val = default_val
                if pt0 in ("F", "D"):
                    ret = self._marshal_fp_ret(cpu, py_val, pt0)
                elif rt is not None and hasattr(rt, "_to_jni"):
                    ret = int(rt._to_jni(py_val, pt0, cpu=cpu)) & _M64
                elif py_val is None:
                    ret = 0
                else:
                    ret = int(py_val) & _M64
        else:
            ret = 0  # generischer, protokollierter Default
        self._log({**info, "ret": ret})
        return ret & _M64

    # ================= Leser =================
    def get_calls(self):
        return list(self.st.calls)

    def get_natives(self):
        return list(self.st.natives)

    def summary(self):
        from collections import Counter
        cats = Counter(c.get("category") for c in self.st.calls if c.get("category"))
        fns = Counter(c.get("fn") for c in self.st.calls)
        return {"calls": len(self.st.calls), "natives": len(self.st.natives),
                "by_fn": dict(fns), "by_category": dict(cats),
                "exc_events": list(self.st.exc_events),
                "pending_exc": (self.st.pending_exc or {}).get("type")}

    def smali_of(self, cls, name, sig):
        """Fuer das GUI-Popup: Smali-Body + Klassifizierung + Vorschlag + Datei/Zeile."""
        cf = self._class_file(cls)
        body = self._method_body(cf, name, sig) if cf else None
        rchar = self._ret_char(sig)
        cat = self._classify(body)
        triv = self._trivial_eval(body, rchar)
        proposed, psrc = self._propose(rchar, cat, triv)
        return {"ok": bool(body), "file": cf, "class": cls, "name": name, "sig": sig,
                "category": cat, "proposed": proposed, "propsrc": psrc, "retchar": rchar,
                "body": body or ""}
