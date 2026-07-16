#!/usr/bin/env python3
"""Check generated NoC/Sys top-level IO bus names against a JSON template."""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


DEFAULT_SYS_PATTERN = "*_*niu_sys/*niu_sys_side.sv"
HDL_SUFFIXES = {".v", ".sv"}
GENERIC_TYPE_TOKENS = {"bus", "if", "interface", "mnoc", "noc"}


class CheckInputError(Exception):
    """Raised when input, template, or HDL parsing is invalid."""


@dataclass(frozen=True)
class Port:
    name: str
    direction: str


@dataclass(frozen=True)
class ParsedModule:
    name: str
    ports: tuple[Port, ...]


@dataclass(frozen=True)
class BusTemplate:
    name: str
    signals: tuple[tuple[str, str], ...]

    @property
    def signal_names(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self.signals)

    @property
    def directions(self) -> dict[str, str]:
        return dict(self.signals)


def _strip_comments(text: str) -> str:
    """Remove Verilog comments while retaining newlines for readable errors."""
    result: list[str] = []
    index = 0
    state = "code"
    while index < len(text):
        char = text[index]
        nxt = text[index + 1] if index + 1 < len(text) else ""
        if state == "code":
            if char == "/" and nxt == "/":
                state = "line_comment"
                result.extend("  ")
                index += 2
                continue
            if char == "/" and nxt == "*":
                state = "block_comment"
                result.extend("  ")
                index += 2
                continue
            if char == '"':
                state = "string"
            result.append(char)
        elif state == "line_comment":
            if char == "\n":
                state = "code"
                result.append(char)
            else:
                result.append(" ")
        elif state == "block_comment":
            if char == "*" and nxt == "/":
                state = "code"
                result.extend("  ")
                index += 2
                continue
            result.append("\n" if char == "\n" else " ")
        else:  # string
            result.append(char)
            if char == "\\" and index + 1 < len(text):
                index += 1
                result.append(text[index])
            elif char == '"':
                state = "code"
        index += 1
    return "".join(result)


def _find_matching(text: str, opening: int, opener: str, closer: str) -> int:
    depth = 0
    in_string = False
    index = opening
    while index < len(text):
        char = text[index]
        if in_string:
            if char == "\\":
                index += 2
                continue
            if char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return index
        index += 1
    raise CheckInputError(f"unbalanced {opener}{closer} in module header")


def _find_port_list(text: str, start: int) -> tuple[int, int]:
    index = start
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        if text[index] == "#":
            index += 1
            while index < len(text) and text[index].isspace():
                index += 1
            if index >= len(text) or text[index] != "(":
                raise CheckInputError("expected '(' after module parameter '#'")
            index = _find_matching(text, index, "(", ")") + 1
            continue
        if text[index] == "(":
            return index, _find_matching(text, index, "(", ")")
        # Skip package import declarations between module name and parameters.
        semicolon = text.find(";", index)
        opening = text.find("(", index)
        hash_pos = text.find("#", index)
        candidates = [pos for pos in (semicolon, opening, hash_pos) if pos >= 0]
        if not candidates:
            break
        next_pos = min(candidates)
        if next_pos == semicolon:
            index = semicolon + 1
        else:
            index = next_pos
    raise CheckInputError("could not locate ANSI module port list")


def _split_top_level(text: str, delimiter: str = ",") -> list[str]:
    result: list[str] = []
    start = 0
    round_depth = square_depth = curly_depth = 0
    in_string = False
    index = 0
    while index < len(text):
        char = text[index]
        if in_string:
            if char == "\\":
                index += 1
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "(":
            round_depth += 1
        elif char == ")":
            round_depth -= 1
        elif char == "[":
            square_depth += 1
        elif char == "]":
            square_depth -= 1
        elif char == "{":
            curly_depth += 1
        elif char == "}":
            curly_depth -= 1
        elif (
            char == delimiter
            and round_depth == 0
            and square_depth == 0
            and curly_depth == 0
        ):
            result.append(text[start:index])
            start = index + 1
        index += 1
    result.append(text[start:])
    return result


