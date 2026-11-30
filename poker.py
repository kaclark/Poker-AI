"""Small heads-up, fixed-limit Texas Hold'em environment for NEAT experiments."""

from __future__ import annotations

from collections import Counter
from itertools import combinations
import random
from typing import Callable

Card = tuple[int, int]  # rank 2..14, suit 0..3
Action = str | tuple[str, int]
Policy = Callable[[tuple[float, ...], tuple[str, ...]], Action]
EventSink = Callable[[dict], None]
STREETS = (0, 3, 1, 1)  # community cards dealt before each betting round
BET_SIZE = (2, 2, 4, 4)
MAX_BET = 100
STARTING_CHIPS = 200
MAX_OPPONENTS = 6
DIFFICULTIES = {"easy": 0.55, "normal": 0.20, "hard": 0.0}
FEATURE_NAMES = (
    "high_hole_rank", "low_hole_rank", "pocket_pair", "suited",
    "street", "made_hand_category", "board_has_pair", "board_max_suit_count",
    "call_cost_over_pot", "pot_size", "raise_available", "acting_first",
)


def rank_five(cards: tuple[Card, ...]) -> tuple[int, ...]:
    """Comparable poker rank: category 0..8 followed by tie breakers."""
    ranks = [rank for rank, _ in cards]
    counts = Counter(ranks)
    groups = sorted(((count, rank) for rank, count in counts.items()), reverse=True)
    flush = len({suit for _, suit in cards}) == 1
    unique = set(ranks)
    if 14 in unique:
        unique.add(1)
    straight = max((high for high in range(5, 15)
                    if all(rank in unique for rank in range(high - 4, high + 1))), default=0)
    if flush and straight:
        return (8, straight)
    if groups[0][0] == 4:
        return (7, groups[0][1], groups[1][1])
    if groups[0][0] == 3 and groups[1][0] == 2:
        return (6, groups[0][1], groups[1][1])
    if flush:
        return (5, *sorted(ranks, reverse=True))
    if straight:
        return (4, straight)
    if groups[0][0] == 3:
        return (3, groups[0][1], *sorted((r for r in ranks if r != groups[0][1]), reverse=True))
    pairs = sorted((rank for rank, count in counts.items() if count == 2), reverse=True)
    if len(pairs) == 2:
        kicker = next(rank for rank in ranks if rank not in pairs)
        return (2, *pairs, kicker)
    if pairs:
        return (1, pairs[0], *sorted((r for r in ranks if r != pairs[0]), reverse=True))
    return (0, *sorted(ranks, reverse=True))


def best_hand(cards: tuple[Card, ...]) -> tuple[int, ...]:
    if len(cards) < 5:
        raise ValueError("A poker hand needs at least five cards")
    return max(rank_five(hand) for hand in combinations(cards, 5))


def observation(hole: tuple[Card, Card], board: tuple[Card, ...], street: int,
                to_call: int, pot: int, can_raise: bool, acting_first: bool) -> tuple[float, ...]:
    ranks = sorted((hole[0][0], hole[1][0]), reverse=True)
    board_counts = Counter(rank for rank, _ in board)
    board_suits = Counter(suit for _, suit in board)
    made = best_hand(hole + board)[0] if len(board) >= 3 else 0
    return (
        ranks[0] / 14, ranks[1] / 14, float(ranks[0] == ranks[1]),
        float(hole[0][1] == hole[1][1]), street / 3, made / 8,
        float(any(count > 1 for count in board_counts.values())),
        max(board_suits.values(), default=0) / 5,
        to_call / max(pot, 1), min(pot / 40, 1),
        float(can_raise), float(acting_first),
    )


def baseline_policy(style: str, rng: random.Random) -> Policy:
    """Simple stochastic opponent. It sees only its own cards and public information."""
    if style not in {"tight", "loose"}:
        raise ValueError(f"Unknown baseline style: {style}")

    def decide(features: tuple[float, ...], legal: tuple[str, ...]) -> str:
        high, low, pair, suited, street, made = features[:6]
        strength = (high + low) / 2 + 0.28 * pair + 0.07 * suited
        if street > 0:
            strength = 0.22 * strength + 0.78 * made
        threshold = 0.54 if style == "tight" else 0.38
        if "fold" in legal and strength < threshold and rng.random() < (0.85 if style == "tight" else 0.45):
            return "fold"
        if "raise" in legal and strength > threshold + 0.19 and rng.random() < 0.65:
            return "raise"
        return "call"

    return decide


