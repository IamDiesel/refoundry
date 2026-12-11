# -*- coding: utf-8 -*-
"""Schritt-1-Pflichttest: Reproduzierbarkeit über aufeinanderfolgende deterministische App-Läufe."""
import pathlib

from tools.measure_suite import run_single_app

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE_ROOT = REPO_ROOT / "source"

_COMPARE_KEYS = (
    "dalvik_steps",
    "stop_reason",
    "stop_site",
    "loaded_libs",
    "loaded_libs_count",
    "bound_natives_register",
    "bound_natives_static",
    "jni_java_to_native",
    "jni_native_to_java",
    "deviations_by_kind",
    "hook_hits_by_pkg",
    "allowed_hook_packages",
    "viewtree_nodes",
    "render_source",
    "net_requests_by_origin",
    "arm64_instructions",
)


def test_deterministic_consecutive_runs_zero_variance():
    for app_id in ("com.elink.smartlock", "com.scinan.TieFuZX.Refrigerator", "com.marsvard.stickermakerforwhatsapp"):
        r1 = run_single_app(app_id, source_root=SOURCE_ROOT, backend="arm64mini", profile="legacy")
        r2 = run_single_app(app_id, source_root=SOURCE_ROOT, backend="arm64mini", profile="legacy")
        for k in _COMPARE_KEYS:
            assert r1[k] == r2[k], f"{app_id}: Abweichung bei {k}: {r1[k]!r} != {r2[k]!r}"
