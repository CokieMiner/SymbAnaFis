"""Common utilities for SymbAnaFis Python benchmarks and animated dashboards.

Provides canonical engine definitions, reusable zero-allocation output wrappers,
benchmark runner/verification, formatted metrics tables, Symbolica `.env`
license loading, adaptive 3/4-panel dashboards, and MP4 export.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import sys
from typing import Any, Callable

import matplotlib

matplotlib.use("Agg")

from matplotlib.colors import LinearSegmentedColormap
import matplotlib.gridspec as gridspec
import matplotlib.pyplot as plt
import numpy as np

# Ensure sibling imports work regardless of current working directory.
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from video_writer import save_animation_mp4

SetupFn = Callable[[], tuple[Callable[..., Any] | None, float]]


@dataclass(frozen=True)
class EngineSpec:
    """Configuration for a benchmarked symbolic/numeric engine."""

    name: str
    layout: str
    setup: SetupFn
    color: str
    show_panel: bool = True
    cmap: LinearSegmentedColormap | None = None


@dataclass
class EngineResult:
    """Measured timings, verification error, and visualization payload for one engine."""

    name: str
    prep_time: float
    run_time: float
    final_state: np.ndarray
    color: str
    show_panel: bool
    cmap: LinearSegmentedColormap | None = None
    payload: Any = None
    max_err: float | None = None


def add_common_args(parser: argparse.ArgumentParser) -> None:
    """Attach standard benchmark CLI flags."""
    parser.add_argument("--no-video", action="store_true", help="Skip MP4 dashboard generation")
    parser.add_argument(
        "--require-all",
        action="store_true",
        help="Abort if any configured engine is unavailable or fails",
    )


def default_engines(
    *,
    sympy: SetupFn,
    symengine: SetupFn,
    symbolica: SetupFn,
    symbanafis: Callable[[bool], tuple[Callable[..., Any] | None, float]],
    cmaps: dict[str, LinearSegmentedColormap] | None = None,
) -> list[EngineSpec]:
    """Build the canonical 5-engine benchmark roster in native memory layouts."""
    cm = cmaps or {}
    return [
        EngineSpec("SymPy (1T)", "soa", sympy, "#60a5fa", True, cm.get("sympy")),
        EngineSpec("SymEngine (LLVM 1T)", "aos", symengine, "#34d399", True, cm.get("symengine")),
        EngineSpec("Symbolica (JIT 1T)", "aos", symbolica, "#c084fc", True, cm.get("symbolica")),
        EngineSpec(
            "SymbAnaFis (JIT 1T)",
            "soa",
            lambda: symbanafis(False),
            "#f97316",
            False,
            cm.get("symbanafis_1t"),
        ),
        EngineSpec(
            "SymbAnaFis (JIT+Par)",
            "soa",
            lambda: symbanafis(True),
            "#fbbf24",
            True,
            cm.get("symbanafis"),
        ),
    ]


def run_benchmark_suite(
    engines: list[EngineSpec],
    *,
    simulate: Callable[[Callable[..., Any], str], tuple[float, np.ndarray]],
    record: Callable[[Callable[..., Any], str], Any],
    generate_video: bool,
    require_all: bool = False,
    warn_tol: float = 1e-6,
) -> list[EngineResult]:
    """Run all available engines, verify cross-engine agreement, and print summary."""
    results: list[EngineResult] = []
    for spec in engines:
        fn, prep_time = spec.setup()
        if fn is None:
            continue

        print(f"Running {spec.name}...")
        run_time, final_state = simulate(fn, spec.layout)
        print(f"   Execution time: {run_time:.4f}s")

        payload = record(fn, spec.layout) if (generate_video and spec.show_panel) else None
        results.append(
            EngineResult(
                name=spec.name,
                prep_time=prep_time,
                run_time=run_time,
                final_state=final_state,
                color=spec.color,
                show_panel=spec.show_panel,
                cmap=spec.cmap,
                payload=payload,
            )
        )

    if not results:
        print("No engines completed successfully.")
        return results

    if require_all and len(results) != len(engines):
        raise RuntimeError("Not all engines completed. Aborting to keep benchmark fair.")

    verify_agreement(results, warn_tol=warn_tol)
    print_metric_summary(results)
    return results


def aos_cached_caller(
    func: Callable[..., Any],
    n_cols: int,
    *,
    ping_pong: bool = False,
) -> Callable[[np.ndarray], np.ndarray]:
    """Wrap an AoS ``func(state, out=buf)`` evaluator with reusable `(N, n_cols)` buffers."""
    slots = 2 if ping_pong else 1
    bufs: list[np.ndarray] = []
    flip = 0

    def evaluate(state: np.ndarray) -> np.ndarray:
        nonlocal bufs, flip
        n = state.shape[0]
        if not bufs or bufs[0].shape[0] != n:
            bufs = [np.empty((n, n_cols), dtype=np.float64) for _ in range(slots)]
        out = bufs[flip]
        if ping_pong:
            flip ^= 1
        func(state, out=out)
        return out

    return evaluate


def soa_cached_caller(
    prog: Any,
    n_outputs: int,
    *,
    parallel: bool,
    ping_pong: bool = False,
) -> Callable[[list[np.ndarray]], tuple[np.ndarray, ...]]:
    """Wrap a SymbAnaFis ``Evaluator.evaluate_batch`` call with reusable SoA buffers."""
    slots = 2 if ping_pong else 1
    bufs: list[tuple[np.ndarray, ...]] = []
    flip = 0

    def evaluate(inputs: list[np.ndarray]) -> tuple[np.ndarray, ...]:
        nonlocal bufs, flip
        n = inputs[0].shape[0]
        if not bufs or bufs[0][0].shape[0] != n:
            bufs = [
                tuple(np.empty(n, dtype=np.float64) for _ in range(n_outputs))
                for _ in range(slots)
            ]
        out = bufs[flip]
        if ping_pong:
            flip ^= 1
        prog.evaluate_batch(inputs, out=out, parallel=parallel)
        return out

    return evaluate


def load_symbolica_license() -> bool:
    """Configure Symbolica's license key from `SYMBOLICA_LICENSE` or repo `.env`."""
    import symbolica

    key = os.environ.get("SYMBOLICA_LICENSE", "").strip()
    if not key:
        for parent in Path(__file__).resolve().parents:
            env_file = parent / ".env"
            if not env_file.is_file():
                continue
            for raw in env_file.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == "SYMBOLICA_LICENSE":
                    key = v.strip().strip('"').strip("'")
                    break
            if key:
                break
    if not key:
        return False
    try:
        symbolica.set_license_key(key)
        return True
    except Exception as exc:
        print(f"   Warning: Symbolica license key failed ({exc})")
        return False


