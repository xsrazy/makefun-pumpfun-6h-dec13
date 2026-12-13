"""QUIET EDGE 31: deterministic Pump.fun paper replay bot.

The hello message fixes capital and caps, each batch carries chain events for
one slot, and on_batch answers with the orders decided on that slot.  A quiet
tape filter admits a few larger alpha buys, while small delayed probes keep
the distinct-coin guardrail pacing ahead of schedule.  Identical hello and
batch streams always produce identical orders: no clock, no randomness, and
every tie is broken by mint address.
"""

import os
import sys

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
)
import makefun_bot  # noqa: E402

SOL = 1_000_000_000
MAX_POSITIONS = 5
MAX_ORDERS = 16
ALPHA_SIZE = 260_000_000
ALPHA_MAX = 260_000_000
PROBE_SIZE = 10_000_000
PROBE_MIN = 10_000_000
RESERVE_BPS = 100
CASH_BUFFER = 80_000_000
FEE_BPS = 125
BUY_SLIPPAGE = 200
PROBE_SLIPPAGE = 150
SELL_SLIPPAGE = 10_000
TX_FALLBACK = 105_000

WINDOW = 600
MIN_AGE = 300
MIN_RESERVE = 2_000_000_000
MAX_STALE = 1_800
MIN_TRADES = 10
MIN_BUYERS = 6
MIN_NET_SOL = 800_000_000
MIN_BUY_RATIO = 0.72
MIN_RECENT_RATIO = 0.63
MAX_DOMINANCE = 0.30
MAX_CREATOR_SHARE = 0.15
MIN_MOMENTUM = 0.025
MAX_MOMENTUM = 0.10
ALPHA_CONFIRM = 0.006

PROBE_MIN_AGE = 450
PROBE_MIN_RESERVE = 800_000_000
PROBE_MIN_TRADES = 5
PROBE_MIN_BUYERS = 3
PROBE_MIN_RATIO = 0.60
PROBE_MAX_DOMINANCE = 0.45
PROBE_MIN_NET = 100_000_000
PROBE_MIN_MOMENTUM = 0.01
PROBE_MAX_MOMENTUM = 0.08
PROBE_CONFIRM = 0.004
PROBE_LATE_MIN = 0
PROBE_LATE_RATIO = 0.55

ALPHA_STOP = -0.15
ALPHA_TP = 0.30
ALPHA_TRAIL_START = 0.12
ALPHA_GIVEBACK = 0.085
ALPHA_MAX_HOLD = 2_400
ALPHA_FLOW_AGE = 300
ALPHA_FLOW_RATIO = 0.25

PROBE_STOP = -0.07
PROBE_TARGET = 0.09
PROBE_MAX_HOLD = 2_400
PROBE_FLOW_AGE = 450
PROBE_FLOW_RATIO = 0.30
PROBE_TRAIL_START = 0.05
PROBE_GIVEBACK = 0.03

GUARDRAIL_TARGET = 21
PACING_SLOTS = 15_000
MAX_PROBES_OPEN = 2
MAX_PROBE_ATTEMPTS = 32
MAX_ALPHA_ENTRIES = 4
MAX_ATTEMPTS_PER_COIN = 1
PENDING_TIMEOUT = 20
COOLDOWN_SLOTS = 30
TAPE_LIMIT = 100
TAPE_EXPIRY = 2_400
PRUNE_INTERVAL = 256
EMERGENCY_DD = 0.12
DEFENSIVE_DD = 0.05
STALE_EXIT_AGE = 300
ALPHA_MIN_QUOTE = 40_000_000

# Tape rows are (slot, is_buy, lamports, user, price) with price quote/token.
TAPES = {}
MINTS = {}  # mint -> first slot seen
CREATORS = {}
PENDING = {}
HOLDINGS = {}
COMPLETED = set()
TRADED = set()
QUALIFIED = set()
ATTEMPTS = {}
COOLDOWN = {}
FIRST_SLOT = None
EQUITY_PEAK = 0
LAST_PRUNE = 0
PROBE_ATTEMPTS = 0
ALPHA_ATTEMPTS = 0


