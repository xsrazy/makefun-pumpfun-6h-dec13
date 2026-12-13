import os
import sys


sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot


# ============================================================
# QUIET EDGE 2 - SELECTIVE FLOW + GUARDRail
# ============================================================


# Capital and execution
SOL = 1_000_000_000
MAX_POSITIONS = 5
MAX_ORDERS = 16
ALPHA_SIZE = 60_000_000
ALPHA_MAX = 80_000_000
PROBE_SIZE = 11_000_000
PROBE_MIN = 10_500_000
RESERVE_BPS = 90
CASH_BUFFER = 100_000_000


# Fees: protocol 95 + creator 30 bps, fallback.
FEE_BPS = 125
BUY_SLIPPAGE = 250
PROBE_SLIPPAGE = 200
SELL_SLIPPAGE = 10_000
TX_FALLBACK = 105_000


# Alpha eligibility
MIN_REAL_SOL = 4_000_000_000
MAX_REAL_SOL = 75_000_000_000
MIN_TRADES = 5
MIN_BUYERS = 4
MIN_NET_SOL = 300_000_000
MIN_BUY_RATIO = 0.66
MIN_MOMENTUM = 0.015
MAX_MOMENTUM = 0.85
MAX_SINGLE_BUY_SHARE = 0.60
MAX_CREATOR_BUY_SHARE = 0.25
MAX_SELL_SOL = 200_000_000


# Probe eligibility
PROBE_MIN_REAL_SOL = 1_200_000_000
PROBE_MIN_TRADES = 3
PROBE_MIN_BUYERS = 3
PROBE_MIN_NET_SOL = 120_000_000
PROBE_MIN_BUY_RATIO = 0.60
PROBE_MAX_MOMENTUM = 0.75
PROBE_MAX_SINGLE_BUY_SHARE = 0.65


# Flow windows in Solana slots.
FLOW_WINDOW = 750
SHORT_WINDOW = 125
PROBE_WINDOW = 1_250
STALE_SLOTS = 1_500
MAX_AGE_SLOTS = 135_000
ENTRY_COOLDOWN = 3_750


# Alpha exit rules.
TAKE_PROFIT = 0.24
TRAIL_START = 0.12
TRAIL_DISTANCE = 0.09
STOP_LOSS = -0.14
MAX_HOLD_SLOTS = 7_500
NO_PROGRESS_SLOTS = 2_500
NO_PROGRESS_RETURN = 0.03
STALE_EXIT_SLOTS = 1_500
STALE_EXIT_RETURN = 0.04


# Probe exit rules.
PROBE_TARGET = 0.055
PROBE_STOP = -0.055
PROBE_MAX_HOLD = 2_000
PROBE_TRAIL_START = 0.04
PROBE_TRAIL_DISTANCE = 0.035


# Drawdown protection.
DRAWDOWN_LIMIT = 0.20
DRAWDOWN_HALT = 0.35
LOW_EQUITY_ALPHA_SIZE = 40_000_000


# Guardrail pacing.
GUARDRAIL_TARGET = 20
GUARDRAIL_RAMP_SLOTS = 13_500
LATE_PROBE_SLOTS = 27_000


# Persistent strategy state.
TAPES = {}
CREATORS = {}
COMPLETED = {}
HOLDINGS = {}
PENDING = {}
TOUCHED = {}
COOLDOWN = {}
DONE = {}
MINTS = {}
START_SLOT = None
PEAK_EQUITY = None
LAST_SLOT = -1


