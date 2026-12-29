"""Local replay of the casbench benches SymbAnaFis can answer.

Reproduces the inputs, the system-neutral checks and the status vocabulary of
https://casbench.github.io (repository `casbench/casbench.github.io`), without
its Julia harness:

- bench B, `B_cas/problems.jl`: expand, factor, integrate, simplify on 34 fixed
  inputs, checked numerically at the bench's own points;
- bench I, `I_scale/problems.jl`: throughput at scale on 14 fixed workloads,
  using the Park-Miller tree generator of `I_scale/inputs.jl` so the random
  trees are the same ones the published run used.

Statuses follow `lib/worker.jl`: an operation the adapter does not map is
`unavailable`; an answer that fails the check is `wrong`; a partial answer
(wrong term count, incomplete factorization) is `unsolved`. Times are one call,
the minimum over `--repeat` rounds, in seconds, and exclude the check.

Usage:
    .venv/bin/python examples/benchmarks/python/casbench_local.py --bench B,I
"""

from __future__ import annotations

import argparse
import math
import signal
import time
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any, Callable

import numpy as np
from symb_anafis import Context, Evaluator, Expr, SimplificationSequence

# ---------------------------------------------------------------------------
# The bench's fixed points (lib/common.jl)
# ---------------------------------------------------------------------------

POINTS = (
    dict(x=0.37, y=-1.21, z=0.83, a=1.7, b=-0.6, c=2.3, s=1.9, t=0.45, u=0.9, v=-1.4),
    dict(x=-1.53, y=0.44, z=-0.27, a=-0.8, b=1.9, c=0.35, s=2.6, t=1.2, u=-0.3, v=0.7),
    dict(x=2.11, y=1.05, z=1.61, a=0.55, b=0.9, c=-1.2, s=3.3, t=0.8, u=1.8, v=2.2),
)
POINTS_POS = (
    dict(x=0.31, y=1.21, z=0.83, t=0.45, s=1.9),
    dict(x=0.57, y=0.44, z=0.27, t=1.2, s=2.6),
    dict(x=1.23, y=2.05, z=1.61, t=0.8, s=3.3),
)
IPOINT = dict(x=0.37, y=0.83, z=1.21, w=0.61, a=0.9, b=1.3, c=0.7)
NCALLS = 1000


def numeq(a: complex, b: complex, rtol: float = 1e-8, atol: float = 1e-10) -> bool:
    """The bench's comparison: plain numbers, finite, relative tolerance."""
    if not (math.isfinite(abs(a)) and math.isfinite(abs(b))):
        return False
    return abs(a - b) <= atol + rtol * max(abs(a), abs(b))


# ---------------------------------------------------------------------------
# The library under test, behind the adapter interface of lib/adapters/*.jl
# ---------------------------------------------------------------------------

CONTEXT = Context()
SYMBOLS = {name: CONTEXT.symb(name) for name in "xyzabcwsuvt"}


def evaluate(expression: Expr, point: dict[str, float]) -> complex | None:
    """The number an answer stands for, or None when it cannot be evaluated."""
    bindings = [(SYMBOLS[name], value) for name, value in point.items() if name in SYMBOLS]
    try:
        value = complex(expression.evaluate(bindings))
    except Exception:
        return None
    if not math.isfinite(abs(value)) or abs(value.imag) > 1e-12:
        return None
    return value.real


def term_count(expression: Expr) -> int:
    """The number of top-level terms, as casbench counts them in the printed form."""
    view = expression.view
    return len(view.args) if view.kind == "sum" else 1


def split_top(text: str, separator: str) -> list[str]:
    """Split on `separator` outside parentheses, as the adapter's readers do."""
    pieces: list[str] = []
    depth = 0
    start = 0
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == separator and depth == 0:
            pieces.append(text[start:index].strip())
            start = index + 1
    pieces.append(text[start:].strip())
    return pieces


