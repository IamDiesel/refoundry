# -*- coding: utf-8 -*-
"""core.java.engine_settings — Zentrales Einstellungsmodell fuer den Maintab 'Engine & Seams'.

Steuert verbindlich pro App-Lauf:
  - Genau ein ARM64-Backend (`arm64mini` | `unicorn`)
  - Bereichs-Trace-Filter (Start-/End-VAddr)
  - Zentrale DEX-Hook-Schranke (Default `faithful`: keine Paketausnahmen!)
  - Abweichungs-Wachpunkte (`invalid_native_load`, `invalid_class_identifier`, `unbound_native`)
  - Standard-Netzschranke (`ask`)
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from typing import Any, Dict, List, Optional


BASELINE_ALLOWLIST_PACKAGES: tuple[str, ...] = (
    "Lokhttp3/",
    "Lretrofit2/",
    "Lcom/squareup/moshi/",
    "Lokio/",
    "Lcom/google/gson/",
    "Lcom/google/android/",
    "Lcom/google/firebase/",
    "Lcom/google/zxing/",
    "Lcom/squareup/picasso/",
    "Lcom/facebook/soloader/",
    "Lcom/afollestad/",
    "Lkotlinx/coroutines/",
    "Lkotlin/coroutines/",
    "Lkotlin/jvm/",
    "Lkotlin/reflect/",
    "Landroidx/room/",
    "Landroidx/sqlite/",
    "Landroidx/compose/",
    "Landroidx/lifecycle/",
    "Landroidx/fragment/",
    "Landroidx/recyclerview/",
    "Landroidx/navigation/",
    "Landroidx/paging/",
    "Landroidx/work/",
    "Landroidx/activity/",
    "Landroidx/appcompat/",
    "Landroidx/constraintlayout/",
    "Landroidx/core/",
    "Landroidx/datastore/",
    "Landroidx/security/",
    "Landroidx/swiperefreshlayout/",
    "Landroidx/viewpager/",
    "Landroidx/viewpager2/",
    "Lio/reactivex/",
    "Lrx/",
    "Lcoil/",
    "Lio/realm/",
    "Lnet/sqlcipher/",
    "Ldigifit/android/",
    "Lh/",
    "Lo/",
    "Lo4;",
)

DEFAULT_WATCHPOINT_KINDS: tuple[str, ...] = (
    "invalid_native_load",
    "invalid_class_identifier",
    "unbound_native",
)


@dataclass
class EngineSettings:
    arm64_backend: str = "arm64mini"   # "arm64mini" | "unicorn" (genau 1 Backend pro Lauf)
    trace_enabled: bool = False
    trace_vaddr_start: Optional[int] = None
    trace_vaddr_end: Optional[int] = None
    hook_profile: str = "faithful"     # "faithful" | "allowlist" | "legacy"
    hook_gate_enabled: bool = True
    allowed_hook_packages: List[str] = field(default_factory=list)
    watchpoints: Dict[str, bool] = field(
        default_factory=lambda: {k: True for k in DEFAULT_WATCHPOINT_KINDS}
    )
    net_mode_default: str = "ask"

    def __post_init__(self):
        if str(self.arm64_backend).strip().lower() not in ("arm64mini", "unicorn"):
            self.arm64_backend = "arm64mini"
        else:
            self.arm64_backend = str(self.arm64_backend).strip().lower()
        if str(self.hook_profile).strip().lower() not in ("faithful", "allowlist", "legacy"):
            self.hook_profile = "faithful"
        else:
            self.hook_profile = str(self.hook_profile).strip().lower()
        self.allowed_hook_packages = [str(p).strip() for p in (self.allowed_hook_packages or ()) if str(p).strip()]
        wp = {k: bool((self.watchpoints or {}).get(k, True)) for k in DEFAULT_WATCHPOINT_KINDS}
        self.watchpoints = wp

    def set_profile(self, profile: str) -> None:
        prof = str(profile or "faithful").strip().lower()
        if prof == "faithful":
            self.hook_profile = "faithful"
            self.hook_gate_enabled = True
            self.allowed_hook_packages = []
        elif prof == "allowlist":
            self.hook_profile = "allowlist"
            self.hook_gate_enabled = True
            if not self.allowed_hook_packages:
                self.allowed_hook_packages = list(BASELINE_ALLOWLIST_PACKAGES)
        elif prof == "legacy":
            self.hook_profile = "legacy"
            self.hook_gate_enabled = False
        else:
            raise ValueError(f"Unbekanntes Engine-Profil: {profile!r}")

    def active_watchpoint_kinds(self) -> set[str]:
        return {k for k, v in (self.watchpoints or {}).items() if v}

    def apply_to_vm(self, vm: Any, *, apply_watchpoints: bool = True) -> None:
        if vm is None:
            return
        if hasattr(vm, "hook_gate_enabled"):
            vm.hook_gate_enabled = bool(self.hook_gate_enabled)
        if hasattr(vm, "allowed_hook_packages"):
            vm.allowed_hook_packages = list(self.allowed_hook_packages or [])
            if hasattr(vm, "_sync_allowed_hook_prefixes"):
                vm._sync_allowed_hook_prefixes()
        if apply_watchpoints and hasattr(vm, "deviations") and vm.deviations is not None:
            devs = vm.deviations
            if hasattr(devs, "watchpoint_kinds"):
                devs.watchpoint_kinds = set(self.active_watchpoint_kinds())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "arm64_backend": self.arm64_backend,
            "trace_enabled": bool(self.trace_enabled),
            "trace_vaddr_start": self.trace_vaddr_start,
            "trace_vaddr_end": self.trace_vaddr_end,
            "hook_profile": self.hook_profile,
            "hook_gate_enabled": bool(self.hook_gate_enabled),
            "allowed_hook_packages": list(self.allowed_hook_packages),
            "watchpoints": dict(self.watchpoints),
            "net_mode_default": str(self.net_mode_default or "ask"),
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "EngineSettings":
        if not isinstance(data, dict):
            return cls()
        return cls(
            arm64_backend=str(data.get("arm64_backend", "arm64mini")),
            trace_enabled=bool(data.get("trace_enabled", False)),
            trace_vaddr_start=data.get("trace_vaddr_start"),
            trace_vaddr_end=data.get("trace_vaddr_end"),
            hook_profile=str(data.get("hook_profile", "faithful")),
            hook_gate_enabled=bool(data.get("hook_gate_enabled", True)),
            allowed_hook_packages=list(data.get("allowed_hook_packages") or []),
            watchpoints=dict(data.get("watchpoints") or {k: True for k in DEFAULT_WATCHPOINT_KINDS}),
            net_mode_default=str(data.get("net_mode_default", "ask")),
        )

    @staticmethod
    def settings_path(base_dir: str = ".") -> str:
        return os.path.join(os.path.abspath(base_dir or "."), "data", "debug_sync", "engine_settings.json")

    def save(self, base_dir: str = ".") -> str:
        path = self.settings_path(base_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
        return path

    @classmethod
    def load(cls, base_dir: str = ".") -> "EngineSettings":
        path = cls.settings_path(base_dir)
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    return cls.from_dict(json.load(fh))
            except Exception:
                pass
        return cls()
