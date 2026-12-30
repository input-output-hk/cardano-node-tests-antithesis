#!/usr/bin/env python3
"""Check one existing dashboard run using the local Moog login. No test is launched."""

import argparse
import collections
import http.client
import json
import pathlib
import re
import sys
import urllib.parse


def fetch(path):
    # Use the same fixed HTTPS origin as Moog. Never forward credentials on redirects.
    cache = pathlib.Path.home() / ".config/moog/github-oauth.json"
    token = json.loads(cache.read_text())["access_token"]
    connection = http.client.HTTPSConnection("antithesis-proxy.plutimus.com", timeout=30)
    try:
        connection.request(
            "GET", "/api/v0/runs/" + path, headers={"Authorization": "Bearer " + token}
        )
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Moog proxy returned HTTP {response.status}")
        return json.loads(response.read(16 * 1024 * 1024))
    finally:
        connection.close()


def properties(run_id):
    # The installed Moog CLI returns just the first 50 properties.
    cursor, total = None, None
    seen = set()
    records = {}
    for _ in range(100):
        query = "?" + urllib.parse.urlencode({"after": cursor}) if cursor else ""
        page = fetch(run_id + "/properties" + query)
        if total is None:
            total = page["total_count"]
        rows = page["data"]
        if not rows or page["total_count"] != total or len(rows) != page["response_count"]:
            raise ValueError("Empty or inconsistent property page")
        for row in rows:
            key = row["id"]
            if not key or key in records:
                raise ValueError("Missing or repeated property ID")
            records[key] = (row["name"], row["status"])
        cursor = page["next_cursor"]
        if cursor is None:
            if len(records) != total:
                raise ValueError("Incomplete property inventory")
            return records.values()
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ValueError("Invalid property cursor")
        seen.add(cursor)
    raise ValueError("Property page limit reached")


def check(run_id):
    if not re.fullmatch(r"[0-9a-f]{32}-[0-9]+-[0-9]+", run_id):
        raise ValueError("Use the Antithesis run_id from the dashboard URL")
    run = fetch(run_id)
    if run["run_id"] != run_id:
        raise ValueError("Run ID mismatch")
    status = run["status"]
    print(f"Run {run_id}  |  {status}")
    if status not in {"completed", "incomplete", "cancelled"}:
        print("No final verdict available.")
        return 2
    rows = properties(run_id)
    counts = collections.Counter(state for _, state in rows)
    print(
        f"{counts['Passing']} passed, {counts['Failing']} failed, "
        f"{len(rows) - counts['Passing'] - counts['Failing']} unresolved"
    )
    for name, state in rows:
        if state != "Passing":
            print(f"  {ascii(state)}  {ascii(name)}")
    if counts["Failing"]:
        return 1
    if status != "completed" or counts["Passing"] != len(rows):
        print("No failed properties observed. Overall result inconclusive.")
        return 2
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Exit 0 for completed and all "
        "passing, 1 for failed properties, 2 for inconclusive or unavailable evidence.",
    )
    parser.add_argument("run_id", help="Antithesis dashboard run_id")
    try:
        sys.exit(check(parser.parse_args().run_id))
    except FileNotFoundError:
        print("Sign in locally with moog antithesis run --run-id RUN_ID first.", file=sys.stderr)
    except RuntimeError as error:
        print(error, file=sys.stderr)
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as error:
        print(f"Cannot verify the complete inventory ({type(error).__name__}).", file=sys.stderr)
    sys.exit(2)