def parse_module(path: Path) -> ParsedModule:
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise CheckInputError(f"cannot read HDL file {path}: {exc}") from exc
    text = _strip_comments(source)
    module_match = re.search(r"\bmodule\s+([A-Za-z_][A-Za-z0-9_$]*)", text)
    if not module_match:
        raise CheckInputError(f"no module declaration found in {path}")
    opening, closing = _find_port_list(text, module_match.end())
    declarations = _split_top_level(text[opening + 1 : closing])
    ports: list[Port] = []
    current_direction: str | None = None
    for declaration in declarations:
        direction_match = re.search(r"\b(input|output|inout)\b", declaration)
        if direction_match:
            current_direction = direction_match.group(1)
        if current_direction is None:
            continue
        # Remove an optional top-level default before selecting the final identifier.
        declaration = _split_top_level(declaration, "=")[0]
        identifiers = re.findall(r"[A-Za-z_][A-Za-z0-9_$]*|\\\S+", declaration)
        if not identifiers:
            continue
        name = identifiers[-1]
        if name.startswith("\\"):
            name = name[1:]
        ports.append(Port(name=name, direction=current_direction))
    if not ports:
        raise CheckInputError(f"no ANSI input/output ports found in {path}")
    return ParsedModule(module_match.group(1), tuple(ports))


def load_templates(path: Path) -> dict[str, BusTemplate]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CheckInputError(f"cannot load template {path}: {exc}") from exc
    if not isinstance(raw, dict) or not raw:
        raise CheckInputError("template root must be a non-empty JSON object")
    templates: dict[str, BusTemplate] = {}
    for type_name, definition in raw.items():
        if not isinstance(type_name, str) or not isinstance(definition, dict):
            raise CheckInputError("each template type must map to an object")
        signals: list[tuple[str, str]] = []
        seen: set[str] = set()
        for json_key, direction in (("inputs", "input"), ("outputs", "output")):
            entries = definition.get(json_key)
            if not isinstance(entries, list):
                raise CheckInputError(f"{type_name}.{json_key} must be a list")
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                    raise CheckInputError(
                        f"each {type_name}.{json_key} entry needs a string 'name'"
                    )
                name = entry["name"]
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name):
                    raise CheckInputError(f"invalid bus signal name: {type_name}.{name}")
                if name in seen:
                    raise CheckInputError(f"duplicate bus signal in {type_name}: {name}")
                seen.add(name)
                signals.append((name, direction))
        if not signals:
            raise CheckInputError(f"template type {type_name} has no signals")
        templates[type_name] = BusTemplate(type_name, tuple(signals))
    return templates


def discover_sys_files(root: Path, patterns: Sequence[str]) -> list[Path]:
    if not root.is_dir():
        raise CheckInputError(f"Sys root is not a directory: {root}")
    discovered: dict[str, Path] = {}
    for pattern in patterns:
        if Path(pattern).is_absolute():
            raise CheckInputError(f"Sys pattern must be relative: {pattern}")
        try:
            matches = root.glob(pattern)
            for path in matches:
                if (
                    path.is_file()
                    and not path.is_symlink()
                    and path.suffix.lower() in HDL_SUFFIXES
                ):
                    resolved = path.resolve()
                    discovered[str(resolved)] = resolved
        except (OSError, ValueError) as exc:
            raise CheckInputError(f"invalid Sys glob pattern {pattern!r}: {exc}") from exc
    return sorted(discovered.values(), key=lambda item: item.relative_to(root.resolve()).as_posix())


def _type_tokens(type_name: str, templates: dict[str, BusTemplate]) -> set[str]:
    own = set(re.findall(r"[a-z0-9]+", type_name.lower())) - GENERIC_TYPE_TOKENS
    others: list[set[str]] = []
    for other_name in templates:
        if other_name != type_name:
            others.append(set(re.findall(r"[a-z0-9]+", other_name.lower())))
    common = set.intersection(*others) if others else set()
    distinctive = own - common
    return distinctive or own


