# -*- coding: utf-8 -*-
"""mcp_server.hw_tools — KI-Zugriff & GUI-Synchronisation fuer Hardware-Bus, BLE Studio, System-Events & Snapshots.

Alle 9 Tools teilen sich ueber ``dispatch_hw_command()`` exakt dieselbe Single Source of Truth
(``core.hw.bus.get_global_hw_bus()`` und ``core.hw.snapshot_manager.AppSnapshotManager``)
wie das Geraete-Panel, BLE Studio und das Debugger HW-Quick-Dock.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

from core.hw.bus import HW_MODES, get_global_hw_bus
from core.hw.rules import HardwareRule
from core.hw.snapshot_manager import AppSnapshotManager


def _parse_json_maybe(val: Any, default: Any = None) -> Any:
    if val is None or val == "":
        return default
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return default
        try:
            return json.loads(s)
        except Exception:
            return default
    return default


def _parse_bytes_payload(payload: str = "", payload_hex: str = "") -> bytes:
    hx = (payload_hex or "").strip()
    if hx:
        cleaned = hx.replace("0x", "").replace(":", " ").replace(",", " ").strip()
        parts = cleaned.split()
        try:
            if len(parts) > 1:
                return bytes(int(p, 16) & 0xFF for p in parts)
            return bytes.fromhex(cleaned.replace(" ", ""))
        except Exception:
            pass
    s = payload or ""
    if not s:
        return b""
    return s.encode("utf-8", errors="replace")


def _base_dir_from(ctx: Any) -> str:
    try:
        from mcp_server.tools import _base_dir
        return _base_dir(ctx)
    except Exception:
        return os.getcwd()


def _queue_hw_gui(ctx: Any, hw_op: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        from mcp_server.tools import _queue_gui_cmd
        return _queue_gui_cmd(ctx, {"cmd": "hw_cmd", "hw_op": hw_op, "params": dict(params or {})})
    except Exception as exc:
        return {"queued": False, "error": str(exc)}


def _exec_dual(
    ctx: Any,
    hw_op: str,
    params: Optional[Dict[str, Any]] = None,
    *,
    target: str = "both",
    allow_queue: bool = True,
) -> Dict[str, Any]:
    p = dict(params or {})
    tgt = (target or "both").strip().lower()
    if tgt not in ("headless", "gui", "both"):
        tgt = "both"
    res: Dict[str, Any] = {"ok": True, "op": hw_op, "target": tgt}
    if tgt in ("headless", "both"):
        head = dispatch_hw_command(hw_op, p, base_dir=_base_dir_from(ctx))
        res.update(head)
    if allow_queue and tgt in ("gui", "both") and ctx is not None:
        q = _queue_hw_gui(ctx, hw_op, p)
        if q is not None:
            res["gui_queue"] = q
    return res


def dispatch_hw_command(
    hw_op: str,
    params: Optional[Dict[str, Any]] = None,
    *,
    base_dir: str = ".",
) -> Dict[str, Any]:
    """Fuehrt eine Hardware-/BLE-/System-/Snapshot-Operation direkt auf dem globalen Bus aus."""
    p = dict(params or {})
    bus = get_global_hw_bus()
    op = (hw_op or "").strip().lower()

    if op == "hw.status":
        cam = bus.camera
        wifi = bus.wifi
        ls = bus.location_sensors
        ble = bus.ble
        media = bus.media
        se = bus.system_events
        ev_limit = max(1, min(100, int(p.get("event_limit", 15) or 15)))
        return {
            "ok": True,
            "modes": dict(bus.modes),
            "stubs_attached": bus.active_stubs() is not None,
            "camera": {
                "source": cam.source,
                "qr_text": cam.qr_text,
                "feed_path": cam.feed_path,
                "host_camera_index": cam.host_camera_index,
                "frame_counter": cam.frame_counter,
                "last_push_target": cam.last_push_target,
                "host_cv2_available": cam.is_host_cv2_available(),
            },
            "wifi": {
                "enabled": wifi.enabled,
                "connection": dict(wifi.connection),
                "aps_count": len(wifi.aps),
                "aps": [dict(a) for a in wifi.aps[:10]],
                "nsd_count": len(wifi.nsd_services),
                "nsd_services": [dict(s) for s in wifi.nsd_services[:10]],
            },
            "location_sensors": {
                "gps": dict(ls.gps),
                "route_len": len(ls.route),
                "route_index": ls.route_index,
                "sensors": {k: list(v) for k, v in ls.sensors.items()},
                "last_nfc_tag": dict(ls.last_nfc_tag),
            },
            "ble": {
                "devices_count": len(ble.list_devices()),
                "devices": [
                    {
                        "name": d.name,
                        "address": d.address,
                        "rssi": d.rssi,
                        "services": list(d.services.keys()),
                    }
                    for d in ble.list_devices()
                ],
                "packets_count": len(ble.packets),
                "intercept_reads": ble.intercept_reads,
                "intercept_writes": ble.intercept_writes,
            },
            "media": {
                "audio_source": media.audio_source,
                "tone_freq_hz": media.tone_freq_hz,
                "wav_path": media.wav_path,
                "captured_audio_bytes": len(media.captured_audio),
                "last_output_rms": media.last_output_rms,
                "recordings_count": len(media.recordings),
                "codec_events_count": len(media.codec_events),
                "camerax_bindings": list(media.camerax_bindings),
            },
            "system_events": {
                "permissions": dict(se.permissions),
                "fcm_token": se.fcm_token,
                "fcm_topics": sorted(se.fcm_topics),
                "billing_defaults": dict(se.billing_defaults),
                "history_count": len(se.history),
            },
            "rules_count": len(bus.rules.list_rules()),
            "recorder": {"active": bus.recorder.active, "entries": len(bus.recorder.entries)},
            "replayer_entries": len(bus.replayer.entries),
            "recent_events": [
                {
                    "ts_ms": e.ts_ms,
                    "subsystem": e.subsystem,
                    "direction": e.direction,
                    "op": e.op,
                    "target": e.target,
                    "payload_preview": e.payload_preview,
                    "rule_hit": e.rule_hit,
                }
                for e in bus.events[-ev_limit:]
            ],
        }

    if op == "hw.camera":
        cam = bus.camera
        action = (p.get("action") or "status").strip().lower()
        if p.get("source"):
            cam.set_source(str(p["source"]))
        if p.get("qr_text") is not None and str(p["qr_text"]) != "":
            cam.set_qr_text(str(p["qr_text"]))
        if p.get("feed_path"):
            cam.set_feed_path(str(p["feed_path"]))
        if p.get("host_index") is not None:
            cam.host_camera_index = int(p["host_index"])
        out: Dict[str, Any] = {
            "ok": True,
            "action": action,
            "source": cam.source,
            "qr_text": cam.qr_text,
            "feed_path": cam.feed_path,
            "host_camera_index": cam.host_camera_index,
        }
        if action in ("push", "capture", "push_frame"):
            w = int(p.get("width", 320) or 320)
            h = int(p.get("height", 240) or 240)
            cid = str(p.get("camera_id", "0") or "0")
            png = cam.push_frame_to_active_view(camera_id=cid, width=w, height=h)
            out["pushed_bytes"] = len(png)
            out["last_push_target"] = cam.last_push_target
            out["frame_counter"] = cam.frame_counter
        elif action == "list_host":
            from core.hw.camera_provider import enumerate_host_cameras
            out["host_cameras"] = enumerate_host_cameras()
            out["host_cv2_available"] = cam.is_host_cv2_available()
        return out

    if op == "hw.wifi":
        wifi = bus.wifi
        action = (p.get("action") or "status").strip().lower()
        if action == "add_ap":
            ap = wifi.add_ap(
                ssid=str(p.get("ssid") or "Sim-AP"),
                bssid=str(p.get("bssid") or "02:aa:bb:cc:dd:ee"),
                capabilities=str(p.get("capabilities") or "[WPA2-PSK-CCMP][ESS]"),
                level=int(p.get("level", -50) if p.get("level") is not None else -50),
                frequency=int(p.get("frequency", 2437) if p.get("frequency") is not None else 2437),
            )
            return {"ok": True, "action": action, "ap": ap, "aps_count": len(wifi.aps)}
        if action == "remove_ap":
            removed = wifi.remove_ap(str(p.get("ssid") or ""))
            return {"ok": True, "action": action, "removed": removed, "aps_count": len(wifi.aps)}
        if action == "connect":
            conn = wifi.connect(str(p.get("ssid") or ""), ip=str(p.get("ip") or "192.168.1.42"))
            return {"ok": True, "action": action, "connection": conn}
        if action == "toggle":
            wifi.enabled = bool(p.get("enabled", not wifi.enabled))
            return {"ok": True, "action": action, "enabled": wifi.enabled}
        if action == "scan":
            aps = wifi.scan_wifi()
            return {"ok": True, "action": action, "aps": aps, "count": len(aps)}
        if action == "host_scan":
            from core.hw.wifi_provider import scan_host_wifi
            aps = scan_host_wifi()
            return {"ok": True, "action": action, "aps": aps, "count": len(aps)}
        if action == "add_nsd":
            svc = wifi.add_nsd_service(
                name=str(p.get("name") or "SimService"),
                stype=str(p.get("service_type") or "_http._tcp."),
                host=str(p.get("host") or "192.168.1.42"),
                port=int(p.get("port", 8080) or 8080),
            )
            return {"ok": True, "action": action, "service": svc, "nsd_count": len(wifi.nsd_services)}
        if action == "remove_nsd":
            removed = wifi.remove_nsd_service(str(p.get("name") or ""))
            return {"ok": True, "action": action, "removed": removed, "nsd_count": len(wifi.nsd_services)}
        return {
            "ok": True,
            "action": "status",
            "enabled": wifi.enabled,
            "connection": dict(wifi.connection),
            "aps": [dict(a) for a in wifi.aps],
            "nsd_services": [dict(s) for s in wifi.nsd_services],
        }

    if op == "hw.location_sensors":
        ls = bus.location_sensors
        action = (p.get("action") or "status").strip().lower()
        if action == "preset":
            gps = ls.set_preset(str(p.get("city") or "Berlin"))
            return {"ok": True, "action": action, "gps": gps}
        if action == "gps":
            lat = float(p.get("lat", ls.gps["lat"]))
            lon = float(p.get("lon", ls.gps["lon"]))
            alt = float(p.get("alt", ls.gps.get("alt", 34.0)))
            acc = float(p.get("acc", ls.gps.get("acc", 5.0)))
            gps = ls.push_location(lat, lon, alt=alt, acc=acc)
            return {"ok": True, "action": action, "gps": gps}
        if action == "set_route":
            wps = _parse_json_maybe(p.get("waypoints"), [])
            cnt = ls.set_route(wps if isinstance(wps, list) else [])
            return {"ok": True, "action": action, "route_len": cnt}
        if action == "step_route":
            wp = ls.step_route()
            return {"ok": wp is not None, "action": action, "gps": wp, "route_index": ls.route_index}
        if action == "sensor":
            skey = p.get("sensor", "accelerometer")
            vals = _parse_json_maybe(p.get("values"), None)
            if not isinstance(vals, list):
                vals = [float(p.get("x", 0.0)), float(p.get("y", 9.81)), float(p.get("z", 0.0))]
            notified = ls.push_sensor_event(skey, [float(v) for v in vals])
            return {"ok": True, "action": action, "sensor": skey, "values": vals, "notified": notified}
        if action == "nfc":
            notified = ls.inject_nfc_tag(
                uid_hex=str(p.get("uid_hex") or "04aabbccdd"),
                ndef_text=str(p.get("ndef_text") or "glassbox://demo"),
                ndef_uri=p.get("ndef_uri") or None,
            )
            return {"ok": True, "action": action, "last_nfc_tag": dict(ls.last_nfc_tag), "notified": notified}
        return {
            "ok": True,
            "action": "status",
            "gps": dict(ls.gps),
            "route_len": len(ls.route),
            "sensors": {k: list(v) for k, v in ls.sensors.items()},
            "last_nfc_tag": dict(ls.last_nfc_tag),
        }

    if op == "hw.media":
        media = bus.media
        action = (p.get("action") or "status").strip().lower()
        if p.get("audio_source"):
            media.set_audio_source(str(p["audio_source"]))
        if p.get("tone_freq_hz") is not None:
            media.set_tone_freq(float(p["tone_freq_hz"]))
        if p.get("wav_path"):
            media.set_wav_path(str(p["wav_path"]))
        if action == "clear_audio":
            media.clear_captured_audio()
        elif action == "sample_pcm":
            nb = int(p.get("nbytes", 1600) or 1600)
            sr = int(p.get("sample_rate", 16000) or 16000)
            pcm = media.read_pcm_bytes(nb, sr)
            return {
                "ok": True,
                "action": action,
                "bytes_read": len(pcm),
                "head_hex": pcm[:16].hex(),
                "audio_source": media.audio_source,
                "tone_freq_hz": media.tone_freq_hz,
            }
        return {
            "ok": True,
            "action": action,
            "audio_source": media.audio_source,
            "tone_freq_hz": media.tone_freq_hz,
            "wav_path": media.wav_path,
            "captured_audio_bytes": len(media.captured_audio),
            "last_output_rms": media.last_output_rms,
            "recordings": list(media.recordings[-10:]),
            "codec_events": list(media.codec_events[-10:]),
            "camerax_bindings": list(media.camerax_bindings),
        }

    if op == "hw.rules_replay":
        action = (p.get("action") or "status").strip().lower()
        if action == "set_mode":
            sub = str(p.get("subsystem") or "ble").strip()
            mode = str(p.get("mode") or "simulated").strip()
            if mode not in HW_MODES:
                return {"ok": False, "error": f"Ungueltiger Modus '{mode}' (erlaubt: {HW_MODES})"}
            bus.set_mode(sub, mode)
            return {"ok": True, "action": action, "subsystem": sub, "mode": bus.get_mode(sub)}
        if action == "add_rule":
            rule = HardwareRule(
                name=str(p.get("name") or "MCP-Regel"),
                enabled=bool(p.get("enabled", True)),
                subsystem=str(p.get("subsystem") or "*"),
                op=str(p.get("rule_op") or "*"),
                target_pattern=str(p.get("target_pattern") or "*"),
                payload_contains=str(p.get("payload_contains") or ""),
                action=str(p.get("rule_action") or "override"),
                response_payload=str(p.get("response_payload") or ""),
                notify_target=str(p.get("notify_target") or ""),
                delay_ms=int(p.get("delay_ms", 0) or 0),
                error_code=int(p.get("error_code", -1) if p.get("error_code") is not None else -1),
            )
            bus.rules.add(rule)
            return {"ok": True, "action": action, "rule": rule.to_dict(), "rules_count": len(bus.rules.list_rules())}
        if action == "remove_rule":
            ok = bus.rules.remove(str(p.get("rule_id") or ""))
            return {"ok": ok, "action": action, "rules_count": len(bus.rules.list_rules())}
        if action == "clear_rules":
            bus.rules.clear()
            return {"ok": True, "action": action, "rules_count": 0}
        if action == "list_rules":
            sub = str(p.get("subsystem") or "").strip()
            if not sub or sub == "*":
                sub = None
            return {"ok": True, "action": action, "rules": [r.to_dict() for r in bus.rules.list_rules(sub)]}
        if action == "rec_start":
            bus.recorder.start(clear=bool(p.get("clear", True)))
            return {"ok": True, "action": action, "active": bus.recorder.active}
        if action == "rec_stop":
            cnt = bus.recorder.stop()
            save_path = str(p.get("path") or "").strip()
            if save_path:
                bus.recorder.save_jsonl(save_path)
            return {"ok": True, "action": action, "active": bus.recorder.active, "entries": cnt, "path": save_path}
        if action == "replay_load":
            path = str(p.get("path") or "").strip()
            entries = _parse_json_maybe(p.get("entries"), None)
            if path:
                cnt = bus.replayer.load_jsonl(path)
            elif isinstance(entries, list):
                cnt = bus.replayer.load_entries(entries)
            else:
                return {"ok": False, "error": "replay_load benoetigt 'path' oder 'entries'"}
            return {"ok": True, "action": action, "entries": cnt}
        if action == "replay_reset":
            bus.replayer.reset()
            return {"ok": True, "action": action, "entries": len(bus.replayer.entries)}
        return {
            "ok": True,
            "action": "status",
            "modes": dict(bus.modes),
            "rules": [r.to_dict() for r in bus.rules.list_rules()],
            "recorder": {"active": bus.recorder.active, "entries": len(bus.recorder.entries)},
            "replayer_entries": len(bus.replayer.entries),
        }

    if op == "ble.studio":
        ble = bus.ble
        action = (p.get("action") or "list").strip().lower()
        addr = str(p.get("address") or "").strip()
        if action == "list":
            devs = ble.list_devices()
            return {
                "ok": True,
                "action": action,
                "devices": [
                    {
                        "name": d.name,
                        "address": d.address,
                        "rssi": d.rssi,
                        "services": {
                            su: {
                                cu: {
                                    "props": ch.properties,
                                    "hex": ch.value.hex(" "),
                                }
                                for cu, ch in svc.characteristics.items()
                            }
                            for su, svc in d.services.items()
                        },
                    }
                    for d in devs
                ],
                "packets_count": len(ble.packets),
            }
        if action == "add_preset":
            dev = ble.add_preset(str(p.get("preset") or "fitness"), address=addr)
            return {"ok": True, "action": action, "name": dev.name, "address": dev.address}
        if action == "remove":
            return {"ok": ble.remove_device(addr), "action": action, "address": addr}
        if action == "set_char":
            raw = _parse_bytes_payload(str(p.get("payload") or ""), str(p.get("payload_hex") or ""))
            ok = ble.set_char_value(
                addr or (ble.list_devices()[0].address if ble.list_devices() else ""),
                str(p.get("service_uuid") or ""),
                str(p.get("char_uuid") or ""),
                raw,
            )
            return {"ok": ok, "action": action, "bytes": len(raw)}
        if action == "notify":
            target_addr = addr or (ble.list_devices()[0].address if ble.list_devices() else "")
            raw = _parse_bytes_payload(str(p.get("payload") or ""), str(p.get("payload_hex") or ""))
            sent = ble.send_notification(target_addr, str(p.get("char_uuid") or ""), raw)
            return {"ok": True, "action": action, "address": target_addr, "notified_sessions": sent, "bytes": len(raw)}
        if action == "scan":
            return {"ok": True, "action": action, "devices": ble.scan_devices()}
        if action == "host_scan":
            found = ble.host_adapter.scan(timeout=float(p.get("timeout", 3.0) or 3.0))
            return {"ok": True, "action": action, "devices": found, "error": ble.host_adapter.last_error}
        if action == "host_connect":
            res = ble.host_adapter.connect(addr)
            return dict(res, action=action, address=addr)
        if action == "packets":
            lim = max(1, min(200, int(p.get("limit", 30) or 30)))
            pkts = [
                {
                    "ts_ms": pk.ts_ms,
                    "direction": pk.direction,
                    "address": pk.address,
                    "op": pk.op,
                    "uuid": pk.uuid,
                    "hex": pk.data.hex(" "),
                    "ascii": "".join(chr(b) if 32 <= b < 127 else "." for b in pk.data),
                    "rule_hit": pk.rule_hit,
                    "status": pk.status,
                }
                for pk in ble.packets[-lim:]
            ]
            return {"ok": True, "action": action, "packets": pkts, "total": len(ble.packets)}
        if action == "intercept":
            if p.get("intercept_reads") is not None:
                ble.intercept_reads = bool(p["intercept_reads"])
            if p.get("intercept_writes") is not None:
                ble.intercept_writes = bool(p["intercept_writes"])
            return {"ok": True, "action": action, "intercept_reads": ble.intercept_reads, "intercept_writes": ble.intercept_writes}
        return {"ok": False, "error": f"Unbekannte ble.studio action '{action}'"}

    if op == "sys.events":
        se = bus.system_events
        stubs = bus.active_stubs()
        action = (p.get("action") or "status").strip().lower()
        if action == "permission":
            perm = str(p.get("permission") or "").strip()
            granted = bool(p.get("granted", True))
            if perm.lower() in ("all", "*"):
                se.set_all_permissions(granted)
            elif perm:
                se.set_permission(perm, granted)
            return {"ok": True, "action": action, "permissions": dict(se.permissions)}
        if action == "deeplink":
            uri_val = str(p.get("uri") or "app://open")
            delivered = int(se.inject_deeplink(
                uri_val,
                action=str(p.get("intent_action") or "android.intent.action.VIEW"),
            ) or 0)
            return {"ok": True, "action": action, "uri": uri_val, "delivered": delivered}
        if action == "broadcast":
            bact = str(p.get("broadcast_action") or "android.intent.action.BATTERY_LOW")
            delivered = int(se.inject_broadcast(
                bact,
                extras=_parse_json_maybe(p.get("extras"), None),
            ) or 0)
            return {"ok": True, "action": action, "broadcast_action": bact, "delivered": delivered}
        if action == "fcm":
            delivered = int(se.inject_fcm_message(
                title=str(p.get("title") or "Test Push"),
                body=str(p.get("body") or "Nachricht vom Simulator"),
                data=_parse_json_maybe(p.get("data"), None),
                topic=str(p.get("topic") or ""),
            ) or 0)
            return {"ok": True, "action": action, "delivered": delivered}
        if action == "billing":
            pro = p.get("pro_override")
            pro_val = None if pro is None or pro == "" else bool(pro)
            products = _parse_json_maybe(p.get("products"), None)
            rc = p.get("response_code")
            rc_val = None if rc is None or rc == "" else int(rc)
            scen = se.set_billing_scenario(pro_override=pro_val, products=products, response_code=rc_val)
            out: Dict[str, Any] = {"ok": True, "action": action, "billing_defaults": scen}
            if p.get("trigger_sku"):
                trig = int(se.trigger_purchase_update(
                    str(p["trigger_sku"]),
                    state=int(p.get("purchase_state", 1) or 1),
                    acknowledged=bool(p.get("acknowledged", True)),
                ) or 0)
                out["triggered"] = trig
            return out
        return {
            "ok": True,
            "action": "status",
            "permissions": dict(se.permissions),
            "fcm_token": se.fcm_token,
            "fcm_topics": sorted(se.fcm_topics),
            "billing_defaults": dict(se.billing_defaults),
            "history": list(se.history[-20:]),
        }

    if op == "snapshot.manage":
        stubs = bus.active_stubs()
        bdir = str(p.get("base_dir") or base_dir or ".")
        action = (p.get("action") or "list").strip().lower()
        name = str(p.get("name") or "default").strip() or "default"
        if action == "capture":
            return dict(AppSnapshotManager.capture_snapshot(stubs, bus, name, base_dir=bdir), action=action)
        if action == "list":
            snaps = AppSnapshotManager.list_snapshots(base_dir=bdir)
            return {"ok": True, "action": action, "snapshots": snaps, "count": len(snaps)}
        if action == "restore":
            return dict(AppSnapshotManager.restore_snapshot(stubs, bus, name, base_dir=bdir), action=action)
        if action == "delete":
            deleted = AppSnapshotManager.delete_snapshot(name, base_dir=bdir)
            return {"ok": deleted, "action": action, "name": name}
        if action == "reset":
            return dict(AppSnapshotManager.reset_app_state(stubs, bus), action=action)
        return {"ok": False, "error": f"Unbekannte snapshot.manage action '{action}'"}

    return {"ok": False, "error": f"Unbekannter hw_op '{hw_op}'"}


# ---------------------------------------------------------------------------
# 9 MCP Tool Entrypoints
# ---------------------------------------------------------------------------

def hw_status(ctx: Any, event_limit: int = 15, target: str = "headless") -> Dict[str, Any]:
    return _exec_dual(ctx, "hw.status", {"event_limit": int(event_limit)}, target=target, allow_queue=False)


def hw_camera(
    ctx: Any,
    action: str = "push",
    source: str = "",
    qr_text: str = "",
    feed_path: str = "",
    host_index: Optional[int] = None,
    width: int = 320,
    height: int = 240,
    camera_id: str = "0",
    target: str = "both",
) -> Dict[str, Any]:
    return _exec_dual(
        ctx,
        "hw.camera",
        {
            "action": action,
            "source": source,
            "qr_text": qr_text,
            "feed_path": feed_path,
            "host_index": host_index,
            "width": width,
            "height": height,
            "camera_id": camera_id,
        },
        target=target,
    )


def hw_wifi(
    ctx: Any,
    action: str = "status",
    ssid: str = "",
    bssid: str = "02:aa:bb:cc:dd:ee",
    capabilities: str = "[WPA2-PSK-CCMP][ESS]",
    level: int = -50,
    frequency: int = 2437,
    ip: str = "192.168.1.42",
    enabled: Optional[bool] = None,
    name: str = "",
    service_type: str = "_http._tcp.",
    host: str = "192.168.1.42",
    port: int = 8080,
    target: str = "both",
) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "action": action,
        "ssid": ssid,
        "bssid": bssid,
        "capabilities": capabilities,
        "level": level,
        "frequency": frequency,
        "ip": ip,
        "name": name,
        "service_type": service_type,
        "host": host,
        "port": port,
    }
    if enabled is not None:
        params["enabled"] = bool(enabled)
    return _exec_dual(ctx, "hw.wifi", params, target=target)


def hw_location_sensors(
    ctx: Any,
    action: str = "status",
    city: str = "",
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    alt: float = 34.0,
    waypoints: str = "",
    sensor: str = "accelerometer",
    values: str = "",
    uid_hex: str = "04aabbccdd",
    ndef_text: str = "glassbox://demo",
    ndef_uri: str = "",
    target: str = "both",
) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "action": action,
        "city": city,
        "alt": alt,
        "waypoints": waypoints,
        "sensor": sensor,
        "values": values,
        "uid_hex": uid_hex,
        "ndef_text": ndef_text,
        "ndef_uri": ndef_uri,
    }
    if lat is not None:
        params["lat"] = float(lat)
    if lon is not None:
        params["lon"] = float(lon)
    return _exec_dual(ctx, "hw.location_sensors", params, target=target)


def hw_media(
    ctx: Any,
    action: str = "status",
    audio_source: str = "",
    tone_freq_hz: Optional[float] = None,
    wav_path: str = "",
    nbytes: int = 1600,
    sample_rate: int = 16000,
    target: str = "both",
) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "action": action,
        "audio_source": audio_source,
        "wav_path": wav_path,
        "nbytes": nbytes,
        "sample_rate": sample_rate,
    }
    if tone_freq_hz is not None:
        params["tone_freq_hz"] = float(tone_freq_hz)
    return _exec_dual(ctx, "hw.media", params, target=target)


def hw_rules_replay(
    ctx: Any,
    action: str = "status",
    subsystem: str = "*",
    mode: str = "simulated",
    name: str = "MCP-Regel",
    rule_id: str = "",
    rule_op: str = "*",
    target_pattern: str = "*",
    payload_contains: str = "",
    rule_action: str = "override",
    response_payload: str = "",
    notify_target: str = "",
    delay_ms: int = 0,
    error_code: int = -1,
    path: str = "",
    entries: str = "",
    clear: bool = True,
    target: str = "both",
) -> Dict[str, Any]:
    return _exec_dual(
        ctx,
        "hw.rules_replay",
        {
            "action": action,
            "subsystem": subsystem,
            "mode": mode,
            "name": name,
            "rule_id": rule_id,
            "rule_op": rule_op,
            "target_pattern": target_pattern,
            "payload_contains": payload_contains,
            "rule_action": rule_action,
            "response_payload": response_payload,
            "notify_target": notify_target,
            "delay_ms": delay_ms,
            "error_code": error_code,
            "path": path,
            "entries": entries,
            "clear": clear,
        },
        target=target,
    )


def ble_studio(
    ctx: Any,
    action: str = "list",
    address: str = "",
    preset: str = "fitness",
    service_uuid: str = "",
    char_uuid: str = "",
    payload: str = "",
    payload_hex: str = "",
    limit: int = 30,
    intercept_reads: Optional[bool] = None,
    intercept_writes: Optional[bool] = None,
    target: str = "both",
) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "action": action,
        "address": address,
        "preset": preset,
        "service_uuid": service_uuid,
        "char_uuid": char_uuid,
        "payload": payload,
        "payload_hex": payload_hex,
        "limit": limit,
    }
    if intercept_reads is not None:
        params["intercept_reads"] = bool(intercept_reads)
    if intercept_writes is not None:
        params["intercept_writes"] = bool(intercept_writes)
    return _exec_dual(ctx, "ble.studio", params, target=target)


def sys_events(
    ctx: Any,
    action: str = "status",
    permission: str = "",
    granted: bool = True,
    uri: str = "",
    intent_action: str = "android.intent.action.VIEW",
    broadcast_action: str = "",
    extras: str = "",
    title: str = "Test Push",
    body: str = "Nachricht vom Simulator",
    data: str = "",
    topic: str = "",
    pro_override: Optional[bool] = None,
    products: str = "",
    response_code: Optional[int] = None,
    trigger_sku: str = "",
    purchase_state: int = 1,
    acknowledged: bool = True,
    target: str = "both",
) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "action": action,
        "permission": permission,
        "granted": granted,
        "uri": uri,
        "intent_action": intent_action,
        "broadcast_action": broadcast_action,
        "extras": extras,
        "title": title,
        "body": body,
        "data": data,
        "topic": topic,
        "products": products,
        "trigger_sku": trigger_sku,
        "purchase_state": purchase_state,
        "acknowledged": acknowledged,
    }
    if pro_override is not None:
        params["pro_override"] = bool(pro_override)
    if response_code is not None:
        params["response_code"] = int(response_code)
    return _exec_dual(ctx, "sys.events", params, target=target)


def snapshot_manage(
    ctx: Any,
    action: str = "list",
    name: str = "default",
    target: str = "both",
) -> Dict[str, Any]:
    return _exec_dual(ctx, "snapshot.manage", {"action": action, "name": name}, target=target)
