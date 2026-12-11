# -*- coding: utf-8 -*-
"""Step 5c Pflicht-Test: In-RAM Hermes Bytecode (HBC) Debugger ohne Host-Bundle-Open."""
from __future__ import annotations

import builtins
import hashlib
import io
import pathlib
import struct

import pytest

from core.java.fusion_autoload import run_init_funcs
from core.java.seam_config import SeamConfig
from core.native.engine_arm64 import Arm64Engine
from core.native.hermes_hbc_debug import HBC_MAGIC_BYTES, HermesHbcDebugger
from core.native.libc_stubs import ensure_tls_page, install_libc_stubs
from core.native.linker import get_linker
from core.native.loader import ElfImage
from services.native_emu_service import NativeEmuService
from services.native_ffi_service import NativeFfiService
from services.native_os_service import NativeOsService

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
_LIBCPP = _REPO_ROOT / "source/com.deviceapp/base_unpacked_apktool/lib/arm64-v8a/libc++_shared.so"
_LIBHERMES = _REPO_ROOT / "source/com.deviceapp/base_unpacked_apktool/lib/arm64-v8a/libhermes.so"


def _emit_ret_const(mem, va: int, val: int) -> None:
    ins = [
        0xD2800000 | ((val & 0xFFFF) << 5),
        0xF2A00000 | (((val >> 16) & 0xFFFF) << 5),
        0xF2C00000 | (((val >> 32) & 0xFFFF) << 5),
        0xF2E00000 | (((val >> 48) & 0xFFFF) << 5),
        0xD65F03C0,
    ]
    mem.wb(va, b"".join(struct.pack("<I", w) for w in ins))


def _eval_buffer(eng: Arm64Engine, svc: NativeEmuService, rt_ptr: int, eval_fn: int, data_va: int, data_len: int):
    sc = svc.alloc(eng, 0x1000)
    eng.mem.m.protect(sc & ~0xFFF, 0x1000, 7)
    eng.mem.m.wb(sc, struct.pack("<I", 0xD65F03C0))
    _emit_ret_const(eng.mem.m, sc + 32, data_len)
    _emit_ret_const(eng.mem.m, sc + 64, data_va)
    bvt = svc.alloc(eng, 64)
    eng.mem.m.w64(bvt + 0, sc)
    eng.mem.m.w64(bvt + 8, sc)
    eng.mem.m.w64(bvt + 16, sc + 32)
    eng.mem.m.w64(bvt + 24, sc + 64)
    bo = svc.alloc(eng, 32)
    eng.mem.m.w64(bo, bvt)
    ct = svc.alloc(eng, 32)
    eng.mem.m.w64(ct + 8, 10000)
    eng.mem.m.w64(ct + 16, 10000)
    sptr = svc.alloc(eng, 16)
    eng.mem.m.w64(sptr + 0, bo)
    eng.mem.m.w64(sptr + 8, ct)
    url = svc.alloc(eng, 32)
    eng.mem.m.wb(url, bytes([8 << 1]) + b"ram.hbc\x00" + b"\x00" * 16)
    res_val = svc.alloc(eng, 32)
    eng.cpu.x[8] = res_val
    return svc.run(eng, eval_fn, [rt_ptr, sptr, url], maxins=30_000_000, max_wall_s=20.0)


