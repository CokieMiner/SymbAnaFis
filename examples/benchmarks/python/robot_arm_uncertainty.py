"""3-DOF Planar Robot Arm: Symbolic Jacobian, Correlated Uncertainty & IK Dashboard.

Demonstrates a realistic symbolic-to-numeric engineering workflow:
1. Symbolic forward kinematics for a 3-link planar manipulator.
2. Symbolic 2x3 Jacobian J(theta) = d(x, y) / d(th1, th2, th3).
3. Symbolic first-order correlated uncertainty propagation Sigma_p = J Sigma_th J^T
   (end-effector variances var_x, var_y and cross-covariance cov_xy).
4. Joint 11-output compilation sharing trig/CSE across kinematics, Jacobian,
   and covariance expressions.
5. Ensemble Damped Least-Squares (Levenberg-Marquardt) inverse kinematics across
   50,000 robot arms tracking a figure-8 trajectory that approaches workspace
   singularities, rendering live 2-sigma uncertainty ellipses.

Compares SymPy (NumPy), SymEngine (LLVM), Symbolica (SymJIT), SymbAnaFis
(JIT 1T), and SymbAnaFis (JIT + Rayon). Each engine runs in its native memory
layout (SoA `(3, N)` for SymPy/SymbAnaFis, AoS `(N, 3)` for SymEngine/Symbolica)
with zero per-step input transpose copies, lazy JIT/SIMD compilation timed inside
`prep_time`, no video-recording work inside the timed simulation loop, and
automatic numerical cross-verification.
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
N_ARMS = 50_000
N_STEPS = 420

# Robot geometry (total reach R = 2.6)
L1, L2, L3 = 1.1, 0.9, 0.6
MAX_REACH = L1 + L2 + L3
AXIS_LIMIT = 2.95

# Correlated joint-encoder uncertainty (radians)
SIGMA_1, SIGMA_2, SIGMA_3 = 0.045, 0.040, 0.035
RHO_12, RHO_23 = 0.45, 0.35

# Damped Least-Squares IK settings
IK_GAIN = 0.35
DAMPING_SQ = 0.04

# Unit circle for 2-sigma (95%) uncertainty ellipse rendering
_ELLIPSE_ANGLES = np.linspace(0.0, 2.0 * np.pi, 64)
_UNIT_CIRCLE = np.vstack((np.cos(_ELLIPSE_ANGLES), np.sin(_ELLIPSE_ANGLES)))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="3-DOF Robot Arm Jacobian & Uncertainty Benchmark"
    )
    add_common_args(parser)
    parser.add_argument("--arms", type=int, default=N_ARMS)
    parser.add_argument("--steps", type=int, default=N_STEPS)
    args = parser.parse_args()

    n_arms, n_steps = args.arms, args.steps
    generate_video = not args.no_video

    print("3-DOF Robot Arm Benchmark (Symbolic Jacobian + Correlated Uncertainty + IK)")
    print(f"Arms: {n_arms:,} | Steps: {n_steps} | Joint outputs: 11")
    print("-" * 74)

    tx, ty = target_trajectory(n_steps)
    rng = np.random.default_rng(42)
    initial_q = np.empty((3, n_arms), dtype=np.float64)
    initial_q[0] = 0.6 + rng.uniform(-0.18, 0.18, n_arms)
    initial_q[1] = -0.9 + rng.uniform(-0.18, 0.18, n_arms)
    initial_q[2] = 0.7 + rng.uniform(-0.18, 0.18, n_arms)
    initial_q[:, 0] = [0.6, -0.9, 0.7]

    vis_count = min(40, n_arms)
    vis_idx = np.linspace(0, n_arms - 1, vis_count, dtype=int)
    vis_q = np.ascontiguousarray(initial_q[:, vis_idx])

    engines = default_engines(
        sympy=setup_sympy,
        symengine=setup_symengine,
        symbolica=setup_symbolica,
        symbanafis=setup_symbanafis,
    )
    results = run_benchmark_suite(
        engines,
        simulate=lambda fn, layout: simulate_timed(fn, layout, initial_q, tx, ty),
        record=lambda fn, layout: record_history(fn, layout, vis_q, tx, ty),
        generate_video=generate_video,
        require_all=args.require_all,
    )
    if results and generate_video:
        render_dashboard(results, n_arms, n_steps, tx, ty)


def render_dashboard(
    results: list[EngineResult],
    n_arms: int,
    n_steps: int,
    tx: np.ndarray,
    ty: np.ndarray,
) -> None:
    sim_results = [r for r in results if r.show_panel]
    print("\nGenerating Multi-Engine Robot Arm & Uncertainty Dashboard Video...")
    fig, sim_slots, perf_slot = create_dashboard_figure(
        f"3-DOF Robot Arm IK & 2σ Uncertainty: {n_arms:,} Arms (11 Symbolic Outputs)",
        n_engines=len(sim_results),
    )

    reach_x = MAX_REACH * np.cos(_ELLIPSE_ANGLES)
    reach_y = MAX_REACH * np.sin(_ELLIPSE_ANGLES)
    subplots: list[dict[str, Any]] = []

    for slot, res in zip(sim_slots, sim_results):
        hist_q, hist_hero = res.payload
        ax = fig.add_subplot(slot, facecolor="#0b1120")
        ax.set_xlim(-AXIS_LIMIT, AXIS_LIMIT)
        ax.set_ylim(-AXIS_LIMIT, AXIS_LIMIT)
        ax.set_aspect("equal")
        ax.set_xticks([])
        ax.set_yticks([])
        for spine in ax.spines.values():
            spine.set_color("#1e293b")
            spine.set_linewidth(1.2)
        ax.set_title(res.name, color=res.color, fontsize=13, fontweight="bold", pad=8)

        ax.plot(reach_x, reach_y, color="#334155", linestyle="--", linewidth=1.0, alpha=0.65)
        ax.plot(tx, ty, color="#475569", linewidth=1.0, alpha=0.45)

        lc = LineCollection([], colors=res.color, alpha=0.22, linewidths=1.0, zorder=2)
        ax.add_collection(lc)
        (hero_line,) = ax.plot([], [], color=res.color, linewidth=2.6, zorder=4)
        joints_scat = ax.scatter([], [], s=24, c="white", alpha=0.9, zorder=5)
        (ellipse_line,) = ax.plot([], [], color="#f8fafc", linewidth=1.8, alpha=0.95, zorder=6)
        (ellipse_fill,) = ax.fill([], [], color=res.color, alpha=0.25, zorder=3)
        target_dot = ax.scatter([], [], s=52, c="#f43f5e", marker="x", linewidths=2.0, zorder=7)

        subplots.append({
            "lc": lc,
            "hero_line": hero_line,
            "joints_scat": joints_scat,
            "ellipse_line": ellipse_line,
            "ellipse_fill": ellipse_fill,
            "target_dot": target_dot,
            "hist_q": hist_q,
            "hist_hero": hist_hero,
        })

    ax_perf = fig.add_subplot(perf_slot, facecolor="#1e293b")
    plot_stacked_performance_panel(ax_perf, results, title="Prep + IK Loop Time")

    def update(frame: int) -> list[Any]:
        idx = min(frame, n_steps - 1)
        artists: list[Any] = []
        for sub in subplots:
            q = sub["hist_q"][idx]
            p1 = q[0]
            p2 = p1 + q[1]
            p3 = p2 + q[2]

            x1, y1 = L1 * np.cos(p1), L1 * np.sin(p1)
            x2, y2 = x1 + L2 * np.cos(p2), y1 + L2 * np.sin(p2)
            x3, y3 = x2 + L3 * np.cos(p3), y2 + L3 * np.sin(p3)

            segs = np.zeros((q.shape[1], 4, 2), dtype=np.float64)
            segs[:, 1, 0], segs[:, 1, 1] = x1, y1
            segs[:, 2, 0], segs[:, 2, 1] = x2, y2
            segs[:, 3, 0], segs[:, 3, 1] = x3, y3
            sub["lc"].set_segments(segs)

            sub["hero_line"].set_data([0.0, x1[0], x2[0], x3[0]], [0.0, y1[0], y2[0], y3[0]])
            sub["joints_scat"].set_offsets(
                np.array([[0.0, 0.0], [x1[0], y1[0]], [x2[0], y2[0]], [x3[0], y3[0]]])
            )

            hx, hy, vx, vy, cxy = sub["hist_hero"][idx]
            ex, ey = _ellipse_points(hx, hy, vx, vy, cxy)
            sub["ellipse_line"].set_data(ex, ey)
            sub["ellipse_fill"].set_xy(np.column_stack((ex, ey)))
            sub["target_dot"].set_offsets(np.array([[tx[idx], ty[idx]]]))

            artists.extend((
                sub["lc"],
                sub["hero_line"],
                sub["joints_scat"],
                sub["ellipse_line"],
                sub["ellipse_fill"],
                sub["target_dot"],
            ))
        return artists

    ani = animation.FuncAnimation(fig, update, frames=n_steps, interval=30, blit=True)
    save_benchmark_animation(ani, "robot_arm_uncertainty_quad.mp4", fps=30, dpi=100, cq=24)


def target_trajectory(n_steps: int) -> tuple[np.ndarray, np.ndarray]:
    """Figure-8 Lissajous path reaching near the outer singularity (r ~ 2.48)."""
    t = np.linspace(0.0, 2.0 * np.pi, n_steps, endpoint=False)
    return 2.38 * np.sin(t), 1.45 * np.sin(2.0 * t)


def simulate_timed(
    eval_fn: Callable[..., Any],
    layout: str,
    initial_q: np.ndarray,
    tx: np.ndarray,
    ty: np.ndarray,
) -> tuple[float, np.ndarray]:
    """Run pure timed Damped Least-Squares IK with zero video-recording overhead."""
    n_steps = tx.shape[0]
    n_arms = initial_q.shape[1]
    scratch = tuple(np.empty(n_arms, dtype=np.float64) for _ in range(9))

    if layout == "aos":
        q = np.ascontiguousarray(initial_q.T)
        t0 = time.perf_counter()
        for i in range(n_steps):
            out = eval_fn(q)
            _ik_update(
                out[:, 0], out[:, 1],
                out[:, 2], out[:, 3], out[:, 4],
                out[:, 5], out[:, 6], out[:, 7],
                float(tx[i]), float(ty[i]),
                q[:, 0], q[:, 1], q[:, 2],
                scratch,
            )
        return time.perf_counter() - t0, np.ascontiguousarray(q.T)

    q = initial_q.copy()
    t0 = time.perf_counter()
    for i in range(n_steps):
        x, y, j00, j01, j02, j10, j11, j12, _vx, _vy, _cxy = eval_fn(q)
        _ik_update(
            x, y, j00, j01, j02, j10, j11, j12,
            float(tx[i]), float(ty[i]),
            q[0], q[1], q[2],
            scratch,
        )
    return time.perf_counter() - t0, q


def record_history(
    eval_fn: Callable[..., Any],
    layout: str,
    vis_q: np.ndarray,
    tx: np.ndarray,
    ty: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Replay the visualization subset outside the benchmark timer."""
    n_steps = tx.shape[0]
    vis_count = vis_q.shape[1]
    scratch = tuple(np.empty(vis_count, dtype=np.float64) for _ in range(9))
    hist_q = np.empty((n_steps, 3, vis_count), dtype=np.float64)
    hist_hero = np.empty((n_steps, 5), dtype=np.float64)

    if layout == "aos":
        q = np.ascontiguousarray(vis_q.T)
        for i in range(n_steps):
            out = eval_fn(q)
            hist_q[i] = q.T
            hist_hero[i] = (out[0, 0], out[0, 1], out[0, 8], out[0, 9], out[0, 10])
            _ik_update(
                out[:, 0], out[:, 1],
                out[:, 2], out[:, 3], out[:, 4],
                out[:, 5], out[:, 6], out[:, 7],
                float(tx[i]), float(ty[i]),
                q[:, 0], q[:, 1], q[:, 2],
                scratch,
            )
        return hist_q, hist_hero

    q = vis_q.copy()
    for i in range(n_steps):
        x, y, j00, j01, j02, j10, j11, j12, vx, vy, cxy = eval_fn(q)
        hist_q[i] = q
        hist_hero[i] = (x[0], y[0], vx[0], vy[0], cxy[0])
        _ik_update(
            x, y, j00, j01, j02, j10, j11, j12,
            float(tx[i]), float(ty[i]),
            q[0], q[1], q[2],
            scratch,
        )
    return hist_q, hist_hero


