# -*- coding: utf-8 -*-
"""Tests fuer Paket 3: Native Linux Eventloop (pipe2, eventfd2, timerfd, epoll, ppoll, memfd) & POSIX-Stubs."""
import struct

from core.native import iface
from core.native import linux_abi as _abi
from core.native.engine_arm64 import Arm64Engine
from core.native.libc_stubs import install_libc_stubs
from services.native_ffi_service import NativeFfiService
from services.native_os_service import NativeOsService


_M64 = (1 << 64) - 1
_SCRATCH = 0x70000


def _mk_os_eng():
    eng = Arm64Engine(backend="arm64mini")
    os_svc = NativeOsService(publish=False)
    os_svc.install(eng)
    return eng, eng.cpu


def _svc(cpu, nr, *args):
    for i, a in enumerate(args):
        cpu.x[i] = int(a) & _M64
    cpu.x[8] = int(nr) & _M64
    cpu._svc_hook(cpu)
    return int(cpu.x[0])


def test_pipe2_epoll_pwait_and_close():
    eng, cpu = _mk_os_eng()
    fds_ptr = _SCRATCH
    ev_in = _SCRATCH + 0x40
    ev_out = _SCRATCH + 0x80
    wbuf = _SCRATCH + 0x100
    rbuf = _SCRATCH + 0x140

    assert _svc(cpu, _abi.NR_PIPE2, fds_ptr, _abi.O_NONBLOCK) == 0
    rfd, wfd = struct.unpack("<ii", bytes(cpu.m.rb(fds_ptr, 8)))
    assert rfd >= 3 and wfd > rfd

    epfd = _svc(cpu, _abi.NR_EPOLL_CREATE1, _abi.EFD_CLOEXEC)
    assert epfd >= 3

    # 16-Byte AArch64 struct epoll_event (<IIQ)
    cpu.m.wb(ev_in, struct.pack("<IIQ", _abi.EPOLLIN, 0, 0xCAFEBABE))
    assert _svc(cpu, _abi.NR_EPOLL_CTL, epfd, _abi.EPOLL_CTL_ADD, rfd, ev_in) == 0

    # Vor dem Schreiben ist Pipe noch leer -> 0 ready
    assert _svc(cpu, _abi.NR_EPOLL_PWAIT, epfd, ev_out, 4, 0, 0, 8) == 0

    # In Pipe schreiben -> rfd wird EPOLLIN-bereit mit exakt u64 data
    cpu.m.wb(wbuf, b"hello")
    assert _svc(cpu, _abi.NR_WRITE, wfd, wbuf, 5) == 5
    nready = _svc(cpu, _abi.NR_EPOLL_PWAIT, epfd, ev_out, 4, 0, 0, 8)
    assert nready == 1
    hit_ev, _pad, hit_data = struct.unpack("<IIQ", bytes(cpu.m.rb(ev_out, 16)))
    assert (hit_ev & _abi.EPOLLIN) != 0 and hit_data == 0xCAFEBABE

    assert _svc(cpu, _abi.NR_READ, rfd, rbuf, 16) == 5
    assert bytes(cpu.m.rb(rbuf, 5)) == b"hello"
    assert _svc(cpu, _abi.NR_EPOLL_PWAIT, epfd, ev_out, 4, 0, 0, 8) == 0

    # Write-End schliessen -> rfd liefert EPOLLHUP
    assert _svc(cpu, _abi.NR_CLOSE, wfd) == 0
    assert _svc(cpu, _abi.NR_EPOLL_PWAIT, epfd, ev_out, 4, 0, 0, 8) == 1
    hit_ev2, _, _ = struct.unpack("<IIQ", bytes(cpu.m.rb(ev_out, 16)))
    assert (hit_ev2 & _abi.EPOLLHUP) != 0