def _context_matches_token(context: str, token: str) -> bool:
    return bool(
        re.search(
            rf"(?:^|[^a-z0-9]){re.escape(token)}(?:\d+)?(?:[^a-z0-9]|$)",
            context.lower(),
        )
    )


def _resolve_type(
    observed: set[str],
    prefix: str,
    module: ParsedModule,
    display_path: str,
    group_count: int,
    templates: dict[str, BusTemplate],
) -> tuple[str | None, str, list[str]]:
    # An explicit INIU/TNIU role in the port prefix is stronger evidence than
    # an incomplete signal inventory.  Scoring the signal set first can turn a
    # single missing template entry into a full bus misclassification.
    prefix_matches = [
        name
        for name in templates
        if any(
            _context_matches_token(prefix, token)
            for token in _type_tokens(name, templates)
        )
    ]
    if len(prefix_matches) == 1:
        return prefix_matches[0], "port-prefix", prefix_matches

    # Sys-side wrappers commonly have no per-port prefix.  If the file/module
    # names one unambiguous bus role, use that before signal-set scoring too.
    if group_count == 1:
        file_context = f"{module.name}/{display_path}"
        file_matches = [
            name
            for name in templates
            if any(
                _context_matches_token(file_context, token)
                for token in _type_tokens(name, templates)
            )
        ]
        if len(file_matches) == 1:
            return file_matches[0], "module-or-file-name", file_matches

    scores = {
        name: len(observed.intersection(template.signal_names))
        for name, template in templates.items()
    }
    best_score = max(scores.values())
    candidates = sorted(name for name, score in scores.items() if score == best_score)
    if len(candidates) == 1:
        return candidates[0], "signal-set", candidates

    return None, "ambiguous", candidates


def _reverse_direction(direction: str) -> str:
    return {"input": "output", "output": "input", "inout": "inout"}[direction]


def _typo_suggestions(
    module: ParsedModule,
    prefix: str,
    missing: Sequence[str],
    all_suffixes: set[str],
) -> list[dict[str, str]]:
    matched_port_names = {
        port.name
        for port in module.ports
        if any(port.name.endswith(suffix) for suffix in all_suffixes)
    }
    candidates = [port.name for port in module.ports if port.name not in matched_port_names]
    if prefix:
        candidates = [name for name in candidates if name.startswith(prefix)]
    suggestions: list[dict[str, str]] = []
    used: set[str] = set()
    for signal in missing:
        expected = f"{prefix}{signal}"
        close = difflib.get_close_matches(expected, candidates, n=1, cutoff=0.86)
        if close and close[0] not in used:
            suggestions.append({"expected": expected, "actual": close[0]})
            used.add(close[0])
    return suggestions