def _ik_update(
    x: np.ndarray,
    y: np.ndarray,
    j00: np.ndarray,
    j01: np.ndarray,
    j02: np.ndarray,
    j10: np.ndarray,
    j11: np.ndarray,
    j12: np.ndarray,
    tx_i: float,
    ty_i: float,
    q0: np.ndarray,
    q1: np.ndarray,
    q2: np.ndarray,
    scratch: tuple[np.ndarray, ...],
) -> None:
    ex, ey, a00, a01, a11, inv_det, w0, w1, tmp = scratch

    np.subtract(tx_i, x, out=ex)
    np.subtract(ty_i, y, out=ey)

    # Damped normal matrix A = J J^T + lambda^2 I_2
    np.multiply(j00, j00, out=a00)
    np.multiply(j01, j01, out=tmp)
    a00 += tmp
    np.multiply(j02, j02, out=tmp)
    a00 += tmp
    a00 += DAMPING_SQ

    np.multiply(j00, j10, out=a01)
    np.multiply(j01, j11, out=tmp)
    a01 += tmp
    np.multiply(j02, j12, out=tmp)
    a01 += tmp

    np.multiply(j10, j10, out=a11)
    np.multiply(j11, j11, out=tmp)
    a11 += tmp
    np.multiply(j12, j12, out=tmp)
    a11 += tmp
    a11 += DAMPING_SQ

    # Analytic 2x2 solve: w = A^{-1} e
    np.multiply(a00, a11, out=inv_det)
    np.multiply(a01, a01, out=tmp)
    inv_det -= tmp
    np.divide(IK_GAIN, inv_det, out=inv_det)

    np.multiply(a11, ex, out=w0)
    np.multiply(a01, ey, out=tmp)
    w0 -= tmp
    w0 *= inv_det

    np.multiply(a00, ey, out=w1)
    np.multiply(a01, ex, out=tmp)
    w1 -= tmp
    w1 *= inv_det

    # Joint update dq = J^T w
    np.multiply(j00, w0, out=tmp)
    q0 += tmp
    np.multiply(j10, w1, out=tmp)
    q0 += tmp

    np.multiply(j01, w0, out=tmp)
    q1 += tmp
    np.multiply(j11, w1, out=tmp)
    q1 += tmp

    np.multiply(j02, w0, out=tmp)
    q2 += tmp
    np.multiply(j12, w1, out=tmp)
    q2 += tmp


