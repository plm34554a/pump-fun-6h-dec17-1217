#!/usr/bin/env python3
"""Small-size momentum paper trader for pump.fun bonding-curve replay.

Strategy in one paragraph: most fresh pump.fun coins die, so this bot never
snipes a launch and never sizes up. It waits for a coin to show broad,
sustained buying (many distinct buyers, buy-dominated flow, a rising but
not parabolic price, and a few SOL already in the real reserve), then takes
a tiny position (about 0.08 SOL, capped by the reserve). Exits are
mechanical: a hard stop, a trailing stop once a trade is meaningfully in
profit, a time stop, an inactivity exit, and a sell-pressure exit. If the
run is ageing and the 20-coin round-trip guardrail is not yet met, entry
filters relax gradually so the bot still completes enough distinct round
trips, always at minimum size. Everything is deterministic: no randomness,
no wall clock, no network, standard library only.
"""

import json
import sys
from collections import Counter, deque

SOL = 1_000_000_000

# --- sizing -------------------------------------------------------------
BASE_BUY_LAMPORTS = 80_000_000          # 0.08 SOL per position
STRONG_BUY_LAMPORTS = 120_000_000       # 0.12 SOL on the cleanest setups
MIN_BUY_LAMPORTS = 20_000_000           # 0.02 SOL floor (guardrail is 0.01)
RESERVE_CAP_BPS = 80                    # never order >0.8% of real reserve
CASH_FLOOR_LAMPORTS = 500_000_000       # stop opening below 0.5 SOL cash

# --- entry filters ------------------------------------------------------
WINDOW_SLOTS = 500                      # ~1.8 min of flow (slots ~0.21s)
HIST_SLOTS = 3000                       # price history kept per coin
MIN_REAL_SOL = 2.0                      # liquidity already committed
MAX_REAL_SOL = 60.0                     # avoid the graduation-zone dump
MIN_AGE_SLOTS = 75                      # never buy the launch instant
MIN_BUY_SOL_WINDOW = 1.0
MIN_BUY_SHARE = 0.62
MIN_UNIQUE_BUYERS = 6
MIN_TRADES_WINDOW = 8
MIN_MOMENTUM = 0.08                     # price up >=8% over the window
MAX_MOMENTUM = 1.20                     # but not already parabolic
MAX_OFF_PEAK = 0.15                     # and not already rolling over
MAX_SINGLE_BUYER_SHARE = 0.55           # broad demand, not one whale

# --- exit rules ---------------------------------------------------------
STOP_LOSS = -0.14
TRAIL_ARM = 0.18                        # trailing stop arms at +18%
TRAIL_GIVEBACK = 0.12                   # exit 12% below the peak price
TAKE_PROFIT = 0.90                      # bank a near-double outright
TIME_STOP_SLOTS = 3000                  # ~11 min if not working
MAX_HOLD_SLOTS = 7500                   # ~27 min hard cap
INACTIVE_SLOTS = 1000                   # no trades for ~3.6 min: leave
SELL_PRESSURE_SHARE = 0.65
FEE_HAIRCUT = 0.0125                    # protocol+creator fee on the sell

BUY_SLIPPAGE_BPS = 1200
SELL_SLIPPAGE_BPS = 2500


