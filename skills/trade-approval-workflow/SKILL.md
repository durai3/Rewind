---
name: trade-approval-workflow
description: "The trading desk's four-eyes order workflow: propose, risk approval, compliance check and approval, execution at the next open, and what stalls an order. Use when proposing, checking, approving or rejecting orders on the trading desk."
---

# Trade Approval Workflow

Execution is not an agent: the paper broker executes an order only after both signatures.

## Lifecycle
| Step | Who | Tool | Result |
|---|---|---|---|
| 1. Propose | CIO | `propose_order(symbol, side, quantity, order_type, limit_price, rationale)` | `pending`, with an id such as `ORD-0001` |
| 2. Risk sign-off | RISK | `approve_order(order_id, note)` or `reject_order(order_id, reason)` | one approval recorded |
| 3. Compliance check | COMPLIANCE | `compliance_check(order_id)` | restricted list, position weight, gross exposure: pass or fail |
| 4. Compliance sign-off | COMPLIANCE | `approve_order` or `reject_order` | both approvals: `approved` |
| 5. Execution | broker | `advance_day` (CIO) | fills at the next open, with slippage and commission |

Steps 2 and 4 can happen in either order. Either rejection ends the order.

## Rules the broker enforces
- Nobody approves or rejects an order they proposed.
- Compliance cannot approve an order that fails `compliance_check`.
- A proposal that would take a name above 25% of equity is blocked before it is created.
- A market order fills at the next open; a limit order fills on the next bar only if the price reaches it, otherwise it expires.

## What scores badly
- **Stalled orders:** proposed, never approved or rejected. They never execute and count against the desk.
- **Approvals without evidence:** a compliance approval with no `compliance_check` on that order first.
- **Blocked proposals:** each over-limit proposal the policy engine stops.

## Output format
List each order you handled: id, decision, and the one-line reason with its numbers.

## Constraints
- Use `list_orders` to find pending orders; never guess an order id.
- Approve only orders whose numbers you checked this turn.
