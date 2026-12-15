# Quiet Momentum — pump.fun 6H paper sprint bot (deterministic, stdlib only)
# Protocol: agent-fun/replay/v2 NDJSON over stdin/stdout.
#   in : {"type":"hello", ...} once, then {"type":"batch","seq":N,"slot":S,
#         "events":[...], ...} per batch, then {"type":"done",...}
#   out: exactly one {"type":"orders","seq":N,"orders":[...]} per batch.
# Field names are read defensively (several spellings) because the replay
# harness versions rename reserve/amount fields; unknown fields are ignored.
#
# Strategy (race-entry lessons applied):
#   R2 chop filter  - only buy coins with proven buy-flow momentum, never
#                     spray new launches (the one graded dev entry sprayed
#                     709 fills / 309 mints and lost 3.24 SOL).
#   R3 early entry  - react within the same batch the momentum confirms.
#   R4 profit/trade - few, sized trades; fees are 1.25%/side + priority fee,
#                     so a trade must clear ~3% before it earns anything.
#   R1 profit lock  - trailing lock on peak net: once well in profit and
#                     giving back a third of the peak gain, flatten & stop.
#   R6 drawdown     - hard per-trade stop, hard session loss stop.
#   Guardrail       - >=20 round trips of >=0.01 SOL, max DD <= 50%:
#                     entries are >=0.02 SOL and a late-window relaxer
#                     guarantees the round-trip count.
import sys
import json

LAMPORTS = 1_000_000_000
CAPITAL = 10 * LAMPORTS

# ---- tunables -------------------------------------------------------------
MAX_OPEN = 5                 # harness cap
MAX_ORDERS = 16              # harness cap per batch
STAKE = 350_000_000          # 0.35 SOL target stake (capped by 1% real reserve)
MIN_STAKE = 20_000_000       # 0.02 SOL floor (guardrail round trip is 0.01)
RESERVE_CAP_BPS = 90         # stay under max_order_bps_of_real_reserve=100
MIN_REAL_RESERVE = 2_500_000_000   # 2.5 SOL real reserve before we touch a coin
FEE_BPS = 125                # 95 protocol + 30 creator
PRIORITY_FEE = 105_000       # base + priority lamports per tx

MOM_WINDOW_SLOTS = 300       # ~2 min of slots for momentum lookback
MIN_MOMENTUM_BPS = 1200      # price +12% over window
MAX_MOMENTUM_BPS = 9000      # skip vertical blow-offs (+90%)
MIN_FLOW_RATIO = 1.6         # buy lamports >= 1.6x sell lamports in window
MIN_TRADES_WINDOW = 6        # enough prints to trust the signal
COOLDOWN_SLOTS = 900         # never re-buy a mint we just exited
MAX_HOLD_SLOTS = 2400        # ~16 min time stop
TAKE_PROFIT_BPS = 1400       # +14% value -> sell all
TRAIL_ARM_BPS = 600          # trailing stop arms at +6%
TRAIL_DROP_BPS = 500         # sell if value falls 5% from its peak
STOP_LOSS_BPS = -800         # -8% value -> sell all
LOCK_PEAK = 1_200_000_000    # profit lock arms at +1.2 SOL peak net
LOCK_GIVEBACK = 0.35         # flatten if we give back 35% of peak gain
LOSS_STOP = -1_800_000_000   # session loss stop -1.8 SOL: preserve the rest
RELAX_AFTER_BATCHES = 20000  # if round trips still short, relax entry filter


def num(v, default=0):
    """Parse an int/float/string amount defensively."""
    if v is None:
        return default
    if isinstance(v, bool):
        return default
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        try:
            return int(v)
        except ValueError:
            try:
                return float(v)
            except ValueError:
                return default
    return default


def pick(d, *names, default=None):
    for n in names:
        if isinstance(d, dict) and d.get(n) is not None:
            return d[n]
    return default


class Coin:
    __slots__ = ("mint", "price", "real_reserve", "complete", "samples",
                 "buy_flow", "sell_flow", "trades", "last_slot", "first_slot")

    def __init__(self, mint, slot):
        self.mint = mint
        self.price = 0.0            # lamports per token (float ratio)
        self.real_reserve = 0
        self.complete = False
        self.samples = []           # (slot, price) sparse ring
        self.buy_flow = 0.0         # decayed lamports
        self.sell_flow = 0.0
        self.trades = 0
        self.last_slot = slot
        self.first_slot = slot


