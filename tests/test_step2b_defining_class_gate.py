# -*- coding: utf-8 -*-
"""Schritt 2b — Zentrale DEX-Hook-Schranke nach definierender Klasse & EngineSettingsTab."""
from __future__ import annotations

import tkinter as tk
import types
import pytest

from core.java.class_provider import TextClassProvider
from core.java.dalvik import DalvikVM, MethodDef
from core.java.dex_loader import AndroidStubs
from core.java.engine_settings import BASELINE_ALLOWLIST_PACKAGES, EngineSettings
from core.java.objects import JArray, JObject, JString
from core.java.view_tree import install_view_stubs
from ui.tabs.engine_settings_tab import EngineSettingsTab


_SMALI_MULTI = """
.class public Lcom/app/MyView;
.super Landroid/widget/TextView;
.method public constructor <init>()V
    .registers 1
    invoke-direct {p0}, Landroid/widget/TextView;-><init>()V
    return-void
.end method
.method public customDraw()I
    .registers 1
    const/16 v0, 0x2a
    return v0
.end method
"""

_OKHTTP_SMALI = """
.class public Lokhttp3/Request$Builder;
.super Ljava/lang/Object;
.method public constructor <init>()V
    .registers 1
    return-void
.end method
.method public tag()I
    .registers 1
    const/16 v0, 0x7b
    return v0
.end method
"""

_IFACE_SMALI = """
.class public interface abstract Lcom/app/MyApi;
.super Ljava/lang/Object;
.method public abstract ping()I
.end method
"""


class _MultiTextProvider:
    def __init__(self, *texts):
        self._provs = [TextClassProvider(t) for t in texts]

    def get_class(self, d):
        for p in self._provs:
            r = p.get_class(d)
            if r is not None:
                return r
        return None

    def get_super(self, d):
        for p in self._provs:
            r = p.get_super(d)
            if r is not None:
                return r
        return None

    def get_interfaces(self, d):
        out = []
        for p in self._provs:
            out.extend(p.get_interfaces(d))
        return out

    def has_class(self, d):
        return any(p.has_class(d) for p in self._provs)

    def get_declared_methods_meta(self, d):
        for p in self._provs:
            m = p.get_declared_methods_meta(d)
            if m:
                return m
        return {}


def _build_env_vm(hook_gate_enabled: bool = True):
    vm = DalvikVM()
    vm.class_provider = _MultiTextProvider(_SMALI_MULTI, _OKHTTP_SMALI, _IFACE_SMALI)
    stubs = AndroidStubs(vm=vm)
    install_view_stubs(stubs)
    vm.runtime = types.SimpleNamespace(
        stubs=stubs,
        loader=None,
        resolve_invoke=lambda cls, name, sig, args, static: stubs.resolve(cls, name, sig, args, static),
    )

    # Aggressiver Fremd-Hook, der bei offener Schranke App-Methoden klauen wuerde
    def _intercept_hook(rcls, cls, name, sig, args, static, _vm):
        if name == "customDraw":
            return True, 777
        if name == "tag" and "okhttp3" in cls:
            return True, 888
        if name == "ping" and "MyApi" in cls:
            return True, 999
        return False, None

    vm._method_hooks.append(_intercept_hook)
    vm.hook_gate_enabled = hook_gate_enabled
    return vm, stubs


def test_env_method_on_apk_subclass_runs_while_apk_methods_are_never_hooked_in_faithful():
    vm, _stubs = _build_env_vm(hook_gate_enabled=True)
    vm.allowed_hook_packages = []

    # Aufruf ueber Bytecode in Caller-Methode (prueft _do_invoke UND invoke_virtual)
    vm.register(MethodDef(
        "Lcom/app/Caller;", "exercise", "()I",
        [
            ("new-instance", 0, "Lcom/app/MyView;"),
            ("invoke-direct", (0,), "Lcom/app/MyView;", "<init>", "()V"),
            ("const-string", 1, "Hallo Welt"),
            ("invoke-virtual", (0, 1), "Lcom/app/MyView;", "setText", "(Ljava/lang/CharSequence;)V"),
            ("invoke-virtual", (0,), "Lcom/app/MyView;", "customDraw", "()I"),
            ("move-result", 2),
            ("new-instance", 3, "Lokhttp3/Request$Builder;"),
            ("invoke-direct", (3,), "Lokhttp3/Request$Builder;", "<init>", "()V"),
            ("invoke-virtual", (3,), "Lokhttp3/Request$Builder;", "tag", "()I"),
            ("move-result", 4),
            ("add-int", 2, 2, 4),
            ("return", 2),
        ],
        nregs=5, nargs=0, static=True,
    ))
    total = vm.invoke("Lcom/app/Caller;", "exercise", "()I", [])
    assert total == 42 + 123
    assert vm.hook_hits_by_pkg == {}
    assert [d for d in vm.deviations.to_list() if d["kind"] == "hook_intercept"] == []

    # Auch invoke_virtual directly: Umgebungs-setText wirkt auf ViewNode, eigene Methode laeuft echt
    v_obj = JObject("Lcom/app/MyView;", {})
    vm.invoke_virtual(v_obj, "<init>", "()V", [])
    vm.invoke_virtual(v_obj, "setText", "(Ljava/lang/CharSequence;)V", [JString("Echt")])
    assert v_obj.fields["$view"].text == "Echt"
    assert vm.invoke_virtual(v_obj, "customDraw", "()I", []) == 42
    assert vm.hook_hits_by_pkg == {}

    # Abstraktes APK-Interface (md is None, aber Deklarator im App-DEX) wird in faithful nicht vom Hook bedient
    vm.register(MethodDef(
        "Lcom/app/Caller;", "callIface", "(Lcom/app/MyApi;)I",
        [
            ("invoke-interface", (0,), "Lcom/app/MyApi;", "ping", "()I"),
            ("move-result", 1),
            ("return", 1),
        ],
        nregs=2, nargs=1, static=True,
    ))
    res_iface = vm.invoke("Lcom/app/Caller;", "callIface", "(Lcom/app/MyApi;)I", [JObject("Lcom/app/MyApiImpl;", {})])
    assert res_iface == 0
    assert vm.hook_hits_by_pkg == {}


