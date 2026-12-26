"""Aizawa Attractor Benchmark and 3D Flow Dashboard.

Simulates 3D particle trajectories flowing through the chaotic Aizawa attractor,
comparing evaluation speed across SymPy (NumPy), SymEngine (LLVM), Symbolica
(SymJIT), SymbAnaFis (JIT 1T), and SymbAnaFis (JIT + Rayon).

Each engine runs in its native memory layout (SoA for SymPy/SymbAnaFis,
AoS `(N, 3)` for SymEngine/Symbolica) with zero per-step transpose copies,
lazy JIT/SIMD compilation timed inside `prep_time`, no video-recording work
inside the timed simulation loop, and automatic numerical cross-verification.

System:
    dx/dt = (z - B) * x - D * y
    dy/dt = D * x + (z - B) * y
    dz/dt = C + A * z - z^3 / 3 - (x^2 + y^2) * (1 + E * z) + F * z * x^3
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
    default_engines,
    load_symbolica_license,
    plot_stacked_performance_panel,
    run_benchmark_suite,
    save_benchmark_animation,
    soa_cached_caller,
)

# Benchmark configuration
N_PARTICLES = 500_000
N_STEPS = 600
DT = 0.01

# Aizawa parameters
A, B, C, D, E_PARAM, F = 0.95, 0.7, 0.6, 3.5, 0.25, 0.1


def main() -> None:
    parser = argparse.ArgumentParser(description="Aizawa Attractor Benchmark")
    add_common_args(parser)
    parser.add_argument("--particles", type=int, default=N_PARTICLES)
    parser.add_argument("--steps", type=int, default=N_STEPS)
    args = parser.parse_args()

    n_particles, n_steps = args.particles, args.steps
    generate_video = not args.no_video

    print("Aizawa Attractor Benchmark")
    print(f"Particles: {n_particles:,} | Steps: {n_steps} | dt: {DT}")
    print("-" * 56)

    rng = np.random.default_rng(42)
    x0 = rng.normal(0.0, 0.1, n_particles)
    y0 = rng.normal(0.0, 0.1, n_particles)
    z0 = rng.normal(0.0, 0.5, n_particles)

    vis_count = min(10_000, n_particles)
    vis_idx = np.linspace(0, n_particles - 1, vis_count, dtype=int)
    vx0, vy0, vz0 = x0[vis_idx], y0[vis_idx], z0[vis_idx]

    engines = default_engines(
        sympy=setup_sympy,
        symengine=setup_symengine,
        symbolica=setup_symbolica,
        symbanafis=setup_symbanafis,
    )
    results = run_benchmark_suite(
        engines,
        simulate=lambda fn, layout: simulate_timed(fn, layout, x0, y0, z0, n_steps),
        record=lambda fn, layout: record_history(fn, layout, vx0, vy0, vz0, n_steps),
        generate_video=generate_video,
        require_all=args.require_all,
    )
    if results and generate_video:
        render_dashboard(results, n_particles, n_steps)


def render_dashboard(results: list[EngineResult], n_particles: int, n_steps: int) -> None:
    sim_results = [r for r in results if r.show_panel]
    print("\nGenerating Multi-Engine 3D Dashboard Video...")
    fig, sim_slots, perf_slot = create_dashboard_figure(
        f"Aizawa Attractor: {n_particles:,} Particles",
        n_engines=len(sim_results),
    )

    subplots: list[dict[str, Any]] = []
    for slot, res in zip(sim_slots, sim_results):
        hx, hy, hz = res.payload
        ax = fig.add_subplot(slot, projection="3d", facecolor="#0f172a")
        ax.set_facecolor("#0f172a")
        ax.set_xlim(-2, 2)
        ax.set_ylim(-2, 2)
        ax.set_zlim(-1, 3)
        ax.set_axis_off()
        ax.set_title(res.name, color=res.color, fontsize=13, fontweight="bold")

        scat = ax.scatter([], [], [], s=1, c=res.color, alpha=0.15, depthshade=False)
        subplots.append({"scat": scat, "hx": hx, "hy": hy, "hz": hz})

    ax_perf = fig.add_subplot(perf_slot, facecolor="#1e293b")
    plot_stacked_performance_panel(ax_perf, results, title="Prep + Simulation Time")

    def update(frame: int) -> list[Any]:
        idx = min(frame, n_steps - 1)
        for sub in subplots:
            sub["scat"]._offsets3d = (sub["hx"][idx], sub["hy"][idx], sub["hz"][idx])
        return []

    ani = animation.FuncAnimation(fig, update, frames=n_steps, interval=40, blit=False)
    save_benchmark_animation(ani, "aizawa_quad.mp4", fps=30, dpi=100, cq=24)


def simulate_timed(
    eval_fn: Callable[..., Any],
    layout: str,
    x0: np.ndarray,
    y0: np.ndarray,
    z0: np.ndarray,
    n_steps: int,
) -> tuple[float, np.ndarray]:
    """Run the pure timed Euler integration with zero video-recording overhead."""
    if layout == "aos":
        state = np.ascontiguousarray(np.column_stack((x0, y0, z0)))
        tmp = np.empty_like(state)
        t0 = time.perf_counter()
        for _ in range(n_steps):
            np.multiply(eval_fn(state), DT, out=tmp)
            state += tmp
        return time.perf_counter() - t0, np.vstack((state[:, 0], state[:, 1], state[:, 2]))

    x, y, z = x0.copy(), y0.copy(), z0.copy()
    tmp = np.empty(x0.shape[0], dtype=np.float64)
    t0 = time.perf_counter()
    for _ in range(n_steps):
        dx, dy, dz = eval_fn(x, y, z)
        np.multiply(dx, DT, out=tmp)
        x += tmp
        np.multiply(dy, DT, out=tmp)
        y += tmp
        np.multiply(dz, DT, out=tmp)
        z += tmp
    return time.perf_counter() - t0, np.vstack((x, y, z))


def record_history(
    eval_fn: Callable[..., Any],
    layout: str,
    vis_x: np.ndarray,
    vis_y: np.ndarray,
    vis_z: np.ndarray,
    n_steps: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Replay the visualization subset outside the benchmark timer."""
    vis_count = vis_x.shape[0]
    hx = np.empty((n_steps, vis_count), dtype=np.float64)
    hy = np.empty((n_steps, vis_count), dtype=np.float64)
    hz = np.empty((n_steps, vis_count), dtype=np.float64)

    if layout == "aos":
        state = np.ascontiguousarray(np.column_stack((vis_x, vis_y, vis_z)))
        for i in range(n_steps):
            hx[i], hy[i], hz[i] = state[:, 0], state[:, 1], state[:, 2]
            state += eval_fn(state) * DT
        return hx, hy, hz

    x, y, z = vis_x.copy(), vis_y.copy(), vis_z.copy()
    for i in range(n_steps):
        hx[i], hy[i], hz[i] = x, y, z
        dx, dy, dz = eval_fn(x, y, z)
        x += dx * DT
        y += dy * DT
        z += dz * DT
    return hx, hy, hz