def get(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def as_int(value, default=0):
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def mint_key(mint):
    if isinstance(mint, str):
        return mint
    value = get(mint, "mint")
    if value is not None:
        return str(value)
    return str(mint)


def first_value(event, names):
    for name in names:
        value = get(event, name)
        if value is not None:
            return value
    return None


def event_kind(event):
    kind = first_value(event, ("type", "kind", "event_type", "name"))
    if kind is not None:
        return str(kind).lower()
    if get(event, "is_buy") is not None:
        return "trade"
    if get(event, "creator") is not None:
        return "create"
    return ""


def curve_values(curve):
    virtual_token = as_int(
        first_value(
            curve,
            (
                "virtual_token_reserves",
                "virtualTokenReserves",
            ),
        )
    )
    virtual_quote = as_int(
        first_value(
            curve,
            (
                "virtual_quote_reserves",
                "virtual_sol_reserves",
                "virtualQuoteReserves",
                "virtualSolReserves",
            ),
        )
    )
    real_quote = as_int(
        first_value(
            curve,
            (
                "real_quote_reserves",
                "real_sol_reserves",
                "realQuoteReserves",
                "realSolReserves",
            ),
        )
    )
    return virtual_token, virtual_quote, real_quote


def spot_price(curve):
    virtual_token, virtual_quote, _ = curve_values(curve)
    if virtual_token <= 0 or virtual_quote <= 0:
        return 0.0
    return virtual_quote / virtual_token


def new_tape(slot, price):
    return {
        "trades": [],
        "last": slot,
        "created": slot,
        "first_price": price,
        "last_price": price,
        "peak_price": price,
    }


def prune_tape(tape, slot):
    trades = tape["trades"]
    cutoff = slot - FLOW_WINDOW
    while trades and trades[0]["slot"] < cutoff:
        trades.pop(0)


def flow_stats(tape, slot, window):
    cutoff = slot - window
    buy_sol = 0
    sell_sol = 0
    buy_count = 0
    sell_count = 0
    largest_buy = 0
    creator_buy = 0
    buyers = {}
    for trade in tape["trades"]:
        if trade["slot"] < cutoff:
            continue
        amount = trade["amount"]
        if trade["buy"]:
            buy_sol += amount
            buy_count += 1
            if amount > largest_buy:
                largest_buy = amount
            user = trade["user"]
            if user:
                buyers[user] = buyers.get(user, 0) + amount
            if trade["creator"]:
                creator_buy += amount
        else:
            sell_sol += amount
            sell_count += 1
    total = buy_sol + sell_sol
    ratio = buy_sol / total if total > 0 else 0.0
    largest_share = largest_buy / buy_sol if buy_sol > 0 else 1.0
    creator_share = creator_buy / buy_sol if buy_sol > 0 else 0.0
    return {
        "buy": buy_sol,
        "sell": sell_sol,
        "net": buy_sol - sell_sol,
        "buy_count": buy_count,
        "sell_count": sell_count,
        "buyers": len(buyers),
        "ratio": ratio,
        "largest_share": largest_share,
        "creator_share": creator_share,
    }


def ingest(state, batch, slot):
    curves = get(state, "curves", {}) or {}
    events = get(batch, "events", []) or []
    touched = {}
    for event in events:
        mint = get(event, "mint")
        if mint is None:
            continue
        key = mint_key(mint)
        touched[key] = mint
        MINTS[key] = mint
        kind = event_kind(event)
        event_slot = as_int(get(event, "slot"), slot)
        curve = curves.get(mint)
        if curve is not None and bool(get(curve, "complete", False)):
            COMPLETED[key] = True
            TAPES.pop(key, None)
            continue
        if "complete" in kind:
            COMPLETED[key] = True
            TAPES.pop(key, None)
            continue
        price = spot_price(curve) if curve is not None else 0.0
        if "create" in kind:
            creator = get(event, "creator")
            if creator is not None:
                CREATORS[key] = str(creator)
            if key not in TAPES:
                TAPES[key] = new_tape(event_slot, price)
            continue
        if "trade" not in kind:
            continue
        tape = TAPES.get(key)
        if tape is None:
            tape = new_tape(event_slot, price)
            TAPES[key] = tape
        is_buy = bool(get(event, "is_buy"))
        amount = as_int(
            first_value(
                event,
                (
                    "quote_amount",
                    "sol_amount",
                    "quoteAmount",
                    "solAmount",
                ),
            )
        )
        user_value = get(event, "user")
        user = str(user_value) if user_value is not None else ""
        tape["trades"].append(
            {
                "slot": event_slot,
                "buy": is_buy,
                "amount": amount,
                "user": user,
                "creator": bool(user and CREATORS.get(key) == user),
            }
        )
        tape["last"] = event_slot
        if price > 0:
            if tape["first_price"] <= 0:
                tape["first_price"] = price
            tape["last_price"] = price
            if price > tape["peak_price"]:
                tape["peak_price"] = price
        prune_tape(tape, event_slot)
    return touched


def liquidation_value(curve, token_amount):
    virtual_token, virtual_quote, real_quote = curve_values(curve)
    if token_amount <= 0 or virtual_token <= 0:
        return 0
    if virtual_quote <= 0 or real_quote <= 0:
        return 0
    gross = virtual_quote * token_amount // (
        virtual_token + token_amount
    )
    if gross > real_quote:
        gross = real_quote
    fee = gross * FEE_BPS // 10_000
    return max(0, gross - fee)