def _ellipse_points(
    cx: float, cy: float, vx: float, vy: float, cxy: float
) -> tuple[np.ndarray, np.ndarray]:
    """Compute 2-sigma (95%) confidence ellipse coordinates from a 2x2 covariance."""
    cov = np.array([[max(vx, 0.0), cxy], [cxy, max(vy, 0.0)]], dtype=np.float64)
    eigvals, eigvecs = np.linalg.eigh(cov)
    radii = 2.0 * np.sqrt(np.maximum(eigvals, 0.0))
    pts = (eigvecs * radii) @ _UNIT_CIRCLE
    return cx + pts[0], cy + pts[1]


def setup_sympy() -> tuple[Callable[..., Any] | None, float]:
    try:
        import sympy as sp

        print("SymPy: Setting up...")
        t_sym = time.perf_counter()
        vars_s = list(sp.symbols("th1 th2 th3"))
        outputs = _build_arm_outputs(vars_s, sp.cos, sp.sin, sp.diff)
        sym_time = time.perf_counter() - t_sym

        t_comp = time.perf_counter()
        func = sp.lambdify(vars_s, outputs, "numpy", cse=True)
        comp_time = time.perf_counter() - t_comp
        print(f"   Symbolic: {sym_time * 1000:.2f} ms | Compile: {comp_time * 1000:.2f} ms")
        return (lambda q: tuple(func(q[0], q[1], q[2]))), sym_time + comp_time
    except Exception as exc:
        print(f"   SymPy not available ({exc}), skipping.")
        return None, 0.0