def setup_sympy() -> tuple[Callable[..., Any] | None, float]:
    try:
        import sympy as sp

        print("SymPy: Setting up...")
        t0 = time.perf_counter()

        x, y, z = sp.symbols("x y z")
        dx = (z - B) * x - D * y
        dy = D * x + (z - B) * y
        dz = C + A * z - z**3 / 3 - (x**2 + y**2) * (1 + E_PARAM * z) + F * z * x**3

        func = sp.lambdify([x, y, z], [dx, dy, dz], "numpy", cse=True)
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

        x, y, z = se.symbols("x y z")
        dx = (z - B) * x - D * y
        dy = D * x + (z - B) * y
        dz = C + A * z - z**3 / 3 - (x**2 + y**2) * (1 + E_PARAM * z) + F * z * x**3

        func = se.Lambdify([x, y, z], [dx, dy, dz], backend="llvm", cse=True)
        setup_time = time.perf_counter() - t0
        print(f"   Setup: {setup_time * 1000:.2f} ms (LLVM + CSE)")
        return aos_cached_caller(func, 3), setup_time
    except Exception as exc:
        print(f"   SymEngine not available ({exc}), skipping.")
        return None, 0.0


def setup_symbolica() -> tuple[Callable[..., Any] | None, float]:
    try:
        from symbolica import E, Expression, S

        print("Symbolica: Setting up...")
        load_symbolica_license()
        t0 = time.perf_counter()

        x, y, z = S("x"), S("y"), S("z")
        ex_dx = E(f"(z - {B}) * x - {D} * y")
        ex_dy = E(f"{D} * x + (z - {B}) * y")
        ex_dz = E(f"{C} + {A}*z - z^3/3 - (x^2 + y^2) * (1 + {E_PARAM}*z) + {F} * z * x^3")

        ev = Expression.evaluator_multiple([ex_dx, ex_dy, ex_dz], [x, y, z], jit_compile=True)
        ev.evaluate(np.zeros((16, 3), dtype=np.float64))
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
        x, y, z = ctx.symbols("x", "y", "z")
        opt = SimplificationSequence.compilation()
        ex_dx = opt.simplify((z - B) * x - D * y).expression
        ex_dy = opt.simplify(D * x + (z - B) * y).expression
        ex_dz = opt.simplify(
            C + A * z - z**3 / 3 - (x**2 + y**2) * (1 + E_PARAM * z) + F * z * x**3
        ).expression

        prog = Evaluator([ex_dx, ex_dy, ex_dz], [x, y, z], backend="f64", native=True)
        warm = np.zeros(16, dtype=np.float64)
        prog.evaluate_batch([warm, warm, warm], parallel=parallel)
        setup_time = time.perf_counter() - t0
        print(f"   Setup: {setup_time * 1000:.3f} ms ({mode})")

        caller = soa_cached_caller(prog, 3, parallel=parallel)
        return (lambda x_arr, y_arr, z_arr: caller([x_arr, y_arr, z_arr])), setup_time
    except Exception as exc:
        print(f"   SymbAnaFis not available ({exc}), skipping.")
        return None, 0.0


if __name__ == "__main__":
    main()