def play_hand(policy: Policy, seed: int, style: str = "tight",
              on_event: EventSink | None = None,
              opponent_policy: Policy | None = None,
              effective_stack: int | None = None) -> int:
    """Return agent net chips; policies may return ('raise', chips) for a sized bet.

    String actions retain fixed-limit sizes. Sized bets range from the street
    minimum to MAX_BET; there is still only one bet per street. An optional
    effective stack caps both players' contributions, including the ante.
    Matched all-ins run out the board without further decisions or side pots.
    """
    if effective_stack is not None and (type(effective_stack) is not int or effective_stack < 1):
        raise ValueError("Effective stack must be a positive whole-chip amount")
    rng = random.Random(seed)
    deck = [(rank, suit) for suit in range(4) for rank in range(2, 15)]
    rng.shuffle(deck)
    holes = ((deck.pop(), deck.pop()), (deck.pop(), deck.pop()))
    board: tuple[Card, ...] = ()
    paid = [1, 1]
    pot = 2
    opponent = opponent_policy if opponent_policy is not None else baseline_policy(style, rng)

    def emit(kind: str, **details):
        if on_event is not None:
            on_event({"kind": kind, **details})

    emit("start", seed=seed, style=style, agent_hole=holes[0],
         opponent_hole=holes[1], pot=pot)

    for street, new_cards in enumerate(STREETS):
        board += tuple(deck.pop() for _ in range(new_cards))
        emit("street", street=street, board=board, pot=pot)
        actor = seed % 2  # rotate position across evaluation hands
        first_actor = actor
        street_paid = [0, 0]
        raises = 0
        checks = 0
        while True:
            if effective_stack is not None and paid == [effective_stack, effective_stack]:
                break
            other = 1 - actor
            to_call = street_paid[other] - street_paid[actor]
            max_bet = MAX_BET if effective_stack is None else min(
                MAX_BET, effective_stack - paid[actor] - to_call, effective_stack - paid[other])
            min_bet = min(BET_SIZE[street], max_bet)
            can_raise = raises == 0 and max_bet > 0
            legal = ("fold", "call") if to_call else ("call",)
            if can_raise:
                legal += ("raise",)
            features = observation(holes[actor], board, street, to_call, pot,
                                   can_raise, actor == first_actor)
            emit("turn", actor=actor, legal=legal, to_call=to_call,
                 min_bet=min_bet, max_bet=max_bet)
            choice = policy(features, legal) if actor == 0 else opponent(features, legal)
            bet_size = min(BET_SIZE[street], max_bet)
            if isinstance(choice, tuple):
                if (len(choice) != 2 or choice[0] != "raise"
                        or type(choice[1]) is not int
                        or not min_bet <= choice[1] <= max_bet or choice[1] <= 0):
                    raise ValueError(f"Sized bets must be ('raise', whole chips from {min_bet} to {max_bet})")
                action, bet_size = choice
            else:
                action = choice
            if action not in legal:
                raise ValueError(f"Illegal action {action!r}; legal actions: {legal}")
            if action == "fold":
                result = -paid[0] if actor == 0 else pot - paid[0]
                emit("action", actor=actor, action=action, amount=0, pot=pot)
                emit("end", result=result, winner=other, showdown=False)
                return result
            if action == "raise":
                amount = to_call + bet_size
                street_paid[actor] += amount
                paid[actor] += amount
                pot += amount
                raises += 1
                checks = 0
            elif to_call:
                amount = to_call
                street_paid[actor] += to_call
                paid[actor] += to_call
                pot += to_call
                emit("action", actor=actor, action="call", amount=amount, pot=pot)
                break
            else:
                amount = 0
                checks += 1
                emit("action", actor=actor, action="check", amount=0, pot=pot)
                if checks == 2:
                    break
            if action == "raise":
                emit("action", actor=actor, action="raise" if to_call else "bet",
                     amount=amount, pot=pot)
            actor = other

    agent_hand = best_hand(holes[0] + board)
    opponent_hand = best_hand(holes[1] + board)
    winner = 0 if agent_hand > opponent_hand else 1 if agent_hand < opponent_hand else None
    result = (pot - paid[0] if winner == 0 else -paid[0] if winner == 1
              else pot // 2 - paid[0])
    emit("end", result=result, winner=winner, showdown=True,
         opponent_hole=holes[1], agent_hand=agent_hand, opponent_hand=opponent_hand)
    return result


def opponent_label(actor: int, count: int) -> str:
    if actor == 1:
        return "You"
    return "Model" if count == 1 else f"Model {1 if actor == 0 else actor}"


def table_opponents(policy: Policy, count: int, difficulty: str, seed: int) -> tuple[Policy, ...]:
    """Vary model use with reproducible mistakes; these are not strength ratings."""
    if type(count) is not int or not 1 <= count <= MAX_OPPONENTS:
        raise ValueError(f"Choose 1–{MAX_OPPONENTS} opponents.")
    if not isinstance(difficulty, str) or difficulty not in DIFFICULTIES:
        raise ValueError("Choose Easy, Normal, or Hard difficulty.")
    opponents = []
    for index in range(count):
        rng = random.Random(seed + 10_007 * (index + 1))

        def decide(features, legal, rng=rng):
            if rng.random() < DIFFICULTIES[difficulty]:
                return rng.choice(legal)
            return policy(features, legal)

        opponents.append(decide)
    return tuple(opponents)


def play_table(opponents: tuple[Policy, ...], human: Policy, seed: int,
               effective_stack: int, on_event: EventSink | None = None) -> int:
    """Drive the shared table engine with synchronous policies (desktop play)."""
    policies = [opponents[0], human, *opponents[1:]] if opponents else []
    hand = table_events(len(opponents), seed, effective_stack)
    event = next(hand)
    while True:
        if on_event:
            on_event(event)
        if event["kind"] == "end":
            return -event["result"]
        if event["kind"] == "turn":
            choice = policies[event["actor"]](event["features"], event["legal"])
            event = hand.send(choice)
        else:
            event = next(hand)


def table_events(count: int, seed: int, effective_stack: int,
                 human_actors: frozenset[int] = frozenset({1})):
    """Yield table events; send an action back for each turn event.

    Seat 1 is human by default; human_actors allows shared tables to assign
    additional human seats. Equal effective stacks avoid side pots. Raises have no per-street count limit. A short all-in
    does not reopen raising for players who already acted. Training continues
    to use play_hand's original rules and observation shape.
    """
    if type(count) is not int or not 1 <= count <= MAX_OPPONENTS:
        raise ValueError(f"Choose 1–{MAX_OPPONENTS} opponents.")
    if type(effective_stack) is not int or effective_stack < 1:
        raise ValueError("Effective stack must be a positive whole-chip amount")
    seats = count + 1
    rng = random.Random(seed)
    deck = [(rank, suit) for suit in range(4) for rank in range(2, 15)]
    rng.shuffle(deck)
    holes = [tuple(deck.pop() for _ in range(2)) for _ in range(seats)]
    board: tuple[Card, ...] = ()
    paid = [1] * seats
    active = set(range(seats))
    pot = seats

    def finish(showdown):
        ranks = {actor: best_hand(holes[actor] + board) for actor in active} if showdown else {}
        best = max(ranks.values()) if ranks else None
        winners = sorted(actor for actor in active if not showdown or ranks[actor] == best)
        payouts = [0] * seats
        share, remainder = divmod(pot, len(winners))
        for actor in winners:
            payouts[actor] = share
        # Give odd chips clockwise from the first seat, deterministically.
        order = sorted(winners, key=lambda actor: (actor - seed) % seats)
        for actor in order[:remainder]:
            payouts[actor] += 1
        net = payouts[1] - paid[1]
        title = ("You win" if winners == [1] else "Split pot" if len(winners) > 1
                 else f"{opponent_label(winners[0], count)} wins")
        categories = ("high card", "pair", "two pair", "three of a kind", "straight",
                      "flush", "full house", "four of a kind", "straight flush")
        detail = "The hand ended with a fold."
        if showdown:
            human_text = f"Your {categories[ranks[1][0]]}." if 1 in ranks else "You folded."
            detail = f"{human_text} Winning hand: {categories[best[0]]}."
        return dict(kind="end", result=-net, winner=winners[0] if len(winners) == 1 else None,
                    winners=winners, showdown=showdown, paid=paid.copy(), payouts=payouts,
                    active=sorted(active), opponent_count=count, title=title, detail=detail,
                    revealed={actor: holes[actor] for actor in active if actor != 1} if showdown else {})

    yield dict(kind="start", seed=seed, agent_hole=holes[0], opponent_hole=holes[1], pot=pot,
               players=[{"actor": actor, "hole": hole} for actor, hole in enumerate(holes)])
    for street, new_cards in enumerate(STREETS):
        board += tuple(deck.pop() for _ in range(new_cards))
        yield dict(kind="street", street=street, board=board, pot=pot)
        street_paid = [0] * seats
        target = 0
        last_raise = BET_SIZE[street]
        raise_rights = active.copy()
        pending = {actor for actor in active if paid[actor] < effective_stack}
        actor = seed % seats
        if pending:
            while actor not in pending:
                actor = (actor + 1) % seats
        first_actor = actor
        while pending:
            if actor not in pending:
                actor = (actor + 1) % seats
                continue
            to_call = target - street_paid[actor]
            max_bet = min(MAX_BET, effective_stack - paid[actor] - to_call)
            min_bet = min(last_raise, max_bet)
            raise_disabled_reason = None
            if max_bet <= 0:
                raise_disabled_reason = "Your remaining chips are needed to call."
            elif actor not in raise_rights:
                raise_disabled_reason = "A short all-in did not reopen raising."
            elif not any(paid[other] < effective_stack for other in active - {actor}):
                raise_disabled_reason = "All remaining opponents are all-in."
            can_raise = raise_disabled_reason is None
            legal = ("fold", "call") if actor in human_actors or to_call else ("call",)
            if can_raise:
                legal += ("raise",)
            features = observation(holes[actor], board, street, to_call, pot, can_raise, actor == first_actor)
            choice = yield dict(kind="turn", actor=actor, legal=legal, to_call=to_call, min_bet=min_bet,
                                max_bet=max_bet, raise_disabled_reason=raise_disabled_reason,
                                balance=effective_stack - paid[actor], features=features)
            increment = min_bet
            if isinstance(choice, tuple):
                if (len(choice) != 2 or choice[0] != "raise" or type(choice[1]) is not int
                        or not 0 < min_bet <= choice[1] <= max_bet):
                    raise ValueError(f"Raise by a whole amount from ${min_bet} to ${max_bet}.")
                action, increment = choice
            else:
                action = choice
            if action not in legal:
                raise ValueError(f"Illegal action {action!r}; legal actions: {legal}")
            pending.discard(actor)
            if action == "fold":
                active.remove(actor)
                raise_rights.discard(actor)
                yield dict(kind="action", actor=actor, action="fold", amount=0, pot=pot, all_in=False)
                if len(active) == 1:
                    yield finish(False)
                    return
            else:
                amount = to_call + increment if action == "raise" else to_call
                paid[actor] += amount
                street_paid[actor] += amount
                pot += amount
                if action == "raise":
                    target = street_paid[actor]
                    if increment >= last_raise:
                        last_raise = increment
                        raise_rights = active - {actor}
                    else:
                        raise_rights.discard(actor)
                    pending = {other for other in active - {actor} if paid[other] < effective_stack}
                else:
                    raise_rights.discard(actor)
                name = ("raise" if to_call else "bet") if action == "raise" else "call" if to_call else "check"
                yield dict(kind="action", actor=actor, action=name, amount=amount, pot=pot,
                           all_in=paid[actor] == effective_stack)
            actor = (actor + 1) % seats
    yield finish(True)
