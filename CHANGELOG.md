# Changelog

All notable changes to `symb_anafis` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## Index
- [0.9.1](#091---2026-12-29)
- [0.9.0](#090---2026-12-27)
- [Historical Archive (v0.4.0 – v0.8.1)](docs/CHANGELOG_ARCHIVE.md)

---

## [0.9.1] - 2026-12-29

Two things changed: an exact integer product too large for the integer tier now
has a canonical form, and the numeric backend no longer wraps on overflow.

### Added
- **Canonical form for integer products that do not fit.** A product of integer
  literals whose value exceeds `i64` is rewritten as the smallest factor times
  the largest cofactor that both fit:

  ```text
  2^40 * 2^40          ->  262144*4611686018427387904      (2^18 * 2^62)
  6 * 1832624140942…   ->  2*5497872422827771602
  x * 2^80             ->  262144*4611686018427387904*x
  2^50 * 2^50 * 2^10   ->  281474976710656*4611686018427387904  (2^48 * 2^62)
  ```

  The form depends on the value alone, not on the order the factors were built
  in, so the same product reached along two paths prints the same way. The sign
  goes on the smaller factor.
- **It declines instead of guessing.** The literals stay exactly as built when
  the product is larger than `i64::MAX` squared (`2^140`), when no pair of `i64`
  factors exists (`2^125`: the largest cofactor `2^62` leaves `2^63` behind), or
  when the factorisation cannot be certified. A declined split is never an
  approximation.
- `examples/benchmarks/python/casbench_local.py`: a local replay of the casbench
  benches B and I, with their fixed inputs, checks and statuses. It reports 25
  verified, 8 verified numeric, 2 unsolved and 13 unavailable cases, and no
  wrong answer.

### Changed
- **`num_anafis` 0.2.** `Number`, `Real`, `Complex` and `Numeric` stay exact
  while the tier can hold the result, and promote to the float tier when it
  cannot, instead of wrapping. The expression layer keeps its exactness: an
  overflowing product folds into one literal, splits, or stays symbolic.
  `Real::is_exact` reports a promotion — it is the only silent coercion left,
  and the docs now say so.

### Fixed
- `4 * 2^62` used to evaluate to `0`, and `-i64::MIN` to `i64::MIN`. Both
  promote now, in the direct evaluator and in compiled programs.

## [0.9.0] - 2026-12-27

Version 0.9.0 is a ground-up redesign of `symb_anafis` focused on high performance, immutable DAG semantics, exact rational arithmetic via `NumAnaFis`, a single canonical owning-type API, and aligned Rust and Python bindings.

### Added
- **Immutable hash-consed expression DAG:** `Expr` nodes are interned with $O(1)$ cloning, equality, and hashing, canonical construction, private compact polynomial storage, and domain-preserving simplification (`DomainSafety`).
- **Exact numeric backend (`NumAnaFis` 0.1):** re-exports `Number`, `Real`, `Complex`, and `Numeric`. Integers and reduced rationals stay exact without silent float coercion; operations that exceed native numeric capacity remain symbolic. Elementary, error, Eulerian, and Riemann zeta kernels support both real and complex domains; `elliptic_k`, `elliptic_e`, `lambertw`, `hermite`, `assoc_legendre`, and `bessel*` currently provide proved real-domain native kernels (off-axis complex calls stay symbolic on construction and return `NaN` in native backends).
- **Compiled evaluator, Native JIT, and WebAssembly export:**
  - `Program` and `MultiProgram` compile single- and multi-output expressions into register bytecode with reusable per-thread `Workspace`s, scalar/batch evaluation, SIMD dispatch (`std`), and parallel batch evaluation (`rayon`).
  - `with_native()` (`native_jit` feature) lowers compiled programs to host machine code on `x86_64`, `aarch64`, and `riscv64` (Linux, macOS, Windows), with lazy AVX2/AVX-512 SIMD batch kernels on `x86_64`.
  - `to_wasm_bytes()` exports standalone WebAssembly modules.
- **Calculus and uncertainty:** arbitrary-order `derivative`, `partial_derivatives`, `directional_derivative`, `gradient`, `jacobian`, `hessian`, `laplacian`, plus `Uncertainty` and `CovarianceMatrix` (`new`, `diagonal`, `symbolic_diagonal`, `symbolic_correlated`, `from_factor`, `contract`, and `recontract`).
- **Pattern matching, rewriting, and assumptions:** `Pattern`, `Replacement`, `RewriteRule`, `Substitution`, `Substitutions`, mutable symbol assumptions (`Symbol::set_properties`), and custom return-domain declarations (`UserFunction::returns`).
- **Configurable simplification:** `Expr::compact`, `Expr::expand`, `Expr::factor`, and `SimplificationSequence` with custom steps, targets, termination policies, and domain safety.
- **Multivariate polynomial engine:** canonical sparse polynomials over exact rational coefficients with adaptive multiplication (dense, multi-prime Kronecker/NTT via `NTTAnaFis`, packed heap merge), exact division, and certified modular multivariate GCD (Brown dense + Zippel sparse interpolation with CRT lifting).
- **Zero-copy parser diagnostics:** `Context::parse` with byte-range `Span` error reporting (`ParseError`).
- **`no_std + alloc` default build:** core Rust crate builds without `std`; `std`, `native_jit`, `rayon`, and `num-traits` are opt-in features.
- **Typed Python bindings:** aligned owning-class API with `py.typed`, complete `_native.pyi` type stubs, optional zero-copy NumPy N-D buffer batches (`out=`, `meshgrid` broadcasting), and `__array_ufunc__`.

### Changed
- **Single canonical API:** replaced the overlapping string, free-function, and builder APIs (`diff`, `Diff`, `simplify`, `Simplify`, `evaluate_str`, etc.) with methods on owning types (`Context`, `Symbol`, `Expr`, `Program`, `MultiProgram`, `SimplificationSequence`, `Uncertainty`).
- **Scoped namespaces:** `Context` owns symbol and `UserFunction` registrations cleanly instead of relying on global mutable symbol tables.
- **Structured error types:** dedicated `ParseError`, `EvalError`, `SimplifyError`, `RewriteError`, `SubstitutionError`, `SymbolError`, `FunctionError`, and `UncertaintyError`.

### Removed / Breaking Changes
- **Cargo features:** renamed `parallel` to `rayon` (implies `std`), moved Python bindings out of the `python` feature on the root crate into the dedicated Python package, and added `std`, `native_jit`, and `num-traits`.
- **Legacy Rust exports:** removed `DiffError` (replaced by structured error types), `MathScalar`, `ToParamName`, `CovEntry`, `Dual`, `CompiledEvaluator`, `eval_f64`, the `visitor` and `parallel` modules, string-based free functions (`diff`, `simplify`, `parse`, `evaluate_str`, `gradient_str`, `hessian_str`, `jacobian_str`), legacy builders (`Diff`, `Simplify`), and global symbol-table helpers (`symb`, `symb_new`, `symb_get`, `clear_symbols`, etc.).
- **Uncertainty API:** removed `uncertainty_propagation` and `relative_uncertainty` free functions in favor of `Uncertainty` and `CovarianceMatrix`.
- **Python exports:** removed top-level `evaluate_parallel`, `eval_f64`, `Dual`, `Diff`, `Simplify`, `CompiledEvaluator`, and string/global-symbol free functions in favor of the owning-class API (`Context`, `Expr`, `Evaluator`, `SimplificationSequence`, `Uncertainty`).

### Migrating from 0.8.x to 0.9.0

#### Rust

| 0.8.x | 0.9.0 |
|---|---|
| Feature `parallel` | Feature `rayon` |
| `DiffError` | Specific error types (`ParseError`, `EvalError`, `SimplifyError`, etc.) |
| `symb("x")` | `let ctx = Context::new()?; let x = ctx.symb("x")?;` (or `Symbol::intern("x")?`) |
| `parse("x^2 + sin(x)", ...)` | `ctx.parse("x^2 + sin(x)")?` |
| `diff("x^2", "x", &[], None)` / `Diff::new().differentiate(&e, &x)` | `e.derivative(x, 1)` (or `Expr::derivative(e, x, 1)`) |
| `gradient(&f, &[&x, &y])` / `hessian(&f, ...)` | `f.gradient(&[x, y])` / `f.hessian(&[x, y])` |
| `jacobian(&[&f1, &f2], &[&x, &y])` | `[f1, f2].jacobian(&[x, y])` (via `Jacobian` trait) |
| `simplify(...)` / `Simplify::new().simplify(&e)` | `e.compact()?`, `e.expand()?`, `e.factor()?`, or `SimplificationSequence` |
| `CompiledEvaluator::compile(&e, &[&x], None)` | `Program::compile(&e, &[x])?` (or `MultiProgram::compile(&exprs, &[x])?`) |
| `evaluator.evaluate(&[0.5])` | `program.eval(&[0.5])` / `program.with_native()?.eval(&[0.5])` |
| `uncertainty_propagation(...)` | `Uncertainty::propagate(...)` with `CovarianceMatrix` |

#### Python

| 0.8.x | 0.9.0 |
|---|---|
| `symb_anafis.symb("x")` / `symb_anafis.parse("x^2")` | `ctx = Context(); x = ctx.symb("x"); expr = ctx.parse("x^2")` |
| `symb_anafis.diff("x^2", "x")` / `Diff().differentiate(e, x)` | `expr.derivative(x)` |
| `gradient(f, [x, y])` / `hessian(f, [x, y])` | `f.gradient([x, y])` / `f.hessian([x, y])` |
| `simplify("sin(x)^2 + cos(x)^2")` / `Simplify().simplify(e)` | `expr.compact()` / `expr.expand()` / `expr.factor()` / `SimplificationSequence` |
| `CompiledEvaluator.compile(e, [x])` | `ev = Evaluator(expr, [x])` (supports single or multi-output, `.with_native()`, `.to_wasm_bytes()`) |
| `evaluate_parallel(...)` / `eval_f64(...)` | `ev.evaluate_batch(inputs, parallel=True)` |
| `uncertainty_propagation(...)` | `Uncertainty.propagate(...)` with `CovarianceMatrix` |

---

## Older Releases

For releases prior to version 0.9.0 (v0.4.0 through v0.8.1), please refer to the [Changelog Archive](docs/CHANGELOG_ARCHIVE.md).

---

[0.9.0]: https://github.com/CokieMiner/SymbAnaFis/releases/tag/v0.9.0
