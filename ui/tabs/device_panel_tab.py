# -*- coding: utf-8 -*-
"""ui.tabs.device_panel_tab — Hauptreiter '📡 Geräte-Panel'.

Modulare Steuerung aller Simulator-Hardware-Subsysteme über `core.hw.HardwareBus`:
  - Live-Session-Banner (aktive App / Views / Quick-Jump zu Debugger, Anzeige & BLE Studio)
  - Kamera (virtuelles Testbild, QR-Code-Generator, Einzelbild/Ordner-Feed, Host-Kamera via OpenCV, Vorschau)
  - Wi-Fi & mDNS/NSD (AP-Verwaltung, Host-WLAN-Scan via netsh, aktive WifiInfo, NSD-Services)
  - GPS / Routen, Multi-Sensoren & NFC NDEF-Tag-Injektion
  - Generische Regel-Engine (live gekoppelt mit BLE Studio), JSONL-Recorder/Replayer & Event-Bus
"""
from __future__ import annotations

import os
import threading
import tkinter as tk
from tkinter import filedialog, ttk
from typing import Any, Optional

from core.hw.bus import HW_MODES, get_global_hw_bus
from core.hw.camera_provider import CAMERA_SOURCES, enumerate_host_cameras
from core.hw.location_sensors_provider import CITY_PRESETS, SENSOR_TYPES
from core.hw.media_provider import AUDIO_SOURCES
from core.hw.rules import HardwareRule
from core.hw.snapshot_manager import AppSnapshotManager
from core.hw.system_events_provider import COMMON_PERMISSIONS
from core.hw.wifi_provider import scan_host_wifi

try:
    from ui.widgets.tooltip import add_tooltip
except Exception:  # pragma: no cover
    def add_tooltip(*_a, **_kw):
        return None


