# -*- coding: utf-8 -*-
"""core.hw.camera_provider — Modulares Kamera-Subsystem (Virtual, QR, File/Folder-Feed, Host-Cam, Replay) & Camera2-Bridge."""
from __future__ import annotations

import hashlib
import io
import os
import threading
from typing import Any, Dict, List, Optional

from PIL import Image, ImageDraw, ImageFont

from core.java.objects import JArray, JObject, JString


CAMERA_SOURCES = ("virtual_pattern", "qr_generator", "file_feed", "host_camera", "replay")


def _cv2_module():
    try:
        import cv2  # type: ignore
        return cv2
    except Exception:
        return None


def enumerate_host_cameras(max_probe: int = 4) -> List[Dict[str, Any]]:
    """Sucht verfuegbare echte Host-Kameras (ueber OpenCV `cv2`, sofern installiert)."""
    cv2 = _cv2_module()
    if cv2 is None:
        return []
    found: List[Dict[str, Any]] = []
    for idx in range(max(1, int(max_probe))):
        cap = None
        try:
            cap = cv2.VideoCapture(idx)
            if cap is not None and cap.isOpened():
                ok, _ = cap.read()
                if ok:
                    found.append({"index": idx, "name": f"Host Camera #{idx}"})
        except Exception:
            pass
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
    return found


