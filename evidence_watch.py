#!/usr/bin/env python3
"""Solana Evidence Watch: a stdlib-only data-quality reporter.

Evaluates one CoinGecko SOL/USD simple-price response and one Solana
finalized getSlot response, and emits a source-grounded JSON report with a
status (ready / degraded / blocked), reason codes and a bounded next action.

This is NOT a trading tool. It makes no buy/sell claims, no predictions and
moves no funds. Input files are parsed as JSON data only; nothing is executed.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

VERSION = "0.1.0"

COINGECKO_URL = (
    "https://api.coingecko.com/api/v3/simple/price"
    "?ids=solana&vs_currencies=usd&include_last_updated_at=true"
)
COINGECKO_DOCS = "https://docs.coingecko.com/reference/simple-price"
SOLANA_RPC_URL = "https://api.mainnet-beta.solana.com"
SOLANA_DOCS = "https://solana.com/docs/rpc/http/getslot"
ALLOWED_URLS = frozenset({COINGECKO_URL, SOLANA_RPC_URL})

SOLANA_REQUEST = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "getSlot",
    "params": [{"commitment": "finalized"}],
}

TIMEOUT_SECONDS = 10
MAX_BYTES = 1024 * 1024  # 1 MiB
DEFAULT_MAX_AGE = 180
FUTURE_SKEW = 30
# Plausibility window for Unix-second timestamps: 2009-01-01 .. 2100-01-01.
MIN_TS = 1230768000
MAX_TS = 4102444800

ATTRIBUTION = "Price data provided by CoinGecko (https://www.coingecko.com)."
DISCLAIMER = (
    "Data-quality report only. Not financial advice: no buy/sell signal, no "
    "price prediction, no confidence score, no fund movement."
)
LIMITATIONS = [
    "getSlot returns a single finalized slot number; it alone cannot establish "
    "Solana chain liveness or health.",
    "The slot number cannot be aligned to trade execution or to the CoinGecko "
    "price timestamp.",
    "A normal or increasing slot is not proof of profit or chain health.",
    "CoinGecko simple/price is an aggregated reference price, not an "
    "executable quote.",
    "One bounded read per provider; no polling or retries were performed.",
]

EXIT_READY = 0
EXIT_USAGE = 2
EXIT_DEGRADED = 3
EXIT_BLOCKED = 4

_ERROR_MESSAGES = {
    "AUTH_REJECTED": "Provider rejected the request (HTTP 401/403). A key may be required or invalid.",
    "RATE_LIMITED": "Provider rate-limited the request (HTTP 429).",
    "HTTP_ERROR": "Provider returned an unsuccessful HTTP status.",
    "REDIRECT_REFUSED": "Provider attempted a redirect; redirects are disabled.",
    "TIMEOUT": "Request timed out.",
    "NETWORK_ERROR": "Network error before a response was received.",
    "RESPONSE_TOO_LARGE": "Response exceeded the 1 MiB limit.",
    "INVALID_JSON": "Response was not valid strict JSON.",
    "SCHEMA_INVALID": "Response JSON did not match the expected structure.",
    "HOST_NOT_ALLOWED": "URL is not one of the fixed official endpoints.",
    "RPC_ERROR": "JSON-RPC response contained an error object.",
    "ID_MISMATCH": "JSON-RPC response id did not match request id 1.",
    "MISSING": "Provider data missing from input.",
}


class ProviderError(Exception):
    """Sanitized provider failure. Never carries raw bodies or headers."""

    def __init__(self, code: str, http_status: int | None = None, detail: str | None = None):
        super().__init__(code)
        self.code = code
        self.http_status = http_status
        self.detail = detail  # only short, tool-authored strings

    def to_dict(self, provider: str) -> dict[str, Any]:
        out: dict[str, Any] = {
            "provider": provider,
            "code": self.code,
            "message": _ERROR_MESSAGES.get(self.code, "Provider error."),
        }
        if self.http_status is not None:
            out["http_status"] = self.http_status
        if self.detail:
            out["detail"] = self.detail
        return out


class InputError(Exception):
    """Malformed top-level input bundle."""


# ---------------------------------------------------------------- validation

def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_finite_number(v: Any) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v))


def _is_plausible_ts(v: Any) -> bool:
    return _is_int(v) and MIN_TS <= v <= MAX_TS


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite JSON constant {name} is not allowed")


def strict_loads(raw: bytes | str) -> Any:
    """Parse JSON as data only; reject NaN/Infinity and invalid UTF-8."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw, parse_constant=_reject_constant)