def _build_minimal_hbc_v96() -> bytes:
    """Baut ein minimales gueltiges HBC-v96-Modul (global -> targetFn(42.5, 'hello_hbc', true))."""
    strings = ["global", "targetFn", "hello_hbc"]
    str_blob = b"".join(s.encode("latin1") for s in strings)
    ss_entries = []
    pos = 0
    for s in strings:
        w = (0 & 1) | ((pos & 0x7FFFFF) << 1) | ((len(s) & 0xFF) << 24)
        ss_entries.append(struct.pack("<I", w))
        pos += len(s)

    # F[0] global: CreateEnvironment r1; CreateClosure r1, r1, 1; LoadConstUndefined r2;
    #   Mov r6, r2 (this); LoadConstDouble r5, 42.5; LoadConstString r4, str#2; LoadConstTrue r3;
    #   Call4 r0, r1, r6, r5, r4, r3; Ret r0
    bc0 = bytearray()
    bc0 += bytes([0x32, 0x01])                         # CreateEnvironment r1
    bc0 += bytes([0x64, 0x01, 0x01]) + struct.pack("<H", 1)  # CreateClosure r1, r1, fid=1
    bc0 += bytes([0x76, 0x06])                         # LoadConstUndefined r6 (this)
    bc0 += bytes([0x70, 0x05]) + struct.pack("<d", 42.5)     # LoadConstDouble r5, 42.5
    bc0 += bytes([0x73, 0x04]) + struct.pack("<H", 2)  # LoadConstString r4, 'hello_hbc'
    bc0 += bytes([0x78, 0x03])                         # LoadConstTrue r3
    # Call3(dst, callee, a0, a1, a2) -> Call4(dst, callee, arg0, arg1, arg2, arg3)
    bc0 += bytes([0x54, 0x00, 0x01, 0x06, 0x05, 0x04])  # wait: Call4 = 0x55 or Call r0, r1, 4:
    # Mit Call (0x4f): Call r0, r1, 4 (this + 3 args in r_top..r_top-3? Wait: in Hermes Call(dst, callee, argc):
    # args liegen ab callee/frameReg! Sicherer: Call4(0x55, dst=r0, callee=r1, this=r6, a0=r5, a1=r4, a2=r3)
    bc0 = bytearray()
    bc0 += bytes([0x32, 0x01])
    bc0 += bytes([0x64, 0x01, 0x01]) + struct.pack("<H", 1)
    bc0 += bytes([0x76, 0x06])
    bc0 += bytes([0x70, 0x05]) + struct.pack("<d", 42.5)
    bc0 += bytes([0x73, 0x04]) + struct.pack("<H", 2)
    bc0 += bytes([0x78, 0x03])
    bc0 += bytes([0x55, 0x00, 0x01, 0x06, 0x05, 0x04, 0x03])  # Call4(r0, r1, r6, r5, r4, r3)
    bc0 += bytes([0x5C, 0x00])                         # Ret r0

    # F[1] targetFn(n, s, b): LoadParam r0, 1; Ret r0
    bc1 = bytes([0x6C, 0x00, 0x01, 0x5C, 0x00])

    # Offsets berechnen: 128 Header + 2*16 FuncHdr + 1*4 StringKind + 0 Id + 3*4 SmallStr + len(str_blob)
    off_sk = 128 + 32
    off_ss = off_sk + 4
    off_sb = off_ss + len(strings) * 4
    off_bc0 = (off_sb + len(str_blob) + 3) & ~3
    off_bc1 = off_bc0 + len(bc0)
    off_dbg = (off_bc1 + len(bc1) + 3) & ~3
    total_len = off_dbg + 28 + 20  # 28B leere DebugInfo + 20B SHA1-Footer

    # StringKind: 3x String (kind=0)
    sk_word = struct.pack("<I", len(strings) & 0x7FFFFFFF)
    hdr = bytearray(128)
    hdr[0:8] = HBC_MAGIC_BYTES
    struct.pack_into("<I", hdr, 8, 96)
    struct.pack_into(
        "<8I",
        hdr,
        32,
        total_len,    # fileLength
        0,            # globalCodeIndex
        2,            # functionCount
        1,            # stringKindCount
        0,            # identifierCount
        len(strings), # stringCount
        0,            # overflowStringCount
        len(str_blob),
    )
    struct.pack_into("<I", hdr, 104, off_dbg)  # debugInfoOffset (u32[26])

    def _fh(off: int, params: int, sz: int, name_id: int, frame: int, env_sz: int = 0) -> bytes:
        w0 = (off & 0x01FFFFFF) | ((params & 0x7F) << 25)
        w1 = (sz & 0x7FFF) | ((name_id & 0x1FFFF) << 15)
        w2 = off_dbg | ((frame & 0x7F) << 25)
        w3 = (env_sz & 0xFF) | (0x06 << 24)  # prohibitInvoke=ProhibitNone(2) | strictMode(4)
        return struct.pack("<4I", w0, w1, w2, w3)

    fh0 = _fh(off_bc0, 1, len(bc0), 0, 24, 1)
    fh1 = _fh(off_bc1, 4, len(bc1), 1, 12, 0)

    out = bytearray(total_len)
    out[0:128] = hdr
    out[128:144] = fh0
    out[144:160] = fh1
    out[off_sk:off_sk + 4] = sk_word
    out[off_ss:off_sb] = b"".join(ss_entries)
    out[off_sb:off_sb + len(str_blob)] = str_blob
    out[off_bc0:off_bc0 + len(bc0)] = bc0
    out[off_bc1:off_bc1 + len(bc1)] = bc1
    out[total_len - 20:] = hashlib.sha1(out[:-20]).digest()
    return bytes(out)