def test_eventfd2_semaphore_and_timerfd_and_memfd():
    eng, cpu = _mk_os_eng()
    val_ptr = _SCRATCH + 0x200
    ts_ptr = _SCRATCH + 0x240
    ev_in = _SCRATCH + 0x280
    ev_out = _SCRATCH + 0x2C0

    # eventfd2(init=2, EFD_SEMAPHORE)
    efd = _svc(cpu, _abi.NR_EVENTFD2, 2, _abi.EFD_SEMAPHORE)
    assert efd >= 3
    assert _svc(cpu, _abi.NR_READ, efd, val_ptr, 8) == 8
    assert struct.unpack("<Q", bytes(cpu.m.rb(val_ptr, 8)))[0] == 1
    cpu.m.wb(val_ptr, struct.pack("<Q", 4))
    assert _svc(cpu, _abi.NR_WRITE, efd, val_ptr, 8) == 8
    assert _svc(cpu, _abi.NR_READ, efd, val_ptr, 8) == 8
    assert struct.unpack("<Q", bytes(cpu.m.rb(val_ptr, 8)))[0] == 1

    # timerfd_create + timerfd_settime + clock advance via _clock_ns
    tfd = _svc(cpu, _abi.NR_TIMERFD_CREATE, _abi.CLOCK_MONOTONIC, 0)
    assert tfd >= 3
    epfd = _svc(cpu, _abi.NR_EPOLL_CREATE1, 0)
    cpu.m.wb(ev_in, struct.pack("<IIQ", _abi.EPOLLIN, 0, 0x11223344))
    assert _svc(cpu, _abi.NR_EPOLL_CTL, epfd, _abi.EPOLL_CTL_ADD, tfd, ev_in) == 0

    # Arm 5s relative timer (interval=0, value=5s)
    cpu.m.wb(ts_ptr, struct.pack("<qqqq", 0, 0, 5, 0))
    assert _svc(cpu, _abi.NR_TIMERFD_SETTIME, tfd, 0, ts_ptr, 0) == 0
    assert _svc(cpu, _abi.NR_EPOLL_PWAIT, epfd, ev_out, 4, 0, 0, 8) == 0

    # Zeit auf +6s vorstellen -> timerfd feuert & liefert 1 Ablauf
    eng._os.env.advance_clock(6_000_000_000)
    assert _svc(cpu, _abi.NR_EPOLL_PWAIT, epfd, ev_out, 4, 0, 0, 8) == 1
    assert _svc(cpu, _abi.NR_READ, tfd, val_ptr, 8) == 8
    assert struct.unpack("<Q", bytes(cpu.m.rb(val_ptr, 8)))[0] == 1

    # memfd_create -> write / lseek / read / fstat
    nm_ptr = _SCRATCH + 0x300
    cpu.m.wb(nm_ptr, b"jit-slab\x00")
    mfd = _svc(cpu, _abi.NR_MEMFD_CREATE, nm_ptr, 0)
    assert mfd >= 3
    cpu.m.wb(val_ptr, b"ABCD1234")
    assert _svc(cpu, _abi.NR_WRITE, mfd, val_ptr, 8) == 8
    assert _svc(cpu, _abi.NR_LSEEK, mfd, 2, 0) == 2
    assert _svc(cpu, _abi.NR_READ, mfd, val_ptr + 0x10, 6) == 6
    assert bytes(cpu.m.rb(val_ptr + 0x10, 6)) == b"CD1234"


def test_libc_posix_semaphores_and_getaddrinfo():
    eng = Arm64Engine(backend="arm64mini")
    os_svc = NativeOsService(publish=False)
    os_svc.install(eng)
    ffi = NativeFfiService(publish=False)
    install_libc_stubs(eng, ffi)
    for nm in (
        "sem_init", "sem_wait", "sem_trywait", "sem_post", "sem_getvalue", "sem_destroy",
        "getaddrinfo", "freeaddrinfo", "gai_strerror", "pipe2", "epoll_create1", "epoll_ctl", "epoll_wait",
    ):
        ffi.install_named_stub(eng, nm)

    eng.mem.map(0x410000, 0x4000, iface.PERM_R | iface.PERM_W | iface.PERM_X)
    sem_p = 0x410100
    val_p = 0x410140
    assert eng.run_function(ffi.stub_of(eng, "sem_init"), (sem_p, 0, 1), maxins=500) == 0
    assert eng.run_function(ffi.stub_of(eng, "sem_wait"), (sem_p,), maxins=500) == 0
    assert eng.run_function(ffi.stub_of(eng, "sem_getvalue"), (sem_p, val_p), maxins=500) == 0
    assert struct.unpack("<i", bytes(eng.cpu.m.rb(val_p, 4)))[0] == 0
    # sem_trywait auf 0 liefert -1 (EAGAIN)
    assert eng.run_function(ffi.stub_of(eng, "sem_trywait"), (sem_p,), maxins=500) == _M64
    assert eng.run_function(ffi.stub_of(eng, "sem_post"), (sem_p,), maxins=500) == 0
    assert eng.run_function(ffi.stub_of(eng, "sem_getvalue"), (sem_p, val_p), maxins=500) == 0
    assert struct.unpack("<i", bytes(eng.cpu.m.rb(val_p, 4)))[0] == 1
    assert eng.run_function(ffi.stub_of(eng, "sem_destroy"), (sem_p,), maxins=500) == 0

    node_p = 0x410200
    svc_p = 0x410220
    res_p = 0x410240
    eng.cpu.m.wb(node_p, b"localhost\x00")
    eng.cpu.m.wb(svc_p, b"8443\x00")
    assert eng.run_function(ffi.stub_of(eng, "getaddrinfo"), (node_p, svc_p, 0, res_p), maxins=500) == 0
    ai_ptr = struct.unpack("<Q", bytes(eng.cpu.m.rb(res_p, 8)))[0]
    assert ai_ptr != 0
    _flags, fam, _st, _pr, addrlen, _pad, sa_ptr, _canon, _nxt = struct.unpack("<iiiiIIQQQ", bytes(eng.cpu.m.rb(ai_ptr, 48)))
    assert fam == 2 and addrlen == 16 and sa_ptr != 0
    sa_fam = struct.unpack("<H", bytes(eng.cpu.m.rb(sa_ptr, 2)))[0]
    sa_port = struct.unpack(">H", bytes(eng.cpu.m.rb(sa_ptr + 2, 2)))[0]
    sa_ip = bytes(eng.cpu.m.rb(sa_ptr + 4, 4))
    assert sa_fam == 2 and sa_port == 8443 and sa_ip == b"\x7f\x00\x00\x01"
    assert eng.run_function(ffi.stub_of(eng, "freeaddrinfo"), (ai_ptr,), maxins=500) == 0
    err_ptr = eng.run_function(ffi.stub_of(eng, "gai_strerror"), (1,), maxins=500)
    assert err_ptr != 0
