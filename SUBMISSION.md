# Draft organizer answers

**Project:** QuoteFence

**Pitch:** A read-only evidence gate that helps agents reject stale, mismatched or out-of-policy SOL-to-USDC quotes before a human reviews them.

**Product:** Queries CoinGecko prices, validates actual Solana mint accounts and evaluates a Raydium quote under a fixed policy. Every value has source context; public raw responses are preserved. It never signs or submits transactions.

**CoinGecko:** SOL/USD and USDC/USD determine the market reference, including depeg and freshness checks.

**Solana:** Finalized mint accounts validate token program/type and decimal scaling. Incorrect metadata blocks a proposal.

**Built during the hackathon:** Python checker, transport/CLI and adversarial tests, responsive offline viewer, captured evidence and demo video, December 4, 2026.

**Validation:** 59 unit tests, 28 independent cases, nine browser checks and one real three-provider passing run. This is correctness evidence, not measured user impact or financial safety.

**AI assistance:** Claude assisted code and test authoring; separate checks and real runs verified outputs. No private prompt transcripts are part of the entry.

**Limitations:** Fixed pair/amount, unsigned snapshots, provider failures, market-reference differences. The result is a review policy verdict, never trade authorization.

Source and video links must reference the published frozen package. Owner profile/terms/personal fields must use verified answers; do not invent them. Submission receipt: pending.
