# -*- coding: utf-8 -*-
"""core.java.deviation_journal — DebugStop-Signal & dedupliziertes Abweichungs-Journal.

Erfasst thread-sicher Emulations-Abweichungen (lenient_vm, missing_method, missing_stub,
dropped_runnable, asynctask_error, ...), dedupliziert nach (kind, site) und kappt auf max_entries.
"""
from __future__ import annotations

import threading
from typing import Any


class DebugStop(BaseException):
    """Signal: der Debugger wurde gestoppt (erbt von BaseException, damit `except Exception:` es nicht schluckt)."""


_SDK_NOISE_PREFIXES = (
    "Lcom/google/firebase/",
    "Lcom/google/android/gms/",
    "Lcom/google/mlkit/",
    "Lcom/google/android/play/",
    "Lcom/google/ads/",
    "Lcom/google/android/datatransport/",
    "Lcom/facebook/ads/",
    "Lcom/appsflyer/",
    "Lcom/braze/",
    "Lio/sentry/",
    "Lcom/crashlytics/",
    "Lcom/adjust/",
    "Lcom/onesignal/",
    "Lcom/datadog/",
    "Lcom/mixpanel/",
    "Lcom/amplitude/",
)

_INFO_KINDS = frozenset(("hook_intercept", "net_gate_blocked", "net_replay_miss"))
_SDK_NOISE_KINDS = frozenset(("lenient_vm", "lifecycle_exception", "dropped_runnable", "missing_stub"))


def classify_deviation(kind: str, site: str, detail: str = "") -> str:
    """Ordnet eine Abweichung als 'blocker', 'sdk_noise' oder 'info' ein (rein informativ)."""
    k = str(kind or "")
    s = str(site or "")
    if k in _INFO_KINDS:
        return "info"
    if k in _SDK_NOISE_KINDS and s.startswith(_SDK_NOISE_PREFIXES):
        return "sdk_noise"
    return "blocker"


class DeviationJournal:
    """Thread-sicheres, dedupliziertes Journal fuer Emulations-Abweichungen."""

    def __init__(self, max_entries: int = 2000):
        self._lock = threading.RLock()
        self._max_entries = max(1, int(max_entries))
        self._entries: list[dict[str, Any]] = []
        self._index: dict[tuple[str, str], dict[str, Any]] = {}
        self.watchpoint_kinds: set[str] = set()
        self.on_watchpoint = None
        self._wp_tls = threading.local()

    def record(self, kind: str, site: str, detail: str = "", step: int = 0) -> None:
        key = (str(kind), str(site))
        snap = None
        cb = None
        should_fire = False
        with self._lock:
            existing = self._index.get(key)
            if existing is not None:
                existing["count"] += 1
                if detail and not existing["detail"]:
                    existing["detail"] = str(detail)
                snap = dict(existing)
            elif len(self._entries) < self._max_entries:
                entry = {
                    "kind": key[0],
                    "site": key[1],
                    "detail": str(detail or ""),
                    "tier": classify_deviation(key[0], key[1], str(detail or "")),
                    "count": 1,
                    "first_step": int(step or 0),
                }
                self._index[key] = entry
                self._entries.append(entry)
                snap = dict(entry)
            else:
                snap = {
                    "kind": key[0],
                    "site": key[1],
                    "detail": str(detail or ""),
                    "tier": classify_deviation(key[0], key[1], str(detail or "")),
                    "count": 1,
                    "first_step": int(step or 0),
                }
            if key[0] in self.watchpoint_kinds and not getattr(self._wp_tls, "in_cb", False):
                should_fire = True
                cb = self.on_watchpoint
        if should_fire and snap is not None:
            if callable(cb):
                self._wp_tls.in_cb = True
                try:
                    cb(snap)
                finally:
                    self._wp_tls.in_cb = False
            else:
                exc = DebugStop(f"watchpoint:{key[0]}")
                exc.reason = f"watchpoint:{key[0]}"
                exc.site = key[1]
                exc.detail = str(detail or "")
                raise exc

    def to_list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self._entries]

    def summary(self) -> dict[str, Any]:
        with self._lock:
            by_kind: dict[str, int] = {}
            by_tier: dict[str, int] = {"blocker": 0, "sdk_noise": 0, "info": 0}
            total = 0
            for e in self._entries:
                cnt = int(e.get("count", 1))
                total += cnt
                k = e["kind"]
                by_kind[k] = by_kind.get(k, 0) + cnt
                t = e.get("tier") or classify_deviation(k, e.get("site", ""), e.get("detail", ""))
                by_tier[t] = by_tier.get(t, 0) + cnt
            return {
                "unique": len(self._entries),
                "total": total,
                "by_kind": by_kind,
                "by_tier": by_tier,
            }

    def counts_by_kind(self) -> dict[str, dict[str, int]]:
        """Gruppiert Eintraege je Kategorie als `{kind: {'unique': int, 'total': int}}`."""
        with self._lock:
            out: dict[str, dict[str, int]] = {}
            for e in self._entries:
                k = e["kind"]
                rec = out.get(k)
                if rec is None:
                    rec = {"unique": 0, "total": 0}
                    out[k] = rec
                rec["unique"] += 1
                rec["total"] += int(e.get("count", 1))
            return out

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._index.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)
