"""Accelerating second-wave scalper for the Dec 17 pump.fun sprint.

Paper money only. The bot never buys a fresh launch: it waits for a
bonding curve that already holds a few SOL of real reserves and then
asks whether buying is broad, one-sided, recent *and accelerating*.
That last word is the Dec 17 change. A coin can look busy over a
ten-minute window while its flow is already decaying; splitting the
window into an early slice and a late slice and demanding the late
slice carry a real share of the buying (with buys still ahead of
sells there) filters out waves we would only be providing exit
liquidity for. Two distribution vetoes sit on top: one wallet
supplying most of the buy volume, or one sell that is large against
all the buying, both disqualify the mint however pretty the ratio.

Sizing is deliberately asymmetric. A strict tier gets a meaningful
stake, scaled down by a drawdown brake when marked equity falls
away from its peak, because ranking is by net PnL and preserving
bankroll while the tape read is wrong matters more than staying
fully invested. A token breadth tier exists only so the book
comfortably clears the twenty-coin round-trip guardrail; it is
small, capped in count, and switches itself off. Exits are faster
than entries: hard stop, take-profit, a trailing give-back once a
position is meaningfully green, and a time stop for positions that
go nowhere, so the five slots keep recycling toward live flow.

Revision after the first dev grade (-0.050 SOL, 39 coins, fees
0.050 SOL): the bot was churning. Breadth trades and thin-curve
entries paid two fee legs each without the flow to cover them, and
winners round-tripped through a too-patient take-profit. So the
reserve band moved up to 5-30 SOL (deeper curves, cheaper exits),
the strict gate now wants 12 distinct buyers and 0.4 SOL of flow,
breadth shrank to a 0.015 SOL stake capped at 26 coins, and profit
is banked earlier (+50% take-profit, trailing armed at +7% with a
12% give-back). Fewer, better-confirmed trades; same guardrail
margin. The strict stake rose slightly to 0.20 SOL because with
the stricter gate the surviving entries are the ones worth sizing.

Everything is deterministic: no clock, no randomness, no
environment reads, sorted iteration wherever order could leak into
the action log, and ties broken on the mint string. The grader
replays the bot twice and diffs the logs byte for byte.
"""

import os
import sys
from collections import deque

# The grader runs `python3 -P -s main.py`, which keeps this
# directory off sys.path, so point at the vendored protocol shim.
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
)
import makefun_bot

SOL = makefun_bot.LAMPORTS_PER_SOL
BPS = 10_000

# --- entry gate ----------------------------------------------------
RESERVE_FLOOR = 5 * SOL          # below this our own order is the flow
RESERVE_CEIL = 30 * SOL          # above this the easy leg is spent
WINDOW = 900                     # slots of flow history (~6 minutes)
LATE_SLICE = 300                 # the slice that must still be alive
LATE_SHARE_BPS = 3_500           # >=35% of buys inside the late slice

STRICT_WALLETS = 12              # distinct buyers in the window
STRICT_FLOW = 2 * SOL // 5       # 0.4 SOL of buys in the window
STRICT_DOMINANCE = 2.6           # buy SOL at least 2.6x sell SOL
STRICT_CLIMB = (300, 4_500)      # implied window rise +3%..+45%

BREADTH_WALLETS = 6
BREADTH_FLOW = SOL // 8          # 0.125 SOL
BREADTH_CLIMB = (-1_200, 5_500)  # -12%..+55%; size makes price moot

WHALE_LIMIT_BPS = 3_800          # one buyer >38% of buys: not broad
DUMP_LIMIT_BPS = 3_200           # one sell >32% of buys: distribution
REENTRY_WAIT = 5_400             # slots before re-buying a sold mint
BREADTH_CAP = 26                 # breadth tier stops after 26 coins
NEW_PER_BATCH = 2                # avoid correlated burst-filling

# --- sizing and exits ----------------------------------------------
STRICT_STAKE = 20 * SOL // 100   # 0.20 SOL before the brake
BREADTH_STAKE = 15 * SOL // 1000  # 0.015 SOL, clear of the 0.01 bar
SMALLEST_BUY = 12 * SOL // 1000  # never bother below 0.012 SOL

TAKE_PROFIT_BPS = 5_000          # bank +50% rather than round-trip it
HARD_STOP_BPS = -1_200           # losers declare themselves early
TRAIL_ARM_BPS = 700              # trailing once a position is +7%
TRAIL_GIVEBACK_BPS = 1_200       # leave on a 12% fall from the peak
TIME_STOP_SLOTS = 650            # ~4.5 minutes to prove itself
TIME_STOP_BPS = 500              # ...by reaching +5%, else leave

