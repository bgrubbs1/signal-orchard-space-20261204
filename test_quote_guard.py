"""Stdlib unittest suite for quote_guard.py. All network access is mocked."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import evidence_watch as ew  # noqa: E402
import quote_guard as qg  # noqa: E402

SECRET = "SECRET-cg-key-7f3a9b"


def run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = qg.main(argv)
    return code, out.getvalue(), err.getvalue()


def captured_demo():
    b = qg.demo_bundle()
    b["mode"] = "captured"
    return b


def good_responses():
    b = qg.demo_bundle()
    return {"coingecko": b["coingecko"]["response"], "solana": b["solana"]["response"],
            "quote": b["quote"]["response"]}


class FakeTransport:
    """Replaces quote_guard._transport; records calls, never touches the network."""

    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail or {}
        self.resp = good_responses()

    def __call__(self, url, data, headers):
        self.calls.append((url, data, dict(headers)))
        name = {qg.CG_URL: "coingecko", qg.RPC_URL: "solana", qg.QUOTE_URL: "quote"}[url]
        if name in self.fail:
            raise self.fail[name]
        return json.dumps(self.resp[name]).encode()


class FakeResp:
    def __init__(self, body=b"{}", status=200, final=None, url=qg.CG_URL):
        self.body, self.status, self._final = body, status, final or url
        self.read_limits = []

    def geturl(self):
        return self._final

    def read(self, n=-1):
        self.read_limits.append(n)
        return self.body if n < 0 else self.body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    def __init__(self, result):
        self.result = result
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append((req, timeout))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def http_error(code, body=b""):
    return urllib.error.HTTPError(qg.CG_URL, code, "msg " + SECRET, {"X-Leak": SECRET},
                                  io.BytesIO(body))


class CliTests(unittest.TestCase):
    def test_help_exits_zero_and_describes_read_only(self):
        code, out, _ = run_main(["--help"])
        self.assertEqual(code, 0)
        for flag in ("--demo", "--input", "--live", "--output", "--capture"):
            self.assertIn(flag, out)
        self.assertIn("Never builds, signs or submits", " ".join(out.split()))
        code, out, _ = run_main([])
        self.assertEqual(code, 0)
        self.assertIn("usage", out.lower())

    def test_mutually_exclusive_modes_is_usage_error(self):
        code, _, _ = run_main(["--demo", "--live"])
        self.assertEqual(code, qg.EXIT_USAGE)

    def test_demo_is_labeled_synthetic_and_uses_no_network(self):
        fake = FakeTransport()
        with mock.patch.object(qg, "_transport", fake):
            code, out, _ = run_main(["--demo"])
        self.assertEqual(fake.calls, [])
        rep = json.loads(out)
        self.assertEqual(rep["mode"], "synthetic")
        self.assertIn("SYNTHETIC", rep["data_label"])
        self.assertEqual(rep["verdict"], "within_policy")
        self.assertEqual(code, qg.EXIT_OK)
        self.assertEqual(rep["checked_at"], qg.DEMO_NOW)
        self.assertEqual(rep["next_action"]["action"], "manual_review")
        self.assertEqual(rep["mints"]["wsol"]["decimals"], 9)
        self.assertEqual(rep["mints"]["usdc"]["decimals"], 6)
        self.assertIn("CoinGecko", rep["attribution"])

    def test_demo_writes_new_output_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "report.json")
            code, out, _ = run_main(["--demo", "--output", p])
            self.assertEqual(code, qg.EXIT_OK)
            self.assertEqual(out, "")
            with open(p, encoding="utf-8") as fh:
                self.assertIn("SYNTHETIC", json.load(fh)["data_label"])

    def test_captured_input_uses_real_clock_and_refuses_replay(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "old.json")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump(captured_demo(), fh)
            # a day after capture: observed_at inside the bundle must not be trusted
            with mock.patch.object(qg._Clock, "now", staticmethod(lambda: qg.DEMO_NOW + 86400)):
                code, out, _ = run_main(["--input", p])
        rep = json.loads(out)
        self.assertEqual(code, qg.EXIT_BLOCKED)
        self.assertEqual(rep["verdict"], "blocked")
        self.assertEqual(rep["clock"], "local system clock")
        self.assertEqual(rep["checked_at"], qg.DEMO_NOW + 86400)
        for c in ("COINGECKO_RECEIPT_STALE", "SOLANA_RECEIPT_STALE", "QUOTE_RECEIPT_STALE"):
            self.assertIn(c, rep["reason_codes"])
        self.assertEqual(rep["next_action"]["action"], "requote")

    def test_captured_input_far_future_receipt_blocked(self):
        with mock.patch.object(qg._Clock, "now", staticmethod(lambda: qg.DEMO_NOW - 3600)):
            rep = qg.evaluate(captured_demo())
        self.assertIn("QUOTE_RECEIPT_FUTURE", rep["reason_codes"])
        self.assertEqual(rep["verdict"], "blocked")

    def test_stdin_input_fresh_capture_within_policy(self):
        raw = json.dumps(captured_demo()).encode()
        with mock.patch.object(qg, "_read_stdin", return_value=raw), \
                mock.patch.object(qg._Clock, "now", staticmethod(lambda: qg.DEMO_NOW)):
            code, out, _ = run_main(["--input", "-"])
        rep = json.loads(out)
        self.assertEqual(code, qg.EXIT_OK)
        self.assertEqual(rep["mode"], "captured")
        self.assertNotIn("SYNTHETIC", rep["data_label"])

    def test_malformed_strict_json_rejected(self):
        bad_inputs = [b"{", b'{"mode": NaN}', b'{"mode": Infinity}', b"\xff\xfe{}",
                      b"[1, 2]", b'{"mode": "live"}', b"x" * (ew.MAX_BYTES + 1)]
        for raw in bad_inputs:
            with self.subTest(raw=raw[:20]):
                with mock.patch.object(qg, "_read_stdin", return_value=raw):
                    code, out, err = run_main(["--input", "-"])
                self.assertEqual(code, qg.EXIT_USAGE)
                self.assertEqual(out, "")
                self.assertIn("invalid input", json.loads(err)["error"])

    def test_malformed_input_file_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "bad.json")
            with open(p, "wb") as fh:
                fh.write(b'{"mode": "captured", "observed_at": -Infinity}')
            code, _, _ = run_main(["--input", p])
            self.assertEqual(code, qg.EXIT_USAGE)
            code, _, _ = run_main(["--input", os.path.join(d, "missing.json")])
            self.assertEqual(code, qg.EXIT_USAGE)

    def test_output_overwrite_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "exists.json")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("ORIGINAL")
            code, out, _ = run_main(["--demo", "--output", p])
            self.assertEqual(code, qg.EXIT_USAGE)
            self.assertEqual(out, "")
            with open(p, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "ORIGINAL")

    def test_capture_overwrite_refused_before_any_network(self):
        fake = FakeTransport()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "cap.json")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("ORIGINAL")
            with mock.patch.object(qg, "_transport", fake):
                code, _, _ = run_main(["--live", "--capture", p])
            self.assertEqual(code, qg.EXIT_USAGE)
            self.assertEqual(fake.calls, [])
            with open(p, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "ORIGINAL")

    def test_equal_output_and_capture_paths_refused(self):
        fake = FakeTransport()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "same.json")
            alias = os.path.join(d, ".", "same.json")
            with mock.patch.object(qg, "_transport", fake):
                code, _, err = run_main(["--live", "--output", p, "--capture", alias])
            self.assertEqual(code, qg.EXIT_USAGE)
            self.assertIn("differ", err)
            self.assertFalse(os.path.exists(p))
            self.assertEqual(fake.calls, [])

    def test_capture_only_allowed_with_live(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "cap.json")
            for argv in (["--demo", "--capture", p], ["--input", "-", "--capture", p]):
                with self.subTest(argv=argv[0]):
                    with mock.patch.object(qg, "_read_stdin", return_value=b"{}"):
                        code, _, err = run_main(argv)
                    self.assertEqual(code, qg.EXIT_USAGE)
                    self.assertIn("--live", err)
                    self.assertFalse(os.path.exists(p))


class LiveTests(unittest.TestCase):
    def test_exactly_three_read_only_endpoints(self):
        fake = FakeTransport()
        with mock.patch.object(qg, "_transport", fake):
            bundle = qg.collect_live()
        self.assertEqual(len(fake.calls), 3)
        self.assertEqual({c[0] for c in fake.calls}, set(qg.ALLOWED_URLS))
        self.assertEqual(len(qg.ALLOWED_URLS), 3)
        hosts = {urlparse(c[0]).hostname for c in fake.calls}
        self.assertEqual(hosts, {"api.coingecko.com", "api.mainnet-beta.solana.com",
                                 "transaction-v1.raydium.io"})
        for url, data, _h in fake.calls:
            self.assertTrue(url.startswith("https://"))
            path = urlparse(url).path
            self.assertNotIn("/transaction", path)
            self.assertNotIn("swap-base-in", path) if "raydium" not in url else \
                self.assertEqual(path, "/compute/swap-base-in")
            if url == qg.RPC_URL:
                body = json.loads(data)
                self.assertEqual(body["method"], "getMultipleAccounts")
                self.assertEqual(body["params"][0], [qg.WSOL, qg.USDC])
            else:
                self.assertIsNone(data)  # GET
        q = urlparse(qg.QUOTE_URL).query
        self.assertIn("amount=1000000000", q)
        self.assertIn("slippageBps=50", q)
        self.assertEqual(bundle["mode"], "captured")

    def test_transport_rejects_non_allowlisted_urls(self):
        opener = FakeOpener(FakeResp())
        with mock.patch.object(qg, "_build_opener", return_value=opener):
            for url in ("https://evil.example/api", "http://api.mainnet-beta.solana.com",
                        qg.CG_URL + "&x=1",
                        "https://transaction-v1.raydium.io/transaction/swap-base-in"):
                with self.subTest(url=url):
                    with self.assertRaises(ew.ProviderError) as cm:
                        qg._transport(url, None, {})
                    self.assertEqual(cm.exception.code, "HOST_NOT_ALLOWED")
        self.assertEqual(opener.requests, [])

    def test_sanitized_http_errors(self):
        cases = [(401, "AUTH_REJECTED"), (403, "AUTH_REJECTED"), (429, "RATE_LIMITED"),
                 (500, "HTTP_ERROR"), (302, "REDIRECT_REFUSED")]
        for status, expected in cases:
            with self.subTest(status=status):
                opener = FakeOpener(http_error(status, b'{"error":"' + SECRET.encode() + b'"}'))
                with mock.patch.object(qg, "_build_opener", return_value=opener):
                    with self.assertRaises(ew.ProviderError) as cm:
                        qg._transport(qg.CG_URL, None, {})
                exc = cm.exception
                self.assertEqual(exc.code, expected)
                self.assertEqual(exc.http_status, status)
                self.assertNotIn(SECRET, str(exc))
                self.assertIsNone(exc.__cause__)
                self.assertTrue(exc.__suppress_context__)

    def test_api_error_text_not_in_report_or_capture(self):
        fake = FakeTransport(fail={"coingecko": ew.ProviderError("AUTH_REJECTED", http_status=401)})
        fake.resp["solana"] = {"jsonrpc": "2.0", "id": 1,
                               "error": {"code": -32000, "message": SECRET}}
        with mock.patch.object(qg, "_transport", fake):
            bundle = qg.collect_live()
        rep = qg.evaluate(copy.deepcopy(bundle), now=qg.DEMO_NOW)
        self.assertEqual(bundle["coingecko"]["error"], {"code": "AUTH_REJECTED", "http_status": 401})
        self.assertIn("COINGECKO_AUTH_REJECTED", rep["reason_codes"])
        self.assertIn("SOLANA_RPC_ERROR", rep["reason_codes"])
        self.assertNotIn(SECRET, json.dumps(rep))

    def test_unknown_error_code_in_bundle_is_sanitized(self):
        b = captured_demo()
        b["quote"] = {"received_at": qg.DEMO_NOW, "error": {"code": "<b>" + SECRET}}
        rep = qg.evaluate(b, now=qg.DEMO_NOW)
        self.assertIn("QUOTE_UNAVAILABLE", rep["reason_codes"])
        self.assertNotIn(SECRET, json.dumps(rep))

    def test_api_key_sent_only_to_coingecko_and_never_written(self):
        fake = FakeTransport()
        with tempfile.TemporaryDirectory() as d:
            out_p, cap_p = os.path.join(d, "out.json"), os.path.join(d, "cap.json")
            with mock.patch.dict(os.environ, {"COINGECKO_DEMO_API_KEY": SECRET}), \
                    mock.patch.object(qg, "_transport", fake), \
                    mock.patch.object(qg._Clock, "now", staticmethod(lambda: qg.DEMO_NOW)):
                code, stdout, stderr = run_main(["--live", "--output", out_p, "--capture", cap_p])
            self.assertEqual(code, qg.EXIT_OK)
            for p in (out_p, cap_p):
                with open(p, encoding="utf-8") as fh:
                    self.assertNotIn(SECRET, fh.read())
            self.assertNotIn(SECRET, stdout + stderr)
            with open(cap_p, encoding="utf-8") as fh:
                cap = json.load(fh)
            self.assertEqual(cap["mode"], "captured")
            self.assertEqual(cap["solana"]["request_meta"]["method"], "POST")
        for url, _data, headers in fake.calls:
            lowered = {k.lower(): v for k, v in headers.items()}
            if url == qg.CG_URL:
                self.assertEqual(lowered.get("x-cg-demo-api-key"), SECRET)
            else:
                self.assertNotIn(SECRET, json.dumps(headers))
                self.assertNotIn("x-cg-demo-api-key", lowered)

    def test_no_key_header_when_env_unset(self):
        fake = FakeTransport()
        env = {k: v for k, v in os.environ.items() if k != "COINGECKO_DEMO_API_KEY"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(qg, "_transport", fake):
            qg.collect_live()
        for _u, _d, headers in fake.calls:
            self.assertNotIn("x-cg-demo-api-key", {k.lower() for k in headers})

    def test_redirect_blocking(self):
        opener = FakeOpener(FakeResp(b"{}", final="https://evil.example/landing"))
        with mock.patch.object(qg, "_build_opener", return_value=opener):
            with self.assertRaises(ew.ProviderError) as cm:
                qg._transport(qg.CG_URL, None, {})
        self.assertEqual(cm.exception.code, "REDIRECT_REFUSED")
        # the real opener must carry the no-redirect handler
        handlers = qg._build_opener().handlers
        self.assertTrue(any(isinstance(h, ew._NoRedirect) for h in handlers))

    def test_response_size_limit(self):
        big = FakeResp(b"a" * (ew.MAX_BYTES + 5))
        with mock.patch.object(qg, "_build_opener", return_value=FakeOpener(big)):
            with self.assertRaises(ew.ProviderError) as cm:
                qg._transport(qg.CG_URL, None, {})
        self.assertEqual(cm.exception.code, "RESPONSE_TOO_LARGE")
        self.assertTrue(all(0 < n <= ew.MAX_BYTES + 1 for n in big.read_limits))
        exact = FakeResp(b" " * ew.MAX_BYTES)
        with mock.patch.object(qg, "_build_opener", return_value=FakeOpener(exact)):
            self.assertEqual(len(qg._transport(qg.CG_URL, None, {})), ew.MAX_BYTES)

    def test_timeout_and_network_errors_mapped(self):
        cases = [(TimeoutError(), "TIMEOUT"),
                 (urllib.error.URLError(TimeoutError()), "TIMEOUT"),
                 (urllib.error.URLError(OSError("dns " + SECRET)), "NETWORK_ERROR"),
                 (ConnectionResetError(SECRET), "NETWORK_ERROR")]
        for raised, expected in cases:
            with self.subTest(expected=expected, raised=type(raised).__name__):
                opener = FakeOpener(raised)
                with mock.patch.object(qg, "_build_opener", return_value=opener):
                    with self.assertRaises(ew.ProviderError) as cm:
                        qg._transport(qg.RPC_URL, b"{}", {})
                self.assertEqual(cm.exception.code, expected)
                self.assertNotIn(SECRET, str(cm.exception))
                self.assertEqual(opener.requests[0][1], ew.TIMEOUT_SECONDS)

    def test_one_provider_failure_preserves_other_evidence(self):
        fake = FakeTransport(fail={"solana": ew.ProviderError("TIMEOUT")})
        with mock.patch.object(qg, "_transport", fake):
            bundle = qg.collect_live()
        self.assertEqual(len(fake.calls), 3)  # no retries, others still attempted
        self.assertEqual(bundle["solana"]["error"], {"code": "TIMEOUT"})
        self.assertIn("response", bundle["coingecko"])
        self.assertIn("response", bundle["quote"])
        rep = qg.evaluate(bundle, now=bundle["observed_at"])
        self.assertEqual(rep["verdict"], "blocked")
        self.assertIn("SOLANA_TIMEOUT", rep["reason_codes"])
        status = {s["provider"]: s["status"] for s in rep["sources"]}
        self.assertEqual(status, {"coingecko": "ok", "solana": "error", "quote": "ok"})
        self.assertIsNotNone(rep["market"])
        self.assertIsNotNone(rep["quote"])
        self.assertIsNone(rep["mints"])
        self.assertEqual(rep["next_action"]["action"], "requote")

    def test_invalid_json_response_is_provider_error(self):
        fake = FakeTransport()
        def t(url, data, headers):
            fake(url, data, headers)
            return b"{NaN" if url == qg.QUOTE_URL else json.dumps(fake.resp[
                "coingecko" if url == qg.CG_URL else "solana"]).encode()
        with mock.patch.object(qg, "_transport", t):
            bundle = qg.collect_live()
        self.assertEqual(bundle["quote"]["error"]["code"], "INVALID_JSON")
        self.assertIn("response", bundle["coingecko"])


class CorrectnessTests(unittest.TestCase):
    def eval(self, b):
        return qg.evaluate(b, now=qg.DEMO_NOW)

    def test_mint_owner_mismatch_rejected(self):
        b = qg.demo_bundle()
        b["solana"]["response"]["result"]["value"][1]["owner"] = "11111111111111111111111111111111"
        rep = self.eval(b)
        self.assertIn("SOLANA_USDC_OWNER_MISMATCH", rep["reason_codes"])
        self.assertFalse(rep["mints"]["usdc"]["verified"])
        self.assertTrue(rep["mints"]["wsol"]["verified"])
        self.assertEqual(rep["next_action"]["action"], "reject")

    def test_mint_decimals_and_order(self):
        b = qg.demo_bundle()
        b["solana"]["response"]["result"]["value"][0]["data"]["parsed"]["info"]["decimals"] = 6
        self.assertIn("SOLANA_WSOL_DECIMALS_MISMATCH", self.eval(b)["reason_codes"])
        b = qg.demo_bundle()
        v = b["solana"]["response"]["result"]["value"]
        v.reverse()  # accounts returned in swapped order
        rc = self.eval(b)["reason_codes"]
        self.assertIn("SOLANA_WSOL_DECIMALS_MISMATCH", rc)
        self.assertIn("SOLANA_USDC_DECIMALS_MISMATCH", rc)
        b = qg.demo_bundle()
        b["solana"]["response"]["result"]["value"][0]["data"]["parsed"]["info"]["decimals"] = True
        self.assertEqual(self.eval(b)["verdict"], "blocked")
        b = qg.demo_bundle()
        b["solana"]["response"]["result"]["value"][1] = None
        self.assertIn("SOLANA_USDC_ACCOUNT_NULL", self.eval(b)["reason_codes"])

    def test_quote_threshold_boundaries(self):
        out = 56629970
        min_thr = out * 9950 // 10000
        for thr, bad in ((min_thr, None), (out, None),
                         (min_thr - 1, "QUOTE_THRESHOLD_SLIPPAGE_EXCESSIVE"),
                         (out + 1, "QUOTE_THRESHOLD_ABOVE_OUTPUT")):
            with self.subTest(thr=thr):
                b = qg.demo_bundle()
                b["quote"]["response"]["data"]["otherAmountThreshold"] = str(thr)
                rc = self.eval(b)["reason_codes"]
                if bad:
                    self.assertIn(bad, rc)
                else:
                    self.assertNotIn("QUOTE_THRESHOLD_SLIPPAGE_EXCESSIVE", rc)
                    self.assertNotIn("QUOTE_THRESHOLD_ABOVE_OUTPUT", rc)

    def test_quote_identity_mismatches(self):
        for field, value, code in (("inputMint", qg.USDC, "QUOTE_PAIR_MISMATCH"),
                                   ("inputAmount", "2000000000", "QUOTE_INPUT_AMOUNT_MISMATCH"),
                                   ("slippageBps", 5000, "QUOTE_SLIPPAGE_MISMATCH"),
                                   ("swapType", "BaseOut", "QUOTE_SWAP_TYPE_MISMATCH")):
            with self.subTest(field=field):
                b = qg.demo_bundle()
                b["quote"]["response"]["data"][field] = value
                self.assertIn(code, self.eval(b)["reason_codes"])

    def test_usdc_price_is_denominator_not_assumed_one_dollar(self):
        b = qg.demo_bundle()
        b["coingecko"]["response"]["solana"]["usd"] = 50
        b["coingecko"]["response"]["usd-coin"]["usd"] = 0.5
        b["quote"]["response"]["data"]["outputAmount"] = "100000000"
        b["quote"]["response"]["data"]["otherAmountThreshold"] = "99600000"
        rep = self.eval(b)
        self.assertEqual(rep["market"]["expected_output_usdc"], "100.000000")
        self.assertEqual(rep["quote"]["output_deviation_bps"], "0.00")
        self.assertEqual(rep["verdict"], "within_policy", rep["reason_codes"])

    def test_usdc_depeg_triggers_deviation(self):
        b = qg.demo_bundle()
        b["coingecko"]["response"]["usd-coin"]["usd"] = 0.95
        rep = self.eval(b)
        self.assertIn("QUOTE_OUTPUT_DEVIATION_EXCEEDED", rep["reason_codes"])
        self.assertLess(float(rep["quote"]["output_deviation_bps"]), -100)
        self.assertEqual(rep["next_action"]["action"], "reject")

    def test_non_ascii_and_malformed_amounts_rejected(self):
        bad = ["５６６２９９７０", "+56629970", "056629970", "5.6e7", "56629970 ", "-1", "0",
               "", "18446744073709551616", 56629970, None, "٥٦٦٢٩٩٧٠"]
        for v in bad:
            with self.subTest(v=v):
                b = qg.demo_bundle()
                b["quote"]["response"]["data"]["outputAmount"] = v
                rep = self.eval(b)
                self.assertIn("QUOTE_AMOUNT_INVALID", rep["reason_codes"])
                self.assertIsNone(rep["quote"])

    def test_stale_and_future_prices(self):
        b = qg.demo_bundle()
        b["coingecko"]["response"]["solana"]["last_updated_at"] = qg.DEMO_NOW - 181
        self.assertIn("COINGECKO_SOL_PRICE_STALE", self.eval(b)["reason_codes"])
        b = qg.demo_bundle()
        b["coingecko"]["response"]["usd-coin"]["last_updated_at"] = qg.DEMO_NOW + 31
        self.assertIn("COINGECKO_USDC_TIMESTAMP_FUTURE", self.eval(b)["reason_codes"])
        b = qg.demo_bundle()
        b["coingecko"]["response"]["solana"]["usd"] = True
        self.assertIn("COINGECKO_SOL_PRICE_INVALID", self.eval(b)["reason_codes"])

    def test_request_mismatch_and_missing_provider(self):
        b = qg.demo_bundle()
        b["request"]["slippage_bps"] = 5000
        del b["quote"]
        rc = self.eval(b)["reason_codes"]
        self.assertIn("REQUEST_MISMATCH", rc)
        self.assertIn("QUOTE_MISSING", rc)

    def test_route_plan_ignored(self):
        b = qg.demo_bundle()
        b["quote"]["response"]["data"]["routePlan"] = [{"programId": "Evil", "exec": "rm -rf /"}]
        rep = self.eval(b)
        self.assertEqual(rep["verdict"], "within_policy")
        self.assertNotIn("rm -rf", json.dumps(rep))


if __name__ == "__main__":
    unittest.main()
