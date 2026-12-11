# -*- coding: utf-8 -*-
"""Schritt 6.7: Compose (`glucobridge`, `kueckbox`, `virtuagym`) & Flutter (`kippynew`, `fiio`)
im Profil `faithful` ohne Rekonstruktions-Attrappen.
"""
from __future__ import annotations

import gc
import pathlib
import pytest

from core.java.glass_runner import GlassAppRunner
from core.java.seam_config import SeamConfig
from core.native.linker import get_linker

_REPO = pathlib.Path(__file__).resolve().parent.parent


def test_step6_7_glucobridge_loads_and_runs_native_libs_on_arm64mini():
    app_dir = _REPO / "source" / "de.glucobridge.app" / "base_unpacked_apktool"
    if not app_dir.is_dir():
        pytest.skip(f"APK-Verzeichnis fehlt: {app_dir}")
    scfg = SeamConfig.from_profile("faithful")
    r = GlassAppRunner(str(app_dir), zone="original", seam_config=scfg)
    try:
        rep = r.run(max_steps=400_000, max_wall_s=20.0, native_fusion=True)
        assert r.tree is not None
        assert r.tree.render_source == "executed"
        assert rep["native_methods"] >= 3
        mods = {m.name for m in get_linker(r.fusion["eng"]).modules}
        assert {"libc++_shared.so", "libb11bb8.so", "libglucoale.so"}.issubset(mods), mods
        assert r.vm.statics.get("Lde/glucobridge/data/ale/NativeAleCryptoEngine;", {}).get("libsLoaded") == 1
        assert (r.vm.hook_hits_by_pkg or {}) == {}
        assert all(
            getattr(e["req"], "origin", "") != "framework_producer"
            for e in r.net_log.entries
        )
    finally:
        r = None
        gc.collect()


@pytest.mark.parametrize(
    "pkg",
    [
        "com.example.kueckbox",
        "digifit.virtuagym.client.android",
    ],
)
def test_step6_7_compose_apps_faithful_no_reconstructed(pkg):
    app_dir = _REPO / "source" / pkg / "base_unpacked_apktool"
    if not app_dir.is_dir():
        pytest.skip(f"APK-Verzeichnis fehlt: {app_dir}")
    scfg = SeamConfig.from_profile("faithful")
    r = GlassAppRunner(str(app_dir), zone="original", seam_config=scfg)
    try:
        rep = r.run(max_steps=400_000, max_wall_s=20.0, native_fusion=True)
        assert r.tree is not None
        assert r.tree.render_source != "reconstructed"
        assert rep["steps"] > 0
        assert (r.vm.hook_hits_by_pkg or {}) == {}
        assert all(
            getattr(e["req"], "origin", "") != "framework_producer"
            for e in r.net_log.entries
        )
    finally:
        r = None
        gc.collect()


@pytest.mark.parametrize(
    "pkg,min_natives",
    [
        ("com.datamars.kippynew", 40),
        ("com.fiio.control", 50),
    ],
)
def test_step6_7_flutter_apps_load_libflutter_and_honest_surface_on_unicorn(pkg, min_natives):
    pytest.importorskip("unicorn")
    app_dir = _REPO / "source" / pkg / "base_unpacked_apktool"
    if not app_dir.is_dir():
        pytest.skip(f"APK-Verzeichnis fehlt: {app_dir}")
    scfg = SeamConfig.from_profile("faithful")
    scfg.arm64_backend = "unicorn"
    r = GlassAppRunner(str(app_dir), zone="original", seam_config=scfg)
    try:
        rep = r.run(max_steps=300_000, max_wall_s=20.0, native_fusion=True)
        assert r.tree is not None
        assert r.tree.render_source == "executed"
        assert rep["view_nodes"] >= 1
        assert rep["native_methods"] >= min_natives
        mods = {m.name for m in get_linker(r.fusion["eng"]).modules}
        assert "libflutter.so" in mods, mods
        assert (r.vm.hook_hits_by_pkg or {}) == {}
        assert not any(
            "NameError" in str(e.get("detail", ""))
            for e in r.vm.deviations._entries
        )
        assert all(
            getattr(e["req"], "origin", "") not in ("framework_producer", "flutter_app_producer")
            for e in r.net_log.entries
        )
    finally:
        r = None
        gc.collect()
