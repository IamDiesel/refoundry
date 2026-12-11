# -*- coding: utf-8 -*-
"""Step 6.2 Pflicht-Test: Echte Room/SQLite-Ausfuehrung & normalisierte SQL-BoundaryTrace."""
from __future__ import annotations

import pathlib
import pytest

from core.java.boundary_trace import BoundaryTraceRecorder, compare_boundary_traces
from core.java.class_provider import TextClassProvider
from core.java.dalvik import DalvikException, DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.glass_runner import GlassAppRunner
from core.java.objects import JArray, JObject, JString
from core.java.seam_config import SeamConfig

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
_DEVICEAPP_DIR = _REPO_ROOT / "source/com.deviceapp/base_unpacked_apktool"

_SMALI_ROOM_DAO = """
.class public Landroidx/room/Step62DaoImpl;
.super Ljava/lang/Object;

.method public constructor <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method

.method public runDao(Landroidx/sqlite/db/SupportSQLiteDatabase;Ljava/lang/String;J)Ljava/lang/String;
    .locals 5
    const/4 v0, 0x1
    invoke-interface {p1, v0}, Landroidx/sqlite/db/SupportSQLiteDatabase;->setForeignKeyConstraintsEnabled(Z)V
    invoke-interface {p1}, Landroidx/sqlite/db/SupportSQLiteDatabase;->enableWriteAheadLogging()Z

    const-string v0, "CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, score INTEGER NOT NULL)"
    invoke-interface {p1, v0}, Landroidx/sqlite/db/SupportSQLiteDatabase;->execSQL(Ljava/lang/String;)V

    invoke-interface {p1}, Landroidx/sqlite/db/SupportSQLiteDatabase;->beginTransaction()V
    const-string v0, "INSERT INTO items(name, score) VALUES(?, ?)"
    invoke-interface {p1, v0}, Landroidx/sqlite/db/SupportSQLiteDatabase;->compileStatement(Ljava/lang/String;)Landroidx/sqlite/db/SupportSQLiteStatement;
    move-result-object v1
    const/4 v2, 0x1
    invoke-interface {v1, v2, p2}, Landroidx/sqlite/db/SupportSQLiteProgram;->bindString(ILjava/lang/String;)V
    const/4 v2, 0x2
    invoke-interface {v1, v2, p3, p4}, Landroidx/sqlite/db/SupportSQLiteProgram;->bindLong(IJ)V
    invoke-interface {v1}, Landroidx/sqlite/db/SupportSQLiteStatement;->executeInsert()J
    move-result-wide v2
    invoke-interface {p1}, Landroidx/sqlite/db/SupportSQLiteDatabase;->setTransactionSuccessful()V
    invoke-interface {p1}, Landroidx/sqlite/db/SupportSQLiteDatabase;->endTransaction()V

    const-string v0, "SELECT id, name, score FROM items WHERE name = ?"
    const/4 v2, 0x1
    new-array v3, v2, [Ljava/lang/String;
    const/4 v2, 0x0
    aput-object p2, v3, v2
    invoke-interface {p1, v0, v3}, Landroidx/sqlite/db/SupportSQLiteDatabase;->query(Ljava/lang/String;[Ljava/lang/Object;)Landroid/database/Cursor;
    move-result-object v4

    invoke-interface {v4}, Landroid/database/Cursor;->moveToFirst()Z
    move-result v0
    if-eqz v0, :empty
    const-string v0, "name"
    invoke-interface {v4, v0}, Landroid/database/Cursor;->getColumnIndexOrThrow(Ljava/lang/String;)I
    move-result v1
    invoke-interface {v4, v1}, Landroid/database/Cursor;->getString(I)Ljava/lang/String;
    move-result-object v2
    const-string v0, "score"
    invoke-interface {v4, v0}, Landroid/database/Cursor;->getColumnIndexOrThrow(Ljava/lang/String;)I
    move-result v1
    invoke-interface {v4, v1}, Landroid/database/Cursor;->getLong(I)J
    move-result-wide v0
    invoke-interface {v4}, Landroid/database/Cursor;->close()V
    new-instance v3, Ljava/lang/StringBuilder;
    invoke-direct {v3}, Ljava/lang/StringBuilder;-><init>()V
    invoke-virtual {v3, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v2, ":"
    invoke-virtual {v3, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v3, v0, v1}, Ljava/lang/StringBuilder;->append(J)Ljava/lang/StringBuilder;
    invoke-virtual {v3}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v0
    return-object v0
    :empty
    const-string v0, "EMPTY"
    return-object v0
.end method
"""


