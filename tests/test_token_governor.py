"""Unit tests for tools/token-governor.py.

Stdlib only. Every test runs with no network and no real credential: the
module-level urlopen is replaced by a tripwire, and the Hermes .env lookup is
pointed at an empty temp dir.

Run:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("token_governor", ROOT / "tools" / "token-governor.py")
gov = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gov)

FAKE_KEY = "unit-test-key-0123456789"
CN_QUOTA_URL = "https://open.bigmodel.cn/api/monitor/usage/quota/limit"
GLOBAL_QUOTA_URL = "https://api.z.ai/api/monitor/usage/quota/limit"
RESET_MS = 1789128417867
RESET_ISO = "2026-09-11T12:06:57+00:00"
CN_CREDS = {"key": FAKE_KEY, "host": "https://open.bigmodel.cn", "source": "GLM_API_KEY"}


def quota_body(pct=8, reset_ms=RESET_MS):
    """Abridged shape of GET /api/monitor/usage/quota/limit."""
    return {
        "code": 200,
        "data": {
            "level": "lite",
            "limits": [
                {"type": "TIME_LIMIT", "unit": 5, "number": 1, "percentage": 0, "nextResetTime": 1791182712998},
                {"type": "TOKENS_LIMIT", "unit": 3, "number": 5, "percentage": pct, "nextResetTime": reset_ms},
            ],
        },
    }


class FakeResponse:
    def __init__(self, body, read_error=None):
        self._body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self._read_error = read_error

    def read(self):
        if self._read_error is not None:
            raise self._read_error
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def recording_opener(result=None, error=None, read_error=None):
    """A stand-in for urllib.request.urlopen that records the Request it saw."""
    seen = {}

    def urlopen(request, timeout=None):
        seen["url"] = request.full_url
        seen["headers"] = {k.lower(): v for k, v in request.header_items()}
        seen["timeout"] = timeout
        if error is not None:
            raise error
        return FakeResponse(result, read_error=read_error)

    urlopen.seen = seen
    return urlopen


def no_key_env(**extra):
    """Patch the environment so it holds no coding-plan key (OS basics kept)."""
    hidden = set(gov.KEY_NAMES) | {"GLM_USAGE_JSON", "HERMES_HOME"}
    keep = {k: v for k, v in os.environ.items() if k.upper() not in hidden}
    keep.update(extra)
    return mock.patch.dict(os.environ, keep, clear=True)


def run_main(args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = gov.main(args)
    return code, json.loads(out.getvalue()), out.getvalue()


class GovernorCase(unittest.TestCase):
    """Tripwires for every test: no real network, no real .env."""

    def setUp(self):
        patcher = mock.patch("urllib.request.urlopen")
        self.tripwire = patcher.start()
        self.tripwire.side_effect = AssertionError("unit test touched the real network")
        self.addCleanup(patcher.stop)
        self.may_use_urlopen = False
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        patcher = mock.patch.object(gov, "env_file_candidates", return_value=[self.tmp / ".env"])
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        if not self.may_use_urlopen:
            self.tripwire.assert_not_called()


class PolicyTests(GovernorCase):
    def test_caps_are_the_charter_ones(self):
        self.assertEqual((gov.FULL_BELOW, gov.TRIAGE_BELOW), (25.0, 60.0))

    def test_thresholds(self):
        for used, work in [(0, "full"), (25, "full"), (25.1, "triage-only"),
                           (60, "triage-only"), (60.1, "halt"), (100, "halt")]:
            with self.subTest(used=used):
                self.assertEqual(gov.decide(used, None, "r")["work"], work)

    def test_exit_codes(self):
        self.assertEqual(gov.EXIT, {"full": 0, "triage-only": 3, "halt": 4, "misconfigured": 2})

    def test_verdict_shape_is_stable(self):
        verdict = gov.decide(8.0, RESET_ISO, "meter read OK (file)")
        self.assertEqual(
            set(verdict), {"work", "used_pct", "window_reset", "reason", "decided_at", "policy"}
        )
        self.assertEqual(verdict["policy"], {"full_below": 25.0, "triage_below": 60.0})


class NormalizeTests(GovernorCase):
    def test_governor_shape(self):
        self.assertEqual(
            gov.normalize({"used_pct": 8, "reset": RESET_ISO}), {"used_pct": 8.0, "reset": RESET_ISO}
        )

    def test_chip_shape(self):
        self.assertEqual(gov.normalize({"chip": {"percent": "12"}})["used_pct"], 12.0)
        self.assertEqual(gov.normalize({"window": {"used_pct": 3}})["used_pct"], 3.0)

    def test_desktop_plugin_payload_shape(self):
        norm = gov.normalize({"ok": True, "tokens_5h_pct": 8, "tokens_5h_reset_ms": RESET_MS})
        self.assertEqual(norm, {"used_pct": 8.0, "reset": RESET_ISO})

    def test_epoch_zero_reset_means_unknown(self):
        norm = gov.normalize({"tokens_5h_pct": 0, "tokens_5h_reset_ms": 0})
        self.assertEqual(norm, {"used_pct": 0.0, "reset": None})

    def test_clamps_out_of_range(self):
        self.assertEqual(gov.normalize({"used_pct": 150})["used_pct"], 100.0)
        self.assertEqual(gov.normalize({"used_pct": -5})["used_pct"], 0.0)

    def test_unusable_readings_are_rejected(self):
        for raw in (None, [], "8", {}, {"ok": False, "error": "no_api_key"},
                    {"used_pct": None}, {"used_pct": "soon"}, {"used_pct": True},
                    {"used_pct": float("nan")}, {"used_pct": float("inf")},
                    {"tokens_5h_pct": None}):
            with self.subTest(raw=raw):
                self.assertIsNone(gov.normalize(raw))


class QuotaParseTests(GovernorCase):
    def test_documented_response_shape(self):
        reading, error = gov.parse_quota(quota_body(pct=8))
        self.assertIsNone(error)
        self.assertEqual(reading, {"used_pct": 8.0, "reset": RESET_ISO})

    def test_null_percentage_is_not_a_guess(self):
        reading, error = gov.parse_quota(quota_body(pct=None, reset_ms=0))
        self.assertIsNone(reading)
        self.assertIn("no numeric percentage", error)

    def test_missing_tokens_limit(self):
        payload = quota_body()
        payload["data"]["limits"] = payload["data"]["limits"][:1]  # only TIME_LIMIT left
        reading, error = gov.parse_quota(payload)
        self.assertIsNone(reading)
        self.assertIn("no TOKENS_LIMIT", error)

    def test_provider_error_is_surfaced(self):
        reading, error = gov.parse_quota({"code": 401, "msg": "invalid key"})
        self.assertIsNone(reading)
        self.assertIn("401", error)
        self.assertIn("invalid key", error)

    def test_non_object_payload(self):
        self.assertIsNone(gov.parse_quota([1, 2])[0])


class MonitorReadTests(GovernorCase):
    def test_sends_raw_key_to_provider_host_only(self):
        opener = recording_opener(result=quota_body(pct=8))
        reading, error = gov.read_monitor(CN_CREDS, urlopen=opener)
        self.assertIsNone(error)
        self.assertEqual(reading, {"used_pct": 8.0, "reset": RESET_ISO})
        self.assertEqual(opener.seen["url"], CN_QUOTA_URL)
        self.assertEqual(opener.seen["headers"]["authorization"], FAKE_KEY)  # raw key, no Bearer
        self.assertEqual(opener.seen["timeout"], gov.HTTP_TIMEOUT)

    def test_global_key_goes_to_global_host(self):
        opener = recording_opener(result=quota_body(pct=70))
        creds = {"key": FAKE_KEY, "host": "https://api.z.ai", "source": "ZAI_API_KEY"}
        reading, _ = gov.read_monitor(creds, urlopen=opener)
        self.assertEqual(opener.seen["url"], GLOBAL_QUOTA_URL)
        self.assertEqual(reading["used_pct"], 70.0)

    def test_no_key_short_circuits_before_any_request(self):
        opener = recording_opener()
        reading, error = gov.read_monitor({"key": None, "host": "x", "source": None}, urlopen=opener)
        self.assertIsNone(reading)
        self.assertIn("no coding-plan key", error)
        self.assertEqual(opener.seen, {})

    def test_http_error(self):
        error = HTTPError(CN_QUOTA_URL, 401, "Unauthorized", None, None)
        reading, reason = gov.read_monitor(CN_CREDS, urlopen=recording_opener(error=error))
        self.assertIsNone(reading)
        self.assertIn("HTTP 401", reason)

    def test_key_never_leaks_into_errors(self):
        leaks = [
            URLError(f"refused for {FAKE_KEY}"),
            OSError(f"reset by peer {FAKE_KEY}"),
            RuntimeError(FAKE_KEY),
            HTTPError(CN_QUOTA_URL, 403, f"bad key {FAKE_KEY}", None, None),
        ]
        for exc in leaks:
            with self.subTest(exc=type(exc).__name__):
                reading, reason = gov.read_monitor(CN_CREDS, urlopen=recording_opener(error=exc))
                self.assertIsNone(reading)
                self.assertNotIn(FAKE_KEY, reason)

    def test_timeout_while_connecting(self):
        _, reason = gov.read_monitor(CN_CREDS, urlopen=recording_opener(error=socket.timeout()))
        self.assertIn("timed out", reason)

    def test_timeout_while_reading_body(self):
        _, reason = gov.read_monitor(CN_CREDS, urlopen=recording_opener(read_error=socket.timeout()))
        self.assertIn("timed out", reason)

    def test_non_json_body(self):
        _, reason = gov.read_monitor(CN_CREDS, urlopen=recording_opener(result=b"<html>gateway</html>"))
        self.assertIn("non-JSON", reason)

    def test_bad_payload_is_misconfigured_not_a_guess(self):
        _, reason = gov.read_monitor(CN_CREDS, urlopen=recording_opener(result=quota_body(pct=None)))
        self.assertIn("no numeric percentage", reason)

    def test_non_finite_percentage_is_refused(self):
        # json.loads accepts NaN / Infinity (non-standard JSON) and float()
        # reads the string "-inf": none of them is a percentage.
        for pct in (float("nan"), float("inf"), float("-inf"), "-inf"):
            with self.subTest(pct=pct):
                reading, reason = gov.read_monitor(CN_CREDS, urlopen=recording_opener(result=quota_body(pct=pct)))
                self.assertIsNone(reading)
                self.assertIn("non-finite percentage", reason)


class CredentialTests(GovernorCase):
    def test_environment_key_picks_host_by_name(self):
        with no_key_env(GLM_API_KEY=FAKE_KEY):
            self.assertEqual(gov.resolve_credentials(), CN_CREDS)
        with no_key_env(ZAI_API_KEY=FAKE_KEY):
            self.assertEqual(gov.resolve_credentials()["host"], "https://api.z.ai")

    def test_key_name_precedence(self):
        with no_key_env(ZAI_API_KEY="global-key", GLM_API_KEY="cn-key"):
            creds = gov.resolve_credentials()
        self.assertEqual((creds["source"], creds["key"]), ("GLM_API_KEY", "cn-key"))

    def test_key_from_hermes_env_file(self):
        (self.tmp / ".env").write_text(f'# comment\nOTHER=1\nGLM_API_KEY="{FAKE_KEY}"\n', encoding="utf-8")
        with no_key_env():
            creds = gov.resolve_credentials()
        self.assertEqual(creds, CN_CREDS)

    def test_explicit_environment_beats_env_file(self):
        (self.tmp / ".env").write_text("GLM_API_KEY=from-file\n", encoding="utf-8")
        with no_key_env(GLM_API_KEY="from-env"):
            self.assertEqual(gov.resolve_credentials()["key"], "from-env")

    def test_no_key_anywhere(self):
        with no_key_env():
            self.assertEqual(
                gov.resolve_credentials(), {"key": None, "host": "https://open.bigmodel.cn", "source": None}
            )

    def test_empty_value_is_not_a_key(self):
        (self.tmp / ".env").write_text("GLM_API_KEY=\n", encoding="utf-8")
        with no_key_env():
            self.assertIsNone(gov.resolve_credentials()["key"])


class MainTests(GovernorCase):
    def test_file_source(self):
        path = self.tmp / "usage.json"
        path.write_text('{"used_pct": 8, "reset": "%s"}' % RESET_ISO, encoding="utf-8")
        with no_key_env():
            code, verdict, _ = run_main(["--file", str(path)])
        self.assertEqual(code, 0)
        self.assertEqual(verdict["work"], "full")
        self.assertEqual(verdict["used_pct"], 8.0)
        self.assertEqual(verdict["window_reset"], RESET_ISO)
        self.assertIn("file", verdict["reason"])

    def test_env_json_source_maps_to_every_band(self):
        for used, code, work in [(10, 0, "full"), (40, 3, "triage-only"), (90, 4, "halt")]:
            with self.subTest(used=used), no_key_env(GLM_USAGE_JSON=json.dumps({"used_pct": used})):
                got, verdict, _ = run_main(["--json"])
            self.assertEqual((got, verdict["work"]), (code, work))

    def test_explicit_file_source_beats_live_meter(self):
        path = self.tmp / "usage.json"
        path.write_text('{"used_pct": 5}', encoding="utf-8")
        with no_key_env(GLM_API_KEY=FAKE_KEY):  # a live meter *is* available ...
            code, verdict, _ = run_main(["--file", str(path)])  # ... but must not be consulted
        self.assertEqual(code, 0)
        self.assertIn("file", verdict["reason"])

    def test_broken_explicit_source_is_loud_not_a_fallback(self):
        broken = self.tmp / "broken.json"
        for content in ("not json", '{"reset": "soon"}'):
            broken.write_text(content, encoding="utf-8")
            with self.subTest(content=content), no_key_env(GLM_API_KEY=FAKE_KEY):
                code, verdict, _ = run_main(["--file", str(broken)])
            self.assertEqual(code, 2)
            self.assertEqual(verdict["work"], "misconfigured")
            self.assertIn("refusing to guess", verdict["reason"])

        with no_key_env(GLM_USAGE_JSON="{not json"):
            code, verdict, _ = run_main([])
        self.assertEqual(code, 2)
        self.assertIn("GLM_USAGE_JSON", verdict["reason"])

        with no_key_env():
            code, verdict, _ = run_main(["--file", str(self.tmp / "missing.json")])
        self.assertEqual(code, 2)
        self.assertIn("unreadable", verdict["reason"])

    def test_no_key_no_network_is_misconfigured(self):
        with no_key_env():
            code, verdict, _ = run_main([])
        self.assertEqual(code, 2)
        self.assertEqual(set(verdict), {"work", "used_pct", "window_reset", "reason"})
        self.assertEqual((verdict["work"], verdict["used_pct"], verdict["window_reset"]),
                         ("misconfigured", None, None))
        self.assertIn("GLM_API_KEY", verdict["reason"])

    def test_live_meter_happy_path(self):
        self.may_use_urlopen = True
        self.tripwire.side_effect = None
        self.tripwire.return_value = FakeResponse(quota_body(pct=8))
        with no_key_env(GLM_API_KEY=FAKE_KEY):
            code, verdict, raw = run_main([])
        self.assertEqual(code, 0)
        self.assertEqual(verdict["work"], "full")
        self.assertEqual(verdict["used_pct"], 8.0)
        self.assertEqual(verdict["window_reset"], RESET_ISO)
        self.assertIn("GLM monitor API", verdict["reason"])
        self.assertNotIn(FAKE_KEY, raw)  # the key never reaches the verdict
        request = self.tripwire.call_args.args[0]
        self.assertEqual(request.full_url, CN_QUOTA_URL)

    def test_live_meter_outage_is_misconfigured(self):
        self.may_use_urlopen = True
        self.tripwire.side_effect = URLError("connection refused")
        with no_key_env(GLM_API_KEY=FAKE_KEY):
            code, verdict, _ = run_main(["--json"])
        self.assertEqual(code, 2)
        self.assertEqual(verdict["work"], "misconfigured")
        self.assertIn("meter read failed", verdict["reason"])

    def test_non_finite_live_percentage_is_misconfigured_never_full(self):
        # -inf <= FULL_BELOW would read as `full`: an unusable meter reading
        # must never become a budget (CHARTER §4.1).
        self.may_use_urlopen = True
        self.tripwire.side_effect = None
        for pct in (float("nan"), float("inf"), float("-inf"), "-inf"):
            with self.subTest(pct=pct):
                self.tripwire.return_value = FakeResponse(quota_body(pct=pct))
                with no_key_env(GLM_API_KEY=FAKE_KEY):
                    code, verdict, _ = run_main(["--json"])
                self.assertEqual((code, verdict["work"], verdict["used_pct"], verdict["window_reset"]),
                                 (2, "misconfigured", None, None))
                self.assertIn("non-finite percentage", verdict["reason"])

    def test_json_flag_emits_one_line(self):
        with no_key_env(GLM_USAGE_JSON='{"used_pct": 40}'):
            _, _, raw = run_main(["--json"])
        self.assertEqual(raw.count("\n"), 1)
        self.assertEqual(json.loads(raw)["work"], "triage-only")


if __name__ == "__main__":
    unittest.main()
