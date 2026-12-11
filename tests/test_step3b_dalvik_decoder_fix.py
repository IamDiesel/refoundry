# -*- coding: utf-8 -*-
"""Step 3b Tests: Generische ClassLoader/DexFile/Reflection/AOSP-Fixes & LibreLinkUp-Nachweis."""
from __future__ import annotations

import os
import pathlib
import tempfile
import unittest

import pytest

from core.java.dalvik import DalvikException, DalvikVM, MethodDef
from core.java.debug import JavaDebugger
from core.java.dex_loader import AndroidStubs
from core.java.engine_settings import EngineSettings
from core.java.fs_bridge import get_shared_fs, install_fs_stubs
from core.java.objects import JArray, JObject, JString
from tools.measure_suite import run_single_app


class _DummyOS:
    pass


class _DummyEng:
    def __init__(self):
        self._os = _DummyOS()


def _make_stubs_vm():
    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    vm.class_provider = None

    class _Rt:
        def __init__(self, st):
            self.stubs = st

        def resolve_invoke(self, cls, name, sig, args, static):
            return self.stubs.resolve(cls, name, sig, args, static)

    vm.runtime = _Rt(stubs)
    eng = _DummyEng()
    install_fs_stubs(stubs, eng, pkg="com.test.step3b")
    return vm, stubs