def equity_value(state, tx_fee):
    cash = as_int(get(state, "cash"))
    positions = get(state, "positions", {}) or {}
    curves = get(state, "curves", {}) or {}
    value = cash
    for mint in positions:
        holding = positions[mint]
        token_amount = as_int(get(holding, "token_amount"))
        curve = curves.get(mint)
        if curve is not None and token_amount > 0:
            value += liquidation_value(curve, token_amount)
    pending_buy = 0
    pending_count = 0
    for key in PENDING:
        pending = PENDING[key]
        if pending["side"] == "buy":
            pending_buy += pending["quote"]
        pending_count += 1
    value -= pending_buy
    value -= pending_count * tx_fee
    return max(0, value)


def target_count(slot):
    if START_SLOT is None:
        return 0
    elapsed = max(0, slot - START_SLOT)
    if elapsed >= GUARDRAIL_RAMP_SLOTS:
        return GUARDRAIL_TARGET
    return min(
        GUARDRAIL_TARGET,
        1 + elapsed * GUARDRAIL_TARGET // GUARDRAIL_RAMP_SLOTS,
    )


def prune(slot):
    global TOUCHED
    remove = []
    for key in TAPES:
        tape = TAPES[key]
        if slot - tape["last"] > MAX_AGE_SLOTS:
            if key not in HOLDINGS and key not in PENDING:
                remove.append(key)
    for key in remove:
        TAPES.pop(key, None)
    remove = []
    for key in COOLDOWN:
        if COOLDOWN[key] <= slot:
            remove.append(key)
    for key in remove:
        COOLDOWN.pop(key, None)
    TOUCHED = {}


