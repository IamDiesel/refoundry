# -*- coding: utf-8 -*-
"""ui.tabs.bluetooth_studio_tab — Hauptreiter '🔵 Bluetooth Studio'.

Vollwertiges BLE/GATT-Studio über `core.hw.BleProvider`:
  - Live-Session-Status (aktive App / verbundene GATT-Sessions / Quick-Jump zu Geräte-Panel & Debugger)
  - Modus-Umschaltung (`simulated` | `host_hw` | `replay` | `rules`) + `bleak`-Status
  - Virtuelle Geräte- & GATT-Explorer (Service/Characteristic CRUD, Presets, Value-Editor, Notification-Sender)
  - Echte Host-BLE-Hardware über `HostBleAdapter` (`bleak`: Scan, Connect, Services klonen)
  - Live-BLE-Debugger (Packet Trace, aktive Read/Write Breakpoints inkl. Override-Injektion, 'Auto-Reply-Regel aus Paket')
"""
from __future__ import annotations

import os
import threading
import tkinter as tk
from tkinter import filedialog, ttk
from typing import Optional

from core.hw.ble_provider import BleCharSpec, BlePacket, BleServiceSpec, BleVirtualDevice
from core.hw.bus import HW_MODES, get_global_hw_bus
from core.hw.rules import HardwareRule

try:
    from ui.widgets.tooltip import add_tooltip
except Exception:  # pragma: no cover
    def add_tooltip(*_a, **_kw):
        return None


