#!/usr/bin/env python
"""Generate a machine-readable course-status snapshot from the human-maintained
progress matrix in ``docs/course-progress/STATUS.md``.

Why this exists
---------------
The 18-week overview used to be a hard-coded table inside the service code. That
is a "fake live status": the API looked like it measured something while it only
repeated a copy-pasted literal. This script makes the single source of truth
explicit:

    docs/course-progress/STATUS.md  (human-maintained matrix, §4)
                 │  parse
                 ▼
    docs/course-progress/course-status.json  (artifact with provenance)

The service then serves the artifact together with its source path and
generation time, so the UI can state where the numbers come from instead of
pretending they are measured at runtime.

Run:
    python scripts/gen_course_status.py          # write the artifact
    python scripts/gen_course_status.py --check  # fail if the artifact is stale
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_MD = os.path.join("docs", "course-progress", "STATUS.md")
OUTPUT_JSON = os.path.join("docs", "course-progress", "course-status.json")

ROW_RE = re.compile(
    r"^\|\s*W(?P<week>\d{2})\s*\|(?P<title>[^|]*)\|(?P<dev>[^|]*)\|"
    r"(?P<test>[^|]*)\|(?P<human>[^|]*)\|(?P<git>[^|]*)\|"
    r"(?:(?P<note>[^|]*)\|)?"
)

STATUS_VALUES = {
    "DEV": {"NOT_STARTED", "IN_PROGRESS", "DEV_COMPLETE", "BLOCKED"},
    "TEST": {"NOT_RUN", "PASS", "FAIL", "PARTIAL"},
    "HUMAN": {"NOT_REQUIRED", "NOT_VERIFIED", "PASS", "FAIL"},
    "GIT": {"NOT_CREATED", "BRANCH_CREATED", "LOCAL_COMMITTED",
            "AWAITING_PUSH_AUTHORIZATION", "PUSHED", "PR_PENDING", "MERGED"},
}


_ENUMS = {
    "dev": ["DEV_COMPLETE", "IN_PROGRESS", "NOT_STARTED", "BLOCKED"],
    "test": ["PASS", "PARTIAL", "FAIL", "NOT_RUN"],
    "human": ["PASS", "PARTIAL", "NOT_VERIFIED", "FAIL", "NOT_REQUIRED", "BLOCKED",
              "NOT_VERIFIED"],
    "git": ["MERGED", "PUSHED", "PR_PENDING", "AWAITING_PUSH_AUTHORIZATION",
            "LOCAL_COMMITTED", "BRANCH_CREATED", "NOT_CREATED"],
}


def _clean(cell: str) -> str:
    return cell.strip().strip("`").strip()


def _enum_and_note(cell: str, kind: str) -> tuple[str, str]:
    """从带注释的单元格里取出枚举值，其余作为 note。

    矩阵是人类维护的，允许写成 `MERGED` (PR #3) 或 PARTIAL（原因）。
    这里只取第一个出现的合法枚举，剩余文本（去掉反引号/括号）作为 note。
    """
    text = _clean(cell)
    for value in _ENUMS[kind]:
        m = re.search(r"" + re.escape(value) + r"", text)
        if m:
            note = (text[: m.start()] + text[m.end():]).strip()
            note = note.replace("`", "").strip(" ()（）,，;；").strip()
            return value, note
    return text, ""


def _git_head() -> str:
    try:
        out = subprocess.run(["git", "-C", REPO_ROOT, "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def parse_status_md(text: str) -> list[dict]:
    weeks: list[dict] = []
    for line in text.splitlines():
        m = ROW_RE.match(line.strip())
        if not m:
            continue
        dev, _ = _enum_and_note(m.group("dev"), "dev")
        test, test_note = _enum_and_note(m.group("test"), "test")
        human, human_note = _enum_and_note(m.group("human"), "human")
        git, git_note = _enum_and_note(m.group("git"), "git")
        notes = "；".join(n for n in (test_note, human_note, git_note) if n)
        explicit = _clean(m.group("note") or "")
        if explicit:
            notes = (explicit + ("；" + notes if notes else ""))
        weeks.append({
            "week": int(m.group("week")),
            "title": _clean(m.group("title")),
            "dev": dev,
            "test": test,
            "human": human,
            "git": git,
            "note": notes,
        })
    return weeks


def validate(weeks: list[dict]) -> list[str]:
    problems: list[str] = []
    if len(weeks) != 18:
        problems.append(f"expected 18 week rows, found {len(weeks)}")
    seen = [w["week"] for w in weeks]
    if seen != list(range(1, 19)):
        problems.append(f"week numbers must be 1..18 in order, got {seen}")
    for w in weeks:
        if w["dev"] not in STATUS_VALUES["DEV"]:
            problems.append(f"W{w['week']:02d} dev status invalid: {w['dev']}")
        if w["test"] not in STATUS_VALUES["TEST"]:
            problems.append(f"W{w['week']:02d} test status invalid: {w['test']}")
        # human 允许 PARTIAL（部分验收）
        if w["human"] not in STATUS_VALUES["HUMAN"] | {"PARTIAL"}:
            problems.append(f"W{w['week']:02d} human status invalid: {w['human']}")
        head = w["git"].split()[0] if w["git"] else ""
        if head not in STATUS_VALUES["GIT"]:
            problems.append(f"W{w['week']:02d} git status invalid: {w['git']}")
        if not w["title"]:
            problems.append(f"W{w['week']:02d} title empty")
    return problems


def build() -> dict:
    src_path = os.path.join(REPO_ROOT, SOURCE_MD)
    text = io.open(src_path, encoding="utf-8").read()
    weeks = parse_status_md(text)
    problems = validate(weeks)
    if problems:
        raise SystemExit("STATUS.md 矩阵不合法:\n  - " + "\n  - ".join(problems))
    return {
        "course_version": "V2.1",
        "source": SOURCE_MD.replace(os.sep, "/"),
        "provenance": "由 STATUS.md 的人工维护矩阵解析生成；不是运行时测量值",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git_head": _git_head(),
        "total": len(weeks),
        "weeks": weeks,
        "caveat": "测试为历史记录；人工验收多数未完成。课程结论 PARTIALLY_ACCEPTED。",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true",
                    help="仅校验 artifact 是否与 STATUS.md 一致（CI 用）")
    args = ap.parse_args()

    payload = build()
    out_path = os.path.join(REPO_ROOT, OUTPUT_JSON)

    if args.check:
        if not os.path.isfile(out_path):
            print("STALE: artifact missing")
            return 1
        old = json.load(io.open(out_path, encoding="utf-8"))
        same = (old.get("weeks") == payload["weeks"]
                and old.get("source") == payload["source"])
        print("OK: artifact matches STATUS.md" if same else "STALE: regenerate required")
        return 0 if same else 1

    io.open(out_path, "w", encoding="utf-8", newline="\n").write(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    print(f"wrote {OUTPUT_JSON}: {payload['total']} weeks, git {payload['git_head']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())