# -*- coding: utf-8 -*-
"""AP 8.3 — UI-Tests für Audio & Media, System & Snapshots, Debugger 📡 HW-Quick & Dual User/KI-Sync."""
from __future__ import annotations

import ast
import sys
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.hw import (
    BleProvider,
    CameraProvider,
    HardwareBus,
    LocationSensorsProvider,
    MediaProvider,
    SystemEventsProvider,
    WifiProvider,
    attach_hw_bus,
    get_global_hw_bus,
)
from core.java.dex_loader import AndroidStubs
from mcp_server.hw_tools import hw_media, snapshot_manage, sys_events
from ui.tabs.device_panel_tab import DevicePanelTab


def _make_full_bus() -> HardwareBus:
    bus = HardwareBus()
    bus.register_provider("camera", CameraProvider(bus))
    bus.register_provider("ble", BleProvider(bus))
    bus.register_provider("wifi", WifiProvider(bus))
    bus.register_provider("location_sensors", LocationSensorsProvider(bus))
    bus.register_provider("media", MediaProvider(bus))
    bus.register_provider("system_events", SystemEventsProvider(bus))
    return bus


def _make_tk_root():
    try:
        root = tk.Tk()
        root.withdraw()
        return root
    except tk.TclError as exc:
        pytest.skip(f"Kein Tk-Display verfuegbar: {exc}")


def test_device_panel_media_and_system_snapshots_tabs(tmp_path):
    root = _make_tk_root()
    try:
        bus = _make_full_bus()
        stubs = AndroidStubs()
        stubs._prefs = {"ui_prefs": {"tier": "free"}}
        attach_hw_bus(stubs, bus)
        fake_app = SimpleNamespace(cfg=SimpleNamespace(config={"BASE_DIR": str(tmp_path)}))

        tab = DevicePanelTab(root, app=fake_app, hw_bus=bus)
        titles = [tab.sub_nb.tab(tid, "text") for tid in tab.sub_nb.tabs()]
        assert "🎙️ Audio & Media" in titles
        assert "⚡ System & Snapshots" in titles

        # Audio & Media Tab
        tab.var_audio_src.set("sine_tone")
        tab.var_tone_hz.set("660")
        tab._apply_media()
        assert bus.media.audio_source == "sine_tone"
        assert bus.media.tone_freq_hz == 660.0
        tab._sample_media_pcm()
        assert "660.0 Hz" in tab.lbl_media_status.cget("text")

        # System & Snapshots Tab
        tab.var_perm_name.set("android.permission.CAMERA")
        tab._set_perm(False)
        assert bus.system_events.is_granted("android.permission.CAMERA") is False
        tab._set_perm(True)
        assert bus.system_events.is_granted("android.permission.CAMERA") is True

        tab.var_dl_uri.set("app://ui/test")
        tab._inject_deeplink()
        assert any(h.get("uri") == "app://ui/test" for h in bus.system_events.history)

        tab.var_fcm_title.set("UI-Push")
        tab.var_fcm_body.set("Hallo UI")
        tab._inject_fcm()
        assert any(h.get("kind") == "fcm" and h.get("title") == "UI-Push" for h in bus.system_events.history)

        tab.var_billing_pro.set(True)
        tab.var_billing_sku.set("pro_ui")
        tab._apply_billing()
        assert bus.system_events.billing_defaults["pro_override"] is True

        tab.var_snap_name.set("ui_snap")
        tab._capture_snapshot()
        assert any("ui_snap" in x for x in tab.lb_snapshots.get(0, "end"))

        stubs._prefs["ui_prefs"]["tier"] = "tampered"
        tab._restore_snapshot()
        assert stubs._prefs["ui_prefs"]["tier"] == "free"
    finally:
        root.destroy()


def test_debugger_hw_quick_dock_registration_and_actions(tmp_path):
    # Pruefe AST/Registrierung von hw_quick mit Tier "D-"
    dbg_src = (ROOT / "ui" / "tabs" / "debugger_tab.py").read_text(encoding="utf-8")
    tree = ast.parse(dbg_src)
    reg_found = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "register_view":
            args = [getattr(a, "value", None) for a in node.args[:5]]
            if args and args[0] == "hw_quick" and len(args) >= 5 and args[4] == "D-":
                reg_found = True
    assert reg_found, "DebuggerTab muss View 'hw_quick' mit Tier 'D-' (default geschlossen) registrieren"

    root = _make_tk_root()
    bus = get_global_hw_bus()
    orig_qr = bus.camera.qr_text
    orig_gps = dict(bus.location_sensors.gps)
    try:
        from ui.tabs.debugger_tab import DebuggerTab

        dummy_self = SimpleNamespace(
            app=SimpleNamespace(cfg=SimpleNamespace(config={"BASE_DIR": str(tmp_path)})),
            screen_view=None,
        )
        fr = DebuggerTab._v_hw_quick(dummy_self, root)
        acts = fr._hw_actions
        acts["var_qr"].set("https://dbg.quick/qr")
        acts["push_qr"]()
        assert bus.camera.qr_text == "https://dbg.quick/qr"

        acts["gps_preset"]("Berlin")
        assert round(bus.location_sensors.gps["lat"], 2) == 52.52

        acts["var_dl"].set("app://dbg/quick")
        acts["send_deeplink"]()
        assert any(h.get("uri") == "app://dbg/quick" for h in bus.system_events.history)

        acts["quick_snap"]()
        snap_file = tmp_path / "data" / "app_snapshots" / "quick_dbg.json"
        assert snap_file.is_file()
    finally:
        bus.camera.set_qr_text(orig_qr)
        bus.location_sensors.push_location(orig_gps["lat"], orig_gps["lon"], alt=orig_gps.get("alt", 34.0))
        root.destroy()


def test_dual_user_gui_and_ai_mcp_share_same_state(tmp_path):
    root = _make_tk_root()
    bus = get_global_hw_bus()
    stubs = AndroidStubs()
    stubs._prefs = {"shared": {"step": "1"}}
    attach_hw_bus(stubs, bus)

    orig_audio = bus.media.audio_source
    orig_freq = bus.media.tone_freq_hz
    orig_billing = dict(bus.system_events.billing_defaults)
    try:
        ctx = SimpleNamespace(cfg=SimpleNamespace(config={"BASE_DIR": str(tmp_path)}))
        fake_app = SimpleNamespace(cfg=ctx.cfg)
        dp = DevicePanelTab(root, app=fake_app, hw_bus=bus)

        # KI setzt ueber MCP-Tools Media, Billing und erzeugt einen Snapshot
        hw_media(ctx, action="status", audio_source="sine_tone", tone_freq_hz=990.0, target="headless")
        sys_events(ctx, action="billing", pro_override=True, target="headless")
        snapshot_manage(ctx, action="capture", name="ai_shared_snap", target="headless")

        # Nutzer-GUI aktualisiert -> sieht sofort denselben Zustand
        dp.refresh_all()
        assert float(dp.var_tone_hz.get()) == 990.0
        assert dp.var_billing_pro.get() is True
        assert any("ai_shared_snap" in x for x in dp.lb_snapshots.get(0, "end"))
    finally:
        bus.media.set_audio_source(orig_audio)
        bus.media.set_tone_freq(orig_freq)
        bus.system_events.billing_defaults.clear()
        bus.system_events.billing_defaults.update(orig_billing)
        root.destroy()
