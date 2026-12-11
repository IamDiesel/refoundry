# -*- coding: utf-8 -*-
"""Block 10 Verification: ARM64 CPU/MRS/CRC32/LSE, Stripped ELF/APS2, JNI Re-Entrancy/ThrowNew/DirectBB, Libc PLT & RASP."""
from __future__ import annotations

import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.java.bridge import JavaToNativeBridge
from core.java.dalvik import DalvikException, DalvikVM, MethodDef
from core.java.objects import JObject
from core.java.runtime import VmBackedJavaRuntime
from core.native.arm64mini import CPU, Mem
from core.native.libc_stubs import install_libc_stubs, install_unicorn_leaf_trampolines
from core.native.loader import ElfImage
from core.native.vfs import VFS
from services.native_emu_service import NativeEmuService
from services.native_ffi_service import NativeFfiService
from services.native_jni_env_service import NativeJniEnvService
from services.native_os_service import NativeOsService


def test_arm64mini_mrs_fcmp_crc32_and_lse():
    m = Mem()
    c = CPU(m, {})
    c.tpidr_el0 = 0x6000000000
    c.n, c.z, c.c, c.vf = 1, 0, 1, 0
    # mrs x0, nzcv; mrs x1, dczid_el0; mov x2, #10; add x3, xzr, #20; stlr x2, [x4]
    m.wb(0x400000, struct.pack("<II", 0xD53B4200, 0xD53B0021))
    # Minimal direkte CPU-Ausfuehrung via asm strings/blocks nicht noetig fuer _step, aber ueber run_block testen:
    c.x[0] = 0
    c.x[4] = 0x500000
    m.w(0x500000, 10, 8)
    # Test CPU MRS & CRC32 & CAS direkt ueber arm64mini._exec via asm helpers:
    c._neon("fmov", ["s0", "#1.5"], "fmov s0, #1.5", 4)
    c._neon("fmov", ["s1", "#2.5"], "fmov s1, #2.5", 4)
    c._neon("fcmp", ["s0", "s1"], "fcmp s0, s1", 4)
    assert c.n == 1 and c.z == 0
    # Test MRS nzcv, crc32b & cas
    c.n, c.z, c.c, c.vf = 1, 0, 1, 0
    c.x[0] = 0
    c.x[1] = 0xFFFFFFFF
    c.x[2] = 10  # matches mem[0x500000] == 10 for CAS
    c.x[4] = 0x500000
    c.m.wb(0x410000, struct.pack("<IIII", 0xD53B4200, 0x1AC24020, 0xC8A27C81, 0xD65F03C0))  # mrs x0, nzcv; crc32b w0,w1,w2; cas x2,x1,[x4]; ret
    r_crc = c.run(0x410000, (), maxins=20)
    assert r_crc != 0
    assert c.m.r(0x500000, 8) == 0xFFFFFFFF
    c.m.wb(0x420000, struct.pack("<II", 0xD53B4200, 0xD65F03C0))
    r_nzcv = c.run(0x420000, (), maxins=20)
    assert (r_nzcv >> 28) & 0xF == 0b1010


def test_stripped_elf_pt_dynamic_symbol_parsing():
    # Minimaler 64-bit AArch64 ELF ohne Section Headers (e_shoff == 0), mit PT_LOAD + PT_DYNAMIC
    # PT_LOAD @ offset 0, vaddr 0, filesz 0x400; PT_DYNAMIC @ offset 0x200
    dynstr = b"\x00JNI_OnLoad\x00"
    sym0 = struct.pack("<IBBHQQ", 0, 0, 0, 0, 0, 0)
    sym1 = struct.pack("<IBBHQQ", 1, 0x12, 0, 1, 0x1234, 16)
    dynsym = sym0 + sym1
    dt_hash = struct.pack("<II", 1, 2) + b"\x00" * 12

    dyn_entries = struct.pack(
        "<qQqQqQqQqQqQ",
        5, 0x280,     # DT_STRTAB
        10, len(dynstr),  # DT_STRSZ
        6, 0x2A0,     # DT_SYMTAB
        11, 24,       # DT_SYMENT
        4, 0x2E0,     # DT_HASH (nchain=2)
        0, 0,         # DT_NULL
    )
    buf = bytearray(0x400)
    # Elf64_Ehdr (e_shoff=0, e_phoff=64, e_phentsize=56, e_phnum=2)
    ehdr = struct.pack(
        "<16sHHIQQQIHHHHHH",
        b"\x7fELF\x02\x01\x01" + b"\x00" * 9,
        3, 183, 1, 0, 64, 0, 0, 64, 56, 2, 64, 0, 0,
    )
    ph_load = struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, 0x400, 0x400, 0x1000)
    ph_dyn = struct.pack("<IIQQQQQQ", 2, 6, 0x180, 0x180, 0x180, len(dyn_entries), len(dyn_entries), 8)
    buf[0:64] = ehdr
    buf[64:120] = ph_load
    buf[120:176] = ph_dyn
    buf[0x180:0x180 + len(dyn_entries)] = dyn_entries
    buf[0x280:0x280 + len(dynstr)] = dynstr
    buf[0x2A0:0x2A0 + len(dynsym)] = dynsym
    buf[0x2E0:0x2E0 + len(dt_hash)] = dt_hash

    img = ElfImage.parse(bytes(buf))
    assert "JNI_OnLoad" in img.dynsyms
    assert img.dynsyms["JNI_OnLoad"].value == 0x1234