def get(obj, key, default=None):
    """Read key from a dict or an object, returning default when absent."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def integer(value, default=0):
    """Best-effort int conversion for u64 strings and plain numbers."""
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def tx_fee(state):
    fn = get(state, "tx_fee_lamports")
    if callable(fn):
        try:
            return integer(fn(), TX_FALLBACK)
        except Exception:
            return TX_FALLBACK
    return TX_FALLBACK


def curve_of(state, mint):
    curves = get(state, "curves", {}) or {}
    if isinstance(curves, dict):
        return curves.get(mint)
    return get(curves, mint)


def positions_of(state):
    positions = get(state, "positions", {}) or {}
    return positions if isinstance(positions, dict) else {}


def cash_of(state):
    cash = get(state, "cash")
    if cash is not None:
        return integer(cash)
    return integer(get(get(state, "account", {}), "cash_lamports"))


def ingest(state, batch, slot):
    """Fold this batch's events into the per-mint trade tapes."""
    for event in get(batch, "events", []) or []:
        mint = get(event, "mint")
        if not mint:
            continue
        MINTS.setdefault(mint, slot)
        creator = get(event, "creator")
        if creator:
            CREATORS[mint] = creator
        if get(event, "event") == "CompleteEvent":
            COMPLETED.add(mint)
            continue
        is_buy = get(event, "is_buy")
        if is_buy is None:
            continue
        curve = curve_of(state, mint)
        if mint in COMPLETED or get(curve, "complete"):
            continue
        amount = integer(get(event, "sol_amount"))
        if amount <= 0:
            amount = integer(get(event, "quote_amount"))
        if amount <= 0:
            continue
        quote_reserves = integer(get(event, "virtual_quote_reserves"))
        if quote_reserves <= 0:
            quote_reserves = integer(get(event, "virtual_sol_reserves"))
        token_reserves = integer(get(event, "virtual_token_reserves"))
        if quote_reserves <= 0 or token_reserves <= 0:
            continue
        event_slot = integer(get(event, "slot"), slot)
        tape = TAPES.setdefault(mint, [])
        tape.append(
            (event_slot, bool(is_buy), amount, get(event, "user"),
             quote_reserves / token_reserves)
        )
        if len(tape) > TAPE_LIMIT:
            del tape[: len(tape) - TAPE_LIMIT]
        cutoff = slot - WINDOW
        while tape and tape[0][0] < cutoff:
            tape.pop(0)


