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
    3. GLM monitor API  GET <host>/api/monitor/usage/quota/limit — the same
                        read-only call the glm-usage desktop plugin's backend
                        makes for its chip (TOKENS_LIMIT.percentage = % of the
                        5h pool used). The operator's coding-plan key is read
                        at runtime from the process environment or the Hermes
                        .env and is never printed, logged, or written anywhere.

An explicit source (1 or 2) that is set but unusable is a loud `misconfigured`;
the governor does not silently fall back to the live meter. Having no readable
source at all is also `misconfigured` — it never guesses (CHARTER §4).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import socket
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

FULL_BELOW = 25.0
TRIAGE_BELOW = 60.0
EXIT = {"full": 0, "triage-only": 3, "halt": 4, "misconfigured": 2}

# Meter source: the GLM coding-plan monitor API that backs the provider's web
# console (and the glm-usage desktop plugin). Undocumented but stable; the key
# is sent raw, without a Bearer prefix, exactly as that plugin sends it.
MONITOR_HOSTS = {"cn": "https://open.bigmodel.cn", "global": "https://api.z.ai"}
QUOTA_PATH = "/api/monitor/usage/quota/limit"
KEY_NAMES = ("GLM_API_KEY", "ZAI_API_KEY", "ZHIPUAI_API_KEY")  # first found wins
GLOBAL_KEYS = ("ZAI_API_KEY",)  # served by api.z.ai; the others are Zhipu CN
HTTP_TIMEOUT = 15.0


def env_file_candidates() -> list[Path | None]:
    """Hermes .env locations in lookup order (None = not applicable here)."""
    home = os.environ.get("HERMES_HOME")
    local = os.environ.get("LOCALAPPDATA")
    return [
        Path(home) / ".env" if home else None,
        Path.home() / ".hermes" / ".env",
        Path(local) / "hermes" / ".env" if local else None,
    ]


