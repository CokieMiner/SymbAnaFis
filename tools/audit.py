#!/usr/bin/env python3
"""Unified source and tooling auditor: structure, imports, lint allowances, and Python sources.

Run one section or all of them:

    python3 tools/audit.py
    python3 tools/audit.py structure --deny-oversized
    python3 tools/audit.py allows --all-lints

Exit status is nonzero when any selected section reports a violation.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List

# Appends tools root directory to sys.path.
_TOOLS_DIR = Path(__file__).resolve().parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from audit.allow_rules import run_check_allows
from audit.common import Finding
from audit.import_rules import run_import_audit
from audit.structure_rules import run_structure_audit
from audit.tool_checks import collect_python_findings

SECTIONS = ("structure", "imports", "allows", "python")


def forwarded(section: str, args: argparse.Namespace) -> List[str]:
    """Translate shared flags into the arguments of one section runner."""
    arguments: List[str] = []
    if args.json:
        arguments.append("--json")
    if section == "structure" and args.deny_oversized:
        arguments.append("--deny-oversized")
    if section == "allows":
        for flag, value in (
            ("--prod-only", args.prod_only),
            ("--test-only", args.test_only),
            ("--non-clippy", args.non_clippy),
            ("--all-lints", args.all_lints),
        ):
            if value:
                arguments.append(flag)
        if args.lint:
            arguments.extend(["--lint", args.lint])
    return arguments


def run_python_checks(args: argparse.Namespace) -> int:
    findings: List[Finding] = collect_python_findings()
    if args.json:
        print(json.dumps({"findings": [finding.__dict__ for finding in findings]}, indent=2))
    else:
        print(f"Python findings: {len(findings)}")
        for finding in findings:
            print(f"  {finding.path}:{finding.line} [{finding.kind}] {finding.detail}")
    return 0 if not findings else 1


def run_section(section: str, args: argparse.Namespace) -> int:
    if section == "python":
        return run_python_checks(args)
    runner = {"structure": run_structure_audit, "imports": run_import_audit, "allows": run_check_allows}[section]
    return runner(forwarded(section, args))


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SymbAnaFis unified source and tooling auditor.")
    parser.add_argument("section", nargs="?", default="all", choices=("all", *SECTIONS),
                        help="Audit section (default: all)")
    parser.add_argument("--json", action="store_true", help="Emit JSON output for a single section")
    parser.add_argument("--deny-oversized", action="store_true", help="Fail on production files over the cohesion target")
    parser.add_argument("--lint", help="Filter the `allows` inventory to a single lint")
    location = parser.add_mutually_exclusive_group()
    location.add_argument("--prod-only", action="store_true", help="Only production files (`allows`)")
    location.add_argument("--test-only", action="store_true", help="Only test files (`allows`)")
    lint_mode = parser.add_mutually_exclusive_group()
    lint_mode.add_argument("--non-clippy", action="store_true", help="Only non-Clippy lints (`allows`)")
    lint_mode.add_argument("--all-lints", action="store_true", help="Both Clippy and non-Clippy lints (`allows`)")
    args = parser.parse_args(argv)

    if args.section == "all" and args.json:
        parser.error("--json applies to a single section")
    if args.section not in {"all", "allows"} and (args.lint or args.prod_only or args.test_only or args.non_clippy or args.all_lints):
        parser.error("--lint, --prod-only, --test-only, --non-clippy, and --all-lints apply to `allows`")

    sections = SECTIONS if args.section == "all" else (args.section,)
    status = 0
    for section in sections:
        if args.section == "all":
            print(f"\n== {section} ==")
        status |= run_section(section, args)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