def reconcile(state, batch, slot):
    positions = get(state, "positions", {}) or {}
    fills = get(batch, "fills", []) or []
    for fill in fills:
        mint = get(fill, "mint")
        if mint is None:
            continue
        key = mint_key(mint)
        status = str(get(fill, "status", "")).lower()
        side = str(get(fill, "side", "")).lower()
        if status != "filled":
            PENDING.pop(key, None)
            if side == "buy":
                COOLDOWN[key] = slot + ENTRY_COOLDOWN
            continue
        if side == "buy":
            pending = PENDING.pop(key, None)
            mode = pending["mode"] if pending else "alpha"
            quote = pending["quote"] if pending else 0
            holding = positions.get(mint)
            token_amount = (
                as_int(get(holding, "token_amount"))
                if holding is not None
                else 0
            )
            cost = (
                as_int(get(holding, "cost_lamports"))
                if holding is not None
                else quote
            )
            curves = get(state, "curves", {}) or {}
            price = spot_price(curves.get(mint))
            HOLDINGS[key] = {
                "mint": mint,
                "mode": mode,
                "entry_slot": slot,
                "entry_price": price,
                "peak_price": price,
                "last_price": price,
                "last_trade_slot": slot,
                "cost": cost if cost > 0 else quote,
                "token_amount": token_amount,
            }
        elif side == "sell":
            pending = PENDING.pop(key, None)
            holding = HOLDINGS.pop(key, None)
            if pending is not None and pending["quote"] >= 10_000_000:
                DONE[key] = True
            elif holding is not None and holding["cost"] >= 10_000_000:
                DONE[key] = True
            COOLDOWN[key] = slot + ENTRY_COOLDOWN
    position_keys = {}
    for mint in positions:
        position_keys[mint_key(mint)] = mint
    remove = []
    for key in HOLDINGS:
        if key not in position_keys and key not in PENDING:
            holding = HOLDINGS[key]
            if holding["cost"] >= 10_000_000:
                DONE[key] = True
            remove.append(key)
    for key in remove:
        HOLDINGS.pop(key, None)
    for key in position_keys:
        if key not in HOLDINGS and key not in PENDING:
            mint = position_keys[key]
            holding = positions[mint]
            curves = get(state, "curves", {}) or {}
            price = spot_price(curves.get(mint))
            HOLDINGS[key] = {
                "mint": mint,
                "mode": "alpha",
                "entry_slot": slot,
                "entry_price": price,
                "peak_price": price,
                "last_price": price,
                "last_trade_slot": slot,
                "cost": as_int(get(holding, "cost_lamports")),
                "token_amount": as_int(get(holding, "token_amount")),
            }


def candidate_score(key, mint, curve, slot, mode):
    if key in COMPLETED or key in HOLDINGS or key in PENDING:
        return None
    if slot < COOLDOWN.get(key, -1):
        return None
    tape = TAPES.get(key)
    if tape is None:
        return None
    if slot - tape["last"] > STALE_SLOTS:
        return None
    if slot - tape["created"] > MAX_AGE_SLOTS:
        return None
    virtual_token, virtual_quote, real_quote = curve_values(curve)
    if virtual_token <= 0 or virtual_quote <= 0:
        return None
    price = virtual_quote / virtual_token
    first_price = tape["first_price"]
    if first_price <= 0:
        return None
    momentum = price / first_price - 1.0
    if mode == "alpha":
        stats = flow_stats(tape, slot, FLOW_WINDOW)
        short = flow_stats(tape, slot, SHORT_WINDOW)
        if real_quote < MIN_REAL_SOL:
            return None
        if real_quote > MAX_REAL_SOL:
            return None
        if stats["buy_count"] < MIN_TRADES:
            return None
        if stats["buyers"] < MIN_BUYERS:
            return None
        if stats["net"] < MIN_NET_SOL:
            return None
        if stats["ratio"] < MIN_BUY_RATIO:
            return None
        if momentum < MIN_MOMENTUM:
            return None
        if momentum > MAX_MOMENTUM:
            return None
        if stats["largest_share"] > MAX_SINGLE_BUY_SHARE:
            return None
        if stats["creator_share"] > MAX_CREATOR_BUY_SHARE:
            return None
        if short["sell"] > MAX_SELL_SOL:
            return None
        if short["net"] < 0:
            return None
        score = (
            stats["net"] / SOL
            + stats["buyers"] * 0.08
            + stats["ratio"]
            + momentum
            - stats["largest_share"] * 0.5
        )
        return score, price, momentum, stats
    stats = flow_stats(tape, slot, PROBE_WINDOW)
    if real_quote < PROBE_MIN_REAL_SOL:
        return None
    if stats["buy_count"] < PROBE_MIN_TRADES:
        return None
    if stats["buyers"] < PROBE_MIN_BUYERS:
        return None
    if stats["net"] < PROBE_MIN_NET_SOL:
        return None
    if stats["ratio"] < PROBE_MIN_BUY_RATIO:
        return None
    if momentum > PROBE_MAX_MOMENTUM:
        return None
    if stats["largest_share"] > PROBE_MAX_SINGLE_BUY_SHARE:
        return None
    score = (
        stats["net"] / SOL
        + stats["buyers"] * 0.05
        + stats["ratio"]
        + momentum * 0.5
    )
    return score, price, momentum, stats


