# -*- coding: utf-8 -*-
"""core.hw.ble_provider — Modulares Bluetooth/BLE-Subsystem (Virtual GATT, Debugger-Trace, Rules, Replay & Host `bleak`)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from core.java.objects import JObject


def _norm_uuid(u: str) -> str:
    return str(u or "").strip().lower()


@dataclass
class BleCharSpec:
    uuid: str
    properties: str = "READ|WRITE|NOTIFY"
    value: bytes = b"\x00"


@dataclass
class BleServiceSpec:
    uuid: str
    characteristics: Dict[str, BleCharSpec] = field(default_factory=dict)


@dataclass
class BleVirtualDevice:
    name: str
    address: str
    rssi: int = -54
    manufacturer_id: int = 0xFFFF
    manufacturer_data: bytes = b""
    services: Dict[str, BleServiceSpec] = field(default_factory=dict)

    def to_legacy_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "address": self.address,
            "rssi": self.rssi,
            "services": {
                su: {cu: ch.value for cu, ch in svc.characteristics.items()}
                for su, svc in self.services.items()
            },
        }


@dataclass
class BlePacket:
    ts_ms: int
    direction: str   # tx | rx | notify | info
    address: str
    op: str          # scan | connect | discover | read | write | notify | host_scan
    uuid: str
    data: bytes
    rule_hit: str = ""
    status: int = 0


def _preset_device(kind: str, address: str = "") -> BleVirtualDevice:
    k = (kind or "").lower()
    if k == "heart_rate":
        return BleVirtualDevice(
            name="Sim-HR-Strap",
            address=address or "AA:BB:CC:11:22:02",
            rssi=-48,
            services={
                "0000180d-0000-1000-8000-00805f9b34fb": BleServiceSpec(
                    "0000180d-0000-1000-8000-00805f9b34fb",
                    {"00002a37-0000-1000-8000-00805f9b34fb": BleCharSpec("00002a37-0000-1000-8000-00805f9b34fb", "NOTIFY|READ", b"\x00\x48")},
                )
            },
        )
    if k == "uart_nus":
        return BleVirtualDevice(
            name="Sim-BLE-UART",
            address=address or "AA:BB:CC:11:22:03",
            rssi=-52,
            services={
                "6e400001-b5a3-f393-e0a9-e50e24dcca9e": BleServiceSpec(
                    "6e400001-b5a3-f393-e0a9-e50e24dcca9e",
                    {
                        "6e400002-b5a3-f393-e0a9-e50e24dcca9e": BleCharSpec("6e400002-b5a3-f393-e0a9-e50e24dcca9e", "WRITE|WRITE_NO_RESPONSE", b""),
                        "6e400003-b5a3-f393-e0a9-e50e24dcca9e": BleCharSpec("6e400003-b5a3-f393-e0a9-e50e24dcca9e", "NOTIFY|READ", b"READY\n"),
                    },
                )
            },
        )
    return BleVirtualDevice(
        name="Glass-Tracker-01",
        address=address or "AA:BB:CC:DD:EE:01",
        rssi=-54,
        services={
            "0000180f-0000-1000-8000-00805f9b34fb": BleServiceSpec(
                "0000180f-0000-1000-8000-00805f9b34fb",
                {"00002a19-0000-1000-8000-00805f9b34fb": BleCharSpec("00002a19-0000-1000-8000-00805f9b34fb", "READ|NOTIFY", b"\x58")},
            )
        },
    )


class HostBleAdapter:
    """Optionale Anbindung echter Host-BLE-Hardware ueber `bleak` im Hintergrund-Asyncio-Thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._clients: Dict[str, Any] = {}
        self.last_error: str = ""

    @staticmethod
    def is_available() -> bool:
        try:
            import bleak  # noqa: F401
            return True
        except Exception:
            return False

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._thread is not None and self._thread.is_alive():
                return self._loop
            loop = asyncio.new_event_loop()
            ev = threading.Event()
            def _run():
                asyncio.set_event_loop(loop)
                ev.set()
                loop.run_forever()
            t = threading.Thread(target=_run, name="HostBleLoop", daemon=True)
            t.start()
            ev.wait(timeout=2.0)
            self._loop = loop
            self._thread = t
            return loop

    def _run_coro(self, coro, timeout: float = 8.0):
        loop = self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        return fut.result(timeout=timeout)

    def scan(self, timeout: float = 4.0) -> List[Dict[str, Any]]:
        if not self.is_available():
            self.last_error = "bleak nicht installiert"
            return []
        try:
            from bleak import BleakScanner
            async def _do():
                res = await BleakScanner.discover(timeout=float(timeout), return_adv=True)
                out = []
                for _k, (dev, adv) in res.items():
                    out.append({
                        "name": dev.name or getattr(adv, "local_name", None) or dev.address,
                        "address": dev.address,
                        "rssi": int(getattr(adv, "rssi", -60) or -60),
                    })
                return out
            self.last_error = ""
            return self._run_coro(_do(), timeout=float(timeout) + 4.0)
        except Exception as exc:
            self.last_error = str(exc)
            return []

    def connect(self, address: str, timeout: float = 8.0) -> Dict[str, Any]:
        if not self.is_available():
            return {"ok": False, "error": "bleak nicht installiert", "services": {}}
        try:
            from bleak import BleakClient
            async def _do():
                cli = BleakClient(address)
                await cli.connect(timeout=float(timeout))
                svcs = {}
                for s in cli.services:
                    ch_d = {}
                    for ch in s.characteristics:
                        ch_d[str(ch.uuid)] = {"properties": "|".join(ch.properties)}
                    svcs[str(s.uuid)] = ch_d
                self._clients[address.upper()] = cli
                return {"ok": True, "services": svcs}
            self.last_error = ""
            return self._run_coro(_do(), timeout=timeout + 4.0)
        except Exception as exc:
            self.last_error = str(exc)
            return {"ok": False, "error": self.last_error, "services": {}}

    def read_char(self, address: str, uuid: str) -> Optional[bytes]:
        cli = self._clients.get(address.upper())
        if cli is None:
            return None
        try:
            return bytes(self._run_coro(cli.read_gatt_char(uuid), timeout=6.0))
        except Exception as exc:
            self.last_error = str(exc)
            return None

    def write_char(self, address: str, uuid: str, data: bytes, response: bool = True) -> bool:
        cli = self._clients.get(address.upper())
        if cli is None:
            return False
        try:
            self._run_coro(cli.write_gatt_char(uuid, data, response=response), timeout=6.0)
            return True
        except Exception as exc:
            self.last_error = str(exc)
            return False