class TestStep3bGenericFixes(unittest.TestCase):
    def test_classloader_throws_cnfe_and_method_invoke_wraps_in_ite(self):
        vm, _stubs = _make_stubs_vm()
        vm.lenient = True
        # Caller catches InvocationTargetException and unwraps getCause() -> ClassNotFoundException
        vm.register(MethodDef(
            "Lcom/test/Probe;",
            "probe",
            "()Ljava/lang/String;",
            insns=[
                ("const-class", 0, "Ljava/lang/ClassLoader;"),
                ("const-string", 1, "loadClass"),
                ("const", 2, 1),
                ("new-array", 3, 2, "[Ljava/lang/Class;"),
                ("const-class", 4, "Ljava/lang/String;"),
                ("const", 5, 0),
                ("aput-object", 4, 3, 5),
                ("invoke-virtual", (0, 1, 3), "Ljava/lang/Class;", "getDeclaredMethod", "(Ljava/lang/String;[Ljava/lang/Class;)Ljava/lang/reflect/Method;"),
                ("move-result-object", 0),
                ("const-class", 6, "Lcom/test/Probe;"),
                ("invoke-virtual", (6,), "Ljava/lang/Class;", "getClassLoader", "()Ljava/lang/ClassLoader;"),
                ("move-result-object", 1),
                ("const-string", 2, "com.does.not.Exist$Ghost"),
                ("filled-new-array", (2,), "[Ljava/lang/Object;"),
                ("move-result-object", 2),
                ("invoke-virtual", (0, 1, 2), "Ljava/lang/reflect/Method;", "invoke", "(Ljava/lang/Object;[Ljava/lang/Object;)Ljava/lang/Object;"),
                ("move-result-object", 0),
                ("const-string", 0, "NO_EXCEPTION"),
                ("return-object", 0),
                # Handler @ PC 19
                ("move-exception", 0),
                ("invoke-virtual", (0,), "Ljava/lang/reflect/InvocationTargetException;", "getCause", "()Ljava/lang/Throwable;"),
                ("move-result-object", 0),
                ("invoke-virtual", (0,), "Ljava/lang/Object;", "getClass", "()Ljava/lang/Class;"),
                ("move-result-object", 0),
                ("invoke-virtual", (0,), "Ljava/lang/Class;", "getName", "()Ljava/lang/String;"),
                ("move-result-object", 0),
                ("return-object", 0),
            ],
            nregs=7,
            nargs=0,
            static=True,
            handlers=[(15, 17, "Ljava/lang/reflect/InvocationTargetException;", 19)],
        ))
        res = vm.invoke("Lcom/test/Probe;", "probe", "()Ljava/lang/String;", ())
        self.assertIsInstance(res, JString)
        self.assertEqual(res.text, "java.lang.ClassNotFoundException")

    def test_aosp_constants_byte_parsebyte_queue_and_appinfoflags(self):
        vm, stubs = _make_stubs_vm()
        ok_mask, mask = stubs.resolve("Landroid/view/KeyEvent;", "getModifierMetaStateMask", "()I", [], True)
        self.assertTrue(ok_mask)
        self.assertEqual(mask, 0x770FF)
        self.assertEqual((mask & 0xFF) - 256, -1)

        ok_pb, pb = stubs.resolve("Ljava/lang/Byte;", "parseByte", "(Ljava/lang/String;I)B", [JString("7f"), 16], True)
        self.assertTrue(ok_pb)
        self.assertEqual(pb, 127)

        ok_q, q = stubs.resolve("Landroid/os/Looper;", "getQueue", "()Landroid/os/MessageQueue;", [], True)
        self.assertTrue(ok_q)
        self.assertEqual(q.cls, "Landroid/os/MessageQueue;")
        ok_idle, _ = stubs.resolve(
            "Landroid/os/MessageQueue;",
            "addIdleHandler",
            "(Landroid/os/MessageQueue$IdleHandler;)V",
            [q, JObject("Landroid/os/MessageQueue$IdleHandler;", {})],
            False,
        )
        self.assertTrue(ok_idle)
        self.assertEqual(len(q.fields.get("idle_handlers", [])), 1)

        ok_aif, aif = stubs.resolve(
            "Landroid/content/pm/PackageManager$ApplicationInfoFlags;",
            "of",
            "(J)Landroid/content/pm/PackageManager$ApplicationInfoFlags;",
            [0],
            True,
        )
        self.assertTrue(ok_aif)
        pm = JObject("Landroid/content/pm/PackageManager;", {})
        ok_ai, ai = stubs.resolve(
            "Landroid/content/pm/PackageManager;",
            "getApplicationInfo",
            "(Ljava/lang/String;Landroid/content/pm/PackageManager$ApplicationInfoFlags;)Landroid/content/pm/ApplicationInfo;",
            [pm, JString("com.test.step3b"), aif],
            False,
        )
        self.assertTrue(ok_ai)
        self.assertEqual(ai.cls, "Landroid/content/pm/ApplicationInfo;")

    def test_filereader_reads_vfs_file_and_classloader_parent_findlibrary(self):
        vm, stubs = _make_stubs_vm()
        fs = stubs._shared_fs
        fs.add_file("/data/local/tmp/sample.txt", b"hello\n")
        fr = JObject("Ljava/io/FileReader;", {})
        stubs.resolve("Ljava/io/FileReader;", "<init>", "(Ljava/lang/String;)V", [fr, JString("/data/local/tmp/sample.txt")], False)
        ok_r, ch0 = stubs.resolve("Ljava/io/FileReader;", "read", "()I", [fr], False)
        self.assertTrue(ok_r)
        self.assertEqual(chr(ch0), "h")

        # Parent-chained DexClassLoader finds .so in app/parent library path
        fs.add_file("/data/app/com.test.step3b/lib/arm64/libdemo99.so", b"\x7fELF" + b"\x00" * 64)
        parent = stubs._get_app_classloader()
        child = JObject("Ldalvik/system/DexClassLoader;", {})
        stubs.resolve(
            "Ldalvik/system/DexClassLoader;",
            "<init>",
            "(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/ClassLoader;)V",
            [child, JString(""), JString(""), JString(""), parent],
            False,
        )
        ok_p, got_p = stubs.resolve("Ljava/lang/ClassLoader;", "getParent", "()Ljava/lang/ClassLoader;", [child], False)
        self.assertTrue(ok_p)
        self.assertIs(got_p, parent)
        ok_fl, so_path = stubs.resolve("Ljava/lang/ClassLoader;", "findLibrary", "(Ljava/lang/String;)Ljava/lang/String;", [got_p, JString("demo99")], False)
        self.assertTrue(ok_fl)
        self.assertIsInstance(so_path, JString)
        self.assertIn("libdemo99.so", so_path.text)

    def test_dexfile_loadclass_returns_null_when_missing(self):
        vm, stubs = _make_stubs_vm()
        ok_dxf, dxf = stubs.resolve("Ldalvik/system/DexFile;", "loadDex", "(Ljava/lang/String;Ljava/lang/String;I)Ldalvik/system/DexFile;", [JString("/data/local/tmp/nope.dex"), JString(""), 0], True)
        self.assertTrue(ok_dxf)
        ok_lc, cls_res = stubs.resolve("Ldalvik/system/DexFile;", "loadClass", "(Ljava/lang/String;Ljava/lang/ClassLoader;)Ljava/lang/Class;", [dxf, JString("com.missing.NoClass"), None], False)
        self.assertTrue(ok_lc)
        self.assertIsNone(cls_res)


def test_llu_decodes_and_loads_real_native_library_until_jni_onload():
    llu_root = pathlib.Path("source") / "org.nativescript.LibreLinkUp" / "base_unpacked_apktool"
    if not llu_root.is_dir():
        pytest.skip("LLU APK nicht im Workspace unter source/ vorhanden")

    res = run_single_app(
        "org.nativescript.LibreLinkUp",
        source_root=pathlib.Path("source"),
        backend="arm64mini",
        profile="faithful",
        max_steps=500000,
        max_wall_s=20.0,
    )
    by_k = res.get("deviations_by_kind") or {}
    assert by_k.get("invalid_native_load", {}).get("total", 0) == 0
    assert by_k.get("invalid_class_identifier", {}).get("total", 0) == 0
    assert res["loaded_libs_count"] >= 1
    assert (res["bound_natives_register"] + res["bound_natives_static"]) >= 1