def factor_list(text: str) -> tuple[str, list[tuple[str, int]]]:
    """`(unit, [(factor, multiplicity)])` from a printed product, as bench D reads it.

    A top-level sum means the answer is not a factorization: one unfactored term.
    """
    if len(split_top(text.replace("-", "+-"), "+")) > 1:
        return "1", [(text, 1)]
    unit = "1"
    factors: list[tuple[str, int]] = []
    for piece in split_top(text, "*"):
        head, _, exponent = piece.rpartition("^")
        if head.endswith(")") and exponent.isdigit():
            factors.append((head, int(exponent)))
        elif any(char.isalpha() for char in piece):
            factors.append((piece, 1))
        else:
            unit = piece if unit == "1" else f"{unit}*{piece}"
    return unit, factors


def expand(expression: Expr) -> Expr:
    return expression.expand()


def factor(expression: Expr) -> Expr:
    return expression.factor()


def simplify(expression: Expr) -> Expr:
    return SimplificationSequence.compact().simplify(expression).expression


def expand_text(source: str) -> Expr:
    return CONTEXT.parse(source).expand()


def expand_diff_text(source: str, variable: str) -> Expr:
    expanded = CONTEXT.parse(source).expand()
    return expanded.derivative(SYMBOLS[variable])


def subs_text(source: str, rules: tuple[tuple[str, str], ...]) -> Expr:
    expression = CONTEXT.parse(source)
    for left, right in rules:
        expression = expression.substitute(CONTEXT.parse(left), CONTEXT.parse(right))
    return expression


def eval_text(source: str, point: dict[str, float]) -> float:
    value = CONTEXT.parse(source).evaluate(
        [(SYMBOLS[name], value) for name, value in point.items()]
    )
    return float(complex(value).real)


@dataclass
class CodegenAnswer:
    """The values of the compiled function and the wall time of the calls."""

    values: list[complex]
    elapsed: float

    def __str__(self) -> str:
        return f"compiled: {len(self.values)} calls"


def codegen_text(source: str, variables: list[str], points: list[list[float]]) -> CodegenAnswer:
    expression = CONTEXT.parse(source)
    program = Evaluator(
        expression, [SYMBOLS[name] for name in variables], backend="f64", native=True
    )
    columns = [np.array([row[index] for row in points], dtype=np.float64) for index in range(len(variables))]
    started = time.perf_counter()
    values = program.evaluate_batch(columns, rows=len(points))
    return CodegenAnswer([complex(value) for value in values], time.perf_counter() - started)


OPS: dict[str, Callable[..., Any]] = {
    "expand": expand,
    "factor": factor,
    "simplify": simplify,
    "expand_text": expand_text,
    "expand_diff_text": expand_diff_text,
    "subs_text": subs_text,
    "eval_text": eval_text,
    "codegen_text": codegen_text,
}


# ---------------------------------------------------------------------------
# Bench B: expand, factor, integrate, simplify (B_cas/problems.jl)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Problem:
    """One casbench case: its name, operation, arguments and check."""

    name: str
    op: str
    args: tuple[Any, ...]
    check: Callable[[Any], tuple[str, str]]


def checked_expand(reference: Callable[[dict[str, float]], float], nterms: int) -> Callable[[Any], tuple[str, str]]:
    def check(answer: Any) -> tuple[str, str]:
        for point in POINTS_POS:
            value = evaluate(answer, point)
            if value is None:
                return "unverified", "cannot evaluate"
            if not numeq(value, reference(point)):
                return "wrong", f"value {value!r}, expected {reference(point)!r}"
        counted = term_count(answer)
        if counted != nterms:
            return "unsolved", f"{counted} terms, expected {nterms}"
        return "verified", f"terms={counted}"

    return check


