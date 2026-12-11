# -*- coding: utf-8 -*-
"""ui.tabs.engine_settings_tab — Maintab '🎛️ Engine & Seams'.

Macht die CPU-Backend-Wahl (1 Backend pro Lauf: arm64mini | unicorn), den Bereichs-Trace,
die zentrale DEX-Hook-Schranke (nach definierender Klasse) samt Paketausnahmen und
Abweichungs-Wachpunkten zentral bedienbar und transparent.
"""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import ttk

from core.java.engine_settings import (
    BASELINE_ALLOWLIST_PACKAGES,
    DEFAULT_WATCHPOINT_KINDS,
    EngineSettings,
)


class EngineSettingsTab(ttk.Frame):
    """Hauptreiter '🎛️ Engine & Seams' im Haupt-Notebook."""

    def __init__(self, master, app=None):
        super().__init__(master)
        self.app = app
        base_dir = "."
        if app is not None and getattr(app, "cfg", None) is not None:
            cfg_d = getattr(app.cfg, "config", None) or {}
            base_dir = cfg_d.get("BASE_DIR", ".")
        self.base_dir = base_dir
        existing = getattr(app, "engine_settings", None) if app is not None else None
        self.settings: EngineSettings = existing if isinstance(existing, EngineSettings) else EngineSettings.load(base_dir)
        if app is not None:
            app.engine_settings = self.settings
        self._build_ui()
        self.refresh()

    def _ctrl(self):
        return getattr(getattr(self.app, "debugger_tab", None), "ctrl", None)

    def _active_vm(self):
        c = self._ctrl()
        jdb = getattr(c, "_jdb", None) if c is not None else None
        return getattr(jdb, "vm", None) if jdb is not None else None

    def _build_ui(self):
        pad = {"padx": 8, "pady": 6}

        # 1) ARM64-Backend & Bereichs-Trace
        fr_cpu = ttk.LabelFrame(self, text="ARM64 CPU-Backend (stets genau 1 Backend pro App-Lauf)")
        fr_cpu.pack(fill="x", **pad)
        r1 = ttk.Frame(fr_cpu); r1.pack(fill="x", padx=6, pady=4)
        self._v_backend = tk.StringVar(value=self.settings.arm64_backend)
        ttk.Label(r1, text="Backend:").pack(side="left")
        ttk.Radiobutton(r1, text="arm64mini (Python-Basisblöcke)", value="arm64mini",
                        variable=self._v_backend, command=self._on_backend_changed).pack(side="left", padx=6)
        ttk.Radiobutton(r1, text="unicorn (Native JIT, >= 50M-fähig)", value="unicorn",
                        variable=self._v_backend, command=self._on_backend_changed).pack(side="left", padx=6)
        self._b_diff = ttk.Button(r1, text="ARM64-Differenztest starten", command=self._run_diff_test)
        self._b_diff.pack(side="right", padx=4)
        self._lbl_diff = ttk.Label(r1, text="", foreground="#555")
        self._lbl_diff.pack(side="right", padx=6)

        r2 = ttk.Frame(fr_cpu); r2.pack(fill="x", padx=6, pady=(0, 6))
        self._v_trace_en = tk.BooleanVar(value=bool(self.settings.trace_enabled))
        ttk.Checkbutton(r2, text="Bereichs-Trace aktiv", variable=self._v_trace_en,
                        command=self._save_trace_cfg).pack(side="left")
        ttk.Label(r2, text="Start-VAddr:").pack(side="left", padx=(12, 2))
        self._v_tr_start = tk.StringVar(
            value=(f"0x{self.settings.trace_vaddr_start:x}" if self.settings.trace_vaddr_start is not None else "")
        )
        ttk.Entry(r2, textvariable=self._v_tr_start, width=14).pack(side="left")
        ttk.Label(r2, text="End-VAddr:").pack(side="left", padx=(8, 2))
        self._v_tr_end = tk.StringVar(
            value=(f"0x{self.settings.trace_vaddr_end:x}" if self.settings.trace_vaddr_end is not None else "")
        )
        ttk.Entry(r2, textvariable=self._v_tr_end, width=14).pack(side="left")
        ttk.Button(r2, text="Bereich übernehmen", command=self._save_trace_cfg).pack(side="left", padx=8)

        # 2) Zentrale DEX-Hook-Schranke & Paketausnahmen
        fr_hk = ttk.LabelFrame(self, text="Zentrale DEX-Hook-Schranke (nach definierender Klasse — Default: faithful / alle Ausnahmen AUS)")
        fr_hk.pack(fill="both", expand=True, **pad)
        bar = ttk.Frame(fr_hk); bar.pack(fill="x", padx=6, pady=4)
        self._v_gate = tk.BooleanVar(value=bool(self.settings.hook_gate_enabled))
        ttk.Checkbutton(bar, text="Hook-Schranke aktiv", variable=self._v_gate,
                        command=self._on_gate_toggled).pack(side="left")
        ttk.Button(bar, text="Profil Faithful (alle AUS)", command=self._set_faithful).pack(side="left", padx=6)
        ttk.Button(bar, text="Diagnose-Allowlist (Baseline)", command=self._set_allowlist).pack(side="left", padx=4)
        self._lbl_prof = ttk.Label(bar, text="Profil: faithful", font=("Segoe UI", 9, "bold"))
        self._lbl_prof.pack(side="left", padx=10)
        ttk.Button(bar, text="↻ Aktualisieren", command=self.refresh).pack(side="right")

        add_bar = ttk.Frame(fr_hk); add_bar.pack(fill="x", padx=6, pady=(0, 4))
        ttk.Label(add_bar, text="Paketpräfix / Klasse hinzufügen (z.B. Lokhttp3/):").pack(side="left")
        self._v_add_pkg = tk.StringVar()
        ttk.Entry(add_bar, textvariable=self._v_add_pkg, width=30).pack(side="left", padx=6)
        ttk.Button(add_bar, text="+ Ausnahme aktivieren", command=self._add_pkg_exception).pack(side="left", padx=4)
        ttk.Button(add_bar, text="Markierte umschalten", command=self._toggle_selected).pack(side="left", padx=4)

        cols = ("allowed", "pkg", "hits")
        self.tree = ttk.Treeview(fr_hk, columns=cols, show="headings", height=11)
        self.tree.heading("allowed", text="Erlaubt (Diagnose)")
        self.tree.heading("pkg", text="Paketpräfix / definierende Klasse")
        self.tree.heading("hits", text="Treffer (aktueller Lauf)")
        self.tree.column("allowed", width=120, anchor="center")
        self.tree.column("pkg", width=420, anchor="w")
        self.tree.column("hits", width=140, anchor="e")
        sb = ttk.Scrollbar(fr_hk, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y", padx=(0, 4), pady=4)
        self.tree.pack(fill="both", expand=True, padx=6, pady=4)
        self.tree.bind("<Double-1>", lambda _e: self._toggle_selected())

        # 3) Wachpunkte & Netzschranke
        fr_wp = ttk.LabelFrame(self, text="Abweichungs-Wachpunkte ('Halt bei Abweichung') & Sitzungs-Netzschranke")
        fr_wp.pack(fill="x", **pad)
        r3 = ttk.Frame(fr_wp); r3.pack(fill="x", padx=6, pady=4)
        self._wp_vars = {}
        for k in DEFAULT_WATCHPOINT_KINDS:
            var = tk.BooleanVar(value=bool(self.settings.watchpoints.get(k, True)))
            self._wp_vars[k] = var
            ttk.Checkbutton(r3, text=k, variable=var, command=self._on_wp_changed).pack(side="left", padx=6)
        ttk.Label(r3, text="Standard-Netzmodus:").pack(side="left", padx=(16, 4))
        self._v_net = tk.StringVar(value=self.settings.net_mode_default)
        cb_net = ttk.Combobox(r3, textvariable=self._v_net, values=("ask", "offline", "replay", "live"),
                              width=9, state="readonly")
        cb_net.pack(side="left")
        cb_net.bind("<<ComboboxSelected>>", lambda _e: self._on_net_default_changed())

    def _apply_and_persist(self):
        vm = self._active_vm()
        if vm is not None:
            self.settings.apply_to_vm(vm)
        try:
            self.settings.save(self.base_dir)
        except Exception:
            pass
        self.refresh()

    def _on_backend_changed(self):
        self.settings.arm64_backend = self._v_backend.get()
        self._apply_and_persist()

    def _save_trace_cfg(self):
        self.settings.trace_enabled = bool(self._v_trace_en.get())
        for attr, var in (("trace_vaddr_start", self._v_tr_start), ("trace_vaddr_end", self._v_tr_end)):
            s = var.get().strip()
            if not s:
                setattr(self.settings, attr, None)
            else:
                try:
                    setattr(self.settings, attr, int(s, 16 if s.lower().startswith("0x") else 10))
                except Exception:
                    setattr(self.settings, attr, None)
        self._apply_and_persist()

    def _on_gate_toggled(self):
        self.settings.hook_gate_enabled = bool(self._v_gate.get())
        self._apply_and_persist()

    def _set_faithful(self):
        self.settings.set_profile("faithful")
        self._v_gate.set(True)
        self._apply_and_persist()

    def _set_allowlist(self):
        self.settings.allowed_hook_packages = list(BASELINE_ALLOWLIST_PACKAGES)
        self.settings.set_profile("allowlist")
        self._v_gate.set(True)
        self._apply_and_persist()

    def _add_pkg_exception(self):
        pkg = self._v_add_pkg.get().strip()
        if not pkg:
            return
        if pkg not in self.settings.allowed_hook_packages:
            self.settings.allowed_hook_packages.append(pkg)
        self.settings.hook_profile = "allowlist"
        self._v_add_pkg.set("")
        self._apply_and_persist()

    def _toggle_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        for iid in sel:
            vals = self.tree.item(iid, "values")
            if not vals or len(vals) < 2:
                continue
            pkg = str(vals[1])
            if pkg in self.settings.allowed_hook_packages:
                self.settings.allowed_hook_packages = [p for p in self.settings.allowed_hook_packages if p != pkg]
            else:
                self.settings.allowed_hook_packages.append(pkg)
        self.settings.hook_profile = "allowlist" if self.settings.allowed_hook_packages else "faithful"
        self._apply_and_persist()

    def _on_wp_changed(self):
        for k, var in self._wp_vars.items():
            self.settings.watchpoints[k] = bool(var.get())
        self._apply_and_persist()

    def _on_net_default_changed(self):
        self.settings.net_mode_default = self._v_net.get()
        c = self._ctrl()
        if c is not None and hasattr(c, "set_net_mode"):
            try:
                c.set_net_mode(self.settings.net_mode_default)
            except Exception:
                pass
        self._apply_and_persist()

    def _run_diff_test(self):
        self._lbl_diff.config(text="Läuft...")
        def _w():
            msg = "OK"
            try:
                import subprocess, sys
                p = subprocess.run(
                    [sys.executable, "-m", "pytest",
                     "tests/test_arm64_backend_diff.py", "tests/test_arm64mini_contract.py", "-q"],
                    capture_output=True, text=True, timeout=60,
                )
                msg = "PASS" if p.returncode == 0 else f"RC={p.returncode}"
            except Exception as e:
                msg = f"Fehler: {e!r}"
            try:
                self.after(0, lambda m=msg: self._lbl_diff.config(text=m))
            except Exception:
                pass
        threading.Thread(target=_w, daemon=True).start()

    def refresh(self):
        vm = self._active_vm()
        hits_map = dict(getattr(vm, "hook_hits_by_pkg", None) or {}) if vm is not None else {}
        if not self.settings.hook_gate_enabled:
            prof_txt = "Profil: legacy (Schranke AUS)"
        elif not self.settings.allowed_hook_packages:
            prof_txt = "Profil: faithful (0 Paketausnahmen — App-Code läuft echt)"
        else:
            prof_txt = f"Profil: diagnose-allowlist ({len(self.settings.allowed_hook_packages)} Ausnahmen)"
        self._lbl_prof.config(text=prof_txt)

        all_pkgs = list(BASELINE_ALLOWLIST_PACKAGES)
        for k in sorted(set(self.settings.allowed_hook_packages) | set(hits_map.keys())):
            if k not in all_pkgs:
                all_pkgs.append(k)
        allow_set = set(self.settings.allowed_hook_packages)
        for row in self.tree.get_children():
            self.tree.delete(row)
        for pkg in all_pkgs:
            mark = "✓ JA" if pkg in allow_set else "— AUS"
            cnt = int(hits_map.get(pkg, 0))
            self.tree.insert("", "end", values=(mark, pkg, cnt))
