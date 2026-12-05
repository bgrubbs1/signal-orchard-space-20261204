# QuoteFence

**A read-only evidence gate an agent can call before reviewing a Solana swap proposal.** It compares a Raydium quote against CoinGecko market prices and actual Solana mint accounts, then returns a policy verdict, refusal reasons and source evidence.

It never constructs, signs or sends a transaction. `within_policy` means only that the explicit checks passed at the recorded time, not that a trade is safe. No wallet, deposit, subscription or external AI model is needed.

## Run

Python 3.12+, standard library only. From this directory in Windows PowerShell:

```powershell
python quote_guard.py --demo
python quote_guard.py --live --capture captured.json --output report.json
Start-Process .\demo\index.html
python -m unittest -v test_evidence_watch test_quote_guard
python verify_independent.py
```

Load `report.json` using **Open report**. The viewer works from `file://`, has no external dependencies or network calls, and labels its synthetic example. Output paths must be new; files are never overwritten.

Agent invocation / replay:

```powershell
python quote_guard.py --input captured.json
Get-Content -Raw captured.json | python quote_guard.py --input -
```

Exit `0`: within policy. Exit `4`: blocked. Exit `2`: invalid command/input. Replays are evaluated against the current clock, so old captures normally block. An agent should inspect `verdict`, `reason_codes` and `next_action` and stop on failure. This tool cannot authorize or execute a trade.

## What it checks

The fixed proposal is **1 SOL → USDC, 50bps quoted slippage**. Exactly three bounded read-only requests run, without automatic retries:

1. **CoinGecko:** SOL/USD and USDC/USD, including update times. Reference output is `SOL_USD / USDC_USD`; USDC is never assumed to equal $1. Both prices must be finite, positive and at most 180 seconds old.
2. **Solana:** finalized `getMultipleAccounts` for the WSOL and USDC mint addresses. Token-program owner, initialized mint type, request order and 9/6 decimals must match. RPC context slot is not a timestamp or proof of liveness.
3. **Raydium:** `/compute/swap-base-in` for the exact pair/amount. Unsigned integer amounts, slippage and minimum-output arithmetic are checked. Both quoted and minimum output must be within ±100bps of the market reference.

Quote receipt age is limited to 30 seconds and mint receipt age to 60 seconds. Local timestamps do not prove upstream freshness or prevent fabricated bundles. Fees and aggregate-market differences may cause legitimate refusals; a refusal is not proof of fraud. Limits and source references appear in each report.

## How CoinGecko and Solana are used

CoinGecko drives reference-price and freshness decisions; removing it prevents a passing verdict. **Price data provided by [CoinGecko](https://www.coingecko.com).** The public endpoint worked without a key in the recorded run. Access is not guaranteed: 401/403/429 and other provider failures block. An optional existing `COINGECKO_DEMO_API_KEY` goes only to CoinGecko and never into captures. There is no paid fallback. See [.env.example](.env.example).

Solana mint accounts validate actual token metadata and decimal scaling. Wrong ownership, null accounts or different decimals block the proposal. Assets: WSOL `So11111111111111111111111111111111111111112` and USDC `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v`. No wallet key is requested.

## Verified evidence

- **59 unit tests passed**, covering transport bounds, errors, redaction, input validation and CLI behavior.
- **28 independently written cases passed:** two consistent fixtures accepted and 26 tampered/stale/mismatched/failed-provider fixtures blocked. These demonstrate correctness, not user impact or competitive rank.
- A real three-provider run returned `within_policy` at **2026-12-05 00:28:00 UTC**. [Report](evidence/live-report.json), [public raw capture](evidence/live-capture.json), [verification](evidence/verification.json). These are historical snapshots, not current executable quotes.
- An [injected low-output fault](evidence/injected-fault-report.json) is explicitly synthetic and blocked. Its report also records the stale capture.
- Nine browser checks passed, including report loading, fault display, 390px mobile layout, no JavaScript errors and no external requests.

The first Python Solana request failed TLS verification because its local issuer chain was incomplete. Windows validated the complete server chain with online revocation checking. That verified public CA chain was supplied to the validation process only; TLS verification remained enabled and machine trust was unchanged. The certificate file is not shipped. On a host with this problem, keep verification enabled and use the platform's supported trusted-CA configuration. Provider failures remain blocked.

## Demo

[48.6-second silent application recording](media/quotefence-demo.mp4): labeled synthetic example → actual captured report → injected fault. The page shows the recorded check time and explains that opening a report does not refresh it.

![Synthetic example](media/01-synthetic.jpg)
![Actual captured result](media/02-captured-live.jpg)
![Injected fault blocked](media/03-blocked-fault.jpg)

## Build and entry state

The quote checker, tests and viewer were built December 4, 2026, extending a same-day data-quality prototype (`evidence_watch.py`). Claude assisted implementation and tests; separate acceptance cases and real executions verified outputs. The official [market-agent reference](https://faint-thicket-5vqq.here.now/recipes/market-agent/) is related context, not copied source. No novelty, user-impact or winning claim is made.

This is a conditional Long Tail AI Agents candidate, not a verified submission or award. Owner account/terms and organizer receipt remain pending. See [STRATEGY.md](STRATEGY.md) and [SUBMISSION.md](SUBMISSION.md).

Docs: [CoinGecko](https://docs.coingecko.com/reference/simple-price), [Solana](https://solana.com/docs/rpc/http/getmultipleaccounts), [Raydium](https://docs.raydium.io/sdk-api/trade-api). MIT license; providers retain their own terms.