def checked_factor(reference: Callable[[dict[str, float]], float], nfactors: int) -> Callable[[Any], tuple[str, str]]:
    def check(answer: Any) -> tuple[str, str]:
        unit, factors = factor_list(str(answer))
        if len(factors) != nfactors:
            status = "unsolved" if len(factors) < nfactors else "wrong"
            return status, f"{len(factors)} factors, expected {nfactors}"
        for point in POINTS:
            product = evaluate(CONTEXT.parse(unit), point)
            if product is None:
                return "unverified", "cannot evaluate the unit"
            for text, multiplicity in factors:
                value = evaluate(CONTEXT.parse(text), point)
                if value is None:
                    return "unverified", f"cannot evaluate {text}"
                product *= value**multiplicity
            if not numeq(product, reference(point)):
                return "wrong", f"value {product!r}, expected {reference(point)!r}"
        return "verified", str(answer)

    return check


def checked_simplify(reference: Callable[[dict[str, float]], float]) -> Callable[[Any], tuple[str, str]]:
    def check(answer: Any) -> tuple[str, str]:
        for point in POINTS:
            value = evaluate(answer, point)
            if value is None:
                return "unverified", "cannot evaluate"
            if not numeq(value, reference(point)):
                return "wrong", f"value {value!r}, expected {reference(point)!r}"
        return "verified_numeric", str(answer)

    return check


