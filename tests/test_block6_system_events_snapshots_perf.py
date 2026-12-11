# -*- coding: utf-8 -*-
"""Block 6 Verification: System-Events (Permissions, Deeplinks, FCM, Billing), Snapshots, ServerSocket & Dalvik Cache."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.hw import (
    AppSnapshotManager,
    BleProvider,
    CameraProvider,
    HardwareBus,
    HardwareRule,
    LocationSensorsProvider,
    MediaProvider,
    SystemEventsProvider,
    WifiProvider,
    attach_hw_bus,
)
from core.hw.system_events_provider import install_system_events_stubs
from core.java.dalvik import DalvikException, DalvikVM, MethodDef
from core.java.dex_loader import AndroidStubs
from core.java.objects import JArray, JObject, JString


def _isolated_bus() -> HardwareBus:
    bus = HardwareBus()
    bus.register_provider("camera", CameraProvider(bus))
    bus.register_provider("ble", BleProvider(bus))
    bus.register_provider("wifi", WifiProvider(bus))
    bus.register_provider("location_sensors", LocationSensorsProvider(bus))
    bus.register_provider("media", MediaProvider(bus))
    bus.register_provider("system_events", SystemEventsProvider(bus))
    return bus


def test_permissions_deeplink_broadcast_fcm_and_billing():
    bus = _isolated_bus()
    vm = DalvikVM()
    vm_calls = []
    vm.invoke_virtual = lambda o, m, s, a: vm_calls.append((m, s, list(a)))
    stubs = AndroidStubs(vm=vm)
    attach_hw_bus(stubs, bus)
    install_system_events_stubs(stubs, bus)

    act = JObject("Lcom/demo/MainActivity;", {})
    stubs._current_activity = act

    # 1) Permissions + requestPermissions Callback
    bus.system_events.set_permission("android.permission.CAMERA", False)
    bus.system_events.set_permission("android.permission.RECORD_AUDIO", True)
    assert stubs.resolve("Landroid/content/Context;", "checkSelfPermission", "(Ljava/lang/String;)I",
                         [act, JString("android.permission.CAMERA")], False)[1] == -1
    assert stubs.resolve("Landroid/content/Context;", "checkSelfPermission", "(Ljava/lang/String;)I",
                         [act, JString("android.permission.RECORD_AUDIO")], False)[1] == 0

    req_arr = JArray("[Ljava/lang/String;", [JString("android.permission.CAMERA"), JString("android.permission.RECORD_AUDIO")])
    stubs.resolve("Landroid/app/Activity;", "requestPermissions", "([Ljava/lang/String;I)V", [act, req_arr, 77], False)
    perm_res = [c for c in vm_calls if c[0] == "onRequestPermissionsResult"]
    assert len(perm_res) == 1
    assert perm_res[0][2][1] == 77
    assert list(perm_res[0][2][3].data) == [-1, 0]

    # 2) Deeplink -> onNewIntent
    delivered = bus.system_events.inject_deeplink("myapp://promo?id=42")
    assert delivered >= 1
    assert any(c[0] == "onNewIntent" and c[2][1].fields.get("$uri") == "myapp://promo?id=42" for c in vm_calls)

    # 3) FCM Service -> onMessageReceived
    FM = "Lcom/google/firebase/messaging/FirebaseMessaging;"
    FMS = "Lcom/google/firebase/messaging/FirebaseMessagingService;"
    RM = "Lcom/google/firebase/messaging/RemoteMessage;"
    RMN = "Lcom/google/firebase/messaging/RemoteMessage$Notification;"
    fm = stubs.resolve(FM, "getInstance", f"(){FM}", [], True)[1]
    tk_task = stubs.resolve(FM, "getToken", "()Lcom/google/android/gms/tasks/Task;", [fm], False)[1]
    assert tk_task.fields["$res"].text == "sim-fcm-token-0001"
    fms = JObject(FMS, {})
    stubs.resolve(FMS, "<init>", "()V", [fms], False)
    assert bus.system_events.inject_fcm_message("Alarm", "Bewegung erkannt", {"cam": "0"}) == 1
    fcm_calls = [c for c in vm_calls if c[0] == "onMessageReceived"]
    assert len(fcm_calls) == 1
    rm_obj = fcm_calls[0][2][1]
    notif = stubs.resolve(RM, "getNotification", f"(){RMN}", [rm_obj], False)[1]
    assert stubs.resolve(RMN, "getTitle", "()Ljava/lang/String;", [notif], False)[1].text == "Alarm"

    # 4) Play Billing -> onPurchasesUpdated
    BC = "Lcom/android/billingclient/api/BillingClient;"
    BCB = "Lcom/android/billingclient/api/BillingClient$Builder;"
    bld = stubs.resolve(BC, "newBuilder", f"(Landroid/content/Context;){BCB}", [act], True)[1]
    p_lst = JObject("Lcom/android/billingclient/api/PurchasesUpdatedListener;", {})
    stubs.resolve(BCB, "setListener", f"(Lcom/android/billingclient/api/PurchasesUpdatedListener;){BCB}", [bld, p_lst], False)
    stubs.resolve(BCB, "build", f"(){BC}", [bld], False)
    assert bus.system_events.trigger_purchase_update("vip_lifetime") == 1
    p_calls = [c for c in vm_calls if c[0] == "onPurchasesUpdated"]
    assert len(p_calls) == 1


def test_app_snapshot_manager_capture_reset_and_restore(tmp_path):
    bus = _isolated_bus()
    stubs = AndroidStubs()
    attach_hw_bus(stubs, bus)

    stubs._prefs = {"user_prefs": {"token": "abc-123", "logged_in": True}}
    stubs._keystore_aliases = {"auth_key": "secret-key-mat"}
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT)")
    conn.execute("INSERT INTO items (title) VALUES ('SavedItem')")
    conn.commit()
    stubs._sqlite_conns = {"app.db": conn}

    bus.rules.add(HardwareRule(id="r_snap", name="SnapRule", subsystem="ble", op="read", target_pattern="*", response_payload="ff"))
    bus.system_events.set_permission("android.permission.CAMERA", False)
    bus.system_events.set_billing_scenario(pro_override=True, products=["pro_yearly"])

    cap = AppSnapshotManager.capture_snapshot(stubs, bus, "clean_state", base_dir=str(tmp_path))
    assert cap["prefs_files"] == 1 and cap["sqlite_dbs"] == 1
    snaps = AppSnapshotManager.list_snapshots(base_dir=str(tmp_path))
    assert len(snaps) == 1 and snaps[0]["name"] == "clean_state"

    # Reset & mutate state
    AppSnapshotManager.reset_app_state(stubs, bus)
    bus.rules.clear()
    bus.system_events.set_permission("android.permission.CAMERA", True)
    assert stubs._prefs == {}

    # Restore
    res = AppSnapshotManager.restore_snapshot(stubs, bus, "clean_state", base_dir=str(tmp_path))
    assert res["ok"] is True
    assert stubs._prefs["user_prefs"]["token"] == "abc-123"
    rows = stubs._sqlite_conns["app.db"].execute("SELECT title FROM items").fetchall()
    assert rows == [("SavedItem",)]
    assert len(bus.rules.list_rules()) == 1
    assert bus.system_events.is_granted("android.permission.CAMERA") is False
    assert AppSnapshotManager.delete_snapshot("clean_state", base_dir=str(tmp_path)) is True


def test_serversocket_accept_and_dalvik_resolve_cache():
    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    srv = JObject("Ljava/net/ServerSocket;", {})
    stubs.resolve("Ljava/net/ServerSocket;", "<init>", "(I)V", [srv, 9090], False)
    try:
        stubs.resolve("Ljava/net/ServerSocket;", "accept", "()Ljava/net/Socket;", [srv], False)
        assert False, "Erwartete SocketTimeoutException"
    except DalvikException as exc:
        assert "SocketTimeoutException" in str(exc)

    md1 = MethodDef("Lcom/demo/Base;", "ping", "()I", [], 1, 1, static=False)
    md1.insns = [("return", 0)]
    vm.register(md1)
    assert vm._resolve_method("Lcom/demo/Sub;", "Lcom/demo/Base;", "ping", "()I") is md1
    # Neue Override-Registrierung invalidiert _resolve_cache
    md2 = MethodDef("Lcom/demo/Sub;", "ping", "()I", [("const/4", 0, 7), ("return", 0)], 1, 1, static=False)
    vm.register(md2)
    resolved = vm._resolve_method("Lcom/demo/Sub;", "Lcom/demo/Base;", "ping", "()I")
    assert resolved is md2
    assert vm.invoke("Lcom/demo/Sub;", "ping", "()I", [JObject("Lcom/demo/Sub;", {})]) == 7
