# Signal Orchard

An original offline space-exploration game: chart three signals across five abandoned orbital sites. Every journey spends fuel. The map, resource display and discovery log show the expedition as it unfolds.

## Play

Open `game/index.html` in desktop Chrome. Click a station, then Scan station. Keyboard: 1–5 travel, S scans, R restarts. Three distinct discoveries complete the expedition. No account or network access is needed to play.

## Build the organizer dossier

Requires Node.js 22.18 or later. On Windows, `node main.ts` writes `out/game/`, `out/screenshots/` and `out/dossier.json`. The grader defaults to `/output` on Linux. Set `MAKEFUN_OUTPUT_DIR` to choose a local output directory.

PowerShell example:

```powershell
$env:MAKEFUN_OUTPUT_DIR = Join-Path (Get-Location) 'out'
node main.ts
```

`vendor/makefun-game.ts` is unchanged from the official competition kit. Its license is in `vendor/LICENSE`. The game source is MIT licensed. The three screenshots are real browser renders of this game's start, first discovery and completed expedition.

## Verification and status

27 independent offline Chrome behavior checks passed on December 4, 2026. The official vendored dossier builder completed; two consecutive builds produced identical dossier bytes. These checks establish local behavior and packaging only, not organizer acceptance, comparative quality or a prize. No submission has been made.

AI assistance: the game was built with Claude, coordinated locally; generated code was independently exercised in Chrome. Build-session provenance and account eligibility must be resolved before submission. This package contains source and screenshots only, not private session logs.
