# -*- coding: utf-8 -*-
"""Schritt 6.5: Hybrid-Web-App (`com.scinan.TieFuZX.Refrigerator`) ohne
`hybrid_web_producer` / `framework_producer` im Profil `faithful`.
"""
from __future__ import annotations

import gc
import pathlib
import pytest

from core.java.dalvik import DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.glass_runner import GlassAppRunner
from core.java.objects import JObject, JString
from core.java.seam_config import SeamConfig

_REPO = pathlib.Path(__file__).resolve().parent.parent


def test_step6_5_webview_add_javascript_interface_stub():
    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    wv = JObject("Landroid/webkit/WebView;", {})
    bridge = JObject("Lcom/example/JsBridge;", {})
    ok, _ = stubs.resolve(
        "Landroid/webkit/WebView;",
        "addJavascriptInterface",
        "(Ljava/lang/Object;Ljava/lang/String;)V",
        [wv, bridge, JString("AndroidBridge")],
        False,
    )
    assert ok
    assert wv.fields.get("_js_ifaces", {}).get("AndroidBridge") is bridge


def test_step6_5_hybrid_refrigerator_executed_no_producer():
    app_dir = _REPO / "source" / "com.scinan.TieFuZX.Refrigerator" / "base_unpacked_apktool"
    if not app_dir.is_dir():
        pytest.skip("Refrigerator APK-Verzeichnis fehlt")
    scfg = SeamConfig.from_profile("faithful")
    r = GlassAppRunner(str(app_dir), zone="original", seam_config=scfg)
    try:
        rep = r.run(max_steps=500_000, max_wall_s=20.0, native_fusion=True)
        vt = r.tree
        assert vt is not None
        assert vt.render_source == "executed"
        assert rep["view_nodes"] >= 2
        assert rep["native_methods"] >= 1
        assert (r.vm.hook_hits_by_pkg or {}) == {}
        assert all(
            getattr(e["req"], "origin", "") not in ("framework_producer", "hybrid_web_producer")
            for e in r.net_log.entries
        )
    finally:
        r = None
        gc.collect()