class Coin:
    __slots__ = (
        "mint", "first_slot", "last_trade_slot", "price", "real_sol",
        "creator", "creator_sold", "window", "buy_sol", "sell_sol",
        "buyers", "hist", "peak_price_window",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.first_slot = slot
        self.last_trade_slot = slot
        self.price = 0.0
        self.real_sol = 0.0
        self.creator = None
        self.creator_sold = False
        self.window = deque()           # (slot, is_buy, sol, user)
        self.buy_sol = 0.0
        self.sell_sol = 0.0
        self.buyers = Counter()
        self.hist = deque()             # (slot, price)
        self.peak_price_window = 0.0

    def prune(self, slot):
        cutoff = slot - WINDOW_SLOTS
        while self.window and self.window[0][0] < cutoff:
            _, is_buy, sol, user = self.window.popleft()
            if is_buy:
                self.buy_sol -= sol
                self.buyers[user] -= 1
                if self.buyers[user] <= 0:
                    del self.buyers[user]
            else:
                self.sell_sol -= sol
        hcut = slot - HIST_SLOTS
        while self.hist and self.hist[0][0] < hcut:
            self.hist.popleft()

    def on_trade(self, slot, ev):
        sol = int(ev["sol_amount"]) / SOL
        is_buy = bool(ev["is_buy"])
        user = ev["user"]
        self.last_trade_slot = slot
        self.creator = ev.get("creator") or self.creator
        if not is_buy and self.creator and user == self.creator:
            self.creator_sold = True
        vsol = int(ev["virtual_sol_reserves"])
        vtok = int(ev["virtual_token_reserves"])
        if vtok > 0:
            self.price = vsol / vtok
        self.real_sol = int(ev["real_sol_reserves"]) / SOL
        self.window.append((slot, is_buy, sol, user))
        if is_buy:
            self.buy_sol += sol
            self.buyers[user] += 1
        else:
            self.sell_sol += sol
        if self.price > 0:
            self.hist.append((slot, self.price))
        self.prune(slot)

    def price_ago(self, slot, span):
        """Price closest to `span` slots before `slot`, or None."""
        target = slot - span
        best = None
        for s, p in self.hist:
            if s <= target:
                best = p
            else:
                break
        return best

    def recent_peak(self, slot):
        cutoff = slot - WINDOW_SLOTS
        peak = self.price
        for s, p in self.hist:
            if s >= cutoff and p > peak:
                peak = p
        return peak


class Bot:
    def __init__(self):
        self.coins = {}
        self.max_positions = 5
        self.cash = 10 * SOL
        self.held = {}                  # mint -> dict(entry_slot, peak_price, cost, tokens)
        self.pending_buy = set()
        self.pending_sell = set()
        self.cooldown_until = {}        # mint -> slot
        self.bought_mints = set()       # distinct coins ever filled
        self.buy_count = Counter()
        self.start_slot = None
        self.order_seq = 0
        self.peak_equity = 10.0 * SOL

    # -- helpers ---------------------------------------------------------
    def next_id(self, tag):
        self.order_seq += 1
        return "%s-%d" % (tag, self.order_seq)

    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint, slot)
            self.coins[mint] = c
        return c

    def relaxed(self, slot):
        """0 = strict, 1/2 = progressively relaxed to meet the guardrail."""
        if self.start_slot is None or len(self.bought_mints) >= 22:
            return 0
        elapsed = slot - self.start_slot
        if elapsed > 70000 and len(self.bought_mints) < 20:
            return 2
        if elapsed > 40000 and len(self.bought_mints) < 15:
            return 1
        return 0

    # -- entry -----------------------------------------------------------
    def entry_score(self, c, slot):
        """Return a quality score >0 if the coin is buyable, else 0."""
        if c.creator_sold or c.price <= 0:
            return 0.0
        if slot - c.first_slot < MIN_AGE_SLOTS:
            return 0.0
        if not (MIN_REAL_SOL <= c.real_sol <= MAX_REAL_SOL):
            return 0.0
        relax = self.relaxed(slot)
        min_buy_sol = (MIN_BUY_SOL_WINDOW, 0.6, 0.35)[relax]
        min_share = (MIN_BUY_SHARE, 0.57, 0.52)[relax]
        min_buyers = (MIN_UNIQUE_BUYERS, 5, 4)[relax]
        min_trades = (MIN_TRADES_WINDOW, 6, 5)[relax]
        min_mom = (MIN_MOMENTUM, 0.04, 0.0)[relax]

        total = c.buy_sol + c.sell_sol
        if c.buy_sol < min_buy_sol or total <= 0:
            return 0.0
        if c.buy_sol / total < min_share:
            return 0.0
        if len(c.buyers) < min_buyers or len(c.window) < min_trades:
            return 0.0
        past = c.price_ago(slot, WINDOW_SLOTS)
        if past is None or past <= 0:
            return 0.0
        momentum = c.price / past - 1.0
        if momentum < min_mom or momentum > MAX_MOMENTUM:
            return 0.0
        peak = c.recent_peak(slot)
        if peak > 0 and c.price < peak * (1.0 - MAX_OFF_PEAK):
            return 0.0
        # Broad demand: no single buyer dominates the window's buy flow.
        biggest = 0.0
        for _, is_buy, sol, _ in c.window:
            if is_buy and sol > biggest:
                biggest = sol
        if c.buy_sol > 0 and biggest / c.buy_sol > MAX_SINGLE_BUYER_SHARE:
            return 0.0
        # Score: flow strength + breadth + capped momentum.
        return (
            min(c.buy_sol, 6.0)
            + 0.25 * min(len(c.buyers), 20)
            + 2.0 * min(momentum, 0.6)
            + 2.0 * (c.buy_sol / total)
        )

    def buy_order(self, c, slot, score):
        size = STRONG_BUY_LAMPORTS if score >= 9.0 else BASE_BUY_LAMPORTS
        if self.relaxed(slot) == 2:
            size = MIN_BUY_LAMPORTS
        # Drawdown guard: halve size after a 15% equity drawdown.
        equity = self.cash + sum(h["cost"] for h in self.held.values())
        if equity > self.peak_equity:
            self.peak_equity = equity
        if equity < 0.85 * self.peak_equity:
            size //= 2
        cap = int(c.real_sol * SOL * RESERVE_CAP_BPS / 10000)
        size = min(size, cap, max(0, self.cash - CASH_FLOOR_LAMPORTS // 5))
        if size < MIN_BUY_LAMPORTS:
            return None
        self.pending_buy.add(c.mint)
        return {
            "side": "buy",
            "client_id": self.next_id("b"),
            "mint": c.mint,
            "quote_lamports": str(size),
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        }

    # -- exit ------------------------------------------------------------
    def should_sell(self, mint, slot):
        h = self.held.get(mint)
        c = self.coins.get(mint)
        if h is None or c is None or c.price <= 0 or h["tokens"] <= 0:
            return False
        if c.price > h["peak_price"]:
            h["peak_price"] = c.price
        value = h["tokens"] * c.price * (1.0 - FEE_HAIRCUT)
        pnl = value / h["cost"] - 1.0 if h["cost"] > 0 else 0.0
        held_slots = slot - h["entry_slot"]
        if pnl <= STOP_LOSS:
            return True
        if pnl >= TAKE_PROFIT:
            return True
        if h["peak_price"] > 0 and h["entry_price"] > 0:
            peak_pnl = h["peak_price"] / h["entry_price"] - 1.0
            if peak_pnl >= TRAIL_ARM and c.price <= h["peak_price"] * (1.0 - TRAIL_GIVEBACK):
                return True
        if held_slots >= MAX_HOLD_SLOTS:
            return True
        if held_slots >= TIME_STOP_SLOTS and pnl < 0.05:
            return True
        if slot - c.last_trade_slot >= INACTIVE_SLOTS:
            return True
        if c.real_sol < 1.0:
            return True
        total = c.buy_sol + c.sell_sol
        if total > 0.8 and c.sell_sol / total >= SELL_PRESSURE_SHARE and pnl < 0.10:
            return True
        if c.creator_sold and pnl < 0.05:
            return True
        return False

    # -- protocol --------------------------------------------------------
    def on_hello(self, msg):
        caps = msg.get("caps") or {}
        self.max_positions = int(caps.get("max_open_positions", 5))
        capital = (msg.get("capital") or {}).get("lamports")
        if capital is not None:
            self.cash = int(capital)
            self.peak_equity = float(self.cash)

    def on_batch(self, msg):
        slot = int(msg["slot"])
        if self.start_slot is None:
            self.start_slot = slot
        account = msg.get("account") or {}
        if "cash_lamports" in account:
            self.cash = int(account["cash_lamports"])

        # Fills first: they confirm entries/exits decided earlier.
        for fill in msg.get("fills") or []:
            mint = fill["mint"]
            self.pending_buy.discard(mint)
            self.pending_sell.discard(mint)
            if fill.get("status") != "filled":
                if fill.get("side") == "buy":
                    self.cooldown_until[mint] = slot + 500
                continue
            if fill.get("side") == "buy":
                self.bought_mints.add(mint)
                self.buy_count[mint] += 1
                c = self.coins.get(mint)
                tokens = int(fill.get("token_amount") or 0)
                # True cost includes protocol/creator and transaction fees,
                # so stop-loss and trailing math are net of every fee.
                cost = (
                    int(fill.get("quote_lamports") or 0)
                    + int(fill.get("fee_lamports") or 0)
                    + int(fill.get("tx_fee_lamports") or 0)
                )
                self.held[mint] = {
                    "entry_slot": slot,
                    "tokens": tokens,
                    "cost": max(cost, 1),
                    "entry_price": (cost / tokens) if tokens > 0 else (c.price if c else 0.0),
                    "peak_price": c.price if c else 0.0,
                }
            else:
                self.held.pop(mint, None)
                self.cooldown_until[mint] = slot + 3000

        # Sync held positions with the authoritative account snapshot.
        positions = {p["mint"]: p for p in account.get("positions") or []}
        for mint in list(self.held):
            if mint not in positions and mint not in self.pending_sell:
                del self.held[mint]
                self.cooldown_until.setdefault(mint, slot + 3000)
        for mint, p in positions.items():
            tokens = int(p["token_amount"])
            cost = int(p["cost_lamports"])
            if mint in self.held:
                self.held[mint]["tokens"] = tokens
                if cost > 0:
                    self.held[mint]["cost"] = cost
            else:
                c = self.coins.get(mint)
                self.held[mint] = {
                    "entry_slot": slot,
                    "tokens": tokens,
                    "cost": max(cost, 1),
                    "entry_price": (cost / tokens) if tokens > 0 else (c.price if c else 0.0),
                    "peak_price": c.price if c else 0.0,
                }
                self.bought_mints.add(mint)

        # Events update coin state; remember which coins traded this batch.
        traded = []
        for ev in msg.get("events") or []:
            kind = ev.get("event")
            mint = ev.get("mint")
            if not mint:
                continue
            if kind == "CreateEvent":
                self.coin(mint, slot)
            elif kind == "TradeEvent":
                c = self.coin(mint, slot)
                c.on_trade(slot, ev)
                traded.append(c)
            elif kind == "CompleteEvent":
                c = self.coins.get(mint)
                if c is not None:
                    c.real_sol = MAX_REAL_SOL + 1.0  # graduated: no new buys

        for mark in msg.get("marks") or []:
            c = self.coins.get(mark["mint"])
            if c is None:
                continue
            vtok = int(mark["virtual_token_reserves"])
            if vtok > 0:
                c.price = int(mark["virtual_quote_reserves"]) / vtok
            c.real_sol = int(mark["real_quote_reserves"]) / SOL

        # Bound memory: forget coins that have not traded for a long while
        # and that we neither hold nor have orders pending on.
        if slot - getattr(self, "last_prune_slot", 0) >= 5000:
            self.last_prune_slot = slot
            for mint in list(self.coins):
                c = self.coins[mint]
                if (
                    slot - c.last_trade_slot > 20000
                    and mint not in self.held
                    and mint not in self.pending_buy
                    and mint not in self.pending_sell
                ):
                    del self.coins[mint]

        orders = []

        # Exits before entries, so a slot frees up in the same batch.
        for mint in sorted(self.held):
            if mint in self.pending_sell:
                continue
            if self.should_sell(mint, slot):
                tokens = self.held[mint]["tokens"]
                if tokens > 0:
                    self.pending_sell.add(mint)
                    orders.append({
                        "side": "sell",
                        "client_id": self.next_id("s"),
                        "mint": mint,
                        "token_amount": str(tokens),
                        "max_slippage_bps": SELL_SLIPPAGE_BPS,
                    })

        # Entries: only coins that traded in this batch, best score first.
        open_slots = self.max_positions - len(self.held) - len(self.pending_buy)
        if open_slots > 0 and self.cash > CASH_FLOOR_LAMPORTS:
            candidates = []
            seen = set()
            for c in traded:
                if c.mint in seen:
                    continue
                seen.add(c.mint)
                if c.mint in self.held or c.mint in self.pending_buy:
                    continue
                if slot < self.cooldown_until.get(c.mint, 0):
                    continue
                if self.buy_count[c.mint] >= 1 and len(self.bought_mints) < 25:
                    continue  # prefer fresh coins for the distinct guardrail
                if self.buy_count[c.mint] >= 2:
                    continue
                score = self.entry_score(c, slot)
                if score > 0:
                    candidates.append((score, c.mint, c))
            candidates.sort(key=lambda x: (-x[0], x[1]))
            for score, _, c in candidates[:open_slots]:
                order = self.buy_order(c, slot, score)
                if order is not None:
                    orders.append(order)

        return {"type": "reply", "seq": msg["seq"], "orders": orders[:16]}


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
        kind = msg.get("type")
        if kind == "hello":
            bot.on_hello(msg)
        elif kind == "batch":
            reply = bot.on_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
