# -*- coding: utf-8 -*-
"""End-to-End Workflow-Audit über alle Module:
GlassAppRunner (BabyCam) <-> HardwareBus <-> Camera/BLE/WiFi/GPS/Sensoren/NFC <->
Java GLES20 / Native Vulkan / Canvas <-> WebView / WorkManager / Dalvik <->
GUI (DisplayTab, DevicePanelTab, BluetoothStudioTab, Debugger-Screen, Quick-Jumps).
"""
from __future__ import annotations

import os
import sys
import tkinter as tk
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.hw import (
    BleProvider,
    CameraProvider,
    HardwareBus,
    LocationSensorsProvider,
    WifiProvider,
    attach_hw_bus,
    get_global_hw_bus,
)
from core.java.dalvik import DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.glass_runner import GlassAppRunner
from core.java.objects import JArray, JObject, JString
from core.java.view_tree import ViewNode, ViewTree, install_view_stubs
from core.native.engine_arm64 import Arm64Engine
from core.native.libc_stubs import install_libc_stubs
from core.native.vulkan_host_bridge import install_vulkan_host_stubs
from services.native_ffi_service import NativeFfiService
from ui.tabs.bluetooth_studio_tab import BluetoothStudioTab
from ui.tabs.device_panel_tab import DevicePanelTab
from ui.tabs.display_tab import DisplayTab


class _MockNotebook:
    def __init__(self) -> None:
        self.selected = None

    def select(self, tab) -> None:
        self.selected = tab


class _MockApp:
    def __init__(self) -> None:
        self.notebook = _MockNotebook()
        self.display_tab = None
        self.device_panel_tab = None
        self.bluetooth_studio_tab = None
        self.debugger_tab = None

    def after(self, ms: int, fn) -> None:
        fn()


class _RecordingVM:
    def __init__(self) -> None:
        self.calls = []
        self._methods = {}

    def _resolve_method(self, _cls, _decl, mname, sig):
        return (mname, sig)

    def _run_mdef(self, md, args):
        mname, sig = md
        self.calls.append((mname, sig, args))
        return None

    def invoke_virtual(self, obj, mname, sig, args):
        self.calls.append((mname, sig, list(args)))
        return None


def _make_isolated_bus() -> HardwareBus:
    bus = HardwareBus()
    bus.register_provider("camera", CameraProvider(bus))
    bus.register_provider("ble", BleProvider(bus))
    bus.register_provider("wifi", WifiProvider(bus))
    bus.register_provider("location_sensors", LocationSensorsProvider(bus))
    return bus


def _make_tk_root():
    try:
        root = tk.Tk()
        root.withdraw()
        return root
    except tk.TclError as exc:
        pytest.skip(f"Kein Tk-Display verfuegbar: {exc}")


def test_real_babycam_glass_runner_wires_global_bus_and_gui(tmp_path):
    babycam_dir = ROOT / "source" / "com.arjonasoftware.babycam" / "base_unpacked_apktool"
    if not babycam_dir.is_dir():
        pytest.skip("BabyCam test APK nicht vorhanden")
    root = _make_tk_root()
    bus = get_global_hw_bus()
    try:
        app = _MockApp()
        app.display_tab = DisplayTab(root, app=app)
        app.device_panel_tab = DevicePanelTab(root, app=app, hw_bus=bus)
        app.bluetooth_studio_tab = BluetoothStudioTab(root, app=app, hw_bus=bus)

        runner = GlassAppRunner(str(babycam_dir), zone="original", log_fn=lambda _m: None)
        res = runner.run(max_steps=120000, max_wall_s=15.0)
        assert res.get("view_nodes", 0) >= 10
        st = bus.active_stubs()
        assert st is not None and getattr(st, "_hw_bus", None) is bus
        vt = getattr(st, "view_tree", None)
        assert vt is not None and vt.root is not None

        # GUI zeigt aktive Session + rendert + exportiert PNG
        app.display_tab.set_tree(vt, vm=st.vm, activity=getattr(st, "_current_activity", None))
        app.device_panel_tab.on_app_changed(res.get("package"))
        app.bluetooth_studio_tab.on_app_changed(res.get("package"))
        assert "Aktive App-Session" in app.device_panel_tab.lbl_session.cget("text")
        assert "GATT-Session" in app.bluetooth_studio_tab.lbl_session.cget("text")

        snap = tmp_path / "babycam_frame.png"
        assert app.display_tab.dump_active_frame(path=snap) == str(snap)
        assert snap.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    finally:
        bus.rules.clear()
        bus.events.clear()
        bus.ble.packets.clear()
        bus.wifi.connect("HomeWiFi")
        bus._active_stubs_ref = None
        root.destroy()


