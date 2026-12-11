# -*- coding: utf-8 -*-
"""core.hw.location_sensors_provider — GPS-Routen, Multi-Sensor-Dispatch & NFC NDEF.

Steuert:
  - GPS / Location (Städte-Presets, Routen-Wiedergabe, Rule-Overrides, JSONL-Replay)
  - Multi-Sensoren (Accelerometer, Gyroscope, Magnetometer, Light, Proximity, StepCounter, HeartRate)
    inkl. Live-Dispatch an registrierte ``SensorEventListener.onSensorChanged``
  - NFC (``NfcAdapter``, ``NdefMessage``, ``NdefRecord``, ``Tag``) inkl. Tag-Injektion
"""
from __future__ import annotations

import json
import threading
from typing import Any, Dict, List, Optional, Tuple

from core.java.objects import JArray, JObject, JString

CITY_PRESETS: Dict[str, Tuple[float, float, float]] = {
    "München": (48.137154, 11.576124, 519.0),
    "Berlin": (52.520008, 13.404954, 34.0),
    "Frankfurt": (50.110924, 8.682127, 112.0),
    "San Francisco": (37.774929, -122.419416, 16.0),
    "Tokyo": (35.676192, 139.650311, 40.0),
}

SENSOR_TYPES: Dict[int, Tuple[str, str, float, float, float, int, List[float]]] = {
    1: ("accelerometer", "Goldfish 3-axis Accelerometer", 19.6133, 0.01, 0.25, 10000, [0.0, 9.81, 0.0]),
    2: ("magnetometer", "Goldfish 3-axis Magnetic field sensor", 4912.0, 0.1, 0.5, 10000, [22.0, 5.0, -41.0]),
    4: ("gyroscope", "Goldfish 3-axis Gyroscope", 34.9066, 0.01, 0.5, 10000, [0.0, 0.0, 0.0]),
    5: ("light", "Goldfish Light sensor", 40000.0, 1.0, 0.2, 200000, [350.0]),
    8: ("proximity", "Goldfish Proximity sensor", 5.0, 1.0, 0.2, 200000, [5.0]),
    19: ("step_counter", "Goldfish Step Counter", 100000.0, 1.0, 0.1, 0, [1234.0]),
    21: ("heart_rate", "Goldfish Heart Rate Monitor", 240.0, 1.0, 0.5, 200000, [72.0]),
}

SENSOR_NAME_TO_TYPE: Dict[str, int] = {spec[0]: stype for stype, spec in SENSOR_TYPES.items()}


def _txt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, JString):
        return v.text or ""
    if isinstance(v, JObject) and "text" in v.fields:
        return str(v.fields["text"] or "")
    return str(v)


def _bytes_from(v: Any) -> bytes:
    if v is None:
        return b""
    data = getattr(v, "data", None)
    if data is not None:
        return bytes(int(x) & 0xFF for x in data)
    if isinstance(v, (bytes, bytearray)):
        return bytes(v)
    return str(v).encode("utf-8", errors="replace")


def _build_ndef_text_record_payload(text: str, lang: str = "en") -> bytes:
    lb = lang.encode("ascii", errors="ignore")[:63]
    tb = (text or "").encode("utf-8", errors="replace")
    return bytes([len(lb)]) + lb + tb


