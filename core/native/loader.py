"""loader — minimaler, echter ELF64/AArch64-Parser (FR-1, geräte-/Frida-frei).

Liest Header, Program-Header (PT_LOAD-Segmente) und — sofern Section-Header
vorhanden — `.dynsym`/`.dynstr` (exportierte Symbole). Reine Python-struct-
Arbeit, keine externen Abhängigkeiten. Dient dem Native Studio als
Modul/Outline-Quelle (Segmente + Symbole + Memory-Map).

Bewusst NICHT hier: Ausführung/Relocation-Anwendung (Emulator), Entpacken
gepackter `.so` (M3/LibForge-Unpacker).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Dict, List, Optional

EM_AARCH64 = 0xB7
PT_LOAD = 1

# ELF64 p_flags -> unsere Perm-Flags
PF_X, PF_W, PF_R = 0x1, 0x2, 0x4


@dataclass
class Segment:
    vaddr: int
    offset: int
    filesz: int
    memsz: int
    flags: int          # ELF p_flags (R/W/X)
    align: int

    def perm_str(self) -> str:
        return ("r" if self.flags & PF_R else "-") + \
               ("w" if self.flags & PF_W else "-") + \
               ("x" if self.flags & PF_X else "-")


@dataclass
class Symbol:
    name: str
    value: int
    size: int
    info: int           # st_info (Bind<<4 | Type)
    shndx: int


@dataclass
class ElfImage:
    data: bytes = b""
    is_aarch64: bool = False
    entry: int = 0
    segments: List[Segment] = field(default_factory=list)
    sections: Dict[str, dict] = field(default_factory=dict)   # name -> {offset,size,addr,type}
    dynsyms: Dict[str, Symbol] = field(default_factory=dict)  # name -> Symbol
    relocs: List = field(default_factory=list)                # (site_vaddr, target_vaddr, kind)
    init: int = 0            # DT_INIT (vaddr des Konstruktors, 0 = keiner)
    init_array: int = 0      # DT_INIT_ARRAY (vaddr der Zeiger-Tabelle)
    init_arraysz: int = 0    # DT_INIT_ARRAYSZ (Groesse in Bytes)
    needed: List[str] = field(default_factory=list)   # DT_NEEDED Abhaengigkeiten
    soname: str = ""         # DT_SONAME

    # ---- Parsing ----------------------------------------------------------
    @classmethod
    def parse(cls, data: bytes) -> "ElfImage":
        if len(data) < 64 or data[:4] != b"\x7fELF":
            raise ValueError("kein ELF (magic fehlt)")
        ei_class, ei_data = data[4], data[5]
        if ei_class != 2:
            raise ValueError("nur ELF64 unterstützt")
        if ei_data != 1:
            raise ValueError("nur Little-Endian unterstützt")

        (e_type, e_machine, e_version, e_entry, e_phoff, e_shoff, e_flags,
         e_ehsize, e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx) = \
            struct.unpack_from("<HHIQQQIHHHHHH", data, 16)

        img = cls(data=data, is_aarch64=(e_machine == EM_AARCH64), entry=e_entry)

        # Program-Header (Segmente)
        for i in range(e_phnum):
            off = e_phoff + i * e_phentsize
            if off + 56 > len(data):
                break
            (p_type, p_flags, p_offset, p_vaddr, p_paddr,
             p_filesz, p_memsz, p_align) = struct.unpack_from("<IIQQQQQQ", data, off)
            if p_type == PT_LOAD:
                img.segments.append(Segment(
                    vaddr=p_vaddr, offset=p_offset, filesz=p_filesz,
                    memsz=p_memsz, flags=p_flags, align=p_align))

        # Section-Header (optional) -> Namen via shstrtab
        if e_shoff and e_shnum and e_shstrndx < e_shnum:
            secs = []
            for i in range(e_shnum):
                off = e_shoff + i * e_shentsize
                if off + 64 > len(data):
                    break
                (sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size,
                 sh_link, sh_info, sh_addralign, sh_entsize) = \
                    struct.unpack_from("<IIQQQQIIQQ", data, off)
                secs.append(dict(name_off=sh_name, type=sh_type, addr=sh_addr,
                                 offset=sh_offset, size=sh_size, link=sh_link,
                                 entsize=sh_entsize))
            shstr = secs[e_shstrndx]
            strtab = data[shstr["offset"]:shstr["offset"] + shstr["size"]]

            def _name(n_off: int, tab: bytes) -> str:
                end = tab.find(b"\x00", n_off)
                return tab[n_off:end].decode("utf-8", "replace") if end >= 0 else ""

            by_name = {}
            for s in secs:
                nm = _name(s["name_off"], strtab)
                s["name"] = nm
                by_name[nm] = s
                img.sections[nm] = {k: s[k] for k in ("offset", "size", "addr", "type")}

            # .dynsym + .dynstr (exportierte Symbole)
            dsym = by_name.get(".dynsym")
            dstr = by_name.get(".dynstr")
            if dsym and dstr and dsym["entsize"] >= 24:
                dstr_tab = data[dstr["offset"]:dstr["offset"] + dstr["size"]]
                n = dsym["size"] // dsym["entsize"]
                for i in range(n):
                    off = dsym["offset"] + i * dsym["entsize"]
                    if off + 24 > len(data):
                        break
                    st_name, st_info, st_other, st_shndx, st_value, st_size = \
                        struct.unpack_from("<IBBHQQ", data, off)
                    nm = _name(st_name, dstr_tab)
                    if nm:
                        img.dynsyms[nm] = Symbol(name=nm, value=st_value,
                                                 size=st_size, info=st_info,
                                                 shndx=st_shndx)
        try:
            if not img.dynsyms:
                _parse_dynsyms_from_dynamic(img, data)
        except Exception:
            pass
        try:
            _parse_dyn_relocs(img, data)
        except Exception:
            pass
        try:
            _parse_init_tags(img, data)
        except Exception:
            pass
        return img

    @classmethod
    def from_file(cls, path: str) -> "ElfImage":
        with open(path, "rb") as f:
            return cls.parse(f.read())

    # ---- Convenience ------------------------------------------------------
    def memory_map(self) -> List[dict]:
        """Memory-Map fürs Native-Studio-Outline (Segmente + Permissions)."""
        return [dict(vaddr=s.vaddr, memsz=s.memsz, perms=s.perm_str()) for s in self.segments]

    def symbol(self, name: str) -> Optional[Symbol]:
        return self.dynsyms.get(name)

    def vaddr_to_offset(self, vaddr: int) -> Optional[int]:
        """Mappt eine virtuelle Adresse ueber PT_LOAD auf den Datei-Offset (oder None)."""
        v = int(vaddr)
        for seg in self.segments:
            if seg.vaddr <= v < seg.vaddr + seg.filesz:
                return seg.offset + (v - seg.vaddr)
        return None

    def offset_to_vaddr(self, offset: int) -> Optional[int]:
        """Inverse Zuordnung Datei-Offset -> virtuelle Adresse (oder None)."""
        off = int(offset)
        for seg in self.segments:
            if seg.offset <= off < seg.offset + seg.filesz:
                return seg.vaddr + (off - seg.offset)
        return None

    def read_vaddr(self, vaddr: int, size: int) -> bytes:
        """Liest bis zu `size` Dateibytes ab virtueller Adresse `vaddr`."""
        v = int(vaddr)
        n = max(0, int(size))
        for seg in self.segments:
            if seg.vaddr <= v < seg.vaddr + seg.filesz:
                off = seg.offset + (v - seg.vaddr)
                avail = min(n, (seg.offset + seg.filesz) - off)
                return self.data[off:off + avail]
        return b""

    def elf_summary(self) -> dict:
        """Kompakte ELF-Metadaten fuer LibCarve & MCP (inkl. 16-KB-Alignment-Check)."""
        aligns = [int(s.align) for s in self.segments if getattr(s, "align", 0)]
        max_align = max(aligns, default=0)
        has_wx = any((s.flags & (PF_W | PF_X)) == (PF_W | PF_X) for s in self.segments)
        jni_on = self.dynsyms.get("JNI_OnLoad")
        jni_exports = [n for n, sym in self.dynsyms.items() if sym.value and n.startswith("Java_")]
        return {
            "is_aarch64": bool(self.is_aarch64),
            "entry": hex(self.entry),
            "soname": self.soname or "",
            "needed": list(self.needed),
            "segment_count": len(self.segments),
            "section_count": len(self.sections),
            "dynsym_count": sum(1 for sym in self.dynsyms.values() if sym.value > 0),
            "import_count": sum(1 for sym in self.dynsyms.values() if sym.value == 0 and sym.shndx == 0),
            "reloc_count": len(self.relocs),
            "max_align": max_align,
            "is_16kb_aligned": max_align >= 16384 or (all((s.vaddr % 16384) == (s.offset % 16384) for s in self.segments) and max_align == 0),
            "has_wx": has_wx,
            "jni_onload": hex(jni_on.value) if jni_on else None,
            "jni_export_count": len(jni_exports),
            "size_bytes": len(self.data),
        }


# ---- Dynamische Relokationen (PT_DYNAMIC-basiert, auch bei gestrippten Libs) ----
# Erfasst Daten-/Zeiger-Referenzen, die NICHT im Code als adrp stehen: vtable-Eintraege,
# typeinfo-Zeiger, GOT/PLT. So wird „wer referenziert dieses typeinfo/diese vtable?" sichtbar.
def _v2o(img, v):
    for sg in img.segments:
        if sg.vaddr <= v < sg.vaddr + sg.filesz:
            return sg.offset + (v - sg.vaddr)
    return None


def _sleb128(data: bytes, pos: int) -> tuple[int, int]:
    res = 0
    shift = 0
    while pos < len(data):
        b = data[pos]; pos += 1
        res |= (b & 0x7F) << shift
        shift += 7
        if not (b & 0x80):
            if b & 0x40:
                res -= (1 << shift)
            return res, pos
    return res, pos


def _uleb128(data: bytes, pos: int) -> tuple[int, int]:
    res = 0
    shift = 0
    while pos < len(data):
        b = data[pos]; pos += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, pos
        shift += 7
    return res, pos


def _read_pt_dynamic_tags(data: bytes) -> dict:
    e_phoff, = struct.unpack_from("<Q", data, 32)
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 54)
    dyn_off = dyn_sz = None
    for i in range(e_phnum):
        o = e_phoff + i * e_phentsize
        if o + 56 > len(data):
            break
        p_type, = struct.unpack_from("<I", data, o)
        if p_type == 2:
            p_offset, = struct.unpack_from("<Q", data, o + 8)
            p_filesz, = struct.unpack_from("<Q", data, o + 32)
            dyn_off, dyn_sz = p_offset, p_filesz
            break
    if dyn_off is None:
        return {}
    tags = {}
    for k in range(dyn_sz // 16):
        if dyn_off + (k + 1) * 16 > len(data):
            break
        tag, val = struct.unpack_from("<qQ", data, dyn_off + k * 16)
        if tag == 0:
            break
        tags[tag] = val
    return tags


def _parse_dynsyms_from_dynamic(img, data):
    """Fallback-Parser fuer gestrippte ELFs (`e_shoff == 0`): liest .dynsym direkt aus PT_DYNAMIC."""
    tags = _read_pt_dynamic_tags(data)
    symtab = tags.get(6)
    strtab = tags.get(5)
    strsz = int(tags.get(10, 0) or 0)
    syment = int(tags.get(11, 24) or 24)
    if not symtab or not strtab or syment < 24:
        return
    sym_off = _v2o(img, symtab)
    str_off = _v2o(img, strtab)
    if sym_off is None or str_off is None:
        return
    sym_count = 0
    if 4 in tags:  # DT_HASH -> nchain @ +4
        ho = _v2o(img, tags[4])
        if ho is not None and ho + 8 <= len(data):
            sym_count = struct.unpack_from("<II", data, ho)[1]
    if not sym_count and 0x6ffffef5 in tags:  # DT_GNU_HASH
        go = _v2o(img, tags[0x6ffffef5])
        if go is not None and go + 16 <= len(data):
            nbuckets, symoffset, bloom_sz, _ = struct.unpack_from("<IIII", data, go)
            buckets_off = go + 16 + bloom_sz * 8
            max_sym = symoffset
            for b in range(nbuckets):
                if buckets_off + (b + 1) * 4 <= len(data):
                    bv = struct.unpack_from("<I", data, buckets_off + b * 4)[0]
                    if bv > max_sym:
                        max_sym = bv
            if max_sym >= symoffset:
                chain_off = buckets_off + nbuckets * 4 + (max_sym - symoffset) * 4
                idx = max_sym
                while chain_off + 4 <= len(data) and idx < 100_000:
                    hv = struct.unpack_from("<I", data, chain_off)[0]
                    idx += 1
                    chain_off += 4
                    if hv & 1:
                        break
                sym_count = idx
    if not sym_count and str_off > sym_off:
        sym_count = min(65536, (str_off - sym_off) // syment)
    str_tab = data[str_off:str_off + strsz] if strsz > 0 else data[str_off:]
    for i in range(max(0, sym_count)):
        off = sym_off + i * syment
        if off + 24 > len(data):
            break
        st_name, st_info, _st_other, st_shndx, st_value, st_size = struct.unpack_from("<IBBHQQ", data, off)
        if st_name < len(str_tab):
            end = str_tab.find(b"\x00", st_name)
            nm = str_tab[st_name:end].decode("utf-8", "replace") if end >= 0 else ""
            if nm:
                img.dynsyms[nm] = Symbol(name=nm, value=st_value, size=st_size, info=st_info, shndx=st_shndx)


def _decode_aps2_relocs(img, data, ro, sz, in_load, symval):
    if sz < 4 or ro + 4 > len(data) or data[ro:ro + 4] != b"APS2":
        return
    pos = ro + 4
    end = min(len(data), ro + sz)
    nrelocs, pos = _uleb128(data, pos)
    r_offset, pos = _sleb128(data, pos)
    r_info = 0
    r_addend = 0
    done = 0
    while done < nrelocs and pos < end:
        cnt, pos = _uleb128(data, pos)
        flags, pos = _uleb128(data, pos)
        g_off_delta = 0
        if not (flags & 1):  # grouped by offset -> delta once
            g_off_delta, pos = _sleb128(data, pos)
        if not (flags & 2):
            r_info, pos = _sleb128(data, pos)
        if not (flags & 4):
            pass
        for _ in range(cnt):
            if pos >= end and done >= nrelocs:
                break
            if flags & 1:
                d_off, pos = _sleb128(data, pos)
                r_offset += d_off
            else:
                r_offset += g_off_delta
            if flags & 2:
                r_info, pos = _sleb128(data, pos)
            if flags & 4:
                d_add, pos = _sleb128(data, pos)
                r_addend += d_add
            rtype = r_info & 0xffffffff
            rsym = (r_info >> 32) & 0xffffffff
            tgt = None
            if rtype == 1027:
                tgt = r_addend
            elif rtype in (257, 1025, 1026):
                sv = symval(rsym)
                if sv:
                    tgt = sv + (r_addend if rtype == 257 else 0)
            if tgt is not None and in_load(tgt):
                img.relocs.append((r_offset, tgt, "reloc"))
            done += 1


def _parse_dyn_relocs(img, data):
    tags = _read_pt_dynamic_tags(data)
    if not tags:
        return
    rela, relasz = tags.get(7), tags.get(8, 0)
    jmprel, pltrelsz = tags.get(23), tags.get(2, 0)
    relr, relrsz = tags.get(0x23) or tags.get(0x6fffe000), tags.get(0x24) or tags.get(0x6fffe001, 0)
    and_rel, and_relsz = tags.get(0x6000000f), tags.get(0x60000010, 0)
    and_rela, and_relasz = tags.get(0x60000011), tags.get(0x60000012, 0)
    symtab, syment = tags.get(6), tags.get(11, 24)
    ranges = [(sg.vaddr, sg.vaddr + max(sg.memsz, sg.filesz)) for sg in img.segments]

    def in_load(a):
        return any(l <= a < h for l, h in ranges)

    def symval(idx):
        if not symtab:
            return 0
        so = _v2o(img, symtab + idx * syment)
        if so is None or so + 16 > len(data):
            return 0
        return struct.unpack_from("<Q", data, so + 8)[0]  # Elf64_Sym.st_value @+8

    def add_rela(region_vaddr, region_sz):
        ro = _v2o(img, region_vaddr)
        if ro is None:
            return
        for k in range(region_sz // 24):
            base = ro + k * 24
            if base + 24 > len(data):
                break
            r_offset, r_info, r_addend = struct.unpack_from("<QQq", data, base)
            rtype = r_info & 0xffffffff
            rsym = r_info >> 32
            tgt = None
            if rtype == 1027:                       # R_AARCH64_RELATIVE
                tgt = r_addend
            elif rtype in (257, 1025, 1026):        # ABS64 / GLOB_DAT / JUMP_SLOT
                sv = symval(rsym)
                if sv:
                    tgt = sv + (r_addend if rtype == 257 else 0)
            if tgt is not None and in_load(tgt):
                img.relocs.append((r_offset, tgt, "reloc"))

    if rela:
        add_rela(rela, relasz)
    if jmprel:
        add_rela(jmprel, pltrelsz)
    for areg, asz in ((and_rela, and_relasz), (and_rel, and_relsz)):
        if areg and asz:
            aro = _v2o(img, areg)
            if aro is not None:
                _decode_aps2_relocs(img, data, aro, asz, in_load, symval)
    # RELR (gepackte relative Relokationen) — vorsorglich, falls ein Build es nutzt
    if relr and relrsz:
        ro = _v2o(img, relr)
        if ro is not None:
            addr = 0
            for i in range(relrsz // 8):
                ent, = struct.unpack_from("<Q", data, ro + i * 8)
                if ent & 1 == 0:
                    addr = ent
                    off = _v2o(img, addr)
                    if off is not None and off + 8 <= len(data):
                        tgt, = struct.unpack_from("<Q", data, off)
                        if in_load(tgt):
                            img.relocs.append((addr, tgt, "reloc"))
                    addr += 8
                else:
                    a = addr
                    bits = ent >> 1
                    for b in range(63):
                        if bits & (1 << b):
                            off = _v2o(img, a + b * 8)
                            if off is not None and off + 8 <= len(data):
                                tgt, = struct.unpack_from("<Q", data, off)
                                if in_load(tgt):
                                    img.relocs.append((a + b * 8, tgt, "reloc"))
                    addr += 63 * 8


def _parse_init_tags(img, data):
    """Liest DT_INIT (12), DT_INIT_ARRAY (25), DT_INIT_ARRAYSZ (27) aus PT_DYNAMIC.
    So kann der Linker-Start die ELF-Konstruktoren (.init + .init_array) VOR JNI_OnLoad
    ausfuehren -- genau wie der echte Android-Linker (dlopen)."""
    e_phoff, = struct.unpack_from("<Q", data, 32)
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 54)
    dyn_off = dyn_sz = None
    for i in range(e_phnum):
        o = e_phoff + i * e_phentsize
        if o + 56 > len(data):
            break
        p_type, = struct.unpack_from("<I", data, o)
        if p_type == 2:  # PT_DYNAMIC
            p_offset, = struct.unpack_from("<Q", data, o + 8)
            p_filesz, = struct.unpack_from("<Q", data, o + 32)
            dyn_off, dyn_sz = p_offset, p_filesz
            break
    if dyn_off is None:
        return
    needed_offs = []
    soname_off = None
    strtab_vaddr = None
    strsz = 0
    for k in range(dyn_sz // 16):
        tag, val = struct.unpack_from("<qQ", data, dyn_off + k * 16)
        if tag == 0:
            break
        if tag == 1:          # DT_NEEDED
            needed_offs.append(int(val))
        elif tag == 5:        # DT_STRTAB
            strtab_vaddr = int(val)
        elif tag == 10:       # DT_STRSZ
            strsz = int(val)
        elif tag == 12:       # DT_INIT
            img.init = int(val)
        elif tag == 14:       # DT_SONAME
            soname_off = int(val)
        elif tag == 25:       # DT_INIT_ARRAY
            img.init_array = int(val)
        elif tag == 27:       # DT_INIT_ARRAYSZ
            img.init_arraysz = int(val)
    if strtab_vaddr is not None and (needed_offs or soname_off is not None):
        soff = _v2o(img, strtab_vaddr)
        if soff is not None and soff < len(data):
            max_end = min(len(data), soff + strsz) if strsz else len(data)
            dynstr = data[soff:max_end]

            def _read_dynstr(no: int) -> str:
                if no < 0 or no >= len(dynstr):
                    return ""
                end = dynstr.find(b"\x00", no)
                raw = dynstr[no:end] if end >= 0 else dynstr[no:]
                return raw.decode("utf-8", "replace")

            for no in needed_offs:
                nm = _read_dynstr(no)
                if nm and nm not in img.needed:
                    img.needed.append(nm)
            if soname_off is not None:
                img.soname = _read_dynstr(soname_off)
