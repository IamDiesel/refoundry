# -*- coding: utf-8 -*-
"""Pflichttest Schritt 4d: Echter com.google.zxing.*-DEX laeuft ungefangen in DalvikVM."""
from __future__ import annotations

import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_VG_ROOT = os.path.join(_ROOT, "source", "digifit.virtuagym.client.android", "base_unpacked_apktool")


@pytest.mark.skipif(not os.path.isdir(_VG_ROOT), reason="Virtuagym APK-Smali nicht vorhanden")
def test_real_zxing_dex_generates_scannable_qr_bitmatrix_without_hook(tmp_path):
    from core.java.engine_settings import EngineSettings
    from core.java.glass_runner import GlassAppRunner
    from core.java.objects import JArray, JObject, JString
    from core.java.view_breadth_g16 import encode_bitmap_png

    gr = GlassAppRunner(
        _VG_ROOT,
        zone="original",
        engine_settings=EngineSettings(),
    )
    gr.build(native_fusion=False, net_mode="offline")
    vm = gr.vm
    stubs = gr.stubs
    vm.lenient = False
    vm.step_budget = 2_500_000
    vm.max_steps = 2_500_000

    qr_fmt = vm._sget("Lcom/google/zxing/BarcodeFormat;", "QR_CODE")
    assert isinstance(qr_fmt, JObject)

    # Echte App-Methode: BarcodeEncoder.a(content, BarcodeFormat.QR_CODE, 37, 37)
    bm = vm.invoke(
        "Lcom/journeyapps/barcodescanner/BarcodeEncoder;",
        "a",
        "(Ljava/lang/String;Lcom/google/zxing/BarcodeFormat;II)Lcom/google/zxing/common/BitMatrix;",
        (JString("https://virtuagym.com/checkin/12345"), qr_fmt, 37, 37),
    )
    assert isinstance(bm, JObject) and bm.cls == "Lcom/google/zxing/common/BitMatrix;"
    assert not bm.fields.get("_fast_rows"), "Fake-_build_zxing_bitmatrix darf nicht benutzt worden sein!"

    # 0 Hook-Treffer auf com.google.zxing / com.journeyapps
    for pkg in ("Lcom/google/zxing/", "Lcom/journeyapps/"):
        assert vm.hook_hits_by_pkg.get(pkg, 0) == 0

    w = int(bm.fields.get("a") or 0)
    h = int(bm.fields.get("b") or 0)
    assert w >= 37 and h >= 37

    # Pruefe ueber echte BitMatrix.b(x, y) Methode, dass die Finder-Patterns (7x7 Ringe) existieren
    def _bit(x: int, y: int) -> int:
        return int(vm.invoke_virtual(bm, "b", "(II)Z", (bm, x, y)) or 0)

    # Finde ersten dunklen Modul (Quiet Zone ueberspringen) -> muss linke obere Ecke des 7x7 Finders sein
    ox = oy = None
    for y in range(h):
        for x in range(w):
            if _bit(x, y) == 1:
                ox, oy = x, y
                break
        if ox is not None:
            break
    assert ox is not None and oy is not None

    # Bestaetige echten 7x7 Finder + Timing/Format statt zufaelliger SHA-256 Bits:
    # Aeusserer 7x7-Ring schwarz, 5x5-Innenring weiss, 3x3-Kern schwarz (bei 1px/Modul >=1)
    scale = 1
    while ox + scale < w and _bit(ox + scale, oy) == 1 and scale < 16:
        scale += 1
    mod_s = scale // 7
    assert mod_s >= 1
    assert _bit(ox, oy) == 1
    assert _bit(ox + mod_s, oy + mod_s) == 0
    assert _bit(ox + 3 * mod_s, oy + 3 * mod_s) == 1

    # Bitmap aus Pixeln bauen & PNG enkodieren
    px = [-0x1000000 if _bit(x, y) else -1 for y in range(h) for x in range(w)]
    cfg_argb = vm._sget("Landroid/graphics/Bitmap$Config;", "ARGB_8888")
    bmp = stubs.resolve(
        "Landroid/graphics/Bitmap;",
        "createBitmap",
        "([IIILandroid/graphics/Bitmap$Config;)Landroid/graphics/Bitmap;",
        [JArray("[I", px), w, h, cfg_argb],
        True,
    )[1]
    assert bmp is not None
    png = encode_bitmap_png(bmp)
    assert png.startswith(b"\x89PNG") and len(png) > 100
