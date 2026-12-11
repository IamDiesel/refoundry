# -*- coding: utf-8 -*-
"""Pflichttest Schritt 4c: Passiver TLS-Probe-Tap ohne BoringSSL-/libcurl-Seam."""
from __future__ import annotations

import os
import struct
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core.java.dex_loader import AndroidStubs
from core.java.fusion_loader import NativeFusionLoader
from core.java.net_recorder import NetLog
from core.native.tls_passive_tap import attach_tls_passive_tap, parse_tls_client_hello_sni
from services.native_emu_service import NativeEmuService
from services.native_ffi_service import NativeFfiService
from services.native_jni_env_service import NativeJniEnvService
from services.native_os_service import NativeOsService


def _build_tls_client_hello(hostname: str) -> bytes:
    hn = hostname.encode("ascii")
    sni_entry = b"\x00" + struct.pack(">H", len(hn)) + hn
    sni_list = struct.pack(">H", len(sni_entry)) + sni_entry
    ext_sni = struct.pack(">HH", 0x0000, len(sni_list)) + sni_list
    exts = struct.pack(">H", len(ext_sni)) + ext_sni
    ch_body = (
        b"\x03\x03"
        + (b"\x11" * 32)
        + b"\x00"
        + struct.pack(">HH", 2, 0x1301)
        + struct.pack(">BB", 1, 0)
        + exts
    )
    hs = b"\x01" + len(ch_body).to_bytes(3, "big") + ch_body
    return b"\x16\x03\x01" + struct.pack(">H", len(hs)) + hs


def test_fusion_loader_registers_zero_boringssl_or_libcurl_ffi_seams():
    svc = NativeEmuService(publish=False)
    eng = svc.new_engine()
    ffi = NativeFfiService(publish=False)
    jni = NativeJniEnvService(publish=False)
    stubs = AndroidStubs()
    _loader = NativeFusionLoader(
        svc=svc, eng=eng, jni=jni, table=None, ffi=ffi, stubs=stubs, pkg="com.example.app"
    )
    assert not hasattr(eng, "_boringssl_seam")
    assert not hasattr(eng, "_libcurl_seam")
    assert eng.cpu.stub == {}


def test_passive_tls_tap_captures_plaintext_without_mutating_registers_or_verify():
    # Minimaler AArch64-Code:
    # 0x1000 SSL_write(ssl, buf, num): mov x0, x2 ; ret
    # 0x1008 SSL_read(ssl, buf, num):  movz x0, #0x4f ('O') ; strb w0, [x1] ;
    #                                  movz x0, #0x4b ('K') ; strb w0, [x1, #1] ;
    #                                  movz x0, #2 ; ret
    # 0x1020 SSL_get_verify_result(ssl): movz x0, #18 ; ret (z.B. self-signed error X509_V_ERR_DEPTH_ZERO_SELF_SIGNED_CERT)
    # 0x1028 caller(): bl SSL_write ; bl SSL_read ; mov x19, x0 ; ret
    code_w = struct.pack("<II", 0xAA0203E0, 0xD65F03C0)
    code_r = struct.pack(
        "<IIIII",
        0xD28009E0,  # movz x0, #0x4f
        0x39000020,  # strb w0, [x1]
        0xD2800960,  # movz x0, #0x4b
        0x39000420,  # strb w0, [x1, #1]
        0xD2800040,  # movz x0, #2
    ) + struct.pack("<I", 0xD65F03C0)
    code_ver = struct.pack("<II", 0xD2800240, 0xD65F03C0)
    # 0x1028 caller(ssl, buf, num):
    #   stp x29, x30, [sp, #-16]!
    #   bl  0x1000 (SSL_write)
    #   bl  0x1008 (SSL_read)
    #   mov x19, x0
    #   ldp x29, x30, [sp], #16
    #   ret
    caller = struct.pack(
        "<IIIIII",
        0xA9BF7BFD,  # stp x29, x30, [sp, #-16]! @ 0x1028
        0x97FFFFF5,  # bl 0x1000 @ 0x102C
        0x97FFFFF6,  # bl 0x1008 @ 0x1030
        0xAA0003F3,  # mov x19, x0 @ 0x1034
        0xA8C17BFD,  # ldp x29, x30, [sp], #16 @ 0x1038
        0xD65F03C0,  # ret @ 0x103C
    )

    def _exec(with_tap: bool):
        svc = NativeEmuService(publish=False)
        eng = svc.new_engine()
        svc.load_blob(eng, 0x1000, code_w)
        svc.load_blob(eng, 0x1008, code_r)
        svc.load_blob(eng, 0x1020, code_ver)
        svc.load_blob(eng, 0x1028, caller)

        req = b"POST /api/login HTTP/1.1\r\nHost: auth.example.org\r\n\r\nhello"
        tx_buf = 0x200000
        rx_buf = 0x201000
        eng.mem.write(tx_buf, req)
        eng.mem.write(rx_buf, b"\x00" * 16)

        tap_log = []
        net_log = NetLog()
        if with_tap:
            attach_tls_passive_tap(
                eng,
                ssl_write_va=0x1000,
                ssl_read_va=0x1008,
                net_log=net_log,
                tap_log=tap_log,
            )

        eng.cpu.x[0] = 0x11112222
        eng.cpu.x[1] = tx_buf
        eng.cpu.x[2] = len(req)
        eng.run_function(0x1000, args=(0x11112222, tx_buf, len(req)))
        w_ret = int(eng.cpu.x[0])

        # caller(ssl, rx_buf, 16): startet ab 0x1028 und ruft SSL_write & SSL_read auf
        eng.mem.write(rx_buf, b"\x00" * 16)
        eng.run_function(0x1028, args=(0x11112222, rx_buf, 16))
        r_regs = [int(eng.cpu.x[i]) for i in range(31)]
        r_mem = bytes(eng.mem.read(rx_buf, 8))

        # Verify-Result bleibt exakt ungefälscht (18 != 0)
        eng.run_function(0x1020, args=(0x11112222,))
        ver = int(eng.cpu.x[0])
        return w_ret, r_regs, r_mem, ver, tap_log, net_log

    w0, regs0, mem0, ver0, _, _ = _exec(with_tap=False)
    w1, regs1, mem1, ver1, tap_log, net_log = _exec(with_tap=True)

    assert w0 == w1
    assert regs0 == regs1
    assert mem0 == mem1 and mem1.startswith(b"OK")
    assert ver0 == ver1 == 18

    kinds = [e["kind"] for e in tap_log]
    assert kinds == ["SSL_write", "SSL_write", "SSL_read"]
    assert tap_log[0]["data"].startswith(b"POST /api/login")
    assert tap_log[-1]["data"] == b"OK"
    assert any(e["req"].origin == "native_tls_passive_tap" and e["req"].method == "POST" for e in net_log.entries)