def _boot_hermes_unicorn():
    eng = Arm64Engine(backend="unicorn", count_insns=True)
    svc = NativeEmuService(publish=False)
    ffi = NativeFfiService(publish=False)
    ffi.install_syscall_hook(eng)
    install_libc_stubs(eng, ffi)
    os_svc = NativeOsService(publish=False)
    os_svc.attach_env(eng)
    os_svc.install(eng)
    ensure_tls_page(eng)

    lnk = get_linker(eng)
    for name, fpath in (("libc++_shared.so", _LIBCPP), ("libhermes.so", _LIBHERMES)):
        img = ElfImage.parse(fpath.read_bytes())
        mod = lnk.load_module(svc, eng, img, name=name, path=f"/data/app/lib/arm64/{name}", apply_relocs=True, ffi=ffi)
        ffi.wire_imports(eng, img, load_bias=mod.load_bias, symbol_resolver=lnk.resolve_symbol)
        run_init_funcs(svc, eng, img, maxins=2_000_000, max_wall_s=5.0, load_bias=mod.load_bias)

    hmod = lnk.find_by_name("libhermes.so")
    hb = hmod.load_bias
    img_h = hmod.image
    cfg_fn = hb + img_h.dynsyms["_ZN8facebook6hermes27hardenedHermesRuntimeConfigEv"].value
    make_fn = hb + img_h.dynsyms["_ZN8facebook6hermes17makeHermesRuntimeERKN6hermes2vm13RuntimeConfigE"].value
    cfg_buf = svc.alloc(eng, 512)
    svc.alloc(eng, 64)
    eng.cpu.x[8] = cfg_buf
    svc.run(eng, cfg_fn, [], maxins=500_000)
    rt_out = svc.alloc(eng, 32)
    eng.cpu.x[8] = rt_out
    svc.run(eng, make_fn, [cfg_buf], maxins=5_000_000, max_wall_s=15.0)
    rt_ptr = eng.mem.m.r64(rt_out)
    vt = eng.mem.m.r64(rt_ptr)
    eval_fn = eng.mem.m.r64(vt + 0x10)
    return eng, svc, rt_ptr, eval_fn


def test_seam_config_carries_arm64_backend():
    cfg = SeamConfig.from_profile("faithful")
    assert cfg.arm64_backend == "arm64mini"
    cfg.arm64_backend = "unicorn"
    rt = SeamConfig.from_dict(cfg.to_dict())
    assert rt.arm64_backend == "unicorn"