def analyze_file(
    path: Path,
    side: str,
    display_path: str,
    templates: dict[str, BusTemplate],
) -> dict[str, object]:
    module = parse_module(path)
    all_suffixes = sorted(
        {signal for template in templates.values() for signal in template.signal_names},
        key=lambda item: (-len(item), item),
    )
    grouped: dict[str, dict[str, Port]] = {}
    for port in module.ports:
        suffix = next((name for name in all_suffixes if port.name.endswith(name)), None)
        if suffix is None:
            continue
        prefix = port.name[: -len(suffix)] if suffix else port.name
        grouped.setdefault(prefix, {})[suffix] = port

    groups: list[dict[str, object]] = []
    all_suffix_set = set(all_suffixes)
    for prefix in sorted(grouped):
        observed_ports = grouped[prefix]
        type_name, basis, candidates = _resolve_type(
            set(observed_ports), prefix, module, display_path, len(grouped), templates
        )
        if type_name is None:
            groups.append(
                {
                    "status": "FAIL",
                    "type": "UNKNOWN",
                    "type_basis": basis,
                    "type_candidates": candidates,
                    "prefix": prefix,
                    "matched": len(observed_ports),
                    "expected": None,
                    "missing": [],
                    "direction_errors": [],
                    "possible_typos": [],
                    "possible_prefix_split": None,
                }
            )
            continue
        template = templates[type_name]
        missing = [name for name in template.signal_names if name not in observed_ports]
        direction_errors: list[dict[str, str]] = []
        for signal, template_direction in template.signals:
            port = observed_ports.get(signal)
            if port is None:
                continue
            expected_direction = (
                template_direction if side == "noc" else _reverse_direction(template_direction)
            )
            if port.direction != expected_direction:
                direction_errors.append(
                    {
                        "signal": signal,
                        "port": port.name,
                        "expected": expected_direction,
                        "actual": port.direction,
                    }
                )
        status = "PASS" if not missing and not direction_errors else "FAIL"
        groups.append(
            {
                "status": status,
                "type": type_name,
                "type_basis": basis,
                "type_candidates": candidates,
                "prefix": prefix,
                "matched": len(template.signal_names) - len(missing),
                "expected": len(template.signal_names),
                "missing": missing,
                "direction_errors": direction_errors,
                "possible_typos": _typo_suggestions(
                    module, prefix, missing, all_suffix_set
                ),
                "possible_prefix_split": None,
            }
        )

    # A small, incomplete group with a nearly identical prefix often means one
    # port escaped from the dominant group. Keep this as a hint, not classification.
    for group in groups:
        if not isinstance(group["expected"], int) or group["matched"] > 2:
            continue
        alternatives = [
            other
            for other in groups
            if other is not group
            and other["type"] == group["type"]
            and other["matched"] > group["matched"]
            and difflib.SequenceMatcher(
                None, str(group["prefix"]), str(other["prefix"])
            ).ratio()
            >= 0.80
        ]
        if alternatives:
            dominant = max(alternatives, key=lambda item: int(item["matched"]))
            group["possible_prefix_split"] = dominant["prefix"]

    file_status = "PASS" if groups and all(g["status"] == "PASS" for g in groups) else "FAIL"
    return {
        "side": side.upper(),
        "file": display_path,
        "module": module.name,
        "status": file_status,
        "error": None if groups else "no bus groups recognized",
        "groups": groups,
    }


def build_report(
    template_path: Path,
    noc_path: Path,
    sys_root: Path,
    patterns: Sequence[str],
    templates: dict[str, BusTemplate],
    sys_files: Sequence[Path],
) -> dict[str, object]:
    noc_result = analyze_file(noc_path, "noc", str(noc_path), templates)
    root = sys_root.resolve()
    sys_results = [
        analyze_file(path, "sys", path.relative_to(root).as_posix(), templates)
        for path in sys_files
    ]

    def summary(files: Sequence[dict[str, object]]) -> dict[str, int]:
        groups = [group for item in files for group in item["groups"]]  # type: ignore[index]
        return {
            "files": len(files),
            "candidate_groups": len(groups),
            "complete_groups": sum(group["status"] == "PASS" for group in groups),
        }

    noc_files = [noc_result]
    passed = all(item["status"] == "PASS" for item in noc_files + sys_results)
    return {
        "status": "PASS" if passed else "FAIL",
        "template": str(template_path),
        "sys_discovery": {
            "root": str(sys_root),
            "patterns": list(patterns),
            "files_found": len(sys_files),
        },
        "noc": {"summary": summary(noc_files), "files": noc_files},
        "sys": {"summary": summary(sys_results), "files": sys_results},
    }