def _iso(ts: int | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def assess_coingecko(raw: Any, observed_at: int, max_age: int,
                     future_skew: int = FUTURE_SKEW) -> tuple[dict | None, list[str], dict | None]:
    """Return (fact, reason_codes, error). fact['usable'] marks fresh data."""
    if not isinstance(raw, dict) or not isinstance(raw.get("solana"), dict):
        return None, ["COINGECKO_SCHEMA_INVALID"], ProviderError(
            "SCHEMA_INVALID", detail="expected object coingecko.solana").to_dict("coingecko")
    sol = raw["solana"]
    usd = sol.get("usd")
    lua = sol.get("last_updated_at")
    if not _is_finite_number(usd) or usd <= 0:
        return None, ["COINGECKO_PRICE_INVALID"], ProviderError(
            "SCHEMA_INVALID", detail="solana.usd must be a positive finite number").to_dict("coingecko")
    if not _is_plausible_ts(lua):
        return None, ["COINGECKO_TIMESTAMP_INVALID"], ProviderError(
            "SCHEMA_INVALID", detail="solana.last_updated_at must be integer Unix seconds").to_dict("coingecko")
    age = observed_at - lua
    fact = {
        "usd": usd,
        "last_updated_at": lua,
        "last_updated_at_iso": _iso(lua),
        "age_seconds": age,
        "max_age_seconds": max_age,
        "usable": False,
    }
    if lua > observed_at + future_skew:
        return fact, ["COINGECKO_TIMESTAMP_FUTURE"], None
    if age > max_age:
        return fact, ["COINGECKO_PRICE_STALE"], None
    fact["usable"] = True
    return fact, ["COINGECKO_PRICE_FRESH"], None


def assess_solana(raw: Any) -> tuple[dict | None, list[str], dict | None]:
    if not isinstance(raw, dict):
        return None, ["SOLANA_SCHEMA_INVALID"], ProviderError(
            "SCHEMA_INVALID", detail="expected JSON-RPC object").to_dict("solana")
    if raw.get("jsonrpc") != "2.0":
        return None, ["SOLANA_SCHEMA_INVALID"], ProviderError(
            "SCHEMA_INVALID", detail="jsonrpc must be '2.0'").to_dict("solana")
    rid = raw.get("id")
    if not _is_int(rid) or rid != 1:
        return None, ["SOLANA_ID_MISMATCH"], ProviderError("ID_MISMATCH").to_dict("solana")
    if "error" in raw:
        err = ProviderError("RPC_ERROR")
        e = raw.get("error")
        if isinstance(e, dict) and _is_int(e.get("code")):
            err.detail = f"rpc error code {e['code']}"  # message text deliberately dropped
        return None, ["SOLANA_RPC_ERROR"], err.to_dict("solana")
    result = raw.get("result")
    if not _is_int(result) or result < 0:
        return None, ["SOLANA_RESULT_INVALID"], ProviderError(
            "SCHEMA_INVALID", detail="result must be a nonnegative integer").to_dict("solana")
    return {"finalized_slot": result, "commitment": "finalized", "usable": True}, \
        ["SOLANA_FINALIZED_SLOT_OK"], None


# ------------------------------------------------------------------- report

_NEXT_ACTIONS = [
    ("COINGECKO_AUTH_REJECTED", "Set COINGECKO_DEMO_API_KEY (demo key) or verify the key, then run --live once more. Do not loop."),
    ("COINGECKO_RATE_LIMITED", "Wait at least 60 seconds, then run --live once more. Do not loop."),
    ("COINGECKO_TIMESTAMP_FUTURE", "Check local clock sync (Windows: Settings > Time > Sync now), then rerun once."),
    ("COINGECKO_PRICE_STALE", "Do not use this price. Open the CoinGecko provenance URL manually once to confirm staleness."),
    ("SOLANA_RPC_ERROR", "Do not use the slot. Retry --live once later or inspect the RPC docs link manually."),
    ("SOLANA_ID_MISMATCH", "Discard the Solana response; it does not match request id 1. Rerun once."),
    ("COINGECKO_UNAVAILABLE", "Inspect provider_errors, fix the stated cause, then run --live once more."),
    ("SOLANA_UNAVAILABLE", "Inspect provider_errors, fix the stated cause, then run --live once more."),
]


def _next_action(status: str, reasons: list[str]) -> str:
    if status == "ready":
        return ("Spot-check the reported price and slot once against the provenance "
                "URLs; no further automated action is taken.")
    for code, action in _NEXT_ACTIONS:
        if code in reasons:
            return action
    return "Inspect reason_codes and provider_errors; correct the input, then evaluate once more."


def build_report(mode: str, observed_at: int, cg_raw: Any = None, sol_raw: Any = None,
                 cg_error: dict | None = None, sol_error: dict | None = None,
                 max_age: int = DEFAULT_MAX_AGE) -> dict[str, Any]:
    reasons: list[str] = []
    errors: list[dict] = []

    if cg_error is not None:
        cg_fact = None
        errors.append(cg_error)
        code = cg_error.get("code")
        reasons.append({"AUTH_REJECTED": "COINGECKO_AUTH_REJECTED",
                        "RATE_LIMITED": "COINGECKO_RATE_LIMITED"}.get(code, "COINGECKO_UNAVAILABLE"))
    else:
        cg_fact, r, e = assess_coingecko(cg_raw, observed_at, max_age)
        reasons += r
        if e:
            errors.append(e)

    if sol_error is not None:
        sol_fact = None
        errors.append(sol_error)
        reasons.append({"RPC_ERROR": "SOLANA_RPC_ERROR",
                        "ID_MISMATCH": "SOLANA_ID_MISMATCH"}.get(sol_error.get("code"), "SOLANA_UNAVAILABLE"))
    else:
        sol_fact, r, e = assess_solana(sol_raw)
        reasons += r
        if e:
            errors.append(e)

    usable = [bool(cg_fact and cg_fact["usable"]), bool(sol_fact and sol_fact["usable"])]
    status = "ready" if all(usable) else ("degraded" if any(usable) else "blocked")

    synthetic = mode == "synthetic"
    if synthetic:
        reasons.append("SYNTHETIC_DATA")
    return {
        "tool": "solana-evidence-watch",
        "version": VERSION,
        "mode": mode,
        "data_label": ("SYNTHETIC DEMO DATA - not real market or chain data"
                       if synthetic else f"{mode} provider responses"),
        "status": status,
        "reason_codes": reasons,
        "observed_at": observed_at,
        "observed_at_iso": _iso(observed_at),
        "facts": {"coingecko_sol_usd": cg_fact, "solana_finalized_slot": sol_fact},
        "provider_errors": errors,
        "provenance": {
            "coingecko": {"endpoint": COINGECKO_URL, "docs": COINGECKO_DOCS,
                          "provider_time_field": "solana.last_updated_at (Unix seconds)"},
            "solana": {"endpoint": SOLANA_RPC_URL, "docs": SOLANA_DOCS,
                       "request": SOLANA_REQUEST,
                       "provider_time_field": None},
        },
        "limitations": LIMITATIONS,
        "next_action": _next_action(status, reasons),
        "attribution": ATTRIBUTION,
        "disclaimer": DISCLAIMER,
    }


def validate_bundle(bundle: Any, require_synthetic: bool = False) -> tuple[str, int, Any, Any]:
    if not isinstance(bundle, dict):
        raise InputError("top-level input must be a JSON object")
    mode = bundle.get("mode")
    if mode not in ("synthetic", "captured"):
        raise InputError("mode must be 'synthetic' or 'captured'")
    if require_synthetic and mode != "synthetic":
        raise InputError("demo fixture must be labeled mode='synthetic'")
    observed_at = bundle.get("observed_at")
    if not _is_plausible_ts(observed_at):
        raise InputError("observed_at must be integer Unix seconds in a plausible range")
    for key in ("coingecko", "solana"):
        if key not in bundle:
            raise InputError(f"missing required key '{key}'")
    return mode, observed_at, bundle["coingecko"], bundle["solana"]


def load_bundle_file(path: Path) -> Any:
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_BYTES + 1)
    except OSError:
        raise InputError("could not read input file")
    if len(raw) > MAX_BYTES:
        raise InputError("input file exceeds 1 MiB")
    try:
        return strict_loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise InputError("input is not valid strict JSON (NaN/Infinity rejected)")


