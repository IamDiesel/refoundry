# -*- coding: utf-8 -*-
"""core.java.canvas_rasterizer — Software 2D-Rasterizer fuer `CanvasRecorder`-DisplayListen.

Rendert `CanvasRecorder`-Zeichenbefehle (`rect`, `oval`, `arc`, `line`, `path`,
`text`, `bitmap`, `point`, `clip`, Gradient-Shader, Alpha, Stroke/Fill) deterministisch
ueber `Pillow` (`PIL.Image` / `ImageDraw`) in RGBA-Pixelpuffer bzw. PNG-Bytes.
Optional wird `skia-python` genutzt, sofern vorhanden; `Pillow` funktioniert immer
out-of-the-box ohne externe Systemabhaengigkeiten.

Zielagnostisch und geschuetzt durch Dimensions-/Command-Caps.
"""
from __future__ import annotations

import io
import math
from typing import Any, Iterable, Optional

from PIL import Image, ImageDraw, ImageFont

try:
    import skia as _skia  # type: ignore
except Exception:
    _skia = None

_MAX_DIM = 2400
_MAX_CMDS = 4096
_DEFAULT_W = 380
_DEFAULT_H = 800

_FONT_CACHE: dict[int, Any] = {}


def has_skia() -> bool:
    """Gibt True zurueck, wenn `skia-python` geladen ist."""
    return _skia is not None


