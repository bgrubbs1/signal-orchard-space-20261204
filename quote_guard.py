#!/usr/bin/env python3
"""QuoteFence: read-only guard for one SOL->USDC swap quote proposal.

Independently checks CoinGecko reference prices, Solana mint accounts
(identity/decimals) and Raydium quote arithmetic for a fixed pair, amount and
slippage. It NEVER constructs, signs or submits a transaction and never calls
any /transaction endpoint. "within_policy" means only that the explicit checks
passed; it is not a safe-trade judgment or an investment recommendation.
Python 3.12 standard library only. Feature added 2026-12-04.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

import evidence_watch as ew  # reviewed helpers; its endpoint allowlist is NOT modified

VERSION = "0.1.0"
WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
AMOUNT = "1000000000"  # 1 SOL in lamports
SLIPPAGE_BPS = 50

CG_URL = ("https://api.coingecko.com/api/v3/simple/price"
          "?ids=solana,usd-coin&vs_currencies=usd&include_last_updated_at=true")
RPC_URL = "https://api.mainnet-beta.solana.com"
QUOTE_URL = ("https://transaction-v1.raydium.io/compute/swap-base-in"
             f"?inputMint={WSOL}&outputMint={USDC}&amount={AMOUNT}"
             f"&slippageBps={SLIPPAGE_BPS}&txVersion=V0")
ALLOWED_URLS = frozenset({CG_URL, RPC_URL, QUOTE_URL})  # local to this module
RPC_REQUEST = {"jsonrpc": "2.0", "id": 1, "method": "getMultipleAccounts",
               "params": [[WSOL, USDC], {"encoding": "jsonParsed", "commitment": "finalized"}]}
EXPECTED_REQUEST = {"input_mint": WSOL, "output_mint": USDC,
                    "input_amount": AMOUNT, "slippage_bps": SLIPPAGE_BPS}

PRICE_MAX_AGE = 180
PRICE_FUTURE = 30
SKEW = 2
MAX_DEV_BPS = Decimal(100)
U64_MAX = 2 ** 64 - 1
DEMO_NOW = 1796342400  # 2026-12-04T00:00:00Z, fixed SYNTHETIC clock for --demo
EXIT_OK, EXIT_USAGE, EXIT_BLOCKED = 0, 2, 4

# (bundle key, reason prefix, max receipt age s, endpoint, method, docs)
PROVIDERS = (
    ("coingecko", "COINGECKO", PRICE_MAX_AGE, CG_URL, "GET",
     "https://docs.coingecko.com/reference/simple-price"),
    ("solana", "SOLANA", 60, RPC_URL, "POST",
     "https://solana.com/docs/rpc/http/getmultipleaccounts"),
    ("quote", "QUOTE", 30, QUOTE_URL, "GET",
     "https://docs.raydium.io/raydium/traders/trade-api"),
)
MINTS = (("WSOL", WSOL, 9), ("USDC", USDC, 6))
KNOWN_ERRORS = frozenset(ew._ERROR_MESSAGES)
REQUOTE_MARKERS = ("STALE", "FUTURE", "MISSING", "AUTH_REJECTED", "RATE_LIMITED", "TIMEOUT",
                   "NETWORK_ERROR", "HTTP_ERROR", "REDIRECT_REFUSED", "RESPONSE_TOO_LARGE",
                   "UNAVAILABLE", "INVALID_JSON")

ATTRIBUTION = ("Price data provided by CoinGecko (https://www.coingecko.com). Mint accounts "
               "from Solana JSON-RPC getMultipleAccounts. Quote from Raydium Trade API "
               "compute/swap-base-in.")
DISCLAIMER = ("Read-only policy check. QuoteFence never constructs, signs or submits a "
              "transaction. 'within_policy' means only the listed explicit checks passed; it is "
              "not a safe-trade judgment, investment advice or a prediction.")
LIMITATIONS = [
    "received_at is the local receipt time recorded by the capturing tool. It bounds fetch "
    "age only; the Raydium quote carries no slot or timestamp, so upstream quote freshness "
    "is not proven.",
    "Bundles are not signed. Copying an old captured response into a fresh wrapper with new "
    "received_at values cannot be detected; this is not proof of authenticity.",
    "The RPC context slot is observed context only, not a timestamp and not proof of chain "
    "liveness.",
    "CoinGecko simple/price is an aggregated reference, not an executable price; the +/-100 bps "
    "band is a policy threshold, not a fair-price determination.",
    "routePlan is treated as untrusted descriptive data: it is ignored, not verified and never "
    "executed.",
    "Only the fixed WSOL->USDC pair, 1 SOL input and 50 bps slippage are supported.",
    "USDC mint/freeze authorities are expected and not rejected; issuer freeze risk is not "
    "assessed.",
]


class _Clock:  # indirection so tests can patch the clock without touching time.time globally
    now = staticmethod(time.time)


# ------------------------------------------------------------------ network

def _build_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(ew._NoRedirect)


def _transport(url: str, data: bytes | None, headers: dict[str, str]) -> bytes:
    """One bounded HTTPS request to a fixed endpoint; no retries, no redirects."""
    if url not in ALLOWED_URLS or not url.startswith("https://"):
        raise ew.ProviderError("HOST_NOT_ALLOWED")
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        with _build_opener().open(req, timeout=ew.TIMEOUT_SECONDS) as resp:
            status, final = resp.status, resp.geturl()
            body = resp.read(ew.MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            exc.close()
        except Exception:
            pass
        if code in (401, 403):
            raise ew.ProviderError("AUTH_REJECTED", http_status=code) from None
        if code == 429:
            raise ew.ProviderError("RATE_LIMITED", http_status=code) from None
        if 300 <= code < 400:
            raise ew.ProviderError("REDIRECT_REFUSED", http_status=code) from None
        raise ew.ProviderError("HTTP_ERROR", http_status=code) from None
    except TimeoutError:
        raise ew.ProviderError("TIMEOUT") from None
    except urllib.error.URLError as exc:
        code = "TIMEOUT" if isinstance(exc.reason, TimeoutError) else "NETWORK_ERROR"
        raise ew.ProviderError(code) from None
    except Exception:
        raise ew.ProviderError("NETWORK_ERROR") from None
    if final != url:
        raise ew.ProviderError("REDIRECT_REFUSED")
    if status != 200:
        raise ew.ProviderError("HTTP_ERROR", http_status=status)
    if len(body) > ew.MAX_BYTES:
        raise ew.ProviderError("RESPONSE_TOO_LARGE")
    return body


def _fetch(name: str) -> Any:
    h = {"Accept": "application/json", "User-Agent": f"quotefence/{VERSION}"}
    if name == "coingecko":
        key = os.environ.get("COINGECKO_DEMO_API_KEY", "").strip()
        if key:
            h["x-cg-demo-api-key"] = key  # CoinGecko only; never logged or captured
        return ew._decode(_transport(CG_URL, None, h))
    if name == "solana":
        h["Content-Type"] = "application/json"
        return ew._decode(_transport(RPC_URL, json.dumps(RPC_REQUEST).encode(), h))
    return ew._decode(_transport(QUOTE_URL, None, h))


def collect_live() -> dict[str, Any]:
    """Exactly three read-only calls, one per provider, no retries."""
    bundle: dict[str, Any] = {"mode": "captured", "observed_at": None,
                              "request": dict(EXPECTED_REQUEST)}
    for name, _p, _a, url, method, _d in PROVIDERS:
        meta: dict[str, Any] = {"method": method, "url": url}
        if name == "solana":
            meta["json_body"] = RPC_REQUEST
        try:
            resp = _fetch(name)
            entry: dict[str, Any] = {"received_at": int(_Clock.now()), "response": resp}
        except ew.ProviderError as exc:
            err = {"code": exc.code}
            if exc.http_status is not None:
                err["http_status"] = exc.http_status
            entry = {"received_at": int(_Clock.now()), "error": err}
        entry["request_meta"] = meta
        bundle[name] = entry
    bundle["observed_at"] = int(_Clock.now())
    return bundle


# --------------------------------------------------------------- validation

def _u64(v: Any) -> int | None:
    """Positive ASCII decimal integer string within u64, no sign/leading zero."""
    if (not isinstance(v, str) or not 0 < len(v) <= 20
            or any(c not in "0123456789" for c in v) or (len(v) > 1 and v[0] == "0")):
        return None
    n = int(v)
    return n if 0 < n <= U64_MAX else None


def _q(d: Decimal, places: int) -> str:
    return str(d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN))


def _request_ok(r: Any) -> bool:
    return (isinstance(r, dict) and set(r) == set(EXPECTED_REQUEST)
            and r["input_mint"] == WSOL and r["output_mint"] == USDC
            and r["input_amount"] == AMOUNT and ew._is_int(r["slippage_bps"])
            and r["slippage_bps"] == SLIPPAGE_BPS)


def _prices(raw: Any, now: int, R: list[str]) -> dict | None:
    if not isinstance(raw, dict):
        R.append("COINGECKO_SCHEMA_INVALID")
        return None
    out: dict[str, Any] = {}
    for cid, label in (("solana", "SOL"), ("usd-coin", "USDC")):
        node = raw.get(cid)
        if not isinstance(node, dict):
            R.append(f"COINGECKO_{label}_MISSING_FIELD")
            continue
        usd, lua = node.get("usd"), node.get("last_updated_at")
        if not ew._is_finite_number(usd) or usd <= 0:
            R.append(f"COINGECKO_{label}_PRICE_INVALID")
            continue
        if not ew._is_plausible_ts(lua):
            R.append(f"COINGECKO_{label}_TIMESTAMP_INVALID")
            continue
        if lua > now + PRICE_FUTURE:
            R.append(f"COINGECKO_{label}_TIMESTAMP_FUTURE")
        elif now - lua > PRICE_MAX_AGE:
            R.append(f"COINGECKO_{label}_PRICE_STALE")
        out[label] = (Decimal(str(usd)), lua)
    return out if len(out) == 2 else None


def _mint_problem(a: Any, dec: int) -> str | None:
    if a is None:
        return "ACCOUNT_NULL"
    if not isinstance(a, dict):
        return "ACCOUNT_INVALID"
    if a.get("owner") != TOKEN_PROGRAM:
        return "OWNER_MISMATCH"
    if a.get("executable") is not False:
        return "EXECUTABLE_INVALID"
    d = a.get("data")
    if not isinstance(d, dict) or d.get("program") != "spl-token":
        return "PROGRAM_MISMATCH"
    p = d.get("parsed")
    if not isinstance(p, dict) or p.get("type") != "mint":
        return "NOT_MINT"
    i = p.get("info")
    if not isinstance(i, dict) or i.get("isInitialized") is not True:
        return "NOT_INITIALIZED"
    x = i.get("decimals")
    if not ew._is_int(x) or x != dec:
        return "DECIMALS_MISMATCH"
    return None  # mint/freeze authorities deliberately not rejected (USDC has both)


def _mints(raw: Any, R: list[str]) -> dict | None:
    if not isinstance(raw, dict) or raw.get("jsonrpc") != "2.0":
        R.append("SOLANA_SCHEMA_INVALID")
        return None
    rid = raw.get("id")
    if not ew._is_int(rid) or rid != 1:
        R.append("SOLANA_ID_MISMATCH")
        return None
    if "error" in raw:
        R.append("SOLANA_RPC_ERROR")  # provider message text deliberately dropped
        return None
    res = raw.get("result")
    ctx = res.get("context") if isinstance(res, dict) else None
    slot = ctx.get("slot") if isinstance(ctx, dict) else None
    if not ew._is_int(slot) or slot < 0:
        R.append("SOLANA_CONTEXT_SLOT_INVALID")
        return None
    val = res.get("value")
    if not isinstance(val, list) or len(val) != 2:
        R.append("SOLANA_ACCOUNT_COUNT_MISMATCH")
        return None
    out: dict[str, Any] = {"context_slot": slot, "commitment": "finalized"}
    for (label, mint, dec), acct in zip(MINTS, val):
        problem = _mint_problem(acct, dec)
        if problem:
            R.append(f"SOLANA_{label}_{problem}")
        out[label.lower()] = {"mint": mint, "expected_decimals": dec,
                              "decimals": dec if problem is None else None,
                              "owner_program": TOKEN_PROGRAM if problem is None else None,
                              "verified": problem is None}
    return out


def _quote(raw: Any, R: list[str]) -> dict | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("data"), dict):
        R.append("QUOTE_SCHEMA_INVALID")
        return None
    if raw.get("success") is not True:
        R.append("QUOTE_NOT_SUCCESS")
        return None
    d = raw["data"]  # routePlan intentionally ignored: untrusted, never executed
    if d.get("swapType") != "BaseIn":
        R.append("QUOTE_SWAP_TYPE_MISMATCH")
    if d.get("inputMint") != WSOL or d.get("outputMint") != USDC:
        R.append("QUOTE_PAIR_MISMATCH")
    if d.get("inputAmount") != AMOUNT:
        R.append("QUOTE_INPUT_AMOUNT_MISMATCH")
    s = d.get("slippageBps")
    if not ew._is_int(s) or s != SLIPPAGE_BPS:
        R.append("QUOTE_SLIPPAGE_MISMATCH")
    out, thr = _u64(d.get("outputAmount")), _u64(d.get("otherAmountThreshold"))
    if out is None or thr is None:
        R.append("QUOTE_AMOUNT_INVALID")
        return None
    min_thr = out * (10000 - SLIPPAGE_BPS) // 10000
    if thr > out:
        R.append("QUOTE_THRESHOLD_ABOVE_OUTPUT")
    elif thr < min_thr:
        R.append("QUOTE_THRESHOLD_SLIPPAGE_EXCESSIVE")
    return {"output": out, "threshold": thr, "min_threshold": min_thr}


# ------------------------------------------------------------------ report

def _next_action(R: list[str]) -> dict[str, str]:
    if not R:
        return {"action": "manual_review",
                "detail": "Explicit checks passed. A human must still review the proposal; "
                          "QuoteFence does not build, sign or submit transactions."}
    if any(not any(m in c for m in REQUOTE_MARKERS) for c in R):
        return {"action": "reject",
                "detail": "Reject this proposal; do not sign or submit. Identity, pair, "
                          "arithmetic or market-consistency checks failed."}
    return {"action": "requote",
            "detail": "Discard this evidence. Obtain fresh evidence with one new --live run "
                      "later; do not loop or retry automatically (stop on 401/403/429)."}


def evaluate(bundle: Any, now: int | None = None) -> dict[str, Any]:
    """Evaluate a bundle. Captured data is judged against `now` or the real clock,
    never against bundle['observed_at']."""
    if not isinstance(bundle, dict):
        raise ew.InputError("top-level input must be a JSON object")
    mode = bundle.get("mode")
    if mode not in ("synthetic", "captured"):
        raise ew.InputError("mode must be 'synthetic' or 'captured'")
    clock = "local system clock" if now is None else "caller-supplied evaluation time"
    if now is None:
        now = int(_Clock.now())
    if not ew._is_plausible_ts(now):
        raise ew.InputError("evaluation time must be plausible integer Unix seconds")

    R: list[str] = []
    if not ew._is_plausible_ts(bundle.get("observed_at")):
        R.append("OBSERVED_AT_INVALID")
    if not _request_ok(bundle.get("request")):
        R.append("REQUEST_MISMATCH")

    sources, responses = [], {}
    for name, P, max_age, url, method, docs in PROVIDERS:
        e = bundle.get(name)
        src: dict[str, Any] = {"provider": name, "endpoint": url, "method": method, "docs": docs,
                               "status": "missing", "error_code": None, "received_at": None,
                               "received_at_iso": None, "receipt_age_seconds": None,
                               "max_receipt_age_seconds": max_age}
        sources.append(src)
        if not isinstance(e, dict) or ("error" not in e and "response" not in e):
            R.append(f"{P}_MISSING")
            continue
        if "error" in e:
            err = e["error"]
            code = err.get("code") if isinstance(err, dict) else None
            code = code if isinstance(code, str) and code in KNOWN_ERRORS else "UNAVAILABLE"
            src.update(status="error", error_code=code)
            R.append(f"{P}_{code}")
            continue
        src["status"] = "ok"
        ra = e.get("received_at")
        if not ew._is_plausible_ts(ra):
            R.append(f"{P}_RECEIPT_MISSING")
        else:
            src.update(received_at=ra, received_at_iso=ew._iso(ra), receipt_age_seconds=now - ra)
            if ra > now + SKEW:
                R.append(f"{P}_RECEIPT_FUTURE")
            elif now - ra > max_age:
                R.append(f"{P}_RECEIPT_STALE")
        responses[name] = e["response"]

    px = _prices(responses["coingecko"], now, R) if "coingecko" in responses else None
    mints = _mints(responses["solana"], R) if "solana" in responses else None
    q = _quote(responses["quote"], R) if "quote" in responses else None

    market = expected = None
    if px:
        (sol, sol_ts), (usdc, usdc_ts) = px["SOL"], px["USDC"]
        expected = sol / usdc  # USDC per 1 SOL; USDC is NOT assumed to be $1
        market = {"sol_usd": str(sol), "usdc_usd": str(usdc),
                  "sol_last_updated_at": sol_ts, "sol_last_updated_at_iso": ew._iso(sol_ts),
                  "sol_price_age_seconds": now - sol_ts,
                  "usdc_last_updated_at": usdc_ts, "usdc_last_updated_at_iso": ew._iso(usdc_ts),
                  "usdc_price_age_seconds": now - usdc_ts,
                  "max_price_age_seconds": PRICE_MAX_AGE,
                  "expected_output_usdc": _q(expected, 6)}
    quote = None
    if q:
        o, t = Decimal(q["output"]).scaleb(-6), Decimal(q["threshold"]).scaleb(-6)
        quote = {"input_amount_raw": AMOUNT, "input_amount_human": "1 SOL",
                 "output_amount_raw": str(q["output"]), "output_usdc": _q(o, 6),
                 "threshold_raw": str(q["threshold"]), "threshold_usdc": _q(t, 6),
                 "min_threshold_raw_at_50bps": str(q["min_threshold"]),
                 "output_deviation_bps": None, "threshold_deviation_bps": None,
                 "max_abs_deviation_bps": int(MAX_DEV_BPS),
                 "route_plan": "ignored (untrusted descriptive data; never executed)"}
        if expected is not None:
            do, dt = (o / expected - 1) * 10000, (t / expected - 1) * 10000
            quote["output_deviation_bps"] = _q(do, 2)
            quote["threshold_deviation_bps"] = _q(dt, 2)
            if abs(do) > MAX_DEV_BPS:
                R.append("QUOTE_OUTPUT_DEVIATION_EXCEEDED")
            if abs(dt) > MAX_DEV_BPS:
                R.append("QUOTE_THRESHOLD_DEVIATION_EXCEEDED")

    R = list(dict.fromkeys(R))
    verdict = "within_policy" if not R else "blocked"
    if verdict == "within_policy":
        note = (f"Quote {quote['output_usdc']} USDC for 1 SOL vs CoinGecko-derived "
                f"{market['expected_output_usdc']} USDC (SOL {market['sol_usd']} / USDC "
                f"{market['usdc_usd']} USD): output {quote['output_deviation_bps']} bps, "
                f"threshold {quote['threshold_usdc']} USDC {quote['threshold_deviation_bps']} "
                f"bps (limit +/-100). Mint decimals 9/6 under Tokenkeg at context slot "
                f"{mints['context_slot']}. Explicit checks only.")
    else:
        note = f"Blocked by {len(R)} failed check(s): {', '.join(R[:4])}" + (
            ", ..." if len(R) > 4 else "") + ". See reason_codes and sources."
    synthetic = mode == "synthetic"
    return {
        "tool": "quotefence", "version": VERSION, "mode": mode,
        "data_label": ("SYNTHETIC DEMO DATA - not real market, chain or quote data"
                       if synthetic else "captured provider responses (unsigned)"),
        "verdict": verdict, "reason_codes": R,
        "checked_at": now, "checked_at_iso": ew._iso(now), "clock": clock,
        "request": dict(EXPECTED_REQUEST),
        "sources": sources, "market": market, "mints": mints, "quote": quote,
        "review_note": note, "next_action": _next_action(R),
        "attribution": ATTRIBUTION, "limitations": LIMITATIONS, "disclaimer": DISCLAIMER,
    }


# --------------------------------------------------------------- demo / CLI

def _mint_acct(dec: int, auth: str | None) -> dict[str, Any]:
    return {"data": {"parsed": {"info": {"decimals": dec, "freezeAuthority": auth,
                                         "isInitialized": True, "mintAuthority": auth,
                                         "supply": "1000000000000"}, "type": "mint"},
                     "program": "spl-token", "space": 82},
            "executable": False, "lamports": 1461600, "owner": TOKEN_PROGRAM,
            "rentEpoch": 0, "space": 82}


def demo_bundle() -> dict[str, Any]:
    """Deterministic SYNTHETIC bundle. Values are invented, not real data."""
    n = DEMO_NOW
    return {
        "mode": "synthetic", "observed_at": n - 3, "request": dict(EXPECTED_REQUEST),
        "coingecko": {"received_at": n - 6, "response": {
            "solana": {"usd": 56.4, "last_updated_at": n - 40},
            "usd-coin": {"usd": 0.9998, "last_updated_at": n - 35}}},
        "solana": {"received_at": n - 5, "response": {
            "jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 123456789}, "value": [
                _mint_acct(9, None), _mint_acct(6, "SYNTHETIC-AUTHORITY-PLACEHOLDER")]}}},
        "quote": {"received_at": n - 4, "response": {"success": True, "data": {
            "swapType": "BaseIn", "inputMint": WSOL, "inputAmount": AMOUNT,
            "outputMint": USDC, "outputAmount": "56629970",
            "otherAmountThreshold": "56346820", "slippageBps": 50, "routePlan": []}}},
    }


def parse_bundle_bytes(raw: bytes) -> Any:
    if len(raw) > ew.MAX_BYTES:
        raise ew.InputError("input exceeds 1 MiB")
    try:
        return ew.strict_loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise ew.InputError("input is not valid strict JSON (NaN/Infinity rejected)") from None


def _read_stdin() -> bytes:
    return sys.stdin.buffer.read(ew.MAX_BYTES + 1)


def _write_new(path: str, obj: Any) -> bool:
    try:
        with open(path, "x", encoding="utf-8") as fh:
            fh.write(json.dumps(obj, indent=2, allow_nan=False) + "\n")
        return True
    except FileExistsError:
        _err("path already exists; refusing to overwrite")
    except OSError:
        _err("could not write file")
    return False


def _err(msg: str) -> None:
    print(json.dumps({"error": msg}), file=sys.stderr)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="quote_guard.py",
        description="QuoteFence: read-only policy guard for a 1 SOL -> USDC Raydium quote. "
                    "Never builds, signs or submits transactions. Not investment advice.",
        epilog="Exit codes: 0 within_policy, 2 usage/input error, 4 blocked. "
               "Price data provided by CoinGecko.")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--demo", action="store_true",
                   help="evaluate built-in SYNTHETIC bundle at a fixed synthetic clock (no network)")
    g.add_argument("--input", metavar="PATH", help="evaluate saved bundle ('-' = stdin), real clock")
    g.add_argument("--live", action="store_true",
                   help="exactly three read-only calls (CoinGecko, Solana RPC, Raydium quote)")
    p.add_argument("--output", metavar="PATH", help="write report to a new file (refuses overwrite)")
    p.add_argument("--capture", metavar="PATH",
                   help="with --live only: save raw responses + receipt times (refuses overwrite)")
    return p


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    parser = _parser()
    if not argv:
        parser.print_help()
        return EXIT_OK
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_OK if exc.code in (0, None) else EXIT_USAGE
    if not (args.demo or args.live or args.input):
        parser.print_help()
        return EXIT_USAGE
    if args.capture and not args.live:
        _err("--capture is only allowed with --live")
        return EXIT_USAGE
    paths = [p for p in (args.output, args.capture) if p]
    if len(paths) == 2 and os.path.abspath(paths[0]) == os.path.abspath(paths[1]):
        _err("--output and --capture must differ")
        return EXIT_USAGE
    if any(os.path.exists(p) for p in paths):
        _err("path already exists; refusing to overwrite")
        return EXIT_USAGE
    try:
        now = None
        if args.demo:
            bundle, now = demo_bundle(), DEMO_NOW
        elif args.input:
            bundle = (parse_bundle_bytes(_read_stdin()) if args.input == "-"
                      else ew.load_bundle_file(Path(args.input)))
        else:
            bundle = collect_live()
            if args.capture and not _write_new(args.capture, bundle):
                return EXIT_USAGE
        report = evaluate(bundle, now)
        if args.output:
            if not _write_new(args.output, report):
                return EXIT_USAGE
        else:
            sys.stdout.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except ew.InputError as exc:
        _err(f"invalid input: {exc}")
        return EXIT_USAGE
    except Exception:
        _err("internal error (details suppressed)")
        return EXIT_USAGE
    return EXIT_OK if report["verdict"] == "within_policy" else EXIT_BLOCKED


if __name__ == "__main__":
    sys.exit(main())
