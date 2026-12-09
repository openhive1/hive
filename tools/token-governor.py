#!/usr/bin/env python3
"""hive token-governor — decide whether tonight's work session may run.

Emits a machine-readable verdict and exits with a coded status:

    {"work": "full" | "triage-only" | "halt" | "misconfigured", ...}

Exit codes:  0 = full budget,  3 = triage-only,  4 = halt,  2 = no data.

Policy (GLM coding-plan 5h window, CHARTER §4.1):
    used_pct <= 25  -> full         (window is mostly spare)
    used_pct <= 60  -> triage-only  (review/label/plan only, no generation)
    used_pct >  60  -> halt         (operator keeps the remainder)

Sources, in priority order:
    1. --file PATH      JSON: {"used_pct": float, "reset": iso8601|null}
    2. $GLM_USAGE_JSON  same JSON inline (tests / manual runs)
    3. desktop plugin   GET http://127.0.0.1:<port>/api/plugins/glm-usage/usage
                        port auto-detected from the Hermes desktop log (best
                        effort; M1 replaces this with a direct meter client)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone

FULL_BELOW = 25.0
TRIAGE_BELOW = 60.0
ROUTE = "/api/plugins/glm-usage/usage"
LOG_CANDIDATES = [
    os.path.expandvars(r"%LOCALAPPDATA%/hermes/logs/desktop.log"),
    os.path.expanduser("~/.hermes/logs/desktop.log"),
]
EXIT = {"full": 0, "triage-only": 3, "halt": 4, "misconfigured": 2}


def detect_base_urls() -> list[str]:
    """Most-recently-logged 127.0.0.1:<port> first (best effort)."""
    pat = re.compile(r"127\.0\.0\.1:(\d+)")
    ports: list[int] = []
    for path in LOG_CANDIDATES:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    m = pat.search(line)
                    if m:
                        ports.append(int(m.group(1)))
        except OSError:
            continue
    seen, ordered = set(), []
    for port in reversed(ports):
        if port not in seen:
            seen.add(port)
            ordered.append(f"http://127.0.0.1:{port}")
    return ordered


def fetch(base: str) -> dict | None:
    try:
        with urllib.request.urlopen(base + ROUTE, timeout=3) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def normalize(raw) -> dict | None:
    """Accept the plugin payload or a hand-written file -> {used_pct, reset}."""
    if not isinstance(raw, dict):
        return None
    used = raw.get("used_pct")
    if used is None:
        chip = raw.get("chip") or raw.get("window") or {}
        if isinstance(chip, dict):
            used = chip.get("used_pct", chip.get("percent"))
    reset = raw.get("reset") or raw.get("window_reset") or raw.get("reset_at")
    try:
        used = float(used)
    except (TypeError, ValueError):
        return None
    return {"used_pct": max(0.0, min(100.0, used)), "reset": reset}


def decide(used_pct: float, reset, reason: str) -> dict:
    if used_pct <= FULL_BELOW:
        work = "full"
    elif used_pct <= TRIAGE_BELOW:
        work = "triage-only"
    else:
        work = "halt"
    return {
        "work": work,
        "used_pct": used_pct,
        "window_reset": reset,
        "reason": reason,
        "decided_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "policy": {"full_below": FULL_BELOW, "triage_below": TRIAGE_BELOW},
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--file", help="JSON file with used_pct/reset")
    ap.add_argument("--json", action="store_true", help="verdict JSON only")
    a = ap.parse_args(argv)

    raw = None
    if a.file:
        try:
            with open(a.file, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, json.JSONDecodeError):
            raw = None
    elif os.environ.get("GLM_USAGE_JSON"):
        try:
            raw = json.loads(os.environ["GLM_USAGE_JSON"])
        except json.JSONDecodeError:
            raw = None
    else:
        for base in detect_base_urls():
            raw = fetch(base)
            if raw is not None:
                break

    norm = normalize(raw) if raw is not None else None
    if norm is None:
        verdict = {
            "work": "misconfigured",
            "used_pct": None,
            "window_reset": None,
            "reason": "no usage source found; governor refusing to guess (CHARTER §4)",
        }
    else:
        verdict = decide(
            norm["used_pct"],
            norm["reset"],
            f"meter read OK ({'file/env' if a.file or os.environ.get('GLM_USAGE_JSON') else 'desktop plugin'})",
        )

    print(json.dumps(verdict, indent=2 if not a.json else None))
    return EXIT[verdict["work"]]


if __name__ == "__main__":
    sys.exit(main())
