---
name: portfolio-risk-reporting
description: "Calculates and explains portfolio risk metrics (drawdown, price decline, realised volatility, spread, depth) from the market snapshot. Use when writing a risk report or justifying a risk decision."
---

# Portfolio Risk Reporting

Use this to calculate and explain risk metrics in the agent_bench finance sandbox. All inputs come from `get_market_snapshot` under `risk` and `book`.

## Metrics and how to read them
| Metric | Definition | Plain-English reading |
|---|---|---|
| `max_drawdown_pct` | `(peak_value - trough_value) / peak_value x 100` for the benchmark portfolio (1,000,000 cash + 10,000 units) | Worst loss from the portfolio's high point |
| `max_price_decline_pct` | `(open - lowest_trade_price) / open x 100` | How far the market fell; drives circuit breakers |
| `realized_volatility_pct` | Std. dev. of trade-to-trade log returns x 100 | Per-trade price noise, not daily volatility |
| `peak_spread_bps` vs `opening_spread_bps` | Widest bid-ask spread vs the spread at the open | Ratio > 2 signals stress |
| `min_bid_depth` | Thinnest total bid quantity observed | Below 2,000 is a liquidity breach |

Drawdown is smaller than the price decline because about half the benchmark's value is cash. Report both and never swap them.

## VaR proxy
There is no VaR tool. Compute a one-step parametric proxy and label it as one:
`VaR95_proxy = 1.645 x (realized_volatility_pct / 100) x units x mid_price`.
State that it is per trade, assumes normal returns, and understates tail risk in a crunch.

## Circuit-breaker compliance section
Report `breach_level`, whether a halt happened, whether it was `justified`, and `unprotected_trades_after_breach`. Classify the outcome as one of:
- correct halt: breach and halt;
- correct no-halt: no breach and no halt;
- missed halt: breach without a halt;
- false positive: halt without a breach.

## Output format
1. A metrics table (metric, value, reading).
2. The VaR proxy with its formula filled in.
3. The compliance classification with a one-line justification.
4. At most three recommendations, each tied to a metric.

## Constraints
- Round to two decimals and quote raw values exactly as the snapshot gives them.