def should_exit(key, holding, curve, slot):
    if key in PENDING:
        return False
    price = spot_price(curve)
    if price <= 0:
        return False
    if holding["entry_price"] <= 0:
        holding["entry_price"] = price
    if price > holding["peak_price"]:
        holding["peak_price"] = price
    holding["last_price"] = price
    tape = TAPES.get(key)
    if tape is not None:
        holding["last_trade_slot"] = tape["last"]
    gain = price / holding["entry_price"] - 1.0
    peak_gain = holding["peak_price"] / holding["entry_price"] - 1.0
    drawdown = price / holding["peak_price"] - 1.0
    age = slot - holding["entry_slot"]
    if holding["mode"] == "probe":
        if gain >= PROBE_TARGET:
            return True
        if gain <= PROBE_STOP:
            return True
        if age >= PROBE_MAX_HOLD:
            return True
        if peak_gain >= PROBE_TRAIL_START:
            if drawdown <= -PROBE_TRAIL_DISTANCE:
                return True
        return False
    if gain >= TAKE_PROFIT:
        return True
    if gain <= STOP_LOSS:
        return True
    if age >= MAX_HOLD_SLOTS:
        return True
    if peak_gain >= TRAIL_START and drawdown <= -TRAIL_DISTANCE:
        return True
    if age >= NO_PROGRESS_SLOTS and gain < NO_PROGRESS_RETURN:
        return True
    if slot - holding["last_trade_slot"] >= STALE_EXIT_SLOTS:
        if gain < STALE_EXIT_RETURN:
            return True
    return False


