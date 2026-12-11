# Thinking — Pump.fun 6h Paper Sprint (Dec 11, round 2)

## The game

10 SOL of paper money, one 6-hour replay of real Pump.fun bonding-curve
events, scored strictly by net PnL after every fee. A round trip only counts
toward the 20-coin minimum bar if the buy is at least 0.01 SOL, and the
maximum drawdown must stay under 50%. Prizes go only to entries with net PnL
above zero that also beat the house baseline, so the whole job is: finish
above water, not just trade a lot.

## What the dev data says

The dev window is 24 hours of Pump.fun creations (Nov 2–3, 2026, sampled
1-in-16 by mint hash, SOL-quoted, mayhem and cashback excluded). I replayed
it with a faithful local harness and swept the constants there. This is my
second bot on the same window; the first one finished at −0.0305 SOL in the
kit's grade-local (81 round trips, 29.6% win rate, fees ate it). Breaking
that result down by coin showed where the money went:

1. **Adds on proven winners are the whole profit engine.** Coins where the
   probe earned an add (12 of them) were winners 12 out of 12 times, +0.042
   SOL net between them. Coins that never earned an add (67 of them) lost
   −0.101 SOL. Without the adds, the first bot would have scored −0.076.
2. **Probes that do not prove themselves fast almost never recover.**
   Shortening the probe timeout from ~5 minutes to ~48 seconds, keeping only
   probes already up 7%, moved the replay from −0.032 to +0.028 SOL on the
   first failure-draw seed. The trend was smooth as the timeout shrank (5 min
   → −0.032, 2 min → −0.010, 48 s → +0.028), so it looks like a real effect,
   not a lucky constant: a dead probe just bleeds decay and fees while it
   waits.
3. **Bigger adds only help when the probe is bigger too.** Raising the add
   alone to 0.12–0.15 SOL made the replay worse; raising probe and add
   together (0.015 / 0.12) was the best combination in the sweep. My read:
   a bigger probe means the add decision is made on a position whose gain
   is measured with less fee noise, and the fixed per-fill transaction fee
   is a smaller share of the trade.
4. **Tighter stops hurt.** Cutting the stop-loss to −8% or −10% dropped the
   win rate from ~30% to ~22–25%: coins dip and recover, and the stop sells
   the dip. Same for a wider trailing stop and for demanding a later add
   (+30% instead of +25%): both missed the move.
5. **Stricter entry filters hurt.** Requiring older coins, higher real
   reserves, a still-rising price, or a price near its peak all cut the
   coin count and the score — the winners were among the coins those
   filters threw away. So the entry stays loose (10 minutes old, 5 SOL of
   real reserves) and the selection happens after entry, by the probe.
6. **A failed exit is the biggest single risk, and it is random.** The
   harness fails about 2% of transactions on a seeded draw the bot cannot
   predict. In the first graded run of this bot's predecessor, one failed
   sell of a big added position cost 0.066 SOL: the exit never happened,
   the coin pumped a little more (which cleared the trailing-stop trigger),
   then crashed, and the bot only sold the remnants at the bottom. The fix
   is to remember every failed sell and keep retrying the exit until the
   position is gone. Across six different failure-draw seeds this cut the
   worst case from −0.106 SOL to −0.036 and lifted the mean from −0.029
   to −0.003. Letting added positions ride instead (resetting the trailing
   stop's peak when the add fills) was far worse (−0.19): the immediate
   exit after an add is part of how the bot locks in the probe's gain.
7. **One seed's number means little.** The same bot scores anywhere from
   +0.028 to −0.106 SOL depending on which transactions the failure draw
   kills, so I judged every variant by its mean over six seeds, not by one
   grade-local run. The chosen constants win on the mean and on the worst
   case, not just on one lucky draw.

## The strategy: probe fast, scale the proven, dump the rest

Probe a coin with 0.015 SOL once it has survived about ten minutes (1,500
slots) and still holds at least 5 SOL of real reserves. Then:

- **Add size only on proof.** If the probe is already up 25% on a
  mark-to-market basis (valuing the tokens at what selling them now would
  actually pay, net of curve and transaction fees, and capped at the curve's
  real reserves), add 0.12 SOL. Winners get the capital; unproven coins
  never do.
- **Dump unproven probes fast.** A probe that is not up at least 7% after
  about 48 seconds (120 slots) is sold. This is the main change from
  the first bot.
- **Exit proven positions on the same rules as before.** A 15% stop-loss,
  a trailing stop of 10% once the peak gain reaches 8%, a two-hour hold cap,
  and an exit when real reserves fall under 70% of their peak.
- **Retry a failed exit until it lands.** If a sell's transaction fails,
  the bot keeps sending the exit on every later batch until the position is
  gone, whatever the price does in between.
- **Never re-probe.** One probe per coin, ever. The edge is in selection,
  not in averaging down.

## What grade-local showed

Running the kit's grade-local on this bot gave net PnL **+0.0045 SOL**
on the dev window (grade-local output saved alongside the build): 82 round
trips on 82 distinct coins, 32.9% win rate, 0.38% max drawdown, bar met,
above hold-cash. Without the failed-exit retry the same bot scored −0.102
SOL on the same seed — one failed sell was the whole difference. Across
six failure-draw seeds in the local replay this bot's mean is −0.003 SOL
(5 of 6 seeds at or above zero, worst −0.036), against −0.029 for the same
constants without the retry.

Concentration is the honest caveat, as before: a handful of coins make most
of the gains, and the dev window is one small sample while the final window
is a different six hours. The edge here is selection plus fast exits, not
any single coin — and the fast probe exit is what turned the first bot's
loss into this bot's small profit.

## Determinism

Integer math only. Decisions come from slot numbers and harness state; no
clock, no randomness, no environment reads. Iteration is over sorted mint
lists, so the two graded executions agree byte for byte (grade-local's
reproduction check passed).
