# -*- coding: utf-8 -*-
"""Step 5b Backend-Differenztests: ``arm64mini`` vs. ``unicorn``.

Prueft bit-exakte Gleichheit aller Register (``x0..x30``, ``sp``, ``pc``,
``nzcv``, ``v0..v31``, ``tpidr_el0``) und aller geschriebenen 4-KiB-Speicherseiten
auf synthetischen Kerneln, echten APK-Libraries (``libnative-lib.so`` und
``libmmkv.so``), Mid-Block-Breakpoints + ``step_insn()`` sowie reentranten
JNI-Ketten ``Java -> Native -> Java -> Native`` (``depth >= 2``) mit
``JString``- und ``jbyteArray``-Marshalling/Writeback.
"""
from __future__ import annotations

import pathlib
import struct
import pytest

from core.native import iface
from core.native.engine_arm64 import Arm64Engine
from core.native.loader import ElfImage
from services.native_emu_service import NativeEmuService


_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
LIBNATIVE_PATH = _REPO_ROOT / "source/com.deviceapp/base_unpacked_apktool/lib/arm64-v8a/libnative-lib.so"
LIBMMKV_PATH = _REPO_ROOT / "source/com.deviceapp/base_unpacked_apktool/lib/arm64-v8a/libmmkv.so"

_SP_INIT = 0x7FF00000
_CODE_BASE = 0x400000
_DATA_BASE = 0x500000


def _capture_cpu_state(eng: Arm64Engine) -> dict:
    c = eng.cpu
    return {
        "x": [int(c.rd(f"x{i}")) & ((1 << 64) - 1) for i in range(31)],
        "sp": int(c.sp) & ((1 << 64) - 1),
        "pc": int(getattr(c, "pc", 0) or 0) & ((1 << 64) - 1),
        "nzcv": (int(c.n), int(c.z), int(c.c), int(c.vf)),
        "tpidr_el0": int(getattr(c, "tpidr_el0", 0) or 0) & ((1 << 64) - 1),
        "v": [bytes(v[:16]) for v in c.v],
    }


def _assert_zero_diff(eng_a: Arm64Engine, eng_u: Arm64Engine, *, check_insns: bool = True, label: str = ""):
    sa = _capture_cpu_state(eng_a)
    su = _capture_cpu_state(eng_u)
    assert sa == su, f"[{label}] Registerabweichung: arm64mini={sa} vs unicorn={su}"
    if check_insns:
        assert int(eng_a.cpu.insn_count) == int(eng_u.cpu.insn_count), (
            f"[{label}] insn_count diff: arm64mini={eng_a.cpu.insn_count} vs unicorn={eng_u.cpu.insn_count}"
        )
    # Vergleiche alle geschriebenen/dirty 4-KiB-Seiten + von Data-Pages gelesene Seiten
    dirty_all = sorted(set(eng_a.dirty_pages()) | set(eng_u.dirty_pages()))
    assert dirty_all, f"[{label}] Mindestens eine geschriebene/initialisierte Seite erwartet"
    for pg in dirty_all:
        if pg >= 0xDEAD0000 or (0x7A000000 <= pg < 0x7A010000):
            # STUB_BASE (0x7A000000) traegt bei Unicorn BRK #1 Trampolin-Opcodes (Umgebung)
            continue
        ba = eng_a.mem.read(pg, 0x1000)
        bu = eng_u.mem.read(pg, 0x1000)
        assert ba == bu, f"[{label}] Speicherabweichung auf Seite 0x{pg:x}"


def _make_pair() -> tuple[Arm64Engine, Arm64Engine]:
    from core.native.libc_stubs import ensure_tls_page
    eng_a = Arm64Engine(backend="arm64mini", count_insns=True)
    eng_u = Arm64Engine(backend="unicorn", count_insns=True)
    eng_u.enable_write_tracking(True)
    for eng in (eng_a, eng_u):
        eng.mem.map(0x7FE00000, 0x200000, iface.PERM_RW)
        eng.cpu.sp = _SP_INIT
        eng.mem.map(_DATA_BASE, 0x10000, iface.PERM_RW)
        ensure_tls_page(eng)
    return eng_a, eng_u