class LocationSensorsProvider:
    """Zentrales Subsystem für GPS, Multi-Sensoren und NFC."""

    def __init__(self, bus: Any) -> None:
        self.bus = bus
        self._lock = threading.RLock()
        self.gps: Dict[str, float] = {
            "lat": 48.137154,
            "lon": 11.576124,
            "alt": 519.0,
            "acc": 5.0,
            "speed": 0.0,
            "bearing": 0.0,
        }
        self.route: List[Dict[str, float]] = []
        self.route_index: int = 0
        self.sensors: Dict[str, List[float]] = {
            spec[0]: list(spec[6]) for spec in SENSOR_TYPES.values()
        }
        # [(stubs, listener_obj, sensor_type)]
        self._sensor_listeners: List[Tuple[Any, JObject, int]] = []
        self._attached_stubs: List[Any] = []
        self.last_nfc_tag: Dict[str, Any] = {
            "uid_hex": "04aabbccdd",
            "ndef_text": "glassbox://demo",
            "ndef_uri": "",
        }

    def attach_stubs(self, stubs: Any) -> None:
        with self._lock:
            if stubs is not None and stubs not in self._attached_stubs:
                self._attached_stubs.append(stubs)

    def set_preset(self, city: str) -> Dict[str, float]:
        lat, lon, alt = CITY_PRESETS.get(city, CITY_PRESETS["München"])
        return self.push_location(lat, lon, alt)

    def set_route(self, waypoints: List[Dict[str, Any]]) -> int:
        with self._lock:
            cleaned = []
            for wp in waypoints or []:
                if isinstance(wp, dict) and "lat" in wp and "lon" in wp:
                    cleaned.append({
                        "lat": float(wp["lat"]),
                        "lon": float(wp["lon"]),
                        "alt": float(wp.get("alt", 50.0)),
                    })
                elif isinstance(wp, (list, tuple)) and len(wp) >= 2:
                    cleaned.append({
                        "lat": float(wp[0]),
                        "lon": float(wp[1]),
                        "alt": float(wp[2]) if len(wp) > 2 else 50.0,
                    })
            self.route = cleaned
            self.route_index = 0
            return len(self.route)

    def step_route(self) -> Optional[Dict[str, float]]:
        with self._lock:
            if not self.route:
                return None
            wp = self.route[self.route_index % len(self.route)]
            self.route_index = (self.route_index + 1) % len(self.route)
        return self.push_location(wp["lat"], wp["lon"], wp.get("alt", 50.0))

    def get_current_location(self) -> Dict[str, float]:
        mode = self.bus.get_mode("location_sensors")
        if mode == "replay":
            rep = self.bus.replayer.next_for("location_sensors", "gps_read")
            if isinstance(rep, dict) and "lat" in rep and "lon" in rep:
                self.gps.update({k: float(v) for k, v in rep.items() if k in ("lat", "lon", "alt", "acc", "speed", "bearing")})
        rule = self.bus.rules.evaluate("location_sensors", "gps_read", "", b"")
        if rule is not None and rule.action == "override":
            try:
                ov = json.loads(rule.response_payload)
                if isinstance(ov, dict):
                    self.gps.update({k: float(v) for k, v in ov.items() if k in ("lat", "lon", "alt", "acc", "speed", "bearing")})
                    self.bus.emit("location_sensors", "in", "gps_read", "rule", dict(self.gps), rule_hit=rule.name or rule.id)
            except Exception:
                pass
        with self._lock:
            return dict(self.gps)

    def push_location(self, lat: float, lon: float, alt: float = 34.0, acc: float = 5.0) -> Dict[str, float]:
        with self._lock:
            self.gps.update({"lat": float(lat), "lon": float(lon), "alt": float(alt), "acc": float(acc)})
            stubs_list = list(self._attached_stubs)
        from core.java.hardware_media_g9 import push_location_update

        notified = 0
        for st in stubs_list:
            try:
                notified += push_location_update(st, float(lat), float(lon), float(alt))
            except Exception:
                pass
        self.bus.emit("location_sensors", "in", "gps_update", f"{lat:.5f},{lon:.5f}", {**self.gps, "notified": notified})
        return dict(self.gps)

    def register_sensor_listener(self, stubs: Any, listener: Any, sensor_obj: Any) -> int:
        if not isinstance(listener, JObject):
            return 0
        stype = int(sensor_obj.fields.get("_type", 1)) if isinstance(sensor_obj, JObject) else 1
        with self._lock:
            self.attach_stubs(stubs)
            entry = (stubs, listener, stype)
            if not any(s is stubs and l is listener and t == stype for s, l, t in self._sensor_listeners):
                self._sensor_listeners.append(entry)
        self.bus.emit("location_sensors", "out", "sensor_register", str(stype), listener.cls)
        return 1

    def unregister_sensor_listener(self, listener: Any, sensor_obj: Any = None) -> None:
        if not isinstance(listener, JObject):
            return
        stype = int(sensor_obj.fields.get("_type", -1)) if isinstance(sensor_obj, JObject) else -1
        with self._lock:
            self._sensor_listeners = [
                (s, l, t) for (s, l, t) in self._sensor_listeners
                if not (l is listener and (stype == -1 or t == stype))
            ]

    def push_sensor_event(self, sensor_key_or_type: Any, values: List[float]) -> int:
        if isinstance(sensor_key_or_type, int):
            stype = int(sensor_key_or_type)
            key = SENSOR_TYPES.get(stype, ("custom",))[0]
        else:
            key = str(sensor_key_or_type).strip().lower()
            stype = SENSOR_NAME_TO_TYPE.get(key, 1)
        vals = [float(v) for v in (values or [])]
        rule = self.bus.rules.evaluate("location_sensors", "sensor_push", key, b"")
        rule_hit = ""
        if rule is not None and rule.action == "override":
            try:
                ov = json.loads(rule.response_payload)
                if isinstance(ov, list):
                    vals = [float(x) for x in ov]
                    rule_hit = rule.name or rule.id
            except Exception:
                pass
        with self._lock:
            self.sensors[key] = vals
            listeners = [(s, l, t) for (s, l, t) in self._sensor_listeners if t == stype]
        dispatched = 0
        spec = SENSOR_TYPES.get(stype, (key, f"Sensor-{stype}", 100.0, 0.01, 0.2, 10000, vals))
        sensor_jobj = JObject("Landroid/hardware/Sensor;", {
            "_type": stype,
            "_name": spec[1],
            "_vendor": "AOSP",
            "_version": 1,
            "_range": spec[2],
            "_res": spec[3],
            "_power": spec[4],
            "_min_delay": spec[5],
        })
        for st, lst, _t in listeners:
            vm = getattr(st, "vm", None)
            ev = JObject("Landroid/hardware/SensorEvent;", {
                "sensor": sensor_jobj,
                "values": JArray("[F", list(vals)),
                "accuracy": 3,
                "timestamp": int(getattr(st, "_clock_ms", 1700000000000)) * 1_000_000,
            })
            if vm is not None and hasattr(vm, "invoke_virtual"):
                try:
                    vm.invoke_virtual(lst, "onSensorChanged", "(Landroid/hardware/SensorEvent;)V", (lst, ev))
                    dispatched += 1
                except Exception:
                    pass
        self.bus.emit("location_sensors", "in", "sensor_event", key, {"type": stype, "values": vals, "dispatched": dispatched}, rule_hit=rule_hit)
        return dispatched

    def inject_nfc_tag(self, uid_hex: str = "04aabbccdd", ndef_text: str = "", ndef_uri: Optional[str] = None) -> int:
        uid_clean = (uid_hex or "04aabbccdd").replace(":", "").replace(" ", "")
        try:
            uid_bytes = bytes.fromhex(uid_clean)
        except Exception:
            uid_bytes = b"\x04\xaa\xbb\xcc\xdd"
        records: List[JObject] = []
        if ndef_text:
            rec = JObject("Landroid/nfc/NdefRecord;", {
                "_tnf": 1,
                "_type": b"T",
                "_id": b"",
                "_payload": _build_ndef_text_record_payload(ndef_text),
            })
            records.append(rec)
        if ndef_uri:
            rec_u = JObject("Landroid/nfc/NdefRecord;", {
                "_tnf": 1,
                "_type": b"U",
                "_id": b"",
                "_payload": b"\x00" + ndef_uri.encode("utf-8", errors="replace"),
            })
            records.append(rec_u)
        if not records:
            records.append(JObject("Landroid/nfc/NdefRecord;", {
                "_tnf": 1,
                "_type": b"T",
                "_id": b"",
                "_payload": _build_ndef_text_record_payload("glassbox-tag"),
            }))
        ndef_msg = JObject("Landroid/nfc/NdefMessage;", {"_records": records})
        tag_obj = JObject("Landroid/nfc/Tag;", {
            "_id": uid_bytes,
            "_techs": ["android.nfc.tech.Ndef", "android.nfc.tech.NfcA"],
        })
        self.last_nfc_tag = {"uid_hex": uid_clean, "ndef_text": ndef_text, "ndef_uri": ndef_uri or ""}
        with self._lock:
            stubs_list = list(self._attached_stubs)
        delivered = 0
        for st in stubs_list:
            st._last_nfc_tag = tag_obj
            st._last_ndef_message = ndef_msg
            intent = JObject("Landroid/content/Intent;", {
                "action": "android.nfc.action.NDEF_DISCOVERED",
                "extras": {
                    "android.nfc.extra.TAG": tag_obj,
                    "android.nfc.extra.ID": JArray("[B", list(uid_bytes)),
                    "android.nfc.extra.NDEF_MESSAGES": JArray("[Landroid/nfc/NdefMessage;", [ndef_msg]),
                },
            })
            if hasattr(st, "trigger_broadcast"):
                try:
                    delivered += int(st.trigger_broadcast(intent) or 0)
                except Exception:
                    pass
            vm = getattr(st, "vm", None)
            act = (
                getattr(st, "_current_activity", None)
                or getattr(st, "_current_activity_obj", None)
                or getattr(st, "current_activity", None)
            )
            if isinstance(act, JObject) and vm is not None and hasattr(vm, "invoke_virtual"):
                try:
                    vm.invoke_virtual(act, "onNewIntent", "(Landroid/content/Intent;)V", (act, intent))
                    delivered += 1
                except Exception:
                    pass
        self.bus.emit("location_sensors", "in", "nfc_tag", uid_clean, {"text": ndef_text, "uri": ndef_uri or "", "delivered": delivered})
        return delivered


