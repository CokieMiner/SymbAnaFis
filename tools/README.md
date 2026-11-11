# Development tools

Static audits for `SymbAnaFis`. `tools/audit.py` is the only entry point; it
runs one section or all of them and exits nonzero when any section reports a
violation, so it runs unchanged in CI and pre-commit hooks.

| Section | Responsibility |
| :--- | :--- |
| `structure` | Source-file structure, visibility, registry purity, lint attributes, and production completeness. |
| `imports` | Import boundaries, grouping order, facade re-exports, and aliases. |
| `allows` | Lint allowance and expectation inventory with reason and `dead_code` validation. |
| `python` | Python tooling syntax, package-facade purity, wildcard imports, and test placement. |

```sh
python3 tools/audit.py                      # every section
python3 tools/audit.py structure --deny-oversized
python3 tools/audit.py imports --json
python3 tools/audit.py allows --all-lints
```

`--json` applies to a single section. `--lint`, `--prod-only`, `--test-only`,
`--non-clippy`, and `--all-lints` apply to `allows`.

## Audited trees

`src/`, `bindings/python/src/`, and `examples/`, plus `build.rs`. Nested
`target/`, `__pycache__/`, and `.local/` trees are skipped; the Python checks
also skip `.venv/` and `data/`.

The shared scanner preserves offsets while masking comments and literals,
handles nested comments and balanced delimiters, and reads complete item and use
declarations. It does not expand Rust macros or replace Cargo's type, cfg, and
name-resolution checks. Source branches are inspected regardless of the current
host target.

## Structure

- Restricted visibility: no `pub(crate)`, `pub(super)`, or `pub(in ...)`.
- No `pub mod`: declare private `mod` and re-export items with `pub use`.
- No `todo!()` or `unimplemented!()` in production code, and no `#[test]` in
  production files.
- Module registries (`mod.rs`, plus `src/lib.rs`) declare parent imports,
  modules, re-exports, and a final `#[cfg(test)] mod tests`, in that order and
  with external module declarations only.
- Dedicated type owners may declare a separate, gated test child as their final
  item; function files and inline test implementations remain invalid.
- `#[allow(...)]` and `#[expect(...)]`, including nested `cfg_attr` branches,
  require a nonempty literal `reason`, and no attribute may suppress
  `dead_code`.
- `src/lib.rs` contains no private `use`.
- `src/` files stay near the 500-line cohesion target; `native/` (host JIT) and
  `vm/` (SIMD tier dispatch) are exempt. `--deny-oversized` makes it an error.

## Imports

Duplicate bindings and use-tree entries, full group-prefix ordering, wildcard
imports, same-line declarations, facade boundaries, and imports routed through
explicit parent bindings are rejected. Implementation files use `super::Name`;
direct sibling paths are rejected even when that child exists. Distinct cfg
predicates retain literal feature and architecture identities, and ordering
respects rustfmt's single-path/grouped-path convention. Unused aliases are
reported, and deep relative paths (`super::super`), shallow `crate::name`
imports, and cross-subsystem logic imports are findings.

## Allowances

`allow` and `expect` attributes must be inventory-visible with a `reason`.
Missing reasons and `dead_code` suppression are violations, not inventory notes.

## Python

`tools/` and `python/` parse; `__init__.py` contains only docs, imports,
`__all__`, and `__version__`; no wildcard imports; and no tests outside
`python/tests/`.

## Differences from the MpAnaFis suite

`MpAnaFis/tools/audit` audits a multi-crate workspace whose ISA kernels all live
under `arch/`. `SymbAnaFis` is one crate plus a binding crate, so this suite
keeps its own registry order, allows `target_arch` and `target_feature` gating
outside `native/` where `Value`, the mutex alignment constants, and the VM need
it, and audits the PyO3 binding and examples that the MpAnaFis-style source
roots would skip.