def test_single_backend_per_run_and_validation():
    with pytest.raises(ValueError):
        Arm64Engine(backend="auto")
    with pytest.raises(ValueError):
        Arm64Engine(backend="mixed")
    svc = NativeEmuService(publish=False)
    e1 = svc.new_engine(backend="arm64mini")
    e2 = svc.new_engine(backend="unicorn")
    assert e1.backend == "arm64mini"
    assert e2.backend == "unicorn"


def test_synthetic_alu_flags_atomics_tls_neon_aes_zero_diff():
    # Sequenz aus ALU + Flags + Atomic LDAXR/STLXR + TLS + FP + NEON + AES + Memory Stores
    insns = [
        # ALU64 + Flags
        0xD2824680,  # mov x0, #0x1234
        0xB1002001,  # adds x1, x0, #8
        0xEB010002,  # subs x2, x0, x1        (N=1, C=0 borrow)
        0x9A9F3043,  # csel x3, x2, xzr, lo
        0x9B017C04,  # mul x4, x0, x1
        0x9AC00885,  # udiv x5, x4, x0
        0xD3443CA6,  # lsr x6, x5, #4
        # TLS + Memory + Atomic ldaxr/stlxr
        0xD53BD047,  # mrs x7, tpidr_el0
        0xF9000107,  # str x7, [x8]
        0xC85FFD09,  # ldaxr x9, [x8]
        0x9100052A,  # add x10, x9, #1
        0xC80BFD0A,  # stlxr w11, x10, [x8]
        # FP + NEON + ARMv8 AES
        0x1E204000,  # fmov w0 -> s0? nein, wir setzen v0..v3 vorab -> fadd d2, d0, d1
        0x1E612802,  # fadd d2, d0, d1
        0x1E600843,  # fmul d3, d2, d0
        0x4E284801,  # aese v1.16b, v0.16b
        0x4E286821,  # aesmc v1.16b, v1.16b
        0x4E285843,  # aesd v3.16b, v2.16b
        0x4E287863,  # aesimc v3.16b, v2.16b
        0x3D800501,  # str q1, [x8, #0x10]
        0x3D800903,  # str q3, [x8, #0x20]
        0xAA0A03E0,  # mov x0, x10
        0xD65F03C0,  # ret
    ]
    # Note: 0x1E204000 ist fmov s0, s0 (Harmlos); ersetze mit `add x12, x8, #0x40` + `str w11, [x12]`
    insns[12] = 0x9101010C  # add x12, x8, #0x40
    blob = b"".join(struct.pack("<I", w) for w in insns)

    eng_a, eng_u = _make_pair()
    seed_d0 = struct.pack("<d", 3.5) + struct.pack("<d", 1.25)
    seed_d1 = struct.pack("<d", 2.25) + struct.pack("<d", 0.5)
    for eng in (eng_a, eng_u):
        eng.load_blob(_CODE_BASE, blob, iface.PERM_RX)
        eng.cpu.tpidr_el0 = 0x60_0000_1230
        eng.cpu.x[8] = _DATA_BASE
        eng.cpu.vset(0, seed_d0)
        eng.cpu.vset(1, seed_d1)
        eng.cpu.vset(2, b"\x10\x11\x12\x13\x14\x15\x16\x17\x18\x19\x1a\x1b\x1c\x1d\x1e\x1f")

    ret_a = eng_a.run_function(_CODE_BASE, ())
    ret_u = eng_u.run_function(_CODE_BASE, ())
    assert ret_a == ret_u == 0x60_0000_1231
    _assert_zero_diff(eng_a, eng_u, check_insns=True, label="synthetic_kernel")