def bench_b() -> list[Problem]:
    """The 34 cases of B_cas/problems.jl, in their order."""
    x, y, z = SYMBOLS["x"], SYMBOLS["y"], SYMBOLS["z"]
    a, b = SYMBOLS["a"], SYMBOLS["b"]
    problems = [
        Problem("expand (x+y)^5", "expand", ((x + y) ** 5,), checked_expand(lambda p: (p["x"] + p["y"]) ** 5, 6)),
        Problem("expand (x+y)^10", "expand", ((x + y) ** 10,), checked_expand(lambda p: (p["x"] + p["y"]) ** 10, 11)),
        Problem("expand (x+y+z)^6", "expand", ((x + y + z) ** 6,), checked_expand(lambda p: (p["x"] + p["y"] + p["z"]) ** 6, 28)),
        Problem("expand (x+1)^20", "expand", ((x + 1) ** 20,), checked_expand(lambda p: (p["x"] + 1) ** 20, 21)),
        Problem(
            "expand (x^2+3x+1)^8 (x-1)^3",
            "expand",
            ((x**2 + 3 * x + 1) ** 8 * (x - 1) ** 3,),
            checked_expand(lambda p: (p["x"] ** 2 + 3 * p["x"] + 1) ** 8 * (p["x"] - 1) ** 3, 20),
        ),
        Problem(
            "expand (x+y)^3 (x-y)^3 (x+2y)^2",
            "expand",
            ((x + y) ** 3 * (x - y) ** 3 * (x + 2 * y) ** 2,),
            checked_expand(
                lambda p: (p["x"] + p["y"]) ** 3 * (p["x"] - p["y"]) ** 3 * (p["x"] + 2 * p["y"]) ** 2,
                9,
            ),
        ),
        Problem("factor x^4-1", "factor", (x**4 - 1,), checked_factor(lambda p: p["x"] ** 4 - 1, 3)),
        Problem("factor x^8-1", "factor", (x**8 - 1,), checked_factor(lambda p: p["x"] ** 8 - 1, 4)),
        Problem("factor x^12-1", "factor", (x**12 - 1,), checked_factor(lambda p: p["x"] ** 12 - 1, 6)),
        Problem("factor x^16-1", "factor", (x**16 - 1,), checked_factor(lambda p: p["x"] ** 16 - 1, 5)),
        Problem("factor x^2 y^2-1", "factor", (x**2 * y**2 - 1,), checked_factor(lambda p: p["x"] ** 2 * p["y"] ** 2 - 1, 2)),
        Problem("factor x^10+x^5+1", "factor", (x**10 + x**5 + 1,), checked_factor(lambda p: p["x"] ** 10 + p["x"] ** 5 + 1, 2)),
        Problem(
            "factor expanded (x+1)^3 (x-2)^2 (x^2+1)",
            "factor",
            (x**7 - x**6 - 4 * x**5 + 3 * x**3 + 5 * x**2 + 8 * x + 4,),
            checked_factor(lambda p: (p["x"] + 1) ** 3 * (p["x"] - 2) ** 2 * (p["x"] ** 2 + 1), 3),
        ),
        Problem("factor x^6-y^6", "factor", (x**6 - y**6,), checked_factor(lambda p: p["x"] ** 6 - p["y"] ** 6, 4)),
    ]
    integrands = [
        ("integrate x exp(x)", x * x.exp(), lambda p: p["x"] * math.exp(p["x"])),
        ("integrate 1/(x^2+1)", 1 / (x**2 + 1), lambda p: 1 / (p["x"] ** 2 + 1)),
        ("integrate sin(x)^2", x.sin() ** 2, lambda p: math.sin(p["x"]) ** 2),
        ("integrate x^2 log(x)", x**2 * x.ln(), lambda p: p["x"] ** 2 * math.log(p["x"])),
        ("integrate 1/(x^3+1)", 1 / (x**3 + 1), lambda p: 1 / (p["x"] ** 3 + 1)),
        ("integrate x/(x^2+1)^2", x / (x**2 + 1) ** 2, lambda p: p["x"] / (p["x"] ** 2 + 1) ** 2),
        ("integrate exp(x)/(exp(x)+1)^2", x.exp() / (x.exp() + 1) ** 2, lambda p: math.exp(p["x"]) / (math.exp(p["x"]) + 1) ** 2),
        ("integrate 1/(x log(x))", 1 / (x * x.ln()), lambda p: 1 / (p["x"] * math.log(p["x"]))),
        ("integrate sqrt(x^2+1)", (x**2 + 1).sqrt(), lambda p: math.sqrt(p["x"] ** 2 + 1)),
        ("integrate exp(-x^2)", (-(x**2)).exp(), lambda p: math.exp(-(p["x"] ** 2))),
        ("integrate x^3 sin(x)", x**3 * x.sin(), lambda p: p["x"] ** 3 * math.sin(p["x"])),
        ("integrate 1/sqrt(x^2+4)", 1 / (x**2 + 4).sqrt(), lambda p: 1 / math.sqrt(p["x"] ** 2 + 4)),
    ]
    for name, integrand, reference in integrands:
        problems.append(Problem(name, "integrate", (integrand, x), checked_integrate(reference)))
    definite = [
        ("simplify (x^2-1)/(x-1)", (x**2 - 1) / (x - 1), lambda p: p["x"] + 1),
        ("simplify sin^2+cos^2", x.sin() ** 2 + x.cos() ** 2, lambda p: 1.0),
        ("simplify tan(x)-sin(x)/cos(x)", x.tan() - x.sin() / x.cos(), lambda p: 0.0),
        ("simplify (x^3-1)/(x-1)", (x**3 - 1) / (x - 1), lambda p: p["x"] ** 2 + p["x"] + 1),
        ("simplify exp(log(x))", x.ln().exp(), lambda p: p["x"]),
        ("simplify (a+b)^2-(a-b)^2", (a + b) ** 2 - (a - b) ** 2, lambda p: 4 * p["a"] * p["b"]),
        ("simplify cosh^2-sinh^2", x.cosh() ** 2 - x.sinh() ** 2, lambda p: 1.0),
        ("simplify (x^2+2x+1)/(x+1)", (x**2 + 2 * x + 1) / (x + 1), lambda p: p["x"] + 1),
    ]
    for name, expression, reference in definite:
        problems.append(Problem(name, "simplify", (expression,), checked_simplify(reference)))
    return problems


def checked_integrate(reference: Callable[[dict[str, float]], float]) -> Callable[[Any], tuple[str, str]]:
    """A central difference of the antiderivative against the integrand, as bench B does."""

    def check(answer: Any) -> tuple[str, str]:
        step = 1e-5
        for point in POINTS_POS:
            base = point["x"]
            ahead = evaluate(answer, {**point, "x": base + step})
            behind = evaluate(answer, {**point, "x": base - step})
            if ahead is None or behind is None:
                return "unverified", "cannot evaluate"
            difference = (ahead - behind) / (2 * step)
            if not numeq(difference, reference(point), rtol=1e-6, atol=1e-8):
                return "wrong", f"derivative {difference!r}, expected {reference(point)!r}"
        return "verified", "antiderivative"

    return check


