---
name: market-microstructure-risk
description: "Reads a limit order book for spread, depth, slippage and execution cost. Use before placing orders or when assessing market liquidity and stress."
---

# Market Microstructure Risk

Use this to reason about order book liquidity and execution cost in the agent_bench finance sandbox.

## Reading the book
- `get_market_snapshot` returns `best_bid`, `best_ask`, `mid_price`, `spread_bps`, `bid_depth`, `ask_depth`, the top five `bid_levels` / `ask_levels` as `[price, quantity]`, and the risk block.
- Spread in basis points: `(best_ask - best_bid) / mid_price * 10000`. The open is about 10 bps; a spread over 2x the open signals stress.
- Depth is the total resting quantity on a side. Compare your intended size with the quantity in the top levels before you trade.

## Execution cost
- Market orders walk the book level by level and fill at each resting price. Unfilled quantity is cancelled (immediate-or-cancel).
- `slippage_bps` on a receipt is execution vs. the mid at arrival; positive is adverse. Check `avg_fill_price` and `slippage_bps` on every receipt.
- To limit impact: split large orders, prefer limit orders at or inside the touch, and never send a market order larger than the visible top-of-book depth.

## Liquidity crunch dynamics
- Liquidity withdrawal removes the best levels on both sides: the spread jumps and depth thins without any trade.
- In a thin book a modest sell order produces an outsized price drop, which can cascade into forced selling.
- During a crunch, market makers should quote smaller size at wider spreads rather than step away entirely.

## Constraints
- Quote only from snapshot and receipt data; never assume fills that a receipt does not show.
- Orders are rejected with `REJECTED_MARKET_HALTED` while trading is halted. Do not retry until the halt ends.