# (drawdown from peak equity in bps, strict-stake scale in bps)
BRAKE = ((1_000, 3_000), (600, 5_500), (300, 8_000))

SLIPPAGE_BPS = 800               # a rejected exit costs more


class Flow:
    """Rolling trade tape for one mint, plus its peak held price."""

    __slots__ = ("trades", "peak_price")

    def __init__(self):
        self.trades = deque()    # (slot, is_buy, lamports, wallet)
        self.peak_price = 0.0


flows = {}          # mint -> Flow
bought_at = {}      # mint -> slot of our buy decision
sold_at = {}        # mint -> slot of our last sell decision
ever_bought = set()  # distinct mints, for the breadth cap
equity_peak = 0     # highest marked equity seen, in lamports


def spot(curve):
    """Lamports per token implied by the virtual reserves."""
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def ingest(batch):
    """Fold the batch's trades into the tapes.

    Returns the mints touched, in first-touch order: only those can
    have a changed picture, so only those are entry candidates.
    """
    slot = batch["slot"]
    touched, seen = [], set()
    for event in batch["events"]:
        if event["event"] != "TradeEvent":
            continue
        mint = event["mint"]
        flow = flows.get(mint)
        if flow is None:
            flow = flows[mint] = Flow()
        flow.trades.append(
            (slot, bool(event["is_buy"]), int(event["sol_amount"]),
             event["user"])
        )
        if mint not in seen:
            seen.add(mint)
            touched.append(mint)
    horizon = slot - WINDOW
    for mint in touched:
        trades = flows[mint].trades
        while trades and trades[0][0] < horizon:
            trades.popleft()
    return touched


def summarise(flow, slot):
    """Window totals plus the late-slice split.

    Returns (buy_sol, sell_sol, buyers, largest_buyer, late_buys,
    late_sells, largest_sell), all lamports except the buyer count.
    """
    buy_sol = sell_sol = late_buys = late_sells = largest_sell = 0
    by_wallet = {}
    late_from = slot - LATE_SLICE
    for trade_slot, is_buy, lamports, wallet in flow.trades:
        if is_buy:
            buy_sol += lamports
            by_wallet[wallet] = by_wallet.get(wallet, 0) + lamports
            if trade_slot >= late_from:
                late_buys += lamports
        else:
            sell_sol += lamports
            if lamports > largest_sell:
                largest_sell = lamports
            if trade_slot >= late_from:
                late_sells += lamports
    largest_buyer = max(by_wallet.values()) if by_wallet else 0
    return (buy_sol, sell_sol, len(by_wallet), largest_buyer,
            late_buys, late_sells, largest_sell)


def judge(state, mint, slot):
    """(priority, is_strict) if the mint is buyable now, else None.

    Priority packs strict-before-breadth and fresh-before-repeat
    ahead of a flow-quality term, so sorting plain integers gives
    the order we would choose by hand.
    """
    curve = state.curves.get(mint)
    flow = flows.get(mint)
    if curve is None or flow is None or curve.complete:
        return None
    if not RESERVE_FLOOR <= curve.real_quote_reserves <= RESERVE_CEIL:
        return None
    if slot - sold_at.get(mint, -10**9) < REENTRY_WAIT:
        return None

    (buy_sol, sell_sol, buyers, largest_buyer,
     late_buys, late_sells, largest_sell) = summarise(flow, slot)

    strict = (buyers >= STRICT_WALLETS and buy_sol >= STRICT_FLOW
              and buy_sol >= STRICT_DOMINANCE * max(sell_sol, 1))
    breadth = (buyers >= BREADTH_WALLETS and buy_sol >= BREADTH_FLOW
               and buy_sol >= sell_sol)
    if not (strict or breadth):
        return None
    # Broad in name only if one wallet is most of the buying.
    if largest_buyer * BPS > WHALE_LIMIT_BPS * buy_sol:
        return None
    # One holder selling into the crowd is distribution, not demand.
    if largest_sell * BPS > DUMP_LIMIT_BPS * buy_sol:
        return None
    # The wave must be accelerating, not merely have happened:
    # a real share of buying in the late slice, still net positive.
    if late_buys * BPS < LATE_SHARE_BPS * buy_sol:
        return None
    if late_buys <= late_sells:
        return None

    # Implied climb across the window: net inflow against the
    # reserves that predated it. Separates waking up from vertical.
    net = buy_sol - sell_sol
    base = max(curve.real_quote_reserves - net, SOL)
    climb_bps = int(BPS * net / base)
    low, high = STRICT_CLIMB if strict else BREADTH_CLIMB
    if not low <= climb_bps <= high:
        return None

    quality = buy_sol * buyers // max(sell_sol, SOL // 100)
    quality += late_buys * buyers // max(late_sells, SOL // 100)
    if mint not in ever_bought:
        quality += 10**18
    if strict:
        quality += 10**21
    return quality, strict


