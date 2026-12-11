# -*- coding: utf-8 -*-
"""core.java.axml_parser — Reiner Python-Parser fuer Android Binary XML (AXML) & resources.arsc.

Erlaubt das direkte Inflaten & Ressourcen-Resolving roher APKs ohne vorangehendes ``apktool d``:
- ``parse_axml(raw, id_to_name=None) -> xml.etree.ElementTree.Element`` (Chunk 0x0003)
- ``parse_arsc(raw) -> dict`` (Chunk 0x0002: id_to_name, id_to_type, strings, colors, dimens, styles)
"""
from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

RES_NULL_TYPE = 0x0000
RES_STRING_POOL_TYPE = 0x0001
RES_TABLE_TYPE = 0x0002
RES_XML_TYPE = 0x0003

RES_XML_START_NAMESPACE_TYPE = 0x0100
RES_XML_END_NAMESPACE_TYPE = 0x0101
RES_XML_START_ELEMENT_TYPE = 0x0102
RES_XML_END_ELEMENT_TYPE = 0x0103
RES_XML_CDATA_TYPE = 0x0104
RES_XML_RESOURCE_MAP_TYPE = 0x0180

RES_TABLE_PACKAGE_TYPE = 0x0200
RES_TABLE_TYPE_TYPE = 0x0201
RES_TABLE_TYPE_SPEC_TYPE = 0x0202

_NS_ANDROID_URI = "http://schemas.android.com/apk/res/android"
_NS_APP_URI = "http://schemas.android.com/apk/res-auto"

_DIMEN_UNITS = ("px", "dp", "sp", "pt", "in", "mm")
_RADIX_MULTS = (1.0, 1.0 / (1 << 7), 1.0 / (1 << 15), 1.0 / (1 << 23))


def is_binary_xml(raw: bytes) -> bool:
    return isinstance(raw, (bytes, bytearray)) and len(raw) >= 8 and struct.unpack_from("<H", raw, 0)[0] == RES_XML_TYPE


def is_arsc(raw: bytes) -> bool:
    return isinstance(raw, (bytes, bytearray)) and len(raw) >= 8 and struct.unpack_from("<H", raw, 0)[0] == RES_TABLE_TYPE


def _read_len_utf8(buf: bytes, off: int) -> Tuple[int, int]:
    if off >= len(buf):
        return 0, off
    b = buf[off]
    off += 1
    if b & 0x80 and off < len(buf):
        b2 = buf[off]
        off += 1
        return ((b & 0x7F) << 8) | b2, off
    return b, off


def _read_len_utf16(buf: bytes, off: int) -> Tuple[int, int]:
    if off + 2 > len(buf):
        return 0, off
    v = struct.unpack_from("<H", buf, off)[0]
    off += 2
    if v & 0x8000 and off + 2 <= len(buf):
        v2 = struct.unpack_from("<H", buf, off)[0]
        off += 2
        return ((v & 0x7FFF) << 16) | v2, off
    return v, off


def parse_string_pool(data: bytes, chunk_off: int) -> List[str]:
    """Dekodiert einen Android ResStringPool Chunk (UTF-8 und UTF-16)."""
    if chunk_off + 28 > len(data):
        return []
    ctype, hdr_sz, chunk_sz = struct.unpack_from("<HHI", data, chunk_off)
    if ctype != RES_STRING_POOL_TYPE:
        return []
    str_cnt, style_cnt, flags, strings_start, _styles_start = struct.unpack_from("<5I", data, chunk_off + 8)
    is_utf8 = bool(flags & 0x00000100)
    idx_base = chunk_off + hdr_sz
    pool_base = chunk_off + strings_start
    end_limit = min(len(data), chunk_off + chunk_sz)
    out: List[str] = []
    for i in range(str_cnt):
        if idx_base + (i + 1) * 4 > end_limit:
            out.append("")
            continue
        rel = struct.unpack_from("<I", data, idx_base + i * 4)[0]
        soff = pool_base + rel
        if soff >= end_limit:
            out.append("")
            continue
        if is_utf8:
            _, p = _read_len_utf8(data, soff)
            blen, p = _read_len_utf8(data, p)
            raw_s = data[p:min(end_limit, p + blen)]
            out.append(raw_s.decode("utf-8", "replace"))
        else:
            clen, p = _read_len_utf16(data, soff)
            raw_s = data[p:min(end_limit, p + clen * 2)]
            out.append(raw_s.decode("utf-16-le", "replace"))
    return out