def setup_symengine() -> tuple[Callable[..., Any] | None, float]:
    try:
        import symengine as se

        print("SymEngine: Setting up...")
        t_sym = time.perf_counter()
        vars_s = list(se.symbols("th1 th2 th3"))
        outputs = _build_arm_outputs(vars_s, se.cos, se.sin, lambda e, v: e.diff(v))
        sym_time = time.perf_counter() - t_sym

        t_comp = time.perf_counter()
        func = se.Lambdify(vars_s, outputs, backend="llvm", cse=True)
        comp_time = time.perf_counter() - t_comp
        print(f"   Symbolic: {sym_time * 1000:.2f} ms | Compile: {comp_time * 1000:.2f} ms (LLVM + CSE)")
        return aos_cached_caller(func, 11), sym_time + comp_time
    except Exception as exc:
        print(f"   SymEngine not available ({exc}), skipping.")
        return None, 0.0


def setup_symbolica() -> tuple[Callable[..., Any] | None, float]:
    try:
        from symbolica import Expression, S

        print("Symbolica: Setting up...")
        load_symbolica_license()
        t_sym = time.perf_counter()
        vars_s = [S("th1"), S("th2"), S("th3")]
        outputs = _build_arm_outputs(
            vars_s, lambda e: e.cos(), lambda e: e.sin(), lambda e, v: e.derivative(v)
        )
        sym_time = time.perf_counter() - t_sym

        t_comp = time.perf_counter()
        ev = Expression.evaluator_multiple(outputs, vars_s, jit_compile=True)
        ev.evaluate(np.zeros((16, 3), dtype=np.float64))
        comp_time = time.perf_counter() - t_comp
        print(f"   Symbolic: {sym_time * 1000:.2f} ms | Compile: {comp_time * 1000:.2f} ms (SymJIT)")
        return ev.evaluate, sym_time + comp_time
    except Exception as exc:
        print(f"   Symbolica not available ({exc}), skipping.")
        return None, 0.0