def test_real_apk_libnative_and_libmmkv_zero_diff():
    assert LIBNATIVE_PATH.is_file(), f"Fehlt: {LIBNATIVE_PATH}"
    assert LIBMMKV_PATH.is_file(), f"Fehlt: {LIBMMKV_PATH}"

    img_n = ElfImage.parse(LIBNATIVE_PATH.read_bytes())
    img_m = ElfImage.parse(LIBMMKV_PATH.read_bytes())

    # 1) libnative-lib.so: AES_init_ctx_iv + AES_CBC_encrypt_buffer + AES_CBC_decrypt_buffer
    from core.native.libc_stubs import install_libc_stubs
    from services.native_ffi_service import NativeFfiService
    bias_n = 0x70_0000_0000
    eng_a, eng_u = _make_pair()
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    plain = b"DeviceApp-ARM64-Diff-Payload-01234"  # 32 Bytes
    results = []
    for eng in (eng_a, eng_u):
        ffi = NativeFfiService(publish=False)
        ffi.install_syscall_hook(eng)
        install_libc_stubs(eng, ffi)
        eng.load_image(img_n, load_bias=bias_n)
        eng.apply_relocations(img_n, load_bias=bias_n)
        ffi.wire_imports(eng, img_n, load_bias=bias_n)
        ctx_ptr = _DATA_BASE
        key_ptr = _DATA_BASE + 0x200
        iv_ptr = _DATA_BASE + 0x240
        buf_ptr = _DATA_BASE + 0x300
        eng.mem.write(key_ptr, key)
        eng.mem.write(iv_ptr, iv)
        eng.mem.write(buf_ptr, plain)
        init_iv = bias_n + img_n.dynsyms["AES_init_ctx_iv"].value
        cbc_enc = bias_n + img_n.dynsyms["AES_CBC_encrypt_buffer"].value
        cbc_dec = bias_n + img_n.dynsyms["AES_CBC_decrypt_buffer"].value
        eng.run_function(init_iv, (ctx_ptr, key_ptr, iv_ptr))
        eng.run_function(cbc_enc, (ctx_ptr, buf_ptr, len(plain)))
        ct = eng.mem.read(buf_ptr, len(plain))
        eng.run_function(init_iv, (ctx_ptr, key_ptr, iv_ptr))
        eng.run_function(cbc_dec, (ctx_ptr, buf_ptr, len(plain)))
        pt_out = eng.mem.read(buf_ptr, len(plain))
        assert pt_out == plain
        results.append(ct)
    assert results[0] == results[1] and results[0] != plain
    _assert_zero_diff(eng_a, eng_u, check_insns=True, label="libnative_aes_cbc")

    # 2) libmmkv.so: _ZNSt6__ndk112__next_primeEm + openssl_aes_armv8_encrypt
    bias_m = 0x71_0000_0000
    eng_ma, eng_mu = _make_pair()
    fips_pt = bytes.fromhex("00112233445566778899aabbccddeeff")
    fips_key = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    expected_fips_ct = bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")
    next_prime = bias_m + img_m.dynsyms["_ZNSt6__ndk112__next_primeEm"].value
    set_key = bias_m + img_m.dynsyms["openssl_aes_armv8_set_encrypt_key"].value
    aes_enc = bias_m + img_m.dynsyms["openssl_aes_armv8_encrypt"].value
    for eng in (eng_ma, eng_mu):
        eng.load_image(img_m, load_bias=bias_m)
        eng.apply_relocations(img_m, load_bias=bias_m)
        p = eng.run_function(next_prime, (100_000,))
        assert p == 100003
        eng.mem.write(_DATA_BASE + 0x100, fips_key)
        eng.mem.write(_DATA_BASE + 0x200, fips_pt)
        eng.run_function(set_key, (_DATA_BASE + 0x100, 128, _DATA_BASE + 0x400))
        eng.run_function(aes_enc, (_DATA_BASE + 0x200, _DATA_BASE + 0x300, _DATA_BASE + 0x400))
        assert eng.mem.read(_DATA_BASE + 0x300, 16) == expected_fips_ct
    _assert_zero_diff(eng_ma, eng_mu, check_insns=True, label="libmmkv_prime_aes")