def dark_glow_cmap(name: str, deep: str, mid: str, bright: str) -> LinearSegmentedColormap:
    """Create a dark-background density colormap matching the dashboard slate theme."""
    return LinearSegmentedColormap.from_list(name, ["#0b1120", deep, mid, bright])


def verify_agreement(results: list[EngineResult], *, warn_tol: float = 1e-6) -> None:
    """Compute max absolute final-state difference against the reference engine."""
    ref_entry = next(
        (r for r in results if r.name.startswith("SymPy")),
        results[0] if results else None,
    )
    if ref_entry is None:
        return
    ref = ref_entry.final_state
    for res in results:
        err = float(np.max(np.abs(res.final_state - ref)))
        res.max_err = err
        if err > warn_tol:
            print(
                f"   Warning: {res.name} diverges from {ref_entry.name} "
                f"(max |Δ| = {err:.3e})"
            )


def print_metric_summary(results: list[EngineResult]) -> None:
    """Print formatted metrics table comparing prep, run, total, speedup, and accuracy."""
    fastest_run = min((r.run_time for r in results if r.run_time > 0), default=0.0)
    slowest_run = max((r.run_time for r in results), default=0.0)
    has_err = any(r.max_err is not None for r in results)

    header = (
        "Metrics (preparation / execution / total / speedup vs slowest / max |Δ|)"
        if has_err
        else "Metrics (preparation / execution / total / speedup vs slowest)"
    )
    width = 88 if has_err else 74
    print(f"\n{header}")
    print("-" * width)
    for res in results:
        total = res.prep_time + res.run_time
        vs_slow = f"{slowest_run / res.run_time:6.1f}x" if res.run_time > 0 else "   inf"
        tag = " *" if fastest_run > 0 and res.run_time == fastest_run else "  "
        err_col = f"  err={res.max_err:>8.2e}" if (has_err and res.max_err is not None) else ""
        print(
            f"{res.name:<22} prep={res.prep_time:>8.4f}s  run={res.run_time:>8.4f}s  "
            f"total={total:>8.4f}s  {vs_slow}{tag}{err_col}"
        )
    print("-" * width)