# ---------------------------------------------------------------------------
# Bench I: throughput at scale (I_scale/inputs.jl and problems.jl)
# ---------------------------------------------------------------------------

ATOMS = ("x", "y", "z", "a", "b", "c", "1", "2", "3")
BINARY = ("+", "-", "*", "+", "-")


class Generator:
    """The bench's Park-Miller congruential generator, so the trees are identical."""

    __slots__ = ("state",)

    def __init__(self, seed: int) -> None:
        self.state = seed & 0xFFFFFFFFFFFFFFFF

    def rnd(self, bound: int) -> int:
        self.state = (self.state * 48271) % 2147483647
        return self.state % bound + 1


@dataclass(frozen=True)
class Tree:
    """An atom, a unary application, or a binary application of the generator."""

    op: str
    value: str = ""
    kids: tuple[Tree, ...] = ()

    def nodes(self) -> int:
        return 1 + sum(kid.nodes() for kid in self.kids)


def random_tree(leaves: int, seed: int) -> Tree:
    generator = Generator(seed)
    nodes = [Tree("atom", ATOMS[generator.rnd(len(ATOMS)) - 1]) for _ in range(leaves)]
    while len(nodes) > 1:
        if generator.rnd(5) == 1:
            index = generator.rnd(len(nodes)) - 1
            nodes[index] = Tree(("sin", "cos")[generator.rnd(2) - 1], "", (nodes[index],))
        else:
            first = generator.rnd(len(nodes)) - 1
            second = generator.rnd(len(nodes) - 1) - 1
            if second >= first:
                second += 1
            nodes[first] = Tree(BINARY[generator.rnd(len(BINARY)) - 1], "", (nodes[first], nodes[second]))
            del nodes[second]
    return nodes[0]


def tree_text(tree: Tree) -> str:
    if tree.op == "atom":
        return tree.value
    if tree.op in ("sin", "cos"):
        return f"{tree.op}({tree_text(tree.kids[0])})"
    return f"({tree_text(tree.kids[0])}{tree.op}{tree_text(tree.kids[1])})"


def tree_value(tree: Tree, point: dict[str, float]) -> complex:
    if tree.op == "atom":
        return complex(int(tree.value)) if tree.value.isdigit() else complex(point[tree.value])
    if tree.op == "sin":
        return np.sin(tree_value(tree.kids[0], point))
    if tree.op == "cos":
        return np.cos(tree_value(tree.kids[0], point))
    left, right = tree_value(tree.kids[0], point), tree_value(tree.kids[1], point)
    return left + right if tree.op == "+" else left - right if tree.op == "-" else left * right


def call_points() -> list[list[float]]:
    """The thousand points the compiled function is called at."""
    return [
        [IPOINT["x"] * (1 + 1e-4 * index), IPOINT["y"], IPOINT["z"], IPOINT["a"], IPOINT["b"], IPOINT["c"]]
        for index in range(1, NCALLS + 1)
    ]


def binomial3(order: int) -> int:
    return (order + 3) * (order + 2) * (order + 1) // 6


def checked_expand_scale(order: int) -> Callable[[Any], tuple[str, str]]:
    expected = binomial3(order)

    def check(answer: Any) -> tuple[str, str]:
        counted = term_count(answer)
        if counted != expected:
            return "wrong", f"expected {expected} terms, got {counted}"
        value = evaluate(answer, IPOINT)
        reference = (IPOINT["x"] + IPOINT["y"] + IPOINT["z"] + IPOINT["w"]) ** order
        if value is None:
            return "unverified", "not evaluable"
        if not numeq(value, reference):
            return "wrong", f"value {value!r}, expected {reference!r}"
        return "verified", f"terms={counted}"

    return check


