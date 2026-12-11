# -*- coding: utf-8 -*-
"""core.native.hermes_hbc_debug — In-RAM Hermes Bytecode (HBC) Debugger (Step 5c).

Arbeitet strikt ohne externen Host-Dateizugriff auf Bundles:
  1. ``discover_in_ram()`` scannt gemappte Emulator-RAM-Seiten (Unicorn / arm64mini)
     nach dem Hermes-HBC-Magic ``0x1F1903C103BC1FC6`` und klassifiziert Fundstellen
     (``elf_rodata`` vs. ``ram_buffer`` / ``placeholder``).
  2. Versionssensitiver HBC-Parser (``v<=96`` mit 16-Byte ``SmallFuncHeader``,
     ``v>=97`` mit 12-Byte ``SmallFuncHeader`` + 40-Byte ``LargeFuncHeader``) samt
     String-Tabelle und Bytecode-Disassembler.
  3. Funktions-Haltepunkte via 1-Byte-``UC_HOOK_MEM_READ`` auf ``[ip_va, ip_va]``
     (``bc_offset == 0``), inklusive Auslesen von ``x19`` (``frameRegs``),
     ``x27`` (``curCodeBlock``), ``x28`` (``ip``), Callstack-Walk ueber
     ``StackFrameLayout`` sowie Dekodierung der 64-Bit-NaN-geboxten
     ``HermesValue``-Werte (``Double``, ``StringPrimitive``, ``Boolean``,
     ``Null``, ``Undefined``, ``Symbol``, ``BigInt``, ``Object``).
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

HBC_MAGIC_U64 = 0x1F1903C103BC1FC6
HBC_MAGIC_BYTES = b"\xc6\x1f\xbc\x03\xc1\x03\x19\x1f"
_MAX_DOUBLE_BITS = 0xFFF8FFFFFFFFFFFF
_M64 = (1 << 64) - 1
_PAGE = 0x1000

# Verifizierte Hermes-Bytecode-Instruktionstabelle (v96/v98, Operand-Typen):
#   r8  = Reg8 (1B),   r32 = Reg32 (4B), u8  = UInt8 (1B),  u16 = UInt16 (2B),
#   u32 = UInt32 (4B), i8  = Addr8 (1B), i32 = Addr32 (4B), imm = Imm32 (4B),
#   f64 = Double (8B), s16 = StringId16 (2B), s32 = StringId32 (4B), s8 = StringId8 (1B)
_OPCODES: Dict[int, Tuple[str, Tuple[str, ...]]] = {
    0x00: ("Unreachable", ()),
    0x01: ("NewObjectWithBuffer", ("r8", "u16", "u16", "u16", "u16")),
    0x02: ("NewObjectWithBufferLong", ("r8", "u16", "u16", "u32", "u32")),
    0x03: ("NewObject", ("r8",)),
    0x04: ("NewObjectWithParent", ("r8", "r8")),
    0x05: ("NewArrayWithBuffer", ("r8", "u16", "u16", "u16")),
    0x06: ("NewArrayWithBufferLong", ("r8", "u16", "u16", "u32")),
    0x07: ("NewArray", ("r8", "u16")),
    0x08: ("Mov", ("r8", "r8")),
    0x09: ("MovLong", ("r32", "r32")),
    0x0A: ("Negate", ("r8", "r8")),
    0x0B: ("Not", ("r8", "r8")),
    0x0C: ("BitNot", ("r8", "r8")),
    0x0D: ("TypeOf", ("r8", "r8")),
    0x0E: ("Eq", ("r8", "r8", "r8")),
    0x0F: ("StrictEq", ("r8", "r8", "r8")),
    0x10: ("Neq", ("r8", "r8", "r8")),
    0x11: ("StrictNeq", ("r8", "r8", "r8")),
    0x12: ("Less", ("r8", "r8", "r8")),
    0x13: ("LessEq", ("r8", "r8", "r8")),
    0x14: ("Greater", ("r8", "r8", "r8")),
    0x15: ("GreaterEq", ("r8", "r8", "r8")),
    0x16: ("Add", ("r8", "r8", "r8")),
    0x17: ("AddN", ("r8", "r8", "r8")),
    0x18: ("Mul", ("r8", "r8", "r8")),
    0x19: ("MulN", ("r8", "r8", "r8")),
    0x1A: ("Div", ("r8", "r8", "r8")),
    0x1B: ("DivN", ("r8", "r8", "r8")),
    0x1C: ("Mod", ("r8", "r8", "r8")),
    0x1D: ("Sub", ("r8", "r8", "r8")),
    0x1E: ("SubN", ("r8", "r8", "r8")),
    0x1F: ("LShift", ("r8", "r8", "r8")),
    0x20: ("RShift", ("r8", "r8", "r8")),
    0x21: ("URshift", ("r8", "r8", "r8")),
    0x22: ("BitAnd", ("r8", "r8", "r8")),
    0x23: ("BitXor", ("r8", "r8", "r8")),
    0x24: ("BitOr", ("r8", "r8", "r8")),
    0x25: ("Inc", ("r8", "r8")),
    0x26: ("Dec", ("r8", "r8")),
    0x27: ("InstanceOf", ("r8", "r8", "r8")),
    0x28: ("IsIn", ("r8", "r8", "r8")),
    0x29: ("GetEnvironment", ("r8", "u8")),
    0x2A: ("StoreToEnvironment", ("r8", "u8", "r8")),
    0x2B: ("StoreToEnvironmentL", ("r8", "u16", "r8")),
    0x2C: ("StoreNPToEnvironment", ("r8", "u8", "r8")),
    0x2D: ("StoreNPToEnvironmentL", ("r8", "u16", "r8")),
    0x2E: ("LoadFromEnvironment", ("r8", "r8", "u8")),
    0x2F: ("LoadFromEnvironmentL", ("r8", "r8", "u16")),
    0x30: ("GetGlobalObject", ("r8",)),
    0x31: ("GetNewTarget", ("r8",)),
    0x32: ("CreateEnvironment", ("r8",)),
    0x33: ("CreateInnerEnvironment", ("r8", "r8", "u32")),
    0x34: ("DeclareGlobalVar", ("s32",)),
    0x35: ("ThrowIfEmpty", ("r8", "r8")),
    0x36: ("GetByIdShort", ("r8", "r8", "u8", "s8")),
    0x37: ("GetById", ("r8", "r8", "u8", "s16")),
    0x38: ("GetByIdLong", ("r8", "r8", "u8", "s32")),
    0x39: ("TryGetById", ("r8", "r8", "u8", "s16")),
    0x3A: ("TryGetByIdLong", ("r8", "r8", "u8", "s32")),
    0x3B: ("PutById", ("r8", "r8", "u8", "s16")),
    0x3C: ("PutByIdLong", ("r8", "r8", "u8", "s32")),
    0x3D: ("TryPutById", ("r8", "r8", "u8", "s16")),
    0x3E: ("TryPutByIdLong", ("r8", "r8", "u8", "s32")),
    0x3F: ("PutNewOwnByIdShort", ("r8", "r8", "s8")),
    0x40: ("PutNewOwnById", ("r8", "r8", "s16")),
    0x41: ("PutNewOwnByIdLong", ("r8", "r8", "s32")),
    0x42: ("PutNewOwnNEById", ("r8", "r8", "s16")),
    0x43: ("PutNewOwnNEByIdLong", ("r8", "r8", "s32")),
    0x44: ("PutOwnByIndex", ("r8", "r8", "u8")),
    0x45: ("PutOwnByIndexL", ("r8", "r8", "u32")),
    0x46: ("PutOwnByVal", ("r8", "r8", "r8", "u8")),
    0x47: ("DelById", ("r8", "r8", "s16")),
    0x48: ("DelByIdLong", ("r8", "r8", "s32")),
    0x49: ("GetByVal", ("r8", "r8", "r8")),
    0x4A: ("PutByVal", ("r8", "r8", "r8")),
    0x4B: ("DelByVal", ("r8", "r8", "r8")),
    0x4C: ("PutOwnGetterSetterByVal", ("r8", "r8", "r8", "r8", "u8")),
    0x4D: ("GetPNameList", ("r8", "r8", "r8", "r8")),
    0x4E: ("GetNextPName", ("r8", "r8", "r8", "r8", "r8")),
    0x4F: ("Call", ("r8", "r8", "u8")),
    0x50: ("Construct", ("r8", "r8", "u8")),
    0x51: ("Call1", ("r8", "r8", "r8")),
    0x52: ("CallDirect", ("r8", "u8", "u16")),
    0x53: ("Call2", ("r8", "r8", "r8", "r8")),
    0x54: ("Call3", ("r8", "r8", "r8", "r8", "r8")),
    0x55: ("Call4", ("r8", "r8", "r8", "r8", "r8", "r8")),
    0x56: ("CallLong", ("r8", "r8", "u32")),
    0x57: ("ConstructLong", ("r8", "r8", "u32")),
    0x58: ("CallDirectLongIndex", ("r8", "u8", "u32")),
    0x59: ("CallBuiltin", ("r8", "u8", "u8")),
    0x5A: ("CallBuiltinLong", ("r8", "u8", "u32")),
    0x5B: ("GetBuiltinClosure", ("r8", "u8")),
    0x5C: ("Ret", ("r8",)),
    0x5D: ("Catch", ("r8",)),
    0x5E: ("DirectEval", ("r8", "r8")),
    0x5F: ("Throw", ("r8",)),
    0x60: ("ThrowIfUndefined", ("r8", "r8")),
    0x61: ("Debugger", ()),
    0x62: ("AsyncBreakCheck", ()),
    0x63: ("ProfilePoint", ("u16",)),
    0x64: ("CreateClosure", ("r8", "r8", "u16")),
    0x65: ("CreateClosureLongIndex", ("r8", "r8", "u32")),
    0x66: ("CreateGeneratorClosure", ("r8", "r8", "u16")),
    0x67: ("CreateGeneratorClosureLongIndex", ("r8", "r8", "u32")),
    0x68: ("CreateAsyncClosure", ("r8", "r8", "u16")),
    0x69: ("CreateAsyncClosureLongIndex", ("r8", "r8", "u32")),
    0x6A: ("CreateThis", ("r8", "r8", "r8")),
    0x6B: ("SelectObject", ("r8", "r8", "r8")),
    0x6C: ("LoadParam", ("r8", "u8")),
    0x6D: ("LoadParamLong", ("r8", "u32")),
    0x6E: ("LoadConstUInt8", ("r8", "u8")),
    0x6F: ("LoadConstInt", ("r8", "imm")),
    0x70: ("LoadConstDouble", ("r8", "f64")),
    0x71: ("LoadConstBigInt", ("r8", "u16")),
    0x72: ("LoadConstBigIntLongIndex", ("r8", "u32")),
    0x73: ("LoadConstString", ("r8", "s16")),
    0x74: ("LoadConstStringLongIndex", ("r8", "s32")),
    0x75: ("LoadConstEmpty", ("r8",)),
    0x76: ("LoadConstUndefined", ("r8",)),
    0x77: ("LoadConstNull", ("r8",)),
    0x78: ("LoadConstTrue", ("r8",)),
    0x79: ("LoadConstFalse", ("r8",)),
    0x7A: ("LoadConstZero", ("r8",)),
    0x7B: ("CoerceThisNS", ("r8", "r8")),
    0x7C: ("LoadThisNS", ("r8",)),
    0x7D: ("ToNumber", ("r8", "r8")),
    0x7E: ("ToNumeric", ("r8", "r8")),
    0x7F: ("ToInt32", ("r8", "r8")),
    0x80: ("AddEmptyString", ("r8", "r8")),
    0x81: ("GetArgumentsPropByVal", ("r8", "r8", "r8")),
    0x82: ("GetArgumentsLength", ("r8", "r8")),
    0x83: ("ReifyArguments", ("r8",)),
    0x84: ("CreateRegExp", ("r8", "s32", "s32", "u32")),
    0x85: ("SwitchImm", ("r8", "u32", "i32", "u32", "u32")),
    0x86: ("StartGenerator", ()),
    0x87: ("ResumeGenerator", ("r8", "r8")),
    0x88: ("CompleteGenerator", ()),
    0x89: ("CreateGenerator", ("r8", "r8", "u16")),
    0x8A: ("CreateGeneratorLongIndex", ("r8", "r8", "u32")),
    0x8B: ("IteratorBegin", ("r8", "r8")),
    0x8C: ("IteratorNext", ("r8", "r8", "r8")),
    0x8D: ("IteratorClose", ("r8", "u8")),
    0x8E: ("Jmp", ("i8",)),
    0x8F: ("JmpLong", ("i32",)),
    0x90: ("JmpTrue", ("i8", "r8")),
    0x91: ("JmpTrueLong", ("i32", "r8")),
    0x92: ("JmpFalse", ("i8", "r8")),
    0x93: ("JmpFalseLong", ("i32", "r8")),
    0x94: ("JmpUndefined", ("i8", "r8")),
    0x95: ("JmpUndefinedLong", ("i32", "r8")),
    0x96: ("SaveGenerator", ("i8",)),
    0x97: ("SaveGeneratorLong", ("i32",)),
    0x98: ("JLess", ("i8", "r8", "r8")),
    0x99: ("JLessLong", ("i32", "r8", "r8")),
    0x9A: ("JNotLess", ("i8", "r8", "r8")),
    0x9B: ("JNotLessLong", ("i32", "r8", "r8")),
    0x9C: ("JLessN", ("i8", "r8", "r8")),
    0x9D: ("JLessNLong", ("i32", "r8", "r8")),
    0x9E: ("JNotLessN", ("i8", "r8", "r8")),
    0x9F: ("JNotLessNLong", ("i32", "r8", "r8")),
    0xA0: ("JLessEqual", ("i8", "r8", "r8")),
    0xA1: ("JLessEqualLong", ("i32", "r8", "r8")),
    0xA2: ("JNotLessEqual", ("i8", "r8", "r8")),
    0xA3: ("JNotLessEqualLong", ("i32", "r8", "r8")),
    0xA4: ("JLessEqualN", ("i8", "r8", "r8")),
    0xA5: ("JLessEqualNLong", ("i32", "r8", "r8")),
    0xA6: ("JNotLessEqualN", ("i8", "r8", "r8")),
    0xA7: ("JNotLessEqualNLong", ("i32", "r8", "r8")),
    0xA8: ("JGreater", ("i8", "r8", "r8")),
    0xA9: ("JGreaterLong", ("i32", "r8", "r8")),
    0xAA: ("JNotGreater", ("i8", "r8", "r8")),
    0xAB: ("JNotGreaterLong", ("i32", "r8", "r8")),
    0xAC: ("JGreaterN", ("i8", "r8", "r8")),
    0xAD: ("JGreaterNLong", ("i32", "r8", "r8")),
    0xAE: ("JNotGreaterN", ("i8", "r8", "r8")),
    0xAF: ("JNotGreaterNLong", ("i32", "r8", "r8")),
    0xB0: ("JGreaterEqual", ("i8", "r8", "r8")),
    0xB1: ("JGreaterEqualLong", ("i32", "r8", "r8")),
    0xB2: ("JNotGreaterEqual", ("i8", "r8", "r8")),
    0xB3: ("JNotGreaterEqualLong", ("i32", "r8", "r8")),
    0xB4: ("JGreaterEqualN", ("i8", "r8", "r8")),
    0xB5: ("JGreaterEqualNLong", ("i32", "r8", "r8")),
    0xB6: ("JNotGreaterEqualN", ("i8", "r8", "r8")),
    0xB7: ("JNotGreaterEqualNLong", ("i32", "r8", "r8")),
    0xB8: ("JEqual", ("i8", "r8", "r8")),
    0xB9: ("JEqualLong", ("i32", "r8", "r8")),
    0xBA: ("JNotEqual", ("i8", "r8", "r8")),
    0xBB: ("JNotEqualLong", ("i32", "r8", "r8")),
    0xBC: ("JStrictEqual", ("i8", "r8", "r8")),
    0xBD: ("JStrictEqualLong", ("i32", "r8", "r8")),
    0xBE: ("JStrictNotEqual", ("i8", "r8", "r8")),
    0xBF: ("JStrictNotEqualLong", ("i32", "r8", "r8")),
    0xC0: ("Add32", ("r8", "r8", "r8")),
    0xC1: ("Sub32", ("r8", "r8", "r8")),
    0xC2: ("Mul32", ("r8", "r8", "r8")),
    0xC3: ("Divi32", ("r8", "r8", "r8")),
    0xC4: ("Divu32", ("r8", "r8", "r8")),
    0xC5: ("Loadi8", ("r8", "r8", "r8")),
    0xC6: ("Loadu8", ("r8", "r8", "r8")),
    0xC7: ("Loadi16", ("r8", "r8", "r8")),
    0xC8: ("Loadu16", ("r8", "r8", "r8")),
    0xC9: ("Loadi32", ("r8", "r8", "r8")),
    0xCA: ("Loadu32", ("r8", "r8", "r8")),
    0xCB: ("Store8", ("r8", "r8", "r8")),
    0xCC: ("Store16", ("r8", "r8", "r8")),
    0xCD: ("Store32", ("r8", "r8", "r8")),
}

_OP_FMTS: Dict[str, Tuple[str, int]] = {
    "r8": ("B", 1),
    "r32": ("<I", 4),
    "u8": ("B", 1),
    "u16": ("<H", 2),
    "u32": ("<I", 4),
    "i8": ("b", 1),
    "i32": ("<i", 4),
    "imm": ("<i", 4),
    "f64": ("<d", 8),
    "s8": ("B", 1),
    "s16": ("<H", 2),
    "s32": ("<I", 4),
}


def _mem_read(mem_obj: Any, addr: int, size: int) -> bytes:
    """Liest defensiv aus ``Arm64Memory`` oder rohem Backend ohne Host-Datei-I/O."""
    if mem_obj is None or size <= 0:
        return b""
    m = getattr(mem_obj, "m", mem_obj)
    if hasattr(m, "rb"):
        return bytes(m.rb(int(addr) & _M64, int(size)))
    if hasattr(m, "read"):
        return bytes(m.read(int(addr) & _M64, int(size)))
    return b""


def _mem_mapped_pages(mem_obj: Any) -> List[int]:
    """Liefert sortierte 4-KiB-Basen aller gemappten Seiten des Backends."""
    m = getattr(mem_obj, "m", mem_obj)
    pages = set()
    mp = getattr(m, "_mapped", None)
    if isinstance(mp, dict):
        pages.update(int(p) & ~(_PAGE - 1) for p in mp.keys())
    mp_a = getattr(m, "pages", None)
    if isinstance(mp_a, dict):
        pages.update(int(p) & ~(_PAGE - 1) for p in mp_a.keys())
    return sorted(pages)


@dataclass
class HbcFunctionHeader:
    func_id: int
    name: str
    name_id: int
    offset: int
    param_count: int
    bytecode_size: int
    info_offset: int
    frame_size: int
    env_size: int = 0
    flags: int = 0
    overflowed: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "func_id": self.func_id,
            "name": self.name,
            "offset": self.offset,
            "param_count": self.param_count,
            "bytecode_size": self.bytecode_size,
            "frame_size": self.frame_size,
            "overflowed": self.overflowed,
        }


@dataclass
class HbcModule:
    base_va: int
    version: int
    file_length: int
    global_code_index: int
    function_count: int
    string_kind_count: int
    identifier_count: int
    string_count: int
    overflow_string_count: int
    string_storage_size: int
    origin: str = "ram_buffer"
    is_placeholder: bool = False
    functions: List[HbcFunctionHeader] = field(default_factory=list)
    strings: List[str] = field(default_factory=list)
    raw_bytes: bytes = b""

    def to_summary(self) -> Dict[str, Any]:
        return {
            "base_va": hex(self.base_va),
            "version": self.version,
            "file_length": self.file_length,
            "global_code_index": self.global_code_index,
            "function_count": self.function_count,
            "string_count": self.string_count,
            "origin": self.origin,
            "is_placeholder": self.is_placeholder,
        }


def parse_hbc_bytes(raw: bytes, *, base_va: int = 0, origin: str = "ram_buffer") -> Optional[HbcModule]:
    """Parst ein Hermes-HBC-Modul (v84..v99+) rein aus In-Memory-Bytes."""
    if not raw or len(raw) < 128 or raw[:8] != HBC_MAGIC_BYTES:
        return None
    u32s = struct.unpack_from("<32I", raw, 0)
    version = u32s[2]
    file_len = u32s[8]
    global_idx = u32s[9]
    func_cnt = u32s[10]
    sk_cnt = u32s[11]
    id_cnt = u32s[12]
    str_cnt = u32s[13]
    ovf_str_cnt = u32s[14]
    str_sz = u32s[15]

    if version < 70 or version > 150 or file_len < 128 or file_len > len(raw):
        return None
    stride = 16 if version <= 96 else 12
    off_sk = (128 + func_cnt * stride + 3) & ~3
    off_id = off_sk + sk_cnt * 4
    off_ss = off_id + id_cnt * 4
    off_ov = off_ss + str_cnt * 4
    off_sb = off_ov + ovf_str_cnt * 8
    if off_sb + str_sz > file_len:
        return None

    strings: List[str] = []
    for sid in range(str_cnt):
        w = struct.unpack_from("<I", raw, off_ss + sid * 4)[0]
        is_utf16 = bool(w & 1)
        off = (w >> 1) & 0x7FFFFF
        ln = (w >> 24) & 0xFF
        unit = 2 if is_utf16 else 1
        if ln == 0xFF:
            if off_ov + (off + 1) * 8 <= file_len:
                oo, ol = struct.unpack_from("<2I", raw, off_ov + off * 8)
                s_bytes = raw[off_sb + oo : off_sb + oo + ol * unit]
            else:
                s_bytes = b""
        else:
            s_bytes = raw[off_sb + off : off_sb + off + ln * unit]
        try:
            strings.append(s_bytes.decode("utf-16-le" if is_utf16 else "latin1", "replace"))
        except Exception:
            strings.append("")

    funcs: List[HbcFunctionHeader] = []
    for fid in range(func_cnt):
        pos = 128 + fid * stride
        if stride == 16:
            w0, w1, w2, w3 = struct.unpack_from("<4I", raw, pos)
            flags = (w3 >> 24) & 0xFF
            overflowed = bool((flags >> 5) & 1)
            if overflowed:
                ov_off = ((w2 & 0x01FFFFFF) << 16) | (w0 & 0xFFFF)
                if ov_off + 32 <= file_len:
                    oh = struct.unpack_from("<8I", raw, ov_off)
                    bc_off, p_cnt, bc_sz, name_id, info_off, frame_sz, env_sz = (
                        oh[0], oh[1], oh[3], oh[4], oh[5], oh[6], oh[7]
                    )
                else:
                    bc_off, p_cnt, bc_sz, name_id, info_off, frame_sz, env_sz = 0, 0, 0, 0, 0, 0, 0
            else:
                bc_off = w0 & 0x01FFFFFF
                p_cnt = (w0 >> 25) & 0x7F
                bc_sz = w1 & 0x7FFF
                name_id = (w1 >> 15) & 0x1FFFF
                info_off = w2 & 0x01FFFFFF
                frame_sz = (w2 >> 25) & 0x7F
                env_sz = w3 & 0xFF
        else:
            w0, w1, w2 = struct.unpack_from("<3I", raw, pos)
            flags = (w2 >> 24) & 0xFF
            overflowed = bool((flags >> 5) & 1)
            if overflowed and w0 + 32 <= file_len:
                oh = struct.unpack_from("<8I", raw, w0)
                bc_off, p_cnt, bc_sz, name_id, info_off, frame_sz, env_sz = (
                    oh[0], oh[1], oh[3], oh[4], oh[5], oh[6], oh[7]
                )
            else:
                bc_off = w0 & 0x01FFFFFF
                p_cnt = (w0 >> 25) & 0x7F
                bc_sz = w1 & 0x3FFF
                name_id = (w1 >> 14) & 0x3FFFF
                info_off = 0
                frame_sz = w2 & 0x7F
                env_sz = (w2 >> 7) & 0xFF
        nm = strings[name_id] if 0 <= name_id < len(strings) else f"func_{fid}"
        funcs.append(
            HbcFunctionHeader(
                func_id=fid,
                name=nm,
                name_id=name_id,
                offset=bc_off,
                param_count=p_cnt,
                bytecode_size=bc_sz,
                info_offset=info_off,
                frame_size=frame_sz,
                env_size=env_sz,
                flags=flags,
                overflowed=overflowed,
            )
        )

    is_placeholder = func_cnt <= 2 and str_cnt == 0 and file_len <= 256
    return HbcModule(
        base_va=int(base_va) & _M64,
        version=version,
        file_length=file_len,
        global_code_index=global_idx,
        function_count=func_cnt,
        string_kind_count=sk_cnt,
        identifier_count=id_cnt,
        string_count=str_cnt,
        overflow_string_count=ovf_str_cnt,
        string_storage_size=str_sz,
        origin=origin,
        is_placeholder=is_placeholder,
        functions=funcs,
        strings=strings,
        raw_bytes=raw[:file_len],
    )


def disassemble_hbc_bytecode(
    code: bytes,
    strings: Sequence[str] = (),
    *,
    base_va: int = 0,
    max_insns: int = 256,
) -> List[Dict[str, Any]]:
    """Disassembliert rohen Hermes-Bytecode zu lesbaren Instruktions-Diktaten."""
    out: List[Dict[str, Any]] = []
    pos = 0
    n = len(code)
    while pos < n and len(out) < max_insns:
        op = code[pos]
        spec = _OPCODES.get(op)
        if spec is None:
            out.append(
                {
                    "bc_offset": pos,
                    "va": hex((base_va + pos) & _M64) if base_va else hex(pos),
                    "opcode": op,
                    "mnemonic": f"op_0x{op:02x}",
                    "operands": f"0x{op:02x}",
                    "raw": code[pos : pos + 1].hex(),
                    "size": 1,
                }
            )
            pos += 1
            continue
        mnem, op_types = spec
        need = 1 + sum(_OP_FMTS[t][1] for t in op_types)
        if pos + need > n:
            out.append(
                {
                    "bc_offset": pos,
                    "va": hex((base_va + pos) & _M64) if base_va else hex(pos),
                    "opcode": op,
                    "mnemonic": ".bytes",
                    "operands": code[pos:].hex(),
                    "raw": code[pos:].hex(),
                    "size": n - pos,
                }
            )
            break
        cur = pos + 1
        parts: List[str] = []
        for t in op_types:
            fmt, sz = _OP_FMTS[t]
            val = struct.unpack_from(fmt, code, cur)[0]
            cur += sz
            if t in ("r8", "r32"):
                parts.append(f"r{val}")
            elif t in ("s8", "s16", "s32"):
                s = strings[val] if 0 <= val < len(strings) else None
                parts.append(f"{s!r}" if s is not None else f"str#{val}")
            elif t == "f64":
                parts.append(f"{val!r}")
            elif t in ("i8", "i32"):
                parts.append(f"{val:+d} (-> 0x{pos + val:x})")
            else:
                parts.append(str(val))
        out.append(
            {
                "bc_offset": pos,
                "va": hex((base_va + pos) & _M64) if base_va else hex(pos),
                "opcode": op,
                "mnemonic": mnem,
                "operands": ", ".join(parts),
                "raw": code[pos : pos + need].hex(),
                "size": need,
            }
        )
        pos += need
    return out


def decode_hermes_value(mem_obj: Any, hv: int) -> Dict[str, Any]:
    """Dekodiert einen 64-Bit-NaN-geboxten ``HermesValue`` aus Emulator-RAM."""
    v = int(hv) & _M64
    raw_hex = f"0x{v:016x}"
    if v <= _MAX_DOUBLE_BITS:
        num = struct.unpack("<d", struct.pack("<Q", v))[0]
        if math.isfinite(num) and num.is_integer() and abs(num) < (1 << 53):
            return {"kind": "number", "value": int(num) if abs(num) < 2**53 and "." not in repr(num) else num, "float": float(num), "raw": raw_hex}
        return {"kind": "number", "value": float(num), "float": float(num), "raw": raw_hex}

    tag17 = v >> 47
    tag16 = v >> 48
    if tag17 == 0x1FFF4:
        return {"kind": "undefined", "value": None, "raw": raw_hex}
    if tag17 == 0x1FFF5:
        return {"kind": "null", "value": None, "raw": raw_hex}
    if tag17 == 0x1FFF6:
        return {"kind": "boolean", "value": bool(v & 1), "raw": raw_hex}
    if tag17 == 0x1FFF7:
        return {"kind": "symbol", "value": f"Symbol(0x{v & 0xFFFFFFFF:x})", "raw": raw_hex}
    if tag16 == 0xFFFC:
        return {"kind": "native", "value": v & 0xFFFFFFFFFFFF, "raw": raw_hex}
    if tag16 == 0xFFFD:
        cell = v & 0xFFFFFFFFFFFF
        text = _decode_string_primitive(mem_obj, cell)
        return {"kind": "string", "value": text, "cell": hex(cell), "raw": raw_hex}
    if tag16 == 0xFFFE:
        return {"kind": "bigint", "value": None, "cell": hex(v & 0xFFFFFFFFFFFF), "raw": raw_hex}
    if tag16 == 0xFFFF:
        return {"kind": "object", "value": f"<JSObject@0x{v & 0xFFFFFFFFFFFF:x}>", "cell": hex(v & 0xFFFFFFFFFFFF), "raw": raw_hex}
    if tag16 == 0xFFF9:
        return {"kind": "empty", "value": None, "raw": raw_hex}
    return {"kind": "unknown", "value": None, "raw": raw_hex}


def _decode_string_primitive(mem_obj: Any, cell: int) -> str:
    if not cell:
        return ""
    hdr = _mem_read(mem_obj, cell, 8)
    if len(hdr) < 8:
        return ""
    w0, w1 = struct.unpack("<2I", hdr)
    cell_kind = (w0 >> 24) & 0xFF
    uniqued = bool((w1 >> 31) & 1)
    length = min(w1 & 0x7FFFFFFF, 4096)
    if length == 0:
        return ""
    payload_off = 12 if uniqued else 8
    is_utf16 = cell_kind in (0x03, 0x05, 0x07, 0x09)
    unit = 2 if is_utf16 else 1
    data = _mem_read(mem_obj, cell + payload_off, length * unit)
    try:
        return data.decode("utf-16-le" if is_utf16 else "latin1", "replace")
    except Exception:
        return ""


@dataclass
class HbcBreakpoint:
    bp_id: int
    module_base: int
    func_id: int
    func_name: str
    entry_va: int
    one_shot: bool = False
    hit_count: int = 0
    _uc_hook_id: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "bp_id": self.bp_id,
            "module_base": hex(self.module_base),
            "func_id": self.func_id,
            "func_name": self.func_name,
            "entry_va": hex(self.entry_va),
            "bc_offset": 0,
            "one_shot": self.one_shot,
            "hit_count": self.hit_count,
        }


class HermesHbcDebugger:
    """In-RAM Hermes-Bytecode-Debugger ueber ``Arm64Engine`` (Unicorn)."""

    def __init__(self, eng: Any, *, listener: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.eng = eng
        self.listener = listener
        self._modules: Dict[int, HbcModule] = {}
        self._breakpoints: Dict[int, HbcBreakpoint] = {}
        self._next_bp_id = 1
        self.last_stop_snapshot: Optional[Dict[str, Any]] = None
        self.events: List[Dict[str, Any]] = []

    def _classify_origin(self, base_va: int) -> str:
        try:
            from core.native.linker import get_linker
            lnk = get_linker(self.eng)
            raw_mods = getattr(lnk, "modules", ())
            mods = raw_mods() if callable(raw_mods) else (raw_mods or ())
            for mod in mods:
                lb = int(getattr(mod, "load_bias", 0) or 0)
                img = getattr(mod, "image", None)
                if img is None:
                    continue
                for seg in getattr(img, "segments", ()) or ():
                    lo = (lb + int(seg.vaddr)) & _M64
                    hi = lo + int(seg.memsz)
                    if lo <= base_va < hi and not (int(seg.flags) & 0x2):
                        return "elf_rodata"
        except Exception:
            pass
        return "ram_buffer"

    def discover_in_ram(self, *, include_placeholders: bool = False) -> List[HbcModule]:
        """Scannt ausschließlich gemappte Emulator-RAM-Seiten nach HBC-Magic."""
        mem = getattr(self.eng, "mem", None)
        pages = _mem_mapped_pages(mem)
        found_addrs: List[int] = []
        for p in pages:
            blk = _mem_read(mem, p, _PAGE)
            idx = 0
            while True:
                pos = blk.find(HBC_MAGIC_BYTES, idx)
                if pos < 0:
                    break
                found_addrs.append(p + pos)
                idx = pos + 8

        parsed: List[HbcModule] = []
        for addr in found_addrs:
            hdr = _mem_read(mem, addr, 128)
            if len(hdr) < 128:
                continue
            u32s = struct.unpack_from("<32I", hdr, 0)
            file_len = u32s[8]
            if file_len < 128 or file_len > 64 * 1024 * 1024:
                continue
            raw = _mem_read(mem, addr, file_len)
            mod = parse_hbc_bytes(raw, base_va=addr, origin=self._classify_origin(addr))
            if mod is None:
                continue
            self._modules[mod.base_va] = mod
            if include_placeholders or not mod.is_placeholder:
                parsed.append(mod)
        return parsed

    def modules(self, *, include_placeholders: bool = False) -> List[Dict[str, Any]]:
        return [
            m.to_summary()
            for _, m in sorted(self._modules.items())
            if include_placeholders or not m.is_placeholder
        ]

    def get_module(self, base_va: int) -> Optional[HbcModule]:
        return self._modules.get(int(base_va) & _M64)

    def functions(self, base_va: int, *, query: str = "", limit: int = 200) -> List[Dict[str, Any]]:
        mod = self.get_module(base_va)
        if mod is None:
            return []
        q = str(query or "").strip().lower()
        out = []
        for fn in mod.functions:
            if q and q not in fn.name.lower() and q != str(fn.func_id):
                continue
            out.append(fn.to_dict())
            if len(out) >= limit:
                break
        return out

    def disassemble_function(self, base_va: int, func_id: int, *, max_insns: int = 256) -> List[Dict[str, Any]]:
        mod = self.get_module(base_va)
        if mod is None or not (0 <= func_id < len(mod.functions)):
            return []
        fn = mod.functions[func_id]
        sz = fn.bytecode_size
        if sz <= 0 and func_id + 1 < len(mod.functions):
            nxt_off = mod.functions[func_id + 1].offset
            if nxt_off > fn.offset:
                sz = nxt_off - fn.offset
        sz = max(0, min(sz, len(mod.raw_bytes) - fn.offset))
        code = mod.raw_bytes[fn.offset : fn.offset + sz]
        return disassemble_hbc_bytecode(
            code,
            mod.strings,
            base_va=(mod.base_va + fn.offset) & _M64,
            max_insns=max_insns,
        )

    def _resolve_code_block(self, cb_ptr: int, ip_va: int = 0) -> Dict[str, Any]:
        mem = self.eng.mem
        if not cb_ptr:
            return {"func_name": "<native_or_root>", "func_id": -1, "module_base": None, "bc_va": 0, "bc_offset": 0}
        raw_cb = _mem_read(mem, cb_ptr, 32)
        if len(raw_cb) < 32:
            return {"func_name": "<unreadable_cb>", "func_id": -1, "module_base": None, "bc_va": 0, "bc_offset": 0}
        rm, fhdr, bc_va, fid_q = struct.unpack("<4Q", raw_cb)
        fid = fid_q & 0xFFFFFFFF
        matched_mod: Optional[HbcModule] = None
        for m in self._modules.values():
            if not m.is_placeholder and m.base_va <= bc_va < m.base_va + m.file_length:
                matched_mod = m
                break
        if matched_mod is not None and 0 <= fid < len(matched_mod.functions):
            fn = matched_mod.functions[fid]
            bc_off = (ip_va - (matched_mod.base_va + fn.offset)) if ip_va >= matched_mod.base_va + fn.offset else 0
            return {
                "func_name": fn.name or f"func_{fid}",
                "func_id": fid,
                "module_base": hex(matched_mod.base_va),
                "bc_va": bc_va,
                "bc_offset": max(0, int(bc_off)),
                "mod": matched_mod,
                "fn": fn,
            }
        # BCProviderFromSrc / Eval-Funktion im C++-Heap
        bc_off = (ip_va - bc_va) if ip_va >= bc_va else 0
        return {
            "func_name": f"<eval_func_{fid}>",
            "func_id": fid,
            "module_base": None,
            "bc_va": bc_va,
            "bc_offset": max(0, int(bc_off)),
            "mod": None,
            "fn": None,
        }

    def _capture_snapshot(self, bp: HbcBreakpoint) -> Dict[str, Any]:
        cpu = self.eng.cpu
        mem = self.eng.mem
        uc = getattr(cpu, "uc", None)
        if uc is not None:
            import unicorn.arm64_const as _C
            pc = int(uc.reg_read(_C.UC_ARM64_REG_PC)) & _M64
            sp = int(uc.reg_read(_C.UC_ARM64_REG_SP)) & _M64
            ip = int(uc.reg_read(_C.UC_ARM64_REG_X28)) & _M64
            cand_regs = [
                int(uc.reg_read(getattr(_C, f"UC_ARM64_REG_X{r}"))) & _M64
                for r in (19, 24, 26, 27, 20, 25)
            ]
            # Erkenne frameRegs (fp) und curCodeBlock (cur_cb) dynamisch aus Interpreter-Registern:
            # Zuerst exakte Uebereinstimmung bc_ptr == bp.entry_va/ip (x27 vor x26!), danach Naeherungs-Fallback.
            cur_cb = cand_regs[3]
            fp = cand_regs[0]
            target_ip = ip or bp.entry_va
            cb_order = (27, 26, 19, 24, 20, 25)
            cb_regs = [
                int(uc.reg_read(getattr(_C, f"UC_ARM64_REG_X{r}"))) & _M64
                for r in cb_order
            ]
            matched_cb = False
            for rv in cb_regs:
                if rv > 0x10000:
                    cb_b = _mem_read(mem, rv, 32)
                    if len(cb_b) == 32:
                        bc_ptr = struct.unpack_from("<Q", cb_b, 16)[0]
                        if bc_ptr == bp.entry_va or bc_ptr == target_ip:
                            cur_cb = rv
                            matched_cb = True
                            break
            if not matched_cb:
                for rv in cb_regs:
                    if rv > 0x10000:
                        cb_b = _mem_read(mem, rv, 32)
                        if len(cb_b) == 32:
                            bc_ptr = struct.unpack_from("<Q", cb_b, 16)[0]
                            if bc_ptr and abs(bc_ptr - target_ip) < 0x100000:
                                cur_cb = rv
                                break
            for rv in cand_regs:
                if rv > 0x10000:
                    hb = _mem_read(mem, rv - 56, 56)
                    if len(hb) == 56:
                        argc_hv, _, _, prev_cand = struct.unpack_from("<4Q", hb, 24)
                        if (argc_hv >> 48) == 0xFFFC and 0x10000 < prev_cand < rv:
                            fp = rv
                            break
        else:
            pc, sp, fp, cur_cb, ip = cpu.pc, cpu.sp, cpu.x[19], cpu.x[27], cpu.x[28]

        callstack: List[Dict[str, Any]] = []
        walk_fp = fp
        walk_cb = cur_cb
        walk_ip = ip or bp.entry_va
        seen_fp = set()
        for depth in range(32):
            if not walk_fp or walk_fp in seen_fp or walk_fp < 0x10000:
                break
            seen_fp.add(walk_fp)
            hdr_bytes = _mem_read(mem, walk_fp - 56, 56)
            if len(hdr_bytes) < 56:
                break
            this_hv, callee_hv, new_t_hv, argc_hv, saved_cb, saved_ip, prev_fp = struct.unpack("<7Q", hdr_bytes)
            argc = argc_hv & 0xFFFFFFFF
            if argc > 64:
                break
            cb_info = self._resolve_code_block(walk_cb, walk_ip)
            args_dec: List[Dict[str, Any]] = []
            for idx in range(min(argc, 16)):
                raw_a = _mem_read(mem, walk_fp - 64 - 8 * idx, 8)
                if len(raw_a) == 8:
                    args_dec.append(decode_hermes_value(mem, struct.unpack("<Q", raw_a)[0]))
            frame_entry: Dict[str, Any] = {
                "depth": depth,
                "fp": hex(walk_fp),
                "func_id": cb_info["func_id"],
                "func_name": cb_info["func_name"],
                "module_base": cb_info["module_base"],
                "bc_offset": cb_info["bc_offset"],
                "this": decode_hermes_value(mem, this_hv),
                "args": args_dec,
            }
            if depth == 0 and cb_info.get("fn") is not None:
                n_loc = min(int(cb_info["fn"].frame_size or 0), 16)
                locs = []
                for li in range(n_loc):
                    raw_l = _mem_read(mem, walk_fp + 8 * li, 8)
                    if len(raw_l) == 8:
                        locs.append(decode_hermes_value(mem, struct.unpack("<Q", raw_l)[0]))
                frame_entry["locals"] = locs
            callstack.append(frame_entry)
            if not prev_fp or prev_fp <= 0x10000 or prev_fp >= walk_fp:
                break
            if saved_cb == 0 and saved_ip == 0:
                break
            walk_fp = prev_fp
            walk_cb = saved_cb
            walk_ip = saved_ip

        disasm = self.disassemble_function(bp.module_base, bp.func_id, max_insns=128)
        snap = {
            "bp_id": bp.bp_id,
            "module_base": hex(bp.module_base),
            "func_id": bp.func_id,
            "func_name": bp.func_name,
            "entry_va": hex(bp.entry_va),
            "bc_offset": 0,
            "arm64_pc": hex(pc),
            "arm64_sp": hex(sp),
            "js_fp": hex(fp),
            "js_ip": hex(ip),
            "insn_count": int(getattr(cpu, "insn_count", 0) or 0),
            "callstack": callstack,
            "disassembly": disasm,
        }
        return snap

    def set_function_breakpoint(
        self,
        base_va: int,
        func_id: int,
        *,
        one_shot: bool = False,
    ) -> HbcBreakpoint:
        """Setzt einen 1-Byte-Lese-Watchpoint (``UC_HOOK_MEM_READ``) am Eintritt (``bc_offset == 0``)."""
        mod = self.get_module(base_va)
        if mod is None:
            raise KeyError(f"Unbekannte HBC-Basisadresse 0x{int(base_va):x}")
        if not (0 <= func_id < len(mod.functions)):
            raise IndexError(f"func_id={func_id} ausserhalb 0..{len(mod.functions)-1}")
        fn = mod.functions[func_id]
        entry_va = (mod.base_va + fn.offset) & _M64

        uc = getattr(self.eng.cpu, "uc", None)
        if uc is None:
            raise RuntimeError("HermesHbcDebugger.set_function_breakpoint benoetigt das Unicorn-Backend.")

        bp_id = self._next_bp_id
        self._next_bp_id += 1
        bp = HbcBreakpoint(
            bp_id=bp_id,
            module_base=mod.base_va,
            func_id=func_id,
            func_name=fn.name or f"func_{func_id}",
            entry_va=entry_va,
            one_shot=bool(one_shot),
        )

        import unicorn

        def _on_mem_read(uc_obj, access, addr, size, val, user_data):
            if (int(addr) & _M64) != entry_va:
                return
            bp.hit_count += 1
            snap = self._capture_snapshot(bp)
            self.last_stop_snapshot = snap
            self.events.append({
                "kind": "hermes_bp",
                "bp_id": bp.bp_id,
                "func_id": bp.func_id,
                "func_name": bp.func_name,
                "entry_va": hex(entry_va),
                "bc_offset": 0,
            })
            if bp.one_shot and bp._uc_hook_id is not None:
                try:
                    uc_obj.hook_del(bp._uc_hook_id)
                except Exception:
                    pass
                bp._uc_hook_id = None
                self._breakpoints.pop(bp.bp_id, None)
            self.eng.cpu.stopped = True
            self.eng.cpu.stop_reason = f"hermes_bp:{bp.func_name}@0x{entry_va:x}"
            uc_obj.emu_stop()
            if self.listener is not None:
                try:
                    self.listener(snap)
                except Exception:
                    pass

        hid = uc.hook_add(unicorn.UC_HOOK_MEM_READ, _on_mem_read, begin=entry_va, end=entry_va)
        bp._uc_hook_id = hid
        self._breakpoints[bp_id] = bp
        # QEMU TCG uebersetzt ldrb ohne Memory-Hook-Helfer, solange zuvor kein UC_HOOK_MEM_READ
        # registriert war; bereits uebersetzte Bloecke muessen daher sauber invalidiert werden.
        self._flush_uc_tb_cache()
        return bp

    def _flush_uc_tb_cache(self) -> None:
        cpu = getattr(self.eng, "cpu", None)
        uc = getattr(cpu, "uc", None)
        if uc is None:
            return
        pages = _mem_mapped_pages(getattr(self.eng, "mem", None))
        if not pages:
            return
        run_start = pages[0]
        run_end = run_start + _PAGE
        for p in pages[1:]:
            if p == run_end:
                run_end += _PAGE
            else:
                try:
                    uc.ctl_remove_cache(run_start, run_end)
                except Exception:
                    pass
                run_start = p
                run_end = p + _PAGE
        try:
            uc.ctl_remove_cache(run_start, run_end)
        except Exception:
            pass

    def clear_breakpoint(self, bp_id: int) -> bool:
        bp = self._breakpoints.pop(int(bp_id), None)
        if bp is None:
            return False
        uc = getattr(self.eng.cpu, "uc", None)
        if uc is not None and bp._uc_hook_id is not None:
            try:
                uc.hook_del(bp._uc_hook_id)
            except Exception:
                pass
            bp._uc_hook_id = None
        return True

    def clear_all_breakpoints(self) -> int:
        ids = list(self._breakpoints.keys())
        for bid in ids:
            self.clear_breakpoint(bid)
        return len(ids)

    def snapshot(self) -> Dict[str, Any]:
        return {
            "modules": self.modules(include_placeholders=False),
            "breakpoints": [bp.to_dict() for bp in self._breakpoints.values()],
            "last_stop": self.last_stop_snapshot,
            "events": list(self.events[-50:]),
        }
