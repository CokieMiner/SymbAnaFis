"""Clifford Attractor Benchmark and Multi-Engine Dashboard.

Compares numerical simulation of the 2D Clifford chaotic attractor across
SymPy (NumPy), SymEngine (LLVM), Symbolica (SymJIT), SymbAnaFis (JIT 1T),
and SymbAnaFis (JIT + Rayon).

Each engine runs in its native memory layout (SoA for SymPy/SymbAnaFis,
AoS `(N, 2)` for SymEngine/Symbolica) with zero per-step transpose copies,
lazy JIT/SIMD compilation timed inside `prep_time`, no video-recording work
inside the timed simulation loop, and automatic numerical cross-verification.

Equations:
    x_{n+1} = sin(a * y) + c * cos(a * x)
    y_{n+1} = sin(b * x) + d * cos(b * y)
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import time
from typing import Any, Callable

import matplotlib.animation as animation
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_common import (
    EngineResult,
    add_common_args,
    aos_cached_caller,
    create_dashboard_figure,
    dark_glow_cmap,
    default_engines,
    load_symbolica_license,
    plot_stacked_performance_panel,
    run_benchmark_suite,
    save_benchmark_animation,
    soa_cached_caller,
)

# Benchmark configuration
N_PARTICLES = 1_000_000
N_STEPS = 50
INTERP_FRAMES = 20
HIST_BINS = 420
AXIS_RANGE = (-2.5, 2.5)
A, B, C, D = -1.4, 1.6, 1.0, 0.7


def main() -> None:
    parser = argparse.ArgumentParser(description="Clifford Attractor Benchmark")
    add_common_args(parser)
    parser.add_argument("--particles", type=int, default=N_PARTICLES)
    parser.add_argument("--steps", type=int, default=N_STEPS)
    args = parser.parse_args()

    n_particles, n_steps = args.particles, args.steps
    generate_video = not args.no_video

    print("Clifford Attractor Benchmark")
    print(f"Particles: {n_particles:,} | Steps: {n_steps}")
    print("-" * 56)

    rng = np.random.default_rng(42)
    initial_x = rng.uniform(-2.0, 2.0, n_particles)
    initial_y = rng.uniform(-2.0, 2.0, n_particles)

    vis_count = min(100_000, n_particles)
    vis_idx = np.linspace(0, n_particles - 1, vis_count, dtype=int)
    vis_x0, vis_y0 = initial_x[vis_idx], initial_y[vis_idx]

    cmaps = {
        "sympy": dark_glow_cmap("sympy_dark", "#1d4ed8", "#60a5fa", "#e0f2fe"),
        "symengine": dark_glow_cmap("symengine_dark", "#047857", "#34d399", "#d1fae5"),
        "symbolica": dark_glow_cmap("symbolica_dark", "#6d28d9", "#c084fc", "#f3e8ff"),
        "symbanafis": dark_glow_cmap("symbanafis_dark", "#b45309", "#fbbf24", "#fef9c3"),
    }
    engines = default_engines(
        sympy=setup_sympy,
        symengine=setup_symengine,
        symbolica=setup_symbolica,
        symbanafis=setup_symbanafis,
        cmaps=cmaps,
    )

    # Chaotic 50-step map amplifies ~0.5 ULP trig differences (NumAnaFis vs libm) to ~1e-6.
    results = run_benchmark_suite(
        engines,
        simulate=lambda fn, layout: simulate_timed(fn, layout, initial_x, initial_y, n_steps),
        record=lambda fn, layout: record_history(fn, layout, vis_x0, vis_y0, n_steps),
        generate_video=generate_video,
        require_all=args.require_all,
        warn_tol=1e-5,
    )
    if results and generate_video:
        render_dashboard(results, n_particles, n_steps)


def render_dashboard(results: list[EngineResult], n_particles: int, n_steps: int) -> None:
    sim_results = [r for r in results if r.show_panel]
    print("\nGenerating Multi-Engine Dashboard Video (fast 2D density raster)...")
    fig, sim_slots, perf_slot = create_dashboard_figure(
        f"Clifford Attractor: {n_particles:,} Particles",
        n_engines=len(sim_results),
    )

    subplots: list[dict[str, Any]] = []
    for slot, res in zip(sim_slots, sim_results):
        hx, hy = res.payload
        ax = fig.add_subplot(slot, facecolor="#0b1120")
        ax.set_xticks([])
        ax.set_yticks([])
        for spine in ax.spines.values():
            spine.set_color("#1e293b")
            spine.set_linewidth(1.2)
        ax.set_title(res.name, color=res.color, fontsize=13, fontweight="bold", pad=8)

        init_img = _rasterize_density(hx[0], hy[0])
        im = ax.imshow(
            init_img,
            origin="lower",
            extent=[AXIS_RANGE[0], AXIS_RANGE[1], AXIS_RANGE[0], AXIS_RANGE[1]],
            cmap=res.cmap,
            interpolation="bilinear",
            vmin=0.0,
            vmax=max(float(init_img.max()), 3.5),
        )
        subplots.append({"im": im, "hx": hx, "hy": hy})

    ax_perf = fig.add_subplot(perf_slot, facecolor="#1e293b")
    plot_stacked_performance_panel(ax_perf, results, title="Prep + Simulation Time")

    total_frames = max(1, (n_steps - 1) * INTERP_FRAMES)

    def update(frame: int) -> list[Any]:
        curr_idx = min(frame // INTERP_FRAMES, n_steps - 1)
        alpha = (frame % INTERP_FRAMES) / INTERP_FRAMES
        next_idx = min(curr_idx + 1, n_steps - 1)
        artists = []
        for sub in subplots:
            x0, y0 = sub["hx"][curr_idx], sub["hy"][curr_idx]
            x1, y1 = sub["hx"][next_idx], sub["hy"][next_idx]
            sub["im"].set_data(_rasterize_density(x0 + alpha * (x1 - x0), y0 + alpha * (y1 - y0)))
            artists.append(sub["im"])
        return artists

    ani = animation.FuncAnimation(fig, update, frames=total_frames, interval=30, blit=True)
    save_benchmark_animation(ani, "clifford_quad.mp4", fps=30, dpi=100, cq=24)


def _rasterize_density(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    hist, _, _ = np.histogram2d(y, x, bins=HIST_BINS, range=[AXIS_RANGE, AXIS_RANGE])
    return np.log1p(hist)


def simulate_timed(
    step_fn: Callable[..., Any],
    layout: str,
    initial_x: np.ndarray,
    initial_y: np.ndarray,
    n_steps: int,
) -> tuple[float, np.ndarray]:
    """Run the pure timed simulation with zero video-recording overhead."""
    if layout == "aos":
        state = np.ascontiguousarray(np.column_stack((initial_x, initial_y)))
        t0 = time.perf_counter()
        for _ in range(n_steps):
            state = step_fn(state)
        return time.perf_counter() - t0, np.vstack((state[:, 0], state[:, 1]))

    x, y = initial_x.copy(), initial_y.copy()
    t0 = time.perf_counter()
    for _ in range(n_steps):
        x, y = step_fn(x, y)
    return time.perf_counter() - t0, np.vstack((x, y))


def record_history(
    step_fn: Callable[..., Any],
    layout: str,
    vis_x: np.ndarray,
    vis_y: np.ndarray,
    n_steps: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Replay the visualization subset outside the benchmark timer."""
    vis_count = vis_x.shape[0]
    hx = np.empty((n_steps, vis_count), dtype=np.float64)
    hy = np.empty((n_steps, vis_count), dtype=np.float64)
    if layout == "aos":
        state = np.ascontiguousarray(np.column_stack((vis_x, vis_y)))
        for i in range(n_steps):
            hx[i], hy[i] = state[:, 0], state[:, 1]
            state = step_fn(state)
        return hx, hy

    x, y = vis_x.copy(), vis_y.copy()
    for i in range(n_steps):
        hx[i], hy[i] = x, y
        x, y = step_fn(x, y)
    return hx, hy