def test_step5c_hermes_in_ram_debugger_no_host_bundle_open(monkeypatch):
    if not (_LIBCPP.is_file() and _LIBHERMES.is_file()):
        pytest.skip("libhermes.so / libc++_shared.so fehlen unter source/com.deviceapp")

    eng, svc, rt_ptr, eval_fn = _boot_hermes_unicorn()

    # Minimales HBC-v96-Modul rein im Emulator-RAM ablegen (keine Host-Datei!)
    raw_hbc = _build_minimal_hbc_v96()
    hbc_va = svc.alloc(eng, len(raw_hbc) + 64)
    eng.mem.m.wb(hbc_va, raw_hbc)

    # Ab Beginn der Debug-Sitzung darf KEIN Host-open() auf .bundle/.hbc erfolgen
    orig_open = builtins.open
    opened_bundles = []

    def _guarded_open(file, *args, **kwargs):
        p_str = str(file)
        if p_str.endswith(".bundle") or p_str.endswith(".hbc"):
            opened_bundles.append(p_str)
            raise AssertionError(f"Verbotener Host-Dateizugriff auf Bundle: {p_str}")
        return orig_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _guarded_open)
    monkeypatch.setattr(io, "open", _guarded_open)

    dbg = HermesHbcDebugger(eng)
    mods = dbg.discover_in_ram()
    bases = {m.base_va: m for m in mods}
    assert hbc_va in bases
    assert bases[hbc_va].origin == "ram_buffer"
    assert len(bases) >= 2  # In-RAM HBC-Buffer + libhermes InternalBytecode (.rodata)

    # Disassembly des Ziels (func_id=1: targetFn)
    dis = dbg.disassemble_function(hbc_va, 1)
    assert len(dis) >= 2
    assert dis[0]["bc_offset"] == 0
    assert dis[0]["mnemonic"] == "LoadParam"

    # Breakpoint per 1-Byte-UC_HOOK_MEM_READ am Eintritt (bc_offset == 0)
    bp = dbg.set_function_breakpoint(hbc_va, 1)
    assert bp.entry_va == hbc_va + bases[hbc_va].functions[1].offset

    before_insns = int(eng.cpu.insn_count)
    rr = _eval_buffer(eng, svc, rt_ptr, eval_fn, hbc_va, len(raw_hbc))
    assert eng.cpu.stopped is True
    assert str(eng.cpu.stop_reason or "").startswith("hermes_bp:targetFn@")
    assert int(eng.cpu.insn_count) > before_insns

    snap = dbg.last_stop_snapshot
    assert snap is not None
    assert snap["bc_offset"] == 0
    assert snap["func_name"] == "targetFn"
    assert len(snap["disassembly"]) >= 2
    assert len(snap["callstack"]) >= 2

    top = snap["callstack"][0]
    assert top["func_name"] == "targetFn"
    assert top["bc_offset"] == 0
    args = top["args"]
    assert len(args) == 3
    assert args[0]["kind"] == "number" and args[0]["value"] == pytest.approx(42.5)
    assert args[1]["kind"] == "string" and args[1]["value"] == "hello_hbc"
    assert args[2]["kind"] == "boolean" and args[2]["value"] is True

    # Zusatzpruefung Case A: JS-Quellcode mit Promise + InternalBytecode.hbc (valuePromise)
    dbg.clear_all_breakpoints()
    eng.cpu.stopped = False
    eng.cpu.stop_reason = None
    ib_mods = [m for m in mods if m.origin == "elf_rodata" and m.function_count >= 50]
    assert len(ib_mods) == 1
    vp_fn = next(f for f in ib_mods[0].functions if f.name == "valuePromise")
    dbg.set_function_breakpoint(ib_mods[0].base_va, vp_fn.func_id, one_shot=True)

    js = b"function appEntry(n, s, b){ return Promise.resolve(n); } appEntry(123.5, 'js_src_ok', false);"
    js_va = svc.alloc(eng, len(js) + 16)
    eng.mem.m.wb(js_va, js + b"\x00")
    _eval_buffer(eng, svc, rt_ptr, eval_fn, js_va, len(js))
    snap2 = dbg.last_stop_snapshot
    assert snap2 is not None and snap2["func_name"] == "valuePromise"
    app_frames = [f for f in snap2["callstack"] if len(f["args"]) == 3]
    assert len(app_frames) >= 1
    f_args = app_frames[0]["args"]
    assert f_args[0]["kind"] == "number" and f_args[0]["value"] == pytest.approx(123.5)
    assert f_args[1]["kind"] == "string" and f_args[1]["value"] == "js_src_ok"
    assert f_args[2]["kind"] == "boolean" and f_args[2]["value"] is False

    # MCP-Inspektion (section="hermes") pruefen
    from mcp_server import tools as mcp_tools
    prev_fusion = mcp_tools._LAST_GLASS.get("fusion")
    try:
        mcp_tools._LAST_GLASS["fusion"] = {"eng": eng, "hermes_dbg": dbg}
        res_mcp = mcp_tools.native_glass_inspect(None, section="hermes", query="targetFn")
        assert res_mcp["ok"] is True
        assert res_mcp["section"] == "hermes"
        assert len(res_mcp["modules"]) >= 2
        assert res_mcp["last_stop"]["func_name"] == "valuePromise"
        assert any(fn["name"] == "targetFn" for fn in res_mcp["functions"])
    finally:
        mcp_tools._LAST_GLASS["fusion"] = prev_fusion

    assert opened_bundles == []
