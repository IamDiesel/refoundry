# -*- coding: utf-8 -*-
"""Schritt 2b — Hotpath-Benchmark fuer zentrale Hook-Schranke (1.000.000 Calls, 5 Warmlaeufe)."""
from __future__ import annotations

import statistics
import time
import types

from core.java.dalvik import DalvikVM, MethodDef
from core.java.dex_loader import AndroidStubs


def run_hook_gate_hotpath_benchmark(calls: int = 1_000_000, warm_runs: int = 5) -> dict:
    def _measure_mode(gate_enabled: bool):
        vm = DalvikVM()
        stubs = AndroidStubs(vm=vm)
        vm.runtime = types.SimpleNamespace(
            stubs=stubs,
            loader=None,
            resolve_invoke=lambda cls, name, sig, args, static: stubs.resolve(cls, name, sig, args, static),
        )
        # 6 repraesentative No-Op-Hooks (wie G14/G8/Net/G3/View/Compose)
        for _ in range(6):
            vm._method_hooks.append(lambda *args: (False, None))
        vm.register(MethodDef(
            "Lcom/bench/Target;", "leaf", "(I)I",
            [("return", 0)],
            nregs=1, nargs=1, static=True,
        ))
        vm.hook_gate_enabled = gate_enabled
        vm.allowed_hook_packages = []

        inner_loop = [
            ("const", 0, 1),
            ("const", 1, calls),
            ("const", 2, 0),
            # pc=3 loop head:
            ("if-ge", 2, 1, 7),
            ("invoke-static", (0,), "Lcom/bench/Target;", "leaf", "(I)I"),
            ("add-int/lit8", 2, 2, 1),
            ("goto", 3),
            # pc=7 exit:
            ("return", 2),
        ]
        vm.register(MethodDef("Lcom/bench/Main;", "bench", "()I", inner_loop, nregs=3, nargs=0, static=True))
        # Warmup
        vm.step_budget = None
        vm.invoke("Lcom/bench/Main;", "bench", "()I", [])

        times = []
        for _ in range(warm_runs):
            t0 = time.perf_counter()
            out = vm.invoke("Lcom/bench/Main;", "bench", "()I", [])
            dt = time.perf_counter() - t0
            assert out == calls
            times.append(dt)
        st = sorted(times)
        med = statistics.median(times)
        iqr = st[int(len(st) * 0.75)] - st[int(len(st) * 0.25)]
        return {"times_s": times, "median_s": med, "iqr_s": iqr, "min_s": st[0], "max_s": st[-1]}

    legacy = _measure_mode(False)
    gated = _measure_mode(True)
    overhead_pct = ((gated["median_s"] - legacy["median_s"]) / max(legacy["median_s"], 1e-9)) * 100.0
    return {"calls": calls, "warm_runs": warm_runs, "legacy": legacy, "gated": gated, "overhead_pct": overhead_pct}


def test_hook_gate_hotpath_overhead_under_15_pct():
    res = run_hook_gate_hotpath_benchmark(calls=1_000_000, warm_runs=5)
    assert res["overhead_pct"] < 15.0, res


if __name__ == "__main__":
    r = run_hook_gate_hotpath_benchmark()
    print(f"Calls/Run: {r['calls']:,} | Warm-Runs: {r['warm_runs']}")
    print(f"Legacy (gate=False): median={r['legacy']['median_s']:.4f}s IQR={r['legacy']['iqr_s']:.4f}s")
    print(f"Gated  (gate=True) : median={r['gated']['median_s']:.4f}s IQR={r['gated']['iqr_s']:.4f}s")
    print(f"Overhead: {r['overhead_pct']:+.2f}% (Soll < +15.00%)")
