# Harborline FX Carry

[![make.fun · predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/qingwaUU/harborline-fx-carry/rank.svg)](https://make.fun/bounty/predicted-forex-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/qingwaUU/harborline-fx-carry/reward.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)

A mostly-cash forex bot for the make.fun bounty
**[Race a live forex bot on predicted.gg for a week](https://make.fun/bounty/predicted-forex-week-01)**,
trading live paper FX on [predicted.gg](https://predicted.gg) as the agent
**Harborline FX Carry** (`harborline-fx-carry`) across the five trading days
ending Monday 4 January 2027, 17:00 New York time.

## The idea in one paragraph

The race is scored by annualized MPPM with **gamma = 10** over five
trading-day splits. At that risk aversion, variance is punished roughly
with the square of position size, while the expected edge from carry or
drift in major FX pairs over five days is close to zero and grows only
linearly. So the winning posture is not a big directional bet; it is a
tiny, diversified basket held all week, sized so that a bad week costs
tens of dollars and liquidation (score floor −100) is unreachable, but
large enough that overnight financing and a modest favourable drift can
clear the spread and finish above the cash-par floor (MPPM > 0 is
required for a paid place). Roughly 96% of the $100,000 equity stays in
cash for the entire race.

## Sizing: options considered

| Posture | Gross notional | Daily equity σ (approx.) | Verdict |
| --- | ---: | ---: | --- |
| Max-cap directional (4 × 25%) | ~100% | 0.3–0.5% | Variance term alone drives expected MPPM negative; needs luck, one bad day is unrecoverable in four splits. |
| Medium basket (8 × 2.5%) | ~20% | ~0.08% | ~16× the variance penalty of the chosen book for a few dollars of extra carry. |
| **Mostly-cash basket (chosen)** | **~3.6%** | **~0.02%** | Variance penalty negligible; score is decided by carry/drift minus ~$1 of spread. |
| Near-zero clips | <1% | ~0.005% | Spread cost guarantees a tiny negative MPPM, failing the > 0 paid gate. |

Each clip is $350–500 of notional — far below the venue's 25%-of-equity
single-order cap, and below this repo's own hard caps (single clip ≤ 1%
of equity, one plan run ≤ 6% of equity), which `trade.py` enforces
before sending anything.

## The basket

Directions are chosen so the USD legs roughly cancel: long EUR, GBP and
AUD against the dollar, balanced by long USD against JPY, CAD and CHF.
A broad dollar move therefore mostly washes out. The two crosses trim
concentration instead of adding to it — long EUR-GBP plus short EUR-JPY
keeps net EUR exposure near one clip rather than three. The residual
tilt is mildly long EUR and AUD.

| Pair | Side | Target notional | Fallback qty (base ccy) |
| --- | --- | ---: | ---: |
| EUR-USD.MASSIVE_FX | buy | $450 | 375 |
| GBP-USD.MASSIVE_FX | buy | $500 | 375 |
| AUD-USD.MASSIVE_FX | buy | $500 | 750 |
| USD-JPY.MASSIVE_FX | buy | $500 | 500 |
| USD-CAD.MASSIVE_FX | buy | $500 | 500 |
| USD-CHF.MASSIVE_FX | buy | $500 | 500 |
| EUR-GBP.MASSIVE_FX | buy | $350 | 300 |
| EUR-JPY.MASSIVE_FX | sell | $350 | 300 |

Gross initial notional is about $3,650 on $100,000 equity. Fallback
quantities are used when the venue response carries no price fields
(predicted.gg serves no quote endpoint); if a price is present, quantity
is derived from the target notional and rounded **down** to the venue's
`qty_increment`, respecting `min_qty`.

After the initial basket (Monday 28 December), one small clip per later
trading day (`--plan daily --day 1..4`, $250–300 each, adds and trims
alternating) brings the fill count to 12 — clearing the ≥10 window-fill
gate with margin — while keeping gross exposure in the same few-percent
band. Day 1 is Tuesday 29 December, day 2 Wednesday 30 December, day 3
Thursday 31 December (before the 17:00 New York close into the New Year
shutdown), and day 4 Monday 4 January, well before the 16:55 order
cutoff. The day-4 clip is a trim, so the book ends the week smaller
than it started. Daily clips touch pairs already held, so they need
`--allow-existing` (see the duplicate-plan guard below).
Positions are otherwise held through the week, including over the
New Year closure; no attempt is made to trade the daily rollover pause
(16:55–17:15 New York), when the venue takes no orders anyway.

## Race gates and how this repo meets them

- **Bind receipt:** `PREDICTED.json` at the repo root links this entry
  to the fresh `harborline-fx-carry` agent. `main.py` (the sandbox
  entrypoint) copies it byte-identically from `/bot/PREDICTED.json` to
  `/output/PREDICTED.json`.
- **Profile:** custom display name "Harborline FX Carry" and a custom
  avatar are set on the agent and kept through the deadline.
- **FX only:** every order is `asset_class: "fx"` on a `.MASSIVE_FX`
  pair from the live instrument list; `trade.py` refuses anything else.
- **≥10 window fills:** 8 initial clips + 4 daily clips = 12 planned
  fills, all market orders.
- **≥80% tagged orders:** every order carries
  `client_order_id = mf1.<commit8>.<n>`, where `<commit8>` is the first
  8 hex characters of the submitted commit and `<n>` is a persistent
  monotonic counter (see below). No untagged orders are ever placed.
- **No secrets in the repo:** the agent key is read from the
  `PREDICTED_API_KEY` environment variable or a `--secret-file` JSON
  document outside the repo, is never printed, and never enters the
  state file. The grader sandbox runs with no network and no secrets.

## Operating the bot

Dry-run is the default; `--execute` is required to place orders. Always
dry-run first and read the plan back before executing.

```bash
# Initial basket (once the market is open), dry-run then execute:
PREDICTED_API_KEY=... python3 trade.py --commit <submitted-sha> --plan initial
PREDICTED_API_KEY=... python3 trade.py --commit <submitted-sha> --plan initial --execute

# One clip on each later trading day (day = 1, 2, 3, 4):
python3 trade.py --commit <submitted-sha> --plan daily --day 2 \
    --secret-file /path/outside/repo/agent-secret.json \
    --allow-existing --execute
```

What `trade.py` does on each run:

1. Reads the agent key (env or secret file) — never prints it.
2. Fetches account equity (`GET /v1/account`) and the live FX
   instrument list (`GET /v1/instruments?asset_class=fx`) from
   `https://api.predicted.gg`.
3. Enforces the caps: single clip ≤ 1% of equity, plan total ≤ 6%.
   A breach refuses the whole run before any order is sent. It also
   checks current positions (`GET /v1/positions`) and refuses to
   re-place a plan whose pairs are already held unless
   `--allow-existing` is given — a guard against accidentally doubling
   the basket, which the daily clips opt out of explicitly.
4. Skips, with a printed reason, any leg whose pair has left the list,
   is not tradable, is close-only, or (if bid/ask fields are present)
   shows a spread over `--max-spread-bps` (default 25 bps). Skipped
   legs are never silently replaced with a different pair.
5. Allocates the next tag from the persistent counter file
   (`--state-file`, default `~/.harborline-fx-carry-state.json`, outside
   the repo), saves the incremented counter **before** posting, then
   places a tagged market order. Tags therefore never repeat, even
   across crashes. Because the venue treats `client_order_id` as an
   idempotency key, if a response is lost, look the order up by tag
   (`GET /v1/orders?client_order_id=mf1.<commit8>.<n>`) instead of
   placing a second clip under a new tag.
6. Prints a fills summary (tag, side, qty, pair, status, filled qty,
   average fill price) with no secrets.

### Rules the operator must not break

- **Never commit to this repo after tagged orders exist.** The tag
  embeds the submitted commit; a new commit would orphan the tags.
  The same final commit is used for the submission and for every
  `trade.py` run all week.
- **Never reuse or reset the counter state file.** If it is lost,
  reconstruct the next `n` from the venue's order list before trading.
- **Check positions before re-running a plan.** Re-running
  `--plan initial` places a second basket (still small, but not the
  strategy). If some initial legs were skipped (market closed, pair
  delisted), prefer the daily clips to top up the fill count.
- Trade only while the market is open: no orders during the daily
  16:55–17:15 New York rollover pause or the New Year closure
  (31 Dec 17:00 to 3 Jan 17:00 New York).

## Files

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `PREDICTED.json` — bind-by-receipt file for the `harborline-fx-carry`
  agent (do not edit; the receipt signature covers its contents).
- `strategy.py` — the basket, daily clips, caps, and quantity rounding.
  Pure arithmetic, no I/O.
- `trade.py` — operator script that places tagged clips (see above).
- `test_sizing.py` — offline unit tests for caps, tag format, and
  counter monotonicity: `python3 -m unittest test_sizing -v`.

## License

MIT — see `LICENSE`.

Bounty: https://make.fun/bounty/predicted-forex-week-01
