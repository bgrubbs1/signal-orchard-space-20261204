"""Unit tests for evidence_watch. Network is always mocked."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest import mock

import evidence_watch as ew

OBS = 1765000000


def cg(usd=150.0, lua=OBS - 20):
    return {"solana": {"usd": usd, "last_updated_at": lua}}


def sol(result=300000000, rid=1):
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def bundle(**over):
    b = {"mode": "captured", "observed_at": OBS, "coingecko": cg(), "solana": sol()}
    b.update(over)
    return b


def run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ew.main(argv)
    return code, out.getvalue(), err.getvalue()


class AssessTests(unittest.TestCase):
    def test_fresh_both_ready(self):
        r = ew.build_report("captured", OBS, cg(), sol())
        self.assertEqual(r["status"], "ready")
        self.assertTrue(r["facts"]["coingecko_sol_usd"]["usable"])
        self.assertEqual(r["facts"]["solana_finalized_slot"]["finalized_slot"], 300000000)
        self.assertIn("CoinGecko", r["attribution"])

    def test_stale_price_degraded(self):
        r = ew.build_report("captured", OBS, cg(lua=OBS - 181), sol())
        self.assertEqual(r["status"], "degraded")
        self.assertIn("COINGECKO_PRICE_STALE", r["reason_codes"])
        self.assertFalse(r["facts"]["coingecko_sol_usd"]["usable"])

    def test_current_observation_does_not_refresh_stale_price(self):
        import time
        now = int(time.time())
        r = ew.build_report("live", now, cg(lua=now - 3600), sol())
        self.assertIn("COINGECKO_PRICE_STALE", r["reason_codes"])

    def test_future_timestamp_surfaced(self):
        r = ew.build_report("captured", OBS, cg(lua=OBS + 31), sol())
        self.assertIn("COINGECKO_TIMESTAMP_FUTURE", r["reason_codes"])
        self.assertEqual(r["status"], "degraded")
        r2 = ew.build_report("captured", OBS, cg(lua=OBS + 30), sol())
        self.assertEqual(r2["status"], "ready")

    def test_impossible_timestamp(self):
        for lua in (-1, 0, 99999999999, 1.5e9):
            r = ew.build_report("captured", OBS, cg(lua=lua), sol())
            self.assertIn("COINGECKO_TIMESTAMP_INVALID", r["reason_codes"])

    def test_malformed_coingecko(self):
        for raw in ({}, {"solana": []}, {"solana": {"last_updated_at": OBS}}, [], "x"):
            r = ew.build_report("captured", OBS, raw, sol())
            self.assertIsNone(r["facts"]["coingecko_sol_usd"])
            self.assertEqual(r["status"], "degraded")

    def test_numeric_booleans_rejected(self):
        r = ew.build_report("captured", OBS, cg(usd=True), sol(result=True))
        self.assertEqual(r["status"], "blocked")
        self.assertIn("COINGECKO_PRICE_INVALID", r["reason_codes"])
        self.assertIn("SOLANA_RESULT_INVALID", r["reason_codes"])
        self.assertIn("COINGECKO_TIMESTAMP_INVALID",
                      ew.build_report("captured", OBS, cg(lua=True), sol())["reason_codes"])
        self.assertIn("SOLANA_ID_MISMATCH",
                      ew.build_report("captured", OBS, cg(), sol(rid=True))["reason_codes"])

    def test_nonfinite_and_nonpositive_price(self):
        for usd in (float("nan"), float("inf"), -float("inf"), 0, -5):
            r = ew.build_report("captured", OBS, cg(usd=usd), sol())
            self.assertIn("COINGECKO_PRICE_INVALID", r["reason_codes"])

    def test_nan_in_json_text_rejected(self):
        with self.assertRaises(ValueError):
            ew.strict_loads('{"usd": NaN}')
        with self.assertRaises(ValueError):
            ew.strict_loads('{"usd": Infinity}')

    def test_rpc_error_message_not_echoed(self):
        raw = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32005, "message": "SECRET-ish body"}}
        r = ew.build_report("captured", OBS, cg(), raw)
        self.assertIn("SOLANA_RPC_ERROR", r["reason_codes"])
        self.assertNotIn("SECRET-ish", json.dumps(r))

    def test_id_mismatch(self):
        r = ew.build_report("captured", OBS, cg(), sol(rid=2))
        self.assertIn("SOLANA_ID_MISMATCH", r["reason_codes"])
        self.assertIsNone(r["facts"]["solana_finalized_slot"])

    def test_negative_slot_and_bad_jsonrpc(self):
        self.assertIn("SOLANA_RESULT_INVALID",
                      ew.build_report("captured", OBS, cg(), sol(result=-1))["reason_codes"])
        bad = {"jsonrpc": "1.0", "id": 1, "result": 5}
        self.assertIn("SOLANA_SCHEMA_INVALID",
                      ew.build_report("captured", OBS, cg(), bad)["reason_codes"])

    def test_limitations_present(self):
        r = ew.build_report("captured", OBS, cg(), sol())
        self.assertTrue(any("liveness" in s for s in r["limitations"]))
        text = json.dumps(r).lower()
        for word in ("buy now", "sell now", "confidence\":"):
            self.assertNotIn(word, text)


class BundleTests(unittest.TestCase):
    def test_bad_mode_and_observed_at(self):
        with self.assertRaises(ew.InputError):
            ew.validate_bundle(bundle(mode="live"))
        with self.assertRaises(ew.InputError):
            ew.validate_bundle(bundle(observed_at=True))
        with self.assertRaises(ew.InputError):
            ew.validate_bundle([])
        b = bundle()
        del b["solana"]
        with self.assertRaises(ew.InputError):
            ew.validate_bundle(b)

    def test_demo_requires_synthetic(self):
        with self.assertRaises(ew.InputError):
            ew.validate_bundle(bundle(), require_synthetic=True)


class CliTests(unittest.TestCase):
    def test_bare_prints_help(self):
        code, out, _ = run_main([])
        self.assertEqual(code, 0)
        self.assertIn("--demo", out)

    def test_demo_labeled_synthetic(self):
        code, out, _ = run_main(["--demo"])
        r = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(r["mode"], "synthetic")
        self.assertIn("SYNTHETIC", r["data_label"])
        self.assertIn("SYNTHETIC_DATA", r["reason_codes"])

    def test_input_and_output_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            inp = Path(d, "in.json")
            inp.write_text(json.dumps(bundle(coingecko=cg(lua=OBS - 999))), encoding="utf-8")
            outp = Path(d, "out.json")
            code, _, _ = run_main(["--input", str(inp), "--output", str(outp)])
            self.assertEqual(code, ew.EXIT_DEGRADED)
            self.assertEqual(json.loads(outp.read_text("utf-8"))["status"], "degraded")
            outp.write_text("keep", encoding="utf-8")
            code, _, err = run_main(["--input", str(inp), "--output", str(outp)])
            self.assertEqual(code, ew.EXIT_USAGE)
            self.assertEqual(outp.read_text("utf-8"), "keep")

    def test_input_nan_file_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            inp = Path(d, "in.json")
            inp.write_text('{"mode":"captured","observed_at":1765000000,'
                           '"coingecko":{"solana":{"usd":NaN,"last_updated_at":1765000000}},'
                           '"solana":{"jsonrpc":"2.0","id":1,"result":1}}', encoding="utf-8")
            code, out, _ = run_main(["--input", str(inp)])
            self.assertEqual(code, ew.EXIT_USAGE)
            self.assertEqual(out, "")


class LiveTests(unittest.TestCase):
    def _fake(self, cg_behavior, sol_behavior, seen):
        def transport(url, data, headers):
            seen.append((url, dict(headers)))
            beh = cg_behavior if url == ew.COINGECKO_URL else sol_behavior
            if isinstance(beh, Exception):
                raise beh
            return beh
        return transport

    def test_provider_failure_is_isolated_and_key_not_leaked(self):
        import time
        seen = []
        sol_body = json.dumps(sol()).encode()
        fake = self._fake(ew.ProviderError("AUTH_REJECTED", http_status=401), sol_body, seen)
        with mock.patch.object(ew, "_transport", fake), \
                mock.patch.dict(os.environ, {"COINGECKO_DEMO_API_KEY": "k-test-123"}):
            code, out, err = run_main(["--live"])
        r = json.loads(out)
        self.assertEqual(code, ew.EXIT_DEGRADED)
        self.assertIsNone(r["facts"]["coingecko_sol_usd"])  # no fabricated price
        self.assertIn("COINGECKO_AUTH_REJECTED", r["reason_codes"])
        self.assertEqual(r["provider_errors"][0]["http_status"], 401)
        self.assertNotIn("k-test-123", out + err)
        cg_headers = [h for u, h in seen if u == ew.COINGECKO_URL][0]
        sol_headers = [h for u, h in seen if u == ew.SOLANA_RPC_URL][0]
        self.assertEqual(cg_headers.get("x-cg-demo-api-key"), "k-test-123")
        self.assertNotIn("x-cg-demo-api-key", sol_headers)
        self.assertEqual(len(seen), 2)  # exactly one read each, no retries

    def test_both_fail_blocked_nonzero(self):
        seen = []
        fake = self._fake(ew.ProviderError("RATE_LIMITED", 429), ew.ProviderError("TIMEOUT"), seen)
        with mock.patch.object(ew, "_transport", fake):
            code, out, _ = run_main(["--live"])
        r = json.loads(out)
        self.assertEqual(code, ew.EXIT_BLOCKED)
        self.assertEqual(r["status"], "blocked")
        self.assertIn("CoinGecko", r["attribution"])

    def test_live_ready_and_invalid_json(self):
        import time
        now = int(time.time())
        seen = []
        fake = self._fake(json.dumps(cg(lua=now)).encode(), b"<html>not json</html>", seen)
        with mock.patch.object(ew, "_transport", fake):
            code, out, _ = run_main(["--live"])
        r = json.loads(out)
        self.assertEqual(r["status"], "degraded")
        self.assertNotIn("<html>", out)
        self.assertEqual(r["provider_errors"][0]["code"], "INVALID_JSON")

    def test_transport_rejects_unlisted_url(self):
        with self.assertRaises(ew.ProviderError) as cm:
            ew._transport("https://example.com/", None, {})
        self.assertEqual(cm.exception.code, "HOST_NOT_ALLOWED")

    def test_redirects_disabled(self):
        h = ew._NoRedirect()
        self.assertIsNone(h.redirect_request(None, None, 302, "Found", {}, "https://evil.test/"))


if __name__ == "__main__":
    unittest.main()
