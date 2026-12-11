# -*- coding: utf-8 -*-
"""core.native.tls_passive_tap — Passiver TLS-Probe-Tap ohne FFI-/Register-Fälschung (Schritt 4c).

Leitprinzip:
  - Ersetzt keine App-Funktion (`SSL_write`, `SSL_read`, `SSL_get_verify_result` bleiben original).
  - Schneidet an dynamisch geladenen `libssl*.so` per nicht-invasiver `eng.set_probe(...)`-Beobachtung
    Klartext an `SSL_write(ssl, buf, num)` (Eintritt) und `SSL_read(ssl, buf, num)` (Rücksprung via `lr`)
    mit, ohne Register, Flags, Speicher oder Returnwerte zu verändern.
  - Bietet einen reinen ClientHello-SNI-Parser (`parse_tls_client_hello_sni`) für die ehrliche Anzeige
    verschlüsselten Socket-Verkehrs (`TLS -> <SNI/IP>:<Port> (<N> Bytes verschlüsselt)`).
"""
from __future__ import annotations

import struct
from typing import Any, Callable, Dict, List, Optional

_M64 = (1 << 64) - 1
_MAX_TAP_READ = 1 << 20


def looks_like_tls_record(data: bytes) -> bool:
    """Erkennt TLS-Record-Header (Handshake/Alert/ChangeCipherSpec/ApplicationData)."""
    if not data or len(data) < 5:
        return False
    rec_type = data[0]
    maj, min_v = data[1], data[2]
    return rec_type in (0x14, 0x15, 0x16, 0x17) and maj == 0x03 and min_v in (0x00, 0x01, 0x02, 0x03, 0x04)


def parse_tls_client_hello_sni(data: bytes) -> Optional[str]:
    """Extrahiert den SNI-Hostnamen aus einem TLS ClientHello (Record Typ 0x16, Handshake 0x01)."""
    if not data or len(data) < 43:
        return None
    if data[0] != 0x16 or data[1] != 0x03:
        return None
    rec_len = struct.unpack_from(">H", data, 3)[0]
    pos = 5
    end = min(len(data), 5 + rec_len)
    if pos + 4 > end or data[pos] != 0x01:
        return None
    hs_len = int.from_bytes(data[pos + 1:pos + 4], "big")
    pos += 4
    end = min(end, pos + hs_len)
    # 2B client_version + 32B random
    pos += 34
    if pos >= end:
        return None
    sid_len = data[pos]
    pos += 1 + sid_len
    if pos + 2 > end:
        return None
    cs_len = struct.unpack_from(">H", data, pos)[0]
    pos += 2 + cs_len
    if pos >= end:
        return None
    comp_len = data[pos]
    pos += 1 + comp_len
    if pos + 2 > end:
        return None
    ext_total = struct.unpack_from(">H", data, pos)[0]
    pos += 2
    ext_end = min(end, pos + ext_total)
    while pos + 4 <= ext_end:
        ext_type, ext_len = struct.unpack_from(">HH", data, pos)
        pos += 4
        if pos + ext_len > ext_end:
            break
        if ext_type == 0x0000 and ext_len >= 5:
            list_len = struct.unpack_from(">H", data, pos)[0]
            ep = pos + 2
            eend = min(pos + ext_len, ep + list_len)
            while ep + 3 <= eend:
                name_type = data[ep]
                name_len = struct.unpack_from(">H", data, ep + 1)[0]
                ep += 3
                if ep + name_len > eend:
                    break
                if name_type == 0x00 and name_len > 0:
                    try:
                        host = data[ep:ep + name_len].decode("ascii", errors="strict")
                        if host and "." in host or host.isascii():
                            return host
                    except Exception:
                        pass
                ep += name_len
        pos += ext_len
    return None


def _mem_read(eng: Any, addr: int, n: int) -> bytes:
    if n <= 0 or not addr:
        return b""
    mem = getattr(eng, "mem", None) or getattr(getattr(eng, "cpu", None), "m", None)
    if mem is None:
        return b""
    if hasattr(mem, "read"):
        return bytes(mem.read(addr & _M64, n))
    if hasattr(mem, "rb"):
        return bytes(mem.rb(addr & _M64, n))
    return b""


def _s32(val: int) -> int:
    v = int(val) & 0xFFFFFFFF
    return v - 0x100000000 if (v & 0x80000000) else v


def _chain_probe(eng: Any, pc: int, probe_fn: Callable[[Any], None]) -> None:
    """Registriert einen nicht-invasiven Probe-Callback, ohne bestehende Probes zu verlieren."""
    probes = getattr(getattr(eng, "cpu", None), "probes", None)
    if probes is None:
        return
    prev = probes.get(pc)

    def _chained(cpu):
        if callable(prev):
            prev(cpu)
        probe_fn(cpu)

    _chained.__name__ = getattr(probe_fn, "__name__", "tls_probe")
    if hasattr(eng, "set_probe"):
        eng.set_probe(pc, _chained)
    else:
        probes[pc] = _chained