def check_expand_diff(answer: Any) -> tuple[str, str]:
    point = dict(x=1.1, y=0.7, z=1.3)
    step = 1e-6

    def model(at: dict[str, float]) -> float:
        return (at["x"] ** at["y"] + at["y"] ** at["z"] + at["z"] ** at["x"]) ** 50

    reference = (model({**point, "x": 1.1 + step}) - model({**point, "x": 1.1 - step})) / (2 * step)
    value = evaluate(answer, point)
    if value is None:
        return "unverified", "not evaluable"
    if not numeq(value, reference, rtol=1e-5):
        return "wrong", f"value {value!r}, expected {reference!r}"
    return "verified", f"terms={term_count(answer)}"


def checked_subs(tree: Tree) -> Callable[[Any], tuple[str, str]]:
    def check(answer: Any) -> tuple[str, str]:
        reference_point = {name: complex(value) for name, value in IPOINT.items()}
        reference_point["a"] = 2 * np.sin(reference_point["b"])
        reference = tree_value(tree, reference_point)
        value = evaluate(answer, IPOINT)
        if value is None:
            return "unverified", "not evaluable"
        if not numeq(value, reference):
            return "wrong", f"value {value!r}, expected {reference!r}"
        return "verified", f"nodes={tree.nodes()}"

    return check


def checked_eval(tree: Tree) -> Callable[[Any], tuple[str, str]]:
    def check(answer: Any) -> tuple[str, str]:
        if not isinstance(answer, (int, float, complex)) or isinstance(answer, bool):
            return "unverified", "not a number"
        reference = tree_value(tree, {name: complex(value) for name, value in IPOINT.items()})
        if not numeq(complex(answer), reference):
            return "wrong", f"value {answer!r}, expected {reference!r}"
        return "verified", f"nodes={tree.nodes()}"

    return check