@pytest.mark.parametrize("backend", ["arm64mini", "unicorn"])
def test_jni_throw_directbb_findclass_libc_plt_and_rasp(backend):
    svc = NativeEmuService(publish=False)
    eng = svc.new_engine(backend=backend)
    ffi = NativeFfiService(publish=False)
    jni = NativeJniEnvService(publish=False)
    jni.install(eng, ffi)
    os_svc = NativeOsService(publish=False)
    os_svc.attach_env(eng)
    os_svc.install(eng)
    install_libc_stubs(eng, ffi)
    if backend == "unicorn":
        install_unicorn_leaf_trampolines(eng, ffi)
        # Condvar signal/broadcast duerfen NICHT per Trampolin ret0 ueberschrieben werden!
        sa = ffi.stub_of(eng, "pthread_cond_signal")
        assert not sa or sa in eng.cpu.stub

    vm = DalvikVM()
    rt = VmBackedJavaRuntime(vm, jni)
    jni.java_runtime = rt
    bridge = JavaToNativeBridge(eng, jni, svc, vm=vm)

    # 1) RASP-Sonde FindClass("de/robv/android/xposed/XposedBridge") -> NULL + ClassNotFoundException
    p_xp = 0x510000
    eng.mem.map(p_xp, 0x1000)
    eng.mem.write(p_xp, b"de/robv/android/xposed/XposedBridge\x00")
    fc_addr = ffi.stub_of(eng, "JNIEnv::FindClass")
    assert eng.run_function(fc_addr, (0x66000000, p_xp), maxins=5000) == 0
    assert jni.st.pending_exc is not None
    jni._clear_pending()

    # 2) DirectByteBuffer bidirektionaler Sync
    bb = JObject("Ljava/nio/DirectByteBuffer;", {"buf": bytearray(b"ABCD"), "_buf": bytearray(b"ABCD"), "capacity": 4})
    bh = jni._new_handle("jobject", cls=bb.cls, fields=bb.fields)
    rt._h2py[bh] = bb
    gdb_addr = ffi.stub_of(eng, "JNIEnv::GetDirectBufferAddress")
    dptr = eng.run_function(gdb_addr, (0x66000000, bh), maxins=5000)
    assert dptr > 0
    assert eng.mem.read(dptr, 4) == b"ABCD"
    eng.mem.write(dptr, b"WXYZ")
    bridge._apply_writebacks([])
    assert bytes(bb.fields["buf"]) == b"WXYZ"

    # 3) ThrowNew in JNI -> propagiert nach call_native als DalvikException
    eng.mem.write(0x510100, b"java/lang/IllegalStateException\x00")
    eng.mem.write(0x510140, b"boom-from-jni\x00")
    jcls = eng.run_function(fc_addr, (0x66000000, 0x510100), maxins=5000)
    tnew_addr = ffi.stub_of(eng, "JNIEnv::ThrowNew")
    with pytest.raises(DalvikException) as ei:
        eng.run_function(tnew_addr, (0x66000000, jcls, 0x510140), maxins=5000)
        bridge.call_native(ffi.stub_of(eng, "JNIEnv::GetVersion"), args=(), ret="int")
    assert "IllegalStateException" in str(ei.value)

    # 4) System-Properties & /proc RASP-Realismus
    p_nm = 0x510200
    p_dst = 0x510300
    eng.mem.write(p_nm, b"ro.hardware\x00")
    sp_addr = ffi.install_named_stub(eng, "__system_property_get")
    eng.run_function(sp_addr, (p_nm, p_dst), maxins=5000)
    assert eng.mem.read(p_dst, 6) == b"caiman"

    vt = VFS()
    assert vt.lookup("/proc/self/exe", follow=False).target == "/system/bin/app_process64"
    assert vt.lookup("/proc/self/fd") is not None
    assert vt.lookup("/proc/self/task") is not None

    # 5) Libc PLT socket/fopen & linked socketpair
    sock_fn = ffi.install_named_stub(eng, "socket")
    spair_fn = ffi.install_named_stub(eng, "socketpair")
    send_fn = ffi.install_named_stub(eng, "send")
    recv_fn = ffi.install_named_stub(eng, "recv")
    assert sock_fn and spair_fn and send_fn and recv_fn
    sv_ptr = 0x510400
    assert eng.run_function(spair_fn, (1, 1, 0, sv_ptr), maxins=5000) == 0
    fd0, fd1 = struct.unpack("<ii", bytes(eng.mem.read(sv_ptr, 8)))
    eng.mem.write(0x510500, b"PING")
    assert eng.run_function(send_fn, (fd0, 0x510500, 4, 0), maxins=5000) == 4
    assert eng.run_function(recv_fn, (fd1, 0x510600, 4, 0), maxins=5000) == 4
    assert bytes(eng.mem.read(0x510600, 4)) == b"PING"
    # Leeres socketpair-recv -> POSIX -1 mit errno == EAGAIN (11)
    got_empty = eng.run_function(recv_fn, (fd1, 0x510600, 4, 0), maxins=5000)
    assert got_empty == ((-1) & ((1 << 64) - 1))
    errno_ptr = eng.run_function(ffi.install_named_stub(eng, "__errno"), (), maxins=5000)
    assert struct.unpack("<i", bytes(eng.mem.read(errno_ptr, 4)))[0] == 11
