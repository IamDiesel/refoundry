# -*- coding: utf-8 -*-
"""core.hw.wifi_provider — Modulares Wi-Fi & mDNS/NSD Hardware-Subsystem.

Unterstützt:
  - ``simulated``: Verwaltete AP-Liste, aktive WifiInfo & mDNS/NSD-Services
  - ``host_hw``: Echter Windows-WLAN-Scan via ``netsh wlan show networks mode=bssid``
  - ``rules``: Regelbasierte AP-/NSD-Overrides über ``HardwareRuleEngine``
  - ``replay``: Aufgezeichnete JSONL-Scan-/Connect-Events
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
from typing import Any, Dict, List, Optional

from core.java.objects import JArray, JObject, JString


def _txt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, JString):
        return v.text or ""
    if isinstance(v, JObject) and "text" in v.fields:
        return str(v.fields["text"] or "")
    return str(v)


def _channel_to_freq_mhz(channel: int) -> int:
    ch = int(channel)
    if 1 <= ch <= 13:
        return 2407 + ch * 5
    if ch == 14:
        return 2484
    if 32 <= ch <= 177:
        return 5000 + ch * 5
    return 2437


def _percent_to_dbm(pct: int) -> int:
    p = max(0, min(100, int(pct)))
    return int(round((p / 2.0) - 100.0))


def parse_netsh_wlan_output(text: str) -> List[Dict[str, Any]]:
    """Parst ``netsh wlan show networks mode=bssid`` (DE/EN) robust in AP-Dictionaries."""
    aps: List[Dict[str, Any]] = []
    cur_ssid = ""
    cur_auth = "WPA2"
    cur_ap: Optional[Dict[str, Any]] = None

    def _flush_ap() -> None:
        nonlocal cur_ap
        if cur_ap and cur_ap.get("bssid"):
            aps.append(cur_ap)
        cur_ap = None

    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_ssid = re.match(r"^SSID\s+\d+\s*:\s*(.*)$", line, re.IGNORECASE)
        if m_ssid:
            _flush_ap()
            cur_ssid = m_ssid.group(1).strip() or "<hidden>"
            cur_auth = "WPA2"
            continue
        m_auth = re.match(r"^(?:Authentication|Authentifizierung)\s*:\s*(.+)$", line, re.IGNORECASE)
        if m_auth:
            cur_auth = m_auth.group(1).strip()
            if cur_ap is not None:
                cur_ap["capabilities"] = f"[{cur_auth}]"
            continue
        m_bssid = re.match(r"^BSSID\s+\d+\s*:\s*([0-9a-fA-F:]{11,})", line, re.IGNORECASE)
        if m_bssid:
            _flush_ap()
            cur_ap = {
                "ssid": cur_ssid or "<hidden>",
                "bssid": m_bssid.group(1).lower(),
                "capabilities": f"[{cur_auth}]",
                "level": -55,
                "frequency": 2437,
                "channel": 6,
            }
            continue
        if cur_ap is not None:
            m_sig = re.match(r"^Signal\s*:\s*(\d+)\s*%", line, re.IGNORECASE)
            if m_sig:
                cur_ap["level"] = _percent_to_dbm(int(m_sig.group(1)))
                continue
            m_ch = re.match(r"^(?:Channel|Kanal)\s*:\s*(\d+)", line, re.IGNORECASE)
            if m_ch:
                ch = int(m_ch.group(1))
                cur_ap["channel"] = ch
                cur_ap["frequency"] = _channel_to_freq_mhz(ch)
                continue
    _flush_ap()
    return aps


def scan_host_wifi(timeout: float = 5.0) -> List[Dict[str, Any]]:
    """Führt einen WLAN-Scan über Windows ``netsh wlan show networks mode=bssid`` aus."""
    try:
        proc = subprocess.run(
            ["netsh", "wlan", "show", "networks", "mode=bssid"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0 and not proc.stdout:
            return []
        return parse_netsh_wlan_output(proc.stdout or "")
    except Exception:
        return []


def _ip_str_to_int_le(ip_str: str) -> int:
    parts = [int(p) & 0xFF for p in str(ip_str).split(".")[:4]]
    while len(parts) < 4:
        parts.append(0)
    return parts[0] | (parts[1] << 8) | (parts[2] << 16) | (parts[3] << 24)


class WifiProvider:
    """Modulares Wi-Fi & NSD/mDNS Subsystem für Simulator und Geräte-Panel."""

    def __init__(self, bus: Any) -> None:
        self.bus = bus
        self._lock = threading.RLock()
        self.enabled: bool = True
        self.aps: List[Dict[str, Any]] = [
            {"ssid": "HomeWiFi", "bssid": "02:11:22:33:44:55", "capabilities": "[WPA2-PSK-CCMP][ESS]", "level": -44, "frequency": 5180},
            {"ssid": "Device-AP", "bssid": "02:11:22:33:44:66", "capabilities": "[WPA2-PSK-CCMP][ESS]", "level": -56, "frequency": 2437},
            {"ssid": "Guest-Net", "bssid": "02:11:22:33:44:77", "capabilities": "[ESS]", "level": -68, "frequency": 2412},
        ]
        self.connection: Dict[str, Any] = {
            "ssid": "HomeWiFi",
            "bssid": "02:11:22:33:44:55",
            "ip": "192.168.1.42",
            "link_speed": 433,
            "rssi": -44,
            "frequency": 5180,
            "network_id": 1,
        }
        self.nsd_services: List[Dict[str, Any]] = [
            {"name": "SimDevice-HTTP", "type": "_http._tcp.", "host": "192.168.1.42", "port": 8080},
        ]
        self._scan_listeners: List[tuple] = []

    def add_ap(self, ssid: str, bssid: str = "02:aa:bb:cc:dd:ee", capabilities: str = "[WPA2-PSK-CCMP][ESS]",
               level: int = -50, frequency: int = 2437) -> Dict[str, Any]:
        with self._lock:
            for ap in self.aps:
                if ap["ssid"] == ssid and ap["bssid"] == bssid:
                    ap.update({"capabilities": capabilities, "level": int(level), "frequency": int(frequency)})
                    return dict(ap)
            entry = {
                "ssid": str(ssid),
                "bssid": str(bssid).lower(),
                "capabilities": str(capabilities),
                "level": int(level),
                "frequency": int(frequency),
            }
            self.aps.append(entry)
            return dict(entry)

    def remove_ap(self, ssid: str) -> bool:
        with self._lock:
            before = len(self.aps)
            self.aps = [a for a in self.aps if a.get("ssid") != ssid]
            return len(self.aps) < before

    def add_nsd_service(self, name: str, stype: str = "_http._tcp.", host: str = "192.168.1.42", port: int = 8080) -> Dict[str, Any]:
        with self._lock:
            entry = {"name": str(name), "type": str(stype), "host": str(host), "port": int(port)}
            self.nsd_services = [s for s in self.nsd_services if not (s["name"] == entry["name"] and s["type"] == entry["type"])]
            self.nsd_services.append(entry)
            return dict(entry)

    def remove_nsd_service(self, name: str) -> bool:
        with self._lock:
            before = len(self.nsd_services)
            self.nsd_services = [s for s in self.nsd_services if s.get("name") != name]
            return len(self.nsd_services) < before

    def connect(self, ssid: str, ip: str = "192.168.1.42") -> Dict[str, Any]:
        with self._lock:
            rule = self.bus.rules.evaluate("wifi", "connect", ssid, ssid.encode("utf-8"))
            if rule is not None and rule.action == "override":
                try:
                    rp = (rule.response_payload or "").strip()
                    ov = json.loads(rp) if rp.startswith("{") else {"ssid": rp or ssid}
                except Exception:
                    ov = {"ssid": ssid}
                self.connection.update(ov)
                self.bus.emit("wifi", "out", "connect", ssid, json.dumps(self.connection), rule_hit=rule.name or rule.id)
                return dict(self.connection)
            match = next((a for a in self.aps if a.get("ssid") == ssid), None)
            self.connection = {
                "ssid": ssid,
                "bssid": match["bssid"] if match else "02:11:22:33:44:99",
                "ip": ip,
                "link_speed": 433 if (match and int(match.get("frequency", 2437)) >= 5000) else 144,
                "rssi": int(match.get("level", -50)) if match else -50,
                "frequency": int(match.get("frequency", 5180)) if match else 5180,
                "network_id": 1,
            }
            self.bus.emit("wifi", "out", "connect", ssid, json.dumps(self.connection))
            return dict(self.connection)

    def scan_wifi(self) -> List[Dict[str, Any]]:
        mode = self.bus.get_mode("wifi")
        if mode == "replay":
            rep = self.bus.replayer.next_for("wifi", "scan")
            if isinstance(rep, list):
                self.bus.emit("wifi", "in", "scan", "", f"replay({len(rep)} APs)", record=False)
                return [dict(x) for x in rep if isinstance(x, dict)]
            if isinstance(rep, dict) and isinstance(rep.get("aps"), list):
                return [dict(x) for x in rep["aps"]]
        if mode == "host_hw":
            host_aps = scan_host_wifi()
            if host_aps:
                with self._lock:
                    self.aps = host_aps
                self.bus.emit("wifi", "in", "scan", "host_wlan", host_aps)
                return [dict(a) for a in host_aps]
        rule = self.bus.rules.evaluate("wifi", "scan", self.connection.get("ssid", ""), b"")
        if rule is not None and rule.action in ("override", "inject"):
            try:
                rp = (rule.response_payload or "").strip()
                parsed = json.loads(rp) if rp.startswith("[") else json.loads(rule.payload_bytes().decode("utf-8"))
                if isinstance(parsed, list):
                    self.bus.emit("wifi", "in", "scan", "rule", parsed, rule_hit=rule.name or rule.id)
                    return [dict(x) for x in parsed if isinstance(x, dict)]
            except Exception:
                pass
        elif rule is not None and rule.action == "error":
            self.bus.emit("wifi", "in", "scan", "error", [], rule_hit=rule.name or rule.id)
            return []
        with self._lock:
            snap = [dict(a) for a in self.aps]
        self.bus.emit("wifi", "in", "scan", "simulated", snap)
        return snap

    def discover_nsd(self, service_type: str = "_http._tcp.") -> List[Dict[str, Any]]:
        mode = self.bus.get_mode("wifi")
        if mode == "replay":
            rep = self.bus.replayer.next_for("wifi", "nsd_discover", service_type)
            if isinstance(rep, list):
                return [dict(x) for x in rep if isinstance(x, dict)]
        rule = self.bus.rules.evaluate("wifi", "nsd_discover", service_type, b"")
        if rule is not None and rule.action in ("override", "inject"):
            try:
                parsed = json.loads(rule.response_payload)
                if isinstance(parsed, list):
                    self.bus.emit("wifi", "in", "nsd_discover", service_type, parsed, rule_hit=rule.name or rule.id)
                    return [dict(x) for x in parsed if isinstance(x, dict)]
            except Exception:
                pass
        with self._lock:
            svcs = [dict(s) for s in self.nsd_services if not service_type or s.get("type", "").startswith(service_type.rstrip("."))]
            if not svcs:
                svcs = [dict(s) for s in self.nsd_services]
        self.bus.emit("wifi", "in", "nsd_discover", service_type, svcs)
        return svcs


def install_wifi_stubs(stubs: Any, bus: Any = None) -> Optional[WifiProvider]:
    """Verdrahtet WifiManager/WifiInfo/ScanResult/NsdManager auf ``WifiProvider``."""
    if stubs is None:
        return None
    from core.hw.bus import attach_hw_bus

    b = attach_hw_bus(stubs, bus)
    prov0: WifiProvider = b.wifi

    def _prov() -> WifiProvider:
        hb = getattr(stubs, "_hw_bus", None)
        return getattr(hb, "wifi", None) or prov0

    def _is_offline() -> bool:
        try:
            return not _prov().enabled or bool(stubs.is_offline())
        except Exception:
            return not _prov().enabled

    WM = "Landroid/net/wifi/WifiManager;"
    WI = "Landroid/net/wifi/WifiInfo;"
    SR = "Landroid/net/wifi/ScanResult;"

    def _mk_wifi_info(_a=None):
        conn = _prov().connection
        return JObject(WI, {
            "_ssid": conn.get("ssid", "HomeWiFi"),
            "_bssid": conn.get("bssid", "02:11:22:33:44:55"),
            "_ip": _ip_str_to_int_le(conn.get("ip", "192.168.1.42")),
            "_rssi": int(conn.get("rssi", -44)),
            "_speed": int(conn.get("link_speed", 433)),
            "_freq": int(conn.get("frequency", 5180)),
            "_net_id": int(conn.get("network_id", 1)),
        })

    def _mk_scan_result(ap: Dict[str, Any]) -> JObject:
        ssid = str(ap.get("ssid", "HomeWiFi"))
        return JObject(SR, {
            "SSID": JString(ssid),
            "BSSID": JString(str(ap.get("bssid", "02:11:22:33:44:55"))),
            "capabilities": JString(str(ap.get("capabilities", "[WPA2-PSK-CCMP][ESS]"))),
            "level": int(ap.get("level", -50)),
            "frequency": int(ap.get("frequency", 2437)),
            "timestamp": 1700000000000,
        })

    for cls in (WM, "Landroid/os/SystemService;"):
        stubs.register(cls, "isWifiEnabled", "()Z", lambda a: 0 if _is_offline() else 1)
        stubs.register(cls, "setWifiEnabled", "(Z)Z",
                       lambda a: (setattr(_prov(), "enabled", bool(a[1] if len(a) > 1 else True)), 1)[1])
        stubs.register(cls, "getWifiState", "()I", lambda a: 1 if _is_offline() else 3)
        stubs.register(cls, "getConnectionInfo", f"(){WI}", _mk_wifi_info)
        stubs.register(cls, "startScan", "()Z", lambda a: (_prov().scan_wifi(), 1)[1])
        stubs.register(cls, "getScanResults", "()Ljava/util/List;",
                       lambda a: JObject("Ljava/util/ArrayList;", {"__items": [_mk_scan_result(ap) for ap in _prov().scan_wifi()]}))
        stubs.register(cls, "getDhcpInfo", "()Landroid/net/DhcpInfo;",
                       lambda a: JObject("Landroid/net/DhcpInfo;", {
                           "ipAddress": _ip_str_to_int_le(_prov().connection.get("ip", "192.168.1.42")),
                           "gateway": _ip_str_to_int_le("192.168.1.1"),
                           "netmask": _ip_str_to_int_le("255.255.255.0"),
                           "dns1": _ip_str_to_int_le("8.8.8.8"),
                       }))

    stubs.register(WI, "getSSID", "()Ljava/lang/String;",
                   lambda a: JString(f'"{a[0].fields.get("_ssid", _prov().connection.get("ssid", "HomeWiFi"))}"') if a and isinstance(a[0], JObject) else JString('"HomeWiFi"'))
    stubs.register(WI, "getBSSID", "()Ljava/lang/String;",
                   lambda a: JString(str(a[0].fields.get("_bssid", _prov().connection.get("bssid", "02:11:22:33:44:55")))) if a and isinstance(a[0], JObject) else JString("02:11:22:33:44:55"))
    stubs.register(WI, "getIpAddress", "()I",
                   lambda a: 0 if _is_offline() else int(a[0].fields.get("_ip", _ip_str_to_int_le(_prov().connection.get("ip", "192.168.1.42")))) if a and isinstance(a[0], JObject) else _ip_str_to_int_le("192.168.1.42"))
    stubs.register(WI, "getRssi", "()I",
                   lambda a: int(a[0].fields.get("_rssi", _prov().connection.get("rssi", -44))) if a and isinstance(a[0], JObject) else -44)
    stubs.register(WI, "getLinkSpeed", "()I",
                   lambda a: int(a[0].fields.get("_speed", _prov().connection.get("link_speed", 433))) if a and isinstance(a[0], JObject) else 433)
    stubs.register(WI, "getFrequency", "()I",
                   lambda a: int(a[0].fields.get("_freq", _prov().connection.get("frequency", 5180))) if a and isinstance(a[0], JObject) else 5180)
    stubs.register(WI, "getNetworkId", "()I",
                   lambda a: int(a[0].fields.get("_net_id", 1)) if a and isinstance(a[0], JObject) else 1)

    stubs.register(SR, "getWifiSsid", "()Landroid/net/wifi/WifiSsid;",
                   lambda a: JObject("Landroid/net/wifi/WifiSsid;", {"text": _txt(a[0].fields.get("SSID", ""))}) if a and isinstance(a[0], JObject) else None)
    return _prov()