def _decode_complex(raw_val: int, is_fraction: bool = False) -> str:
    mantissa = raw_val >> 8
    if mantissa & 0x800000:
        mantissa -= 0x1000000
    radix = (raw_val >> 4) & 0x3
    unit_idx = raw_val & 0xF
    val = float(mantissa) * _RADIX_MULTS[radix]
    if is_fraction:
        return f"{val * 100.0:g}%"
    unit = _DIMEN_UNITS[unit_idx] if unit_idx < len(_DIMEN_UNITS) else "px"
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val))}{unit}"
    return f"{val:.2f}{unit}".rstrip("0").rstrip(".")


def _format_res_value(
    vtype: int,
    vdata: int,
    strings: List[str],
    id_to_name: Optional[Dict[int, str]] = None,
    raw_str_idx: int = 0xFFFFFFFF,
) -> str:
    if vtype == 0x03:  # TYPE_STRING
        if 0 <= vdata < len(strings):
            return strings[vdata]
        return ""
    if raw_str_idx != 0xFFFFFFFF and 0 <= raw_str_idx < len(strings) and vtype == 0x00:
        return strings[raw_str_idx]
    if vtype in (0x01, 0x02):  # TYPE_REFERENCE / TYPE_ATTRIBUTE
        if vdata == 0:
            return "@null"
        if id_to_name and vdata in id_to_name:
            return id_to_name[vdata]
        prefix = "?" if vtype == 0x02 else "@"
        return f"{prefix}0x{vdata:08x}"
    if vtype == 0x04:  # TYPE_FLOAT
        fv = struct.unpack("<f", struct.pack("<I", vdata & 0xFFFFFFFF))[0]
        return f"{fv:g}"
    if vtype == 0x05:  # TYPE_DIMENSION
        return _decode_complex(vdata, is_fraction=False)
    if vtype == 0x06:  # TYPE_FRACTION
        return _decode_complex(vdata, is_fraction=True)
    if vtype == 0x12:  # TYPE_INT_BOOLEAN
        return "true" if vdata else "false"
    if vtype == 0x11:  # TYPE_INT_HEX
        return f"0x{vdata:x}"
    if 0x1C <= vtype <= 0x1F:  # COLOR_*
        return f"#{vdata & 0xFFFFFFFF:08x}"
    if vtype == 0x10:  # TYPE_INT_DEC
        sv = vdata - 0x100000000 if (vdata & 0x80000000) else vdata
        return str(sv)
    return str(vdata)