def install_location_sensors_stubs(stubs: Any, bus: Any = None) -> Optional[LocationSensorsProvider]:
    """Verdrahtet SensorManager (+7 Sensortypen) und NfcAdapter/NdefMessage/Tag auf ``LocationSensorsProvider``."""
    if stubs is None:
        return None
    from core.hw.bus import attach_hw_bus

    b = attach_hw_bus(stubs, bus)
    prov0: LocationSensorsProvider = b.location_sensors
    prov0.attach_stubs(stubs)

    def _prov() -> LocationSensorsProvider:
        hb = getattr(stubs, "_hw_bus", None)
        p = getattr(hb, "location_sensors", None) or prov0
        p.attach_stubs(stubs)
        return p

    SM = "Landroid/hardware/SensorManager;"
    SNS = "Landroid/hardware/Sensor;"
    SEL = "Landroid/hardware/SensorEventListener;"

    def _mk_sensor(stype: int) -> Optional[JObject]:
        info = SENSOR_TYPES.get(int(stype))
        if info is None:
            return None
        _key, nm, mrange, res, pwr, mdel, _def = info
        return JObject(SNS, {
            "_type": int(stype), "_name": nm, "_vendor": "AOSP",
            "_version": 1, "_range": mrange, "_res": res, "_power": pwr, "_min_delay": mdel,
        })

    stubs.register(SM, "getDefaultSensor", f"(I){SNS}", lambda a: _mk_sensor(int(a[1])) if len(a) > 1 else None)
    stubs.register(SM, "getDefaultSensor", f"(IZ){SNS}", lambda a: _mk_sensor(int(a[1])) if len(a) > 1 else None)
    stubs.register(SM, "getSensorList", "(I)Ljava/util/List;", lambda a: (lambda tp: JObject("Ljava/util/ArrayList;", {
        "__items": ([s for t, s in ((k, _mk_sensor(k)) for k in sorted(SENSOR_TYPES)) if tp == -1 or tp == t])
    }))(int(a[1]) if len(a) > 1 else -1))

    for _rsig in (
        f"({SEL}{SNS}I)Z",
        f"({SEL}{SNS}ILandroid/os/Handler;)Z",
        f"({SEL}{SNS}II)Z",
        f"({SEL}{SNS}IILandroid/os/Handler;)Z",
    ):
        stubs.register(SM, "registerListener", _rsig,
                       lambda a: _prov().register_sensor_listener(stubs, a[1] if len(a) > 1 else None, a[2] if len(a) > 2 else None))
    stubs.register(SM, "unregisterListener", f"({SEL})V",
                   lambda a: _prov().unregister_sensor_listener(a[1] if len(a) > 1 else None))
    stubs.register(SM, "unregisterListener", f"({SEL}{SNS})V",
                   lambda a: _prov().unregister_sensor_listener(a[1] if len(a) > 1 else None, a[2] if len(a) > 2 else None))

    # NFC Stubs
    NA = "Landroid/nfc/NfcAdapter;"
    TAG = "Landroid/nfc/Tag;"
    NDM = "Landroid/nfc/NdefMessage;"
    NDR = "Landroid/nfc/NdefRecord;"
    NDEF = "Landroid/nfc/tech/Ndef;"

    stubs.register(NA, "getDefaultAdapter", f"(Landroid/content/Context;){NA}", lambda a: JObject(NA, {}))
    stubs.register(NA, "isEnabled", "()Z", lambda a: 1)
    for _fd_sig in (
        "(Landroid/app/Activity;Landroid/app/PendingIntent;[Landroid/content/IntentFilter;[[Ljava/lang/String;)V",
        "(Landroid/app/Activity;Landroid/app/PendingIntent;[Ljava/lang/IntentFilter;[Ljava/lang/String;)V",
    ):
        stubs.register(NA, "enableForegroundDispatch", _fd_sig, lambda a: None)
    stubs.register(NA, "disableForegroundDispatch", "(Landroid/app/Activity;)V", lambda a: None)
    stubs.register(NA, "enableReaderMode", "(Landroid/app/Activity;Landroid/nfc/NfcAdapter$ReaderCallback;ILandroid/os/Bundle;)V", lambda a: None)
    stubs.register(NA, "disableReaderMode", "(Landroid/app/Activity;)V", lambda a: None)

    stubs.register(TAG, "getId", "()[B",
                   lambda a: JArray("[B", list(a[0].fields.get("_id", b"\x04\xaa\xbb\xcc"))) if a and isinstance(a[0], JObject) else JArray("[B", []))
    stubs.register(TAG, "getTechList", "()[Ljava/lang/String;",
                   lambda a: JArray("[Ljava/lang/String;", [JString(t) for t in (a[0].fields.get("_techs") or ["android.nfc.tech.Ndef"])]) if a and isinstance(a[0], JObject) else JArray("[Ljava/lang/String;", []))

    stubs.register(NDM, "<init>", f"([{NDR})V",
                   lambda a: a[0].fields.__setitem__("_records", list(a[1].data) if len(a) > 1 and hasattr(a[1], "data") else []) if a and isinstance(a[0], JObject) else None)
    stubs.register(NDM, "<init>", "([B)V",
                   lambda a: a[0].fields.__setitem__("_records", [JObject(NDR, {"_tnf": 1, "_type": b"T", "_id": b"", "_payload": _bytes_from(a[1])})]) if a and isinstance(a[0], JObject) and len(a) > 1 else None)
    stubs.register(NDM, "getRecords", f"()[{NDR}",
                   lambda a: JArray(f"[{NDR}", list(a[0].fields.get("_records") or [])) if a and isinstance(a[0], JObject) else JArray(f"[{NDR}", []))

    stubs.register(NDR, "createTextRecord", f"(Ljava/lang/String;Ljava/lang/String;){NDR}",
                   lambda a: JObject(NDR, {"_tnf": 1, "_type": b"T", "_id": b"", "_payload": _build_ndef_text_record_payload(_txt(a[1] if len(a) > 1 else ""), _txt(a[0] if a else "en") or "en")}))
    stubs.register(NDR, "createUri", f"(Ljava/lang/String;){NDR}",
                   lambda a: JObject(NDR, {"_tnf": 1, "_type": b"U", "_id": b"", "_payload": b"\x00" + _txt(a[0] if a else "").encode("utf-8")}))
    stubs.register(NDR, "getTnf", "()S", lambda a: int(a[0].fields.get("_tnf", 1)) if a and isinstance(a[0], JObject) else 1)
    stubs.register(NDR, "getType", "()[B", lambda a: JArray("[B", list(a[0].fields.get("_type", b"T"))) if a and isinstance(a[0], JObject) else JArray("[B", b"T"))
    stubs.register(NDR, "getPayload", "()[B", lambda a: JArray("[B", list(a[0].fields.get("_payload", b""))) if a and isinstance(a[0], JObject) else JArray("[B", []))

    stubs.register(NDEF, "get", f"({TAG}){NDEF}",
                   lambda a: JObject(NDEF, {"_tag": a[0] if a else None, "_msg": getattr(stubs, "_last_ndef_message", None)}))
    stubs.register(NDEF, "connect", "()V", lambda a: None)
    stubs.register(NDEF, "close", "()V", lambda a: None)
    stubs.register(NDEF, "getCachedNdefMessage", f"(){NDM}",
                   lambda a: (a[0].fields.get("_msg") if a and isinstance(a[0], JObject) else None) or getattr(stubs, "_last_ndef_message", None))
    stubs.register(NDEF, "getNdefMessage", f"(){NDM}",
                   lambda a: (a[0].fields.get("_msg") if a and isinstance(a[0], JObject) else None) or getattr(stubs, "_last_ndef_message", None))
    return _prov()