def test_encrypted_tls_socket_logs_honest_sni_summary_without_fake_http():
    ch = _build_tls_client_hello("api.example.org")
    assert parse_tls_client_hello_sni(ch) == "api.example.org"

    svc = NativeEmuService(publish=False)
    eng = svc.new_engine()
    os_svc = NativeOsService(publish=False)
    os_svc.attach_env(eng)
    os_svc.install(eng)
    nlog = NetLog()
    eng._os.net_log = nlog

    cpu = eng.cpu
    # socket(AF_INET=2, SOCK_STREAM=1, 0)
    cpu.x[0], cpu.x[1], cpu.x[2], cpu.x[8] = 2, 1, 0, 198
    eng._os.handler.dispatch(198, cpu, eng.mem, None)
    fd = int(cpu.x[0])
    assert fd >= 3

    # connect(fd, sockaddr_in(93.184.216.34:443), 16)
    sa_ptr = 0x210000
    eng.mem.write(sa_ptr, struct.pack("<H", 2) + struct.pack(">H", 443) + bytes([93, 184, 216, 34]) + b"\x00" * 8)
    cpu.x[0], cpu.x[1], cpu.x[2], cpu.x[8] = fd, sa_ptr, 16, 203
    eng._os.handler.dispatch(203, cpu, eng.mem, None)

    # sendto(fd, client_hello, len(ch))
    tx_ptr = 0x211000
    eng.mem.write(tx_ptr, ch)
    cpu.x[0], cpu.x[1], cpu.x[2], cpu.x[3], cpu.x[8] = fd, tx_ptr, len(ch), 0, 206
    eng._os.handler.dispatch(206, cpu, eng.mem, None)

    # Application Data TLS Record (Typ 0x17) -> behaelt gelernten SNI
    app_data = b"\x17\x03\x03\x00\x20" + (b"\xaa" * 32)
    eng.mem.write(tx_ptr, app_data)
    cpu.x[0], cpu.x[1], cpu.x[2], cpu.x[3], cpu.x[8] = fd, tx_ptr, len(app_data), 0, 206
    eng._os.handler.dispatch(206, cpu, eng.mem, None)

    assert len(nlog.entries) == 2
    assert nlog.entries[0]["req"].origin == "native_socket"
    assert nlog.entries[0]["resp"].code == 0
    assert f"TLS -> api.example.org:443 ({len(ch)} Bytes verschlüsselt)" == nlog.entries[0]["resp"].message
    assert f"TLS -> api.example.org:443 ({len(app_data)} Bytes verschlüsselt)" == nlog.entries[1]["resp"].message