def test_mid_block_breakpoints_step_insn_and_resume_zero_diff():
    # Ein einzelner sequentieller Basisblock aus 7 Instruktionen ohne Zwischenspruenge
    insns = [
        0x91000400,  # +0x00: add x0, x0, #1
        0x91000800,  # +0x04: add x0, x0, #2
        0x91001000,  # +0x08: add x0, x0, #4   <- Mid-Block BP #1
        0x91002000,  # +0x0c: add x0, x0, #8   <- Mid-Block BP #2 (direkt danach!)
        0x91004000,  # +0x10: add x0, x0, #16
        0xF9000020,  # +0x14: str x0, [x1]
        0xD65F03C0,  # +0x18: ret
    ]
    blob = b"".join(struct.pack("<I", w) for w in insns)
    svc = NativeEmuService(publish=False)
    eng_a, eng_u = _make_pair()
    for eng in (eng_a, eng_u):
        eng.load_blob(_CODE_BASE, blob, iface.PERM_RX)
        # Warm-JIT vor dem Setzen der Breakpoints (prueft TB-Invalidierung auf beiden!)
        assert eng.run_function(_CODE_BASE, (0, _DATA_BASE)) == 31

    bp1 = _CODE_BASE + 0x08
    bp2 = _CODE_BASE + 0x0C
    for eng in (eng_a, eng_u):
        eng.cpu.insn_count = 0
        r1 = svc.run_with_breaks(eng, _CODE_BASE, args=(100, _DATA_BASE), breakpoints=[bp1, bp2])
        assert r1["ok"] and r1["paused"] and r1["bp"] == bp1
        assert r1["pc"] == bp1 and r1["x"][0] == 103
    _assert_zero_diff(eng_a, eng_u, check_insns=True, label="mid_block_bp1")

    # Expliziter Einzel-Instruktionsschritt am ersten BP -> landet exakt auf bp2
    for eng in (eng_a, eng_u):
        st = svc.step_insn(eng)
        assert st["ok"] and not st["done"] and st["pc"] == bp2 and st["x"][0] == 107
    _assert_zero_diff(eng_a, eng_u, check_insns=True, label="step_insn_count1")

    # Jetzt nochmal neu mit resume(breakpoints=[bp2]) ab bp1 (step_insn in resume faengt bp2 ab!)
    for eng in (eng_a, eng_u):
        eng.cpu.insn_count = 0
        r1 = svc.run_with_breaks(eng, _CODE_BASE, args=(100, _DATA_BASE), breakpoints=[bp1])
        assert r1["bp"] == bp1
        r2 = svc.resume(eng, breakpoints=[bp2])
        assert r2["ok"] and r2["paused"] and r2["bp"] == bp2 and r2["x"][0] == 107
    _assert_zero_diff(eng_a, eng_u, check_insns=True, label="resume_to_adjacent_midblock_bp2")

    for eng in (eng_a, eng_u):
        r3 = svc.resume(eng, breakpoints=[])
        assert r3["ok"] and not r3["paused"] and r3["done"] and r3["ret"] == 131
        assert int.from_bytes(eng.mem.read(_DATA_BASE, 8), "little") == 131
    _assert_zero_diff(eng_a, eng_u, check_insns=True, label="mid_block_final")


