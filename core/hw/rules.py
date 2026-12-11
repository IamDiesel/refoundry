# -*- coding: utf-8 -*-
"""core.hw.rules — Generische regelbasierte Hardware-Eingriffe (Override, Inject, Modify, Delay, Error)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import fnmatch
import json
import threading
import uuid
from typing import Any, Dict, List, Optional


@dataclass
class HardwareRule:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    name: str = "Regel"
    enabled: bool = True
    subsystem: str = "*"             # "*" | "ble" | "camera" | "wifi" | "gps" | "sensors" | "nfc"
    op: str = "*"                    # "*" | "scan" | "read" | "write" | "notify" | "capture" | ...
    target_pattern: str = "*"        # Wildcard auf MAC, UUID, SSID, Camera-ID etc.
    payload_contains: str = ""       # Optionaler Teilstring (Hex oder UTF-8)
    action: str = "override"         # override | inject | modify | delay | error | log
    response_payload: str = ""       # Hex ("01 02 aa") oder Text oder JSON
    notify_target: str = ""          # Optional z.B. Char-UUID fuer Auto-Notify bei BLE-Write
    delay_ms: int = 0
    error_code: int = -1
    hits: int = 0

    def matches(self, subsystem: str, op: str, target: str = "", payload_text: str = "") -> bool:
        if not self.enabled:
            return False
        if self.subsystem not in ("", "*") and self.subsystem.lower() != subsystem.lower():
            return False
        if self.op not in ("", "*") and not fnmatch.fnmatchcase(op.lower(), self.op.lower()):
            return False
        if self.target_pattern not in ("", "*"):
            if not fnmatch.fnmatchcase(str(target or "").lower(), self.target_pattern.lower()):
                return False
        if self.payload_contains:
            needle = self.payload_contains.lower()
            hay = (payload_text or "").lower()
            if needle not in hay:
                return False
        return True

    def payload_bytes(self) -> bytes:
        s = (self.response_payload or "").strip()
        if not s:
            return b""
        # Erkenne Hex-Bytes wie "AA BB 01" oder "0xAA,0xBB" oder "aa:bb"
        cleaned = s.replace(",", " ").replace(":", " ").replace("0x", "")
        parts = cleaned.split()
        if parts and all(len(p) in (2,) and all(c in "0123456789abcdefABCDEF" for c in p) for p in parts):
            return bytes(int(p, 16) for p in parts)
        if len(s) % 2 == 0 and len(s) >= 2 and all(c in "0123456789abcdefABCDEF" for c in s):
            try:
                return bytes.fromhex(s)
            except Exception:
                pass
        return s.encode("utf-8", errors="replace")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "HardwareRule":
        valid = {f: d[f] for f in cls.__dataclass_fields__ if f in d}
        return cls(**valid)


class HardwareRuleEngine:
    """Thread-sichere Regel-Auswertung ueber alle Hardware-Subsysteme."""

    def __init__(self):
        self._lock = threading.RLock()
        self._rules: List[HardwareRule] = []
        self._subs: List[Any] = []

    def subscribe(self, fn) -> None:
        with self._lock:
            if fn not in self._subs:
                self._subs.append(fn)

    def _notify(self) -> None:
        with self._lock:
            subs = list(self._subs)
        for fn in subs:
            try:
                fn()
            except Exception:
                pass

    def add(self, rule: HardwareRule) -> HardwareRule:
        with self._lock:
            self._rules.append(rule)
        self._notify()
        return rule

    def remove(self, rule_id: str) -> bool:
        with self._lock:
            before = len(self._rules)
            self._rules = [r for r in self._rules if r.id != rule_id]
            changed = len(self._rules) != before
        if changed:
            self._notify()
        return changed

    def clear(self) -> None:
        with self._lock:
            self._rules.clear()
        self._notify()

    def list_rules(self, subsystem: Optional[str] = None) -> List[HardwareRule]:
        with self._lock:
            if not subsystem:
                return list(self._rules)
            return [r for r in self._rules if r.subsystem in ("*", subsystem)]

    def evaluate(
        self,
        subsystem: str,
        op: str,
        target: str = "",
        payload: Any = b"",
    ) -> Optional[HardwareRule]:
        if isinstance(payload, (bytes, bytearray)):
            b = bytes(payload)
            ptxt = b.hex() + " " + b.decode("utf-8", errors="ignore")
        else:
            ptxt = str(payload or "")
        with self._lock:
            for r in self._rules:
                if r.matches(subsystem, op, target, ptxt):
                    r.hits += 1
                    return r
        return None

    def save_json(self, path: str) -> None:
        with self._lock:
            data = [r.to_dict() for r in self._rules]
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)

    def load_json(self, path: str) -> int:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        loaded = [HardwareRule.from_dict(x) for x in (raw or ()) if isinstance(x, dict)]
        with self._lock:
            self._rules = loaded
            cnt = len(loaded)
        self._notify()
        return cnt