def render_text(report: dict[str, object]) -> str:
    discovery = report["sys_discovery"]
    lines = [
        "IO Naming Check Report",
        "======================",
        f"Status: {report['status']}",
        f"Template: {report['template']}",
        f"Sys root: {discovery['root']}",  # type: ignore[index]
        f"Sys patterns: {', '.join(discovery['patterns'])}",  # type: ignore[index]
        f"Sys files found: {discovery['files_found']}",  # type: ignore[index]
    ]
    for side_key, heading in (("noc", "NOC side"), ("sys", "SYS side")):
        section = report[side_key]
        summary = section["summary"]  # type: ignore[index]
        lines.extend(
            [
                "",
                heading,
                "-" * len(heading),
                f"Files checked: {summary['files']}",
                f"Candidate groups: {summary['candidate_groups']}",
                f"Complete groups: {summary['complete_groups']}",
            ]
        )
        for file_result in section["files"]:  # type: ignore[index]
            lines.extend(
                [
                    "",
                    f"File: {file_result['file']}",
                    f"Module: {file_result['module']}",
                    f"File status: {file_result['status']}",
                ]
            )
            if file_result["error"]:
                lines.append(f"Error: {file_result['error']}")
            for group in file_result["groups"]:
                prefix = group["prefix"] or "<empty>"
                expected = group["expected"] if group["expected"] is not None else "unknown"
                lines.extend(
                    [
                        f"  [{group['status']}] {group['type']}",
                        f"    Prefix: {prefix}",
                        f"    Type detection: {group['type_basis']}",
                        f"    Matched: {group['matched']}/{expected}",
                    ]
                )
                if group["type"] == "UNKNOWN":
                    lines.append(f"    Type candidates: {', '.join(group['type_candidates'])}")
                if group["missing"]:
                    lines.append(f"    Missing ({len(group['missing'])}):")
                    lines.extend(f"      - {name}" for name in group["missing"])
                if group["direction_errors"]:
                    lines.append(f"    Direction errors ({len(group['direction_errors'])}):")
                    lines.extend(
                        f"      - {error['port']}: expected {error['expected']}, got {error['actual']}"
                        for error in group["direction_errors"]
                    )
                if group["possible_typos"]:
                    lines.append("    Possible typos:")
                    lines.extend(
                        f"      - expected {item['expected']}, found {item['actual']}"
                        for item in group["possible_typos"]
                    )
                if group["possible_prefix_split"] is not None:
                    split = group["possible_prefix_split"] or "<empty>"
                    lines.append(f"    Possible prefix split from: {split}")
    return "\n".join(lines) + "\n"


def render_terminal_summary(report: dict[str, object]) -> str:
    if report["status"] == "PASS":
        return "IO CHECK: PASS\n"
    failed_files: list[str] = []
    for side_key in ("noc", "sys"):
        section = report[side_key]
        failed_files.extend(
            Path(str(item["file"])).name
            for item in section["files"]  # type: ignore[index]
            if item["status"] == "FAIL"
        )
    lines = ["IO CHECK: FAIL", "Failed files:"]
    lines.extend(f"  - {path}" for path in failed_files)
    return "\n".join(lines) + "\n"


def _write_report(path: Path, content: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except OSError as exc:
        raise CheckInputError(f"cannot write report {path}: {exc}") from exc


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", required=True, type=Path, help="bus template JSON")
    parser.add_argument("--noc", required=True, type=Path, help="NoC top-level .v/.sv file")
    parser.add_argument("--sys-root", required=True, type=Path, help="Sys search root")
    parser.add_argument(
        "--sys-pattern",
        action="append",
        help=f"relative Sys glob; repeatable (default: {DEFAULT_SYS_PATTERN})",
    )
    parser.add_argument("--report", type=Path, default=Path("io_check_report.txt"))
    parser.add_argument("--json-report", type=Path, default=Path("io_check_report.json"))
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    patterns = args.sys_pattern or [DEFAULT_SYS_PATTERN]
    try:
        if not args.noc.is_file() or args.noc.suffix.lower() not in HDL_SUFFIXES:
            raise CheckInputError(f"NoC input is not a .v/.sv file: {args.noc}")
        templates = load_templates(args.template)
        sys_files = discover_sys_files(args.sys_root, patterns)
        if not sys_files:
            raise CheckInputError(
                f"no Sys HDL files matched under {args.sys_root}: {', '.join(patterns)}"
            )
        report = build_report(
            args.template, args.noc.resolve(), args.sys_root, patterns, templates, sys_files
        )
        text_report = render_text(report)
        _write_report(args.report, text_report)
        _write_report(args.json_report, json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    except CheckInputError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(render_terminal_summary(report), end="")
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