def test_full_virtual_debugging_workflow_all_modules_wired(tmp_path):
    root = _make_tk_root()
    try:
        bus = _make_isolated_bus()
        vm = DalvikVM()
        vm_calls = []
        orig_iv = vm.invoke_virtual

        def _rec_iv(obj, mname, sig, args):
            vm_calls.append((mname, sig, list(args)))
            return None

        vm.invoke_virtual = _rec_iv
        stubs = AndroidStubs(vm=vm)
        attach_hw_bus(stubs, bus)
        tree = install_view_stubs(stubs)

        # Activity + Surface/PreviewView im ViewTree verankern
        act = JObject("Lcom/demo/E2EActivity;", {})
        stubs._current_activity = act
        root_node = ViewNode("LinearLayout", vid="e2e_root")
        root_node.bounds = (0, 0, 380, 800)
        preview = root_node.add(ViewNode("PreviewView", vid="cam_preview"))
        preview.bounds = (10, 20, 320, 240)
        tree.set_root(root_node)

        # GUI aufbauen + Querverbindungen (Anzeige + Geräte-Panel + BLE Studio + Debugger Screen)
        app = _MockApp()
        dbg_screen = DisplayTab(root, app=app, embedded=True)
        app.debugger_tab = type("_Dbg", (), {"screen_view": dbg_screen})()
        app.display_tab = DisplayTab(root, app=app)
        app.device_panel_tab = DevicePanelTab(root, app=app, hw_bus=bus)
        app.bluetooth_studio_tab = BluetoothStudioTab(root, app=app, hw_bus=bus)
        app.display_tab.set_tree(tree)
        dbg_screen.set_tree(tree)

        # Quick-Jump Check zwischen Anzeige, Geräte-Panel und BLE Studio
        app.display_tab._select_main_tab("device_panel_tab")
        assert app.notebook.selected is app.device_panel_tab
        app.device_panel_tab._select_tab("bluetooth_studio_tab")
        assert app.notebook.selected is app.bluetooth_studio_tab

        # --- 1) Recorder Start + Kamera-Workflow (QR + Host-Index + Frame-Push -> DisplayTab) ---
        bus.recorder.start(clear=True)
        app.device_panel_tab.var_qr_text.set("e2e://camera-qr-77")
        app.device_panel_tab._apply_qr()
        app.device_panel_tab.cmb_host_cams["values"] = ["0: Cam0", "2: USB Cam"]
        app.device_panel_tab.var_host_cam.set("2: USB Cam")
        app.device_panel_tab._sync_host_cam_index()
        assert bus.camera.host_camera_index == 2
        app.device_panel_tab._push_cam_frame()
        assert isinstance(preview.props.get("gles_frame_png"), (bytes, bytearray))
        assert preview.props["gles_frame_png"][:8] == b"\x89PNG\r\n\x1a\n"
        assert "PreviewView" in bus.camera.last_push_target
        cam_png = tmp_path / "cam_push.png"
        assert app.display_tab.dump_active_frame(path=cam_png) == str(cam_png)

        # --- 2) Bluetooth Studio: Preset, aktiver Breakpoint, Auto-Reply-Regel -> Sync ins Geräte-Panel ---
        app.bluetooth_studio_tab._add_preset("uart_nus")
        uart = next(d for d in bus.ble.list_devices() if d.name == "Sim-BLE-UART")
        BA = "Landroid/bluetooth/BluetoothAdapter;"
        BD = "Landroid/bluetooth/BluetoothDevice;"
        BG = "Landroid/bluetooth/BluetoothGatt;"
        BGS = "Landroid/bluetooth/BluetoothGattService;"
        BGC = "Landroid/bluetooth/BluetoothGattCharacteristic;"

        adapter = stubs.resolve(BA, "getDefaultAdapter", f"(){BA}", [], True)[1]
        rdev = stubs.resolve(BA, "getRemoteDevice", f"(Ljava/lang/String;){BD}", [adapter, JString(uart.address)], False)[1]
        gatt_cb = JObject("Landroid/bluetooth/BluetoothGattCallback;", {})
        gatt = stubs.resolve(BD, "connectGatt", f"(Landroid/content/Context;ZLandroid/bluetooth/BluetoothGattCallback;){BG}", [rdev, None, 1, gatt_cb], False)[1]
        stubs.resolve(BG, "discoverServices", "()Z", [gatt], False)
        svc = stubs.resolve(BG, "getService", f"(Ljava/util/UUID;){BGS}", [gatt, JString("6e400001-b5a3-f393-e0a9-e50e24dcca9e")], False)[1]
        rx_c = stubs.resolve(BGS, "getCharacteristic", f"(Ljava/util/UUID;){BGC}", [svc, JString("6e400002-b5a3-f393-e0a9-e50e24dcca9e")], False)[1]
        tx_c = stubs.resolve(BGS, "getCharacteristic", f"(Ljava/util/UUID;){BGC}", [svc, JString("6e400003-b5a3-f393-e0a9-e50e24dcca9e")], False)[1]

        # Read-Breakpoint aktivieren mit Hex-Override
        app.bluetooth_studio_tab.var_int_read.set(True)
        app.bluetooth_studio_tab.var_bp_override.set("4f 4b")  # "OK"
        app.bluetooth_studio_tab._sync_intercepts()
        assert callable(bus.ble.breakpoint_cb)
        stubs.resolve(BG, "readCharacteristic", f"({BGC})Z", [gatt, tx_c], False)
        read_calls = [c for c in vm_calls if c[0] == "onCharacteristicRead"]
        assert read_calls and bytes(read_calls[-1][2][2].fields["_val"]) == b"OK"

        # Breakpoint-Override deaktivieren, Write auf RX trace -> Auto-Reply-Regel -> Sync zu Geräte-Panel
        app.bluetooth_studio_tab.var_int_read.set(False)
        app.bluetooth_studio_tab.var_bp_override.set("")
        app.bluetooth_studio_tab._sync_intercepts()
        stubs.resolve(BGC, "setValue", "([B)Z", [rx_c, JArray("[B", list(b"CMD"))], False)
        stubs.resolve(BG, "writeCharacteristic", f"({BGC})Z", [gatt, rx_c], False)
        app.bluetooth_studio_tab._rebuild_trace()
        iids = app.bluetooth_studio_tab.tree_trace.get_children()
        assert iids
        app.bluetooth_studio_tab.tree_trace.selection_set(iids[-1])
        app.bluetooth_studio_tab.var_val_fmt.set("UTF-8")
        app.bluetooth_studio_tab.var_char_val.set("ACK")
        app.bluetooth_studio_tab.var_char_uuid.set("6e400003-b5a3-f393-e0a9-e50e24dcca9e")
        app.bluetooth_studio_tab._rule_from_packet()

        # Live-Regel-Sync ins Geräte-Panel pruefen
        app.device_panel_tab.refresh_rules()
        assert len(app.device_panel_tab.tree_rules.get_children()) == 1

        # Erneuter Write loest jetzt Auto-Notify aus!
        stubs.resolve(BG, "writeCharacteristic", f"({BGC})Z", [gatt, rx_c], False)
        ntf_calls = [c for c in vm_calls if c[0] == "onCharacteristicChanged"]
        assert len(ntf_calls) == 1
        assert bytes(ntf_calls[0][2][2].fields["_val"]) == b"ACK"

        # --- 3) Wi-Fi + mDNS ---
        app.device_panel_tab.var_ap_ssid.set("E2E-Lab-5G")
        app.device_panel_tab.var_ap_freq.set("5240")
        app.device_panel_tab._add_ap()
        app.device_panel_tab._connect_ap()
        app.device_panel_tab.var_nsd_name.set("E2E-Cam")
        app.device_panel_tab._add_nsd()
        winfo = stubs.resolve("Landroid/net/wifi/WifiManager;", "getConnectionInfo", "()Landroid/net/wifi/WifiInfo;", [None], False)[1]
        assert stubs.resolve("Landroid/net/wifi/WifiInfo;", "getSSID", "()Ljava/lang/String;", [winfo], False)[1].text == '"E2E-Lab-5G"'
        nsd_lst = JObject("Landroid/net/nsd/NsdManager$DiscoveryListener;", {})
        stubs.resolve("Landroid/net/nsd/NsdManager;", "discoverServices", "(Ljava/lang/String;ILandroid/net/nsd/NsdManager$DiscoveryListener;)V", [None, JString("_http._tcp."), 1, nsd_lst], False)
        assert any(c[0] == "onServiceFound" for c in vm_calls)

        # --- 4) GPS + Sensoren + NFC (_current_activity) ---
        app.device_panel_tab.var_city.set("Berlin")
        app.device_panel_tab._apply_city_preset()
        loc = stubs.resolve("Landroid/location/LocationManager;", "getLastKnownLocation", "(Ljava/lang/String;)Landroid/location/Location;", [None, JString("gps")], False)[1]
        assert abs(loc.fields["_lat"] - 52.520008) < 1e-4

        s_lst = JObject("Landroid/hardware/SensorEventListener;", {})
        accel = stubs.resolve("Landroid/hardware/SensorManager;", "getDefaultSensor", "(I)Landroid/hardware/Sensor;", [None, 1], False)[1]
        stubs.resolve("Landroid/hardware/SensorManager;", "registerListener", "(Landroid/hardware/SensorEventListener;Landroid/hardware/Sensor;I)Z", [None, s_lst, accel, 3], False)
        app.device_panel_tab.var_sensor_key.set("accelerometer")
        app.device_panel_tab.var_s_x.set("3.5")
        app.device_panel_tab._push_sensor()
        assert any(c[0] == "onSensorChanged" for c in vm_calls)

        app.device_panel_tab.var_nfc_uid.set("04CAFE01")
        app.device_panel_tab.var_nfc_text.set("e2e://tag")
        app.device_panel_tab._inject_nfc()
        assert any(c[0] == "onNewIntent" for c in vm_calls)

        # --- 5) Recorder -> JSONL -> Replay-Check ---
        rec_cnt = bus.recorder.stop()
        assert rec_cnt >= 4
        jpath = tmp_path / "e2e_session.jsonl"
        assert bus.recorder.save_jsonl(jpath) == rec_cnt
        assert bus.replayer.load_jsonl(jpath) == rec_cnt

        # --- 6) Java GLES20 + Native Vulkan + DisplayTab GFX-Badge ---
        stubs.resolve("Landroid/opengl/GLES20;", "glClearColor", "(FFFF)V", [0.1, 0.2, 0.8, 1.0], True)
        stubs.resolve("Landroid/opengl/GLES20;", "glClear", "(I)V", [0x4000], True)
        stubs._java_gl_state.swap_and_publish(target_node=preview)
        assert "Java-GLES20" in app.display_tab._detect_gfx_backend_label()

        eng = Arm64Engine(backend="arm64mini")
        ffi = NativeFfiService(publish=False)
        install_libc_stubs(eng, ffi)
        vk = install_vulkan_host_stubs(eng, ffi, stubs=stubs)
        assert vk.backend_kind in ("host_vk", "soft_vk")
        base = 0xA0000
        eng.cpu.sp = 0x7FFF0000
        # CreateInstance -> PhysicalDevice -> Device -> Swapchain -> Present
        inst_ptr, cnt_ptr, pd_ptr, dev_ptr, sw_ci, sw_ptr, idx_ptr, pi_ptr, sws_arr = (
            base + 0x10, base + 0x20, base + 0x30, base + 0x40, base + 0x100, base + 0x200, base + 0x210, base + 0x240, base + 0x290
        )
        eng.cpu.x[2] = inst_ptr
        vk.handler_map["vkCreateInstance"](eng.cpu, None)
        inst_h = int.from_bytes(eng.cpu.m.rb(inst_ptr, 8), "little")
        eng.cpu.x[0], eng.cpu.x[1], eng.cpu.x[2] = inst_h, cnt_ptr, pd_ptr
        eng.cpu.m.wb(cnt_ptr, (1).to_bytes(4, "little"))
        vk.handler_map["vkEnumeratePhysicalDevices"](eng.cpu, None)
        pd_h = int.from_bytes(eng.cpu.m.rb(pd_ptr, 8), "little")
        eng.cpu.x[0], eng.cpu.x[3] = pd_h, dev_ptr
        vk.handler_map["vkCreateDevice"](eng.cpu, None)
        dev_h = int.from_bytes(eng.cpu.m.rb(dev_ptr, 8), "little")
        eng.cpu.m.wb(sw_ci + 44, (48).to_bytes(4, "little") + (48).to_bytes(4, "little"))
        eng.cpu.x[0], eng.cpu.x[1], eng.cpu.x[3] = dev_h, sw_ci, sw_ptr
        vk.handler_map["vkCreateSwapchainKHR"](eng.cpu, None)
        sw_h = int.from_bytes(eng.cpu.m.rb(sw_ptr, 8), "little")
        eng.cpu.m.wb(sws_arr, sw_h.to_bytes(8, "little"))
        eng.cpu.m.wb(pi_ptr + 32, (1).to_bytes(4, "little"))
        eng.cpu.m.wb(pi_ptr + 40, sws_arr.to_bytes(8, "little"))
        eng.cpu.m.wb(pi_ptr + 48, idx_ptr.to_bytes(8, "little"))
        eng.cpu.x[1] = pi_ptr
        vk.handler_map["vkQueuePresentKHR"](eng.cpu, None)
        assert "Vulkan" in app.display_tab._detect_gfx_backend_label()
        vk_png = tmp_path / "vk_e2e.png"
        assert app.display_tab.dump_active_frame(path=vk_png) == str(vk_png)
        assert vk_png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

        # --- 7) WebView JS + Choreographer Frame Tick ---
        from core.java.webview_bridge import eval_webview_js
        wv_node = root_node.add(ViewNode("WebView", vid="wv_e2e"))
        wv = JObject("Landroid/webkit/WebView;", {"$view": wv_node})
        eval_webview_js(stubs, vm, tree, wv_node, wv, "window.location.href='myapp://oauth?code=999';")
        assert "myapp://oauth?code=999" in (stubs.__dict__.get("_oauth_redirects") or [])
        assert stubs.tick_choreographer_frame(max_frames=1) == 0
    finally:
        root.destroy()