def render_qr_matrix_image(payload: str, width: int = 320, height: int = 320) -> Image.Image:
    """Erzeugt deterministisch ein kontrastreiches 2D-QR-/Barcode-Muster inkl. Quiet-Zone."""
    w = max(64, int(width or 320))
    h = max(64, int(height or 320))
    im = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    draw = ImageDraw.Draw(im)
    dim = min(w, h)
    margin = max(12, dim // 10)
    grid = 21
    cell = max(2, (dim - 2 * margin) // grid)
    ox = (w - grid * cell) // 2
    oy = (h - grid * cell) // 2
    digest = hashlib.sha256((payload or "EMPTY").encode("utf-8")).digest()

    def _finder(gx: int, gy: int):
        for dy in range(7):
            for dx in range(7):
                on = (dx in (0, 6) or dy in (0, 6)) or (2 <= dx <= 4 and 2 <= dy <= 4)
                if on:
                    x0, y0 = ox + (gx + dx) * cell, oy + (gy + dy) * cell
                    draw.rectangle([x0, y0, x0 + cell - 1, y0 + cell - 1], fill=(0, 0, 0, 255))

    _finder(0, 0)
    _finder(grid - 7, 0)
    _finder(0, grid - 7)
    bit_i = 0
    for gy in range(grid):
        for gx in range(grid):
            in_tl = gx < 8 and gy < 8
            in_tr = gx >= grid - 8 and gy < 8
            in_bl = gx < 8 and gy >= grid - 8
            if in_tl or in_tr or in_bl:
                continue
            b = digest[(bit_i // 8) % len(digest)]
            if (b >> (bit_i % 8)) & 1:
                x0, y0 = ox + gx * cell, oy + gy * cell
                draw.rectangle([x0, y0, x0 + cell - 1, y0 + cell - 1], fill=(0, 0, 0, 255))
            bit_i += 1
    try:
        font = ImageFont.load_default()
        draw.text((8, max(2, h - 16)), f"QR: {(payload or '')[:36]}", fill=(40, 40, 40, 255), font=font)
    except Exception:
        pass
    return im


def render_test_pattern_image(frame_idx: int, width: int = 320, height: int = 240, label: str = "Virtual Cam") -> Image.Image:
    """Erzeugt ein Testbild mit Farbbalken, Fadenkreuz und Frame-Zaehler."""
    w = max(32, int(width or 320))
    h = max(32, int(height or 240))
    im = Image.new("RGBA", (w, h), (20, 24, 32, 255))
    draw = ImageDraw.Draw(im)
    bars = [
        (235, 235, 235, 255), (235, 235, 40, 255), (40, 235, 235, 255),
        (40, 220, 40, 255), (220, 40, 220, 255), (220, 40, 40, 255), (40, 90, 235, 255),
    ]
    bw = max(1, w // len(bars))
    for i, col in enumerate(bars):
        x0 = i * bw
        x1 = w - 1 if i == len(bars) - 1 else (i + 1) * bw - 1
        draw.rectangle([x0, 0, x1, int(h * 0.68)], fill=col)
    draw.rectangle([0, int(h * 0.68), w - 1, h - 1], fill=(22, 26, 36, 255))
    cx, cy = w // 2, h // 2
    draw.line([(cx - 18, cy), (cx + 18, cy)], fill=(255, 255, 255, 220), width=2)
    draw.line([(cx, cy - 18), (cx, cy + 18)], fill=(255, 255, 255, 220), width=2)
    try:
        draw.text((10, int(h * 0.74)), f"{label}  Frame #{frame_idx}", fill=(220, 235, 255, 255))
    except Exception:
        pass
    return im


class CameraProvider:
    """Modulares Kamera-Backend fuer virtuelle Muster, QR-Codes, Datei-/Ordner-Feeds, echte Webcams & Replay."""

    def __init__(self, bus: Any):
        self.bus = bus
        self._lock = threading.RLock()
        self.source: str = "virtual_pattern"
        self.camera_ids: List[str] = ["0", "1"]
        self.qr_text: str = "https://example.org/pair?code=123456"
        self.feed_path: str = ""
        self._feed_files: List[str] = []
        self._feed_idx: int = 0
        self.host_camera_index: int = 0
        self.frame_counter: int = 0
        self._custom_png: bytes = b""
        self._active_readers: List[Any] = []
        self._last_png: bytes = b""
        self.last_push_target: str = ""

    def is_host_cv2_available(self) -> bool:
        return _cv2_module() is not None

    def set_source(self, source: str) -> None:
        with self._lock:
            self.source = source if source in CAMERA_SOURCES else "virtual_pattern"
        self.bus.emit("camera", "info", "set_source", "0", self.source)

    def set_qr_text(self, text: str) -> None:
        with self._lock:
            self.qr_text = str(text or "")
            if self.source == "virtual_pattern":
                self.source = "qr_generator"
        self.bus.emit("camera", "info", "set_qr", "0", self.qr_text)

    def set_feed_path(self, path: str) -> int:
        p = os.path.abspath(path) if path else ""
        files: List[str] = []
        if p and os.path.isfile(p):
            files = [p]
        elif p and os.path.isdir(p):
            exts = (".png", ".jpg", ".jpeg", ".bmp", ".webp")
            files = [
                os.path.join(p, fn)
                for fn in sorted(os.listdir(p))
                if fn.lower().endswith(exts) and os.path.isfile(os.path.join(p, fn))
            ]
        with self._lock:
            self.feed_path = p
            self._feed_files = files
            self._feed_idx = 0
            if files:
                self.source = "file_feed"
        self.bus.emit("camera", "info", "set_feed", p, f"{len(files)} Datei(en)")
        return len(files)

    def set_custom_image_bytes(self, raw: bytes) -> None:
        with self._lock:
            self._custom_png = bytes(raw or b"")

    def _read_host_frame(self, w: int, h: int) -> Optional[Image.Image]:
        cv2 = _cv2_module()
        if cv2 is None:
            return None
        cap = None
        try:
            cap = cv2.VideoCapture(int(self.host_camera_index))
            if cap is None or not cap.isOpened():
                return None
            ok, bgr = cap.read()
            if not ok or bgr is None:
                return None
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGBA)
            return Image.fromarray(rgb, mode="RGBA").resize((w, h), Image.BILINEAR)
        except Exception:
            return None
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass

    def capture_image(self, camera_id: str = "0", width: int = 320, height: int = 240) -> Image.Image:
        w = max(32, min(1920, int(width or 320)))
        h = max(32, min(1440, int(height or 240)))
        rule = self.bus.rules.evaluate("camera", "capture", camera_id, "")
        rule_name = rule.name if rule else ""

        with self._lock:
            self.frame_counter += 1
            fidx = self.frame_counter
            src = self.source
            qr_t = self.qr_text
            files = list(self._feed_files)
            f_i = self._feed_idx
            if files:
                self._feed_idx = (f_i + 1) % len(files)
            custom = self._custom_png

        im: Optional[Image.Image] = None
        if rule is not None:
            if rule.action == "error":
                self.bus.emit("camera", "hw->app", "capture_error", camera_id, f"rule={rule_name}", rule_hit=rule_name)
                raise RuntimeError(f"Camera rule error: {rule_name}")
            if rule.action == "override":
                rp = (rule.response_payload or "").strip()
                if rp.startswith("qr:"):
                    im = render_qr_matrix_image(rp[3:].strip(), w, h)
                elif rp and os.path.isfile(rp):
                    im = Image.open(rp).convert("RGBA").resize((w, h), Image.BILINEAR)
                elif rp.startswith("#") and len(rp) in (7, 9):
                    im = Image.new("RGBA", (w, h), rp)
                elif rule.payload_bytes().startswith(b"\x89PNG"):
                    im = Image.open(io.BytesIO(rule.payload_bytes())).convert("RGBA").resize((w, h), Image.BILINEAR)

        if im is None and src == "replay":
            rep = self.bus.replayer.next_for("camera", "capture", camera_id)
            if isinstance(rep, (bytes, bytearray)) and rep:
                try:
                    im = Image.open(io.BytesIO(bytes(rep))).convert("RGBA").resize((w, h), Image.BILINEAR)
                except Exception:
                    im = None

        if im is None and src == "host_camera":
            im = self._read_host_frame(w, h)

        if im is None and src == "file_feed" and files:
            try:
                im = Image.open(files[f_i % len(files)]).convert("RGBA").resize((w, h), Image.BILINEAR)
            except Exception:
                im = None

        if im is None and src == "qr_generator":
            im = render_qr_matrix_image(qr_t, w, h)

        if im is None and custom:
            try:
                im = Image.open(io.BytesIO(custom)).convert("RGBA").resize((w, h), Image.BILINEAR)
            except Exception:
                im = None

        if im is None:
            im = render_test_pattern_image(fidx, w, h, label=f"Cam {camera_id}")

        buf = io.BytesIO()
        im.save(buf, format="PNG")
        png = buf.getvalue()
        with self._lock:
            self._last_png = png
        self.bus.emit("camera", "hw->app", "capture", camera_id, png, rule_hit=rule_name)
        return im

    def get_current_frame_png(self, camera_id: str = "0", width: int = 320, height: int = 240) -> bytes:
        im = self.capture_image(camera_id=camera_id, width=width, height=height)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()

    def get_current_frame_jpeg(self, camera_id: str = "0", width: int = 320, height: int = 240) -> bytes:
        im = self.capture_image(camera_id=camera_id, width=width, height=height).convert("RGB")
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88)
        return buf.getvalue()

    def get_current_frame_yuv420(self, camera_id: str = "0", width: int = 320, height: int = 240) -> bytes:
        im = self.capture_image(camera_id=camera_id, width=width, height=height).convert("YCbCr")
        y, cb, cr = im.split()
        w, h = im.size
        uv_w, uv_h = max(1, w // 2), max(1, h // 2)
        cb_s = cb.resize((uv_w, uv_h), Image.BILINEAR)
        cr_s = cr.resize((uv_w, uv_h), Image.BILINEAR)
        return y.tobytes() + cb_s.tobytes() + cr_s.tobytes()

    def push_frame_to_active_view(self, camera_id: str = "0", width: int = 320, height: int = 240) -> bytes:
        png = self.get_current_frame_png(camera_id=camera_id, width=width, height=height)
        stubs = self.bus.active_stubs()
        tree = getattr(stubs, "view_tree", None) if stubs is not None else None
        matched_cls = ""
        if tree is not None and tree.root is not None:
            key_tokens = ("surfaceview", "textureview", "previewview", "cameraview", "glsurface", "camerapreview")
            for nd in tree.root.walk():
                cls_low = str(getattr(nd, "cls", "") or "").lower()
                if any(tok in cls_low for tok in key_tokens):
                    nd.props["gles_frame_png"] = png
                    nd.props["gles_size"] = (int(width), int(height))
                    matched_cls = nd.cls
                    break
            try:
                tree._gles_last_png = png
                if not getattr(tree, "_gfx_backend", None):
                    tree._gfx_backend = f"Camera({self.source})"
                tree.touch()
            except Exception:
                pass
        self.last_push_target = matched_cls
        return png


def install_camera_stubs(stubs: Any, bus: Any = None) -> CameraProvider:
    """Registriert `CameraManager` / `CameraDevice` / `CameraCaptureSession` / `ImageReader` am HardwareBus."""
    from core.hw.bus import attach_hw_bus
    b = attach_hw_bus(stubs, bus)
    prov0: CameraProvider = b.camera
    if stubs is None or getattr(stubs, "_camera2_installed", False):
        return prov0
    stubs._camera2_installed = True

    def _prov() -> CameraProvider:
        hb = getattr(stubs, "_hw_bus", None)
        return getattr(hb, "camera", None) or prov0

    def _add(cls: str, name: str, sig: str, fn, *, override: bool = False) -> None:
        if override or (cls, name, sig) not in stubs._stubs:
            stubs.register(cls, name, sig, fn)

    def _call_cb(cb: Any, mname: str, sig: str, args: tuple) -> None:
        vm = getattr(stubs, "vm", None)
        if isinstance(cb, JObject) and vm is not None and hasattr(vm, "_resolve_method"):
            md = vm._resolve_method(cb.cls, cb.cls, mname, sig)
            if md is not None:
                vm._run_mdef(md, list(args))
                return
        if isinstance(cb, JObject):
            stubs.resolve(cb.cls, mname, sig, list(args), False)

    CM = "Landroid/hardware/camera2/CameraManager;"
    CD = "Landroid/hardware/camera2/CameraDevice;"
    CDS = "Landroid/hardware/camera2/CameraDevice$StateCallback;"
    CCS = "Landroid/hardware/camera2/CameraCaptureSession;"
    CCSS = "Landroid/hardware/camera2/CameraCaptureSession$StateCallback;"
    CRB = "Landroid/hardware/camera2/CaptureRequest$Builder;"
    CRQ = "Landroid/hardware/camera2/CaptureRequest;"
    CC = "Landroid/hardware/camera2/CameraCharacteristics;"
    IR = "Landroid/media/ImageReader;"
    IM = "Landroid/media/Image;"
    IMP = "Landroid/media/Image$Plane;"

    _add(CM, "getCameraIdList", "()[Ljava/lang/String;",
         lambda a: JArray("[Ljava/lang/String;", [JString(cid) for cid in _prov().camera_ids]),
         override=True)
    _add(CM, "getCameraCharacteristics", f"(Ljava/lang/String;){CC}",
         lambda a: JObject(CC, {"_id": a[1].text if len(a) > 1 and isinstance(a[1], JString) else "0"}))

    def _cm_open(a):
        cid = a[1].text if len(a) > 1 and isinstance(a[1], JString) else str(a[1] if len(a) > 1 else "0")
        cb = a[2] if len(a) > 2 else None
        dev = JObject(CD, {"_id": cid})
        if isinstance(cb, JObject):
            _call_cb(cb, "onOpened", f"({CD})V", (cb, dev))
        return None
    _add(CM, "openCamera", f"(Ljava/lang/String;{CDS}Landroid/os/Handler;)V", _cm_open)

    _add(CD, "getId", "()Ljava/lang/String;",
         lambda a: JString(a[0].fields.get("_id", "0")) if a and isinstance(a[0], JObject) else JString("0"))
    _add(CD, "createCaptureRequest", f"(I){CRB}",
         lambda a: JObject(CRB, {"_tmpl": int(a[1]) if len(a) > 1 else 1, "_targets": []}))
    _add(CRB, "addTarget", "(Landroid/view/Surface;)V",
         lambda a: a[0].fields.setdefault("_targets", []).append(a[1]) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(CRB, "build", f"(){CRQ}",
         lambda a: JObject(CRQ, {"_targets": list(a[0].fields.get("_targets") or ())}) if a and isinstance(a[0], JObject) else JObject(CRQ, {}))

    def _cd_create_sess(a):
        surfaces = list(a[1].fields.get("__items") or ()) if len(a) > 1 and isinstance(a[1], JObject) else []
        cb = a[2] if len(a) > 2 else None
        sess = JObject(CCS, {"_cam": a[0] if a else None, "_surfaces": surfaces})
        if isinstance(cb, JObject):
            _call_cb(cb, "onConfigured", f"({CCS})V", (cb, sess))
        return None
    _add(CD, "createCaptureSession", f"(Ljava/util/List;{CCSS}Landroid/os/Handler;)V", _cd_create_sess)
    _add(CD, "close", "()V", lambda a: None)

    def _sess_capture(a):
        sess = a[0] if a and isinstance(a[0], JObject) else None
        req = a[1] if len(a) > 1 and isinstance(a[1], JObject) else None
        cid = sess.fields.get("_cam").fields.get("_id", "0") if (sess and isinstance(sess.fields.get("_cam"), JObject)) else "0"
        surfs = list(req.fields.get("_targets") or ()) if req else []
        if not surfs and sess:
            surfs = list(sess.fields.get("_surfaces") or ())
        for s in surfs:
            if isinstance(s, JObject) and isinstance(s.fields.get("_image_reader"), JObject):
                ir = s.fields["_image_reader"]
                lst = ir.fields.get("_listener")
                if isinstance(lst, JObject):
                    _call_cb(lst, "onImageAvailable", f"({IR})V", (lst, ir))
        _prov().push_frame_to_active_view(camera_id=cid)
        return 1
    _add(CCS, "setRepeatingRequest", f"({CRQ}Landroid/hardware/camera2/CameraCaptureSession$CaptureCallback;Landroid/os/Handler;)I", _sess_capture)
    _add(CCS, "capture", f"({CRQ}Landroid/hardware/camera2/CameraCaptureSession$CaptureCallback;Landroid/os/Handler;)I", _sess_capture)
    _add(CCS, "stopRepeating", "()V", lambda a: None)
    _add(CCS, "close", "()V", lambda a: None)

    # ImageReader + Image + Plane
    def _ir_new(a):
        w = max(32, int(a[0] if a else 320))
        h = max(32, int(a[1] if len(a) > 1 else 240))
        fmt = int(a[2] if len(a) > 2 else 0x100)
        ir = JObject(IR, {"_w": w, "_h": h, "_fmt": fmt})
        ir.fields["_surface"] = JObject("Landroid/view/Surface;", {"_image_reader": ir})
        _prov()._active_readers.append(ir)
        return ir

    def _ir_acquire(a):
        p = _prov()
        ir = a[0] if a and isinstance(a[0], JObject) else None
        w = int(ir.fields.get("_w", 320)) if ir else 320
        h = int(ir.fields.get("_h", 240)) if ir else 240
        fmt = int(ir.fields.get("_fmt", 0x100)) if ir else 0x100
        if fmt == 0x23:  # YUV_420_888
            raw = p.get_current_frame_yuv420("0", w, h)
        elif fmt == 1:   # RGBA_8888
            raw = p.capture_image("0", w, h).tobytes()
        else:            # JPEG
            raw = p.get_current_frame_jpeg("0", w, h)
        bb = JObject("Ljava/nio/ByteBuffer;", {"buf": bytearray(raw), "pos": 0, "limit": len(raw), "cap": len(raw)})
        pl = JObject(IMP, {"_buf": bb, "_row_stride": w * 4 if fmt == 1 else w, "_px_stride": 4 if fmt == 1 else 1})
        return JObject(IM, {"_w": w, "_h": h, "_fmt": fmt, "_planes": JArray(f"[{IMP}", [pl])})

    _add(IR, "newInstance", f"(IIII){IR}", _ir_new)
    _add(IR, "getSurface", "()Landroid/view/Surface;",
         lambda a: a[0].fields.get("_surface") if a and isinstance(a[0], JObject) else JObject("Landroid/view/Surface;", {}))
    _add(IR, "setOnImageAvailableListener", "(Landroid/media/ImageReader$OnImageAvailableListener;Landroid/os/Handler;)V",
         lambda a: a[0].fields.__setitem__("_listener", a[1]) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(IR, "acquireLatestImage", f"(){IM}", _ir_acquire)
    _add(IR, "acquireNextImage", f"(){IM}", _ir_acquire)
    _add(IR, "close", "()V", lambda a: None)

    _add(IM, "getWidth", "()I", lambda a: int(a[0].fields.get("_w", 320)) if a and isinstance(a[0], JObject) else 320)
    _add(IM, "getHeight", "()I", lambda a: int(a[0].fields.get("_h", 240)) if a and isinstance(a[0], JObject) else 240)
    _add(IM, "getFormat", "()I", lambda a: int(a[0].fields.get("_fmt", 0x100)) if a and isinstance(a[0], JObject) else 0x100)
    _add(IM, "getPlanes", f"()[{IMP}", lambda a: a[0].fields.get("_planes") if a and isinstance(a[0], JObject) else JArray(f"[{IMP}", []))
    _add(IM, "close", "()V", lambda a: None)
    _add(IMP, "getBuffer", "()Ljava/nio/ByteBuffer;", lambda a: a[0].fields.get("_buf") if a and isinstance(a[0], JObject) else None)
    _add(IMP, "getRowStride", "()I", lambda a: int(a[0].fields.get("_row_stride", 320)) if a and isinstance(a[0], JObject) else 320)
    _add(IMP, "getPixelStride", "()I", lambda a: int(a[0].fields.get("_px_stride", 1)) if a and isinstance(a[0], JObject) else 1)

    return _prov()