def read_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines (surrounding quotes stripped); unreadable -> {}."""
    values: dict[str, str] = {}
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        values[name.strip()] = value.strip().strip('"').strip("'")
    return values


def resolve_credentials(env: dict | None = None, env_files=None) -> dict:
    """Find the coding-plan key: process environment first, then Hermes .env files.

    Returns {"key": str|None, "host": str, "source": <env var name>|None}. The
    host is picked from the key's *name*, never from file or network input, so
    the key can only ever travel to its own provider.
    """
    values = dict(os.environ if env is None else env)
    for path in env_file_candidates() if env_files is None else env_files:
        if path is not None:
            for name, value in read_env_file(path).items():
                values.setdefault(name, value)  # an explicit environment wins
    for name in KEY_NAMES:
        key = values.get(name)
        if key:
            host = MONITOR_HOSTS["global"] if name in GLOBAL_KEYS else MONITOR_HOSTS["cn"]
            return {"key": key, "host": host, "source": name}
    return {"key": None, "host": MONITOR_HOSTS["cn"], "source": None}


def redact(text: str, secret: str | None) -> str:
    """Defense in depth: a key must never appear in a verdict or an error."""
    return text.replace(secret, "***") if secret else text


def ms_to_iso(ms) -> str | None:
    """Epoch milliseconds -> ISO-8601 UTC; missing / epoch-0 / junk -> None."""
    try:
        ms = float(ms)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(ms) or ms <= 0:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


def parse_quota(payload) -> tuple[dict | None, str | None]:
    """Extract the 5h pool from a quota/limit response -> (reading, None) | (None, why).

    Shape: {"code":200,"data":{"level":...,"limits":[{"type":"TOKENS_LIMIT",
            "percentage":8,"nextResetTime":1789128417867}, ...]}}
    """
    if not isinstance(payload, dict):
        return None, "monitor API payload is not a JSON object"
    if payload.get("code") != 200:
        return None, f"monitor API error (code={payload.get('code')!r}, msg={str(payload.get('msg'))[:200]!r})"
    data = payload.get("data")
    limits = data.get("limits") if isinstance(data, dict) else None
    if not isinstance(limits, list):
        return None, "monitor API payload has no limits list"
    for lim in limits:
        if isinstance(lim, dict) and lim.get("type") == "TOKENS_LIMIT":
            try:
                used = float(lim.get("percentage"))
            except (TypeError, ValueError):
                return None, "monitor API TOKENS_LIMIT carries no numeric percentage"
            return {"used_pct": used, "reset": ms_to_iso(lim.get("nextResetTime"))}, None
    return None, "monitor API payload has no TOKENS_LIMIT entry"


def read_monitor(creds: dict, urlopen=None, timeout: float = HTTP_TIMEOUT) -> tuple[dict | None, str | None]:
    """GET the 5h pool from the monitor API -> (reading, None) or (None, error).

    Never raises, and the error text never contains the key. `urlopen` is
    injectable so the unit tests run without network.
    """
    key = creds.get("key")
    if not key:
        return None, "no coding-plan key available"
    request = urllib.request.Request(
        creds["host"] + QUOTA_PATH,
        headers={
            "Authorization": key,
            "Accept-Language": "en-US,en",
            "User-Agent": "hive-token-governor/0.2",
        },
    )
    try:
        with (urlopen or urllib.request.urlopen)(request, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()  # release the error response's connection
        return None, f"monitor API answered HTTP {code}"
    except urllib.error.URLError as exc:
        return None, redact(f"monitor API unreachable ({exc.reason})", key)
    except socket.timeout:
        return None, f"monitor API timed out after {timeout:g}s"
    except json.JSONDecodeError:
        return None, "monitor API returned a non-JSON body"
    except OSError as exc:
        return None, redact(f"monitor API I/O error ({exc})", key)
    except Exception as exc:  # the gate must fail closed, never crash the session
        return None, redact(f"monitor API read failed ({exc})", key)
    reading, error = parse_quota(payload)
    if error:
        return None, redact(error, key)
    norm = normalize(reading)  # clamps, and rejects a non-finite percentage
    if norm is None:
        return reading, None  # DELIBERATE MUTATION for the red proof; reverted in the next commit
    return norm, None


def normalize(raw) -> dict | None:
    """Accept a meter reading -> {used_pct, reset}; anything unusable -> None.

    Understands the governor shape ({"used_pct", "reset"}), the chip shape
    ({"chip"|"window": {"used_pct"|"percent"}}), and the glm-usage desktop
    plugin payload ({"tokens_5h_pct", "tokens_5h_reset_ms"}).
    """
    if not isinstance(raw, dict):
        return None
    used = raw.get("used_pct")
    if used is None:
        chip = raw.get("chip") or raw.get("window") or {}
        if isinstance(chip, dict):
            used = chip.get("used_pct", chip.get("percent"))
    if used is None:
        used = raw.get("tokens_5h_pct")
    reset = raw.get("reset") or raw.get("window_reset") or raw.get("reset_at")
    if not reset and raw.get("tokens_5h_reset_ms") is not None:
        reset = ms_to_iso(raw.get("tokens_5h_reset_ms"))
    if isinstance(used, bool):  # JSON true/false is not a percentage
        return None
    try:
        used = float(used)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(used):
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


def read_source(a) -> tuple[dict | None, str]:
    """Read the first configured source -> (reading, reason) | (None, why)."""
    explicit = "file" if a.file else "env" if os.environ.get("GLM_USAGE_JSON") else None
    raw = None
    if explicit == "file":
        try:
            with open(a.file, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            return None, f"usage file {a.file!r} is unreadable or not JSON ({exc.__class__.__name__})"
    elif explicit == "env":
        try:
            raw = json.loads(os.environ["GLM_USAGE_JSON"])
        except json.JSONDecodeError:
            return None, "GLM_USAGE_JSON is not valid JSON"
    else:
        creds = resolve_credentials()
        if not creds["key"]:
            return None, (
                "no usage source found: pass --file, set GLM_USAGE_JSON, or provide a "
                f"coding-plan key ({' / '.join(KEY_NAMES)}) in the environment or the Hermes .env"
            )
        reading, error = read_monitor(creds)
        if error:
            return None, f"meter read failed: {error}"
        return reading, f"meter read OK (GLM monitor API, key from {creds['source']})"

    reading = normalize(raw)
    if reading is None:
        return None, f"{explicit} source carries no usable used_pct"
    return reading, f"meter read OK ({explicit})"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--file", help="JSON file with used_pct/reset")
    ap.add_argument("--json", action="store_true", help="verdict JSON only")
    a = ap.parse_args(argv)

    reading, reason = read_source(a)
    if reading is None:
        verdict = {
            "work": "misconfigured",
            "used_pct": None,
            "window_reset": None,
            "reason": f"{reason}; governor refusing to guess (CHARTER 4.1)",
        }
    else:
        verdict = decide(reading["used_pct"], reading["reset"], reason)

    print(json.dumps(verdict, indent=2 if not a.json else None))
    return EXIT[verdict["work"]]


if __name__ == "__main__":
    sys.exit(main())
