# -*- coding: utf-8 -*-
"""Step 3a Tests: Abweichungs-Wachpunkte, UI-Sichtbarkeit & MCP Inspektion."""
from __future__ import annotations

import os
import tempfile
import unittest

import pytest

from core.java.dalvik import DalvikVM, is_valid_class_identifier
from core.java.debug import JavaDebugger
from core.java.dex_loader import AndroidStubs
from core.java.engine_settings import DEFAULT_WATCHPOINT_KINDS, EngineSettings
from core.java.native_link import install_native_link
from core.java.objects import JObject, JString
from mcp_server import tools as mcp_tools


def _make_vm_with_debugger(watchpoints=None):
    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)

    class _StubsRuntime:
        def __init__(self, st):
            self.stubs = st

        def resolve_invoke(self, cls, name, sig, args, static):
            return self.stubs.resolve(cls, name, sig, args, static)

    vm.runtime = _StubsRuntime(stubs)
    dbg = JavaDebugger(vm, max_steps=10000)
    if watchpoints is not None:
        vm.deviations.watchpoint_kinds = set(watchpoints)
    else:
        EngineSettings().apply_to_vm(vm)
    return vm, stubs, dbg


class _FakeMetaProvider:
    def __init__(self, classes_meta):
        self._meta = dict(classes_meta)

    def has_class(self, desc):
        return desc in self._meta

    def get_class(self, desc):
        return []

    def get_source(self, desc):
        return None

    def get_super(self, desc):
        return "Ljava/lang/Object;" if desc in self._meta else None

    def get_interfaces(self, desc):
        return []

    def get_declared_methods_meta(self, desc):
        return dict(self._meta.get(desc, {}))