def setup_symbanafis(parallel: bool = True) -> tuple[Callable[..., Any] | None, float]:
    try:
        from symb_anafis import (
            Context,
            CovarianceMatrix,
            Evaluator,
            Expr,
            SimplificationSequence,
            Uncertainty,
        )

        mode = "Multi-Output Native JIT + Rayon" if parallel else "Multi-Output Native JIT (1T)"
        print(f"SymbAnaFis ({'Par' if parallel else '1T'}): Setting up...")

        t_sym = time.perf_counter()
        ctx = Context()
        th1, th2, th3 = ctx.symbols("th1", "th2", "th3")
        vars_s = [th1, th2, th3]

        p1, p2, p3 = th1, th1 + th2, th1 + th2 + th3
        x_e = L1 * p1.cos() + L2 * p2.cos() + L3 * p3.cos()
        y_e = L1 * p1.sin() + L2 * p2.sin() + L3 * p3.sin()

        # Native symbolic Jacobian and correlated Uncertainty propagation
        jac = Expr.jacobian([x_e, y_e], vars_s)
        cov_raw = _cov_entries()
        cov = CovarianceMatrix(cov_raw)
        unc_x = Uncertainty.propagate(x_e, vars_s, cov)
        unc_y = Uncertainty.propagate(y_e, vars_s, cov)

        gx, gy = jac[0], jac[1]
        cov_xy = Expr.sum([
            gx[i] * cov_raw[i][j] * gy[j]
            for i in range(3)
            for j in range(3)
            if cov_raw[i][j] != 0.0
        ])
        raw_outputs = [x_e, y_e, *gx, *gy, unc_x.variance, unc_y.variance, cov_xy]
        sym_time = time.perf_counter() - t_sym

        t_comp = time.perf_counter()
        opt = SimplificationSequence.compilation()
        outputs = [opt.simplify(expr).expression for expr in raw_outputs]
        prog = Evaluator(outputs, vars_s, backend="f64", native=True)
        warm = np.zeros(16, dtype=np.float64)
        prog.evaluate_batch([warm, warm, warm], parallel=parallel)
        comp_time = time.perf_counter() - t_comp
        print(f"   Symbolic: {sym_time * 1000:.2f} ms | Compile: {comp_time * 1000:.2f} ms ({mode})")

        caller = soa_cached_caller(prog, 11, parallel=parallel)
        return (lambda q: caller([q[0], q[1], q[2]])), sym_time + comp_time
    except Exception as exc:
        print(f"   SymbAnaFis not available ({exc}), skipping.")
        return None, 0.0


def _build_arm_outputs(
    vars_s: list[Any],
    cos_fn: Callable[[Any], Any],
    sin_fn: Callable[[Any], Any],
    diff_fn: Callable[[Any, Any], Any],
) -> list[Any]:
    """Assemble the 11 symbolic outputs: kinematics, 2x3 Jacobian, and 2x2 covariance."""
    th1, th2, th3 = vars_s
    p1, p2, p3 = th1, th1 + th2, th1 + th2 + th3
    x_e = L1 * cos_fn(p1) + L2 * cos_fn(p2) + L3 * cos_fn(p3)
    y_e = L1 * sin_fn(p1) + L2 * sin_fn(p2) + L3 * sin_fn(p3)

    gx = [diff_fn(x_e, v) for v in vars_s]
    gy = [diff_fn(y_e, v) for v in vars_s]
    cov = _cov_entries()

    var_x = sum(gx[i] * cov[i][j] * gx[j] for i in range(3) for j in range(3) if cov[i][j] != 0.0)
    var_y = sum(gy[i] * cov[i][j] * gy[j] for i in range(3) for j in range(3) if cov[i][j] != 0.0)
    cov_xy = sum(gx[i] * cov[i][j] * gy[j] for i in range(3) for j in range(3) if cov[i][j] != 0.0)
    return [x_e, y_e, *gx, *gy, var_x, var_y, cov_xy]


def _cov_entries() -> list[list[float]]:
    c12 = RHO_12 * SIGMA_1 * SIGMA_2
    c23 = RHO_23 * SIGMA_2 * SIGMA_3
    return [
        [SIGMA_1**2, c12, 0.0],
        [c12, SIGMA_2**2, c23],
        [0.0, c23, SIGMA_3**2],
    ]


if __name__ == "__main__":
    main()
