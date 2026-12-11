# -*- coding: utf-8 -*-
"""core.hw.recorder — JSONL Record & Replay fuer alle Hardware-Subsysteme."""
from __future__ import annotations

import base64
import json
import threading
import time
from typing import Any, Dict, List, Optional


class HardwareSessionRecorder:
    """Zeichnet Hardware-Ereignisse deterministisch als JSONL auf."""

    def __init__(self):
        self._lock = threading.RLock()
        self.active = False
        self.entries: List[Dict[str, Any]] = []
        self._t0 = time.monotonic()

    def start(self, clear: bool = True) -> None:
        with self._lock:
            if clear:
                self.entries.clear()
            self._t0 = time.monotonic()
            self.active = True

    def stop(self) -> int:
        with self._lock:
            self.active = False
            return len(self.entries)

    def record(self, subsystem: str, direction: str, op: str, target: str, payload: Any) -> None:
        if not self.active:
            return
        row: Dict[str, Any] = {
            "ts_ms": int((time.monotonic() - self._t0) * 1000),
            "subsystem": str(subsystem),
            "direction": str(direction),
            "op": str(op),
            "target": str(target or ""),
        }
        if isinstance(payload, (bytes, bytearray)):
            row["payload_b64"] = base64.b64encode(bytes(payload)).decode("ascii")
        else:
            row["payload"] = payload
        with self._lock:
            if len(self.entries) < 20_000:
                self.entries.append(row)

    def save_jsonl(self, path: str) -> int:
        with self._lock:
            rows = list(self.entries)
        with open(path, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        return len(rows)


class HardwareSessionReplayer:
    """Spielt gespeicherte JSONL-Hardware-Mitschnitte deterministisch ab."""

    def __init__(self):
        self._lock = threading.RLock()
        self.entries: List[Dict[str, Any]] = []
        self._cursor: Dict[tuple, int] = {}

    def load_entries(self, entries: List[Dict[str, Any]]) -> int:
        with self._lock:
            self.entries = [dict(e) for e in entries if isinstance(e, dict)]
            self._cursor.clear()
            return len(self.entries)

    def load_jsonl(self, path: str) -> int:
        rows: List[Dict[str, Any]] = []
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        return self.load_entries(rows)

    def reset(self) -> None:
        with self._lock:
            self._cursor.clear()

    def next_for(
        self,
        subsystem: str,
        op: str,
        target: str = "",
        *,
        direction: str = "",
    ) -> Optional[Any]:
        with self._lock:
            matches = [
                e for e in self.entries
                if e.get("subsystem") == subsystem
                and e.get("op") == op
                and (not direction or e.get("direction") == direction)
                and (
                    not target
                    or not e.get("target")
                    or target.lower() in str(e.get("target", "")).lower()
                )
            ]
            if not matches:
                return None
            key = (subsystem, direction, op, target)
            idx = self._cursor.get(key, 0) % len(matches)
            self._cursor[key] = idx + 1
            hit = matches[idx]
            if "payload_b64" in hit:
                return base64.b64decode(hit["payload_b64"])
            return hit.get("payload")