def checked_codegen(tree: Tree) -> Callable[[Any], tuple[str, str]]:
    def check(answer: Any) -> tuple[str, str]:
        if not isinstance(answer, CodegenAnswer):
            return "unverified", "no values returned"
        if len(answer.values) != NCALLS:
            return "wrong", f"{len(answer.values)} values for {NCALLS} calls"
        points = call_points()
        names = ("x", "y", "z", "a", "b", "c")
        for index in (0, NCALLS // 2 - 1, NCALLS - 1):
            point = dict(zip(names, points[index]))
            expected = tree_value(tree, {name: complex(value) for name, value in point.items()})
            if not numeq(answer.values[index], expected):
                return "wrong", f"call {index + 1}: {answer.values[index]!r}, expected {expected!r}"
        return "verified", f"nodes={tree.nodes()} calls={NCALLS} warm={answer.elapsed:.3f}s"

    return check


def bench_i() -> list[Problem]:
    """The 14 workloads of I_scale/problems.jl, in their order."""
    problems = [
        Problem(f"expand (x+y+z+w)^{order}", "expand_text", (f"(x+y+z+w)^{order}",), checked_expand_scale(order))
        for order in (8, 16, 24, 32)
    ]
    problems.append(
        Problem(
            "d/dx expand((x^y+y^z+z^x)^50)",
            "expand_diff_text",
            ("(x^y+y^z+z^x)^50", "x"),
            check_expand_diff,
        )
    )
    problems.append(
        Problem("series sin(cos(1+x)), order 15", "series_text", ("sin(cos(1+x))", "x", 0, 15), check_series())
    )
    for leaves in (1000, 10000, 100000):
        tree = random_tree(leaves, 20261120)
        problems.append(
            Problem(
                f"substitute a -> 2 sin b, tree of {leaves} leaves",
                "subs_text",
                (tree_text(tree), (("a", "2*sin(b)"),)),
                checked_subs(tree),
            )
        )
    for leaves in (1000, 10000, 100000):
        tree = random_tree(leaves, 20261120)
        problems.append(
            Problem(
                f"evaluate tree of {leaves} leaves at a point",
                "eval_text",
                (tree_text(tree), IPOINT),
                checked_eval(tree),
            )
        )
    for leaves in (1000, 10000):
        tree = random_tree(leaves, 20261120)
        problems.append(
            Problem(
                f"compile tree of {leaves} leaves, {NCALLS} calls",
                "codegen_text",
                (tree_text(tree), ["x", "y", "z", "a", "b", "c"], call_points()),
                checked_codegen(tree),
            )
        )
    return problems


def check_series() -> Callable[[Any], tuple[str, str]]:
    def check(answer: Any) -> tuple[str, str]:
        if "series(" in str(answer):
            return "unsolved", "returned unevaluated"
        value = evaluate(answer, dict(x=0.05)) if isinstance(answer, Expr) else None
        if value is None:
            return "unverified", "not evaluable"
        if abs(value - math.sin(math.cos(1.05))) > 1e-12:
            return "wrong", f"value {value!r} at x=0.05"
        return "verified", f"terms={term_count(answer)}"

    return check


BENCHES: dict[str, Callable[[], list[Problem]]] = {"B": bench_b, "I": bench_i}


# ---------------------------------------------------------------------------
# The runner: one case budget, the bench's statuses, minimum over rounds
# ---------------------------------------------------------------------------


class Budget(Exception):
    """A case exceeded its time budget."""


def alarm(_signum: int, _frame: Any) -> None:
    raise Budget


def measure(op: Callable[..., Any], args: tuple[Any, ...], rounds: int) -> tuple[Any, float]:
    """Call the operation, keeping the answer of the last round and the minimum time."""
    best = math.inf
    answer = None
    for _ in range(rounds):
        started = time.perf_counter()
        answer = op(*args)
        best = min(best, time.perf_counter() - started)
    return answer, best


def run(bench: str, rounds: int, budget: float) -> dict[str, int]:
    """Run one bench and print its table; return the status counts."""
    problems = BENCHES[bench]()
    tally: dict[str, int] = {}
    print(f"\n=== bench {bench}: {len(problems)} cases, symb_anafis {version('symb_anafis')} ===")
    print(f"{'status':18s} {'case':46s} {'time':>9s}  detail")
    for problem in problems:
        op = OPS.get(problem.op)
        if op is None:
            status, detail, elapsed = "unavailable", "", math.nan
        else:
            signal.signal(signal.SIGALRM, alarm)
            signal.setitimer(signal.ITIMER_REAL, budget)
            try:
                answer, elapsed = measure(op, problem.args, rounds)
                status, detail = problem.check(answer)
            except Budget:
                status, detail, elapsed = "timeout", f">{budget:g}s", math.nan
            except Exception as error:
                status, detail, elapsed = "error", f"{type(error).__name__}: {error}", math.nan
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
        tally[status] = tally.get(status, 0) + 1
        shown = "      -" if math.isnan(elapsed) else f"{elapsed:9.4f}"
        print(f"{status:18s} {problem.name:46s} {shown}  {detail}")
    print(f"--- bench {bench}: " + ", ".join(f"{status} {count}" for status, count in sorted(tally.items())))
    return tally


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bench", default="B,I", help="comma-separated benches: B, I")
    parser.add_argument("--rounds", type=int, default=1, help="rounds per case; the minimum is kept")
    parser.add_argument("--budget", type=float, default=120.0, help="seconds allowed per case")
    arguments = parser.parse_args()
    total: dict[str, int] = {}
    for bench in (name.strip().upper() for name in arguments.bench.split(",") if name.strip()):
        if bench not in BENCHES:
            parser.error(f"unknown bench {bench!r}; known: {', '.join(BENCHES)}")
        for status, count in run(bench, arguments.rounds, arguments.budget).items():
            total[status] = total.get(status, 0) + count
    print("\nall benches: " + ", ".join(f"{status} {count}" for status, count in sorted(total.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
