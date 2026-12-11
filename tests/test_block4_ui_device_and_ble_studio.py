# -*- coding: utf-8 -*-
"""Block 4 UI-Verification: DevicePanelTab, BluetoothStudioTab, DisplayTab & GUI-Notebook."""
from __future__ import annotations

import ast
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
)
from core.java.view_tree import ViewNode, ViewTree
from ui.tabs.bluetooth_studio_tab import BluetoothStudioTab
from ui.tabs.device_panel_tab import DevicePanelTab
from ui.tabs.display_tab import DisplayTab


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


def test_device_panel_tab_controls_and_bus_sync():
    root = _make_tk_root()
    try:
        bus = _make_isolated_bus()
        tab = DevicePanelTab(root, app=None, hw_bus=bus)

        # Kamera QR
        tab.var_qr_text.set("https://demo.local/pair")
        tab._apply_qr()
        assert bus.camera.source == "qr_generator"
        assert bus.camera.qr_text == "https://demo.local/pair"

        # Wi-Fi AP & NSD
        tab.var_ap_ssid.set("Studio-5G")
        tab._add_ap()
        tab._connect_ap()
        assert bus.wifi.connection["ssid"] == "Studio-5G"
        assert len(tab.tree_wifi.get_children()) >= 1
        tab.var_nsd_name.set("StudioCam")
        tab._add_nsd()
        assert any(s["name"] == "StudioCam" for s in bus.wifi.nsd_services)

        # GPS / Sensoren / NFC
        tab.var_city.set("Berlin")
        tab._apply_city_preset()
        assert abs(bus.location_sensors.gps["lat"] - 52.520008) < 1e-4
        tab._step_route()
        assert abs(bus.location_sensors.gps["lat"] - 48.137154) < 1e-4

        tab.var_sensor_key.set("light")
        tab.var_s_x.set("777.0")
        tab._push_sensor()
        assert bus.location_sensors.sensors["light"][0] == pytest.approx(777.0)

        tab.var_nfc_uid.set("04112233")
        tab.var_nfc_text.set("hello-nfc")
        tab._inject_nfc()
        assert bus.location_sensors.last_nfc_tag["uid_hex"] == "04112233"

        # Regel hinzufuegen & Event-Log
        tab.var_r_name.set("CamTest")
        tab.var_r_sub.set("camera")
        tab._add_rule()
        assert len(bus.rules.list_rules("camera")) == 1
        r_iids = tab.tree_rules.get_children()
        assert len(r_iids) == 1
        tab.tree_rules.selection_set(r_iids[0])
        tab._toggle_rule()
        assert bus.rules.list_rules("camera")[0].enabled is False

        ev = bus.emit("wifi", "in", "scan", "test", "ok")
        tab._append_event_row(ev)
        assert len(tab.tree_events.get_children()) >= 1
    finally:
        root.destroy()


def test_bluetooth_studio_tab_presets_trace_and_auto_reply_rule():
    root = _make_tk_root()
    try:
        bus = _make_isolated_bus()
        tab = BluetoothStudioTab(root, app=None, hw_bus=bus)

        # Presets hinzufuegen
        tab._add_preset("heart_rate")
        tab._add_preset("uart_nus")
        assert len(bus.ble.list_devices()) >= 3
        assert len(tab.tree_gatt.get_children()) >= 2

        # Breakpoints sync
        tab.var_int_read.set(True)
        tab.var_int_write.set(True)
        tab._sync_intercepts()
        assert bus.ble.intercept_reads is True
        assert bus.ble.intercept_writes is True

        # Char edit & Notify -> Trace
        tab.var_val_fmt.set("UTF-8")
        tab.var_char_uuid.set("6e400003-b5a3-f393-e0a9-e50e24dcca9e")
        tab.var_char_val.set("HELLO")
        tab._set_char_val()
        tab._send_notify()
        # Direkt synchron fuellen, damit kein mainloop-Pump noetig ist
        tab._rebuild_trace()
        t_iids = tab.tree_trace.get_children()
        assert len(t_iids) >= 1

        # Ein-Klick Auto-Reply Regel aus ausgewaehltem Paket
        tab.tree_trace.selection_set(t_iids[-1])
        tab._rule_from_packet()
        assert len(bus.rules.list_rules("ble")) == 1
    finally:
        root.destroy()


def test_display_tab_gfx_badge_and_frame_dump(tmp_path):
    root = _make_tk_root()
    try:
        dt = DisplayTab(root, app=None)
        tree = ViewTree()
        r = ViewNode("LinearLayout")
        r.bg = "#ffffff"
        r.bounds = (0, 0, 380, 800)
        lbl = r.add(ViewNode("TextView", text="FrameOK"))
        lbl.bounds = (10, 40, 200, 40)
        tree.set_root(r)
        dt.set_tree(tree)

        assert "SoftFB" in dt._detect_gfx_backend_label()
        out1 = tmp_path / "softfb.png"
        saved1 = dt.dump_active_frame(path=out1)
        assert saved1 == str(out1)
        assert out1.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

        # Simuliertes GLES/SwiftShader + Vulkan Framebuffer Badge
        tree._gles_last_png = out1.read_bytes()
        tree._gles_backend = "SwiftShader"
        dt.render()
        assert "SwiftShader" in dt._gfx_badge.cget("text")

        tree._vulkan_last_png = out1.read_bytes()
        tree._vulkan_backend = "vk_swiftshader"
        assert "vk_swiftshader" in dt._detect_gfx_backend_label()
        out2 = tmp_path / "vk.png"
        assert dt.dump_active_frame(path=out2) == str(out2)
        assert out2.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    finally:
        root.destroy()


def test_gui_registers_device_panel_and_bluetooth_studio_tabs():
    src = (ROOT / "gui.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    assert "DevicePanelTab" in src
    assert "BluetoothStudioTab" in src
    assert "Geräte-Panel" in src
    assert "Bluetooth Studio" in src
    assert tree is not None