def test_reentrant_jni_java_native_java_native_and_writeback_diff():
    from core.java.dalvik import DalvikVM, MethodDef
    from core.java.native_link import NativeMethodTable, install_native_link
    from core.java.objects import JArray, JObject, JString
    from core.java.runtime import VmBackedJavaRuntime
    from services.native_ffi_service import NativeFfiService
    from services.native_jni_env_service import JNI_FUNCS, NativeJniEnvService

    def _idx(fn_name: str) -> int:
        return JNI_FUNCS.index(fn_name) * 8

    def _run_scenario(backend: str):
        from core.java.smali import load_into
        svc = NativeEmuService(publish=False)
        eng = svc.new_engine(backend=backend, count_insns=True)
        ffi = NativeFfiService(publish=False)
        jni = NativeJniEnvService(publish=False)
        jni.install(eng, ffi)
        eng.mem.map(0x7FE00000, 0x200000, iface.PERM_RW)
        eng.cpu.sp = _SP_INIT

        vm = DalvikVM()
        tbl = NativeMethodTable()
        install_native_link(vm, eng, jni, table=tbl, emu=svc)
        jni.java_runtime = VmBackedJavaRuntime(vm, jni)

        load_into(vm, """
.class public Lcom/diff/Harness;
.super Ljava/lang/Object;
.method public static javaCallback(IF)I
    .locals 1
    invoke-static {p0, p1}, Lcom/diff/Harness;->nativeLeafMul(IF)I
    move-result v0
    return v0
.end method
""")

        # Native Ebene 2: x0=env, x1=cls, x2=int, s0=float -> return int + int(s0)
        leaf_insns = [
            0x1E380009,  # fcvtzs w9, s0
            0x0B090040,  # add w0, w2, w9
            0xD65F03C0,  # ret
        ]
        leaf_va = _CODE_BASE + 0x100
        eng.load_blob(leaf_va, b"".join(struct.pack("<I", w) for w in leaf_insns), iface.PERM_RX)
        depths_seen = []
        eng.set_probe(leaf_va, lambda _cpu: depths_seen.append(int(getattr(eng, "_run_depth", 0) or 0)))
        tbl.register("Lcom/diff/Harness;", "nativeLeafMul", "(IF)I", leaf_va, ret="int", static=True)

        # Native Ebene 1: outerProcess(JNIEnv*, jclass, jstring, jbyteArray) -> jstring
        # 1) Save callee-saved x19..x24 & stack, FindClass + GetStaticMethodID + CallStaticIntMethod
        # 2) XOR first byte of jbyteArray with w24 result and ReleaseByteArrayElements
        # 3) Return NewStringUTF("diff-ok")
        class_name_va = _DATA_BASE + 0x100
        meth_name_va = _DATA_BASE + 0x140
        sig_str_va = _DATA_BASE + 0x180
        ret_str_va = _DATA_BASE + 0x1C0
        eng.mem.write(class_name_va, b"com/diff/Harness\x00")
        eng.mem.write(meth_name_va, b"javaCallback\x00")
        eng.mem.write(sig_str_va, b"(IF)I\x00")
        eng.mem.write(ret_str_va, b"diff-ok\x00")

        def _mov64(reg: int, val: int):
            return [
                0xD2800000 | reg | ((val & 0xFFFF) << 5),
                0xF2A00000 | reg | (((val >> 16) & 0xFFFF) << 5),
                0xF2C00000 | reg | (((val >> 32) & 0xFFFF) << 5),
                0xF2E00000 | reg | (((val >> 48) & 0xFFFF) << 5),
            ]

        def _ldr_slot(dst: int, slot_off: int):
            # ldr x9, [x19]; ldr dst, [x9, #slot_off]  (slot_off <= 0xfff)
            return [
                0xF9400269,
                0xF9400120 | dst | (((slot_off // 8) & 0xFFF) << 10),
            ]

        p_insns = [
            0xD10103FF,  # sub sp, sp, #0x40
            0xA9007BFD,  # stp x29, x30, [sp]
            0xA90153F3,  # stp x19, x20, [sp, #0x10]
            0xA9025BF5,  # stp x21, x22, [sp, #0x20]
            0xA90363F7,  # stp x23, x24, [sp, #0x30]
            0xAA0003F3,  # mov x19, x0 (env)
            0xAA0203F4,  # mov x20, x2 (jstring)
            0xAA0303F5,  # mov x21, x3 (jbyteArray)
            # FindClass(env, "com/diff/Harness")
            0xAA1303E0,  # mov x0, x19
            *_mov64(1, class_name_va),
            *_ldr_slot(9, _idx("FindClass")),
            0xD63F0120,  # blr x9
            0xAA0003F6,  # mov x22, x0 (jclass)
            # GetStaticMethodID(env, cls, "javaCallback", "(IF)I")
            0xAA1303E0,  # mov x0, x19
            0xAA1603E1,  # mov x1, x22
            *_mov64(2, meth_name_va),
            *_mov64(3, sig_str_va),
            *_ldr_slot(9, _idx("GetStaticMethodID")),
            0xD63F0120,  # blr x9
            0xAA0003F7,  # mov x23, x0 (jmethodID)
            # CallStaticIntMethod(env, cls, mid, x3=7, d0=3.5? wait CallStaticIntMethodA!)
            # Verwende jvalue[2] auf stack [sp+0x38? no, use DATA_BASE+0x200]
            # jvalue[0].i = 7, jvalue[1].f = 3.25
        ]
        jvals_va = _DATA_BASE + 0x200
        eng.mem.write(jvals_va, struct.pack("<IIfI", 7, 0, 3.25, 0))
        p_insns += [
            0xAA1303E0,  # mov x0, x19
            0xAA1603E1,  # mov x1, x22
            0xAA1703E2,  # mov x2, x23
            *_mov64(3, jvals_va),
            *_ldr_slot(9, _idx("CallStaticIntMethodA")),
            0xD63F0120,  # blr x9
            0xAA0003F8,  # mov x24, x0  (= 7 + int(3.25) = 10)
            # GetByteArrayElements(env, arr, NULL)
            0xAA1303E0,
            0xAA1503E1,
            0xD2800002,  # mov x2, #0
            *_ldr_slot(9, _idx("GetByteArrayElements")),
            0xD63F0120,  # blr x9
            0xAA0003FA,  # mov x26 -> wait x26 wasn't saved, use x22 (done with cls)
            0xAA0003F6,  # mov x22, x0 (buf_ptr)
            # buf[0] ^= x24
            0x394002C9,  # ldrb w9, [x22]
            0x4A180129,  # eor w9, w9, w24
            0x390002C9,  # strb w9, [x22]
            # ReleaseByteArrayElements(env, arr, buf, 0)
            0xAA1303E0,
            0xAA1503E1,
            0xAA1603E2,
            0xD2800003,  # mov x3, #0
            *_ldr_slot(9, _idx("ReleaseByteArrayElements")),
            0xD63F0120,  # blr x9
            # NewStringUTF(env, "diff-ok")
            0xAA1303E0,
            *_mov64(1, ret_str_va),
            *_ldr_slot(9, _idx("NewStringUTF")),
            0xD63F0120,  # blr x9
            # epilogue
            0xA94363F7,
            0xA9425BF5,
            0xA94153F3,
            0xA9407BFD,
            0x910103FF,
            0xD65F03C0,
        ]
        # Note x22 used as buf_ptr safely; replace 0xAA0003FA dummy line
        p_insns = [w for w in p_insns if w != 0xAA0003FA]
        outer_va = _CODE_BASE + 0x200
        eng.load_blob(outer_va, b"".join(struct.pack("<I", w) for w in p_insns), iface.PERM_RX)
        tbl.register(
            "Lcom/diff/Harness;",
            "outerProcess",
            "(Ljava/lang/String;[B)Ljava/lang/String;",
            outer_va,
            ret="jref",
            static=True,
        )
        vm.register(
            MethodDef("Lcom/diff/Harness;", "outerProcess",
                      "(Ljava/lang/String;[B)Ljava/lang/String;",
                      [], 2, 2, static=True, is_native=True)
        )

        # Call via DalvikVM + NativeLinkRuntime!
        arr = JArray("B", [0x41, 0x42, 0x43])
        out = vm.invoke(
            "Lcom/diff/Harness;",
            "outerProcess",
            "(Ljava/lang/String;[B)Ljava/lang/String;",
            [JString("hello"), arr],
        )
        return out, list(arr.data), list(depths_seen), int(jni.java_runtime.calls_native_to_java)

    res_a = _run_scenario("arm64mini")
    res_u = _run_scenario("unicorn")
    assert res_a == res_u
    out, arr_after, depths, c_n2j = res_a
    assert out == JString("diff-ok")
    assert arr_after == [0x41 ^ 10, 0x42, 0x43]
    assert depths == [2] and c_n2j == 1
