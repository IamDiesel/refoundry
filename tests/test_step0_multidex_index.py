# -*- coding: utf-8 -*-
"""Schritt-0-Pflichttest: Multi-DEX-Verzeichnisindex in StudioClassProvider."""
import os
import pathlib

from core.java.class_provider import StudioClassProvider


def _make_smali(cls_desc: str, body_ret: int = 1) -> str:
    return (
        f".class public {cls_desc}\n"
        ".super Ljava/lang/Object;\n\n"
        ".method public static ping()I\n"
        "    .locals 1\n"
        f"    const/4 v0, 0x{body_ret}\n"
        "    return v0\n"
        ".end method\n"
    )


def test_multidex_index_zero_probes_for_unknown_classes(tmp_path: pathlib.Path, monkeypatch):
    # 10 smali_classes*-Ordner anlegen (löst Multi-DEX-Prefix-Index >= 4 aus)
    for i in range(10):
        sub = "smali" if i == 0 else f"smali_classes{i + 1}"
        d = tmp_path / sub
        d.mkdir(parents=True, exist_ok=True)
        pkg_dir = d / "com" / f"mod{i}" / "deep"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / f"Cls{i}.smali").write_text(
            _make_smali(f"Lcom/mod{i}/deep/Cls{i};", body_ret=(i % 7) + 1),
            encoding="utf-8",
        )

    prov = StudioClassProvider(str(tmp_path))
    # Bekannte Klassen über alle 10 Wurzeln hinweg laden (Index wird beim 1. Lookup gebaut)
    for i in range(10):
        mds = prov.get_class(f"Lcom/mod{i}/deep/Cls{i};")
        assert mds is not None and len(mds) == 1
        assert mds[0].cls == f"Lcom/mod{i}/deep/Cls{i};"

    # Index inkl. optionaler APK-DEX-Prüfung initialisieren
    assert prov.get_class("Linitial/miss/Warmup;") is None

    # Ab jetzt os.path.isfile mitzählen
    orig_isfile = os.path.isfile
    probes = []

    def counting_isfile(p):
        probes.append(str(p))
        return orig_isfile(p)

    monkeypatch.setattr(os.path, "isfile", counting_isfile)

    # Unbekannte Pakete -> exakt 0 os.path.isfile()-Aufrufe (weder .smali noch .apk)
    for unk in (
        "Lcompletely/unknown/Missing;",
        "Lorg/nowhere/foo/Bar;",
        "Landroidx/fake/DoesNotExist;",
        "Lcom/notpresent/pkg/Nope;",
    ):
        assert prov.get_class(unk) is None
    assert probes == [], f"Unerwartete isfile-Probes für unbekannte Klassen: {probes}"

    # Bekanntes 2-Ebenen-Paket, Datei existiert nur in smali_classes5 NICHT -> höchstens 1 statt 10
    probes.clear()
    assert prov.get_class("Lcom/mod4/deep/Absent;") is None
    assert len(probes) <= 1, f"Erwartete <= 1 gezielte Probe, bekam {len(probes)}: {probes}"