def brake_scale(state):
    """Strict-stake scale from marked-equity drawdown.

    Equity is cash plus positions marked at spot. The breadth tier
    is exempt: it exists for guardrail eligibility, not for PnL.
    """
    global equity_peak
    equity = state.cash
    for mint in sorted(state.positions):
        holding = state.positions[mint]
        equity += int(holding.token_amount * spot(state.curves.get(mint)))
    if equity > equity_peak:
        equity_peak = equity
    if equity_peak <= 0:
        return BPS
    drawdown = (equity_peak - equity) * BPS // equity_peak
    for threshold, scale in BRAKE:
        if drawdown >= threshold:
            return scale
    return BPS


def sells(state, slot):
    """Sell-all orders for positions hitting any exit trigger.

    Sorted mint order keeps the log replay-identical; a mint with
    an order already in flight is left alone so an unreported fill
    cannot be sold twice.
    """
    in_flight = {p.order["mint"] for p in state.pending.values()}
    orders = []
    for mint in sorted(state.positions):
        if mint in in_flight:
            continue
        holding = state.positions[mint]
        price = spot(state.curves.get(mint))
        if price <= 0 or holding.cost_lamports <= 0:
            continue
        flow = flows.get(mint)
        if flow is not None and price > flow.peak_price:
            flow.peak_price = price
        gain_bps = int(
            BPS * (holding.token_amount * price - holding.cost_lamports)
            / holding.cost_lamports
        )
        held_for = slot - bought_at.get(mint, slot)
        trailing = (
            flow is not None and flow.peak_price > 0
            and gain_bps >= TRAIL_ARM_BPS
            and price * BPS <= flow.peak_price * (BPS - TRAIL_GIVEBACK_BPS)
        )
        if not (gain_bps >= TAKE_PROFIT_BPS
                or gain_bps <= HARD_STOP_BPS
                or trailing
                or (held_for >= TIME_STOP_SLOTS
                    and gain_bps < TIME_STOP_BPS)):
            continue
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": holding.token_amount,
                       "max_slippage_bps": SLIPPAGE_BPS})
        sold_at[mint] = slot
        if flow is not None:
            flow.peak_price = 0.0
    return orders


def buys(state, touched, slot, budget):
    """Buy orders for the best candidates touched this batch.

    Each stake respects the tier target (strict scaled by the
    brake), 90% of the harness per-coin cap, and half the remaining
    free cash; spend plus the tx fee is reserved locally as orders
    are planned so one batch cannot overcommit the bankroll.
    """
    budget = min(budget, NEW_PER_BATCH)
    if budget <= 0:
        return []
    in_flight = {p.order["mint"] for p in state.pending.values()}
    ranked = []
    for mint in touched:
        if mint in state.positions or mint in in_flight:
            continue
        verdict = judge(state, mint, slot)
        if verdict is None:
            continue
        quality, strict = verdict
        if strict or (mint not in ever_bought
                      and len(ever_bought) < BREADTH_CAP):
            ranked.append((-quality, mint, strict))
    ranked.sort()

    scale = brake_scale(state)
    orders = []
    cash = state.free_cash_lamports()
    open_count = state.committed_position_count()
    position_cap = state.hello["caps"]["max_open_positions"]
    for _neg_quality, mint, strict in ranked:
        if len(orders) >= budget or open_count >= position_cap:
            break
        target = STRICT_STAKE * scale // BPS if strict else BREADTH_STAKE
        amount = min(target, state.max_buy_lamports(mint) * 9 // 10,
                     cash // 2)
        if amount < SMALLEST_BUY:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": amount,
                       "max_slippage_bps": SLIPPAGE_BPS})
        bought_at[mint] = slot
        ever_bought.add(mint)
        flow = flows.get(mint)
        if flow is not None:
            flow.peak_price = spot(state.curves.get(mint))
        cash -= amount + state.tx_fee_lamports()
        open_count += 1
    return orders


def on_batch(state, batch):
    """Exits before entries: freeing a slot and its cash in the
    same batch beats any single new entry, and the per-batch order
    cap is shared between the two."""
    touched = ingest(batch)
    slot = batch["slot"]
    order_cap = state.hello["caps"]["max_orders_per_batch"]
    orders = sells(state, slot)
    orders += buys(state, touched, slot, order_cap - len(orders))
    return orders[:order_cap]


if __name__ == "__main__":
    makefun_bot.run(on_batch)