def setup_sympy() -> tuple[Callable[..., Any] | None, float]:
    try:
        import sympy as sp

        print("SymPy: Setting up...")
        t0 = time.perf_counter()

        x, y, a, b, c, d = sp.symbols("x y a b c d")
        subs = {a: A, b: B, c: C, d: D}
        eq_x = (sp.sin(a * y) + c * sp.cos(a * x)).subs(subs)
        eq_y = (sp.sin(b * x) + d * sp.cos(b * y)).subs(subs)

        func = sp.lambdify([x, y], [eq_x, eq_y], "numpy", cse=True)
        setup_time = time.perf_counter() - t0
        print(f"   Setup: {setup_time * 1000:.2f} ms")
        return func, setup_time
    except Exception as exc:
        print(f"   SymPy not available ({exc}), skipping.")
        return None, 0.0


def setup_symengine() -> tuple[Callable[..., Any] | None, float]:
    try:
        import symengine as se

        print("SymEngine: Setting up...")
        t0 = time.perf_counter()

        x, y, a, b, c, d = se.symbols("x y a b c d")
        subs = {a: A, b: B, c: C, d: D}
        eq_x = (se.sin(a * y) + c * se.cos(a * x)).subs(subs)
        eq_y = (se.sin(b * x) + d * se.cos(b * y)).subs(subs)

        func = se.Lambdify([x, y], [eq_x, eq_y], backend="llvm", cse=True)
        setup_time = time.perf_counter() - t0
        print(f"   Setup: {setup_time * 1000:.2f} ms (LLVM + CSE)")
        return aos_cached_caller(func, 2, ping_pong=True), setup_time
    except Exception as exc:
        print(f"   SymEngine not available ({exc}), skipping.")
        return None, 0.0


