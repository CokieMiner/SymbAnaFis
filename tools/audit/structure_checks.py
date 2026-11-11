"""Structural rules that require item boundaries rather than line regexes."""

from __future__ import annotations

import re

from .common import Finding
from .items import attributes, cfg_requires_test, top_level_items
from .rust_source import clean_rust_code, matching_delimiter, split_top_level


def lint_attribute_findings(attribute, path: str, text: str) -> list[Finding]:
    """Require a nonempty literal reason on every `allow`/`expect` and reject `dead_code` suppression."""
    findings: list[Finding] = []
    line = text.count("\n", 0, attribute.start) + 1
    attribute_code = clean_rust_code(attribute.raw, scrub_attributes=False)
    for lint in re.finditer(r"\b(allow|expect)\s*\(", attribute_code):
        end = matching_delimiter(attribute_code, lint.end() - 1, "(", ")")
        if end is None:
            continue
        names = [
            entry.split("=", 1)[0].strip()
            for part in split_top_level(attribute_code[lint.end():end])
            if (entry := part.strip()) and entry.split("=", 1)[0].strip() != "reason"
        ]
        if "dead_code" in names:
            findings.append(Finding("dead_code_suppression", path, line,
                                    "gate the item, imports, and reexports for the configurations that use it"))
        if not attribute_reason(attribute.raw, attribute_code, lint.end(), end):
            findings.append(Finding(f"{lint.group(1)}_without_reason", path, line,
                                    "lint allowances and expectations, including cfg_attr branches, require a nonempty reason"))
    return findings


def attribute_reason(raw: str, cleaned: str, start: int, end: int) -> str | None:
    """Return the `reason` literal of one lint attribute body, read from the unmasked source."""
    key = re.search(r"\breason\s*=", cleaned[start:end])
    if not key:
        return None
    value = raw[start + key.end():end].lstrip()
    literal = re.match(r'"((?:\\.|[^"\\])*)"', value, re.DOTALL)
    if literal:
        return literal[1]
    raw_literal = re.fullmatch(r'r(#*)"(.*)"\1\s*,?\s*', value, re.DOTALL)
    return raw_literal[2] if raw_literal else None


def structural_findings(text: str, path: str, *, registry: bool, test_file: bool) -> list[Finding]:
    findings = []
    def add(kind: str, offset: int, detail: str) -> None:
        findings.append(Finding(kind, path, text.count("\n", 0, offset) + 1, detail))

    try:
        attrs = attributes(text)
        items = top_level_items(text)
    except ValueError as error:
        add("unparsed_rust_structure", 0, str(error))
        return findings
    for attribute in attrs:
        findings.extend(lint_attribute_findings(attribute, path, text))
        if not test_file and re.fullmatch(r"(?:test|(?:\w+::)+test)(?:\s*\(.*\))?", attribute.code, re.DOTALL):
            add("test_in_production_file", attribute.start, "test functions belong in a dedicated tests.rs or tests/ directory")
    if registry:
        stage = 0
        for item in items:
            is_test_module = item.kind == "mod" and (item.name == "tests" or item.name.endswith("_tests"))
            if is_test_module:
                if not any(cfg_requires_test(attribute.code) for attribute in item.attributes):
                    add("test_module_without_test_gate", item.start, "test module must be disabled outside cfg(test)")
                current = 3
            elif item.kind == "use":
                current = 2 if re.match(r"pub\b", item.header) else 0
            elif item.kind in {"mod", "extern crate"}:
                current = 1
            else:
                add("implementation_in_module_registry", item.start, item.header)
                continue
            if current < stage:
                add("module_registry_order", item.start, "required order: parent imports, modules, reexports, test modules")
            stage = max(stage, current)
            if item.kind == "mod" and not text[item.start:item.end].rstrip().endswith(";"):
                add("inline_module_in_registry", item.start, "module registries contain external module declarations only")
    if not test_file:
        cleaned = clean_rust_code(text, scrub_attributes=False)
        # Dedicated type owners declare descendants directly so their fields stay
        # private without requiring an intermediate forwarding module.
        type_owner = any(item.kind in {"struct", "enum", "union"} for item in items)
        for index, item in enumerate(items):
            if item.kind != "mod":
                continue
            named_test = item.name == "tests" or item.name.endswith("_tests")
            gated = any(cfg_requires_test(attribute.code) for attribute in item.attributes)
            if not (named_test or gated):
                continue
            if not registry:
                if not type_owner:
                    add("test_module_outside_owner", item.start, "declare tests in mod.rs or a dedicated type owner")
                if not gated:
                    add("test_module_without_test_gate", item.start, "test module must be disabled outside cfg(test)")
                if index != len(items) - 1:
                    add("test_module_not_last", item.start, "test declaration must be the final item of its type owner")
            if cleaned[item.start:item.end].rstrip().endswith("}"):
                add("inline_test_module", item.start, "test implementations must be in separate files")
    return findings
