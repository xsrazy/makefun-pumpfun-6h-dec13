"""QUIET EDGE 31 - later probe confirmation.

Paper-replay bot for the pump.fun 6h task: the harness sends a hello
handshake (fees, limits), then streams each batch of curve events keyed
by slot; on_batch answers every batch with a list of orders (buy/sell
intents) for that slot. Deterministic: identical batches in identical
slot order always produce identical orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot

# QUIET EDGE 31 - LATER PROBE CONFIRMATION
SOL = 1_000_000_000
MAX_POSITIONS = 5
MAX_ORDERS = 16

# Sizing
ALPHA_SIZE = 260_000_000
ALPHA_MAX = 260_000_000
PROBE_SIZE = 10_000_000
PROBE_MIN = 10_000_000
RESERVE_BPS = 100
CASH_BUFFER = 80_000_000

# Execution
FEE_BPS = 125
BUY_SLIPPAGE = 200
PROBE_SLIPPAGE = 150
SELL_SLIPPAGE = 10_000
TX_FALLBACK = 105_000

# Alpha filters
WINDOW = 600
MIN_AGE = 300
MIN_RESERVE = 2_000_000_000
MAX_STALE = 1800
MIN_TRADES = 10
MIN_BUYERS = 6
MIN_NET_SOL = 800_000_000
MIN_BUY_RATIO = 0.72
MIN_RECENT_RATIO = 0.63
MAX_DOMINANCE = 0.3
MAX_CREATOR_SHARE = 0.15
MIN_MOMENTUM = 0.025
MAX_MOMENTUM = 0.1
ALPHA_CONFIRM = 0.006

# Probe filters: normal tier. Probes wait for a later slot (age >= 450)
# so the batch tape has enough confirmation before spending fees.
PROBE_MIN_AGE = 450
PROBE_MIN_RESERVE = 800_000_000
PROBE_MIN_TRADES = 5
PROBE_MIN_BUYERS = 3
PROBE_MIN_RATIO = 0.6
PROBE_MAX_DOMINANCE = 0.45
PROBE_MIN_NET = 100_000_000
PROBE_MIN_MOMENTUM = 0.01
PROBE_MAX_MOMENTUM = 0.08
PROBE_CONFIRM = 0.004
PROBE_LATE_MIN = 0.00
PROBE_LATE_RATIO = 0.55


# Alpha exits
STOP_LOSS = -0.15
TAKE_PROFIT = 0.30
TRAIL_START = 0.12
TRAIL_GIVEBACK = 0.085
MAX_HOLD = 2400
FLOW_EXIT_AGE = 300
FLOW_EXIT_RATIO = 0.25

# Probe exits: longer recovery window
PROBE_STOP = -0.07
PROBE_TARGET = 0.09
PROBE_MAX_HOLD = 2400
PROBE_FLOW_AGE = 450
PROBE_FLOW_RATIO = 0.3
PROBE_TRAIL_START = 0.05
PROBE_TRAIL_GIVEBACK = 0.03

# Participation
GUARDRAIL_TARGET = 21
PACING_SLOTS = 15_000
MAX_PROBES_OPEN = 2
MAX_PROBE_ATTEMPTS = 32
MAX_ALPHA_ENTRIES = 4
MAX_ATTEMPTS_PER_COIN = 1

# Reliability
PENDING_TIMEOUT = 20
COOLDOWN_SLOTS = 30
TAPE_LIMIT = 100
TAPE_EXPIRY = 2400
PRUNE_INTERVAL = 256
EMERGENCY_DD = 0.12
DEFENSIVE_DD = 0.05

# Persistent state carried across batches
TAPES = {}
MINTS = {}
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
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def integer(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def mint_key(value):
    return str(value)


def position_amount(position):
    return integer(get(position, "token_amount", 0))


def position_cost(position):
    return integer(get(position, "cost_lamports", 0))


def reserve_of(curve):
    return integer(get(
        curve, "real_sol_reserves",
        get(curve, "real_quote_reserves", 0)
    ))


def reserves_slot(curve):
    return integer(get(curve, "reserves_slot", 0))


def curve_age(curve, slot):
    return slot - integer(get(curve, "created_slot", 0))


def fee_of(state):
    # Per-transaction fee advertised in the hello handshake.
    fees = get(get(state, "hello", {}), "fees", {})
    return (
        integer(get(fees, "base_fee_lamports", 5000)) +
        integer(get(fees, "priority_fee_lamports", 100000))
    )


def ingest(state, batch, slot):
    """Fold one batch of events (at this slot) into the per-mint tapes."""
    touched = {}

    for event in get(batch, "events", []) or []:
        mint = get(event, "mint")
        if mint is None:
            continue

        key = mint_key(mint)
        touched[key] = mint
        MINTS[key] = mint

        if str(get(event, "type", "")) == "CompleteEvent":
            COMPLETED.add(key)
            continue

        creator = get(event, "creator")
        if creator is not None:
            CREATORS[key] = str(creator)

        if get(event, "is_buy") is None:
            continue

        curve = get(state, "curves", {}).get(mint)
        if curve is not None and bool(get(curve, "complete", False)):
            COMPLETED.add(key)
            continue

        buy = bool(get(event, "is_buy"))
        amount = integer(get(
            event, "sol_amount",
            get(event, "quote_amount", 0)
        ))

        if amount <= 0:
            continue

        q = integer(get(
            event, "virtual_sol_reserves",
            get(event, "virtual_quote_reserves", 0)
        ))
        t = integer(get(event, "virtual_token_reserves", 0))

        if q <= 0 or t <= 0:
            continue

        tape = TAPES.get(key)
        if tape is None:
            tape = {
                "trades": [],
                "last": slot,
                "creator": CREATORS.get(key, "")
            }
            TAPES[key] = tape

        tape["last"] = slot
        tape["creator"] = CREATORS.get(key, tape["creator"])

        tape["trades"].append((
            slot, buy, amount,
            str(get(event, "user", "")), q / t
        ))

        while len(tape["trades"]) > TAPE_LIMIT:
            tape["trades"].pop(0)

        while (
            tape["trades"] and
            tape["trades"][0][0] < slot - WINDOW
        ):
            tape["trades"].pop(0)

    return touched


def calculate_metrics(tape, slot):
    """Windowed flow metrics for one mint as of the current slot."""
    if not tape or not tape["trades"]:
        return None

    wallets = {}
    buy_volume = sell_volume = 0
    creator_volume = 0
    recent_buy = recent_sell = 0
    late_buy = late_sell = 0
    first_price = last_price = 0
    late_first = late_last = 0
    count = dominant = late_count = 0
    last_buy_slot = 0
    creator = tape["creator"]

    for s, buy, amount, user, price in tape["trades"]:
        if s < slot - WINDOW:
            continue

        if first_price == 0:
            first_price = price
        last_price = price
        count += 1
        recent = s >= slot - WINDOW // 3
        late = s >= slot - WINDOW // 2
        if late:
            if late_first == 0:
                late_first = price
            late_last = price
            late_count += 1

        if buy:
            buy_volume += amount
            wallets[user] = wallets.get(user, 0) + amount
            dominant = max(dominant, wallets[user])

            if creator and user == creator:
                creator_volume += amount

            last_buy_slot = s
            if recent:
                recent_buy += amount
            if late:
                late_buy += amount
        else:
            sell_volume += amount
            if recent:
                recent_sell += amount
            if late:
                late_sell += amount

    total = buy_volume + sell_volume
    recent_total = recent_buy + recent_sell
    late_total = late_buy + late_sell

    if not count or not first_price or not buy_volume:
        return None

    momentum = last_price / first_price - 1 if first_price else 0
    late_momentum = late_last / late_first - 1 if late_first else 0
    return {
        "count": count,
        "buyers": len(wallets),
        "net": buy_volume - sell_volume,
        "ratio": buy_volume / total if total else 0,
        "dominance": dominant / buy_volume if buy_volume else 1,
        "creator": creator_volume / buy_volume if buy_volume else 0,
        "recent": (
            recent_buy / recent_total
            if recent_total else 0
        ),
        "momentum": momentum,
        "late_momentum": late_momentum,
        "confirm_momentum": min(momentum, late_momentum),
        "late_ratio": late_buy / late_total if late_total else 0,
        "late_count": late_count,
        "last_buy_slot": last_buy_slot,
    }


def liquidation_value(curve, amount, tx_fee):
    if curve is None or amount <= 0:
        return 0

    q = reserve_of(curve)
    t = integer(get(curve, "real_token_reserves", 0))

    if q <= 0 or t <= 0:
        return 0

    gross = q * amount // (t + amount)
    fee = gross * FEE_BPS // 10_000
    return max(0, gross - fee - tx_fee)


def equity_value(state, tx_fee):
    equity = integer(get(state, "cash", 0))

    for mint, position in get(state, "positions", {}).items():
        equity += liquidation_value(
            get(state, "curves", {}).get(mint),
            position_amount(position),
            tx_fee
        )

    for intent in PENDING.values():
        if intent["side"] == "buy":
            equity -= intent["quote"] + tx_fee

    return equity


def target_count(slot):
    """Guardrail pacing: how many probe coins should be done by this slot."""
    if FIRST_SLOT is None:
        return 2

    elapsed = max(0, slot - FIRST_SLOT)
    return min(
        GUARDRAIL_TARGET,
        2 + elapsed * 20 // PACING_SLOTS
    )


def projected_probes():
    projected = len(QUALIFIED)
    for key, holding in HOLDINGS.items():
        if holding["mode"] == "probe" and holding["cost"] >= PROBE_MIN and key not in QUALIFIED:
            projected += 1
    for key, intent in PENDING.items():
        if intent["side"] == "buy" and intent["mode"] == "probe" and intent["quote"] >= PROBE_MIN and key not in QUALIFIED:
            projected += 1
    return projected


def prune(slot):
    global LAST_PRUNE

    if slot - LAST_PRUNE < PRUNE_INTERVAL:
        return

    LAST_PRUNE = slot

    for key in list(TAPES):
        if (
            slot - TAPES[key]["last"] > TAPE_EXPIRY
            or key in COMPLETED
        ):
            del TAPES[key]

    for key in list(COOLDOWN):
        if slot >= COOLDOWN[key]:
            del COOLDOWN[key]


def reconcile(state, batch, slot):
    """Match pending orders against the positions reported in this batch."""
    positions = get(state, "positions", {})
    curves = get(state, "curves", {})

    for key in list(PENDING):
        intent = PENDING[key]
        mint = intent["mint"]
        position = positions.get(mint)
        amount = position_amount(position) if position else 0
        curve = curves.get(mint)

        if curve is not None and bool(get(curve, "complete", False)):
            COMPLETED.add(key)

        if intent["side"] == "buy":
            if amount > 0:
                HOLDINGS[key] = {
                    "mint": mint,
                    "mode": intent["mode"],
                    "opened": slot,
                    "peak": -1.0,
                    "cost": position_cost(position),
                }
                TRADED.add(key)
                del PENDING[key]
                continue

        elif intent["side"] == "sell":
            if amount < intent["before"]:
                if amount == 0:
                    holding = HOLDINGS.get(key)

                    if (
                        holding
                        and holding["mode"] == "probe"
                        and holding["cost"] >= PROBE_MIN
                    ):
                        QUALIFIED.add(key)

                    HOLDINGS.pop(key, None)

                del PENDING[key]
                continue

        if slot - intent["slot"] >= PENDING_TIMEOUT or key in COMPLETED:
            del PENDING[key]
            COOLDOWN[key] = slot + COOLDOWN_SLOTS

    for mint, position in positions.items():
        key = mint_key(mint)

        if position_amount(position) <= 0:
            continue

        if key not in HOLDINGS:
            HOLDINGS[key] = {
                "mint": mint,
                "mode": "alpha",
                "opened": slot,
                "peak": -1.0,
                "cost": position_cost(position),
            }
            TRADED.add(key)
            PENDING.pop(key, None)

    for key in list(HOLDINGS):
        mint = HOLDINGS[key]["mint"]
        position = positions.get(mint)

        if position is not None and position_amount(position) > 0:
            continue

        curve = curves.get(mint)

        if key in COMPLETED or (
            curve is not None and bool(get(curve, "complete", False))
        ):
            COMPLETED.add(key)
            HOLDINGS.pop(key, None)
            PENDING.pop(key, None)


def eligible(state, mint, key, slot):
    if (
        key in COMPLETED
        or key in TRADED
        or key in QUALIFIED
        or key in PENDING
        or key in HOLDINGS
        or COOLDOWN.get(key, 0) > slot
        or ATTEMPTS.get(key, 0) >= MAX_ATTEMPTS_PER_COIN
    ):
        return None

    curve = get(state, "curves", {}).get(mint)

    if curve is None or bool(get(curve, "complete", False)):
        return None

    if curve_age(curve, slot) < PROBE_MIN_AGE:
        return None

    if slot - reserves_slot(curve) > MAX_STALE:
        return None

    if reserve_of(curve) < PROBE_MIN_RESERVE:
        return None

    if integer(get(curve, "real_token_reserves", 0)) <= 0:
        return None

    return curve


def make_candidate(state, mint, key, slot, allow_probe):
    """Score one mint for this slot; probe tier first, then alpha tier."""
    curve = eligible(state, mint, key, slot)
    tape = TAPES.get(key)

    if curve is None or tape is None:
        return None

    m = calculate_metrics(tape, slot)

    if m is None:
        return None

    momentum = m["momentum"]
    reserve = reserve_of(curve)
    age = curve_age(curve, slot)

    if allow_probe:
        probe = (
            reserve >= PROBE_MIN_RESERVE
            and m["count"] >= PROBE_MIN_TRADES
            and m["buyers"] >= PROBE_MIN_BUYERS
            and m["ratio"] >= PROBE_MIN_RATIO
            and m["net"] >= PROBE_MIN_NET
            and m["dominance"] <= PROBE_MAX_DOMINANCE
            and PROBE_MIN_MOMENTUM <= momentum <= PROBE_MAX_MOMENTUM
            and m["confirm_momentum"] >= PROBE_CONFIRM
            and m["late_momentum"] >= PROBE_LATE_MIN
            and m["late_ratio"] >= PROBE_LATE_RATIO
        )
        if probe:
            cap = reserve * RESERVE_BPS // 10_000

            if callable(get(state, "max_buy_lamports")):
                cap = min(
                    cap,
                    integer(state.max_buy_lamports(mint))
                )

            quote = min(PROBE_SIZE, cap)

            if quote >= PROBE_MIN:
                score = (
                    2 * m["ratio"]
                    + m["recent"]
                    + min(reserve / SOL, 20) * 0.04
                    - m["dominance"] * 2
                    - abs(momentum - 0.025) * 2
                )
                return (score, mint, key, "probe", quote)

    alpha = (
        ALPHA_ATTEMPTS < MAX_ALPHA_ENTRIES
        and age >= MIN_AGE
        and reserve >= MIN_RESERVE
        and m["count"] >= MIN_TRADES
        and m["buyers"] >= MIN_BUYERS
        and m["net"] >= MIN_NET_SOL
        and m["ratio"] >= MIN_BUY_RATIO
        and m["recent"] >= MIN_RECENT_RATIO
        and m["dominance"] <= MAX_DOMINANCE
        and m["creator"] <= MAX_CREATOR_SHARE
        and MIN_MOMENTUM <= momentum <= MAX_MOMENTUM
        and m["confirm_momentum"] >= ALPHA_CONFIRM
    )

    if not alpha:
        return None

    desired = min(
        ALPHA_MAX,
        ALPHA_SIZE + min(
            20_000_000,
            max(0, m["net"] // 40)
        )
    )
    quote = min(
        desired,
        reserve * RESERVE_BPS // 10_000
    )

    if callable(get(state, "max_buy_lamports")):
        quote = min(
            quote,
            integer(state.max_buy_lamports(mint))
        )

    if quote < 40_000_000:
        return None

    score = (
        4 * m["ratio"]
        + 2 * m["recent"]
        + 2 * min(m["net"] / max(reserve, 1), 0.2)
        + min(m["buyers"], 15) * 0.08
        - m["dominance"] * 2
        - max(0, momentum - 0.12) * 3
    )

    return (score, mint, key, "alpha", quote)


def on_batch(state, batch):
    """One batch in, orders out: exits first, then fresh entries."""
    global FIRST_SLOT, EQUITY_PEAK
    global PROBE_ATTEMPTS, ALPHA_ATTEMPTS

    slot = integer(get(batch, "slot", get(state, "slot", 0)))

    if FIRST_SLOT is None:
        FIRST_SLOT = slot

    tx_fee = fee_of(state)

    ingest(state, batch, slot)
    reconcile(state, batch, slot)
    prune(slot)

    positions = get(state, "positions", {})
    curves = get(state, "curves", {})
    equity = equity_value(state, tx_fee)

    if equity > EQUITY_PEAK:
        EQUITY_PEAK = equity

    drawdown = (
        max(0, (EQUITY_PEAK - equity) / EQUITY_PEAK)
        if EQUITY_PEAK > 0 else 0
    )
    emergency = drawdown >= EMERGENCY_DD
    defensive = drawdown >= DEFENSIVE_DD
    orders = []

    # 1. Exit positions: sell orders for holdings that hit their rules.
    for mint in sorted(positions.keys(), key=mint_key):
        if len(orders) >= MAX_ORDERS:
            break

        key = mint_key(mint)
        position = positions[mint]
        holding = HOLDINGS.get(key)

        if holding is None or key in PENDING:
            continue

        curve = curves.get(mint)

        if curve is None or bool(get(curve, "complete", False)):
            continue

        amount = position_amount(position)

        if amount <= 0:
            continue

        cost = max(holding["cost"], position_cost(position))

        if cost <= 0:
            continue

        value = liquidation_value(curve, amount, tx_fee)
        net_return = value / (cost + tx_fee) - 1
        holding["peak"] = max(holding["peak"], net_return)
        age = slot - holding["opened"]
        mode = holding["mode"]
        exit_now = emergency

        if mode == "probe":
            exit_now = exit_now or (
                net_return <= PROBE_STOP
                or net_return >= PROBE_TARGET
                or age >= PROBE_MAX_HOLD
            )
        else:
            exit_now = exit_now or (
                net_return <= STOP_LOSS
                or net_return >= TAKE_PROFIT
                or age >= MAX_HOLD
                or (
                    holding["peak"] >= TRAIL_START
                    and net_return <= holding["peak"] - TRAIL_GIVEBACK
                )
            )

            tape = TAPES.get(key)
            metrics = calculate_metrics(tape, slot) if tape else None

            if (
                metrics is not None
                and age >= FLOW_EXIT_AGE
                and metrics["recent"] < FLOW_EXIT_RATIO
                and net_return < 0.04
            ):
                exit_now = True

        if (
            age >= FLOW_EXIT_AGE
            and slot - reserves_slot(curve) > MAX_STALE
        ):
            exit_now = True

        if not exit_now:
            continue

        orders.append({
            "side": "sell",
            "mint": mint,
            "token_amount": amount,
            "max_slippage_bps": SELL_SLIPPAGE,
        })

        PENDING[key] = {
            "mint": mint,
            "side": "sell",
            "slot": slot,
            "mode": mode,
            "before": amount,
        }

    if emergency or len(orders) >= MAX_ORDERS:
        return orders

    # 2. Position and guardrail budget for new buy orders this slot.
    open_count = sum(
        1 for position in positions.values()
        if position_amount(position) > 0
    )
    pending_buys = sum(
        1 for intent in PENDING.values()
        if intent["side"] == "buy"
    )

    if callable(get(state, "committed_position_count")):
        occupied = max(
            open_count + pending_buys,
            integer(state.committed_position_count())
        )
    else:
        occupied = open_count + pending_buys

    free_positions = max(0, MAX_POSITIONS - occupied)

    if free_positions <= 0:
        return orders

    active_probes = sum(
        1 for holding in HOLDINGS.values()
        if holding["mode"] == "probe"
    )
    active_probes += sum(
        1 for intent in PENDING.values()
        if intent["side"] == "buy" and intent["mode"] == "probe"
    )

    projected = projected_probes()
    target = target_count(slot)

    allow_probe = (
        projected < GUARDRAIL_TARGET
        and active_probes < MAX_PROBES_OPEN
        and PROBE_ATTEMPTS < MAX_PROBE_ATTEMPTS
    )

    # 3. Free capital left for buy orders after pending intents + buffer.
    if callable(get(state, "free_cash_lamports")):
        available = integer(state.free_cash_lamports())
    else:
        available = integer(get(state, "cash", 0))

    for intent in PENDING.values():
        if intent["side"] == "buy":
            available -= intent["quote"] + tx_fee

    available -= CASH_BUFFER

    if available <= tx_fee:
        return orders

    probe_candidates = []
    alpha_candidates = []
    for key in sorted(TAPES.keys()):
        mint = MINTS.get(key)
        if mint is None:
            continue
        candidate = make_candidate(state, mint, key, slot, allow_probe)
        if candidate is None:
            continue
        mode = candidate[3]
        if mode == "probe":
            probe_candidates.append(candidate)
        elif not defensive:
            alpha_candidates.append(candidate)
    sort_key = lambda item: (-item[0], mint_key(item[1]))
    probe_candidates.sort(key=sort_key)
    alpha_candidates.sort(key=sort_key)
    candidates = probe_candidates + alpha_candidates

    # 5. Execute selected entries as buy orders, best score first.
    for score, mint, key, mode, quote in candidates:
        if free_positions <= 0 or len(orders) >= MAX_ORDERS:
            break

        if key in PENDING or key in HOLDINGS:
            continue

        if mode == "probe":
            if (
                not allow_probe
                or projected >= GUARDRAIL_TARGET
                or active_probes >= MAX_PROBES_OPEN
                or PROBE_ATTEMPTS >= MAX_PROBE_ATTEMPTS
            ):
                continue

        if mode == "alpha" and ALPHA_ATTEMPTS >= MAX_ALPHA_ENTRIES:
            continue

        curve = curves.get(mint)

        if curve is None or bool(get(curve, "complete", False)):
            continue

        if callable(get(state, "max_buy_lamports")):
            cap = integer(state.max_buy_lamports(mint))
        else:
            cap = reserve_of(curve) * RESERVE_BPS // 10_000

        quote = min(quote, cap)

        if mode == "probe" and quote < PROBE_MIN:
            continue

        if mode == "alpha" and quote < 40_000_000:
            continue

        if available < quote + tx_fee:
            continue

        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": quote,
            "max_slippage_bps": (
                PROBE_SLIPPAGE if mode == "probe"
                else BUY_SLIPPAGE
            ),
        })

        PENDING[key] = {
            "mint": mint,
            "side": "buy",
            "slot": slot,
            "mode": mode,
            "quote": quote,
            "before": 0,
        }

        ATTEMPTS[key] = ATTEMPTS.get(key, 0) + 1

        if mode == "probe":
            PROBE_ATTEMPTS += 1
            active_probes += 1
            projected += 1
        else:
            ALPHA_ATTEMPTS += 1

        available -= quote + tx_fee
        free_positions -= 1

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