def parse_axml(raw: bytes, id_to_name: Optional[Dict[int, str]] = None) -> Optional[ET.Element]:
    """Parst Android Binary XML (0x0003) -> xml.etree.ElementTree.Element (oder None)."""
    if not is_binary_xml(raw):
        return None
    _ctype, hdr_sz, file_sz = struct.unpack_from("<HHI", raw, 0)
    limit = min(len(raw), file_sz if file_sz >= 8 else len(raw))
    pos = hdr_sz
    strings: List[str] = []
    res_ids: List[int] = []
    ns_stack: Dict[str, str] = {}
    root_el: Optional[ET.Element] = None
    el_stack: List[ET.Element] = []

    def _qname(ns_uri: str, local: str) -> str:
        if not ns_uri:
            return local
        return f"{{{ns_uri}}}{local}"

    while pos + 8 <= limit:
        ctype, chdr_sz, csize = struct.unpack_from("<HHI", raw, pos)
        if csize < 8 or pos + csize > limit:
            break
        if ctype == RES_STRING_POOL_TYPE:
            strings = parse_string_pool(raw, pos)
        elif ctype == RES_XML_RESOURCE_MAP_TYPE:
            n_ids = max(0, (csize - chdr_sz) // 4)
            res_ids = list(struct.unpack_from(f"<{n_ids}I", raw, pos + chdr_sz))
        elif ctype == RES_XML_START_NAMESPACE_TYPE and pos + chdr_sz + 8 <= limit:
            p_idx, u_idx = struct.unpack_from("<II", raw, pos + chdr_sz)
            pref = strings[p_idx] if p_idx < len(strings) else ""
            uri = strings[u_idx] if u_idx < len(strings) else ""
            if uri:
                ns_stack[pref] = uri
        elif ctype == RES_XML_START_ELEMENT_TYPE and pos + chdr_sz + 20 <= limit:
            ns_idx, nm_idx, attr_start, attr_sz, attr_cnt = struct.unpack_from("<IIHHH", raw, pos + chdr_sz)[:5]
            tag_name = strings[nm_idx] if nm_idx < len(strings) else "View"
            ns_uri = strings[ns_idx] if (ns_idx != 0xFFFFFFFF and ns_idx < len(strings)) else ""
            el = ET.Element(_qname(ns_uri, tag_name))
            aoff = pos + chdr_sz + attr_start
            step = max(20, attr_sz)
            for i in range(attr_cnt):
                cur = aoff + i * step
                if cur + 20 > pos + csize:
                    break
                a_ns_i, a_nm_i, a_raw_i, _vsz, _zero, a_vt, a_vd = struct.unpack_from("<IIIHBBI", raw, cur)
                aname = strings[a_nm_i] if a_nm_i < len(strings) else ""
                if not aname and i < len(res_ids) and a_nm_i < len(res_ids):
                    aname = f"attr_0x{res_ids[a_nm_i]:08x}"
                a_ns = strings[a_ns_i] if (a_ns_i != 0xFFFFFFFF and a_ns_i < len(strings)) else ""
                aval = _format_res_value(a_vt, a_vd, strings, id_to_name=id_to_name, raw_str_idx=a_raw_i)
                if aname:
                    el.set(_qname(a_ns, aname), aval)
            if el_stack:
                el_stack[-1].append(el)
            else:
                root_el = el
            el_stack.append(el)
        elif ctype == RES_XML_END_ELEMENT_TYPE:
            if el_stack:
                el_stack.pop()
        elif ctype == RES_XML_CDATA_TYPE and pos + chdr_sz + 4 <= limit:
            d_idx = struct.unpack_from("<I", raw, pos + chdr_sz)[0]
            txt = strings[d_idx] if d_idx < len(strings) else ""
            if el_stack and txt:
                el_stack[-1].text = (el_stack[-1].text or "") + txt
        pos += csize
    return root_el


def parse_arsc(raw: bytes) -> Dict[str, Any]:
    """Parst Android resources.arsc (0x0002) -> id_to_name, id_to_type, strings, colors, dimens, styles."""
    empty = {"id_to_name": {}, "id_to_type": {}, "strings": {}, "colors": {}, "dimens": {}, "styles": {}}
    if not is_arsc(raw) or len(raw) < 12:
        return empty
    _ctype, hdr_sz, file_sz = struct.unpack_from("<HHI", raw, 0)
    pkg_count = struct.unpack_from("<I", raw, 8)[0]
    limit = min(len(raw), file_sz if file_sz >= 12 else len(raw))
    global_pool: List[str] = []
    pos = hdr_sz
    out = dict(empty)
    id_to_name: Dict[int, str] = out["id_to_name"]
    id_to_type: Dict[int, str] = out["id_to_type"]
    strings_map: Dict[str, str] = out["strings"]
    colors_map: Dict[str, str] = out["colors"]
    dimens_map: Dict[str, str] = out["dimens"]
    styles_map: Dict[str, Dict[str, Any]] = out["styles"]

    parsed_pkgs = 0
    while pos + 8 <= limit:
        ctype, chdr_sz, csize = struct.unpack_from("<HHI", raw, pos)
        if csize < 8 or pos + csize > limit:
            break
        if ctype == RES_STRING_POOL_TYPE and not global_pool:
            global_pool = parse_string_pool(raw, pos)
        elif ctype == RES_TABLE_PACKAGE_TYPE and parsed_pkgs < max(1, pkg_count) and pos + 288 <= pos + csize:
            parsed_pkgs += 1
            pkg_id = struct.unpack_from("<I", raw, pos + 8)[0] & 0xFF
            type_str_off, _lpt, key_str_off = struct.unpack_from("<III", raw, pos + 268)[:3]
            type_names = parse_string_pool(raw, pos + type_str_off) if type_str_off else []
            key_names = parse_string_pool(raw, pos + key_str_off) if key_str_off else []

            p_end = pos + csize
            sub = pos + chdr_sz
            while sub + 8 <= p_end:
                st, shdr, ssz = struct.unpack_from("<HHI", raw, sub)
                if ssz < 8 or sub + ssz > p_end:
                    break
                if st == RES_TABLE_TYPE_TYPE and sub + 20 <= sub + ssz:
                    type_id = raw[sub + 8]
                    entry_cnt = struct.unpack_from("<I", raw, sub + 12)[0]
                    entries_start = struct.unpack_from("<I", raw, sub + 16)[0]
                    tname = type_names[type_id - 1] if 1 <= type_id <= len(type_names) else f"type{type_id}"
                    offsets_base = sub + shdr
                    data_base = sub + entries_start
                    for eid in range(entry_cnt):
                        if offsets_base + (eid + 1) * 4 > sub + ssz:
                            break
                        e_rel = struct.unpack_from("<I", raw, offsets_base + eid * 4)[0]
                        if e_rel == 0xFFFFFFFF:
                            continue
                        eoff = data_base + e_rel
                        if eoff + 8 > sub + ssz:
                            continue
                        _esz, eflags, key_idx = struct.unpack_from("<HHI", raw, eoff)
                        ename = key_names[key_idx] if key_idx < len(key_names) else f"entry_{eid}"
                        res_id = (pkg_id << 24) | (type_id << 16) | (eid & 0xFFFF)
                        id_to_type[res_id] = tname
                        id_to_name[res_id] = f"@{tname}/{ename}"
                        if eflags & 0x0001:  # FLAG_COMPLEX (Bag/Style)
                            if eoff + 16 <= sub + ssz:
                                parent_id, bag_cnt = struct.unpack_from("<II", raw, eoff + 8)
                                items_d: Dict[str, str] = {}
                                moff = eoff + 16
                                for _b in range(min(bag_cnt, 128)):
                                    if moff + 12 > sub + ssz:
                                        break
                                    m_attr, _msz, _mz, m_vt, m_vd = struct.unpack_from("<IHBBI", raw, moff)
                                    # Wait: ResTable_map is <I(name) H(size) B(res0) B(dataType) I(data)
                                    m_name_s = id_to_name.get(m_attr) or f"0x{m_attr:08x}"
                                    items_d[m_name_s.split("/")[-1]] = _format_res_value(m_vt, m_vd, global_pool, id_to_name=id_to_name)
                                    moff += 12
                                if tname == "style":
                                    p_ref = id_to_name.get(parent_id, "")
                                    styles_map[ename] = {"parent": p_ref.split("/")[-1] if p_ref else "", "items": items_d}
                        else:
                            if eoff + 16 <= sub + ssz:
                                _vsz, _vz, vt, vd = struct.unpack_from("<HBBI", raw, eoff + 8)
                                val_s = _format_res_value(vt, vd, global_pool, id_to_name=id_to_name)
                                if tname == "string":
                                    strings_map.setdefault(ename, val_s)
                                elif tname == "color":
                                    colors_map.setdefault(ename, val_s)
                                elif tname == "dimen":
                                    dimens_map.setdefault(ename, val_s)
                sub += ssz
        pos += csize
    return out
