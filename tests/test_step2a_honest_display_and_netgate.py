# -*- coding: utf-8 -*-
"""Schritt 2a — Ehrliche Anzeige (kein reconstructed / Demo-Fake), Sitzungs-Netzschranke & Schwaerzung."""
import json
from pathlib import Path
import pytest

from core.java.app_runtime import mount_inphone_runtime_if_needed
from core.java.dalvik import DalvikException, DalvikVM, DebugStop
from core.java.dex_loader import AndroidStubs
from core.java.net_recorder import NetLog, NetResponse, ReplayResponder, install_net_stubs
from core.java.rn_hermes_bridge import hermes_host_available
from core.java.seam_config import SeamConfig
from core.java.ui_mcp_bridge import DEFAULT_GLASS_OUT_DIR, build_ui_snapshot_dict, persist_live_ui_snapshot
from core.java.view_tree import ViewNode, ViewTree
from ui.controllers.debugger_controller import DEFAULT_SMALI, DebuggerController


def test_no_reconstructed_producer_and_no_rnreal_fallback(tmp_path):
    (tmp_path / "lib" / "arm64-v8a").mkdir(parents=True)
    (tmp_path / "lib" / "arm64-v8a" / "libflutter.so").write_bytes(b"ELF")
    (tmp_path / "assets" / "flutter_assets").mkdir(parents=True)

    tree = ViewTree()
    shell = ViewNode("FlutterView")
    shell.add(ViewNode("FlutterSurfaceView"))
    tree.set_root(shell)

    mounted, lbl = mount_inphone_runtime_if_needed(tree, str(tmp_path))
    assert mounted is False
    assert lbl == ""
    assert getattr(tree, "render_source", "") != "reconstructed"
    # Ohne explizites App-HBC kein automatischer Rueckgriff auf dist/rnreal.hbc
    assert hermes_host_available() is False
    assert "dbl" not in DEFAULT_SMALI
    cfg = SeamConfig.from_profile("self_cache")
    assert cfg.auto_finish_empty_onboarding is False
    assert cfg.allow_reconstructed_producers is False
    assert cfg.persist_request_bodies is False


def test_net_gate_ask_pauses_then_decides_offline_or_replay():
    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    log = NetLog()
    install_net_stubs(stubs, net_log=log, net_mode="ask")

    # Im Modus ask haelt der erste ungemockte Request mit DebugStop("net_gate_first_request")
    with pytest.raises(DebugStop) as ei:
        stubs.net_fire("GET", "https://api.example.com/v1/me?api_key=TOPSECRET", {"Authorization": "Bearer tok123"}, b"")
    assert ei.value.reason == "net_gate_first_request"
    assert any(d["kind"] == "net_gate_blocked" for d in vm.deviations.to_list())

    # Mit Callback -> 'offline' wird fuer diese Sitzung geschaltet und wirft ConnectException
    vm2 = DalvikVM()
    stubs2 = AndroidStubs(vm=vm2)
    log2 = NetLog()
    install_net_stubs(stubs2, net_log=log2, net_mode="ask", net_gate_cb=lambda req: "offline")
    with pytest.raises(DalvikException, match="ConnectException"):
        stubs2.net_fire("POST", "https://api.example.com/v1/login", {}, b"secret_pw")
    assert stubs2.net_mode == "offline"
    assert log2.entries[0]["resp"].code == 0

    # Mit Callback -> 'replay' und passender Replay-Regel laeuft der Request durch
    vm3 = DalvikVM()
    stubs3 = AndroidStubs(vm=vm3)
    log3 = NetLog()
    rr = ReplayResponder({"https://api.example.com/v1/ok": NetResponse(200, {}, b'{"ok":true}', "OK")})
    install_net_stubs(stubs3, responder=rr, net_log=log3, net_mode="ask", net_gate_cb=lambda req: "replay")
    resp = stubs3.net_fire("GET", "https://api.example.com/v1/ok", {}, b"")
    assert resp.code == 200
    assert resp.body == b'{"ok":true}'


def test_offline_and_replay_miss_throw_connect_exception_and_never_return_200():
    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    log = NetLog()
    install_net_stubs(stubs, responder=ReplayResponder({}), net_log=log, net_mode="replay")
    with pytest.raises(DalvikException, match="ConnectException"):
        stubs.net_fire("GET", "https://api.example.com/missing", {}, b"")
    assert log.entries[0]["resp"].code == 0
    assert any(d["kind"] == "net_replay_miss" for d in vm.deviations.to_list())


def test_redaction_and_data_debug_sync_output(tmp_path):
    assert DEFAULT_GLASS_OUT_DIR.replace("\\", "/").endswith("data/debug_sync/glass")
    c = DebuggerController(app=None)
    assert c.net_mode == "ask"
    c._resolve_root = lambda: str(tmp_path)
    c._resolve_pkg = lambda: "com.demo.test"
    c.net_log = NetLog()
    from core.java.net_recorder import NetRequest
    c.net_log.record(
        NetRequest(
            "POST",
            "https://api.example.com/auth?api_key=MY_KEY_999&v=1",
            {"Authorization": "Bearer super_jwt_secret", "X-Custom": "safe"},
            b'{"password":"hunter2"}',
        ),
        NetResponse(200, {"Content-Type": "application/json"}, b'{"token":"abc"}', "OK"),
    )
    # live_state.json + ui_snapshot werden unter <base>/data/debug_sync/glass/ geschrieben
    (tmp_path / "data" / "debug_sync" / "glass").mkdir(parents=True, exist_ok=True)
    c._base_dir = lambda: str(tmp_path)
    c._push_live_state_json({"mode": "paused", "step": 7, "reason": "test"})

    live_p = tmp_path / "data" / "debug_sync" / "glass" / "live_state.json"
    assert live_p.is_file()
    txt = live_p.read_text(encoding="utf-8")
    assert "super_jwt_secret" not in txt
    assert "MY_KEY_999" not in txt
    assert "hunter2" not in txt
    data = json.loads(txt)
    assert data["net_entries"][0]["req"].get("headers", {}).get("Authorization") == "[REDACTED]"
    assert "body" not in data["net_entries"][0]["req"]

    snap = build_ui_snapshot_dict(tree=ViewTree(), toast_text="Authorization: Bearer secret123")
    assert snap["render_source"] == "none"
    snap["token"] = "secret123"
    ui_p = persist_live_ui_snapshot(snap, out_dir=str(tmp_path / "data" / "debug_sync" / "glass"))
    ui_txt = Path(ui_p).read_text(encoding="utf-8")
    assert "secret123" not in ui_txt