def create_dashboard_figure(
    title: str,
    n_engines: int = 4,
    figsize: tuple[float, float] | None = None,
) -> tuple[plt.Figure, list[Any], Any]:
    """Create a dark-themed dashboard supporting up to 4 simulation panels + performance chart."""
    if n_engines <= 3:
        fig = plt.figure(figsize=figsize or (16, 9), facecolor="#0f172a")
        gs = gridspec.GridSpec(
            2,
            2,
            width_ratios=[1, 1],
            height_ratios=[1, 1],
            wspace=0.22,
            hspace=0.18,
            left=0.04,
            right=0.96,
            top=0.90,
            bottom=0.09,
        )
        sim_slots = [gs[0, 0], gs[0, 1], gs[1, 0]][:n_engines]
        perf_slot = gs[1, 1]
    else:
        fig = plt.figure(figsize=figsize or (19.2, 10.8), facecolor="#0f172a")
        gs_sim = gridspec.GridSpec(
            2,
            2,
            wspace=0.08,
            hspace=0.14,
            left=0.025,
            right=0.615,
            top=0.90,
            bottom=0.055,
        )
        gs_perf = gridspec.GridSpec(
            1,
            1,
            left=0.745,
            right=0.975,
            top=0.90,
            bottom=0.09,
        )
        sim_slots = [gs_sim[0, 0], gs_sim[0, 1], gs_sim[1, 0], gs_sim[1, 1]]
        perf_slot = gs_perf[0, 0]

    fig.suptitle(title, color="white", fontsize=20, fontweight="bold", y=0.965)
    return fig, sim_slots, perf_slot


def plot_stacked_performance_panel(
    ax: plt.Axes,
    results: list[EngineResult],
    title: str = "Performance Comparison",
) -> None:
    """Draw stacked horizontal bars comparing preparation vs execution time."""
    names = [r.name for r in results]
    r_times = [r.run_time for r in results]
    d_times = [r.prep_time for r in results]
    colors = [r.color for r in results]
    y_pos = np.arange(len(names))

    ax.set_facecolor("#1e293b")
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="#334155", linestyle="--", alpha=0.55)
    ax.barh(y_pos, d_times, align="center", color="#64748b", alpha=0.65, height=0.58, label="Prep")
    ax.barh(
        y_pos,
        r_times,
        left=d_times,
        align="center",
        color=colors,
        alpha=0.92,
        height=0.58,
        label="Run",
    )

    ax.set_yticks(y_pos)
    ax.set_yticklabels(names, color="white", fontweight="bold", fontsize=11)
    ax.invert_yaxis()
    ax.set_xlabel("Time (s) — lower is faster", color="#94a3b8", fontsize=11, labelpad=8)
    ax.set_title(title, color="white", fontweight="bold", fontsize=13, pad=10)
    ax.legend(facecolor="#0f172a", edgecolor="#475569", labelcolor="white", loc="lower right")

    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#475569")
    ax.spines["bottom"].set_color("#475569")
    ax.tick_params(colors="#94a3b8")

    totals = [d + r for d, r in zip(d_times, r_times)]
    max_tot = max(totals) if totals else 1.0
    ax.set_xlim(0, max_tot * 1.44)
    for i, total in enumerate(totals):
        speedup = f" ({max_tot / total:.1f}x)" if total > 0 and max_tot / total >= 1.05 else ""
        ax.text(
            total + max_tot * 0.02,
            i,
            f" {total:.4f}s{speedup}",
            color="white",
            va="center",
            fontweight="bold",
            fontsize=10,
        )


def save_benchmark_animation(
    ani: Any,
    filename: str,
    fps: int = 30,
    dpi: int = 100,
    cq: int = 24,
) -> Path:
    """Save an animation to the examples/videos directory using NVENC or CPU libx264."""
    video_dir = Path(__file__).resolve().parent.parent.parent / "videos"
    video_dir.mkdir(parents=True, exist_ok=True)
    out_path = video_dir / filename
    backend = save_animation_mp4(ani, out_path, fps=fps, dpi=dpi, cq=cq)
    print(f"Saved animation to {out_path} ({backend} encoder)")
    return out_path