def _pack_tree_with_scroll(parent, tree: ttk.Treeview) -> None:
    box = ttk.Frame(parent)
    box.pack(fill="both", expand=True, padx=6, pady=4)
    sb = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    tree.pack(in_=box, side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")


class DevicePanelTab(ttk.Frame):
    """Zentrales Geräte-Panel für Kamera, Wi-Fi/mDNS, GPS/Sensoren/NFC sowie Regeln & Replay."""

    def __init__(self, master, app=None, hw_bus=None):
        super().__init__(master)
        self.app = app
        self.bus = hw_bus if hw_bus is not None else get_global_hw_bus()
        self._photo_ref = None
        self._wifi_scan_busy = False
        self._last_pkg: str = ""
        self._build_ui()
        self.bus.subscribe(self._on_bus_event)
        self.bus.rules.subscribe(lambda: self._safe_after(self.refresh_rules))
        self.refresh_all()

    def _safe_after(self, fn) -> None:
        try:
            if self.winfo_exists():
                self.after(0, fn)
        except Exception:
            pass

    def _on_bus_event(self, ev) -> None:
        self._safe_after(lambda e=ev: (self._append_event_row(e), self._update_session_banner()))

    def _select_tab(self, attr_name: str) -> None:
        nb = getattr(self.app, "notebook", None)
        tab = getattr(self.app, attr_name, None)
        if nb is not None and tab is not None:
            try:
                nb.select(tab)
            except Exception:
                pass

    def _set_feedback(self, msg: str) -> None:
        if hasattr(self, "lbl_feedback"):
            try:
                self.lbl_feedback.config(text=msg)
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
        vt = getattr(st, "view_tree", None) if st is not None else None
        vcnt = len(vt.nodes()) if (vt is not None and getattr(vt, "root", None) is not None) else 0
        app_root = getattr(st, "app_root", "") if st is not None else ""
        pkg = self._last_pkg or (os.path.basename(os.path.dirname(app_root)) if "base_unpacked" in app_root else os.path.basename(app_root))
        if st is not None:
            txt = f"🟢 Aktive App-Session: {pkg or 'Simulator'} · {vcnt} Views"
        else:
            txt = "⚪ Keine aktive App-Session (Änderungen greifen sofort beim nächsten App-Start)"
        try:
            lbl.config(text=txt)
        except Exception:
            pass

    def _build_ui(self) -> None:
        pad = {"padx": 6, "pady": 4}
        top = ttk.Frame(self)
        top.pack(fill="x", padx=6, pady=(6, 2))
        ttk.Label(top, text="📡 Geräte-Panel", font=("Segoe UI", 10, "bold")).pack(side="left")
        self.lbl_session = ttk.Label(top, text="")
        self.lbl_session.pack(side="left", padx=12)

        b_ref = ttk.Button(top, text="🔄 Aktualisieren", command=self.refresh_all)
        b_ref.pack(side="right", padx=2)
        b_ble = ttk.Button(top, text="🔵 BLE Studio", command=lambda: self._select_tab("bluetooth_studio_tab"))
        b_ble.pack(side="right", padx=2)
        b_disp = ttk.Button(top, text="📺 Anzeige", command=lambda: self._select_tab("display_tab"))
        b_disp.pack(side="right", padx=2)
        b_dbg = ttk.Button(top, text="🐞 Debugger", command=lambda: self._select_tab("debugger_tab"))
        b_dbg.pack(side="right", padx=2)
        add_tooltip(b_ble, "Wechselt direkt ins Bluetooth Studio (GATT-Explorer & BLE-Debugger).")
        add_tooltip(b_disp, "Wechselt direkt zur Handy-Anzeige.")
        add_tooltip(b_dbg, "Wechselt direkt zum Smali-/Native-Debugger.")

        self.sub_nb = ttk.Notebook(self)
        self.sub_nb.pack(fill="both", expand=True, **pad)

        self.tab_cam = ttk.Frame(self.sub_nb)
        self.tab_wifi = ttk.Frame(self.sub_nb)
        self.tab_loc = ttk.Frame(self.sub_nb)
        self.tab_media = ttk.Frame(self.sub_nb)
        self.tab_sys = ttk.Frame(self.sub_nb)
        self.tab_rules = ttk.Frame(self.sub_nb)

        self.sub_nb.add(self.tab_cam, text="📷 Kamera")
        self.sub_nb.add(self.tab_wifi, text="📶 Wi-Fi & mDNS")
        self.sub_nb.add(self.tab_loc, text="🛰️ GPS / Sensoren / NFC")
        self.sub_nb.add(self.tab_media, text="🎙️ Audio & Media")
        self.sub_nb.add(self.tab_sys, text="⚡ System & Snapshots")
        self.sub_nb.add(self.tab_rules, text="⚙️ Regeln & Replay")

        self._build_camera_tab()
        self._build_wifi_tab()
        self._build_loc_sensors_nfc_tab()
        self._build_media_tab()
        self._build_system_snapshots_tab()
        self._build_rules_replay_tab()

        foot = ttk.Frame(self)
        foot.pack(fill="x", padx=8, pady=(0, 4))
        self.lbl_feedback = ttk.Label(foot, text="Bereit · Alle Änderungen wirken direkt auf den geteilten Hardware-Bus.")
        self.lbl_feedback.pack(side="left")

    # ------------------------------------------------------------------ #
    # 1) Kamera
    # ------------------------------------------------------------------ #
    def _build_camera_tab(self) -> None:
        cam = self.bus.camera
        row1 = ttk.LabelFrame(self.tab_cam, text="Kamera-Quelle & Live-Feed")
        row1.pack(fill="x", padx=8, pady=6)

        f_top = ttk.Frame(row1)
        f_top.pack(fill="x", padx=6, pady=4)
        ttk.Label(f_top, text="Quelle:").pack(side="left")
        self.var_cam_source = tk.StringVar(value=getattr(cam, "source", "virtual_pattern"))
        self.cmb_cam_source = ttk.Combobox(
            f_top, textvariable=self.var_cam_source, values=CAMERA_SOURCES, state="readonly", width=18
        )
        self.cmb_cam_source.pack(side="left", padx=4)
        b_src = ttk.Button(f_top, text="Quelle aktivieren", command=self._apply_cam_source)
        b_src.pack(side="left", padx=4)
        b_prev = ttk.Button(f_top, text="📷 Vorschau", command=self.refresh_camera_preview)
        b_prev.pack(side="left", padx=4)
        b_push = ttk.Button(f_top, text="▶ Frame an aktive App senden", command=self._push_cam_frame)
        b_push.pack(side="left", padx=4)
        add_tooltip(b_push, "Rendert den aktuellen Kamera-Frame direkt in SurfaceView/TextureView/PreviewView der laufenden App und aktualisiert die Anzeige.")

        f_qr = ttk.Frame(row1)
        f_qr.pack(fill="x", padx=6, pady=3)
        ttk.Label(f_qr, text="QR-Inhalt:", width=14).pack(side="left")
        self.var_qr_text = tk.StringVar(value=getattr(cam, "qr_text", "https://glassbox.local/qr"))
        ttk.Entry(f_qr, textvariable=self.var_qr_text, width=48).pack(side="left", padx=4, fill="x", expand=True)
        ttk.Button(f_qr, text="QR setzen", command=self._apply_qr).pack(side="left", padx=4)

        f_feed = ttk.Frame(row1)
        f_feed.pack(fill="x", padx=6, pady=3)
        ttk.Label(f_feed, text="Datei / Ordner:", width=14).pack(side="left")
        self.var_feed_path = tk.StringVar(value=getattr(cam, "feed_path", ""))
        ttk.Entry(f_feed, textvariable=self.var_feed_path, width=42).pack(side="left", padx=4, fill="x", expand=True)
        ttk.Button(f_feed, text="Datei…", command=self._browse_feed_file).pack(side="left", padx=2)
        ttk.Button(f_feed, text="Ordner…", command=self._browse_feed_dir).pack(side="left", padx=2)
        ttk.Button(f_feed, text="Feed laden", command=self._apply_feed).pack(side="left", padx=4)

        f_host = ttk.Frame(row1)
        f_host.pack(fill="x", padx=6, pady=3)
        ttk.Label(f_host, text="Host-Kamera:", width=14).pack(side="left")
        self.var_host_cam = tk.StringVar(value="0")
        self.cmb_host_cams = ttk.Combobox(f_host, textvariable=self.var_host_cam, state="readonly", width=26)
        self.cmb_host_cams.pack(side="left", padx=4)
        self.cmb_host_cams.bind("<<ComboboxSelected>>", lambda _e: self._sync_host_cam_index())
        ttk.Button(f_host, text="🔍 Suchen", command=self._refresh_host_cams).pack(side="left", padx=2)
        cv_txt = "✅ OpenCV (cv2) verfügbar" if (cam and cam.is_host_cv2_available()) else "⚠ OpenCV (cv2) fehlt — virtueller Fallback aktiv"
        self.lbl_cv2 = ttk.Label(f_host, text=cv_txt)
        self.lbl_cv2.pack(side="left", padx=8)

        prev_box = ttk.LabelFrame(self.tab_cam, text="Kamera-Vorschau (320×240)")
        prev_box.pack(fill="both", expand=True, padx=8, pady=6)
        self.lbl_cam_preview = ttk.Label(prev_box, text="Keine Vorschau gerendert", anchor="center")
        self.lbl_cam_preview.pack(fill="both", expand=True, padx=8, pady=8)

    def _sync_host_cam_index(self) -> int:
        raw = (self.var_host_cam.get() or "0").split(":")[0].strip()
        try:
            idx = max(0, int(raw))
        except ValueError:
            idx = 0
        if self.bus.camera:
            self.bus.camera.host_camera_index = idx
        return idx

    def _apply_cam_source(self) -> None:
        if self.bus.camera:
            idx = self._sync_host_cam_index()
            self.bus.camera.set_source(self.var_cam_source.get())
            self.refresh_camera_preview()
            self._set_feedback(f"✅ Kamera-Quelle: {self.bus.camera.source} (Host-Index {idx})")

    def _apply_qr(self) -> None:
        if self.bus.camera:
            self.bus.camera.set_qr_text(self.var_qr_text.get())
            self.bus.camera.set_source("qr_generator")
            self.var_cam_source.set("qr_generator")
            self.refresh_camera_preview()
            self._set_feedback(f"✅ QR-Quelle aktiv: {self.var_qr_text.get()[:48]}")

    def _browse_feed_file(self) -> None:
        path = filedialog.askopenfilename(title="Kamera-Bild auswählen", filetypes=[("Bilder", "*.png *.jpg *.jpeg *.bmp *.webp"), ("Alle", "*.*")])
        if path:
            self.var_feed_path.set(path)
            self._apply_feed()

    def _browse_feed_dir(self) -> None:
        path = filedialog.askdirectory(title="Kamera-Feed-Ordner auswählen")
        if path:
            self.var_feed_path.set(path)
            self._apply_feed()

    def _apply_feed(self) -> None:
        if self.bus.camera:
            cnt = self.bus.camera.set_feed_path(self.var_feed_path.get().strip())
            if cnt > 0:
                self.var_cam_source.set("file_feed")
                self.refresh_camera_preview()
            self._set_feedback(f"✅ Bild-Feed geladen: {cnt} Datei(en)")

    def _refresh_host_cams(self) -> None:
        cams = enumerate_host_cameras()
        vals = [f"{c['index']}: {c['name']}" for c in cams] if cams else ["(keine Host-Kamera gefunden)"]
        self.cmb_host_cams["values"] = vals
        if vals:
            self.cmb_host_cams.current(0)
            self._sync_host_cam_index()

    def _push_cam_frame(self) -> None:
        if self.bus.camera:
            self._sync_host_cam_index()
            self.bus.camera.set_source(self.var_cam_source.get())
            self.bus.camera.push_frame_to_active_view()
            self.refresh_camera_preview()
            self._refresh_active_displays()
            tgt = self.bus.camera.last_push_target or "ViewTree-Framebuffer"
            self._set_feedback(f"✅ Kamera-Frame an aktive App gesendet ({tgt})")

    def refresh_camera_preview(self) -> None:
        if not self.bus.camera:
            return
        try:
            from PIL import ImageTk

            im = self.bus.camera.capture_image("0", 320, 240)
            self._photo_ref = ImageTk.PhotoImage(im)
            self.lbl_cam_preview.configure(image=self._photo_ref, text="")
        except Exception as exc:
            self.lbl_cam_preview.configure(image="", text=f"Vorschau-Hinweis: {exc}")

    # ------------------------------------------------------------------ #
    # 2) Wi-Fi & mDNS
    # ------------------------------------------------------------------ #
    def _build_wifi_tab(self) -> None:
        top = ttk.Frame(self.tab_wifi)
        top.pack(fill="x", padx=8, pady=6)
        ttk.Label(top, text="Wi-Fi Modus:").pack(side="left")
        self.var_wifi_mode = tk.StringVar(value=self.bus.get_mode("wifi"))
        cb = ttk.Combobox(top, textvariable=self.var_wifi_mode, values=HW_MODES, state="readonly", width=12)
        cb.pack(side="left", padx=4)
        cb.bind("<<ComboboxSelected>>", lambda _e: self.bus.set_mode("wifi", self.var_wifi_mode.get()))
        b_scan = ttk.Button(top, text="🔍 Host-WLAN scannen (netsh)", command=self._scan_host_wifi)
        b_scan.pack(side="left", padx=4)
        add_tooltip(b_scan, "Scannt reale WLANs auf Windows im Hintergrund-Thread via `netsh wlan show networks mode=bssid`.")
        self.btn_wifi_toggle = ttk.Button(top, text="Wi-Fi An/Aus", command=self._toggle_wifi_enabled)
        self.btn_wifi_toggle.pack(side="left", padx=4)
        self.lbl_wifi_conn = ttk.Label(top, text="")
        self.lbl_wifi_conn.pack(side="left", padx=8)

        fr_ap = ttk.LabelFrame(self.tab_wifi, text="Sichtbare Access Points")
        fr_ap.pack(fill="both", expand=True, padx=8, pady=4)
        cols = ("ssid", "bssid", "level", "freq", "caps")
        self.tree_wifi = ttk.Treeview(fr_ap, columns=cols, show="headings", height=6)
        for c, h, w in (("ssid", "SSID", 180), ("bssid", "BSSID", 140), ("level", "RSSI", 65), ("freq", "MHz", 65), ("caps", "Sicherheit", 210)):
            self.tree_wifi.heading(c, text=h)
            self.tree_wifi.column(c, width=w)
        _pack_tree_with_scroll(fr_ap, self.tree_wifi)

        f_add = ttk.Frame(fr_ap)
        f_add.pack(fill="x", padx=6, pady=4)
        self.var_ap_ssid = tk.StringVar(value="Test-Lab-5G")
        self.var_ap_bssid = tk.StringVar(value="02:aa:bb:cc:dd:10")
        self.var_ap_rssi = tk.StringVar(value="-48")
        self.var_ap_freq = tk.StringVar(value="5180")
        ttk.Entry(f_add, textvariable=self.var_ap_ssid, width=18).pack(side="left", padx=2)
        ttk.Entry(f_add, textvariable=self.var_ap_bssid, width=17).pack(side="left", padx=2)
        ttk.Entry(f_add, textvariable=self.var_ap_rssi, width=6).pack(side="left", padx=2)
        ttk.Entry(f_add, textvariable=self.var_ap_freq, width=7).pack(side="left", padx=2)
        ttk.Button(f_add, text="+ AP", command=self._add_ap).pack(side="left", padx=3)
        ttk.Button(f_add, text="Verbinden", command=self._connect_ap).pack(side="left", padx=3)
        ttk.Button(f_add, text="Löschen", command=self._del_ap).pack(side="left", padx=3)

        fr_nsd = ttk.LabelFrame(self.tab_wifi, text="mDNS / NSD Dienste")
        fr_nsd.pack(fill="both", expand=True, padx=8, pady=4)
        self.tree_nsd = ttk.Treeview(fr_nsd, columns=("name", "type", "host", "port"), show="headings", height=4)
        for c, h, w in (("name", "Dienstname", 190), ("type", "Typ", 130), ("host", "Host/IP", 140), ("port", "Port", 70)):
            self.tree_nsd.heading(c, text=h)
            self.tree_nsd.column(c, width=w)
        _pack_tree_with_scroll(fr_nsd, self.tree_nsd)

        f_nsd = ttk.Frame(fr_nsd)
        f_nsd.pack(fill="x", padx=6, pady=4)
        self.var_nsd_name = tk.StringVar(value="CamService")
        self.var_nsd_type = tk.StringVar(value="_http._tcp.")
        self.var_nsd_host = tk.StringVar(value="192.168.1.55")
        self.var_nsd_port = tk.StringVar(value="8080")
        ttk.Entry(f_nsd, textvariable=self.var_nsd_name, width=16).pack(side="left", padx=2)
        ttk.Entry(f_nsd, textvariable=self.var_nsd_type, width=14).pack(side="left", padx=2)
        ttk.Entry(f_nsd, textvariable=self.var_nsd_host, width=15).pack(side="left", padx=2)
        ttk.Entry(f_nsd, textvariable=self.var_nsd_port, width=7).pack(side="left", padx=2)
        ttk.Button(f_nsd, text="+ NSD", command=self._add_nsd).pack(side="left", padx=3)
        ttk.Button(f_nsd, text="NSD löschen", command=self._del_nsd).pack(side="left", padx=3)

    def _toggle_wifi_enabled(self) -> None:
        if self.bus.wifi:
            self.bus.wifi.enabled = not self.bus.wifi.enabled
            self.refresh_wifi()
            self._set_feedback(f"✅ Wi-Fi {'eingeschaltet' if self.bus.wifi.enabled else 'ausgeschaltet'}")

    def _scan_host_wifi(self) -> None:
        if self._wifi_scan_busy:
            return
        self._wifi_scan_busy = True
        self._set_feedback("🔍 Host-WLAN-Scan läuft…")

        def _worker():
            found = 0
            try:
                aps = scan_host_wifi()
                found = len(aps)
                if aps and self.bus.wifi:
                    self.bus.wifi.aps = aps
                    self.bus.emit("wifi", "in", "host_scan", "netsh", aps)
            finally:
                self._wifi_scan_busy = False
                self._safe_after(lambda f=found: (self.refresh_wifi(), self._set_feedback(f"✅ Host-WLAN-Scan: {f} AP(s) gefunden")))

        threading.Thread(target=_worker, daemon=True).start()

    def _add_ap(self) -> None:
        if not self.bus.wifi:
            return
        self.bus.wifi.add_ap(
            self.var_ap_ssid.get().strip(),
            self.var_ap_bssid.get().strip(),
            "[WPA2-PSK-CCMP][ESS]",
            int(self.var_ap_rssi.get() or -50),
            int(self.var_ap_freq.get() or 2437),
        )
        self.refresh_wifi()
        self._set_feedback(f"✅ AP '{self.var_ap_ssid.get().strip()}' hinzugefügt")

    def _connect_ap(self) -> None:
        if not self.bus.wifi:
            return
        sel = self.tree_wifi.selection()
        ssid = self.tree_wifi.item(sel[0], "values")[0] if sel else self.var_ap_ssid.get().strip()
        if ssid:
            self.bus.wifi.connect(str(ssid))
            self.refresh_wifi()
            self._refresh_active_displays()
            self._set_feedback(f"✅ Verbunden mit '{ssid}'")

    def _del_ap(self) -> None:
        if not self.bus.wifi:
            return
        sel = self.tree_wifi.selection()
        if sel:
            ssid = self.tree_wifi.item(sel[0], "values")[0]
            self.bus.wifi.remove_ap(str(ssid))
            self.refresh_wifi()

    def _add_nsd(self) -> None:
        if self.bus.wifi:
            self.bus.wifi.add_nsd_service(
                self.var_nsd_name.get().strip(),
                self.var_nsd_type.get().strip(),
                self.var_nsd_host.get().strip(),
                int(self.var_nsd_port.get() or 8080),
            )
            self.refresh_wifi()
            self._set_feedback(f"✅ mDNS-Service '{self.var_nsd_name.get().strip()}' registriert")

    def _del_nsd(self) -> None:
        sel = self.tree_nsd.selection()
        if sel and self.bus.wifi:
            name = self.tree_nsd.item(sel[0], "values")[0]
            self.bus.wifi.remove_nsd_service(str(name))
            self.refresh_wifi()

    def refresh_wifi(self) -> None:
        w = self.bus.wifi
        if w is None:
            return
        self.tree_wifi.delete(*self.tree_wifi.get_children())
        for ap in w.aps:
            self.tree_wifi.insert("", "end", values=(ap.get("ssid", ""), ap.get("bssid", ""), ap.get("level", -50), ap.get("frequency", 2437), ap.get("capabilities", "")))
        self.tree_nsd.delete(*self.tree_nsd.get_children())
        for svc in w.nsd_services:
            self.tree_nsd.insert("", "end", values=(svc.get("name", ""), svc.get("type", ""), svc.get("host", ""), svc.get("port", 8080)))
        conn = w.connection
        state = "EIN" if w.enabled else "AUS"
        self.lbl_wifi_conn.config(text=f"Status: {state} · Verbunden mit '{conn.get('ssid', '-')}' ({conn.get('ip', '-')})")

    # ------------------------------------------------------------------ #
    # 3) GPS / Sensoren / NFC
    # ------------------------------------------------------------------ #
    def _build_loc_sensors_nfc_tab(self) -> None:
        ls = self.bus.location_sensors
        g0 = getattr(ls, "gps", {"lat": 48.137154, "lon": 11.576124, "alt": 519.0})

        fr_gps = ttk.LabelFrame(self.tab_loc, text="GPS & Standort-Routen")
        fr_gps.pack(fill="x", padx=8, pady=5)
        r1 = ttk.Frame(fr_gps)
        r1.pack(fill="x", padx=6, pady=4)
        ttk.Label(r1, text="Stadt-Preset:").pack(side="left")
        self.var_city = tk.StringVar(value="München")
        cmb_city = ttk.Combobox(r1, textvariable=self.var_city, values=list(CITY_PRESETS.keys()), state="readonly", width=15)
        cmb_city.pack(side="left", padx=4)
        cmb_city.bind("<<ComboboxSelected>>", lambda _e: self._apply_city_preset())
        self.var_lat = tk.StringVar(value=str(g0["lat"]))
        self.var_lon = tk.StringVar(value=str(g0["lon"]))
        self.var_alt = tk.StringVar(value=str(g0["alt"]))
        ttk.Label(r1, text="Lat:").pack(side="left", padx=(6, 2))
        ttk.Entry(r1, textvariable=self.var_lat, width=11).pack(side="left")
        ttk.Label(r1, text="Lon:").pack(side="left", padx=(6, 2))
        ttk.Entry(r1, textvariable=self.var_lon, width=11).pack(side="left")
        ttk.Label(r1, text="Alt:").pack(side="left", padx=(6, 2))
        ttk.Entry(r1, textvariable=self.var_alt, width=7).pack(side="left")
        ttk.Button(r1, text="📍 Position pushen", command=self._push_gps).pack(side="left", padx=6)

        r2 = ttk.Frame(fr_gps)
        r2.pack(fill="x", padx=6, pady=4)
        ttk.Label(r2, text="Route (lat,lon pro Zeile):").pack(side="left")
        self.txt_route = tk.Text(r2, height=3, width=42)
        self.txt_route.insert("1.0", "48.137154,11.576124\n52.520008,13.404954\n50.110924,8.682127")
        self.txt_route.pack(side="left", padx=4, fill="x", expand=True)
        btns_r = ttk.Frame(r2)
        btns_r.pack(side="left", padx=4)
        ttk.Button(btns_r, text="Route laden", command=self._load_route).pack(fill="x", pady=1)
        ttk.Button(btns_r, text="▶ Nächster Punkt", command=self._step_route).pack(fill="x", pady=1)

        fr_sns = ttk.LabelFrame(self.tab_loc, text="Multi-Sensor-Dispatcher (SensorEventListener)")
        fr_sns.pack(fill="x", padx=8, pady=5)
        r_s = ttk.Frame(fr_sns)
        r_s.pack(fill="x", padx=6, pady=4)
        sensor_keys = [spec[0] for spec in SENSOR_TYPES.values()]
        self.var_sensor_key = tk.StringVar(value=sensor_keys[0])
        ttk.Label(r_s, text="Sensor:").pack(side="left")
        ttk.Combobox(r_s, textvariable=self.var_sensor_key, values=sensor_keys, state="readonly", width=16).pack(side="left", padx=4)
        self.var_s_x = tk.StringVar(value="0.0")
        self.var_s_y = tk.StringVar(value="9.81")
        self.var_s_z = tk.StringVar(value="0.0")
        for lbl, v in (("X:", self.var_s_x), ("Y:", self.var_s_y), ("Z:", self.var_s_z)):
            ttk.Label(r_s, text=lbl).pack(side="left", padx=(6, 1))
            ttk.Entry(r_s, textvariable=v, width=7).pack(side="left")
        ttk.Button(r_s, text="📊 Sensor-Event pushen", command=self._push_sensor).pack(side="left", padx=6)

        fr_nfc = ttk.LabelFrame(self.tab_loc, text="NFC / NDEF Tag-Injektor")
        fr_nfc.pack(fill="x", padx=8, pady=5)
        r_n = ttk.Frame(fr_nfc)
        r_n.pack(fill="x", padx=6, pady=4)
        self.var_nfc_uid = tk.StringVar(value="04AABBCCDD")
        self.var_nfc_text = tk.StringVar(value="glassbox://tag-demo")
        self.var_nfc_uri = tk.StringVar(value="")
        ttk.Label(r_n, text="UID (Hex):").pack(side="left")
        ttk.Entry(r_n, textvariable=self.var_nfc_uid, width=14).pack(side="left", padx=4)
        ttk.Label(r_n, text="NDEF-Text:").pack(side="left")
        ttk.Entry(r_n, textvariable=self.var_nfc_text, width=22).pack(side="left", padx=4)
        ttk.Label(r_n, text="URI:").pack(side="left")
        ttk.Entry(r_n, textvariable=self.var_nfc_uri, width=20).pack(side="left", padx=4)
        ttk.Button(r_n, text="🏷️ Tag injizieren", command=self._inject_nfc).pack(side="left", padx=6)

    def _apply_city_preset(self) -> None:
        if not self.bus.location_sensors:
            return
        g = self.bus.location_sensors.set_preset(self.var_city.get())
        self.var_lat.set(str(g["lat"]))
        self.var_lon.set(str(g["lon"]))
        self.var_alt.set(str(g["alt"]))
        self._refresh_active_displays()
        self._set_feedback(f"📍 Preset {self.var_city.get()} ({g['lat']:.4f}, {g['lon']:.4f}) gepusht")

    def _push_gps(self) -> None:
        if self.bus.location_sensors:
            lat = float(self.var_lat.get() or 48.137154)
            lon = float(self.var_lon.get() or 11.576124)
            alt = float(self.var_alt.get() or 519.0)
            self.bus.location_sensors.push_location(lat, lon, alt)
            self._refresh_active_displays()
            self._set_feedback(f"📍 GPS gepusht: {lat:.5f}, {lon:.5f}")

    def _load_route(self) -> None:
        if not self.bus.location_sensors:
            return
        raw = self.txt_route.get("1.0", "end").strip().splitlines()
        wps = []
        for line in raw:
            parts = [p.strip() for p in line.split(",") if p.strip()]
            if len(parts) >= 2:
                try:
                    wps.append({"lat": float(parts[0]), "lon": float(parts[1]), "alt": float(parts[2]) if len(parts) > 2 else 50.0})
                except ValueError:
                    pass
        cnt = self.bus.location_sensors.set_route(wps)
        self._set_feedback(f"✅ GPS-Route geladen: {cnt} Wegpunkt(e)")

    def _step_route(self) -> None:
        if not self.bus.location_sensors:
            return
        if not self.bus.location_sensors.route:
            self._load_route()
        wp = self.bus.location_sensors.step_route()
        if wp:
            self.var_lat.set(str(wp["lat"]))
            self.var_lon.set(str(wp["lon"]))
            self.var_alt.set(str(wp["alt"]))
            self._refresh_active_displays()
            self._set_feedback(f"▶ Routen-Punkt: {wp['lat']:.5f}, {wp['lon']:.5f}")

    def _push_sensor(self) -> None:
        if self.bus.location_sensors:
            vals = [float(self.var_s_x.get() or 0.0), float(self.var_s_y.get() or 0.0), float(self.var_s_z.get() or 0.0)]
            hits = self.bus.location_sensors.push_sensor_event(self.var_sensor_key.get(), vals)
            self._refresh_active_displays()
            self._set_feedback(f"📊 Sensor '{self.var_sensor_key.get()}' -> {hits} Listener benachrichtigt")

    def _inject_nfc(self) -> None:
        if self.bus.location_sensors:
            cnt = self.bus.location_sensors.inject_nfc_tag(
                self.var_nfc_uid.get().strip(),
                self.var_nfc_text.get().strip(),
                self.var_nfc_uri.get().strip() or None,
            )
            self._refresh_active_displays()
            self._set_feedback(f"🏷️ NFC-Tag {self.var_nfc_uid.get().strip()} injiziert ({cnt} Zustellungen)")

    # ------------------------------------------------------------------ #
    # 4) Regeln, Recorder/Replay & Event-Bus
    # ------------------------------------------------------------------ #
    def _build_rules_replay_tab(self) -> None:
        fr_rec = ttk.LabelFrame(self.tab_rules, text="Session-Aufnahme & JSONL-Replay")
        fr_rec.pack(fill="x", padx=8, pady=4)
        r1 = ttk.Frame(fr_rec)
        r1.pack(fill="x", padx=6, pady=4)
        ttk.Button(r1, text="⏺ Aufnahme Start", command=self._rec_start).pack(side="left", padx=2)
        ttk.Button(r1, text="⏹ Stopp", command=self._rec_stop).pack(side="left", padx=2)
        ttk.Button(r1, text="💾 Speichern…", command=self._rec_save).pack(side="left", padx=2)
        ttk.Button(r1, text="📂 Laden & Replay", command=self._rec_load).pack(side="left", padx=2)
        self.lbl_rec_status = ttk.Label(r1, text="Bereit")
        self.lbl_rec_status.pack(side="left", padx=10)

        fr_rule = ttk.LabelFrame(self.tab_rules, text="Generische Hardware-Regel-Engine")
        fr_rule.pack(fill="both", expand=True, padx=8, pady=4)
        rf = ttk.Frame(fr_rule)
        rf.pack(fill="x", padx=6, pady=3)
        self.var_r_name = tk.StringVar(value="Regel")
        self.var_r_sub = tk.StringVar(value="ble")
        self.var_r_op = tk.StringVar(value="*")
        self.var_r_tgt = tk.StringVar(value="*")
        self.var_r_act = tk.StringVar(value="override")
        self.var_r_pay = tk.StringVar(value="4f4b")
        ttk.Entry(rf, textvariable=self.var_r_name, width=12).pack(side="left", padx=2)
        ttk.Combobox(rf, textvariable=self.var_r_sub, values=("*", "ble", "camera", "wifi", "location_sensors"), state="readonly", width=13).pack(side="left", padx=2)
        ttk.Entry(rf, textvariable=self.var_r_op, width=8).pack(side="left", padx=2)
        ttk.Entry(rf, textvariable=self.var_r_tgt, width=12).pack(side="left", padx=2)
        ttk.Combobox(rf, textvariable=self.var_r_act, values=("override", "inject", "modify", "error", "log"), state="readonly", width=9).pack(side="left", padx=2)
        ttk.Entry(rf, textvariable=self.var_r_pay, width=18).pack(side="left", padx=2, fill="x", expand=True)
        ttk.Button(rf, text="+ Regel", command=self._add_rule).pack(side="left", padx=3)
        ttk.Button(rf, text="An/Aus", command=self._toggle_rule).pack(side="left", padx=2)
        ttk.Button(rf, text="Löschen", command=self._del_rule).pack(side="left", padx=2)
        ttk.Button(rf, text="JSON Speichern", command=self._save_rules).pack(side="left", padx=2)
        ttk.Button(rf, text="JSON Laden", command=self._load_rules).pack(side="left", padx=2)

        self.tree_rules = ttk.Treeview(
            fr_rule, columns=("id", "enabled", "name", "sub", "op", "target", "action", "payload", "hits"), show="headings", height=5
        )
        for c, h, w in (
            ("id", "ID", 65), ("enabled", "Aktiv", 45), ("name", "Name", 110), ("sub", "Subsystem", 95),
            ("op", "Op", 70), ("target", "Target", 110), ("action", "Aktion", 70), ("payload", "Payload", 150), ("hits", "Hits", 45),
        ):
            self.tree_rules.heading(c, text=h)
            self.tree_rules.column(c, width=w)
        _pack_tree_with_scroll(fr_rule, self.tree_rules)

        fr_log = ttk.LabelFrame(self.tab_rules, text="Live Hardware-Bus Event-Log")
        fr_log.pack(fill="both", expand=True, padx=8, pady=4)
        self.tree_events = ttk.Treeview(
            fr_log, columns=("sub", "dir", "op", "target", "payload", "rule"), show="headings", height=6
        )
        for c, h, w in (("sub", "Subsystem", 95), ("dir", "Richtung", 75), ("op", "Op", 90), ("target", "Target", 130), ("payload", "Payload", 230), ("rule", "Regel", 100)):
            self.tree_events.heading(c, text=h)
            self.tree_events.column(c, width=w)
        _pack_tree_with_scroll(fr_log, self.tree_events)
        ttk.Button(fr_log, text="Event-Log leeren", command=lambda: self.tree_events.delete(*self.tree_events.get_children())).pack(anchor="e", padx=6, pady=(0, 4))

    def _rec_start(self) -> None:
        self.bus.recorder.start(clear=True)
        self.lbl_rec_status.config(text="⏺ Aufnahme läuft…")

    def _rec_stop(self) -> None:
        cnt = self.bus.recorder.stop()
        self.lbl_rec_status.config(text=f"⏹ Gestoppt ({cnt} Events)")

    def _rec_save(self) -> None:
        path = filedialog.asksaveasfilename(title="Hardware-Session speichern", defaultextension=".jsonl", filetypes=[("JSONL", "*.jsonl")])
        if path:
            cnt = self.bus.recorder.save_jsonl(path)
            self.lbl_rec_status.config(text=f"💾 {cnt} Events gespeichert")

    def _rec_load(self) -> None:
        path = filedialog.askopenfilename(title="Hardware-Session laden", filetypes=[("JSONL", "*.jsonl")])
        if path:
            cnt = self.bus.replayer.load_jsonl(path)
            for s in ("ble", "camera", "wifi", "location_sensors"):
                self.bus.set_mode(s, "replay")
            self.lbl_rec_status.config(text=f"▶ Replay aktiv ({cnt} Einträge)")

    def _add_rule(self) -> None:
        self.bus.rules.add(HardwareRule(
            name=self.var_r_name.get().strip() or "Regel",
            subsystem=self.var_r_sub.get(),
            op=self.var_r_op.get().strip() or "*",
            target_pattern=self.var_r_tgt.get().strip() or "*",
            action=self.var_r_act.get(),
            response_payload=self.var_r_pay.get(),
        ))
        self.refresh_rules()
        self._set_feedback(f"✅ Regel '{self.var_r_name.get().strip()}' hinzugefügt")

    def _toggle_rule(self) -> None:
        sel = self.tree_rules.selection()
        if not sel:
            return
        rid = self.tree_rules.item(sel[0], "values")[0]
        for r in self.bus.rules.list_rules():
            if r.id == rid:
                r.enabled = not r.enabled
                break
        self.refresh_rules()

    def _del_rule(self) -> None:
        sel = self.tree_rules.selection()
        if sel:
            rid = self.tree_rules.item(sel[0], "values")[0]
            self.bus.rules.remove(str(rid))
            self.refresh_rules()

    def _save_rules(self) -> None:
        path = filedialog.asksaveasfilename(title="Regeln speichern", defaultextension=".json", filetypes=[("JSON", "*.json")])
        if path:
            self.bus.rules.save_json(path)

    def _load_rules(self) -> None:
        path = filedialog.askopenfilename(title="Regeln laden", filetypes=[("JSON", "*.json")])
        if path:
            self.bus.rules.load_json(path)
            self.refresh_rules()

    def refresh_rules(self) -> None:
        self.tree_rules.delete(*self.tree_rules.get_children())
        for r in self.bus.rules.list_rules():
            self.tree_rules.insert("", "end", values=(
                r.id, "✔" if r.enabled else "✖", r.name, r.subsystem, r.op, r.target_pattern, r.action, r.response_payload, r.hits
            ))

    def _append_event_row(self, ev) -> None:
        children = self.tree_events.get_children()
        if len(children) > 250:
            self.tree_events.delete(children[0])
        self.tree_events.insert("", "end", values=(
            getattr(ev, "subsystem", ""),
            getattr(ev, "direction", ""),
            getattr(ev, "op", ""),
            getattr(ev, "target", ""),
            str(getattr(ev, "payload_preview", ""))[:120],
            getattr(ev, "rule_hit", ""),
        ))

    # ------------------------------------------------------------------ #
    # 5) Audio & Media (AudioRecord, AudioTrack, MediaCodec, CameraX)
    # ------------------------------------------------------------------ #
    def _build_media_tab(self) -> None:
        media = self.bus.media
        fr = ttk.LabelFrame(self.tab_media, text="Mikrofon-Quelle (AudioRecord) & Media")
        fr.pack(fill="x", padx=8, pady=6)

        r1 = ttk.Frame(fr)
        r1.pack(fill="x", padx=6, pady=4)
        self.var_audio_src = tk.StringVar(value=getattr(media, "audio_source", "sine_tone") if media else "sine_tone")
        self.var_tone_hz = tk.StringVar(value=str(getattr(media, "tone_freq_hz", 440.0) if media else 440.0))
        self.var_wav_path = tk.StringVar(value=getattr(media, "wav_path", "") if media else "")

        ttk.Label(r1, text="Quelle:").pack(side="left")
        cb = ttk.Combobox(r1, textvariable=self.var_audio_src, values=list(AUDIO_SOURCES), state="readonly", width=14)
        cb.pack(side="left", padx=4)
        ttk.Label(r1, text="Frequenz (Hz):").pack(side="left", padx=(6, 2))
        ttk.Entry(r1, textvariable=self.var_tone_hz, width=8).pack(side="left")
        b_apply = ttk.Button(r1, text="✔ Übernehmen", command=self._apply_media)
        b_apply.pack(side="left", padx=6)
        b_pcm = ttk.Button(r1, text="▶ Test-PCM lesen", command=self._sample_media_pcm)
        b_pcm.pack(side="left", padx=2)
        b_clr = ttk.Button(r1, text="Audio-Buffer leeren", command=self._clear_media_audio)
        b_clr.pack(side="left", padx=2)
        add_tooltip(b_apply, "Übernimmt Audio-Quelle, Sinus-Frequenz und optionale WAV-Datei in MediaProvider.")
        add_tooltip(b_pcm, "Liest einen kurzen PCM-Testblock (1600 B / 16 kHz) zur Kontrolle aus.")

        r2 = ttk.Frame(fr)
        r2.pack(fill="x", padx=6, pady=4)
        ttk.Label(r2, text="WAV-Pfad:").pack(side="left")
        ttk.Entry(r2, textvariable=self.var_wav_path, width=54).pack(side="left", padx=4, fill="x", expand=True)
        ttk.Button(r2, text="Datei…", command=self._pick_wav_file).pack(side="left", padx=2)

        fr_st = ttk.LabelFrame(self.tab_media, text="MediaRecorder / AudioTrack / MediaCodec / CameraX Status")
        fr_st.pack(fill="both", expand=True, padx=8, pady=4)
        self.lbl_media_status = ttk.Label(fr_st, text="", justify="left", anchor="nw")
        self.lbl_media_status.pack(fill="both", expand=True, padx=8, pady=6)

    def _pick_wav_file(self) -> None:
        path = filedialog.askopenfilename(title="WAV-Audio-Feed wählen", filetypes=[("WAV Audio", "*.wav"), ("Alle", "*.*")])
        if path:
            self.var_wav_path.set(path)
            self._apply_media()

    def _apply_media(self) -> None:
        media = self.bus.media
        if not media:
            return
        media.set_audio_source(self.var_audio_src.get())
        try:
            media.set_tone_freq(float(self.var_tone_hz.get() or 440.0))
        except Exception:
            pass
        wav_p = self.var_wav_path.get().strip()
        if wav_p:
            media.set_wav_path(wav_p)
        self.refresh_media()
        self._set_feedback(f"Audio-Quelle gesetzt: {media.audio_source} ({media.tone_freq_hz:.0f} Hz)")

    def _sample_media_pcm(self) -> None:
        media = self.bus.media
        if not media:
            return
        pcm = media.read_pcm_bytes(1600, 16000)
        self.refresh_media()
        self._set_feedback(f"AudioRecord Test-PCM: {len(pcm)} Bytes gelesen (Head: {pcm[:8].hex()})")

    def _clear_media_audio(self) -> None:
        media = self.bus.media
        if not media:
            return
        media.clear_captured_audio()
        self.refresh_media()
        self._set_feedback("AudioTrack-Capture-Buffer geleert.")

    def refresh_media(self) -> None:
        media = self.bus.media
        if not media or not hasattr(self, "lbl_media_status"):
            return
        try:
            self.var_audio_src.set(media.audio_source)
            self.var_tone_hz.set(str(media.tone_freq_hz))
            self.var_wav_path.set(media.wav_path)
            cx = ", ".join(str(b) for b in media.camerax_bindings[:5]) or "(keine)"
            txt = (
                f"Audio-Quelle: {media.audio_source} · Sinus: {media.tone_freq_hz:.1f} Hz · WAV: {media.wav_path or '-'}\n"
                f"AudioTrack-Capture: {len(media.captured_audio)} Bytes · Letzter RMS: {media.last_output_rms:.4f}\n"
                f"MediaRecorder Aufnahmen: {len(media.recordings)} · MediaCodec Events: {len(media.codec_events)}\n"
                f"CameraX Bindings: {cx}"
            )
            self.lbl_media_status.config(text=txt)
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    # 6) System-Events & App-State Snapshots
    # ------------------------------------------------------------------ #
    def _build_system_snapshots_tab(self) -> None:
        se = self.bus.system_events

        fr_perm = ttk.LabelFrame(self.tab_sys, text="Runtime-Permissions (checkSelfPermission / requestPermissions)")
        fr_perm.pack(fill="x", padx=8, pady=4)
        rp = ttk.Frame(fr_perm)
        rp.pack(fill="x", padx=6, pady=4)
        self.var_perm_name = tk.StringVar(value=COMMON_PERMISSIONS[0])
        ttk.Label(rp, text="Permission:").pack(side="left")
        ttk.Combobox(rp, textvariable=self.var_perm_name, values=list(COMMON_PERMISSIONS), width=38).pack(side="left", padx=4)
        ttk.Button(rp, text="✔ Erlauben", command=lambda: self._set_perm(True)).pack(side="left", padx=2)
        ttk.Button(rp, text="✖ Verweigern", command=lambda: self._set_perm(False)).pack(side="left", padx=2)
        ttk.Button(rp, text="Alle erlauben", command=lambda: self._set_all_perms(True)).pack(side="left", padx=(10, 2))
        ttk.Button(rp, text="Alle verweigern", command=lambda: self._set_all_perms(False)).pack(side="left", padx=2)
        self.lbl_perm_state = ttk.Label(fr_perm, text="", foreground="#444444")
        self.lbl_perm_state.pack(fill="x", padx=8, pady=(0, 4))

        fr_ev = ttk.LabelFrame(self.tab_sys, text="Deeplinks, Broadcasts & FCM Push-Injektor")
        fr_ev.pack(fill="x", padx=8, pady=4)

        rdl = ttk.Frame(fr_ev)
        rdl.pack(fill="x", padx=6, pady=2)
        self.var_dl_uri = tk.StringVar(value="app://open/home")
        ttk.Label(rdl, text="Deeplink-URI:").pack(side="left")
        ttk.Entry(rdl, textvariable=self.var_dl_uri, width=40).pack(side="left", padx=4, fill="x", expand=True)
        ttk.Button(rdl, text="🔗 Deeplink injizieren", command=self._inject_deeplink).pack(side="left", padx=4)

        rbc = ttk.Frame(fr_ev)
        rbc.pack(fill="x", padx=6, pady=2)
        self.var_bc_action = tk.StringVar(value="android.intent.action.BATTERY_LOW")
        ttk.Label(rbc, text="Broadcast-Action:").pack(side="left")
        ttk.Entry(rbc, textvariable=self.var_bc_action, width=37).pack(side="left", padx=4, fill="x", expand=True)
        ttk.Button(rbc, text="📣 Broadcast senden", command=self._inject_broadcast).pack(side="left", padx=4)

        rfcm = ttk.Frame(fr_ev)
        rfcm.pack(fill="x", padx=6, pady=(2, 4))
        self.var_fcm_title = tk.StringVar(value="Test-Push")
        self.var_fcm_body = tk.StringVar(value="Nachricht vom Geräte-Panel")
        ttk.Label(rfcm, text="FCM Titel:").pack(side="left")
        ttk.Entry(rfcm, textvariable=self.var_fcm_title, width=18).pack(side="left", padx=4)
        ttk.Label(rfcm, text="Body:").pack(side="left")
        ttk.Entry(rfcm, textvariable=self.var_fcm_body, width=28).pack(side="left", padx=4, fill="x", expand=True)
        ttk.Button(rfcm, text="🔔 FCM Push", command=self._inject_fcm).pack(side="left", padx=4)

        fr_bill = ttk.LabelFrame(self.tab_sys, text="Play Billing Szenario")
        fr_bill.pack(fill="x", padx=8, pady=4)
        rbi = ttk.Frame(fr_bill)
        rbi.pack(fill="x", padx=6, pady=4)
        cur_pro = bool(se.billing_defaults.get("pro_override", False)) if se else False
        self.var_billing_pro = tk.BooleanVar(value=cur_pro)
        self.var_billing_sku = tk.StringVar(value="pro_lifetime")
        ttk.Checkbutton(rbi, text="Pro-Override aktiv", variable=self.var_billing_pro).pack(side="left")
        ttk.Label(rbi, text="SKU:").pack(side="left", padx=(10, 2))
        ttk.Entry(rbi, textvariable=self.var_billing_sku, width=20).pack(side="left", padx=4)
        ttk.Button(rbi, text="💳 Szenario setzen", command=self._apply_billing).pack(side="left", padx=4)
        ttk.Button(rbi, text="🛒 Kauf auslösen", command=self._trigger_billing_purchase).pack(side="left", padx=2)

        fr_snap = ttk.LabelFrame(self.tab_sys, text="App-State Snapshots (SharedPreferences · SQLite · KeyStore · HW-Bus)")
        fr_snap.pack(fill="both", expand=True, padx=8, pady=4)
        rs = ttk.Frame(fr_snap)
        rs.pack(fill="x", padx=6, pady=4)
        self.var_snap_name = tk.StringVar(value="clean_state")
        ttk.Label(rs, text="Name:").pack(side="left")
        ttk.Entry(rs, textvariable=self.var_snap_name, width=22).pack(side="left", padx=4)
        ttk.Button(rs, text="💾 Sichern", command=self._capture_snapshot).pack(side="left", padx=2)
        ttk.Button(rs, text="♻️ Wiederherstellen", command=self._restore_snapshot).pack(side="left", padx=2)
        ttk.Button(rs, text="🗑️ Löschen", command=self._delete_snapshot).pack(side="left", padx=2)
        ttk.Button(rs, text="🔄 App-State Reset", command=self._reset_app_state).pack(side="right", padx=2)

        sb_box = ttk.Frame(fr_snap)
        sb_box.pack(fill="both", expand=True, padx=6, pady=(0, 4))
        self.lb_snapshots = tk.Listbox(sb_box, height=4)
        sb_snap = ttk.Scrollbar(sb_box, orient="vertical", command=self.lb_snapshots.yview)
        self.lb_snapshots.configure(yscrollcommand=sb_snap.set)
        self.lb_snapshots.pack(side="left", fill="both", expand=True)
        sb_snap.pack(side="right", fill="y")
        self.lb_snapshots.bind("<<ListboxSelect>>", self._on_snap_select)

    def _snap_base_dir(self) -> str:
        app = self.app
        cfg = getattr(app, "cfg", None) if app is not None else None
        if cfg is not None and isinstance(getattr(cfg, "config", None), dict):
            return cfg.config.get("BASE_DIR") or os.getcwd()
        return os.getcwd()

    def _on_snap_select(self, _ev=None) -> None:
        sel = self.lb_snapshots.curselection()
        if sel:
            raw = str(self.lb_snapshots.get(sel[0]))
            name = raw.split(" ", 1)[0].strip()
            if name:
                self.var_snap_name.set(name)

    def _set_perm(self, granted: bool) -> None:
        se = self.bus.system_events
        if not se:
            return
        p = self.var_perm_name.get().strip()
        if p:
            se.set_permission(p, granted)
        self.refresh_system_snapshots()
        self._set_feedback(f"Permission {p}: {'ERLAUBT' if granted else 'VERWEIGERT'}")

    def _set_all_perms(self, granted: bool) -> None:
        se = self.bus.system_events
        if not se:
            return
        se.set_all_permissions(granted)
        self.refresh_system_snapshots()
        self._set_feedback(f"Alle Permissions: {'ERLAUBT' if granted else 'VERWEIGERT'}")

    def _inject_deeplink(self) -> None:
        se = self.bus.system_events
        if not se:
            return
        uri = self.var_dl_uri.get().strip() or "app://open"
        delivered = se.inject_deeplink(uri)
        self._refresh_active_displays()
        self.refresh_system_snapshots()
        self._set_feedback(f"Deeplink injiziert: {uri} (Empfänger={delivered})")

    def _inject_broadcast(self) -> None:
        se = self.bus.system_events
        if not se:
            return
        act = self.var_bc_action.get().strip()
        delivered = se.inject_broadcast(act)
        self._refresh_active_displays()
        self.refresh_system_snapshots()
        self._set_feedback(f"Broadcast gesendet: {act} (Empfänger={delivered})")

    def _inject_fcm(self) -> None:
        se = self.bus.system_events
        if not se:
            return
        t = self.var_fcm_title.get().strip() or "Test-Push"
        b = self.var_fcm_body.get().strip() or ""
        delivered = se.inject_fcm_message(title=t, body=b)
        self._refresh_active_displays()
        self.refresh_system_snapshots()
        self._set_feedback(f"FCM Push injiziert: '{t}' (Empfänger={delivered})")

    def _apply_billing(self) -> None:
        se = self.bus.system_events
        if not se:
            return
        sku = self.var_billing_sku.get().strip()
        prods = [sku] if (sku and self.var_billing_pro.get()) else []
        se.set_billing_scenario(pro_override=bool(self.var_billing_pro.get()), products=prods)
        self.refresh_system_snapshots()
        self._set_feedback(f"Play Billing: pro_override={self.var_billing_pro.get()}")

    def _trigger_billing_purchase(self) -> None:
        se = self.bus.system_events
        if not se:
            return
        sku = self.var_billing_sku.get().strip() or "pro_lifetime"
        delivered = se.trigger_purchase_update(sku)
        self.refresh_system_snapshots()
        self._set_feedback(f"Kauf-Update ausgelöst: {sku} (Listener={delivered})")

    def _capture_snapshot(self) -> None:
        name = self.var_snap_name.get().strip() or "clean_state"
        res = AppSnapshotManager.capture_snapshot(self.bus.active_stubs(), self.bus, name, base_dir=self._snap_base_dir())
        self.refresh_system_snapshots()
        self._set_feedback(f"Snapshot gesichert: {name} (ok={res.get('ok')})")

    def _restore_snapshot(self) -> None:
        name = self.var_snap_name.get().strip() or "clean_state"
        res = AppSnapshotManager.restore_snapshot(self.bus.active_stubs(), self.bus, name, base_dir=self._snap_base_dir())
        self._refresh_active_displays()
        self.refresh_all()
        self._set_feedback(f"Snapshot geladen: {name} (ok={res.get('ok')})")

    def _delete_snapshot(self) -> None:
        name = self.var_snap_name.get().strip()
        if name:
            ok = AppSnapshotManager.delete_snapshot(name, base_dir=self._snap_base_dir())
            self.refresh_system_snapshots()
            self._set_feedback(f"Snapshot gelöscht: {name} (ok={ok})")

    def _reset_app_state(self) -> None:
        res = AppSnapshotManager.reset_app_state(self.bus.active_stubs(), self.bus)
        self._refresh_active_displays()
        self.refresh_all()
        self._set_feedback(f"App-State zurückgesetzt (ok={res.get('ok')})")

    def refresh_system_snapshots(self) -> None:
        se = self.bus.system_events
        if se and hasattr(self, "lbl_perm_state"):
            try:
                cur_p = self.var_perm_name.get().strip()
                granted_cnt = sum(1 for v in se.permissions.values() if v)
                total_cnt = len(se.permissions)
                cur_state = "ERLAUBT" if se.is_granted(cur_p) else "VERWEIGERT"
                self.lbl_perm_state.config(
                    text=f"Aktuell '{cur_p}': {cur_state} · Gesamt erlaubt: {granted_cnt}/{total_cnt} · History: {len(se.history)}"
                )
                self.var_billing_pro.set(bool(se.billing_defaults.get("pro_override", False)))
            except Exception:
                pass
        if hasattr(self, "lb_snapshots"):
            try:
                self.lb_snapshots.delete(0, "end")
                for sn in AppSnapshotManager.list_snapshots(base_dir=self._snap_base_dir()):
                    self.lb_snapshots.insert("end", f"{sn.get('name')} ({sn.get('size', 0)} B)")
            except Exception:
                pass

    def refresh_all(self) -> None:
        self._update_session_banner()
        self.refresh_wifi()
        self.refresh_media()
        self.refresh_system_snapshots()
        self.refresh_rules()
        self._refresh_host_cams()
        self.refresh_camera_preview()
