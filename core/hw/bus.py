# -*- coding: utf-8 -*-
"""core.hw.bus — Zentraler modularer Hardware-Bus (Modi, Events, Subsystem-Registry)."""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from core.hw.recorder import HardwareSessionRecorder, HardwareSessionReplayer
from core.hw.rules import HardwareRuleEngine

HW_MODES = ("simulated", "replay", "rules", "host_hw")


@dataclass
class HardwareEvent:
    ts_ms: int
    subsystem: str
    direction: str   # app->hw | hw->app | info
    op: str
    target: str
    payload_preview: str
    mode: str
    rule_hit: str = ""
    raw_bytes: bytes = b""


def _preview(payload: Any) -> tuple[str, bytes]:
    if isinstance(payload, (bytes, bytearray)):
        b = bytes(payload)
        hx = b[:48].hex(" ")
        txt = "".join(chr(c) if 32 <= c < 127 else "." for c in b[:32])
        return (f"[{len(b)}B] {hx} | {txt}", b)
    if isinstance(payload, dict):
        s = ", ".join(f"{k}={v}" for k, v in list(payload.items())[:5])
        return s[:120], b""
    return str(payload or "")[:120], b""


class HardwareBus:
    """Entkoppelter, thread-sicherer Hub fuer alle modularen HW-Provider."""

    def __init__(self):
        self._lock = threading.RLock()
        self._t0 = time.monotonic()
        self.modes: Dict[str, str] = {
            "ble": "simulated",
            "camera": "simulated",
            "wifi": "simulated",
            "gps": "simulated",
            "sensors": "simulated",
            "nfc": "simulated",
        }
        self.providers: Dict[str, Any] = {}
        self.rules = HardwareRuleEngine()
        self.recorder = HardwareSessionRecorder()
        self.replayer = HardwareSessionReplayer()
        self.events: List[HardwareEvent] = []
        self._listeners: List[Callable[[HardwareEvent], None]] = []
        self._stubs_ref: Any = None

    def get_mode(self, subsystem: str) -> str:
        with self._lock:
            return self.modes.get(subsystem, "simulated")

    def set_mode(self, subsystem: str, mode: str) -> None:
        m = mode if mode in HW_MODES else "simulated"
        with self._lock:
            self.modes[subsystem] = m
        self.emit(subsystem, "info", "set_mode", subsystem, m)

    def register_provider(self, name: str, provider: Any) -> Any:
        with self._lock:
            self.providers[name] = provider
        return provider

    def get_provider(self, name: str) -> Any:
        with self._lock:
            return self.providers.get(name)

    def bind_stubs(self, stubs: Any) -> None:
        self._stubs_ref = stubs
        ls = self.providers.get("location_sensors")
        if ls is not None and hasattr(ls, "attach_stubs") and stubs is not None:
            ls.attach_stubs(stubs)

    def active_stubs(self) -> Any:
        return self._stubs_ref

    def subscribe(self, fn: Callable[[HardwareEvent], None]) -> None:
        with self._lock:
            if fn not in self._listeners:
                self._listeners.append(fn)

    def unsubscribe(self, fn: Callable[[HardwareEvent], None]) -> None:
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def emit(
        self,
        subsystem: str,
        direction: str,
        op: str,
        target: str = "",
        payload: Any = "",
        *,
        rule_hit: str = "",
        record: bool = True,
    ) -> HardwareEvent:
        prev, raw_b = _preview(payload)
        ev = HardwareEvent(
            ts_ms=int((time.monotonic() - self._t0) * 1000),
            subsystem=subsystem,
            direction=direction,
            op=op,
            target=str(target or ""),
            payload_preview=prev,
            mode=self.get_mode(subsystem),
            rule_hit=rule_hit,
            raw_bytes=raw_b,
        )
        with self._lock:
            self.events.append(ev)
            if len(self.events) > 2000:
                del self.events[:-2000]
            listeners = list(self._listeners)
        if record:
            self.recorder.record(subsystem, direction, op, target, payload)
        for fn in listeners:
            try:
                fn(ev)
            except Exception:
                pass
        return ev

    @property
    def ble(self):
        return self.providers.get("ble")

    @property
    def camera(self):
        return self.providers.get("camera")

    @property
    def wifi(self):
        return self.providers.get("wifi")

    @property
    def location_sensors(self):
        return self.providers.get("location_sensors")

    @property
    def media(self):
        return self.providers.get("media")

    @property
    def system_events(self):
        return self.providers.get("system_events")


_GLOBAL_BUS: Optional[HardwareBus] = None
_GLOBAL_BUS_LOCK = threading.Lock()


def get_global_hw_bus() -> HardwareBus:
    """Liefert den geteilten GUI<->Simulator Hardware-Bus mit allen Standard-Providern."""
    global _GLOBAL_BUS
    with _GLOBAL_BUS_LOCK:
        if _GLOBAL_BUS is not None:
            return _GLOBAL_BUS
        bus = HardwareBus()
        # Lazy provider wiring (zirkelfrei)
        from core.hw.camera_provider import CameraProvider
        from core.hw.ble_provider import BleProvider
        from core.hw.wifi_provider import WifiProvider
        from core.hw.location_sensors_provider import LocationSensorsProvider
        from core.hw.media_provider import MediaProvider
        from core.hw.system_events_provider import SystemEventsProvider

        bus.register_provider("camera", CameraProvider(bus))
        bus.register_provider("ble", BleProvider(bus))
        bus.register_provider("wifi", WifiProvider(bus))
        bus.register_provider("location_sensors", LocationSensorsProvider(bus))
        bus.register_provider("media", MediaProvider(bus))
        bus.register_provider("system_events", SystemEventsProvider(bus))
        _GLOBAL_BUS = bus
        return _GLOBAL_BUS


def attach_hw_bus(stubs: Any, bus: Optional[HardwareBus] = None) -> HardwareBus:
    """Bindet den `HardwareBus` an `AndroidStubs`."""
    if stubs is not None:
        existing = getattr(stubs, "_hw_bus", None)
        if isinstance(existing, HardwareBus) and (bus is None or bus is existing):
            existing.bind_stubs(stubs)
            return existing
    target_bus = bus if bus is not None else get_global_hw_bus()
    target_bus.bind_stubs(stubs)
    if stubs is not None:
        stubs._hw_bus = target_bus
    return target_bus