def setup_symbolica() -> tuple[Callable[..., Any] | None, float]:
    try:
        from symbolica import E, Expression, S

        print("Symbolica: Setting up...")
        load_symbolica_license()
        t0 = time.perf_counter()

        x, y = S("x"), S("y")
        eq_x = E(f"sin({A}*y) + {C}*cos({A}*x)")
        eq_y = E(f"sin({B}*x) + {D}*cos({B}*y)")

        ev = Expression.evaluator_multiple([eq_x, eq_y], [x, y], jit_compile=True)
        ev.evaluate(np.zeros((16, 2), dtype=np.float64))
        setup_time = time.perf_counter() - t0
        print(f"   Setup: {setup_time * 1000:.2f} ms (SymJIT)")
        return ev.evaluate, setup_time
    except Exception as exc:
        print(f"   Symbolica not available ({exc}), skipping.")
        return None, 0.0


def setup_symbanafis(parallel: bool = True) -> tuple[Callable[..., Any] | None, float]:
    try:
        from symb_anafis import Context, Evaluator, SimplificationSequence

        mode = "Multi-Output Native JIT + Rayon" if parallel else "Multi-Output Native JIT (1T)"
        print(f"SymbAnaFis ({'Par' if parallel else '1T'}): Setting up...")
        t0 = time.perf_counter()

        ctx = Context()
        x, y = ctx.symbols("x", "y")
        opt = SimplificationSequence.compilation()
        e_x = opt.simplify((A * y).sin() + C * (A * x).cos()).expression
        e_y = opt.simplify((B * x).sin() + D * (B * y).cos()).expression

        prog = Evaluator([e_x, e_y], [x, y], backend="f64", native=True)
        warm = np.zeros(16, dtype=np.float64)
        prog.evaluate_batch([warm, warm], parallel=parallel)
        setup_time = time.perf_counter() - t0
        print(f"   Setup: {setup_time * 1000:.3f} ms ({mode})")

        caller = soa_cached_caller(prog, 2, parallel=parallel, ping_pong=True)
        return (lambda x_arr, y_arr: caller([x_arr, y_arr])), setup_time
    except Exception as exc:
        print(f"   SymbAnaFis not available ({exc}), skipping.")
        return None, 0.0


if __name__ == "__main__":
    main()
