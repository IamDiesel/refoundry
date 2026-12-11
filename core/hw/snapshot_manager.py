# -*- coding: utf-8 -*-
"""core.hw.snapshot_manager — Reproduzierbare App-State-Snapshots (SharedPrefs, SQLite, KeyStore, HardwareBus)."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from typing import Any, Dict, List


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(name or "").strip())
    return cleaned.strip("._") or f"snapshot_{int(time.time())}"


def _snapshot_dir(base_dir: str = ".") -> str:
    d = os.path.join(os.path.abspath(base_dir or "."), "data", "app_snapshots")
    os.makedirs(d, exist_ok=True)
    return d


def _export_sqlite_dbs(stubs: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if stubs is None:
        return out
    conns = getattr(stubs, "_sqlite_conns", None) or getattr(stubs, "sqlite_dbs", None) or {}
    if not isinstance(conns, dict):
        return out
    for db_name, conn in conns.items():
        if not isinstance(conn, sqlite3.Connection):
            continue
        try:
            dump_sql = list(conn.iterdump())
            out[str(db_name)] = dump_sql
        except Exception:
            pass
    return out


def _import_sqlite_dbs(stubs: Any, dbs_dump: Dict[str, Any]) -> int:
    if stubs is None or not isinstance(dbs_dump, dict):
        return 0
    conns = getattr(stubs, "_sqlite_conns", None)
    if not isinstance(conns, dict):
        conns = {}
        stubs._sqlite_conns = conns
    restored = 0
    for db_name, stmts in dbs_dump.items():
        if not isinstance(stmts, list):
            continue
        try:
            new_conn = sqlite3.connect(":memory:")
            script = "\n".join(str(s) for s in stmts)
            new_conn.executescript(script)
            old = conns.get(db_name)
            if isinstance(old, sqlite3.Connection) and old is not new_conn:
                try:
                    old.close()
                except Exception:
                    pass
            conns[db_name] = new_conn
            restored += 1
        except Exception:
            pass
    return restored


class AppSnapshotManager:
    """Sichert und restauriert vollständige App-Zustände als JSON-Dateien."""

    @staticmethod
    def capture_snapshot(stubs: Any, bus: Any, name: str, base_dir: str = ".") -> Dict[str, Any]:
        sname = _safe_name(name)
        prefs_raw = {}
        if stubs is not None:
            p = getattr(stubs, "_prefs", None) or getattr(stubs, "shared_prefs", None) or {}
            if isinstance(p, dict):
                prefs_raw = json.loads(json.dumps(p, default=str))
        ks_aliases = {}
        if stubs is not None and isinstance(getattr(stubs, "_keystore_aliases", None), dict):
            ks_aliases = {str(k): str(v) for k, v in stubs._keystore_aliases.items()}

        hw_state: Dict[str, Any] = {}
        if bus is not None:
            hw_state["modes"] = dict(getattr(bus, "modes", {}) or {})
            hw_state["rules"] = [r.to_dict() for r in bus.rules.list_rules()] if getattr(bus, "rules", None) else []
            if getattr(bus, "wifi", None):
                hw_state["wifi_conn"] = dict(bus.wifi.connection)
                hw_state["wifi_enabled"] = bool(bus.wifi.enabled)
            if getattr(bus, "location_sensors", None):
                hw_state["gps"] = dict(bus.location_sensors.gps)
            if getattr(bus, "system_events", None):
                hw_state["permissions"] = dict(bus.system_events.permissions)
                hw_state["billing"] = dict(bus.system_events.billing_defaults)

        payload = {
            "name": sname,
            "ts": int(time.time()),
            "package": str(getattr(stubs, "app_root", "") or "") if stubs is not None else "",
            "prefs": prefs_raw,
            "sqlite_dumps": _export_sqlite_dbs(stubs),
            "keystore_aliases": ks_aliases,
            "hw_state": hw_state,
        }
        fpath = os.path.join(_snapshot_dir(base_dir), f"{sname}.json")
        with open(fpath, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
        if bus is not None:
            bus.emit("system_events", "info", "snapshot_capture", sname, fpath)
        return {"name": sname, "path": fpath, "prefs_files": len(prefs_raw), "sqlite_dbs": len(payload["sqlite_dumps"])}

    @staticmethod
    def list_snapshots(base_dir: str = ".") -> List[Dict[str, Any]]:
        sdir = _snapshot_dir(base_dir)
        out: List[Dict[str, Any]] = []
        for fn in sorted(os.listdir(sdir)):
            if not fn.endswith(".json"):
                continue
            fp = os.path.join(sdir, fn)
            try:
                with open(fp, "r", encoding="utf-8") as fh:
                    d = json.load(fh)
                out.append({"name": d.get("name", fn[:-5]), "ts": d.get("ts", 0), "path": fp})
            except Exception:
                out.append({"name": fn[:-5], "ts": 0, "path": fp})
        return out

    @staticmethod
    def restore_snapshot(stubs: Any, bus: Any, name: str, base_dir: str = ".") -> Dict[str, Any]:
        sname = _safe_name(name)
        fpath = os.path.join(_snapshot_dir(base_dir), f"{sname}.json")
        if not os.path.isfile(fpath):
            raise FileNotFoundError(f"Snapshot nicht gefunden: {sname}")
        with open(fpath, "r", encoding="utf-8") as fh:
            data = json.load(fh)

        if stubs is not None:
            if isinstance(data.get("prefs"), dict):
                stubs._prefs = json.loads(json.dumps(data["prefs"]))
            _import_sqlite_dbs(stubs, data.get("sqlite_dumps") or {})
            if isinstance(data.get("keystore_aliases"), dict):
                stubs._keystore_aliases = dict(data["keystore_aliases"])

        hw = data.get("hw_state") or {}
        if bus is not None and isinstance(hw, dict):
            for s, m in (hw.get("modes") or {}).items():
                bus.set_mode(s, m)
            if isinstance(hw.get("rules"), list) and getattr(bus, "rules", None):
                from core.hw.rules import HardwareRule
                bus.rules.clear()
                for rd in hw["rules"]:
                    if isinstance(rd, dict):
                        bus.rules.add(HardwareRule.from_dict(rd))
            if getattr(bus, "wifi", None) and isinstance(hw.get("wifi_conn"), dict):
                bus.wifi.connection.update(hw["wifi_conn"])
                if "wifi_enabled" in hw:
                    bus.wifi.enabled = bool(hw["wifi_enabled"])
            if getattr(bus, "location_sensors", None) and isinstance(hw.get("gps"), dict):
                bus.location_sensors.gps.update(hw["gps"])
            if getattr(bus, "system_events", None):
                if isinstance(hw.get("permissions"), dict):
                    bus.system_events.permissions.update(hw["permissions"])
                if isinstance(hw.get("billing"), dict):
                    bus.system_events.set_billing_scenario(
                        pro_override=hw["billing"].get("pro_override"),
                        products=hw["billing"].get("entitled_products"),
                        response_code=hw["billing"].get("response_code"),
                    )
            bus.emit("system_events", "info", "snapshot_restore", sname, fpath)
        return {"ok": True, "name": sname, "path": fpath}

    @staticmethod
    def delete_snapshot(name: str, base_dir: str = ".") -> bool:
        sname = _safe_name(name)
        fpath = os.path.join(_snapshot_dir(base_dir), f"{sname}.json")
        if os.path.isfile(fpath):
            os.remove(fpath)
            return True
        return False

    @staticmethod
    def reset_app_state(stubs: Any, bus: Any = None) -> Dict[str, Any]:
        if stubs is not None:
            for attr in ("_prefs", "_keystore_aliases"):
                cur = getattr(stubs, attr, None)
                if isinstance(cur, dict):
                    cur.clear()
            conns = getattr(stubs, "_sqlite_conns", None)
            if isinstance(conns, dict):
                for c in conns.values():
                    try:
                        c.close()
                    except Exception:
                        pass
                conns.clear()
        if bus is not None:
            bus.emit("system_events", "info", "reset_app_state", "all", "cleared")
        return {"ok": True, "cleared": True}