class TestStep3aDeviationWatchpoints(unittest.TestCase):
    def test_class_identifier_validator(self):
        for ok_name in (
            "Ljava/lang/String;",
            "java.lang.String",
            "com.example.App$Inner$1",
            "[B",
            "[[Ljava/lang/String;",
            "[Ljava.lang.Object;",
            "int",
            "boolean",
            "void",
            "Z",
            "V",
            "La;",
            "Lj$/time/Instant;",
            "Lcom/a/-$$Lambda$1;",
        ):
            self.assertTrue(is_valid_class_identifier(ok_name), f"should be valid: {ok_name!r}")

        for bad_name in (
            None,
            "",
            "   ",
            "foo\x00bar",
            "bad class",
            "com..foo",
            ".com.foo",
            "com.foo.",
            "/com/foo",
            "com//foo",
            "[",
            "[V",
            "[Ljava/lang/String",
            "Lcom/foo/Bar",
            "L;",
            "foo;bar",
            "a\ufffdb",
        ):
            self.assertFalse(is_valid_class_identifier(bad_name), f"should be invalid: {bad_name!r}")

    def test_watchpoint_invalid_native_load_pauses_and_resumes(self):
        vm, _ldr, dbg = _make_vm_with_debugger({"invalid_native_load"})
        install_native_link(vm, None, None, on_load_library=lambda _n: None, on_load_path=lambda _p: None)
        vm.register_method(
            "Lcom/test/NativeCaller;",
            "boot",
            "()I",
            insns=[
                ("const-string", 0, "bad\x00lib"),
                ("invoke-static", (0,), "Ljava/lang/System;", "loadLibrary", "(Ljava/lang/String;)V"),
                ("const-string", 1, ""),
                ("invoke-static", (1,), "Lcom/facebook/soloader/SoLoader;", "loadLibrary", "(Ljava/lang/String;)Z"),
                ("const", 2, 7),
                ("return", 2),
            ],
            nregs=3,
            nargs=0,
            static=True,
            handlers=[
                (1, 2, "Ljava/lang/Throwable;", 2),
                (3, 4, "Ljava/lang/Throwable;", 4),
            ],
        )

        st = dbg.start_app(lambda: vm.invoke("Lcom/test/NativeCaller;", "boot", "()I"), wait_timeout=2.0)
        self.assertEqual(st["mode"], "paused")
        self.assertEqual(st["reason"], "watchpoint:invalid_native_load")
        self.assertEqual(st["cls"], "Lcom/test/NativeCaller;")
        self.assertEqual(st["name"], "boot")
        self.assertEqual(st["pc"], 1)
        self.assertEqual((st.get("watchpoint") or {}).get("kind"), "invalid_native_load")

        st2 = dbg.cont(wait_timeout=2.0)
        self.assertEqual(st2["mode"], "paused")
        self.assertEqual(st2["reason"], "watchpoint:invalid_native_load")
        self.assertEqual(st2["pc"], 3)

        st3 = dbg.cont(wait_timeout=2.0)
        self.assertEqual(st3["mode"], "done")
        self.assertEqual(st3["result"], 7)
        by_k = vm.deviations.counts_by_kind()
        self.assertGreaterEqual(by_k.get("invalid_native_load", {}).get("total", 0), 2)

    def test_watchpoint_invalid_class_identifier_pauses_and_resumes(self):
        vm, _ldr, dbg = _make_vm_with_debugger({"invalid_class_identifier"})
        vm.register_method(
            "Lcom/test/ClsCaller;",
            "load",
            "()I",
            insns=[
                ("const-string", 0, "java.lang.String"),
                ("invoke-static", (0,), "Ljava/lang/Class;", "forName", "(Ljava/lang/String;)Ljava/lang/Class;"),
                ("const-string", 1, "not a class\x00!"),
                ("invoke-static", (1,), "Ljava/lang/Class;", "forName", "(Ljava/lang/String;)Ljava/lang/Class;"),
                ("const", 2, 11),
                ("return", 2),
            ],
            nregs=3,
            nargs=0,
            static=True,
            handlers=[
                (1, 2, "Ljava/lang/Throwable;", 2),
                (3, 4, "Ljava/lang/Throwable;", 4),
            ],
        )

        st = dbg.start_app(lambda: vm.invoke("Lcom/test/ClsCaller;", "load", "()I"), wait_timeout=2.0)
        self.assertEqual(st["mode"], "paused")
        self.assertEqual(st["reason"], "watchpoint:invalid_class_identifier")
        self.assertEqual(st["cls"], "Lcom/test/ClsCaller;")
        self.assertEqual(st["pc"], 3)

        st2 = dbg.cont(wait_timeout=2.0)
        self.assertEqual(st2["mode"], "done")
        self.assertEqual(st2["result"], 11)
        by_k = vm.deviations.counts_by_kind()
        self.assertEqual(by_k.get("invalid_class_identifier", {}).get("unique"), 1)

    def test_watchpoint_unbound_native_for_methoddef_and_dex_meta(self):
        vm, _ldr, dbg = _make_vm_with_debugger({"unbound_native"})
        vm.class_provider = _FakeMetaProvider({
            "Lcom/app/MetaNat;": {("compute", "(I)I"): "native"},
        })
        vm.register_method("Lcom/app/InlineNat;", "secret", "()I", insns=[], nregs=1, nargs=0, static=True, is_native=True)
        vm.register_method(
            "Lcom/app/Driver;",
            "run",
            "()I",
            insns=[
                ("invoke-static", (), "Lcom/app/InlineNat;", "secret", "()I"),
                ("new-instance", 0, "Lcom/app/MetaNat;"),
                ("const", 1, 5),
                ("invoke-virtual", (0, 1), "Lcom/app/MetaNat;", "compute", "(I)I"),
                ("const", 2, 19),
                ("return", 2),
            ],
            nregs=3,
            nargs=0,
            static=True,
            handlers=[
                (0, 1, "Ljava/lang/Throwable;", 1),
                (3, 4, "Ljava/lang/Throwable;", 4),
            ],
        )

        st = dbg.start_app(lambda: vm.invoke("Lcom/app/Driver;", "run", "()I"), wait_timeout=2.0)
        self.assertEqual(st["mode"], "paused")
        self.assertEqual(st["reason"], "watchpoint:unbound_native")
        self.assertEqual(st["cls"], "Lcom/app/Driver;")
        self.assertEqual(st["pc"], 0)
        self.assertEqual((st.get("watchpoint") or {}).get("site"), "Lcom/app/InlineNat;->secret()I")

        st2 = dbg.cont(wait_timeout=2.0)
        self.assertEqual(st2["mode"], "paused")
        self.assertEqual(st2["reason"], "watchpoint:unbound_native")
        self.assertEqual(st2["pc"], 3)
        self.assertEqual((st2.get("watchpoint") or {}).get("site"), "Lcom/app/MetaNat;->compute(I)I")

        st3 = dbg.cont(wait_timeout=2.0)
        self.assertEqual(st3["mode"], "done")
        self.assertEqual(st3["result"], 19)

    def test_watchpoints_off_records_without_pausing(self):
        vm, _ldr, dbg = _make_vm_with_debugger(set())
        vm.register_method("Lcom/app/InlineNat;", "secret", "()I", insns=[], nregs=1, nargs=0, static=True, is_native=True)
        vm.register_method(
            "Lcom/app/Driver;",
            "run",
            "()I",
            insns=[
                ("const-string", 0, "..bad.."),
                ("invoke-static", (0,), "Ljava/lang/Class;", "forName", "(Ljava/lang/String;)Ljava/lang/Class;"),
                ("invoke-static", (), "Lcom/app/InlineNat;", "secret", "()I"),
                ("const", 1, 42),
                ("return", 1),
            ],
            nregs=2,
            nargs=0,
            static=True,
            handlers=[
                (1, 2, "Ljava/lang/Throwable;", 2),
                (2, 3, "Ljava/lang/Throwable;", 3),
            ],
        )
        st = dbg.start_app(lambda: vm.invoke("Lcom/app/Driver;", "run", "()I"), wait_timeout=2.0)
        self.assertEqual(st["mode"], "done")
        self.assertEqual(st["result"], 42)
        by_k = vm.deviations.counts_by_kind()
        self.assertIn("invalid_class_identifier", by_k)
        self.assertIn("unbound_native", by_k)
        self.assertEqual(set(DEFAULT_WATCHPOINT_KINDS), {
            "invalid_native_load",
            "invalid_class_identifier",
            "unbound_native",
        })

    def test_mcp_glass_run_and_inspect_deviations(self):
        with tempfile.TemporaryDirectory() as tmp:
            smali_dir = os.path.join(tmp, "smali", "com", "demo")
            os.makedirs(smali_dir, exist_ok=True)
            with open(os.path.join(tmp, "AndroidManifest.xml"), "w", encoding="utf-8") as fh:
                fh.write(
                    '<?xml version="1.0" encoding="utf-8"?>\n'
                    '<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="com.demo">\n'
                    '  <application android:label="Demo">\n'
                    '    <activity android:name="com.demo.MainActivity">\n'
                    '      <intent-filter><action android:name="android.intent.action.MAIN"/></intent-filter>\n'
                    '    </activity>\n'
                    '  </application>\n'
                    '</manifest>\n'
                )
            with open(os.path.join(smali_dir, "MainActivity.smali"), "w", encoding="utf-8") as fh:
                fh.write(
                    ".class public Lcom/demo/MainActivity;\n"
                    ".super Landroid/app/Activity;\n"
                    ".method public onCreate(Landroid/os/Bundle;)V\n"
                    "    .locals 1\n"
                    "    const-string v0, \"bad class\\u0000!\"\n"
                    "    invoke-static {v0}, Ljava/lang/Class;->forName(Ljava/lang/String;)Ljava/lang/Class;\n"
                    "    return-void\n"
                    ".end method\n"
                )
            res = mcp_tools.native_glass_run(
                None,
                studio_root=tmp,
                zone="original",
                entry=None,
                watchpoints=["invalid_class_identifier"],
                net_mode="offline",
                max_steps=5000,
            )
            self.assertTrue(res.get("ok"), res)
            self.assertEqual(res.get("mode"), "paused")
            self.assertEqual(res.get("reason"), "watchpoint:invalid_class_identifier")
            self.assertGreaterEqual(res.get("deviations_count", 0), 1)

            insp = mcp_tools.native_glass_inspect(None, section="deviations")
            self.assertTrue(insp.get("ok"), insp)
            self.assertEqual(insp.get("section"), "deviations")
            self.assertGreaterEqual(insp.get("count", 0), 1)
            self.assertIn("invalid_class_identifier", insp.get("by_kind", {}))

    def test_ui_deviations_panel_and_controller_toggle(self):
        try:
            import tkinter as tk
        except Exception as exc:
            pytest.skip(f"Tkinter nicht verfuegbar: {exc}")
        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            pytest.skip(f"Tk Display nicht verfuegbar: {exc}")
        try:
            from ui.controllers.debugger_controller import DebuggerController
            from ui.tabs.debugger_tab import DebuggerTab

            class _FakeApp:
                def __init__(self, base):
                    self.cfg = type("_Cfg", (), {"paths": {"BASE_DIR": base}})()
                    self.workspace_root = base

            with tempfile.TemporaryDirectory() as tmp:
                app_obj = _FakeApp(tmp)
                tab = DebuggerTab(root, app_obj)
                ctrl = tab.ctrl
                vm, _ldr, dbg = _make_vm_with_debugger(set())
                vm.deviations.record("invalid_native_load", "Lcom/a/B;->x()V@2", detail="'foo\\x00'", step=10)
                vm.deviations.watchpoint_kinds.update(ctrl.engine_settings.active_watchpoint_kinds())
                ctrl._jdb = dbg

                ctrl.set_watchpoint_kind("invalid_native_load", False)
                self.assertNotIn("invalid_native_load", vm.deviations.watchpoint_kinds)
                ctrl.set_watchpoint_kind("invalid_native_load", True)
                self.assertIn("invalid_native_load", vm.deviations.watchpoint_kinds)

                try:
                    dev_wid = ctrl._wid("deviations")
                    self.assertIsNotNone(dev_wid)
                    dev_wid._apply_deviations_data(vm.deviations.to_list())
                    self.assertEqual(len(dev_wid.get_children()), 1)

                    bpath = ctrl.generate_befund_report()
                    self.assertTrue(os.path.isfile(bpath))
                    txt = open(bpath, "r", encoding="utf-8").read()
                    self.assertIn("## Abweichungen", txt)
                    self.assertIn("invalid_native_load", txt)
                finally:
                    tab.destroy()
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
