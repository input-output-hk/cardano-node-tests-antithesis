#!/usr/bin/env python3
"""Publish a completed POC analysis as a managed section of a GitHub issue."""

import argparse
import importlib.util
import json
import os
import pathlib
import re
import subprocess

SPEC = importlib.util.spec_from_file_location(
    "collector", pathlib.Path(__file__).with_name("collect-antithesis-evidence.py")
)
collector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collector)
END = "<!-- /antithesis-copilot-analysis -->"


def api(repository, method, endpoint, payload=None):
    command = ["gh", "api", "--method", method, f"repos/{repository}/{endpoint}"]
    if payload is not None:
        command += ["--input", "-"]
    result = subprocess.run(
        command,
        input=json.dumps(payload) if payload is not None else None,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(result.stdout)


def managed_report(evidence, analysis, repository, analysis_run, analysis_attempt):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Invalid repository")
    github = evidence["github"]
    run_id, attempt = str(github["run_id"]), str(github["run_attempt"])
    for identifier in (run_id, attempt, analysis_run, analysis_attempt):
        if not re.fullmatch(r"[1-9][0-9]*", identifier):
            raise ValueError("Invalid run or attempt")
    if github["repository"] != repository:
        raise ValueError("Evidence belongs to a different repository")
    if not analysis.strip():
        raise ValueError("Empty analysis")
    test = evidence.get("test", {})
    mode = test.get("mode")
    if mode not in ("conway", "leios", "leios-latest", "latest"):
        mode = "unknown"
    sha = test.get("tested_commit", "")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        sha = "unknown"
    marker = f"<!-- antithesis-copilot:{repository}:{run_id}:{attempt} -->"
    base = f"https://github.com/{repository}/actions/runs/"
    link = collector.report_link(evidence.get("report", {}))
    acceptance = test.get("acceptance")
    wait = {
        "accepted": "Moog accepted the request.",
        "timed_out": "GitHub stopped waiting while the request was still pending.",
        "rejected": "Moog rejected the request.",
    }.get(str(acceptance), "")
    source_details = "".join(f"- {item}\n" for item in (link, wait) if item)
    # AI Markdown is display data only. Avoid notifications/agent mentions and
    # prevent model text from impersonating the managed-section delimiters.
    analysis = collector.clean(analysis).replace("@", "＠").replace("<!--", "&lt;!--")
    body = (
        f"{marker}\n"
        "**AI-assisted analysis — unverified; human review required.**\n\n"
        f"- [Antithesis source run]({base}{run_id}/attempts/{attempt})\n"
        f"- [Copilot analysis and evidence artifact]"
        f"({base}{analysis_run}/attempts/{analysis_attempt})\n"
        f"{source_details}"
        f"- Mode: `{mode}` · Tested commit: `{sha}`\n\n"
        f"{analysis}\n\n{END}"
    )
    return f"Antithesis analysis: {mode} run {run_id} (attempt {attempt})", marker, body


def publish(repository, title, marker, body):
    matches = []
    page = 1
    while True:
        issues = api(repository, "GET", f"issues?state=all&per_page=100&page={page}")
        matches.extend(
            issue
            for issue in issues
            if "pull_request" not in issue and marker in (issue.get("body") or "")
        )
        if len(issues) < 100:
            break
        page += 1
    if len(matches) > 1:
        raise ValueError("Multiple tickets match this source run; refusing to guess")
    if matches:
        issue = matches[0]
        current = issue["body"]
        if current.count(marker) != 1 or current.count(END) != 1:
            raise ValueError("Managed section is ambiguous; preserving the existing issue")
        start = current.index(marker)
        end = current.find(END, start)
        if end < 0:
            raise ValueError("Managed section is incomplete; preserving the existing issue")
        # Preserve human notes outside our managed section and the issue state.
        updated = current[:start] + body + current[end + len(END) :]
        result = api(repository, "PATCH", f"issues/{issue['number']}", {"body": updated})
    else:
        result = api(repository, "POST", "issues", {"title": title, "body": body})
    return result["html_url"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=pathlib.Path, required=True)
    parser.add_argument("--analysis", type=pathlib.Path, required=True)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--analysis-run", required=True)
    parser.add_argument("--analysis-attempt", required=True)
    args = parser.parse_args()
    try:
        evidence = collector.clean(collector.load(args.evidence))
        analysis = collector.read(args.analysis, limit=128_000).decode()
        title, marker, body = managed_report(
            evidence, analysis, args.repository, args.analysis_run, args.analysis_attempt
        )
        url = publish(args.repository, title, marker, body)
        print(url)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with pathlib.Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as stream:
                stream.write(f"Read the [Copilot analysis ticket]({url}).\n")
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        print("Could not publish the analysis ticket. The report remains in the workflow artifact.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
