"""Writes summary.md and summary.json for one run of an e2e section.

Reads pytest's JUnit XML (the API cases) and Playwright's JSON report (the browser
cases), cases.json from a section with a runner of its own, and results.json from
company-name-search. A skipped case is BLOCKED, neither passed nor failed: conftest's
``require_reachable`` skips the cases of a job board that does not answer.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass
class CaseResult:
    name: str
    tier: str  # 'API' | 'UI'
    status: str  # 'PASS' | 'FAIL' | 'BLOCKED'
    duration_s: float
    detail: str = ""


def _parse_junit(path: Path) -> list[CaseResult]:
    if not path.exists():
        return []
    tree = ET.parse(path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    out: list[CaseResult] = []
    for suite in suites:
        for case in suite.findall("testcase"):
            classname = case.get("classname", "")
            name = case.get("name", "")
            full_name = f"{classname}::{name}" if classname else name
            duration = float(case.get("time", "0") or 0)
            skipped = case.find("skipped")
            failure = case.find("failure")
            error = case.find("error")
            if skipped is not None:
                status = "BLOCKED"
                detail = (skipped.get("message") or skipped.text or "").strip()
            elif failure is not None or error is not None:
                status = "FAIL"
                node = failure if failure is not None else error
                detail = (node.get("message") or "").strip()
            else:
                status = "PASS"
                detail = ""
            out.append(CaseResult(full_name, "API", status, duration, detail))
    return out


# Cases left over when Playwright stops early: see maxFailures in its config.
NOT_REACHED = "not run, because enough others had failed"


def _walk_playwright_suites(suites: list[dict[str, Any]], prefix: str = "") -> list[CaseResult]:
    out: list[CaseResult] = []
    for suite in suites:
        title = suite.get("title", "")
        new_prefix = f"{prefix}{title} > " if title else prefix
        for spec in suite.get("specs", []):
            spec_title = f"{new_prefix}{spec.get('title', '')}"
            for test in spec.get("tests", []):
                results = test.get("results", [])
                duration_ms = sum(r.get("duration", 0) for r in results)
                status = "PASS"
                detail = ""
                outcome = test.get("status") or (results[-1].get("status") if results else "")
                if outcome == "skipped":
                    status = "BLOCKED"
                    if not results or results[-1].get("status") == "interrupted":
                        detail = NOT_REACHED
                elif outcome not in ("expected", "passed"):
                    status = "FAIL"
                    for r in results:
                        if r.get("error"):
                            detail = str(r["error"].get("message", ""))[:500]
                            break
                out.append(CaseResult(spec_title, "UI", status, duration_ms / 1000.0, detail))
        out.extend(_walk_playwright_suites(suite.get("suites", []), new_prefix))
    return out


def _parse_playwright(path: Path) -> list[CaseResult]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        return []
    return _walk_playwright_suites(data.get("suites", []))


def _parse_name_search(path: Path) -> list[CaseResult]:
    """Its known limitations are neither passed nor failed. Any verdict not named here failed."""
    if not path.exists():
        return []
    statuses = {"PASS": "PASS", "FIXED": "PASS", "KNOWN": "BLOCKED", "SKIP": "BLOCKED"}
    return [
        CaseResult(
            case["key"],
            "API",
            statuses.get(case["verdict"], "FAIL"),
            sum(attempt["seconds"] for attempt in case["attempts"]),
            "" if case["verdict"] == "PASS" else f"{case['verdict']}: {case['known_limitation'] or case['actual']}",
        )
        for case in json.loads(path.read_text())["cases"]
    ]


def write(
    artifacts: Path,
    *,
    section: str,
    seconds: int,
    exit_code: int,
    fast: bool,
    interrupted: bool,
    blocked: list[str],
    notes: list[str],
    missed: list[str],
) -> int:
    """``notes`` are things this run does not check, in words, and ``missed`` the ones it
    should have. The answer is the exit code: a run without a case did not pass."""
    cases = _parse_junit(artifacts / "pytest-junit.xml")
    # The second one is live-view --live.
    for ui in ("ui", "ui-live"):
        cases += _parse_playwright(artifacts / ui / "playwright-report.json")
    cases += _parse_name_search(artifacts / "results.json")
    if (artifacts / "cases.json").exists():
        cases += [CaseResult(**case) for case in json.loads((artifacts / "cases.json").read_text())]
    exit_code = exit_code or int(not cases)
    count = {status: sum(case.status == status for case in cases) for status in ("PASS", "FAIL", "BLOCKED")}
    summary = {
        "section": section,
        "fast": fast,
        "interrupted": interrupted,
        "seconds": seconds,
        "exitCode": exit_code,
        "blockedBoards": blocked,
        "notes": notes,
        "missed": missed,
        "counts": {name.lower(): number for name, number in count.items()},
        "cases": [asdict(case) for case in cases],
    }
    (artifacts / "summary.json").write_text(json.dumps(summary, indent=2))

    lines = [
        f"# e2e {section}{' --fast' if fast else ''}",
        "",
        f"{count['PASS']} passed, {count['FAIL']} failed, {count['BLOCKED']} blocked, in {seconds} s",
        "",
        *(f"- Board not reachable: {board}" for board in blocked),
        *(f"- Not checked: {note}" for note in [*notes, *missed]),
        "",
        "| Case | Tier | Status | Duration | Notes |",
        "|---|---|---|---|---|",
    ]
    for case in cases:
        note = case.detail.splitlines()[0][:140] if case.detail else ""
        lines.append(f"| {case.name} | {case.tier} | {case.status} | {case.duration_s:.1f}s | {note} |")
    lines += ["", _verdict(count, exit_code, interrupted, missed)]
    (artifacts / "summary.md").write_text("\n".join(lines) + "\n")
    return exit_code


def _verdict(count: dict[str, int], exit_code: int, interrupted: bool, missed: list[str]) -> str:
    if interrupted:
        # The servers went away under the cases that were still to come, so their
        # failures say nothing.
        return "**ABORTED**: stopped before it finished. Neither green nor red: run it again."
    if count["FAIL"] or exit_code:
        return f"**RED**: exit code {exit_code}. With no failed case above, read the logs in stack/."
    if missed:
        return "**INCOMPLETE**: nothing failed, but something that should have been checked was not."
    if count["BLOCKED"]:
        return "**BLOCKED**: nothing failed, but the blocked cases prove nothing."
    return "**GREEN**"