# ------------------------------------------------------------------ network

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None  # urllib then raises HTTPError with the 3xx code


def _transport(url: str, data: bytes | None, headers: dict[str, str]) -> bytes:
    """Single bounded HTTPS request to a fixed endpoint. Tests mock this."""
    if url not in ALLOWED_URLS:
        raise ProviderError("HOST_NOT_ALLOWED")
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=TIMEOUT_SECONDS) as resp:
            status = resp.status
            body = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code in (401, 403):
            raise ProviderError("AUTH_REJECTED", http_status=code) from None
        if code == 429:
            raise ProviderError("RATE_LIMITED", http_status=code) from None
        if 300 <= code < 400:
            raise ProviderError("REDIRECT_REFUSED", http_status=code) from None
        raise ProviderError("HTTP_ERROR", http_status=code) from None
    except (TimeoutError, socket.timeout):
        raise ProviderError("TIMEOUT") from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise ProviderError("TIMEOUT") from None
        raise ProviderError("NETWORK_ERROR") from None
    except OSError:
        raise ProviderError("NETWORK_ERROR") from None
    if status != 200:
        raise ProviderError("HTTP_ERROR", http_status=status)
    if len(body) > MAX_BYTES:
        raise ProviderError("RESPONSE_TOO_LARGE")
    return body


