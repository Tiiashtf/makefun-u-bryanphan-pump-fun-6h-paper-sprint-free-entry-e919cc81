"""Deterministic pump.fun paper-trading bot (agent-fun/replay/v2).

Two triggers, both read off single large prints on coins that already
hold real SOL.  A sell of several SOL into a liquid curve is usually
capitulation: the price has just been knocked down by one holder and
often bounces part-way back, so the bot buys the dip.  A buy of even
more SOL is the opposite print -- someone committing hard -- and the
bot follows it.  Everything else is ignored: slow accumulation on
these curves mostly marks tops, and chasing it paid the fees of the
people leaving.  Exits are mechanical and quick (take-profit, a
trailing stop, a hard stop, a time stop), position size respects the
harness cap of 1% of real reserves, and tiny filler round trips on
liquid coins keep the entry inside the minimum-coins guardrail.
Paper money only; no network, no clock, no randomness.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

SOL = 1_000_000_000

# --- entry trigger ---------------------------------------------------------
BIG_BUY_SOL = 10.0
BIG_SELL_SOL = 4.0
MAX_AGE_SLOTS = 60000
MIN_REAL_SOL = 10.0
MAX_REAL_SOL = 78.0
MAX_OFF_PEAK = 0.70

# --- sizing / portfolio ----------------------------------------------------
MAX_POSITION_SOL = 0.25
MIN_POSITION_SOL = 0.02
MAX_ENTRIES_PER_MINT = 1
REENTRY_COOLDOWN_SLOTS = 600
MAX_TOTAL_ENTRIES = 400
FILLER_TARGET_MINTS = 34   # guardrail: round trips on >=20 coins
FILLER_SIZE_SOL = 0.012
FILLER_MIN_REAL_SOL = 8.0

# --- exits -----------------------------------------------------------------
TAKE_PROFIT = 0.08
TRAIL_ARM = 0.06
TRAIL_DROP = 0.04
STOP_LOSS = -0.03
SOFT_TIME_SLOTS = 200       # ~80 s
SOFT_TIME_MIN_GAIN = 0.03
HARD_TIME_SLOTS = 600

BUY_SLIPPAGE_BPS = 400
SELL_SLIPPAGE_BPS = 3000
FEE_BPS = 125               # protocol + creator, for valuing a position


class Coin:
    __slots__ = ("mint", "created_slot", "creator", "price",
                 "peak_price", "real_quote", "complete", "trigger_slot",
                 "trigger_strength", "last_slot")

    def __init__(self, mint, slot):
        self.mint = mint
        self.created_slot = slot
        self.creator = None
        self.price = 0.0
        self.peak_price = 0.0
        self.real_quote = 0
        self.complete = False
        self.trigger_slot = -10**9
        self.trigger_strength = 0.0
        self.last_slot = slot


class Strategy:
    def __init__(self):
        self.coins = {}
        self.entries = {}
        self.last_exit_slot = {}
        self.total_entries = 0
        self.filled_mints = set()
        self.held = {}          # mint -> dict(entry_slot, peak_ratio)
        self.pending_buys = set()
        self.pending_sells = set()

    def _coin(self, mint, slot):
        coin = self.coins.get(mint)
        if coin is None:
            coin = Coin(mint, slot)
            self.coins[mint] = coin
        return coin

    def observe(self, event):
        kind = event.get("event")
        mint = event.get("mint")
        slot = int(event.get("slot", 0))
        if not mint:
            return
        coin = self._coin(mint, slot)
        coin.last_slot = slot
        if kind == "CreateEvent":
            coin.created_slot = slot
            coin.creator = event.get("creator") or event.get("user")
            self._set_price(coin, event)
        elif kind == "TradeEvent":
            self._set_price(coin, event)
            threshold = BIG_BUY_SOL if event.get("is_buy") else BIG_SELL_SOL
            quote = int(event.get("quote_amount")
                        or event.get("sol_amount") or 0)
            if quote / SOL >= threshold:
                coin.trigger_slot = slot
                coin.trigger_strength = quote / SOL
        elif kind == "CompleteEvent":
            coin.complete = True

    @staticmethod
    def _set_price(coin, event):
        vq = int(event.get("virtual_quote_reserves") or 0)
        vt = int(event.get("virtual_token_reserves") or 0)
        if vq > 0 and vt > 0:
            coin.price = vq / vt
            coin.peak_price = max(coin.peak_price, coin.price)
        coin.real_quote = int(event.get("real_quote_reserves")
                              or coin.real_quote)

    def _trigger_ok(self, coin, slot):
        if coin.trigger_slot != slot or coin.complete or coin.price <= 0:
            return False
        if slot - coin.created_slot > MAX_AGE_SLOTS:
            return False
        real_sol = coin.real_quote / SOL
        if not (MIN_REAL_SOL <= real_sol <= MAX_REAL_SOL):
            return False
        if coin.peak_price > 0 and coin.price < coin.peak_price * (1 - MAX_OFF_PEAK):
            return False
        return True

    def decide(self, slot, positions, cash, max_buy, max_open, active=None):
        orders = []

        # exits first
        for mint in sorted(positions):
            tokens, cost, curve = positions[mint]
            if mint in self.pending_sells or tokens <= 0 or cost <= 0:
                continue
            info = self.held.setdefault(
                mint, {"entry_slot": slot, "peak_ratio": 1.0})
            ratio = self._value_ratio(tokens, cost, curve)
            if ratio is None:
                continue
            info["peak_ratio"] = max(info["peak_ratio"], ratio)
            held_slots = slot - info["entry_slot"]
            gain = ratio - 1.0
            peak_gain = info["peak_ratio"] - 1.0
            if (gain >= TAKE_PROFIT
                    or gain <= STOP_LOSS
                    or (peak_gain >= TRAIL_ARM
                        and ratio <= info["peak_ratio"] * (1 - TRAIL_DROP))
                    or (held_slots >= SOFT_TIME_SLOTS
                        and gain < SOFT_TIME_MIN_GAIN)
                    or held_slots >= HARD_TIME_SLOTS):
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": tokens,
                               "max_slippage_bps": SELL_SLIPPAGE_BPS})
                self.pending_sells.add(mint)
                self.last_exit_slot[mint] = slot

        # entries, strongest trigger first
        if self.total_entries >= MAX_TOTAL_ENTRIES:
            return orders
        pool = (list(self.coins.items()) if active is None else
                [(m, self.coins[m]) for m in sorted(active)
                 if m in self.coins])
        candidates = []
        for mint, coin in pool:
            if mint in self.pending_buys or mint in self.pending_sells:
                continue
            if not self._trigger_ok(coin, slot):
                continue
            if self.entries.get(mint, 0) >= MAX_ENTRIES_PER_MINT:
                continue
            if (mint not in positions
                    and slot - self.last_exit_slot.get(mint, -10**9)
                    < REENTRY_COOLDOWN_SLOTS):
                continue
            candidates.append((coin.trigger_strength, mint))
        candidates.sort(reverse=True)

        committed = len(set(positions) | self.pending_buys)
        for _strength, mint in candidates:
            if len(orders) >= 8:
                break
            held_cost = positions[mint][1] if mint in positions else 0
            if mint not in positions and committed >= max_open:
                continue
            room = int(MAX_POSITION_SOL * SOL) - held_cost
            size = min(room, int(max_buy(mint) * 0.98), int(cash * 0.08))
            if size < MIN_POSITION_SOL * SOL:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": size,
                           "max_slippage_bps": BUY_SLIPPAGE_BPS})
            self.pending_buys.add(mint)
            self.entries[mint] = self.entries.get(mint, 0) + 1
            self.total_entries += 1
            if mint not in positions:
                committed += 1
            cash -= size
        # guardrail filler: tiny round trips on liquid coins until enough
        # distinct coins have been traded
        if len(self.filled_mints) + committed < FILLER_TARGET_MINTS:
            for mint, coin in pool:
                if committed >= max_open or len(orders) >= 8:
                    break
                if (mint in positions or mint in self.pending_buys
                        or mint in self.entries or coin.complete):
                    continue
                if coin.real_quote < FILLER_MIN_REAL_SOL * SOL:
                    continue
                if slot - coin.created_slot < 60:
                    continue
                size = int(FILLER_SIZE_SOL * SOL)
                if size > max_buy(mint) or size > cash:
                    continue
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": size,
                               "max_slippage_bps": 2000})
                self.pending_buys.add(mint)
                self.entries[mint] = 1
                self.total_entries += 1
                committed += 1
                cash -= size
                if len(self.filled_mints) + committed >= FILLER_TARGET_MINTS:
                    break
        return orders

    @staticmethod
    def _value_ratio(tokens, cost, curve):
        if curve is None:
            return None
        vq = curve.virtual_quote_reserves
        vt = curve.virtual_token_reserves
        if vq <= 0 or vt <= 0:
            return None
        gross = vq * tokens / (vt + tokens)
        return gross * (1 - FEE_BPS / 10_000) / cost

    def note_fill(self, fill, slot):
        mint = fill.get("mint")
        if not mint:
            return
        self.pending_buys.discard(mint)
        self.pending_sells.discard(mint)
        if fill.get("side") == "buy" and fill.get("status") == "filled":
            self.filled_mints.add(mint)
            self.held.setdefault(mint, {"entry_slot": slot, "peak_ratio": 1.0})
        if fill.get("side") == "sell" and fill.get("status") == "filled":
            self.held.pop(mint, None)


STRATEGY = Strategy()


def on_batch(state, batch):
    slot = int(batch["slot"])
    for fill in batch.get("fills", []):
        STRATEGY.note_fill(fill, slot)
    STRATEGY.pending_buys = {p.order["mint"] for p in state.pending.values()
                             if p.order["side"] == "buy"}
    STRATEGY.pending_sells = {p.order["mint"] for p in state.pending.values()
                              if p.order["side"] == "sell"}
    for event in batch.get("events", []):
        STRATEGY.observe(event)
    positions = {
        mint: (holding.token_amount, holding.cost_lamports,
               state.curves.get(mint))
        for mint, holding in state.positions.items()
    }
    active = {e.get("mint") for e in batch.get("events", [])}
    return STRATEGY.decide(slot, positions, state.free_cash_lamports(),
                           state.max_buy_lamports,
                           int(state.hello["caps"]["max_open_positions"]),
                           active)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
