# -*- coding: utf-8 -*-
"""Schritt 6.4: Kanonisches Object.getClass(), ISA-Paritaet (ldpsw/fcvt*) &
klassische Apps (`smartlock`, `stickermaker`, `babycam`) im Profil `faithful`.
"""
from __future__ import annotations

import gc
import pathlib
import struct
import pytest

from core.java.dalvik import DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.glass_runner import GlassAppRunner
from core.java.objects import JArray, JObject, JString
from core.java.seam_config import SeamConfig
from core.native.arm64mini import CPU, Mem

_REPO = pathlib.Path(__file__).resolve().parent.parent


def test_step6_4_canonical_getclass_and_component_type():
    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    obj = JObject("Lcom/example/Sample;", {})
    cls_from_getclass = stubs._obj_class_obj(obj)
    cls_from_intern = vm.intern_class("Lcom/example/Sample;")
    cls_from_dotted = vm.intern_class("com.example.Sample")
    assert cls_from_getclass is cls_from_intern
    assert cls_from_intern is cls_from_dotted

    arr_obj = JArray("[Ljava/lang/String;", [])
    arr_cls = stubs._obj_class_obj(arr_obj)
    assert arr_cls is vm.intern_class("[Ljava/lang/String;")
    comp = stubs._cls_getcomponenttype([arr_cls])
    assert comp is stubs._obj_class_obj(JString("abc"))


def test_step6_4_arm64mini_ldpsw_and_fcvt_parity_against_unicorn():
    pytest.importorskip("unicorn")
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_CPACR_EL1, UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3, UC_ARM64_REG_X4, UC_ARM64_REG_Q0, UC_ARM64_REG_Q1

    # Assemble bytes:
    # 0x1000: ldpsw x1, x2, [x0]     -> 0x69400801
    # 0x1004: fcvtpu x3, d0          -> 0x9e690003
    # 0x1008: fcvtms x4, d1          -> 0x9e700024
    # 0x100C: ret                    -> 0xd65f03c0
    code = struct.pack("<IIII", 0x69400801, 0x9E690003, 0x9E700024, 0xD65F03C0)
    data = struct.pack("<ii", -42, 1337)
    d0 = struct.pack("<d", 12.25) + b"\x00" * 8   # ceil(12.25) = 13
    d1 = struct.pack("<d", -3.2) + b"\x00" * 8    # floor(-3.2) = -4 (two's comp)

    # arm64mini
    mem = Mem()
    mem.wb(0x1000, code)
    mem.wb(0x2000, data)
    cpu = CPU(mem, stub={})
    cpu.v[0][:] = d0
    cpu.v[1][:] = d1
    cpu.run(0x1000, args=(0x2000,))

    # unicorn
    uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    uc.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
    uc.mem_map(0x1000, 0x1000)
    uc.mem_map(0x2000, 0x1000)
    uc.mem_write(0x1000, code)
    uc.mem_write(0x2000, data)
    uc.reg_write(UC_ARM64_REG_X0, 0x2000)
    uc.reg_write(UC_ARM64_REG_Q0, int.from_bytes(d0, "little"))
    uc.reg_write(UC_ARM64_REG_Q1, int.from_bytes(d1, "little"))
    uc.emu_start(0x1000, 0x100C)

    assert cpu.x[1] == uc.reg_read(UC_ARM64_REG_X1) == (-42 & ((1 << 64) - 1))
    assert cpu.x[2] == uc.reg_read(UC_ARM64_REG_X2) == 1337
    assert cpu.x[3] == uc.reg_read(UC_ARM64_REG_X3) == 13
    assert cpu.x[4] == uc.reg_read(UC_ARM64_REG_X4) == (-4 & ((1 << 64) - 1))


@pytest.mark.parametrize(
    "pkg,min_nodes,expect_native",
    [
        ("com.elink.smartlock", 4, 40),
        ("com.marsvard.stickermakerforwhatsapp", 20, 0),
        ("com.arjonasoftware.babycam", 20, 0),
    ],
)
def test_step6_4_classic_apps_render_executed_in_faithful(pkg, min_nodes, expect_native):
    app_dir = _REPO / "source" / pkg / "base_unpacked_apktool"
    if not app_dir.is_dir():
        pytest.skip(f"APK-Verzeichnis fehlt: {app_dir}")
    scfg = SeamConfig.from_profile("faithful")
    r = GlassAppRunner(str(app_dir), zone="original", seam_config=scfg)
    try:
        rep = r.run(max_steps=500_000, max_wall_s=20.0, native_fusion=True)
        vt = r.tree
        assert vt is not None
        assert vt.render_source == "executed"
        assert rep["view_nodes"] >= min_nodes
        assert rep["native_methods"] >= expect_native
        assert (r.vm.hook_hits_by_pkg or {}) == {}
        assert all(
            getattr(e["req"], "origin", "") != "framework_producer"
            for e in r.net_log.entries
        )
    finally:
        r = None
        gc.collect()