def test_allowlist_permits_selected_package_and_logs_hook_intercept():
    vm, _stubs = _build_env_vm(hook_gate_enabled=True)
    vm.allowed_hook_packages = {"Lcom/app/"}
    v_obj = JObject("Lcom/app/MyView;", {})
    assert vm.invoke_virtual(v_obj, "customDraw", "()I", []) == 777
    assert vm.hook_hits_by_pkg.get("Lcom/app/") == 1
    assert any(d["kind"] == "hook_intercept" and "Lcom/app/MyView;" in d["site"] for d in vm.deviations.to_list())


def test_proxy_newproxyinstance_works_in_faithful_mode():
    handler_smali = """
.class public Lcom/app/MyHandler;
.super Ljava/lang/Object;
.implements Ljava/lang/reflect/InvocationHandler;
.method public constructor <init>()V
    .registers 1
    return-void
.end method
.method public invoke(Ljava/lang/Object;Ljava/lang/reflect/Method;[Ljava/lang/Object;)Ljava/lang/Object;
    .registers 5
    const/16 v0, 0x37
    invoke-static {v0}, Ljava/lang/Integer;->valueOf(I)Ljava/lang/Integer;
    move-result-object v0
    return-object v0
.end method
"""
    vm = DalvikVM()
    vm.class_provider = _MultiTextProvider(_IFACE_SMALI, handler_smali)
    stubs = AndroidStubs(vm=vm)
    vm.runtime = types.SimpleNamespace(
        stubs=stubs,
        loader=None,
        resolve_invoke=lambda cls, name, sig, args, static: stubs.resolve(cls, name, sig, args, static),
    )
    vm.hook_gate_enabled = True
    vm.allowed_hook_packages = []

    iface_cls = vm.intern_class("Lcom/app/MyApi;")
    handler_obj = JObject("Lcom/app/MyHandler;", {})
    ok, proxy_obj = stubs.resolve(
        "Ljava/lang/reflect/Proxy;", "newProxyInstance",
        "(Ljava/lang/ClassLoader;[Ljava/lang/Class;Ljava/lang/reflect/InvocationHandler;)Ljava/lang/Object;",
        [None, JArray("[Ljava/lang/Class;", [iface_cls]), handler_obj], True,
    )
    assert ok and isinstance(proxy_obj, JObject)
    assert vm.invoke_virtual(proxy_obj, "ping", "()I", []) == 55
    assert vm.hook_hits_by_pkg == {}


def test_engine_settings_and_tab_defaults(tmp_path):
    es = EngineSettings()
    assert es.arm64_backend == "arm64mini"
    assert es.hook_profile == "faithful"
    assert es.hook_gate_enabled is True
    assert es.allowed_hook_packages == []

    es.set_profile("allowlist")
    assert set(es.allowed_hook_packages) >= set(BASELINE_ALLOWLIST_PACKAGES)
    p = es.save(str(tmp_path))
    assert "data" in p.replace("\\", "/")
    loaded = EngineSettings.load(str(tmp_path))
    assert loaded.hook_profile == "allowlist"
    assert loaded.allowed_hook_packages == es.allowed_hook_packages

    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as e:
        pytest.skip(f"Tkinter display unavailable: {e}")
    try:
        app = types.SimpleNamespace(cfg=types.SimpleNamespace(config={"BASE_DIR": str(tmp_path)}))
        tab = EngineSettingsTab(root, app)
        tab._set_faithful()
        assert tab.settings.allowed_hook_packages == []
        assert "faithful" in tab._lbl_prof.cget("text")
    finally:
        try:
            root.destroy()
        except Exception:
            pass
