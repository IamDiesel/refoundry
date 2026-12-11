# -*- coding: utf-8 -*-
"""AP 7.3 — Verifikation der MCP-Hardware-, BLE-, System-Event- & Snapshot-Tools (Gruppe O)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from core.hw.bus import attach_hw_bus, get_global_hw_bus
from core.java.dex_loader import AndroidStubs
from mcp_server.guide import AGENT_GUIDE
from mcp_server.hw_tools import (
    ble_studio,
    dispatch_hw_command,
    hw_camera,
    hw_location_sensors,
    hw_media,
    hw_rules_replay,
    hw_status,
    hw_wifi,
    snapshot_manage,
    sys_events,
)
from mcp_server.registry import GROUP_ORDER, by_group


def _make_ctx(tmp_path: Path):
    return SimpleNamespace(cfg=SimpleNamespace(config={"BASE_DIR": str(tmp_path)}))


def test_group_o_registry_and_guide():
    groups = by_group()
    assert "O" in GROUP_ORDER
    assert "O" in groups
    ids = {s.id for s in groups["O"]}
    expected = {
        "hw.status",
        "hw.camera",
        "hw.wifi",
        "hw.location_sensors",
        "hw.media",
        "hw.rules_replay",
        "ble.studio",
        "sys.events",
        "snapshot.manage",
    }
    assert expected == ids
    for s in groups["O"]:
        assert s.tier in ("O", "P")
    assert "12." in AGENT_GUIDE
    for key in ("hw.status", "ble.studio", "sys.events", "snapshot.manage"):
        assert key in AGENT_GUIDE


def test_mcp_hw_ble_sys_snapshots_dual_and_roundtrip(tmp_path):
    ctx = _make_ctx(tmp_path)
    bus = get_global_hw_bus()
    stubs = AndroidStubs()
    attach_hw_bus(stubs, bus)

    orig_mode_ble = bus.get_mode("ble")
    orig_source = bus.camera.source
    orig_qr = bus.camera.qr_text
    orig_audio = bus.media.audio_source
    orig_freq = bus.media.tone_freq_hz
    orig_billing = dict(bus.system_events.billing_defaults)
    orig_wifi_conn = dict(bus.wifi.connection)
    added_rule_ids = []
    try:
        # 1) hw.status
        st = hw_status(ctx)
        assert st["ok"] is True
        for k in ("camera", "wifi", "location_sensors", "ble", "media", "system_events", "rules_count"):
            assert k in st

        # 2) hw.camera + GUI-Queue Sync (target="both")
        cam_res = hw_camera(
            ctx,
            action="push",
            source="qr_generator",
            qr_text="mcp://qr-test-block7",
            target="both",
        )
        assert cam_res["ok"] is True
        assert cam_res["pushed_bytes"] > 0
        assert bus.camera.qr_text == "mcp://qr-test-block7"
        qfile = tmp_path / "data" / "gui_cmd_queue.json"
        assert qfile.is_file()
        qentries = json.loads(qfile.read_text(encoding="utf-8"))
        assert any(e.get("cmd") == "hw_cmd" and e.get("hw_op") == "hw.camera" for e in qentries)

        # Exakt derselbe GUI-Queue-Dispatcher funktioniert auch direkt:
        direct = dispatch_hw_command("hw.camera", {"action": "status"})
        assert direct["qr_text"] == "mcp://qr-test-block7"

        # 3) hw.wifi
        w1 = hw_wifi(ctx, action="add_ap", ssid="MCP-Test-AP", target="headless")
        assert w1["ok"] is True
        w2 = hw_wifi(ctx, action="connect", ssid="MCP-Test-AP", target="headless")
        assert w2["connection"]["ssid"] == "MCP-Test-AP"
        w3 = hw_wifi(ctx, action="add_nsd", name="MCP-HTTP", service_type="_http._tcp.", port=9090, target="headless")
        assert w3["ok"] is True
        assert hw_wifi(ctx, action="remove_nsd", name="MCP-HTTP", target="headless")["removed"] is True
        assert hw_wifi(ctx, action="remove_ap", ssid="MCP-Test-AP", target="headless")["removed"] is True

        # 4) hw.location_sensors
        g1 = hw_location_sensors(ctx, action="preset", city="Berlin", target="headless")
        assert round(g1["gps"]["lat"], 2) == 52.52
        g2 = hw_location_sensors(ctx, action="gps", lat=48.5, lon=11.2, alt=500.0, target="headless")
        assert g2["gps"]["lat"] == 48.5
        r1 = hw_location_sensors(ctx, action="set_route", waypoints="[[50.0, 8.0], [51.0, 9.0]]", target="headless")
        assert r1["route_len"] == 2
        assert hw_location_sensors(ctx, action="step_route", target="headless")["gps"]["lat"] == 50.0
        s1 = hw_location_sensors(ctx, action="sensor", sensor="heart_rate", values="[84.0]", target="headless")
        assert s1["values"] == [84.0]
        n1 = hw_location_sensors(ctx, action="nfc", uid_hex="04CAFEBABE", ndef_text="mcp://tag", target="headless")
        assert n1["last_nfc_tag"]["uid_hex"] == "04CAFEBABE"

        # 5) hw.media
        m1 = hw_media(ctx, action="sample_pcm", audio_source="sine_tone", tone_freq_hz=880.0, nbytes=800, target="headless")
        assert m1["ok"] is True
        assert m1["bytes_read"] == 800
        assert any(b != 0 for b in bytes.fromhex(m1["head_hex"]))

        # 6) hw.rules_replay
        assert hw_rules_replay(ctx, action="set_mode", subsystem="ble", mode="rules", target="headless")["mode"] == "rules"
        rr = hw_rules_replay(
            ctx,
            action="add_rule",
            subsystem="ble",
            name="MCP-Test-Regel",
            rule_op="read",
            response_payload="AA BB",
            target="headless",
        )
        assert rr["ok"] is True
        rid = rr["rule"]["id"]
        added_rule_ids.append(rid)
        assert any(r["id"] == rid for r in hw_rules_replay(ctx, action="list_rules", target="headless")["rules"])
        assert hw_rules_replay(ctx, action="rec_start", target="headless")["active"] is True
        assert hw_rules_replay(ctx, action="rec_stop", target="headless")["active"] is False
        assert hw_rules_replay(ctx, action="remove_rule", rule_id=rid, target="headless")["ok"] is True

        # 7) ble.studio
        b1 = ble_studio(ctx, action="add_preset", preset="heart_rate", address="AA:BB:CC:77:88:99", target="headless")
        assert b1["ok"] is True
        b2 = ble_studio(
            ctx,
            action="set_char",
            address="AA:BB:CC:77:88:99",
            service_uuid="0000180d-0000-1000-8000-00805f9b34fb",
            char_uuid="00002a37-0000-1000-8000-00805f9b34fb",
            payload_hex="00 55",
            target="headless",
        )
        assert b2["ok"] is True
        b3 = ble_studio(
            ctx,
            action="notify",
            address="AA:BB:CC:77:88:99",
            char_uuid="00002a37-0000-1000-8000-00805f9b34fb",
            payload_hex="00 56",
            target="headless",
        )
        assert b3["ok"] is True
        assert ble_studio(ctx, action="packets", limit=5, target="headless")["total"] >= 1
        assert ble_studio(ctx, action="intercept", intercept_reads=True, target="headless")["intercept_reads"] is True
        ble_studio(ctx, action="intercept", intercept_reads=False, target="headless")
        ble_studio(ctx, action="remove", address="AA:BB:CC:77:88:99", target="headless")

        # 8) sys.events
        p1 = sys_events(ctx, action="permission", permission="android.permission.CAMERA", granted=False, target="headless")
        assert p1["permissions"]["android.permission.CAMERA"] is False
        p2 = sys_events(ctx, action="permission", permission="android.permission.CAMERA", granted=True, target="headless")
        assert p2["permissions"]["android.permission.CAMERA"] is True
        assert sys_events(ctx, action="deeplink", uri="app://item/42", target="headless")["ok"] is True
        assert sys_events(ctx, action="broadcast", broadcast_action="com.example.TEST", target="headless")["ok"] is True
        assert sys_events(ctx, action="fcm", title="Hallo", body="Push-Test", target="headless")["ok"] is True
        bill = sys_events(ctx, action="billing", pro_override=True, trigger_sku="pro_yearly", target="headless")
        assert bill["billing_defaults"]["pro_override"] is True

        # 9) snapshot.manage
        if not hasattr(stubs, "_prefs") or stubs._prefs is None:
            stubs._prefs = {}
        stubs._prefs.setdefault("mcp_prefs", {})["token"] = "snap-token-1"
        c_res = snapshot_manage(ctx, action="capture", name="mcp_snap_1", target="headless")
        assert c_res["ok"] is True
        l_res = snapshot_manage(ctx, action="list", target="headless")
        assert any(s["name"] == "mcp_snap_1" for s in l_res["snapshots"])

        stubs._prefs["mcp_prefs"]["token"] = "mutated"
        r_res = snapshot_manage(ctx, action="restore", name="mcp_snap_1", target="headless")
        assert r_res["ok"] is True
        assert stubs._prefs["mcp_prefs"]["token"] == "snap-token-1"
        assert snapshot_manage(ctx, action="delete", name="mcp_snap_1", target="headless")["ok"] is True
    finally:
        for rid in added_rule_ids:
            bus.rules.remove(rid)
        bus.set_mode("ble", orig_mode_ble)
        bus.camera.set_source(orig_source)
        bus.camera.set_qr_text(orig_qr)
        bus.media.set_audio_source(orig_audio)
        bus.media.set_tone_freq(orig_freq)
        bus.system_events.billing_defaults.clear()
        bus.system_events.billing_defaults.update(orig_billing)
        bus.wifi.connection.clear()
        bus.wifi.connection.update(orig_wifi_conn)