def _parse_rgba(color: Any, alpha_override: Optional[int] = None) -> tuple[int, int, int, int]:
    """Konvertiert `#rrggbb`, `#aarrggbb`, Int-ARGB oder Tuple zu `(r, g, b, a)`."""
    r = g = b = 0
    a = 255
    if isinstance(color, (tuple, list)):
        if len(color) >= 4:
            r, g, b, a = int(color[0]), int(color[1]), int(color[2]), int(color[3])
        elif len(color) == 3:
            r, g, b = int(color[0]), int(color[1]), int(color[2])
    elif isinstance(color, int):
        v = color & 0xFFFFFFFF
        a = (v >> 24) & 0xFF
        r = (v >> 16) & 0xFF
        g = (v >> 8) & 0xFF
        b = v & 0xFF
    elif isinstance(color, str):
        s = color.strip()
        if s.startswith("#"):
            hx = s[1:]
            try:
                if len(hx) == 6:
                    v = int(hx, 16)
                    r, g, b, a = (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF, 255
                elif len(hx) == 8:
                    v = int(hx, 16)
                    a, r, g, b = (v >> 24) & 0xFF, (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF
                elif len(hx) == 3:
                    r, g, b = (int(hx[0], 16) * 17, int(hx[1], 16) * 17, int(hx[2], 16) * 17)
            except ValueError:
                pass
    if alpha_override is not None:
        ao = max(0, min(255, int(alpha_override)))
        a = (a * ao + 127) // 255 if isinstance(color, str) and len(color.strip()) == 9 else ao
    return (
        max(0, min(255, r)),
        max(0, min(255, g)),
        max(0, min(255, b)),
        max(0, min(255, a)),
    )


def _get_font(px: int) -> Any:
    sz = max(6, min(96, int(round(px))))
    cached = _FONT_CACHE.get(sz)
    if cached is not None:
        return cached
    font = None
    for cand in ("DejaVuSans.ttf", "arial.ttf", "seguisb.ttf"):
        try:
            font = ImageFont.truetype(cand, sz)
            break
        except Exception:
            continue
    if font is None:
        try:
            font = ImageFont.load_default(size=sz)
        except TypeError:
            font = ImageFont.load_default()
    _FONT_CACHE[sz] = font
    return font


def _lerp_color(c0: tuple[int, int, int, int], c1: tuple[int, int, int, int], t: float) -> tuple[int, int, int, int]:
    t = max(0.0, min(1.0, float(t)))
    return (
        int(round(c0[0] + (c1[0] - c0[0]) * t)),
        int(round(c0[1] + (c1[1] - c0[1]) * t)),
        int(round(c0[2] + (c1[2] - c0[2]) * t)),
        int(round(c0[3] + (c1[3] - c0[3]) * t)),
    )


def _sample_gradient(colors: list[tuple[int, int, int, int]], stops: Optional[list[float]], t: float) -> tuple[int, int, int, int]:
    if not colors:
        return (0, 0, 0, 255)
    if len(colors) == 1:
        return colors[0]
    t = max(0.0, min(1.0, float(t)))
    if not stops or len(stops) != len(colors):
        pos = t * (len(colors) - 1)
        idx = min(len(colors) - 2, max(0, int(pos)))
        return _lerp_color(colors[idx], colors[idx + 1], pos - idx)
    if t <= stops[0]:
        return colors[0]
    for i in range(len(stops) - 1):
        s0, s1 = stops[i], stops[i + 1]
        if t <= s1:
            span = s1 - s0
            local = (t - s0) / span if span > 1e-6 else 0.0
            return _lerp_color(colors[i], colors[i + 1], local)
    return colors[-1]


def _render_shader_patch(shader: dict[str, Any], rx: int, ry: int, rw: int, rh: int, alpha_over: Optional[int]) -> Optional[Image.Image]:
    """Erzeugt einen RGBA-Patch fuer Linear-/RadialGradient innerhalb `(rx, ry, rw, rh)`."""
    if rw <= 0 or rh <= 0:
        return None
    raw_cols = shader.get("colors") or []
    if not raw_cols:
        return None
    cols = [_parse_rgba(c, alpha_over) for c in raw_cols]
    stops = shader.get("positions")
    kind = str(shader.get("kind") or "linear")
    img = Image.new("RGBA", (rw, rh), (0, 0, 0, 0))
    px = img.load()
    if kind == "radial":
        cx = float(shader.get("cx", rx + rw * 0.5)) - rx
        cy = float(shader.get("cy", ry + rh * 0.5)) - ry
        rad = max(1.0, float(shader.get("radius", max(rw, rh) * 0.5)))
        for yy in range(rh):
            dy = yy - cy
            for xx in range(rw):
                dx = xx - cx
                px[xx, yy] = _sample_gradient(cols, stops, math.hypot(dx, dy) / rad)
        return img
    # Linear gradient
    x0 = float(shader.get("x0", rx)) - rx
    y0 = float(shader.get("y0", ry)) - ry
    x1 = float(shader.get("x1", rx + rw)) - rx
    y1 = float(shader.get("y1", ry)) - ry
    vx, vy = x1 - x0, y1 - y0
    denom = vx * vx + vy * vy
    if denom <= 1e-6:
        col = cols[0]
        img.paste(Image.new("RGBA", (rw, rh), col), (0, 0))
        return img
    for yy in range(rh):
        dy = yy - y0
        for xx in range(rw):
            dx = xx - x0
            t = (dx * vx + dy * vy) / denom
            px[xx, yy] = _sample_gradient(cols, stops, t)
    return img


def _norm_box(x: float, y: float, w: float, h: float) -> tuple[float, float, float, float]:
    x0, x1 = (x, x + w) if w >= 0 else (x + w, x)
    y0, y1 = (y, y + h) if h >= 0 else (y + h, y)
    return x0, y0, x1, y1


def _draw_one_cmd(target: Image.Image, cmd: dict[str, Any]) -> None:
    """Zeichnet einen einzelnen CanvasRecorder-Befehl auf `target` (RGBA)."""
    op = cmd.get("op")
    alpha = cmd.get("alpha")
    style = str(cmd.get("style") or "FILL").upper()
    do_fill = style in ("FILL", "FILL_AND_STROKE", "")
    do_stroke = style in ("STROKE", "FILL_AND_STROKE")
    sw = max(1, int(round(float(cmd.get("stroke_width", cmd.get("width", 1.0)) or 1.0))))
    col_fill = _parse_rgba(cmd.get("fill") or cmd.get("color") or "#000000", alpha) if (cmd.get("fill") is not None or cmd.get("color") is not None) else None
    col_out = _parse_rgba(cmd.get("outline") or cmd.get("color") or cmd.get("fill") or "#000000", alpha) if (cmd.get("outline") or do_stroke) else None

    # Wenn Transparenz beteiligt ist, direkt ueber Overlay-Compositing sauber mischen
    max_a = max(col_fill[3] if col_fill else 0, col_out[3] if col_out else 0)
    use_overlay = (alpha is not None and int(alpha) < 255) or (0 < max_a < 255)
    canvas_img = Image.new("RGBA", target.size, (0, 0, 0, 0)) if use_overlay else target
    draw = ImageDraw.Draw(canvas_img, "RGBA")

    if op == "rect":
        x0, y0, x1, y1 = _norm_box(float(cmd.get("x", 0.0)), float(cmd.get("y", 0.0)),
                                   float(cmd.get("w", 0.0)), float(cmd.get("h", 0.0)))
        if x1 <= x0 or y1 <= y0:
            return
        rx = max(0.0, float(cmd.get("rx", cmd.get("r", 0.0)) or 0.0))
        ry = max(0.0, float(cmd.get("ry", rx) or rx))
        rad = min(rx, ry, (x1 - x0) * 0.5, (y1 - y0) * 0.5)
        shader = cmd.get("shader")
        if do_fill and isinstance(shader, dict):
            ix0, iy0 = int(math.floor(x0)), int(math.floor(y0))
            iw = max(1, min(target.width, int(math.ceil(x1)) - ix0))
            ih = max(1, min(target.height, int(math.ceil(y1)) - iy0))
            if iw * ih <= 1080 * 2400:
                patch = _render_shader_patch(shader, ix0, iy0, iw, ih, alpha)
                if patch is not None:
                    if rad > 0.5:
                        mask = Image.new("L", (iw, ih), 0)
                        ImageDraw.Draw(mask).rounded_rectangle([0, 0, iw - 1, ih - 1], radius=rad, fill=255)
                        canvas_img.paste(patch, (ix0, iy0), mask)
                    else:
                        canvas_img.alpha_composite(patch, dest=(ix0, iy0))
        else:
            fill_arg = col_fill if do_fill else None
            out_arg = col_out if (do_stroke or (col_out is not None and cmd.get("outline"))) else None
            box = [x0, y0, max(x0, x1 - 1.0), max(y0, y1 - 1.0)]
            if rad > 0.5:
                draw.rounded_rectangle(box, radius=rad, fill=fill_arg, outline=out_arg, width=sw)
            else:
                draw.rectangle(box, fill=fill_arg, outline=out_arg, width=sw)

    elif op == "oval":
        x0, y0, x1, y1 = _norm_box(float(cmd.get("x", 0.0)), float(cmd.get("y", 0.0)),
                                   float(cmd.get("w", 0.0)), float(cmd.get("h", 0.0)))
        if x1 <= x0 or y1 <= y0:
            return
        box = [x0, y0, max(x0, x1 - 1.0), max(y0, y1 - 1.0)]
        draw.ellipse(box, fill=(col_fill if do_fill else None), outline=(col_out if do_stroke else None), width=sw)

    elif op == "arc":
        x0, y0, x1, y1 = _norm_box(float(cmd.get("x", 0.0)), float(cmd.get("y", 0.0)),
                                   float(cmd.get("w", 0.0)), float(cmd.get("h", 0.0)))
        if x1 <= x0 or y1 <= y0:
            return
        start = float(cmd.get("start", 0.0))
        sweep = float(cmd.get("sweep", 360.0))
        end = start + sweep
        if sweep < 0:
            start, end = end, start
        box = [x0, y0, max(x0, x1 - 1.0), max(y0, y1 - 1.0)]
        if cmd.get("use_center") and do_fill:
            draw.pieslice(box, start=start, end=end, fill=col_fill, outline=col_out, width=sw)
        else:
            draw.arc(box, start=start, end=end, fill=(col_out or col_fill or (0, 0, 0, 255)), width=sw)

    elif op == "line":
        x1 = float(cmd.get("x", 0.0))
        y1 = float(cmd.get("y", 0.0))
        x2 = float(cmd.get("x2", x1))
        y2 = float(cmd.get("y2", y1))
        c = _parse_rgba(cmd.get("color") or cmd.get("fill") or "#000000", alpha)
        draw.line([(x1, y1), (x2, y2)], fill=c, width=sw)

    elif op == "point":
        px = float(cmd.get("x", 0.0))
        py = float(cmd.get("y", 0.0))
        c = _parse_rgba(cmd.get("color") or "#000000", alpha)
        r = max(0.5, sw * 0.5)
        draw.ellipse([px - r, py - r, px + r, py + r], fill=c)

    elif op == "path":
        contours = cmd.get("contours") or ()
        drawn_poly = False
        for contour in contours:
            if not contour:
                continue
            pts = [(float(p[0]), float(p[1])) for p in contour]
            if len(pts) >= 3 and do_fill:
                draw.polygon(pts, fill=col_fill)
                drawn_poly = True
            if len(pts) >= 2 and (do_stroke or not do_fill or cmd.get("outline")):
                draw.line(pts, fill=(col_out or col_fill or (0, 0, 0, 255)), width=sw)
                drawn_poly = True
            elif len(pts) == 1:
                px, py = pts[0]
                draw.point((px, py), fill=(col_fill or col_out or (0, 0, 0, 255)))
                drawn_poly = True
        if not drawn_poly:
            x0, y0, x1, y1 = _norm_box(float(cmd.get("x", 0.0)), float(cmd.get("y", 0.0)),
                                       float(cmd.get("w", 0.0)), float(cmd.get("h", 0.0)))
            if x1 > x0 and y1 > y0:
                draw.rectangle([x0, y0, x1 - 1.0, y1 - 1.0], fill=(col_fill if do_fill else None),
                               outline=(col_out if do_stroke else None), width=sw)

    elif op == "text":
        txt = str(cmd.get("text") or "")
        if not txt:
            return
        tx = float(cmd.get("x", 0.0))
        ty = float(cmd.get("y", 0.0))
        sz = float(cmd.get("size", cmd.get("font_size", 14.0)) or 14.0)
        c = _parse_rgba(cmd.get("color") or "#000000", alpha)
        font = _get_font(int(round(sz)))
        anc_map = {"w": "ls", "center": "ms", "c": "ms", "e": "rs"}
        pil_anc = anc_map.get(str(cmd.get("anchor") or "w").lower(), "ls")
        try:
            draw.text((tx, ty), txt, fill=c, font=font, anchor=pil_anc)
        except Exception:
            draw.text((tx, max(0.0, ty - sz * 0.8)), txt, fill=c, font=font)

    elif op == "bitmap":
        raw = cmd.get("data")
        if raw:
            try:
                src_im = Image.open(io.BytesIO(bytes(raw))).convert("RGBA")
                bx = float(cmd.get("x", 0.0))
                by = float(cmd.get("y", 0.0))
                bw = max(1, int(round(float(cmd.get("w", src_im.width) or src_im.width))))
                bh = max(1, int(round(float(cmd.get("h", src_im.height) or src_im.height))))
                if (bw, bh) != src_im.size:
                    src_im = src_im.resize((bw, bh), Image.BILINEAR)
                if alpha is not None and int(alpha) < 255:
                    a_ch = src_im.getchannel("A").point(lambda v: (v * max(0, min(255, int(alpha))) + 127) // 255)
                    src_im.putalpha(a_ch)
                canvas_img.alpha_composite(src_im, dest=(int(round(bx)), int(round(by))))
            except Exception:
                pass

    if use_overlay:
        target.alpha_composite(canvas_img)


def render_canvas_to_image(
    rec_or_cmds: Any,
    width: Optional[int] = None,
    height: Optional[int] = None,
    bg: Any = (0, 0, 0, 0),
) -> Image.Image:
    """Rasterisiert ein `CanvasRecorder`-Objekt oder eine Cmd-Liste zu `PIL.Image` (RGBA)."""
    if hasattr(rec_or_cmds, "cmds"):
        cmds = list(rec_or_cmds.cmds)
        w = int(round(float(width if width is not None else getattr(rec_or_cmds, "width", _DEFAULT_W) or _DEFAULT_W)))
        h = int(round(float(height if height is not None else getattr(rec_or_cmds, "height", _DEFAULT_H) or _DEFAULT_H)))
    else:
        cmds = list(rec_or_cmds or ())
        w = int(round(float(width if width is not None else _DEFAULT_W)))
        h = int(round(float(height if height is not None else _DEFAULT_H)))

    w = max(1, min(_MAX_DIM, w))
    h = max(1, min(_MAX_DIM, h))
    bg_rgba = _parse_rgba(bg) if bg is not None else (0, 0, 0, 0)
    base = Image.new("RGBA", (w, h), bg_rgba)

    active_clip: Optional[tuple[int, int, int, int]] = None
    scratch: Optional[Image.Image] = None

    def _flush_clip() -> None:
        nonlocal scratch
        if scratch is not None and active_clip is not None:
            l, t, r, b = active_clip
            cl = max(0, min(w, l))
            ct = max(0, min(h, t))
            cr = max(cl, min(w, r))
            cb = max(ct, min(h, b))
            if cr > cl and cb > ct:
                patch = scratch.crop((cl, ct, cr, cb))
                base.alpha_composite(patch, dest=(cl, ct))
        scratch = None

    for idx, cmd in enumerate(cmds):
        if idx >= _MAX_CMDS:
            break
        if not isinstance(cmd, dict):
            continue
        if cmd.get("op") == "clip":
            _flush_clip()
            rect = cmd.get("rect")
            if rect and len(rect) >= 4:
                active_clip = (
                    int(math.floor(float(rect[0]))),
                    int(math.floor(float(rect[1]))),
                    int(math.ceil(float(rect[2]))),
                    int(math.ceil(float(rect[3]))),
                )
                scratch = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            else:
                active_clip = None
            continue
        dst = scratch if scratch is not None else base
        _draw_one_cmd(dst, cmd)

    _flush_clip()
    return base


def render_canvas_to_png(
    rec_or_cmds: Any,
    width: Optional[int] = None,
    height: Optional[int] = None,
    bg: Any = (0, 0, 0, 0),
) -> bytes:
    """Rasterisiert einen `CanvasRecorder` zu PNG-Bytes."""
    im = render_canvas_to_image(rec_or_cmds, width=width, height=height, bg=bg)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def sync_bitmap_from_recorder(bmp_jobj: Any, rec: Any = None) -> bytes:
    """Rasterisiert `Canvas(Bitmap)`-Befehle direkt in `_bytes` (PNG) & `_pixels` (ARGB-Ints) des Bitmaps."""
    if bmp_jobj is None or not hasattr(bmp_jobj, "fields"):
        return b""
    f = bmp_jobj.fields
    r = rec if rec is not None else f.get("$canvas_rec")
    if r is None:
        return bytes(f.get("_bytes") or b"")
    bw = max(1, min(_MAX_DIM, int(f.get("_w", getattr(r, "width", 64)) or 64)))
    bh = max(1, min(_MAX_DIM, int(f.get("_h", getattr(r, "height", 64)) or 64)))

    # Vorhandene Bitmap-Pixel/Bytes als Ausgangsebene uebernehmen (z. B. nach Bitmap.eraseColor)
    bg_img: Optional[Image.Image] = None
    raw_existing = f.get("_base_bytes")
    if raw_existing:
        try:
            bg_img = Image.open(io.BytesIO(bytes(raw_existing))).convert("RGBA").resize((bw, bh))
        except Exception:
            bg_img = None
    if bg_img is None and "_erase" in f:
        col = _parse_rgba(int(f["_erase"]))
        bg_img = Image.new("RGBA", (bw, bh), col)

    overlay = render_canvas_to_image(r, width=bw, height=bh, bg=(0, 0, 0, 0))
    if bg_img is not None:
        bg_img.alpha_composite(overlay)
        final_im = bg_img
    else:
        final_im = overlay

    buf = io.BytesIO()
    final_im.save(buf, format="PNG")
    png_bytes = buf.getvalue()
    f["_bytes"] = png_bytes
    f["_w"] = bw
    f["_h"] = bh
    f["_canvas_dirty"] = False
    if bw * bh <= 512 * 512:
        raw_rgba = final_im.tobytes()
        pxs: list[int] = [0] * (bw * bh)
        for i in range(bw * bh):
            o = i * 4
            val = ((raw_rgba[o + 3] & 0xFF) << 24) | ((raw_rgba[o] & 0xFF) << 16) | ((raw_rgba[o + 1] & 0xFF) << 8) | (raw_rgba[o + 2] & 0xFF)
            pxs[i] = val - 0x100000000 if (val & 0x80000000) else val
        f["_pixels"] = pxs
    return png_bytes