def metrics(mint, slot):
    """Summarise the trailing WINDOW slots of one mint's tape."""
    tape = [row for row in TAPES.get(mint, []) if slot - WINDOW <= row[0] <= slot]
    count = len(tape)
    empty = {
        "count": 0, "buyers": 0, "net": 0, "ratio": 0.0, "recent_ratio": 0.0,
        "dominance": 1.0, "creator_share": 0.0, "momentum": 0.0,
        "late_ratio": 0.0, "late_count": 0, "late_momentum": 0.0,
        "confirm": 0.0, "last_buy_slot": 0,
    }
    if not count:
        return empty
    buys = [row for row in tape if row[1]]
    buy_amount = sum(row[2] for row in buys)
    sell_amount = sum(row[2] for row in tape if not row[1])
    by_user = {}
    for row in buys:
        by_user[row[3]] = by_user.get(row[3], 0) + row[2]
    creator = CREATORS.get(mint)
    recent = [row for row in tape if row[0] >= slot - WINDOW // 3]
    late = [row for row in tape if row[0] >= slot - WINDOW // 2]

    def ratio(rows):
        total = sum(row[2] for row in rows)
        if not total:
            return 0.0
        return sum(row[2] for row in rows if row[1]) / total

    def momentum(rows):
        if len(rows) < 2 or rows[0][4] <= 0:
            return 0.0
        return rows[-1][4] / rows[0][4] - 1.0

    whole = momentum(tape)
    late_momentum = momentum(late)
    recent_momentum = momentum(recent)
    return {
        "count": count,
        "buyers": len(by_user),
        "net": buy_amount - sell_amount,
        "ratio": ratio(tape),
        "recent_ratio": ratio(recent),
        "dominance": (max(by_user.values()) / buy_amount) if buy_amount else 1.0,
        "creator_share": (by_user.get(creator, 0) / buy_amount)
        if creator and buy_amount else 0.0,
        "momentum": whole,
        "late_ratio": ratio(late),
        "late_count": len(late),
        "late_momentum": late_momentum,
        "confirm": min(recent_momentum, late_momentum),
        "last_buy_slot": max((row[0] for row in buys), default=0),
    }


def liquidation(state, mint, amount):
    """Net lamports a full sell should realise at the latest reserves."""
    if amount <= 0:
        return 0
    curve = curve_of(state, mint)
    quote_reserves = integer(get(curve, "virtual_quote_reserves"))
    token_reserves = integer(get(curve, "virtual_token_reserves"))
    if quote_reserves <= 0 or token_reserves <= 0:
        return 0
    gross = quote_reserves * amount // (token_reserves + amount)
    fee = gross * FEE_BPS // 10_000
    return max(0, gross - fee - tx_fee(state))


def equity(state):
    total = cash_of(state)
    for mint, holding in positions_of(state).items():
        total += liquidation(state, mint, integer(get(holding, "token_amount")))
    for pending in PENDING.values():
        if pending["side"] == "buy":
            total -= pending["quote"]
    return total


def target_count(slot):
    if FIRST_SLOT is None:
        return 2
    elapsed = max(0, slot - FIRST_SLOT)
    return min(GUARDRAIL_TARGET, 2 + elapsed * 20 // PACING_SLOTS)


def projected_probes():
    mints = set(QUALIFIED)
    for mint, holding in HOLDINGS.items():
        if holding["kind"] == "probe" and holding["cost"] >= PROBE_MIN:
            mints.add(mint)
    for mint, pending in PENDING.items():
        if (pending["side"] == "buy" and pending["kind"] == "probe"
                and pending["quote"] >= PROBE_MIN):
            mints.add(mint)
    return len(mints)


def prune(slot):
    global LAST_PRUNE
    if slot - LAST_PRUNE < PRUNE_INTERVAL:
        return
    LAST_PRUNE = slot
    for mint in list(TAPES):
        tape = TAPES[mint]
        if mint in COMPLETED or not tape or tape[-1][0] < slot - TAPE_EXPIRY:
            del TAPES[mint]
            if mint not in HOLDINGS and mint not in PENDING:
                MINTS.pop(mint, None)
    for mint in list(COOLDOWN):
        if COOLDOWN[mint] <= slot:
            del COOLDOWN[mint]


def reconcile(state, slot):
    """Match pending orders and unknown positions against the account."""
    positions = positions_of(state)
    shim_pending = {
        get(get(p, "order", {}), "mint")
        for p in (get(state, "pending", {}) or {}).values()
    }
    for mint in list(PENDING):
        pending = PENDING[mint]
        position = positions.get(mint)
        amount = integer(get(position, "token_amount")) if position else 0
        if pending["side"] == "buy":
            if amount > 0:
                HOLDINGS[mint] = {
                    "kind": pending["kind"],
                    "entry_slot": pending["slot"],
                    "peak": -1.0,
                    "cost": integer(get(position, "cost_lamports")),
                    "amount": amount,
                }
                TRADED.add(mint)
                del PENDING[mint]
            elif (slot - pending["slot"] >= PENDING_TIMEOUT
                    or mint in COMPLETED or mint not in shim_pending):
                del PENDING[mint]
                COOLDOWN[mint] = slot + COOLDOWN_SLOTS
        else:
            if amount < pending["amount_before"]:
                if amount == 0:
                    if (pending["kind"] == "probe"
                            and pending["cost_before"] >= PROBE_MIN):
                        QUALIFIED.add(mint)
                    HOLDINGS.pop(mint, None)
                elif mint in HOLDINGS:
                    HOLDINGS[mint]["amount"] = amount
                    HOLDINGS[mint]["cost"] = integer(
                        get(position, "cost_lamports"))
                del PENDING[mint]
            elif (slot - pending["slot"] >= PENDING_TIMEOUT
                    or mint in COMPLETED or mint not in shim_pending):
                del PENDING[mint]
                COOLDOWN[mint] = slot + COOLDOWN_SLOTS
    for mint, position in positions.items():
        amount = integer(get(position, "token_amount"))
        if amount <= 0:
            continue
        if mint in HOLDINGS:
            HOLDINGS[mint]["amount"] = amount
            cost = integer(get(position, "cost_lamports"))
            if cost > 0:
                HOLDINGS[mint]["cost"] = cost
        elif mint not in PENDING:
            HOLDINGS[mint] = {
                "kind": "alpha",
                "entry_slot": slot,
                "peak": -1.0,
                "cost": integer(get(position, "cost_lamports")),
                "amount": amount,
            }
            TRADED.add(mint)
    for mint in list(HOLDINGS):
        if mint not in positions and mint in COMPLETED and mint not in PENDING:
            holding = HOLDINGS.pop(mint)
            if holding["kind"] == "probe" and holding["cost"] >= PROBE_MIN:
                QUALIFIED.add(mint)


def eligible(state, mint, slot):
    """Common gate for any fresh entry; returns (curve, age, reserve)."""
    if (mint in COMPLETED or mint in TRADED or mint in QUALIFIED
            or mint in PENDING or mint in HOLDINGS):
        return None
    if COOLDOWN.get(mint, 0) > slot:
        return None
    if ATTEMPTS.get(mint, 0) >= MAX_ATTEMPTS_PER_COIN:
        return None
    curve = curve_of(state, mint)
    if curve is None or get(curve, "complete"):
        return None
    created = get(curve, "created_slot")
    if created is None:
        created = MINTS.get(mint, slot)
    age = slot - integer(created)
    if age < PROBE_MIN_AGE:
        return None
    if slot - integer(get(curve, "reserves_slot"), slot) > MAX_STALE:
        return None
    reserve = integer(get(curve, "real_quote_reserves"))
    if reserve < PROBE_MIN_RESERVE:
        return None
    if integer(get(curve, "real_token_reserves")) <= 0:
        return None
    return curve, age, reserve


def reserve_cap(state, mint, reserve):
    cap = reserve * RESERVE_BPS // 10_000
    fn = get(state, "max_buy_lamports")
    if callable(fn):
        try:
            cap = min(cap, integer(fn(mint)))
        except Exception:
            pass
    return cap


def candidate(state, mint, slot, allow_probe, defensive):
    """Score one mint as a probe first, then as an alpha buy."""
    gate = eligible(state, mint, slot)
    if gate is None:
        return None
    _curve, age, reserve = gate
    m = metrics(mint, slot)
    if allow_probe:
        if (age >= PROBE_MIN_AGE and reserve >= PROBE_MIN_RESERVE
                and m["count"] >= PROBE_MIN_TRADES
                and m["buyers"] >= PROBE_MIN_BUYERS
                and m["ratio"] >= PROBE_MIN_RATIO
                and m["dominance"] <= PROBE_MAX_DOMINANCE
                and m["net"] >= PROBE_MIN_NET
                and PROBE_MIN_MOMENTUM <= m["momentum"] <= PROBE_MAX_MOMENTUM
                and m["confirm"] >= PROBE_CONFIRM
                and m["late_count"] >= PROBE_LATE_MIN
                and m["late_ratio"] >= PROBE_LATE_RATIO):
            quote = min(PROBE_SIZE, reserve_cap(state, mint, reserve))
            if quote >= PROBE_MIN:
                score = (2.0 * m["ratio"] + m["recent_ratio"]
                         + min(reserve / SOL, 20.0) * 0.04
                         - m["dominance"] * 2.0
                         - abs(m["momentum"] - 0.025) * 2.0)
                return {"mint": mint, "kind": "probe", "quote": quote,
                        "score": score}
    if defensive or ALPHA_ATTEMPTS >= MAX_ALPHA_ENTRIES:
        return None
    if (age < MIN_AGE or reserve < MIN_RESERVE
            or m["count"] < MIN_TRADES or m["buyers"] < MIN_BUYERS
            or m["net"] < MIN_NET_SOL or m["ratio"] < MIN_BUY_RATIO
            or m["recent_ratio"] < MIN_RECENT_RATIO
            or m["dominance"] > MAX_DOMINANCE
            or m["creator_share"] > MAX_CREATOR_SHARE
            or not MIN_MOMENTUM <= m["momentum"] <= MAX_MOMENTUM
            or m["confirm"] < ALPHA_CONFIRM):
        return None
    desired = min(ALPHA_MAX,
                  ALPHA_SIZE + min(20_000_000, max(0, m["net"] // 40)))
    quote = min(desired, reserve_cap(state, mint, reserve))
    if quote < ALPHA_MIN_QUOTE:
        return None
    score = (4.0 * m["ratio"] + 2.0 * m["recent_ratio"]
             + 2.0 * min(m["net"] / reserve, 0.2)
             + min(m["buyers"], 15) * 0.08
             - m["dominance"] * 2.0
             - max(0.0, m["momentum"] - 0.12) * 3.0)
    return {"mint": mint, "kind": "alpha", "quote": quote, "score": score}


def exit_orders(state, slot):
    orders = []
    for mint in sorted(positions_of(state)):
        if len(orders) >= MAX_ORDERS or mint in PENDING or mint in COMPLETED:
            continue
        position = positions_of(state)[mint]
        amount = integer(get(position, "token_amount"))
        cost = integer(get(position, "cost_lamports"))
        holding = HOLDINGS.get(mint)
        if amount <= 0 or cost <= 0 or holding is None:
            continue
        value = liquidation(state, mint, amount)
        ret = value / cost - 1.0
        holding["peak"] = max(holding["peak"], ret)
        hold_age = slot - holding["entry_slot"]
        curve = curve_of(state, mint)
        stale_age = slot - metrics(mint, slot)["last_buy_slot"]
        # No buy for 300 slots: the tape has gone quiet; leave either kind.
        leave = stale_age >= STALE_EXIT_AGE
        if holding["kind"] == "probe":
            flow = (hold_age >= PROBE_FLOW_AGE and ret < 0.04
                    and metrics(mint, slot)["recent_ratio"] < PROBE_FLOW_RATIO)
            leave = (leave or ret <= PROBE_STOP or ret >= PROBE_TARGET
                     or hold_age >= PROBE_MAX_HOLD or flow)
        else:
            flow = (hold_age >= ALPHA_FLOW_AGE and ret < 0.04
                    and metrics(mint, slot)["recent_ratio"] < ALPHA_FLOW_RATIO)
            trail = (holding["peak"] >= ALPHA_TRAIL_START
                     and holding["peak"] - ret >= ALPHA_GIVEBACK)
            leave = (leave or ret <= ALPHA_STOP or ret >= ALPHA_TP
                     or hold_age >= ALPHA_MAX_HOLD or trail or flow)
        if not leave:
            continue
        orders.append({
            "side": "sell",
            "mint": mint,
            "token_amount": amount,
            "max_slippage_bps": SELL_SLIPPAGE,
        })
        PENDING[mint] = {
            "side": "sell", "kind": holding["kind"], "slot": slot,
            "amount_before": amount, "cost_before": cost, "quote": 0,
        }
    return orders


def on_batch(state, batch):
    """Answer one batch: exits first, then ranked fresh entries."""
    global FIRST_SLOT, EQUITY_PEAK, PROBE_ATTEMPTS, ALPHA_ATTEMPTS
    slot = integer(get(batch, "slot"), integer(get(state, "slot")))
    if FIRST_SLOT is None:
        FIRST_SLOT = slot
    ingest(state, batch, slot)
    reconcile(state, slot)
    prune(slot)

    current = equity(state)
    EQUITY_PEAK = max(EQUITY_PEAK, current)
    drawdown = (EQUITY_PEAK - current) / EQUITY_PEAK if EQUITY_PEAK > 0 else 0.0
    emergency = drawdown >= EMERGENCY_DD
    defensive = drawdown >= DEFENSIVE_DD

    orders = exit_orders(state, slot)
    if emergency or len(orders) >= MAX_ORDERS:
        return orders

    committed_fn = get(state, "committed_position_count")
    if callable(committed_fn):
        try:
            occupied = integer(committed_fn())
        except Exception:
            occupied = len(positions_of(state))
    else:
        occupied = len(positions_of(state)) + sum(
            1 for p in PENDING.values() if p["side"] == "buy")
    free_positions = MAX_POSITIONS - occupied
    if free_positions <= 0:
        return orders

    active_probes = len({
        mint for mint, h in HOLDINGS.items() if h["kind"] == "probe"
    } | {
        mint for mint, p in PENDING.items()
        if p["side"] == "buy" and p["kind"] == "probe"
    })
    # Probe shape wins candidate generation until the guardrail is projected
    # full; the pacing target only gates how many probes execute by now.
    allow_probe = (projected_probes() < GUARDRAIL_TARGET
                   and active_probes < MAX_PROBES_OPEN
                   and PROBE_ATTEMPTS < MAX_PROBE_ATTEMPTS)

    free_cash_fn = get(state, "free_cash_lamports")
    if callable(free_cash_fn):
        try:
            available = integer(free_cash_fn()) - CASH_BUFFER
        except Exception:
            available = cash_of(state) - CASH_BUFFER
    else:
        pending_buys = sum(p["quote"] for p in PENDING.values()
                           if p["side"] == "buy")
        available = cash_of(state) - pending_buys - CASH_BUFFER
    # Sells decided above are still in flight; their proceeds are not cash yet.
    for order in orders:
        available -= tx_fee(state)

    candidates = []
    batch_mints = {get(e, "mint") for e in get(batch, "events", []) or []}
    for mint in list(batch_mints):
        found = candidate(state, mint, slot, allow_probe, defensive)
        if found is not None:
            candidates.append(found)
    candidates.sort(key=lambda c: (-c["score"], c["mint"]))

    for found in candidates:
        if free_positions <= 0 or len(orders) >= MAX_ORDERS:
            break
        kind = found["kind"]
        if kind == "probe":
            if (active_probes >= MAX_PROBES_OPEN
                    or PROBE_ATTEMPTS >= MAX_PROBE_ATTEMPTS
                    or projected_probes() >= target_count(slot)):
                continue
            minimum = PROBE_MIN
            slippage = PROBE_SLIPPAGE
        else:
            if ALPHA_ATTEMPTS >= MAX_ALPHA_ENTRIES:
                continue
            minimum = ALPHA_MIN_QUOTE
            slippage = BUY_SLIPPAGE
        quote = min(found["quote"], available)
        if quote < minimum:
            continue
        mint = found["mint"]
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": quote,
            "max_slippage_bps": slippage,
        })
        PENDING[mint] = {
            "side": "buy", "kind": kind, "slot": slot, "quote": quote,
            "amount_before": 0, "cost_before": 0,
        }
        ATTEMPTS[mint] = ATTEMPTS.get(mint, 0) + 1
        TRADED.add(mint)
        available -= quote + tx_fee(state)
        free_positions -= 1
        if kind == "probe":
            PROBE_ATTEMPTS += 1
            active_probes += 1
        else:
            ALPHA_ATTEMPTS += 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
