# -*- coding: utf-8 -*-
"""Generische Tests für Android NDK (ALooper/AAssetManager), Bionic FORTIFY,
Unicorn Leaf-Trampolines, Bundle.getString & RTLD_DEFAULT dlsym.
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.java.dalvik import DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.fs_bridge import get_shared_fs
from core.java.fusion_dlopen import _SYS_HANDLE, install_native_dlopen
from core.java.native_link import NativeMethodTable
from core.java.objects import JObject, JString
from core.native.libc_stubs import install_libc_stubs, install_unicorn_leaf_trampolines
from core.native.ndk_android_stubs import (
    ALOOPER_POLL_CALLBACK,
    install_ndk_android_stubs,
)
from core.native.thread_scheduler import get_thread_scheduler
from services.native_emu_service import NativeEmuService
from services.native_ffi_service import NativeFfiService
from services.native_jni_env_service import NativeJniEnvService
from services.native_os_service import NativeOsService


def _mk_eng(backend: str = "arm64mini"):
    svc = NativeEmuService(publish=False)
    eng = svc.new_engine(backend=backend)
    ffi = NativeFfiService(publish=False)
    jni = NativeJniEnvService(publish=False)
    jni.install(eng, ffi, set_entry_reg=None)
    os_svc = NativeOsService(publish=False)
    os_svc.attach_env(eng)
    os_svc.install(eng)
    install_libc_stubs(eng, ffi)
    return svc, eng, ffi, jni, os_svc


def test_alooper_timerfd_callback_and_thread_wake():
    svc, eng, ffi, _jni, _os_svc = _mk_eng("arm64mini")
    ndk = install_ndk_android_stubs(eng, ffi)
    sched = get_thread_scheduler(eng)

    # ALooper_prepare -> Handle auf aktuellem Thread
    p_addr = ffi.stub_of(eng, "ALooper_prepare")
    assert p_addr
    h = eng.run_function(p_addr, (0,), maxins=200)
    assert h != 0
    assert eng.run_function(ffi.stub_of(eng, "ALooper_forThread"), (), maxins=200) == h

    # timerfd_create(CLOCK_MONOTONIC=1, TFD_NONBLOCK=0x800)
    tfd = eng.run_function(ffi.install_named_stub(eng, "timerfd_create"), (1, 0x800), maxins=200)
    assert tfd >= 3

    # Kleiner Callback: schreibt 0xCAFEBABE in data-Adresse und gibt 1 (keep fd) zurück
    cb_code = 0x520000
    data_ptr = 0x521000
    eng.mem.map(cb_code, 0x1000)
    eng.mem.map(data_ptr, 0x1000)
    eng.mem.write(data_ptr, b"\x00" * 16)
    # mov w9, #0xBABE; movk w9, #0xCAFE, lsl #16; str w9, [x2]; mov w0, #1; ret
    eng.mem.write(
        cb_code,
        struct.pack("<IIIII", 0x529757C9, 0x72B95FC9, 0xB9000049, 0x52800020, 0xD65F03C0),
    )

    rc = eng.run_function(ffi.stub_of(eng, "ALooper_addFd"), (h, tfd, 0, 1, cb_code, data_ptr), maxins=200)
    assert rc == 1

    # timerfd_settime (One-Shot 1ms) -> muss Looper als bereit markieren & One-Shot disarmen
    # struct itimerspec = {it_interval: {tv_sec=0, tv_nsec=0}, it_value: {tv_sec=0, tv_nsec=1_000_000}}
    ts_ptr = 0x522000
    eng.mem.map(ts_ptr, 0x1000)
    eng.mem.write(ts_ptr, struct.pack("<qqqq", 0, 0, 0, 1_000_000))
    assert eng.run_function(ffi.install_named_stub(eng, "timerfd_settime"), (tfd, 0, ts_ptr, 0), maxins=200) == 0
    assert ndk.loopers_by_handle[h]["fds"][tfd]["ready"] is True
    assert eng._os.fds[tfd]["armed"] is False

    # ALooper_pollOnce(-1, ...) muss Callback ausführen & ALOOPER_POLL_CALLBACK (-2) zurückgeben
    poll_ret = eng.run_function(ffi.stub_of(eng, "ALooper_pollOnce"), (0xFFFFFFFF, 0, 0, 0), maxins=2000)
    assert (poll_ret & 0xFFFFFFFF) == (ALOOPER_POLL_CALLBACK & 0xFFFFFFFF)
    assert int.from_bytes(eng.mem.read(data_ptr, 4), "little") == 0xCAFEBABE

    # Direktes nächstes pollOnce ohne erneutes timerfd_settime darf NICHT re-triggern (Timeout -3)
    poll_ret2 = eng.run_function(ffi.stub_of(eng, "ALooper_pollOnce"), (0, 0, 0, 0), maxins=2000)
    assert (poll_ret2 & 0xFFFFFFFF) == ((-3) & 0xFFFFFFFF)
    assert sched.active_tid == sched.main_tid


def test_aasset_manager_vfs_read_seek_buffer():
    _svc, eng, ffi, _jni, _os_svc = _mk_eng("arm64mini")
    fs = get_shared_fs(eng)
    payload = b"HELLO_FLUTTER_ASSET!"
    fs.add_file("/data/app/assets/flutter_assets/hello.txt", payload)
    install_ndk_android_stubs(eng, ffi)

    mgr = eng.run_function(ffi.stub_of(eng, "AAssetManager_fromJava"), (0x66000000, 0x1001), maxins=200)
    assert mgr != 0

    str_area = 0x530000
    read_buf = 0x531000
    eng.mem.map(str_area, 0x1000)
    eng.mem.map(read_buf, 0x1000)
    eng.mem.write(str_area, b"flutter_assets/hello.txt\x00")
    eng.mem.write(str_area + 0x100, b"missing/asset.bin\x00")

    assert eng.run_function(ffi.stub_of(eng, "AAssetManager_open"), (mgr, str_area + 0x100, 0), maxins=200) == 0

    asset = eng.run_function(ffi.stub_of(eng, "AAssetManager_open"), (mgr, str_area, 0), maxins=200)
    assert asset != 0
    assert eng.run_function(ffi.stub_of(eng, "AAsset_getLength"), (asset,), maxins=200) == len(payload)
    assert eng.run_function(ffi.stub_of(eng, "AAsset_isAllocated"), (asset,), maxins=200) == 0

    n1 = eng.run_function(ffi.stub_of(eng, "AAsset_read"), (asset, read_buf, 5), maxins=200)
    assert n1 == 5
    assert eng.mem.read(read_buf, 5) == b"HELLO"
    assert eng.run_function(ffi.stub_of(eng, "AAsset_getRemainingLength64"), (asset,), maxins=200) == len(payload) - 5

    new_pos = eng.run_function(ffi.stub_of(eng, "AAsset_seek"), (asset, 6, 0), maxins=200)
    assert new_pos == 6
    n2 = eng.run_function(ffi.stub_of(eng, "AAsset_read"), (asset, read_buf, 7), maxins=200)
    assert n2 == 7
    assert eng.mem.read(read_buf, 7) == b"FLUTTER"

    buf_ptr = eng.run_function(ffi.stub_of(eng, "AAsset_getBuffer"), (asset,), maxins=200)
    assert buf_ptr != 0
    assert eng.mem.read(buf_ptr, len(payload)) == payload
    assert eng.run_function(ffi.stub_of(eng, "AAsset_isAllocated"), (asset,), maxins=200) == 1
    assert eng.run_function(ffi.stub_of(eng, "AAsset_close"), (asset,), maxins=200) == 0


def test_bundle_getstring_returns_none_when_missing():
    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    b = JObject("Landroid/os/Bundle;", {"$map": {"present": "libapp.so"}})
    bb = JObject("Landroid/os/BaseBundle;", {"$map": {"k": "v"}})

    # 1-Arg getString: fehlende Keys müssen nach AOSP-Vertrag None (null) sein
    assert stubs.resolve("Landroid/os/Bundle;", "getString", "(Ljava/lang/String;)Ljava/lang/String;", [b, JString("missing")], False)[1] is None
    assert stubs.resolve("Landroid/os/BaseBundle;", "getString", "(Ljava/lang/String;)Ljava/lang/String;", [bb, JString("missing")], False)[1] is None

    # Vorhandener Key liefert JString
    hit = stubs.resolve("Landroid/os/Bundle;", "getString", "(Ljava/lang/String;)Ljava/lang/String;", [b, JString("present")], False)[1]
    assert isinstance(hit, JString) and hit.text == "libapp.so"
    hit2 = stubs.resolve("Landroid/os/BaseBundle;", "getString", "(Ljava/lang/String;)Ljava/lang/String;", [bb, JString("k")], False)[1]
    assert isinstance(hit2, JString) and hit2.text == "v"

    # 2-Arg getString mit Default
    dflt = stubs.resolve("Landroid/os/Bundle;", "getString", "(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;", [b, JString("missing"), JString("fallback")], False)[1]
    assert isinstance(dflt, JString) and dflt.text == "fallback"


def test_dlsym_rtld_default_returns_null_for_unknown_symbol():
    svc, eng, ffi, jni, _os_svc = _mk_eng("arm64mini")
    tbl = NativeMethodTable()
    install_native_dlopen(eng, ffi, svc, jni, tbl, vfs_read=lambda _p: None)

    svc.load_blob(eng, 0x8000, b"kUnknownDartSnapshotData\x00")
    svc.load_blob(eng, 0x8040, b"malloc\x00")
    svc.load_blob(eng, 0x8080, b"ALooper_prepare\x00")
    dlsym = eng.cpu.stub[ffi.stub_of(eng, "dlsym")]

    # RTLD_DEFAULT (0) auf unbekanntes Datensymbol -> 0 (KEIN Fake-FFI-Stub!)
    eng.cpu.x[0] = 0
    eng.cpu.x[1] = 0x8000
    dlsym(eng.cpu)
    assert int(eng.cpu.x[0]) == 0

    # RTLD_DEFAULT (0) auf registrierten libc/NDK-Handler -> echte Stub-Adresse
    eng.cpu.x[0] = 0
    eng.cpu.x[1] = 0x8040
    dlsym(eng.cpu)
    assert int(eng.cpu.x[0]) != 0

    eng.cpu.x[0] = 0
    eng.cpu.x[1] = 0x8080
    dlsym(eng.cpu)
    assert int(eng.cpu.x[0]) != 0

    # Expliziter System-Handle (_SYS_HANDLE) für malloc -> non-zero
    eng.cpu.x[0] = _SYS_HANDLE
    eng.cpu.x[1] = 0x8040
    dlsym(eng.cpu)
    assert int(eng.cpu.x[0]) != 0


def test_bionic_fortify_read_write_chk():
    svc, eng, ffi, _jni, _os_svc = _mk_eng("arm64mini")
    fs = get_shared_fs(eng)
    fs.add_file("/data/local/tmp/chk.txt", b"FORTIFY_OK")

    p_path = 0x540000
    p_out = 0x541000
    eng.mem.map(p_path, 0x1000)
    eng.mem.map(p_out, 0x1000)
    eng.mem.write(p_path, b"/data/local/tmp/chk.txt\x00")
    eng.mem.write(p_out, b"\x00" * 64)

    fd = eng.run_function(ffi.install_named_stub(eng, "open"), (p_path, 0, 0), maxins=200)
    assert fd >= 3
    n = eng.run_function(ffi.install_named_stub(eng, "__read_chk"), (fd, p_out, 10, 64), maxins=200)
    assert n == 10
    assert eng.mem.read(p_out, 10) == b"FORTIFY_OK"
    eng.run_function(ffi.install_named_stub(eng, "close"), (fd,), maxins=200)


def test_unicorn_leaf_trampolines_patch_after_wire_imports():
    pytest.importorskip("unicorn")
    _svc, eng, ffi, _jni, _os_svc = _mk_eng("unicorn")

    # Vor wire_imports gibt es noch keine allokierten Stubs -> patched == 0,
    # darf nachfolgendes Patching NICHT blockieren!
    assert install_unicorn_leaf_trampolines(eng, ffi) == 0

    for sym in ("memset", "__memset_chk", "memcpy", "__memcpy_chk", "pthread_mutex_lock", "pthread_cond_signal"):
        ffi.install_named_stub(eng, sym)

    patched = install_unicorn_leaf_trampolines(eng, ffi)
    assert patched >= 5
    for leaf in ("memset", "__memset_chk", "memcpy", "__memcpy_chk", "pthread_mutex_lock"):
        sa = ffi.stub_of(eng, leaf)
        assert sa and sa not in eng.cpu.stub

    # Condvar signal bleibt regulärer FFI-Stub
    sig_sa = ffi.stub_of(eng, "pthread_cond_signal")
    assert sig_sa and sig_sa in eng.cpu.stub
