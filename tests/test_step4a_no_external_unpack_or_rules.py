# -*- coding: utf-8 -*-
"""Pflichttest Schritt 4a: Externe Entpacker, RuleBasedResolver und Ziel-Hardcodings abgeklemmt."""
from __future__ import annotations

import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def test_allow_external_dec_cache_is_inert_and_calls_no_native_plugins(tmp_path, monkeypatch):
    from core.java.fusion_loader import NativeFusionLoader
    from core.java.seam_config import SeamConfig
    from core.native.unpack import UnpackRegistry, sha8

    packed = tmp_path / "libpacked.so"
    packed.write_bytes(b"\x00" * 128)
    digest8 = sha8(str(packed))

    # Simuliere vorab abgelegte externe dec.so unter data/native/<plugin>/lib/<sha>/
    ext_dir = tmp_path / "data" / "native" / "llu" / "lib" / digest8
    ext_dir.mkdir(parents=True)
    (ext_dir / "libpacked.dec.so").write_bytes(b"\x7fELF" + b"\x00" * 64)

    discover_calls = []
    monkeypatch.setattr(
        UnpackRegistry,
        "discover",
        lambda self, d: discover_calls.append(d) or 0,
    )

    sc = SeamConfig(unpack_mode="vfs_only", allow_external_dec_cache=True)
    loader = NativeFusionLoader(
        svc=None,
        eng=None,
        jni=None,
        table=None,
        pkg="com.example.test",
        base_dir=str(tmp_path),
        seam_config=sc,
    )
    assert loader.find_unpacked_twin(str(packed)) is None
    assert discover_calls == []


def test_build_chain_disconnects_rule_based_resolver_and_defaults_plugins_off():
    from services.native_bridge import (
        build_chain,
        JniTarget,
        RuleBasedResolver,
        SymbolIndex,
        REGISTRY,
    )

    class _FakeImg:
        dynsyms = {}
        exports = {"sub_RULE_MATCH": 0x1234}

    rules = {
        "version": 1,
        "rules": [
            {
                "match": {"class": ".*", "method": ".*"},
                "to_symbol": "sub_RULE_MATCH",
                "confidence": 0.99,
            }
        ],
    }
    chain = build_chain(rules=rules)
    assert not any(isinstance(r, RuleBasedResolver) for r in chain.strategies())

    idx = SymbolIndex({"libx.so": _FakeImg()})
    hits = chain.resolve(JniTarget("Lcom/example/Foo;", "secret"), idx)
    assert hits == []

    # Auch Standard-REGISTRY wird ohne explizites include_plugins=True nicht geladen
    plugin_hits = []
    REGISTRY.register("tmp_step4a", lambda: (_ for _ in ()).throw(AssertionError("should not build plugins by default")))
    try:
        chain2 = build_chain()
        assert chain2.resolve(JniTarget("La/B;", "x"), idx) == []
    finally:
        REGISTRY._factories.pop("tmp_step4a", None)
    assert plugin_hits == []


def test_target_hardcodes_cleaned_in_services_and_mcp():
    from services.native_jni_env_service import NativeJniEnvService
    from mcp_server import tools as mcp_tools, guide as mcp_guide

    jni = NativeJniEnvService(publish=False)
    assert jni.app_base == ""
    assert jni.smali_roots == []
    assert "LibreLinkUp" not in mcp_guide.AGENT_GUIDE
    assert mcp_tools._jni_lib_path() == ""
    assert mcp_tools._DEVIRT_FUNCS == {}