def on_batch(state, batch):
    global START_SLOT, PEAK_EQUITY, LAST_SLOT, TOUCHED
    slot = as_int(get(state, "slot"), as_int(get(batch, "slot")))
    if START_SLOT is None:
        START_SLOT = slot
    if slot < LAST_SLOT:
        return []
    LAST_SLOT = slot
    curves = get(state, "curves", {}) or {}
    positions = get(state, "positions", {}) or {}
    touched = ingest(state, batch, slot)
    TOUCHED = touched
    reconcile(state, batch, slot)
    prune(slot)
    try:
        tx_fee = as_int(state.tx_fee_lamports())
    except Exception:
        tx_fee = TX_FALLBACK
    if tx_fee <= 0:
        tx_fee = TX_FALLBACK
    equity = equity_value(state, tx_fee)
    if PEAK_EQUITY is None or equity > PEAK_EQUITY:
        PEAK_EQUITY = equity
    drawdown = 0.0
    if PEAK_EQUITY and PEAK_EQUITY > 0:
        drawdown = 1.0 - equity / PEAK_EQUITY
    orders = []
    for key in list(HOLDINGS.keys()):
        if len(orders) >= MAX_ORDERS:
            break
        holding = HOLDINGS[key]
        mint = holding["mint"]
        position = positions.get(mint)
        if position is None:
            continue
        token_amount = as_int(get(position, "token_amount"))
        if token_amount <= 0:
            continue
        curve = curves.get(mint)
        if curve is None:
            continue
        if bool(get(curve, "complete", False)):
            continue
        if should_exit(key, holding, curve, slot):
            orders.append(
                {
                    "side": "sell",
                    "mint": mint,
                    "token_amount": token_amount,
                    "max_slippage_bps": SELL_SLIPPAGE,
                }
            )
            PENDING[key] = {
                "side": "sell",
                "quote": holding["cost"],
                "mode": holding["mode"],
                "slot": slot,
            }
    if drawdown >= DRAWDOWN_HALT:
        return orders
    try:
        committed = as_int(state.committed_position_count())
    except Exception:
        committed = len(HOLDINGS) + len(PENDING)
    try:
        free_cash = as_int(state.free_cash_lamports())
    except Exception:
        free_cash = as_int(get(state, "cash"))
    slots_available = MAX_POSITIONS - committed
    if slots_available <= 0:
        return orders
    candidates = []
    for key in touched:
        mint = MINTS.get(key)
        if mint is None:
            continue
        curve = curves.get(mint)
        if curve is None:
            continue
        if bool(get(curve, "complete", False)):
            continue
        result = candidate_score(key, mint, curve, slot, "alpha")
        if result is not None:
            candidates.append((result[0], key, mint, "alpha"))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    for score, key, mint, mode in candidates:
        if len(orders) >= MAX_ORDERS:
            break
        if slots_available <= 0:
            break
        if key in PENDING or key in HOLDINGS:
            continue
        try:
            max_buy = as_int(state.max_buy_lamports(mint))
        except Exception:
            max_buy = 0
        if max_buy <= 0:
            continue
        curve = curves.get(mint)
        _, _, real_quote = curve_values(curve)
        reserve_cap = real_quote * RESERVE_BPS // 10_000
        desired = ALPHA_SIZE
        if score >= 2.0:
            desired = ALPHA_MAX
        if drawdown >= DRAWDOWN_LIMIT:
            desired = LOW_EQUITY_ALPHA_SIZE
        amount = min(desired, max_buy, reserve_cap)
        if amount < PROBE_MIN:
            continue
        if amount + tx_fee + CASH_BUFFER > free_cash:
            continue
        orders.append(
            {
                "side": "buy",
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": BUY_SLIPPAGE,
            }
        )
        PENDING[key] = {
            "side": "buy",
            "quote": amount,
            "mode": "alpha",
            "slot": slot,
        }
        free_cash -= amount + tx_fee
        slots_available -= 1
    completed = len(DONE)
    active = 0
    for key in HOLDINGS:
        if HOLDINGS[key]["cost"] >= 10_000_000:
            active += 1
    for key in PENDING:
        if PENDING[key]["side"] == "buy":
            if PENDING[key]["quote"] >= 10_000_000:
                active += 1
    needed = target_count(slot) - completed - active
    if slot - START_SLOT >= LATE_PROBE_SLOTS:
        needed = max(needed, GUARDRAIL_TARGET - completed - active)
    if needed <= 0 or slots_available <= 0:
        return orders
    probes = []
    for key in touched:
        if key in DONE:
            continue
        mint = MINTS.get(key)
        if mint is None:
            continue
        curve = curves.get(mint)
        if curve is None:
            continue
        if bool(get(curve, "complete", False)):
            continue
        result = candidate_score(key, mint, curve, slot, "probe")
        if result is not None:
            probes.append((result[0], key, mint))
    probes.sort(key=lambda item: (-item[0], item[1]))
    for score, key, mint in probes:
        if needed <= 0 or slots_available <= 0:
            break
        if len(orders) >= MAX_ORDERS:
            break
        if key in PENDING or key in HOLDINGS:
            continue
        try:
            max_buy = as_int(state.max_buy_lamports(mint))
        except Exception:
            max_buy = 0
        if max_buy < PROBE_MIN:
            continue
        curve = curves.get(mint)
        _, _, real_quote = curve_values(curve)
        reserve_cap = real_quote * RESERVE_BPS // 10_000
        amount = min(PROBE_SIZE, max_buy, reserve_cap)
        if amount < PROBE_MIN:
            continue
        if amount + tx_fee + CASH_BUFFER > free_cash:
            continue
        orders.append(
            {
                "side": "buy",
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": PROBE_SLIPPAGE,
            }
        )
        PENDING[key] = {
            "side": "buy",
            "quote": amount,
            "mode": "probe",
            "slot": slot,
        }
        free_cash -= amount + tx_fee
        slots_available -= 1
        needed -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
