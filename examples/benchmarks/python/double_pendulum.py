"""Double Pendulum Benchmark and Chaotic Dynamics Dashboard.

Derives the equations of motion for an ideal double pendulum symbolically
from the Lagrangian L = T - V, inverts the 2x2 mass matrix symbolically
via Cramer's rule, and integrates trajectories using RK4.

Compares analytical derivation, compilation, and numerical evaluation speed
across SymPy (NumPy), SymEngine (LLVM), Symbolica (SymJIT), SymbAnaFis
(JIT 1T), and SymbAnaFis (JIT + Rayon).

Each engine derives the exact same raw Euler-Lagrange + Cramer expressions,
runs in its native memory layout (SoA `(4, N)` for SymPy/SymbAnaFis, AoS
`(N, 4)` for SymEngine/Symbolica) with zero per-step transpose copies, times
lazy JIT/SIMD compilation inside `prep_time`, keeps video recording outside
the timed simulation loop, and verifies numerical agreement across engines.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import time
from typing import Any, Callable

import matplotlib.animation as animation
from matplotlib.collections import LineCollection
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
N_PENDULUMS = 50_000
N_STEPS = 600
DT = 0.01
AXIS_LIMIT = 2.5

# Physical constants
G = 9.81
L1, L2 = 1.0, 1.0
M1, M2 = 1.0, 1.0
DAMPING = 0.9995


def main() -> None:
    parser = argparse.ArgumentParser(description="Double Pendulum Benchmark")
    add_common_args(parser)
    parser.add_argument("--pendulums", type=int, default=N_PENDULUMS)
    parser.add_argument("--steps", type=int, default=N_STEPS)
    args = parser.parse_args()

    n_pendulums, n_steps = args.pendulums, args.steps
    generate_video = not args.no_video

    print("Double Pendulum Benchmark (Symbolic Lagrangian + RK4)")
    print(f"Pendulums: {n_pendulums:,} | Steps: {n_steps} | dt: {DT}")
    print("-" * 56)

    rng = np.random.default_rng(42)
    initial_states = np.zeros((4, n_pendulums), dtype=np.float64)
    initial_states[0] = np.pi * 0.75 + rng.uniform(-0.02, 0.02, n_pendulums)
    initial_states[1] = np.pi * 0.75 + rng.uniform(-0.02, 0.02, n_pendulums)

    vis_count = min(50, n_pendulums)
    vis_idx = np.linspace(0, n_pendulums - 1, vis_count, dtype=int)
    vis_initial = np.ascontiguousarray(initial_states[:, vis_idx])

    engines = default_engines(
        sympy=setup_sympy,
        symengine=setup_symengine,
        symbolica=setup_symbolica,
        symbanafis=setup_symbanafis,
    )
    results = run_benchmark_suite(
        engines,
        simulate=lambda fn, layout: simulate_timed(fn, layout, initial_states, n_steps),
        record=lambda fn, layout: record_history(fn, layout, vis_initial, n_steps),
        generate_video=generate_video,
        require_all=args.require_all,
    )
    if results and generate_video:
        render_dashboard(results, n_pendulums, n_steps)


def render_dashboard(results: list[EngineResult], n_pendulums: int, n_steps: int) -> None:
    sim_results = [r for r in results if r.show_panel]
    print("\nGenerating Multi-Engine Dashboard Video (vectorized LineCollection)...")
    fig, sim_slots, perf_slot = create_dashboard_figure(
        f"Double Pendulum Benchmark: {n_pendulums:,} Pendulums",
        n_engines=len(sim_results),
    )

    subplots: list[dict[str, Any]] = []
    for slot, res in zip(sim_slots, sim_results):
        ax = fig.add_subplot(slot, facecolor="#0f172a")
        ax.set_xlim(-AXIS_LIMIT, AXIS_LIMIT)
        ax.set_ylim(-AXIS_LIMIT, AXIS_LIMIT)
        ax.set_aspect("equal")
        ax.axis("off")
        ax.set_title(res.name, color=res.color, fontsize=13, fontweight="bold")

        lc = LineCollection([], colors=res.color, alpha=0.4, linewidths=1.5)
        ax.add_collection(lc)
        b1 = ax.scatter([], [], s=12, c="white", alpha=0.65, zorder=3)
        b2 = ax.scatter([], [], s=24, c=res.color, alpha=0.85, zorder=4)
        subplots.append({"lc": lc, "b1": b1, "b2": b2, "hist": res.payload})

    ax_perf = fig.add_subplot(perf_slot, facecolor="#1e293b")
    plot_stacked_performance_panel(ax_perf, results, title="Prep + RK4 Loop Time")

    def update(frame: int) -> list[Any]:
        artists = []
        for sub in subplots:
            hist = sub["hist"]
            state = hist[min(frame, hist.shape[0] - 1)]
            th1, th2 = state[0], state[1]
            x1 = L1 * np.sin(th1)
            y1 = -L1 * np.cos(th1)
            x2 = x1 + L2 * np.sin(th2)
            y2 = y1 - L2 * np.cos(th2)

            segs = np.zeros((th1.shape[0], 3, 2), dtype=np.float64)
            segs[:, 1, 0], segs[:, 1, 1] = x1, y1
            segs[:, 2, 0], segs[:, 2, 1] = x2, y2
            sub["lc"].set_segments(segs)
            sub["b1"].set_offsets(np.column_stack((x1, y1)))
            sub["b2"].set_offsets(np.column_stack((x2, y2)))
            artists.extend((sub["lc"], sub["b1"], sub["b2"]))
        return artists

    ani = animation.FuncAnimation(fig, update, frames=n_steps, interval=30, blit=True)
    save_benchmark_animation(ani, "double_pendulum_quad.mp4", fps=30, dpi=100, cq=24)


def simulate_timed(
    eval_fn: Callable[..., Any],
    layout: str,
    initial_states: np.ndarray,
    n_steps: int,
) -> tuple[float, np.ndarray]:
    """Run the pure timed RK4 simulation with zero video-recording overhead."""
    if layout == "aos":
        states = np.ascontiguousarray(initial_states.T)
        bufs = tuple(np.empty_like(states) for _ in range(6))
        t0 = time.perf_counter()
        for _ in range(n_steps):
            _rk4_step_aos(eval_fn, states, *bufs)
        return time.perf_counter() - t0, np.ascontiguousarray(states.T)

    states = initial_states.copy()
    bufs = tuple(np.empty_like(states) for _ in range(6))
    t0 = time.perf_counter()
    for _ in range(n_steps):
        _rk4_step_soa(eval_fn, states, *bufs)
    return time.perf_counter() - t0, states


def record_history(
    eval_fn: Callable[..., Any],
    layout: str,
    vis_states: np.ndarray,
    n_steps: int,
) -> np.ndarray:
    """Replay the visualization subset outside the benchmark timer."""
    vis_count = vis_states.shape[1]
    history = np.empty((n_steps, 4, vis_count), dtype=np.float64)
    if layout == "aos":
        states = np.ascontiguousarray(vis_states.T)
        bufs = tuple(np.empty_like(states) for _ in range(6))
        for i in range(n_steps):
            history[i] = states.T
            _rk4_step_aos(eval_fn, states, *bufs)
        return history

    states = vis_states.copy()
    bufs = tuple(np.empty_like(states) for _ in range(6))
    for i in range(n_steps):
        history[i] = states
        _rk4_step_soa(eval_fn, states, *bufs)
    return history


def _rk4_step_soa(
    eval_fn: Callable[..., Any],
    states: np.ndarray,
    k1: np.ndarray,
    k2: np.ndarray,
    k3: np.ndarray,
    k4: np.ndarray,
    temp: np.ndarray,
    acc: np.ndarray,
) -> None:
    dt_half = DT * 0.5
    dt_sixth = DT / 6.0

    a1, a2 = eval_fn(states)
    k1[0], k1[1], k1[2], k1[3] = states[2], states[3], a1, a2

    np.multiply(k1, dt_half, out=acc)
    np.add(states, acc, out=temp)
    a1, a2 = eval_fn(temp)
    k2[0], k2[1], k2[2], k2[3] = temp[2], temp[3], a1, a2

    np.multiply(k2, dt_half, out=acc)
    np.add(states, acc, out=temp)
    a1, a2 = eval_fn(temp)
    k3[0], k3[1], k3[2], k3[3] = temp[2], temp[3], a1, a2

    np.multiply(k3, DT, out=acc)
    np.add(states, acc, out=temp)
    a1, a2 = eval_fn(temp)
    k4[0], k4[1], k4[2], k4[3] = temp[2], temp[3], a1, a2

    np.add(k2, k3, out=acc)
    acc *= 2.0
    acc += k1
    acc += k4
    acc *= dt_sixth
    states += acc
    states[2] *= DAMPING
    states[3] *= DAMPING


def _rk4_step_aos(
    eval_fn: Callable[..., Any],
    states: np.ndarray,
    k1: np.ndarray,
    k2: np.ndarray,
    k3: np.ndarray,
    k4: np.ndarray,
    temp: np.ndarray,
    acc: np.ndarray,
) -> None:
    dt_half = DT * 0.5
    dt_sixth = DT / 6.0

    k1[:, :2] = states[:, 2:]
    k1[:, 2:] = eval_fn(states)

    np.multiply(k1, dt_half, out=acc)
    np.add(states, acc, out=temp)
    k2[:, :2] = temp[:, 2:]
    k2[:, 2:] = eval_fn(temp)

    np.multiply(k2, dt_half, out=acc)
    np.add(states, acc, out=temp)
    k3[:, :2] = temp[:, 2:]
    k3[:, 2:] = eval_fn(temp)

    np.multiply(k3, DT, out=acc)
    np.add(states, acc, out=temp)
    k4[:, :2] = temp[:, 2:]
    k4[:, 2:] = eval_fn(temp)

    np.add(k2, k3, out=acc)
    acc *= 2.0
    acc += k1
    acc += k4
    acc *= dt_sixth
    states += acc
    states[:, 2:] *= DAMPING


def setup_sympy() -> tuple[Callable[..., Any] | None, float]:
    try:
        import sympy as sp

        print("SymPy: Setting up...")
        t0 = time.perf_counter()
        vars_state = sp.symbols("th1 th2 w1 w2")
        vars_param = sp.symbols("m1 m2 L1 L2 g")
        a1, a2 = _euler_lagrange_accelerations(
            vars_state, vars_param, sp.cos, sp.sin, sp.diff, 0.5
        )
        subs = dict(zip(vars_param, (M1, M2, L1, L2, G)))
        func = sp.lambdify(vars_state, [a1.subs(subs), a2.subs(subs)], "numpy", cse=True)
        setup_time = time.perf_counter() - t0
        print(f"   Setup: {setup_time * 1000:.2f} ms")
        return (lambda s: func(s[0], s[1], s[2], s[3])), setup_time
    except Exception as exc:
        print(f"   SymPy not available ({exc}), skipping.")
        return None, 0.0


def setup_symengine() -> tuple[Callable[..., Any] | None, float]:
    try:
        import symengine as se

        print("SymEngine: Setting up...")
        t0 = time.perf_counter()
        vars_state = se.symbols("th1 th2 w1 w2")
        vars_param = se.symbols("m1 m2 L1 L2 g")
        a1, a2 = _euler_lagrange_accelerations(
            vars_state, vars_param, se.cos, se.sin, lambda e, v: e.diff(v), 0.5
        )
        subs = dict(zip(vars_param, (M1, M2, L1, L2, G)))
        func = se.Lambdify(vars_state, [a1.subs(subs), a2.subs(subs)], backend="llvm", cse=True)
        setup_time = time.perf_counter() - t0
        print(f"   Setup: {setup_time * 1000:.2f} ms (LLVM + CSE)")
        return aos_cached_caller(func, 2), setup_time
    except Exception as exc:
        print(f"   SymEngine not available ({exc}), skipping.")
        return None, 0.0


def setup_symbolica() -> tuple[Callable[..., Any] | None, float]:
    try:
        from symbolica import E, Expression, S

        print("Symbolica: Setting up...")
        load_symbolica_license()
        t0 = time.perf_counter()
        vars_state = (S("th1"), S("th2"), S("w1"), S("w2"))
        vars_param = (S("m1"), S("m2"), S("L1"), S("L2"), S("g"))
        a1, a2 = _euler_lagrange_accelerations(
            vars_state,
            vars_param,
            lambda e: e.cos(),
            lambda e: e.sin(),
            lambda e, v: e.derivative(v),
            E("1/2"),
        )
        for sym, val in zip(vars_param, (M1, M2, L1, L2, G)):
            val_e = E(str(val))
            a1 = a1.replace(sym, val_e)
            a2 = a2.replace(sym, val_e)

        ev = Expression.evaluator_multiple([a1, a2], list(vars_state), jit_compile=True)
        ev.evaluate(np.zeros((16, 4), dtype=np.float64))
        setup_time = time.perf_counter() - t0
        print(f"   Setup: {setup_time * 1000:.2f} ms (SymJIT)")
        return ev.evaluate, setup_time
    except Exception as exc:
        print(f"   Symbolica not available ({exc}), skipping.")
        return None, 0.0


def setup_symbanafis(parallel: bool = True) -> tuple[Callable[..., Any] | None, float]:
    try:
        from symb_anafis import Context, Evaluator, Expr, SimplificationSequence, Substitutions

        mode = "Multi-Output Native JIT + Rayon" if parallel else "Multi-Output Native JIT (1T)"
        print(f"SymbAnaFis ({'Par' if parallel else '1T'}): Setting up...")
        t0 = time.perf_counter()

        ctx = Context()
        vars_state = ctx.symbols("th1", "th2", "w1", "w2")
        vars_param = ctx.symbols("m1", "m2", "L1", "L2", "g")
        a1, a2 = _euler_lagrange_accelerations(
            vars_state,
            vars_param,
            lambda e: e.cos(),
            lambda e: e.sin(),
            lambda e, v: e.derivative(v),
            Expr(1) / 2,
        )
        subs = Substitutions(dict(zip(vars_param, (M1, M2, L1, L2, G))))
        opt = SimplificationSequence.compilation()
        a1 = opt.simplify(subs.apply(a1)).expression
        a2 = opt.simplify(subs.apply(a2)).expression

        prog = Evaluator([a1, a2], list(vars_state), backend="f64", native=True)
        warm = np.zeros(16, dtype=np.float64)
        prog.evaluate_batch([warm, warm, warm, warm], parallel=parallel)
        setup_time = time.perf_counter() - t0
        print(f"   Setup: {setup_time * 1000:.2f} ms ({mode})")

        caller = soa_cached_caller(prog, 2, parallel=parallel)
        return (lambda s: caller([s[0], s[1], s[2], s[3]])), setup_time
    except Exception as exc:
        print(f"   SymbAnaFis not available ({exc}), skipping.")
        return None, 0.0


def _euler_lagrange_accelerations(
    vars_state: tuple[Any, ...],
    vars_param: tuple[Any, ...],
    cos_fn: Callable[[Any], Any],
    sin_fn: Callable[[Any], Any],
    diff_fn: Callable[[Any, Any], Any],
    half: Any,
) -> tuple[Any, Any]:
    """Derive raw double-pendulum angular accelerations via Euler-Lagrange + Cramer's rule."""
    th1, th2, w1, w2 = vars_state
    m1, m2, l1, l2, g = vars_param

    y1 = -l1 * cos_fn(th1)
    y2 = y1 - l2 * cos_fn(th2)

    vx1 = l1 * w1 * cos_fn(th1)
    vy1 = l1 * w1 * sin_fn(th1)
    vx2 = vx1 + l2 * w2 * cos_fn(th2)
    vy2 = vy1 + l2 * w2 * sin_fn(th2)

    kinetic = half * m1 * (vx1**2 + vy1**2) + half * m2 * (vx2**2 + vy2**2)
    potential = m1 * g * y1 + m2 * g * y2
    lagrangian = kinetic - potential

    dl_dw1, dl_dw2 = diff_fn(lagrangian, w1), diff_fn(lagrangian, w2)
    dl_dth1, dl_dth2 = diff_fn(lagrangian, th1), diff_fn(lagrangian, th2)

    m11, m12 = diff_fn(dl_dw1, w1), diff_fn(dl_dw1, w2)
    m21, m22 = diff_fn(dl_dw2, w1), diff_fn(dl_dw2, w2)

    dt_term1 = diff_fn(dl_dw1, th1) * w1 + diff_fn(dl_dw1, th2) * w2
    dt_term2 = diff_fn(dl_dw2, th1) * w1 + diff_fn(dl_dw2, th2) * w2

    f1, f2 = dl_dth1 - dt_term1, dl_dth2 - dt_term2
    det = m11 * m22 - m12 * m21
    return (f1 * m22 - f2 * m12) / det, (m11 * f2 - m21 * f1) / det


if __name__ == "__main__":
    main()
