# Quiet Momentum

Deterministic paper-trading bot for a 6-hour pump.fun bonding-curve replay
(10 SOL paper capital, ranked by net PnL after fees).

## Run it

```sh
python3 -P -s main.py
```

The bot speaks NDJSON over stdin/stdout: one `hello` message, then one
`batch` message per slot batch (each carrying trade/create/complete events
with mint, slot and reserve fields), and it replies to every batch with
exactly one `orders` message echoing the batch `seq`. A `done` message ends
the run. Python 3.13 standard library only; no network, no randomness, no
clock reads — two runs on the same input produce byte-identical orders.

## Strategy

Most new coins die and fees are 1.25% per side plus a priority fee, so the
bot trades rarely and only with evidence:

- Entry: a coin needs at least 2.5 SOL of real reserve, a price gain of
  12–90% over the last ~300 slots, at least six recent trades, and decayed
  buy flow at least 1.6x sell flow. Stake is 0.35 SOL, capped at 0.9% of
  the coin's real reserve (the harness order cap is 1%) and by free cash.
  At most five positions are open at once, and a mint that was just exited
  is on cooldown.
- Exit: take profit at +14% position value, a trailing stop that arms at
  +6% and sells on a 5% fall from the peak, a hard stop at -8%, a time stop
  after ~2400 slots if the trade has not worked, and an immediate exit if
  the bonding curve completes.
- Profit lock: once peak net PnL reaches +1.2 SOL, giving back 35% of that
  peak flattens everything and stops new entries, so a good window is not
  handed back. A session loss stop at -1.8 SOL preserves the remaining
  capital.
- Guardrails: every entry is at least 0.02 SOL (the round-trip floor is
  0.01 SOL on at least 20 coins); if round trips are still short late in
  the window the entry filter relaxes so the count is met.
