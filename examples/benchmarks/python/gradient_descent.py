"""Gradient Descent Benchmark and 3D Avalanche Dashboard.

Simulates an ensemble of particles rolling down a complex terrain surface
using gradient descent with adaptive step sizing: step = lr / (1 + ||grad||).

Compares symbolic differentiation, native compilation, and vectorized batch
evaluation across SymPy (NumPy/SciPy), SymEngine (LLVM), Symbolica (SymJIT),
SymbAnaFis (JIT 1T), and SymbAnaFis (JIT + Rayon).

Each engine runs in its native memory layout (SoA for SymPy/SymbAnaFis,
AoS `(N, 2)` for SymEngine/Symbolica) with zero per-step transpose copies,
lazy JIT/SIMD compilation timed inside `prep_time`, no video-recording work
inside the timed simulation loop, and automatic numerical cross-verification.

Terrain:
    h(x, y) = sin(x)*cos(y) + 0.1*(x^2 + y^2)
              - 0.2*cos(1.5*x - 1.0)*sin(2.0*y)
              + 0.2*erf(x/2.0)*erf(y/2.0)
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
import sys
import time
from typing import Any, Callable

import matplotlib.animation as animation
import numpy as np

try:
    from scipy.special import erf
except ImportError:
    erf = np.vectorize(math.erf)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_common import (
    EngineResult,
    add_common_args,
    aos_cached_caller,
    create_dashboard_figure,
    default_engines,
    load_symbolica_license,
    plot_stacked_performance_panel,
    run_benchmark_suite,
    save_benchmark_animation,
    soa_cached_caller,
)

# Benchmark configuration
N_BALLS = 50_000
STEPS = 300
LR = 0.05
LIMIT = 8.0

EXPR_STR = (
    "sin(x) * cos(y) + 0.1 * (x^2 + y^2) "
    "- 0.2 * cos(1.5 * x - 1.0) * sin(2.0 * y) "
    "+ 0.2 * erf(x / 2.0) * erf(y / 2.0)"
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Gradient Descent Terrain Benchmark")
    add_common_args(parser)
    parser.add_argument("--balls", type=int, default=N_BALLS)
    parser.add_argument("--steps", type=int, default=STEPS)
    args = parser.parse_args()

    n_balls, steps = args.balls, args.steps
    generate_video = not args.no_video

    print("Gradient Descent Terrain Benchmark")
    print(f"Particles: {n_balls:,} | Steps: {steps} | Learning rate: {LR}")
    print("-" * 56)

    rng = np.random.default_rng(42)
    n_a = n_balls // 2
    n_b = n_balls - n_a
    x0 = np.concatenate([rng.normal(-2.5, 0.8, n_a), rng.normal(2.5, 0.8, n_b)])
    y0 = np.concatenate([rng.normal(2.5, 0.8, n_a), rng.normal(-2.5, 0.8, n_b)])

    vis_count = min(2000, n_balls)
    vis_idx = np.linspace(0, n_balls - 1, vis_count, dtype=int)
    vx0, vy0 = x0[vis_idx], y0[vis_idx]

    engines = default_engines(
        sympy=setup_sympy,
        symengine=setup_symengine,
        symbolica=setup_symbolica,
        symbanafis=setup_symbanafis,
    )
    results = run_benchmark_suite(
        engines,
        simulate=lambda fn, layout: simulate_timed(fn, layout, x0, y0, steps),
        record=lambda fn, layout: record_history(fn, layout, vx0, vy0, steps),
        generate_video=generate_video,
        require_all=args.require_all,
    )
    if results and generate_video:
        render_dashboard(results, n_balls, steps)


def render_dashboard(results: list[EngineResult], n_balls: int, steps: int) -> None:
    sim_results = [r for r in results if r.show_panel]
    print("\nGenerating Multi-Engine 3D Dashboard Video...")
    fig, sim_slots, perf_slot = create_dashboard_figure(
        f"Gradient Descent Benchmark: {n_balls:,} Particles",
        n_engines=len(sim_results),
    )

    grid = np.linspace(-LIMIT, LIMIT, 50)
    xx, yy = np.meshgrid(grid, grid)
    zz = _terrain_z(xx, yy)

    subplots: list[dict[str, Any]] = []
    for slot, res in zip(sim_slots, sim_results):
        ax = fig.add_subplot(slot, projection="3d", facecolor="#0f172a")
        ax.set_facecolor("#0f172a")
        ax.plot_surface(
            xx,
            yy,
            zz,
            cmap="viridis",
            alpha=0.32,
            rstride=2,
            cstride=2,
            linewidth=0.25,
            edgecolor=(0.0, 1.0, 1.0, 0.08),
            antialiased=False,
        )

        hist = res.payload
        pts_x, pts_y = hist[0, :, 0], hist[0, :, 1]
        pts_z = _terrain_z(pts_x, pts_y) + 0.1
        scat = ax.scatter(pts_x, pts_y, pts_z, c=res.color, s=10, alpha=0.8, depthshade=False)

        ax.set_xlim(-LIMIT, LIMIT)
        ax.set_ylim(-LIMIT, LIMIT)
        ax.set_zlim(-3, 5)
        ax.set_axis_off()
        ax.view_init(elev=70, azim=-45)
        ax.set_title(res.name, color=res.color, fontsize=13, fontweight="bold")
        subplots.append({"ax": ax, "scat": scat, "hist": hist})

    ax_perf = fig.add_subplot(perf_slot, facecolor="#1e293b")
    plot_stacked_performance_panel(ax_perf, results, title="Prep + Run Time")

    def update(frame: int) -> list[Any]:
        idx = min(frame, steps - 1)
        for sub in subplots:
            hx = sub["hist"][idx, :, 0]
            hy = sub["hist"][idx, :, 1]
            hz = _terrain_z(hx, hy) + 0.1
            sub["scat"]._offsets3d = (hx, hy, hz)
            sub["ax"].view_init(elev=70, azim=-45 + frame * 0.1)
        return [sub["scat"] for sub in subplots]

    ani = animation.FuncAnimation(fig, update, frames=steps, interval=30, blit=False)
    save_benchmark_animation(ani, "gradient_descent_quad.mp4", fps=30, dpi=100, cq=24)


def _terrain_z(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    return (
        np.sin(x) * np.cos(y)
        + 0.1 * (x**2 + y**2)
        - 0.2 * np.cos(1.5 * x - 1.0) * np.sin(2.0 * y)
        + 0.2 * erf(x / 2.0) * erf(y / 2.0)
    )


def simulate_timed(
    eval_fn: Callable[..., Any],
    layout: str,
    x0: np.ndarray,
    y0: np.ndarray,
    steps: int,
) -> tuple[float, np.ndarray]:
    """Run the pure timed gradient-descent loop with zero video-recording overhead."""
    n_balls = x0.shape[0]
    grad_norm = np.empty(n_balls, dtype=np.float64)
    step_size = np.empty(n_balls, dtype=np.float64)

    if layout == "aos":
        state = np.ascontiguousarray(np.column_stack((x0, y0)))
        delta = np.empty_like(state)
        t0 = time.perf_counter()
        for _ in range(steps):
            grad = eval_fn(state)
            np.hypot(grad[:, 0], grad[:, 1], out=grad_norm)
            grad_norm += 1.0
            np.divide(LR, grad_norm, out=step_size)
            np.multiply(grad, step_size[:, None], out=delta)
            state -= delta
        return time.perf_counter() - t0, np.vstack((state[:, 0], state[:, 1]))

    x, y = x0.copy(), y0.copy()
    tmp = np.empty(n_balls, dtype=np.float64)
    t0 = time.perf_counter()
    for _ in range(steps):
        gx, gy = eval_fn(x, y)
        np.hypot(gx, gy, out=grad_norm)
        grad_norm += 1.0
        np.divide(LR, grad_norm, out=step_size)
        np.multiply(gx, step_size, out=tmp)
        x -= tmp
        np.multiply(gy, step_size, out=tmp)
        y -= tmp
    return time.perf_counter() - t0, np.vstack((x, y))


def record_history(
    eval_fn: Callable[..., Any],
    layout: str,
    vis_x: np.ndarray,
    vis_y: np.ndarray,
    steps: int,
) -> np.ndarray:
    """Replay the visualization subset outside the benchmark timer."""
    vis_count = vis_x.shape[0]
    history = np.empty((steps, vis_count, 2), dtype=np.float64)
    if layout == "aos":
        state = np.ascontiguousarray(np.column_stack((vis_x, vis_y)))
        for i in range(steps):
            history[i] = state
            grad = eval_fn(state)
            step = LR / (1.0 + np.hypot(grad[:, 0], grad[:, 1]))
            state -= grad * step[:, None]
        return history

    x, y = vis_x.copy(), vis_y.copy()
    for i in range(steps):
        history[i, :, 0], history[i, :, 1] = x, y
        gx, gy = eval_fn(x, y)
        step = LR / (1.0 + np.hypot(gx, gy))
        x -= gx * step
        y -= gy * step
    return history


def setup_sympy() -> tuple[Callable[..., Any] | None, float]:
    try:
        import scipy  # noqa: F401
        import sympy as sp

        print("SymPy: Setting up...")
        x, y = sp.symbols("x y")
        h = (
            sp.sin(x) * sp.cos(y)
            + 0.1 * (x**2 + y**2)
            - 0.2 * sp.cos(1.5 * x - 1.0) * sp.sin(2.0 * y)
            + 0.2 * sp.erf(x / 2.0) * sp.erf(y / 2.0)
        )

        diff_t0 = time.perf_counter()
        dh_dx, dh_dy = sp.diff(h, x), sp.diff(h, y)
        diff_time = time.perf_counter() - diff_t0

        comp_t0 = time.perf_counter()
        grad_fn = sp.lambdify([x, y], [dh_dx, dh_dy], modules=["numpy", "scipy"], cse=True)
        comp_time = time.perf_counter() - comp_t0
        print(f"   Diff: {diff_time * 1000:.2f} ms | Compile: {comp_time * 1000:.2f} ms")
        return grad_fn, diff_time + comp_time
    except Exception as exc:
        print(f"   SymPy not available ({exc}), skipping.")
        return None, 0.0


def setup_symengine() -> tuple[Callable[..., Any] | None, float]:
    try:
        import symengine as se

        print("SymEngine: Setting up...")
        x, y = se.symbols("x y")
        h = (
            se.sin(x) * se.cos(y)
            + 0.1 * (x**2 + y**2)
            - 0.2 * se.cos(1.5 * x - 1.0) * se.sin(2.0 * y)
            + 0.2 * se.erf(x / 2.0) * se.erf(y / 2.0)
        )

        diff_t0 = time.perf_counter()
        dh_dx, dh_dy = h.diff(x), h.diff(y)
        diff_time = time.perf_counter() - diff_t0

        comp_t0 = time.perf_counter()
        grad_fn = se.Lambdify([x, y], [dh_dx, dh_dy], backend="llvm", cse=True)
        comp_time = time.perf_counter() - comp_t0
        print(f"   Diff: {diff_time * 1000:.2f} ms | Compile: {comp_time * 1000:.2f} ms (LLVM + CSE)")
        return aos_cached_caller(grad_fn, 2), diff_time + comp_time
    except Exception as exc:
        print(f"   SymEngine not available ({exc}), skipping.")
        return None, 0.0


def setup_symbolica() -> tuple[Callable[..., Any] | None, float]:
    try:
        from symbolica import E, Expression, S

        print("Symbolica: Setting up...")
        load_symbolica_license()
        x, y = S("x"), S("y")
        h = E(EXPR_STR)

        diff_t0 = time.perf_counter()
        dh_dx, dh_dy = h.derivative(x), h.derivative(y)
        diff_time = time.perf_counter() - diff_t0

        comp_t0 = time.perf_counter()
        ev = Expression.evaluator_multiple([dh_dx, dh_dy], [x, y], jit_compile=True)
        ev.evaluate(np.zeros((16, 2), dtype=np.float64))
        comp_time = time.perf_counter() - comp_t0
        print(f"   Diff: {diff_time * 1000:.2f} ms | Compile: {comp_time * 1000:.2f} ms (SymJIT)")
        return ev.evaluate, diff_time + comp_time
    except Exception as exc:
        print(f"   Symbolica not available ({exc}), skipping.")
        return None, 0.0


def setup_symbanafis(parallel: bool = True) -> tuple[Callable[..., Any] | None, float]:
    try:
        from symb_anafis import Context, Evaluator, SimplificationSequence

        mode = "Multi-Output Native JIT + Rayon" if parallel else "Multi-Output Native JIT (1T)"
        print(f"SymbAnaFis ({'Par' if parallel else '1T'}): Setting up...")
        ctx = Context()
        x, y = ctx.symbols("x", "y")
        h = (
            x.sin() * y.cos()
            + 0.1 * (x**2 + y**2)
            - 0.2 * (1.5 * x - 1.0).cos() * (2.0 * y).sin()
            + 0.2 * (x / 2.0).erf() * (y / 2.0).erf()
        )

        diff_t0 = time.perf_counter()
        grad = h.gradient([x, y])
        diff_time = time.perf_counter() - diff_t0

        comp_t0 = time.perf_counter()
        opt = SimplificationSequence.compilation()
        dx_expr = opt.simplify(grad[0]).expression
        dy_expr = opt.simplify(grad[1]).expression
        prog = Evaluator([dx_expr, dy_expr], [x, y], backend="f64", native=True)
        warm = np.zeros(16, dtype=np.float64)
        prog.evaluate_batch([warm, warm], parallel=parallel)
        comp_time = time.perf_counter() - comp_t0
        print(f"   Diff: {diff_time * 1000:.2f} ms | Compile: {comp_time * 1000:.2f} ms ({mode})")

        caller = soa_cached_caller(prog, 2, parallel=parallel)
        return (lambda x_arr, y_arr: caller([x_arr, y_arr])), diff_time + comp_time
    except Exception as exc:
        print(f"   SymbAnaFis not available ({exc}), skipping.")
        return None, 0.0


if __name__ == "__main__":
    main()
