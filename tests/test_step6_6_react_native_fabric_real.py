# -*- coding: utf-8 -*-
"""Schritt 6.6: React Native (`alpicool`, `ecoflow`, `LibreLinkUp`) im Profil `faithful`
auf `unicorn`: echte SO-Ladekette, Hermes/ReactInstance/Fabric-JNI und ehrlicher Stop ohne Producer-Attrappen.
"""
from __future__ import annotations

import gc
import pathlib
import pytest

from core.java.glass_runner import GlassAppRunner
from core.java.seam_config import SeamConfig
from core.native.linker import get_linker

_REPO = pathlib.Path(__file__).resolve().parent.parent


def test_step6_6_alpicool_executes_rn_hermes_fabric_in_faithful_unicorn():
    pytest.importorskip("unicorn")
    app_dir = _REPO / "source" / "com.alpicoolneutral.fridge.controller" / "base_unpacked_apktool"
    if not app_dir.is_dir():
        pytest.skip(f"APK-Verzeichnis fehlt: {app_dir}")
    scfg = SeamConfig.from_profile("faithful")
    scfg.arm64_backend = "unicorn"
    r = GlassAppRunner(str(app_dir), zone="original", seam_config=scfg)
    try:
        rep = r.run(max_steps=400_000, max_wall_s=22.0, native_fusion=True)
        vt = r.tree
        assert vt is not None
        assert vt.render_source == "executed"
        assert rep["view_nodes"] > 1
        assert rep["view_nodes"] >= 5
        assert rep["native_methods"] >= 150

        eng = r.fusion["eng"]
        lnk = get_linker(eng)
        mod_names = {m.name for m in lnk.modules}
        for req_lib in ("libc++_shared.so", "libfbjni.so", "libreactnative.so", "libhermesvm.so"):
            assert req_lib in mod_names, f"{req_lib} nicht geladen: {sorted(mod_names)}"

        tbl_keys = set(r.fusion["table"].entries().keys())
        assert ("Lcom/facebook/react/runtime/hermes/HermesInstance;", "initHybrid", "(Z)Lcom/facebook/jni/HybridData;") in tbl_keys
        assert ("Lcom/facebook/react/fabric/SurfaceHandlerBinding;", "initHybrid", "(ILjava/lang/String;)V") in tbl_keys
        assert any(c == "Lcom/facebook/react/runtime/ReactInstance;" and m == "initHybrid" for (c, m, _s) in tbl_keys)

        assert (r.vm.hook_hits_by_pkg or {}) == {}
        assert all(
            getattr(e["req"], "origin", "") not in ("framework_producer", "rn_app_producer")
            for e in r.net_log.entries
        )
    finally:
        r = None
        gc.collect()


@pytest.mark.parametrize(
    "pkg,min_libs,min_natives",
    [
        ("com.ecoflow", 3, 70),
        ("org.nativescript.LibreLinkUp", 2, 0),
    ],
)
def test_step6_6_rn_apps_bounded_and_honest_on_unicorn(pkg, min_libs, min_natives):
    pytest.importorskip("unicorn")
    app_dir = _REPO / "source" / pkg / "base_unpacked_apktool"
    if not app_dir.is_dir():
        pytest.skip(f"APK-Verzeichnis fehlt: {app_dir}")
    scfg = SeamConfig.from_profile("faithful")
    scfg.arm64_backend = "unicorn"
    r = GlassAppRunner(str(app_dir), zone="original", seam_config=scfg)
    try:
        rep = r.run(max_steps=300_000, max_wall_s=22.0, native_fusion=True)
        vt = r.tree
        assert vt is not None
        assert vt.render_source != "reconstructed"
        assert rep["steps"] > 0
        assert rep["native_methods"] >= min_natives
        lnk = get_linker(r.fusion["eng"])
        assert len(lnk.modules) >= min_libs
        assert (r.vm.hook_hits_by_pkg or {}) == {}
        assert all(
            getattr(e["req"], "origin", "") not in ("framework_producer", "rn_app_producer")
            for e in r.net_log.entries
        )
    finally:
        r = None
        gc.collect()