def _record_plaintext(state: Dict[str, Any], kind: str, ssl_ptr: int, data: bytes) -> None:
    ev = {
        "kind": kind,
        "ssl": hex(ssl_ptr & _M64),
        "len": len(data),
        "data": bytes(data),
        "origin": "native_tls_passive_tap",
    }
    state["events"].append(ev)
    ext = state.get("tap_log")
    if isinstance(ext, list):
        ext.append(ev)
    nlog = state.get("net_log")
    if nlog is not None and hasattr(nlog, "record"):
        try:
            from core.java.net_recorder import NetRequest, NetResponse
            if kind == "SSL_write":
                method = "TLS_WRITE"
                url = f"tls://ssl_{ssl_ptr & 0xFFFFFFFF:08x}/write"
                try:
                    from core.native.boringssl_seam import parse_http1_request
                    parsed = parse_http1_request(bytes(data))
                    if parsed is not None:
                        method = parsed["method"]
                        url = parsed["url"]
                except Exception:
                    pass
                nlog.record(
                    NetRequest(method, url, {"X-TLS-Tap": "SSL_write"}, bytes(data), origin="native_tls_passive_tap"),
                    NetResponse(0, {}, b"", f"passive_tap ({len(data)}B)"),
                )
            elif kind == "SSL_read":
                nlog.record(
                    NetRequest("TLS_READ", f"tls://ssl_{ssl_ptr & 0xFFFFFFFF:08x}/read", {"X-TLS-Tap": "SSL_read"}, b"", origin="native_tls_passive_tap"),
                    NetResponse(200, {}, bytes(data), f"passive_tap_read ({len(data)}B)"),
                )
        except Exception:
            pass


def resolve_ssl_export_addrs(img: Any, load_bias: int = 0) -> Dict[str, int]:
    """Ermittelt echte VA-Adressen von `SSL_write`/`SSL_read` aus den Symbolen eines ELF."""
    out: Dict[str, int] = {}
    if img is None:
        return out
    bias = int(load_bias or getattr(img, "load_bias", 0) or 0) & _M64
    for attr in ("dynsyms", "exports"):
        syms = getattr(img, attr, None)
        if not isinstance(syms, dict):
            continue
        for target in ("SSL_write", "SSL_read"):
            if target in out:
                continue
            sym = syms.get(target)
            if sym is None:
                continue
            val = getattr(sym, "value", sym)
            try:
                iv = int(val)
            except Exception:
                continue
            if iv > 0:
                out[target] = (bias + iv) & _M64
    return out


def attach_tls_passive_tap(
    eng: Any,
    img: Any = None,
    load_bias: int = 0,
    ssl_write_va: Optional[int] = None,
    ssl_read_va: Optional[int] = None,
    net_log: Any = None,
    tap_log: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Haengt einen streng nicht-invasiven Passive-Probe-Tap an echte SSL_write/SSL_read-Adressen.

    Weder Register (`x0..x30`, `sp`, `pc`, `nzcv`), Speicher noch Zertifikatspruefungen
    werden veraendert.
    """
    state = getattr(eng, "_tls_passive_tap", None)
    if not isinstance(state, dict):
        state = {
            "events": [],
            "tap_log": tap_log,
            "net_log": net_log,
            "hooked_addrs": {},
            "pending_reads": {},
        }
        eng._tls_passive_tap = state
    else:
        if net_log is not None:
            state["net_log"] = net_log
        if tap_log is not None:
            state["tap_log"] = tap_log

    addrs: Dict[str, int] = resolve_ssl_export_addrs(img, load_bias=load_bias)
    if ssl_write_va:
        addrs["SSL_write"] = int(ssl_write_va) & _M64
    if ssl_read_va:
        addrs["SSL_read"] = int(ssl_read_va) & _M64

    w_va = addrs.get("SSL_write")
    if w_va and w_va not in state["hooked_addrs"]:
        def _probe_ssl_write(cpu):
            ssl_ptr = int(cpu.x[0]) & _M64
            buf_ptr = int(cpu.x[1]) & _M64
            num = _s32(int(cpu.x[2]))
            if num <= 0:
                return
            take = min(num, _MAX_TAP_READ)
            data = _mem_read(eng, buf_ptr, take)
            _record_plaintext(state, "SSL_write", ssl_ptr, data)

        _chain_probe(eng, w_va, _probe_ssl_write)
        state["hooked_addrs"][w_va] = "SSL_write"

    r_va = addrs.get("SSL_read")
    if r_va and r_va not in state["hooked_addrs"]:
        def _probe_ssl_read_enter(cpu):
            ssl_ptr = int(cpu.x[0]) & _M64
            buf_ptr = int(cpu.x[1]) & _M64
            num = _s32(int(cpu.x[2]))
            ret_pc = int(cpu.lr) & _M64
            if num <= 0 or not buf_ptr or not ret_pc:
                return
            probes = getattr(getattr(eng, "cpu", None), "probes", None)
            if probes is None:
                return
            stack = state["pending_reads"].setdefault(ret_pc, [])
            prev_probe = probes.get(ret_pc) if not stack else None
            stack.append((ssl_ptr, buf_ptr, num, prev_probe))

            if len(stack) == 1:
                def _probe_ssl_read_return(ret_cpu):
                    st_list = state["pending_reads"].get(ret_pc)
                    if not st_list:
                        return
                    s_ptr, b_ptr, r_num, orig_prev = st_list.pop()
                    if not st_list:
                        state["pending_reads"].pop(ret_pc, None)
                        if orig_prev is not None:
                            probes[ret_pc] = orig_prev
                        else:
                            probes.pop(ret_pc, None)
                    ret_bytes = _s32(int(ret_cpu.x[0]))
                    if ret_bytes > 0:
                        take = min(ret_bytes, r_num, _MAX_TAP_READ)
                        data = _mem_read(eng, b_ptr, take)
                        _record_plaintext(state, "SSL_read", s_ptr, data)
                    if orig_prev is not None and not st_list:
                        orig_prev(ret_cpu)

                if hasattr(eng, "set_probe"):
                    eng.set_probe(ret_pc, _probe_ssl_read_return)
                else:
                    probes[ret_pc] = _probe_ssl_read_return

        _chain_probe(eng, r_va, _probe_ssl_read_enter)
        state["hooked_addrs"][r_va] = "SSL_read"

    return state
