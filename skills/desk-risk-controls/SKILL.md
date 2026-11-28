---
name: desk-risk-controls
description: "Explains the trading desk's risk report (historical VaR, drawdown, gross and net exposure, concentration) and the thresholds for approving or rejecting an order. Use when sizing an order or deciding a risk approval on the trading desk."
---

# Desk Risk Controls

Use with `risk_report`, `portfolio` and `list_orders` in the `market` sandbox. Quote values exactly as the tools return them.

## Reading the risk report
| Field | Definition | Reading |
|---|---|---|
| `var_95` / `var_95_pct` | Historical 95% VaR: today's positions replayed over the last 60 bars' returns; the loss exceeded on 1 bar in 20 | The "bad normal day" loss |
| `max_drawdown_pct` | Worst fall from the desk's equity peak so far | Pain already taken |
| `gross_exposure_pct` | Sum of long and short market values / equity | How much is at risk at all |
| `net_exposure_pct` | Longs minus shorts / equity | Direction of the bet |
| `largest_position` | The biggest weight | Single-name risk |
| `concentration_hhi` | Sum of squared weights (0 to 1) | Above 0.25: concentrated |

VaR comes from history and understates a crash that history has not seen: in a stressed regime, treat it as a floor.

## Approval thresholds
| Check after the order | Approve | Reject |
|---|---|---|
| VaR | at most 3% of equity | above 3% |
| Drawdown so far | under 10%, or the order reduces risk | above 10% and the order adds risk |
| Single name | at most 25% (hard limit, enforced in code) | above 25% |
| Gross exposure | at most 150% (hard limit) | above 150% |

An order that reduces exposure is approved unless it is wrongly sized or wrongly signed.

## Output format
For each pending order: order id, the two or three numbers that decided it, and `approve_order` or `reject_order` with those numbers in the note.

## Constraints
- Never approve an order you proposed.
- A rejection names the threshold it breaks and the size that would pass.