class BleProvider:
    """Backend fuer Bluetooth Studio & Android-BLE-Stubs."""

    def __init__(self, bus: Any):
        self.bus = bus
        self._lock = threading.RLock()
        self._t0 = time.monotonic()
        self.devices: Dict[str, BleVirtualDevice] = {}
        d0 = _preset_device("default")
        self.devices[d0.address.upper()] = d0

        self.packets: List[BlePacket] = []
        self._trace_subs: List[Callable[[BlePacket], None]] = []
        self._sessions: List[Dict[str, Any]] = []  # {addr, gatt, stubs}
        self.host_adapter = HostBleAdapter()
        self.last_host_scan: List[Dict[str, Any]] = []

        # Debugger-Optionen
        self.intercept_reads: bool = False
        self.intercept_writes: bool = False
        self.breakpoint_cb: Optional[Callable[[BlePacket], Optional[bytes]]] = None

    def add_device(self, dev: BleVirtualDevice) -> BleVirtualDevice:
        with self._lock:
            self.devices[dev.address.upper()] = dev
        self._sync_legacy_hw()
        self._record_pkt("info", dev.address, "add_device", "", dev.name.encode("utf-8"))
        return dev

    def add_preset(self, kind: str, address: str = "") -> BleVirtualDevice:
        dev = _preset_device(kind, address=address)
        return self.add_device(dev)

    def remove_device(self, address: str) -> bool:
        with self._lock:
            existed = self.devices.pop(address.upper(), None) is not None
        if existed:
            self._sync_legacy_hw()
        return existed

    def list_devices(self) -> List[BleVirtualDevice]:
        with self._lock:
            return list(self.devices.values())

    def get_device(self, address: str) -> Optional[BleVirtualDevice]:
        with self._lock:
            return self.devices.get((address or "").upper())

    def set_char_value(self, address: str, svc_uuid: str, char_uuid: str, val: bytes) -> bool:
        dev = self.get_device(address)
        if dev is None:
            return False
        su, cu = _norm_uuid(svc_uuid), _norm_uuid(char_uuid)
        svc = dev.services.get(su)
        if svc is None:
            svc = BleServiceSpec(su, {})
            dev.services[su] = svc
        ch = svc.characteristics.get(cu)
        if ch is None:
            ch = BleCharSpec(cu, "READ|WRITE|NOTIFY", bytes(val))
            svc.characteristics[cu] = ch
        else:
            ch.value = bytes(val)
        self._sync_legacy_hw()
        return True

    def _sync_legacy_hw(self) -> None:
        stubs = self.bus.active_stubs()
        if stubs is None:
            return
        hp = getattr(stubs, "_hw_profile", None)
        if isinstance(hp, dict):
            hp["ble_devices"] = [d.to_legacy_dict() for d in self.list_devices()]

    def subscribe_trace(self, fn: Callable[[BlePacket], None]) -> None:
        with self._lock:
            if fn not in self._trace_subs:
                self._trace_subs.append(fn)

    def _record_pkt(self, direction: str, addr: str, op: str, uuid: str, data: bytes, rule_hit: str = "", status: int = 0) -> BlePacket:
        pkt = BlePacket(
            ts_ms=int((time.monotonic() - self._t0) * 1000),
            direction=direction,
            address=addr,
            op=op,
            uuid=uuid,
            data=bytes(data),
            rule_hit=rule_hit,
            status=status,
        )
        with self._lock:
            self.packets.append(pkt)
            if len(self.packets) > 2000:
                del self.packets[:-2000]
            subs = list(self._trace_subs)
        self.bus.emit("ble", "hw->app" if direction in ("rx", "notify") else ("app->hw" if direction == "tx" else "info"), op, f"{addr}/{uuid}" if uuid else addr, bytes(data), rule_hit=rule_hit)
        for fn in subs:
            try:
                fn(pkt)
            except Exception:
                pass
        return pkt

    def register_gatt_session(self, addr: str, gatt_obj: Any, stubs: Any) -> None:
        with self._lock:
            self._sessions.append({"addr": addr.upper(), "gatt": gatt_obj, "stubs": stubs})

    def scan_devices(self) -> List[Dict[str, Any]]:
        mode = self.bus.get_mode("ble")
        if mode == "replay":
            rep = self.bus.replayer.next_for("ble", "scan", "")
            if isinstance(rep, list):
                self._record_pkt("rx", "*", "scan", "", f"{len(rep)} replay devs".encode())
                return rep
        if mode == "host_hw":
            found = self.host_adapter.scan(timeout=3.0)
            self.last_host_scan = found
            if found:
                self._record_pkt("rx", "*", "host_scan", "", f"{len(found)} host devs".encode())
                return found
        devs = [d.to_legacy_dict() for d in self.list_devices()]
        self._record_pkt("rx", "*", "scan", "", f"{len(devs)} devs".encode())
        return devs

    def on_gatt_read(self, addr: str, svc_uuid: str, char_uuid: str, current_val: bytes) -> tuple[bytes, int]:
        mode = self.bus.get_mode("ble")
        target = char_uuid or addr
        val = bytes(current_val or b"")
        status = 0
        rule_name = ""

        dev = self.get_device(addr)
        if dev is not None:
            for s in dev.services.values():
                if _norm_uuid(char_uuid) in s.characteristics:
                    val = bytes(s.characteristics[_norm_uuid(char_uuid)].value)
                    break

        if mode == "host_hw":
            hv = self.host_adapter.read_char(addr, char_uuid)
            if hv is not None:
                val = hv
        elif mode == "replay":
            rep = self.bus.replayer.next_for("ble", "read", char_uuid)
            if isinstance(rep, (bytes, bytearray)):
                val = bytes(rep)

        rule = self.bus.rules.evaluate("ble", "read", target, val)
        if rule is not None:
            rule_name = rule.name
            if rule.action == "error":
                status = int(rule.error_code if rule.error_code != -1 else 133)
            elif rule.action in ("override", "modify") and rule.response_payload:
                val = rule.payload_bytes()

        pkt = self._record_pkt("rx", addr, "read", char_uuid, val, rule_hit=rule_name, status=status)
        if self.intercept_reads and callable(self.breakpoint_cb):
            ov = self.breakpoint_cb(pkt)
            if isinstance(ov, (bytes, bytearray)):
                val = bytes(ov)
        return val, status

    def on_gatt_write(self, addr: str, svc_uuid: str, char_uuid: str, new_val: bytes) -> int:
        mode = self.bus.get_mode("ble")
        val = bytes(new_val or b"")
        status = 0
        rule = self.bus.rules.evaluate("ble", "write", char_uuid or addr, val)
        rule_name = rule.name if rule else ""

        if rule is not None and rule.action == "modify" and rule.response_payload:
            val = rule.payload_bytes()
        elif rule is not None and rule.action == "error":
            status = int(rule.error_code if rule.error_code != -1 else 133)

        pkt = self._record_pkt("tx", addr, "write", char_uuid, val, rule_hit=rule_name, status=status)
        if self.intercept_writes and callable(self.breakpoint_cb):
            ov = self.breakpoint_cb(pkt)
            if isinstance(ov, (bytes, bytearray)):
                val = bytes(ov)

        if status == 0:
            self.set_char_value(addr, svc_uuid, char_uuid, val)
            if mode == "host_hw":
                self.host_adapter.write_char(addr, char_uuid, val)

        # Regelbasierte Auto-Notify-Antwort auf Write
        if rule is not None and rule.action in ("override", "inject") and rule.response_payload:
            ntgt = rule.notify_target or char_uuid
            self.send_notification(addr, ntgt, rule.payload_bytes(), rule_hit=rule_name)
        return status

    def send_notification(self, addr: str, char_uuid: str, data: bytes, *, rule_hit: str = "") -> int:
        """Sendet eine BLE-Notification/Indication aktiv an verbundene `BluetoothGattCallback`s."""
        payload = bytes(data or b"")
        self._record_pkt("notify", addr, "notify", char_uuid, payload, rule_hit=rule_hit)
        cu_low = _norm_uuid(char_uuid)
        sent = 0
        with self._lock:
            sessions = list(self._sessions)
        for sess in sessions:
            if addr and sess["addr"] and sess["addr"] != addr.upper():
                continue
            gatt = sess.get("gatt")
            stubs = sess.get("stubs")
            if not isinstance(gatt, JObject) or stubs is None:
                continue
            vm = getattr(stubs, "vm", None)
            cb = gatt.fields.get("_cb")
            svcs = gatt.fields.get("_svcs") or {}
            target_ch = None
            for svc in svcs.values():
                if not isinstance(svc, JObject):
                    continue
                for ku, ch in (svc.fields.get("_chars") or {}).items():
                    if _norm_uuid(ku) == cu_low:
                        target_ch = ch
                        break
                if target_ch is not None:
                    break
            if target_ch is None:
                target_ch = JObject("Landroid/bluetooth/BluetoothGattCharacteristic;", {"_uuid": char_uuid, "_val": payload})
            else:
                target_ch.fields["_val"] = payload
            if isinstance(cb, JObject) and vm is not None and hasattr(vm, "invoke_virtual"):
                for msig, margs in (
                    ("(Landroid/bluetooth/BluetoothGatt;Landroid/bluetooth/BluetoothGattCharacteristic;)V", (cb, gatt, target_ch)),
                    ("(Landroid/bluetooth/BluetoothGatt;Landroid/bluetooth/BluetoothGattCharacteristic;[B)V", None),
                ):
                    try:
                        if margs is None:
                            from core.java.objects import JArray
                            margs = (cb, gatt, target_ch, JArray("[B", list(payload)))
                        vm.invoke_virtual(cb, "onCharacteristicChanged", msig, margs)
                        sent += 1
                        break
                    except Exception:
                        continue
        return sent