def _run_room_dao(allow_room_hook: bool):
    prov = TextClassProvider(_SMALI_ROOM_DAO)
    vm = DalvikVM()
    vm.class_provider = prov
    vm.allowed_hook_packages = {"Landroidx/room/", "Landroidx/sqlite/"} if allow_room_hook else set()
    stubs = AndroidStubs(vm=vm)
    trace = BoundaryTraceRecorder()
    stubs._boundary_trace = trace
    vm.runtime = type("_RT", (), {
        "stubs": stubs,
        "resolve_invoke": lambda _s, cls, n, sig, a, virt: stubs.resolve(cls, n, sig, a, virt),
    })()

    ok, db = stubs.resolve(
        "Landroidx/sqlite/db/SupportSQLiteDatabase;",
        "openOrCreateDatabase",
        "(Ljava/lang/String;Landroid/database/sqlite/SQLiteDatabase$CursorFactory;)Landroid/database/sqlite/SQLiteDatabase;",
        [JString(":memory:"), None],
        False,
    )
    assert ok and isinstance(db, JObject)
    dao = JObject("Landroidx/room/Step62DaoImpl;", {})
    vm.invoke("Landroidx/room/Step62DaoImpl;", "<init>", "()V", [dao])
    res = vm.invoke(
        "Landroidx/room/Step62DaoImpl;",
        "runDao",
        "(Landroidx/sqlite/db/SupportSQLiteDatabase;Ljava/lang/String;J)Ljava/lang/String;",
        [dao, db, JString("sensor_alpha"), 99],
    )
    return res, trace, db, stubs, vm


def test_step6_2_room_and_sqlite_boundary_equivalence():
    res_on, tr_on, db_on, stubs_on, vm_on = _run_room_dao(True)
    res_off, tr_off, db_off, _, vm_off = _run_room_dao(False)

    assert isinstance(res_on, JString) and res_on.text == "sensor_alpha:99"
    assert isinstance(res_off, JString) and res_off.text == "sensor_alpha:99"
    assert sum((vm_off.hook_hits_by_pkg or {}).values()) == 0

    eq, info = compare_boundary_traces(tr_on, tr_off, boundary="sql")
    assert eq, info
    assert len(tr_off.normalized("sql")) >= 4

    # getColumnIndexOrThrow auf nicht existierender Spalte wirft IllegalArgumentException
    _, cur = stubs_on.resolve(
        "Landroidx/sqlite/db/SupportSQLiteDatabase;",
        "rawQuery",
        "(Ljava/lang/String;[Ljava/lang/String;)Landroid/database/Cursor;",
        [db_on, JString("SELECT id FROM items"), JArray("[Ljava/lang/String;", [])],
        True,
    )
    with pytest.raises(DalvikException) as ei:
        stubs_on.resolve("Landroid/database/Cursor;", "getColumnIndexOrThrow", "(Ljava/lang/String;)I",
                         [cur, JString("missing_col")], True)
    assert "IllegalArgumentException" in str(ei.value) or (
        isinstance(ei.value.payload, JObject) and "IllegalArgumentException" in ei.value.payload.cls
    )


def test_step6_2_real_androidx_room_classes_in_faithful():
    if not _DEVICEAPP_DIR.is_dir():
        pytest.skip("DeviceApp APK-Verzeichnis fehlt")
    scfg = SeamConfig.from_profile("faithful")
    r = GlassAppRunner(str(_DEVICEAPP_DIR), zone="original", seam_config=scfg)
    r.build(native_fusion=False, tolerant=True, step_budget=200_000, apply_overlays=False)
    vm = r.vm
    assert vm.allowed_hook_packages == set()
    # Verifiziere reale androidx.room.util.DBUtil / RoomDatabase$JournalMode aus App-DEX
    if vm.class_provider.has_class("Landroidx/room/RoomDatabase$JournalMode;"):
        vm._ensure_class_init("Landroidx/room/RoomDatabase$JournalMode;")
        vals = vm.invoke("Landroidx/room/RoomDatabase$JournalMode;", "values", "()[Landroidx/room/RoomDatabase$JournalMode;", [])
        assert isinstance(vals, JArray) and len(vals.data) >= 3
        assert sum((vm.hook_hits_by_pkg or {}).values()) == 0
