"""Audits Rust source-file structure, visibility gates, module registry purity, and production completeness."""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from .common import ARCHITECTURE_ROOTS, Finding, ROOT, RUST_SOURCE_DIRECTORIES
from .import_parser import is_test_path
from .rust_source import clean_rust_code
from .structure_checks import structural_findings

# Soft ceiling for AGENTS.md file sizing (target: 200 to 500 lines; JIT and VM backends exempt).
COHESION_LINE_LIMIT = 500
FORBIDDEN_VISIBILITY_RE = re.compile(r"\bpub\s*\(\s*(?:crate\s*\)|super\s*\)|in\b[^)]*\))")
PUBLIC_MOD_RE = re.compile(r"\bpub\s+mod\b")
PLACEHOLDER_RE = re.compile(r"\b(?:todo|unimplemented)\s*!\s*\(")
PRIVATE_LIB_USE_RE = re.compile(r"^\s*use\s+")


@dataclass(frozen=True)
class SizeReview:
    path: str
    lines: int


def line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def is_architecture_path(rel: str) -> bool:
    return any(rel == root or rel.startswith(root) for root in ARCHITECTURE_ROOTS)


def rust_source_files() -> List[Path]:
    """Every maintained Rust source file, once each."""
    paths = {
        path
        for relative in RUST_SOURCE_DIRECTORIES
        for path in (ROOT / relative).rglob("*.rs")
        if not {"target", ".local", "__pycache__"}.intersection(path.relative_to(ROOT).parts)
    }
    build_script = ROOT / "build.rs"
    if build_script.is_file():
        paths.add(build_script)
    return sorted(paths)


def run_structure_audit(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Audit Rust source-file structure, visibility constraints, module registry purity, and production completeness.")
    parser.add_argument("--json", action="store_true", help="Print findings as JSON.")
    parser.add_argument("--deny-oversized", action="store_true", help="Treat the 500-line cohesion target as an error (JIT and VM backends exempt).")
    args = parser.parse_args(argv)

    findings: List[Finding] = []
    oversized_files: List[SizeReview] = []

    for path in rust_source_files():
        is_benchmark = "benches" in path.relative_to(ROOT).parts
        test_file = is_test_path(path) and not is_benchmark
        if test_file:
            continue
        rel = path.relative_to(ROOT).as_posix()
        crate_source = rel.startswith("src/")
        text = path.read_text(encoding="utf-8")
        cleaned = clean_rust_code(text, scrub_attributes=False)

        for match in FORBIDDEN_VISIBILITY_RE.finditer(cleaned):
            findings.append(Finding("forbidden_visibility", rel, line_number(cleaned, match.start()), match.group(0)))
        for match in PUBLIC_MOD_RE.finditer(cleaned):
            findings.append(Finding("public_module_declaration", rel, line_number(cleaned, match.start()),
                                    "declare private `mod` and re-export items explicitly via `pub use`"))
        for match in PLACEHOLDER_RE.finditer(cleaned):
            findings.append(Finding("placeholder_in_production", rel, line_number(cleaned, match.start()), match.group(0)))
        findings.extend(structural_findings(text, rel, registry=crate_source and path.name in {"mod.rs", "lib.rs"}, test_file=is_benchmark))
        if rel == "src/lib.rs":
            for number, line in enumerate(cleaned.splitlines(), 1):
                if PRIVATE_LIB_USE_RE.match(line):
                    findings.append(Finding("private_import_in_library_facade", rel, number, line.strip()))

        line_count = len(text.splitlines())
        if crate_source and line_count > COHESION_LINE_LIMIT and not is_architecture_path(rel):
            oversized_files.append(SizeReview(path=rel, lines=line_count))
            if args.deny_oversized:
                findings.append(Finding("oversized_source_file", rel, 1, f"{line_count} lines exceeds the {COHESION_LINE_LIMIT}-line cohesion target"))

    if args.json:
        payload = {
            "findings": [f.__dict__ for f in findings],
            "oversized_files": [o.__dict__ for o in oversized_files],
        }
        print(json.dumps(payload, indent=2))
        return 0 if not findings else 1

    print(f"Structure findings: {len(findings)}")
    print(f"Files > {COHESION_LINE_LIMIT} lines (JIT and VM backends exempt): {len(oversized_files)}")

    if findings:
        print("\nFindings:")
        for f in findings:
            print(f"  {f.path}:{f.line} [{f.kind}] {f.detail}")
        return 1

    return 0