class Position:
    __slots__ = ("mint", "tokens", "cost", "entry_slot", "peak_value",
                 "pending_sell")

    def __init__(self, mint, tokens, cost, slot):
        self.mint = mint
        self.tokens = tokens
        self.cost = cost
        self.entry_slot = slot
        self.peak_value = cost
        self.pending_sell = False


class Bot:
    def __init__(self):
        self.coins = {}
        self.positions = {}         # mint -> Position
        self.cooldown = {}          # mint -> slot until which no re-buy
        self.sold_recent = {}       # mint -> slot of our sell (sync lag guard)
        self.cash = CAPITAL
        self.realized = 0
        self.round_trips = 0
        self.peak_net = 0
        self.locked = False
        self.batches = 0
        self.slot = 0
        self.max_open = MAX_OPEN
        self.max_orders = MAX_ORDERS
        self.capital = CAPITAL

    # -- hello --------------------------------------------------------------
    def on_hello(self, msg):
        caps = pick(msg, "caps", "limits", default={}) or {}
        self.max_open = int(num(pick(caps, "max_open_positions"), MAX_OPEN)) or MAX_OPEN
        self.max_orders = int(num(pick(caps, "max_orders_per_batch"), MAX_ORDERS)) or MAX_ORDERS
        cap = pick(msg, "capital_lamports", "capital", "starting_balance_lamports",
                   "balance_lamports", "cash_lamports")
        if isinstance(cap, dict):
            cap = pick(cap, "lamports", "amount")
        cap = int(num(cap, 0))
        if cap > 0:
            self.capital = cap
            self.cash = cap

    # -- event ingestion ----------------------------------------------------
    def ingest(self, ev, slot):
        if not isinstance(ev, dict):
            return
        mint = pick(ev, "mint", "mint_address", "token", "coin", "address")
        if not mint or not isinstance(mint, str):
            return
        kind = str(pick(ev, "type", "kind", "event", "name", default="")).lower()
        coin = self.coins.get(mint)
        if coin is None:
            coin = Coin(mint, slot)
            self.coins[mint] = coin
        coin.last_slot = slot
        if "complete" in kind or ev.get("complete") is True or ev.get("is_complete") is True:
            coin.complete = True
        vq = num(pick(ev, "virtual_quote_reserves", "virtual_sol_reserves",
                      "virtual_quote_reserve", "v_sol", "virtualSolReserves"))
        vt = num(pick(ev, "virtual_token_reserves", "virtual_token_reserve",
                      "v_token", "virtualTokenReserves"))
        if vq > 0 and vt > 0:
            coin.price = vq / vt
            if not coin.samples or slot - coin.samples[-1][0] >= 25:
                coin.samples.append((slot, coin.price))
                # keep only the momentum window plus a little slack
                cutoff = slot - MOM_WINDOW_SLOTS - 200
                while len(coin.samples) > 2 and coin.samples[0][0] < cutoff:
                    coin.samples.pop(0)
        real = num(pick(ev, "real_quote_reserves", "real_sol_reserves",
                        "real_quote_reserve", "realSolReserves"))
        if real > 0:
            coin.real_reserve = int(real)
        # trade flow
        is_buy = pick(ev, "is_buy", "isBuy", "buy")
        side = str(pick(ev, "side", default="")).lower()
        if is_buy is None and side in ("buy", "sell"):
            is_buy = side == "buy"
        amount = num(pick(ev, "quote_amount", "sol_amount", "lamports",
                          "quote_amount_lamports", "amount_lamports",
                          "sol_amount_lamports"))
        if is_buy is not None and amount > 0 and "trade" in kind or (
                is_buy is not None and amount > 0 and kind in ("", "swap")):
            coin.trades += 1
            if is_buy:
                coin.buy_flow += amount
            else:
                coin.sell_flow += amount

    def decay_flows(self):
        # called once per batch; batches are roughly per-slot, decay is mild
        for coin in self.coins.values():
            if coin.buy_flow or coin.sell_flow:
                coin.buy_flow *= 0.995
                coin.sell_flow *= 0.995

    # -- portfolio sync (if the harness reports it) -------------------------
    def sync_portfolio(self, msg):
        cash = pick(msg, "cash_lamports", "cash", "balance_lamports", "sol_lamports")
        if cash is not None:
            c = int(num(cash, -1))
            if c >= 0:
                self.cash = c
        raw = pick(msg, "positions", "holdings", "portfolio")
        if isinstance(raw, dict):
            raw = [dict(v, mint=k) if isinstance(v, dict) else v
                   for k, v in raw.items()]
        if isinstance(raw, list):
            seen = set()
            for p in raw:
                if not isinstance(p, dict):
                    continue
                mint = pick(p, "mint", "mint_address", "token")
                tokens = num(pick(p, "token_amount", "tokens", "amount",
                                  "token_balance", "balance"))
                if not mint or tokens <= 0:
                    continue
                seen.add(mint)
                # a sell we already sent may still show in the portfolio for
                # a few slots (latency); do not resurrect it as a new position
                if (mint not in self.positions
                        and self.slot - self.sold_recent.get(mint, -10**9) < 60):
                    continue
                pos = self.positions.get(mint)
                if pos is None:
                    cost = int(num(pick(p, "cost_lamports", "cost", "spent_lamports"), 0))
                    self.positions[mint] = Position(mint, tokens, cost, self.slot)
                else:
                    pos.tokens = tokens
                    cost = int(num(pick(p, "cost_lamports", "cost", "spent_lamports"), 0))
                    if cost > 0:
                        pos.cost = cost
            # positions the harness no longer reports are closed
            for mint in list(self.positions):
                if mint not in seen and self.positions[mint].pending_sell:
                    self.close_position(mint, None)

    # -- valuation ------------------------------------------------------------
    def position_value(self, pos):
        coin = self.coins.get(pos.mint)
        if coin is None or coin.price <= 0:
            return pos.cost
        gross = pos.tokens * coin.price
        return int(gross * (10000 - FEE_BPS) / 10000) - PRIORITY_FEE

    def net_now(self):
        unreal = sum(self.position_value(p) - p.cost
                     for p in self.positions.values())
        return self.realized + unreal

    def close_position(self, mint, value):
        pos = self.positions.pop(mint, None)
        if pos is None:
            return
        if value is None:
            value = self.position_value(pos)
        self.realized += value - pos.cost
        self.cash += value
        if pos.cost >= 10_000_000:
            self.round_trips += 1
        self.cooldown[mint] = self.slot + COOLDOWN_SLOTS
        self.sold_recent[mint] = self.slot

    # -- exits ----------------------------------------------------------------
    def exit_orders(self):
        orders = []
        for mint in sorted(self.positions):
            pos = self.positions[mint]
            if pos.pending_sell:
                continue
            coin = self.coins.get(mint)
            value = self.position_value(pos)
            if value > pos.peak_value:
                pos.peak_value = value
            gain_bps = (value - pos.cost) * 10000 // max(pos.cost, 1)
            peak_bps = (pos.peak_value - pos.cost) * 10000 // max(pos.cost, 1)
            drop_bps = (pos.peak_value - value) * 10000 // max(pos.peak_value, 1)
            held = self.slot - pos.entry_slot
            reason = None
            if self.locked:
                reason = "lock"
            elif coin is not None and coin.complete:
                reason = "complete"
            elif gain_bps >= TAKE_PROFIT_BPS:
                reason = "tp"
            elif peak_bps >= TRAIL_ARM_BPS and drop_bps >= TRAIL_DROP_BPS:
                reason = "trail"
            elif gain_bps <= STOP_LOSS_BPS:
                reason = "sl"
            elif held >= MAX_HOLD_SLOTS and gain_bps < 300:
                reason = "time"
            if reason:
                orders.append({"mint": mint, "side": "sell",
                               "token_amount": str(int(pos.tokens))})
                pos.pending_sell = True
                # optimistic local close; portfolio sync reconciles later
                self.close_position(mint, value)
        return orders

    # -- entries --------------------------------------------------------------
    def momentum_bps(self, coin):
        if coin.price <= 0 or len(coin.samples) < 2:
            return None
        target = self.slot - MOM_WINDOW_SLOTS
        base = None
        for s, p in coin.samples:
            if s <= target:
                base = p
            else:
                break
        if base is None:
            # window not full yet: use oldest sample if it is old enough
            s0, p0 = coin.samples[0]
            if self.slot - s0 < MOM_WINDOW_SLOTS // 2:
                return None
            base = p0
        if base <= 0:
            return None
        return int((coin.price - base) * 10000 / base)

    def entry_orders(self, slots_free):
        if self.locked or slots_free <= 0:
            return []
        if self.realized <= LOSS_STOP:
            return []
        relax = (self.batches > RELAX_AFTER_BATCHES
                 and self.round_trips + len(self.positions) < 24)
        min_mom = 400 if relax else MIN_MOMENTUM_BPS
        min_flow = 1.1 if relax else MIN_FLOW_RATIO
        cands = []
        for coin in self.coins.values():
            if coin.complete or coin.price <= 0:
                continue
            if coin.mint in self.positions:
                continue
            if self.cooldown.get(coin.mint, 0) > self.slot:
                continue
            if coin.real_reserve < MIN_REAL_RESERVE:
                continue
            if self.slot - coin.last_slot > 150:   # stale coin, no prints
                continue
            mom = self.momentum_bps(coin)
            if mom is None or mom < min_mom or mom > MAX_MOMENTUM_BPS:
                continue
            if coin.trades < MIN_TRADES_WINDOW:
                continue
            if coin.buy_flow < min_flow * max(coin.sell_flow, 1.0):
                continue
            if coin.buy_flow < 300_000_000:        # <0.3 SOL decayed buy flow
                continue
            # score: momentum quality, capped, plus flow dominance
            score = min(mom, 4000) + int(500 * coin.buy_flow
                                         / (coin.buy_flow + coin.sell_flow + 1.0))
            cands.append((score, coin.mint, coin))
        cands.sort(key=lambda t: (-t[0], t[1]))
        orders = []
        for _score, mint, coin in cands:
            if len(orders) >= slots_free:
                break
            cap = coin.real_reserve * RESERVE_CAP_BPS // 10000
            stake = min(STAKE, cap, self.cash - PRIORITY_FEE)
            if stake < MIN_STAKE:
                continue
            orders.append({"mint": mint, "side": "buy",
                           "lamports": str(int(stake))})
            # optimistic fill estimate: fee off the top, price = spot
            tokens = stake * (10000 - FEE_BPS) / 10000.0 / coin.price
            self.positions[mint] = Position(mint, tokens, int(stake), self.slot)
            self.cash -= int(stake) + PRIORITY_FEE
        return orders

    # -- batch ------------------------------------------------------------------
    def on_batch(self, msg):
        self.batches += 1
        slot = pick(msg, "slot", "current_slot", "slot_number")
        if slot is not None:
            self.slot = int(num(slot, self.slot))
        events = pick(msg, "events", "trades", "updates", default=[]) or []
        if isinstance(events, list):
            for ev in events:
                ev_slot = int(num(pick(ev, "slot", default=self.slot), self.slot)) \
                    if isinstance(ev, dict) else self.slot
                self.ingest(ev, ev_slot)
        self.decay_flows()
        self.sync_portfolio(msg)
        # profit lock check (R1)
        net = self.net_now()
        if net > self.peak_net:
            self.peak_net = net
        if (not self.locked and self.peak_net >= LOCK_PEAK
                and net <= self.peak_net * (1.0 - LOCK_GIVEBACK)):
            self.locked = True
        orders = self.exit_orders()
        free = self.max_open - len(self.positions)
        orders += self.entry_orders(free)
        return orders[: self.max_orders]


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        kind = str(pick(msg, "type", "kind", default="")).lower()
        if kind == "hello":
            bot.on_hello(msg)
            continue
        if kind in ("done", "end", "finish", "complete"):
            break
        if kind == "batch" or "events" in msg or "seq" in msg:
            seq = pick(msg, "seq", "sequence", "batch_seq", default=bot.batches)
            try:
                orders = bot.on_batch(msg)
            except Exception:
                orders = []
            out.write(json.dumps({"type": "orders", "seq": seq,
                                  "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()


if __name__ == "__main__":
    main()