def _pack_tree_scroll(parent, tree: ttk.Treeview) -> None:
    box = ttk.Frame(parent)
    box.pack(fill="both", expand=True, padx=4, pady=4)
    sb = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    tree.pack(in_=box, side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")


def _parse_hex_or_utf8(raw: str, fmt: str = "Hex") -> bytes:
    txt = (raw or "").strip()
    if fmt == "UTF-8":
        return txt.encode("utf-8", errors="replace")
    cleaned = txt.replace(",", " ").replace(":", " ").replace("0x", "").strip()
    parts = cleaned.split()
    if parts and all(len(p) == 2 and all(c in "0123456789abcdefABCDEF" for c in p) for p in parts):
        return bytes(int(p, 16) for p in parts)
    try:
        return bytes.fromhex(cleaned)
    except Exception:
        return txt.encode("utf-8", errors="replace")


class BluetoothStudioTab(ttk.Frame):
    """Eigenständiger Reiter '🔵 Bluetooth Studio' für virtuelles + echtes BLE-Debugging."""

    def __init__(self, master, app=None, hw_bus=None):
        super().__init__(master)
        self.app = app
        self.bus = hw_bus if hw_bus is not None else get_global_hw_bus()
        self.ble = self.bus.ble
        self._host_busy = False
        self._last_pkg: str = ""
        self._packet_map: dict[str, BlePacket] = {}
        self._build_ui()
        if self.ble is not None:
            self.ble.subscribe_trace(self._on_ble_packet)
        self.refresh_devices()
        self._update_session_banner()

    def _safe_after(self, fn) -> None:
        try:
            if self.winfo_exists():
                self.after(0, fn)
        except Exception:
            pass

    def _select_tab(self, attr_name: str) -> None:
        nb = getattr(self.app, "notebook", None)
        tab = getattr(self.app, attr_name, None)
        if nb is not None and tab is not None:
            try:
                nb.select(tab)
            except Exception:
                pass

    def _refresh_active_displays(self) -> None:
        app = self.app
        if app is None:
            return
        dbg = getattr(app, "debugger_tab", None)
        for d in (getattr(app, "display_tab", None), getattr(dbg, "screen_view", None) if dbg else None):
            if d is not None and hasattr(d, "render"):
                try:
                    d.render()
                except Exception:
                    pass

    def on_app_changed(self, pkg: Optional[str] = None) -> None:
        if pkg:
            self._last_pkg = str(pkg)
        self._update_session_banner()

    def _update_session_banner(self) -> None:
        lbl = getattr(self, "lbl_session", None)
        if lbl is None:
            return
        st = self.bus.active_stubs()
        sess_cnt = len(getattr(self.ble, "_sessions", ()) or ()) if self.ble else 0
        app_root = getattr(st, "app_root", "") if st is not None else ""
        pkg = self._last_pkg or (os.path.basename(os.path.dirname(app_root)) if "base_unpacked" in app_root else os.path.basename(app_root))
        if st is not None:
            txt = f"🟢 App: {pkg or 'Simulator'} · {sess_cnt} GATT-Session(s)"
        else:
            txt = f"⚪ Keine aktive App · {sess_cnt} GATT-Session(s)"
        try:
            lbl.config(text=txt)
        except Exception:
            pass

    def _on_ble_packet(self, pkt: BlePacket) -> None:
        self._safe_after(lambda p=pkt: (self._append_trace_packet(p), self._update_session_banner()))

    def _build_ui(self) -> None:
        # 1) Top Mode, Session & Debugger Bar
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=8, pady=6)
        ttk.Label(bar, text="🔵 Bluetooth Studio", font=("Segoe UI", 10, "bold")).pack(side="left")

        ttk.Label(bar, text="Modus:").pack(side="left", padx=(10, 2))
        self.var_mode = tk.StringVar(value=self.bus.get_mode("ble"))
        cmb_mode = ttk.Combobox(bar, textvariable=self.var_mode, values=HW_MODES, state="readonly", width=11)
        cmb_mode.pack(side="left", padx=2)
        cmb_mode.bind("<<ComboboxSelected>>", lambda _e: self.bus.set_mode("ble", self.var_mode.get()))

        bleak_ok = bool(self.ble and self.ble.host_adapter.is_available())
        self.lbl_bleak = ttk.Label(
            bar, text="✅ bleak aktiv" if bleak_ok else "⚠ bleak fehlt"
        )
        self.lbl_bleak.pack(side="left", padx=8)

        self.lbl_session = ttk.Label(bar, text="")
        self.lbl_session.pack(side="left", padx=8)

        ttk.Button(bar, text="📡 Geräte-Panel", command=lambda: self._select_tab("device_panel_tab")).pack(side="right", padx=2)
        ttk.Button(bar, text="🐞 Debugger", command=lambda: self._select_tab("debugger_tab")).pack(side="right", padx=2)
        ttk.Button(bar, text="📂 Replay…", command=self._load_replay).pack(side="right", padx=2)
        ttk.Button(bar, text="⏺ Trace speichern…", command=self._save_trace).pack(side="right", padx=2)

        # Breakpoint-Steuerungsleiste
        bp_bar = ttk.Frame(self)
        bp_bar.pack(fill="x", padx=8, pady=(0, 4))
        self.var_int_read = tk.BooleanVar(value=False)
        self.var_int_write = tk.BooleanVar(value=False)
        cb_r = ttk.Checkbutton(bp_bar, text="Read abfangen (Breakpoint)", variable=self.var_int_read, command=self._sync_intercepts)
        cb_r.pack(side="left", padx=4)
        cb_w = ttk.Checkbutton(bp_bar, text="Write abfangen (Breakpoint)", variable=self.var_int_write, command=self._sync_intercepts)
        cb_w.pack(side="left", padx=4)
        ttk.Label(bp_bar, text="Breakpoint-Override (Hex, optional):").pack(side="left", padx=(12, 3))
        self.var_bp_override = tk.StringVar(value="")
        ent_bp = ttk.Entry(bp_bar, textvariable=self.var_bp_override, width=22)
        ent_bp.pack(side="left", padx=2)
        add_tooltip(cb_r, "Fängt GATT-Reads über `BleProvider.breakpoint_cb` ab und ersetzt sie ggf. durch Breakpoint-Override.")
        add_tooltip(cb_w, "Fängt GATT-Writes über `BleProvider.breakpoint_cb` ab und ersetzt sie ggf. durch Breakpoint-Override.")
        add_tooltip(ent_bp, "Wenn ausgefüllt (z. B. `4f 4b`), überschreibt jeder ausgelöste Read/Write-Breakpoint automatisch ohne Modal-Pause.")

        # 2) Main Paned Layout
        paned = ttk.Panedwindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=8, pady=(0, 6))

        left = ttk.Frame(paned)
        right = ttk.Frame(paned)
        paned.add(left, weight=1)
        paned.add(right, weight=1)

        # Left: Virtual Devices + GATT Explorer + Host BLE
        fr_dev = ttk.LabelFrame(left, text="Virtuelle BLE-Geräte & Presets")
        fr_dev.pack(fill="x", padx=4, pady=4)
        r_d = ttk.Frame(fr_dev)
        r_d.pack(fill="x", padx=4, pady=4)
        self.var_dev_addr = tk.StringVar(value="")
        self.cmb_devs = ttk.Combobox(r_d, textvariable=self.var_dev_addr, state="readonly", width=30)
        self.cmb_devs.pack(side="left", padx=2, fill="x", expand=True)
        self.cmb_devs.bind("<<ComboboxSelected>>", lambda _e: self.refresh_gatt_tree())
        ttk.Button(r_d, text="+ Tracker", command=lambda: self._add_preset("default")).pack(side="left", padx=2)
        ttk.Button(r_d, text="+ Heart-Rate", command=lambda: self._add_preset("heart_rate")).pack(side="left", padx=2)
        ttk.Button(r_d, text="+ UART", command=lambda: self._add_preset("uart_nus")).pack(side="left", padx=2)
        ttk.Button(r_d, text="Entfernen", command=self._remove_device).pack(side="left", padx=2)

        fr_gatt = ttk.LabelFrame(left, text="GATT-Services & Characteristics")
        fr_gatt.pack(fill="both", expand=True, padx=4, pady=4)
        self.tree_gatt = ttk.Treeview(fr_gatt, columns=("uuid", "props", "val"), show="headings", height=9)
        for c, h, w in (("uuid", "Service / Char UUID", 220), ("props", "Eigenschaften", 100), ("val", "Wert (Hex | ASCII)", 150)):
            self.tree_gatt.heading(c, text=h)
            self.tree_gatt.column(c, width=w)
        _pack_tree_scroll(fr_gatt, self.tree_gatt)
        self.tree_gatt.bind("<<TreeviewSelect>>", self._on_gatt_select)

        ed = ttk.Frame(fr_gatt)
        ed.pack(fill="x", padx=4, pady=4)
        self.var_char_svc = tk.StringVar(value="0000180f-0000-1000-8000-00805f9b34fb")
        self.var_char_uuid = tk.StringVar(value="00002a19-0000-1000-8000-00805f9b34fb")
        self.var_char_val = tk.StringVar(value="58")
        self.var_val_fmt = tk.StringVar(value="Hex")
        ttk.Label(ed, text="Char:").pack(side="left")
        ttk.Entry(ed, textvariable=self.var_char_uuid, width=22).pack(side="left", padx=2)
        ttk.Combobox(ed, textvariable=self.var_val_fmt, values=("Hex", "UTF-8"), state="readonly", width=7).pack(side="left", padx=2)
        ttk.Entry(ed, textvariable=self.var_char_val, width=16).pack(side="left", padx=2, fill="x", expand=True)
        ttk.Button(ed, text="Wert setzen", command=self._set_char_val).pack(side="left", padx=2)
        b_ntf = ttk.Button(ed, text="🔔 Notify senden", command=self._send_notify)
        b_ntf.pack(side="left", padx=2)
        add_tooltip(b_ntf, "Sendet aktiv eine BLE-Notification (`onCharacteristicChanged`) an alle verbundenen App-Sessions und aktualisiert die Anzeige.")

        fr_host = ttk.LabelFrame(left, text="Echte Host-BLE-Hardware (bleak)")
        fr_host.pack(fill="x", padx=4, pady=4)
        r_h = ttk.Frame(fr_host)
        r_h.pack(fill="x", padx=4, pady=4)
        ttk.Button(r_h, text="🔍 Host-BLE scannen", command=self._scan_host_ble).pack(side="left", padx=2)
        self.var_host_addr = tk.StringVar(value="")
        self.cmb_host_devs = ttk.Combobox(r_h, textvariable=self.var_host_addr, state="readonly", width=28)
        self.cmb_host_devs.pack(side="left", padx=4, fill="x", expand=True)
        ttk.Button(r_h, text="Verbinden & GATT klonen", command=self._connect_host_ble).pack(side="left", padx=2)
        self.lbl_host_status = ttk.Label(fr_host, text="Bereit")
        self.lbl_host_status.pack(anchor="w", padx=6, pady=(0, 4))

        # Right: Live BLE Trace & Debugger
        fr_tr = ttk.LabelFrame(right, text="Live BLE-Debugger & Paket-Trace")
        fr_tr.pack(fill="both", expand=True, padx=4, pady=4)
        tr_top = ttk.Frame(fr_tr)
        tr_top.pack(fill="x", padx=4, pady=3)
        ttk.Label(tr_top, text="Filter:").pack(side="left")
        self.var_filter = tk.StringVar(value="Alle")
        cmb_flt = ttk.Combobox(tr_top, textvariable=self.var_filter, values=("Alle", "tx", "rx", "notify", "info"), state="readonly", width=9)
        cmb_flt.pack(side="left", padx=4)
        cmb_flt.bind("<<ComboboxSelected>>", lambda _e: self._rebuild_trace())
        b_ar = ttk.Button(tr_top, text="⚡ Auto-Reply-Regel aus Paket", command=self._rule_from_packet)
        b_ar.pack(side="left", padx=4)
        add_tooltip(b_ar, "Erstellt aus dem markierten BLE-Paket eine Auto-Reply-Regel (Write -> Notify) im gemeinsamen Regel-Bus.")
        ttk.Button(tr_top, text="Trace leeren", command=self._clear_trace).pack(side="right", padx=2)

        self.tree_trace = ttk.Treeview(
            fr_tr, columns=("ts", "dir", "op", "addr", "uuid", "data", "rule"), show="headings", height=13
        )
        for c, h, w in (
            ("ts", "Zeit(ms)", 65), ("dir", "Dir", 48), ("op", "Op", 75),
            ("addr", "Adresse", 115), ("uuid", "UUID", 130), ("data", "Daten (Hex)", 140), ("rule", "Regel/St", 90),
        ):
            self.tree_trace.heading(c, text=h)
            self.tree_trace.column(c, width=w)
        _pack_tree_scroll(fr_tr, self.tree_trace)
        self.tree_trace.bind("<<TreeviewSelect>>", self._on_trace_select)

        self.txt_pkt_detail = tk.Text(fr_tr, height=4, state="disabled")
        self.txt_pkt_detail.pack(fill="x", padx=4, pady=(0, 4))

    def _on_ble_breakpoint(self, pkt: BlePacket) -> Optional[bytes]:
        ov_str = (self.var_bp_override.get() or "").strip()
        if ov_str:
            ov = _parse_hex_or_utf8(ov_str, "Hex")
            self._safe_after(lambda o=ov, p=pkt: self.lbl_host_status.config(
                text=f"🛑 BLE Breakpoint ({p.op} {p.uuid[:8]}): Override -> {o.hex(' ')}"
            ))
            return ov
        # Nur interaktiver Dialog, wenn wir von einem Hintergrund-Thread bei sichtbarem Fenster gerufen werden
        is_main = threading.current_thread() is threading.main_thread()
        visible = False
        try:
            visible = bool(self.winfo_exists() and self.winfo_viewable())
        except Exception:
            visible = False
        if not is_main and visible:
            done_ev = threading.Event()
            result: list[Optional[bytes]] = [None]

            def _prompt():
                try:
                    win = tk.Toplevel(self)
                    win.title(f"BLE Breakpoint: {pkt.op}")
                    win.geometry("420x170")
                    ttk.Label(win, text=f"Paket: {pkt.op} ({pkt.direction}) · {pkt.address}\nUUID: {pkt.uuid}\nOriginal: {pkt.data.hex(' ')}", justify="left").pack(anchor="w", padx=10, pady=8)
                    var_hex = tk.StringVar(value=pkt.data.hex(" "))
                    ttk.Entry(win, textvariable=var_hex, width=44).pack(fill="x", padx=10, pady=4)
                    bf = ttk.Frame(win)
                    bf.pack(fill="x", padx=10, pady=8)

                    def _apply():
                        result[0] = _parse_hex_or_utf8(var_hex.get(), "Hex")
                        win.destroy()
                        done_ev.set()

                    def _pass():
                        result[0] = None
                        win.destroy()
                        done_ev.set()

                    ttk.Button(bf, text="Übernehmen", command=_apply).pack(side="left", padx=4)
                    ttk.Button(bf, text="Unverändert weiter", command=_pass).pack(side="left", padx=4)
                    win.protocol("WM_DELETE_WINDOW", _pass)
                except Exception:
                    done_ev.set()

            self._safe_after(_prompt)
            done_ev.wait(timeout=20.0)
            return result[0]
        self._safe_after(lambda p=pkt: self.lbl_host_status.config(
            text=f"🛑 BLE Breakpoint ({p.op} {p.uuid[:8]}): {p.data.hex(' ')}"
        ))
        return None

    def _sync_intercepts(self) -> None:
        if self.ble:
            ir = bool(self.var_int_read.get())
            iw = bool(self.var_int_write.get())
            self.ble.intercept_reads = ir
            self.ble.intercept_writes = iw
            self.ble.breakpoint_cb = self._on_ble_breakpoint if (ir or iw) else None

    def _selected_address(self) -> str:
        raw = self.var_dev_addr.get().strip()
        return raw.split(" — ")[0].strip() if " — " in raw else raw

    def _parse_input_bytes(self) -> bytes:
        return _parse_hex_or_utf8(self.var_char_val.get(), self.var_val_fmt.get())

    def _add_preset(self, kind: str) -> None:
        if not self.ble:
            return
        idx = len(self.ble.list_devices()) + 1
        addr = f"AA:BB:CC:DD:{idx:02X}:{(idx * 7) & 0xFF:02X}"
        dev = self.ble.add_preset(kind, address=addr)
        self.refresh_devices(select_addr=dev.address)

    def _remove_device(self) -> None:
        addr = self._selected_address()
        if self.ble and addr:
            self.ble.remove_device(addr)
            self.refresh_devices()

    def refresh_devices(self, select_addr: Optional[str] = None) -> None:
        if not self.ble:
            return
        devs = self.ble.list_devices()
        vals = [f"{d.address} — {d.name}" for d in devs]
        self.cmb_devs["values"] = vals
        if select_addr:
            for i, d in enumerate(devs):
                if d.address.upper() == select_addr.upper():
                    self.cmb_devs.current(i)
                    break
        elif vals and not self.var_dev_addr.get():
            self.cmb_devs.current(0)
        self.refresh_gatt_tree()
        self._rebuild_trace()
        self._update_session_banner()

    def refresh_gatt_tree(self) -> None:
        self.tree_gatt.delete(*self.tree_gatt.get_children())
        if not self.ble:
            return
        dev = self.ble.get_device(self._selected_address())
        if dev is None:
            return
        for suuid, svc in dev.services.items():
            self.tree_gatt.insert("", "end", values=(f"[SVC] {suuid}", "", ""), tags=("svc",))
            for cuuid, ch in svc.characteristics.items():
                ascii_p = "".join(chr(b) if 32 <= b < 127 else "." for b in ch.value[:18])
                self.tree_gatt.insert("", "end", values=(f"  {cuuid}", ch.properties, f"{ch.value.hex(' ')} | {ascii_p}"))

    def _on_gatt_select(self, _e=None) -> None:
        sel = self.tree_gatt.selection()
        if not sel:
            return
        vals = self.tree_gatt.item(sel[0], "values")
        uuid_str = str(vals[0]).strip()
        if uuid_str.startswith("[SVC]"):
            self.var_char_svc.set(uuid_str.replace("[SVC]", "").strip())
        else:
            self.var_char_uuid.set(uuid_str)

    def _set_char_val(self) -> None:
        addr = self._selected_address()
        if self.ble and addr:
            self.ble.set_char_value(addr, self.var_char_svc.get().strip(), self.var_char_uuid.get().strip(), self._parse_input_bytes())
            self.refresh_gatt_tree()
            self.lbl_host_status.config(text=f"✅ Characteristic {self.var_char_uuid.get().strip()[:12]} aktualisiert")

    def _send_notify(self) -> None:
        addr = self._selected_address()
        if self.ble and addr:
            sent = self.ble.send_notification(addr, self.var_char_uuid.get().strip(), self._parse_input_bytes())
            self._refresh_active_displays()
            self.lbl_host_status.config(text=f"🔔 Notification gesendet ({sent} Session(s))")

    def _scan_host_ble(self) -> None:
        if not self.ble or self._host_busy:
            return
        self._host_busy = True
        self.lbl_host_status.config(text="🔍 Scanne Host-BLE…")

        def _worker():
            try:
                devs = self.ble.host_adapter.scan(timeout=3.5)
                self.ble.last_host_scan = devs

                def _done():
                    vals = [f"{d['address']} — {d.get('name', 'BLE')} ({d.get('rssi', -60)} dBm)" for d in devs]
                    self.cmb_host_devs["values"] = vals
                    if vals:
                        self.cmb_host_devs.current(0)
                    err = self.ble.host_adapter.last_error
                    self.lbl_host_status.config(text=f"{len(devs)} Gerät(e) gefunden" + (f" ({err})" if err else ""))

                self._safe_after(_done)
            finally:
                self._host_busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _connect_host_ble(self) -> None:
        if not self.ble or self._host_busy:
            return
        raw = self.var_host_addr.get().strip()
        addr = raw.split(" — ")[0].strip() if " — " in raw else raw
        if not addr:
            return
        self._host_busy = True
        self.lbl_host_status.config(text=f"⏳ Verbinde mit {addr}…")

        def _worker():
            try:
                res = self.ble.host_adapter.connect(addr, timeout=6.0)

                def _done():
                    if res.get("ok"):
                        svcs = {}
                        for su, chars in (res.get("services") or {}).items():
                            cdict = {cu: BleCharSpec(cu, cd.get("properties", "READ"), b"") for cu, cd in chars.items()}
                            svcs[su] = BleServiceSpec(su, cdict)
                        vdev = BleVirtualDevice(name=f"Host-{addr[-5:]}", address=addr, services=svcs)
                        self.ble.add_device(vdev)
                        self.refresh_devices(select_addr=addr)
                        self.lbl_host_status.config(text=f"✅ {addr}: {len(svcs)} GATT-Services geklont")
                    else:
                        self.lbl_host_status.config(text=f"❌ {res.get('error', 'Fehler')}")

                self._safe_after(_done)
            finally:
                self._host_busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _append_trace_packet(self, pkt: BlePacket) -> None:
        flt = self.var_filter.get()
        if flt not in ("", "Alle") and pkt.direction != flt:
            return
        children = self.tree_trace.get_children()
        if len(children) > 300:
            old = children[0]
            self._packet_map.pop(old, None)
            self.tree_trace.delete(old)
        iid = self.tree_trace.insert("", "end", values=(
            pkt.ts_ms,
            pkt.direction,
            pkt.op,
            pkt.address,
            pkt.uuid,
            pkt.data.hex(" ")[:48],
            pkt.rule_hit or str(pkt.status),
        ))
        self._packet_map[iid] = pkt

    def _rebuild_trace(self) -> None:
        self.tree_trace.delete(*self.tree_trace.get_children())
        self._packet_map.clear()
        if not self.ble:
            return
        for pkt in self.ble.packets[-250:]:
            self._append_trace_packet(pkt)

    def _clear_trace(self) -> None:
        if self.ble:
            self.ble.packets.clear()
        self._rebuild_trace()

    def _on_trace_select(self, _e=None) -> None:
        sel = self.tree_trace.selection()
        if not sel:
            return
        pkt = self._packet_map.get(sel[0])
        if pkt is None:
            return
        ascii_s = "".join(chr(b) if 32 <= b < 127 else "." for b in pkt.data)
        detail = f"Op: {pkt.op} ({pkt.direction}) | Addr: {pkt.address} | UUID: {pkt.uuid}\nHex: {pkt.data.hex(' ')}\nASCII: {ascii_s}"
        self.txt_pkt_detail.configure(state="normal")
        self.txt_pkt_detail.delete("1.0", "end")
        self.txt_pkt_detail.insert("1.0", detail)
        self.txt_pkt_detail.configure(state="disabled")

    def _rule_from_packet(self) -> None:
        sel = self.tree_trace.selection()
        if not sel:
            return
        pkt = self._packet_map.get(sel[0])
        if pkt is None:
            return
        resp_hex = self._parse_input_bytes().hex() or "4f4b"
        notify_tgt = self.var_char_uuid.get().strip() or pkt.uuid
        rule = HardwareRule(
            name=f"AutoReply-{pkt.uuid[:8] or pkt.op}",
            subsystem="ble",
            op=pkt.op if pkt.op in ("read", "write") else "write",
            target_pattern=f"*{pkt.uuid}*" if pkt.uuid else "*",
            action="override",
            response_payload=resp_hex,
            notify_target=notify_tgt,
        )
        self.bus.rules.add(rule)
        self.lbl_host_status.config(text=f"⚡ Regel '{rule.name}' erstellt (Antwort {resp_hex})")

    def _save_trace(self) -> None:
        path = filedialog.asksaveasfilename(title="BLE-Trace speichern", defaultextension=".jsonl", filetypes=[("JSONL", "*.jsonl")])
        if path:
            self.bus.recorder.save_jsonl(path)

    def _load_replay(self) -> None:
        path = filedialog.askopenfilename(title="BLE-Replay laden", filetypes=[("JSONL", "*.jsonl")])
        if path:
            cnt = self.bus.replayer.load_jsonl(path)
            self.bus.set_mode("ble", "replay")
            self.var_mode.set("replay")
            self.lbl_host_status.config(text=f"▶ BLE-Replay aktiv ({cnt} Einträge)")