def _decode(body: bytes) -> Any:
    try:
        return strict_loads(body)
    except (ValueError, UnicodeDecodeError):
        raise ProviderError("INVALID_JSON") from None


def fetch_coingecko() -> Any:
    headers = {"Accept": "application/json", "User-Agent": f"solana-evidence-watch/{VERSION}"}
    key = os.environ.get("COINGECKO_DEMO_API_KEY", "").strip()
    if key:
        headers["x-cg-demo-api-key"] = key  # never logged or reported
    return _decode(_transport(COINGECKO_URL, None, headers))


def fetch_solana() -> Any:
    headers = {"Accept": "application/json", "Content-Type": "application/json",
               "User-Agent": f"solana-evidence-watch/{VERSION}"}
    return _decode(_transport(SOLANA_RPC_URL, json.dumps(SOLANA_REQUEST).encode(), headers))


def run_live(max_age: int) -> dict[str, Any]:
    cg_raw = sol_raw = cg_err = sol_err = None
    try:
        cg_raw = fetch_coingecko()
    except ProviderError as exc:
        cg_err = exc.to_dict("coingecko")
    try:
        sol_raw = fetch_solana()
    except ProviderError as exc:
        sol_err = exc.to_dict("solana")
    observed_at = int(time.time())
    return build_report("live", observed_at, cg_raw, sol_raw, cg_err, sol_err, max_age)


# ---------------------------------------------------------------------- CLI

def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="evidence_watch.py",
        description="Solana Evidence Watch: source-grounded data-quality report for "
                    "CoinGecko SOL/USD and Solana finalized slot. Not trading advice.",
        epilog="Exit codes: 0 ready, 2 usage/input error, 3 degraded, 4 blocked. "
               "Price data provided by CoinGecko.")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--demo", action="store_true", help="evaluate bundled SYNTHETIC fixture (no network)")
    g.add_argument("--input", metavar="PATH", help="evaluate a saved JSON bundle (no network)")
    g.add_argument("--live", action="store_true", help="one bounded read of each fixed official endpoint")
    p.add_argument("--output", metavar="PATH", help="write report to new file (refuses overwrite)")
    p.add_argument("--max-age", type=int, default=DEFAULT_MAX_AGE,
                   help=f"max CoinGecko price age in seconds (default {DEFAULT_MAX_AGE})")
    return p


def _err(msg: str) -> None:
    print(json.dumps({"error": msg}), file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = _parser()
    if not argv:
        parser.print_help()
        return 0
    args = parser.parse_args(argv)
    if not (args.demo or args.input or args.live):
        parser.print_help()
        return EXIT_USAGE
    if not 1 <= args.max_age <= 86400:
        _err("--max-age must be between 1 and 86400")
        return EXIT_USAGE
    try:
        if args.live:
            report = run_live(args.max_age)
        else:
            path = Path(__file__).resolve().parent / "fixtures" / "demo.json" if args.demo else Path(args.input)
            mode, obs, cg, sol = validate_bundle(load_bundle_file(path), require_synthetic=args.demo)
            report = build_report(mode, obs, cg, sol, max_age=args.max_age)
    except InputError as exc:
        _err(f"invalid input: {exc}")
        return EXIT_USAGE

    text = json.dumps(report, indent=2, allow_nan=False) + "\n"
    if args.output:
        try:
            with open(args.output, "x", encoding="utf-8") as fh:
                fh.write(text)
        except FileExistsError:
            _err("output path already exists; refusing to overwrite")
            return EXIT_USAGE
        except OSError:
            _err("could not write output file")
            return EXIT_USAGE
    else:
        sys.stdout.write(text)
    return {"ready": EXIT_READY, "degraded": EXIT_DEGRADED}.get(report["status"], EXIT_BLOCKED)


if __name__ == "__main__":
    sys.exit(main())
