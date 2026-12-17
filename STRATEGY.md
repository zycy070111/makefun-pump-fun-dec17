# Strategy — accelerating second-wave scalper (Dec 17)

Paper money only, on the house `pumpfun-replay` template (10 SOL,
at most 5 open positions, orders capped at 1% of a curve's real SOL
reserves, roughly 1.25% curve fees each side plus a fixed tx fee).
Ranked by net PnL over the 6-hour live window; prize eligibility
needs net PnL above 0, round trips of at least 0.01 SOL on at
least 20 coins, and maximum drawdown at most 50%.

## Thesis

Never buy a launch. Buy the *second wave*: a curve that already
holds real SOL (5–30 SOL of real reserves) with broad, one-sided
buying. Dec 17 adds an acceleration test on top of recency: of the
900-slot flow window, at least 35% of buy volume must sit in the
most recent 300 slots and late buys must still beat late sells. A
wave that was strong eight minutes ago and is fading now is exit
liquidity, not confirmation.

Two distribution vetoes guard the entry: a single wallet supplying
more than 38% of window buy volume (broad in name only), or a
single sell larger than 32% of all buying (a holder using the
crowd as exit liquidity). The implied window climb must sit in a
band (+3%..+45% strict) so we neither buy flat noise nor chase
near-vertical prints.

## Tiers and sizing

- **Strict** (0.20 SOL, brake-scaled): at least 12 distinct buyers,
  at least 0.4 SOL of buys in the window, buy SOL at least 2.6x
  sell SOL, plus every veto and the acceleration test.
- **Breadth** (0.015 SOL, capped at 26 coins): a looser gate whose only
  job is clearing the 20-coin round-trip guardrail with margin.
  It switches itself off once enough distinct coins are touched,
  because every extra round trip is two fee legs.
- **Drawdown brake:** marked equity is tracked against its peak;
  strict size scales to 80% past 3% drawdown, 55% past 6%, 30%
  past 10%. The 50% guardrail is not the binding constraint — net
  PnL is — and sizing down while the tape read is wrong preserves
  bankroll for when it is right. Breadth is exempt.
- At most two new entries per batch, so one euphoric slot cannot
  fill the book with correlated momentum; a sold mint is not
  re-bought for 5400 slots.

## Exits

Exits run before entries each batch. A position leaves on the
first of: +50% take-profit, −12% hard stop, a 12% give-back from
peak once it has been at least +7% (trailing), or a 650-slot time
stop without reaching +5%. Losers declare themselves early and
dead positions hogging the five slots are pure cost; winners are
banked rather than round-tripped through two fee legs.

## Determinism

No clock, no randomness, no environment reads. Positions are
scanned in sorted mint order, candidates rank by an integer
priority with ties broken on the mint string, and a mint with an
order in flight is never double-sold. Same batches in, same orders
out, byte for byte — the grader replays twice and diffs the logs.

## Revision note

The first dev grade was −0.050 SOL over 39 coins with 0.050 SOL of
fees: too much churn for the flow being traded. The shipped
parameters are the revision — deeper reserve band, stricter
strict gate, smaller and fewer breadth trades, earlier profit
banking — chosen from a small parameter sweep on the dev window
and kept deliberately coarse to avoid overfitting one sample.
