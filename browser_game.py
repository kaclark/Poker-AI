"""Single-tab poker session for Pyodide, with no sockets or Python threads."""

from copy import deepcopy
import json
import random

from model_io import load_export, network_policy
from poker import MAX_BET, STARTING_CHIPS, opponent_label, table_events, table_opponents


class BrowserGame:
    def __init__(self, models, seed=None):
        self.models = models
        self.networks = {}
        self.seed_base = random.randrange(100_000_000) if seed is None else seed
        self.revision = 0
        self.turn_counter = 0
        self.hand = None
        self.current = None
        self.state = {}
        self.reset()

    def snapshot(self):
        return deepcopy({**self.state, "models": list(self.models), "revision": self.revision})

    @staticmethod
    def empty_opponents(count):
        return [{"actor": actor, "label": opponent_label(actor, count), "cards": [],
                 "folded": False, "all_in": False} for actor in [0, *range(2, count + 1)]]

    def reset(self):
        if self.state.get("phase") in ("playing", "decision"):
            raise ValueError("Finish this hand before starting a new game.")
        count = self.state.get("opponent_count", 1)
        self.state = {"phase": "ready", "balance": STARTING_CHIPS, "hands": 0,
                      "model": self.state.get("model", ("winner.pkl" if "winner.pkl" in self.models else next(iter(self.models), ""))),
                      "opponent_count": count, "difficulty": self.state.get("difficulty", "hard"),
                      "opponents": self.empty_opponents(count), "pot": 0, "board": [],
                      "human_hole": [], "model_hole": [], "street": "Ready to play", "legal": [],
                      "to_call": 0, "min_bet": 2, "max_bet": MAX_BET,
                      "turn_id": self.turn_counter, "history": [], "result": None, "error": None,
                      "human_folded": False, "raise_disabled_reason": None}
        self.hand = self.current = None
        self.revision += 1

    def deal(self, model, opponent_count=1, difficulty="hard"):
        state = self.state
        if state["phase"] in ("playing", "decision"):
            raise ValueError("A hand is already in progress.")
        if state["balance"] <= 0:
            raise ValueError("Game over. Start a new $200 game to play again.")
        if model not in self.models:
            raise ValueError("Choose one of the available models.")
        if model not in self.networks:
            self.networks[model] = load_export(self.models[model])
        seed = self.seed_base + state["hands"] + 1
        opponents = table_opponents(network_policy(self.networks[model]), opponent_count, difficulty, seed)
        self.policies = [opponents[0], None, *opponents[1:]]
        self.starting_chips = state["balance"]
        self.hand = table_events(opponent_count, seed, self.starting_chips)
        self.current = None
        state.update(phase="playing", model=model, hands=state["hands"] + 1, pot=0,
                     board=[], human_hole=[], model_hole=[], street="Dealing", legal=[],
                     result=None, error=None, history=[], human_folded=False,
                     opponent_count=opponent_count, difficulty=difficulty,
                     opponents=self.empty_opponents(opponent_count))
        self.revision += 1

    def step(self):
        """Advance one visible event; return the animation delay in milliseconds."""
        if self.state["phase"] != "playing":
            return 0
        if self.current and self.current["kind"] == "turn":
            event = self.current
            choice = self.policies[event["actor"]](event["features"], event["legal"])
            self.current = self.hand.send(choice)
        else:
            self.current = next(self.hand)
        event = self.current
        self.apply_event(event)
        self.revision += 1
        return 250 if event["kind"] in ("street", "action") and not self.state["human_folded"] else 0

    def apply_event(self, event):
        state = self.state
        kind = event["kind"]
        if kind == "start":
            state.update(human_hole=event["opponent_hole"], model_hole=[None, None],
                         pot=event["pot"], balance=self.starting_chips - 1)
            for opponent in state["opponents"]:
                opponent["cards"] = [None, None]
            state["history"].append(f"All {state['opponent_count'] + 1} players ante $1.")
        elif kind == "street":
            state.update(board=event["board"], pot=event["pot"],
                         street=("Preflop", "Flop", "Turn", "River")[event["street"]])
            state["history"].append(f"— {state['street']} —")
        elif kind == "turn":
            state.update(phase="playing", legal=[])
            if event["actor"] == 1:
                self.turn_counter += 1
                state.update(phase="decision", legal=event["legal"], turn_id=self.turn_counter,
                             to_call=event["to_call"], min_bet=event["min_bet"],
                             max_bet=event["max_bet"], raise_disabled_reason=event["raise_disabled_reason"])
        elif kind == "action":
            state["pot"] = event["pot"]
            actor = opponent_label(event["actor"], state["opponent_count"])
            if event["actor"] == 1:
                state["balance"] -= event["amount"]
                state["human_folded"] = event["action"] == "fold"
            else:
                opponent = next(item for item in state["opponents"] if item["actor"] == event["actor"])
                opponent.update(folded=event["action"] == "fold", all_in=event["all_in"])
            amount = f" ${event['amount']}" if event["amount"] else ""
            state["history"].append(f"{actor}: {event['action']}{amount}. Pot ${state['pot']}.")
        elif kind == "end":
            balance = self.starting_chips - event["result"]
            for opponent in state["opponents"]:
                if opponent["actor"] in event["revealed"]:
                    opponent["cards"] = event["revealed"][opponent["actor"]]
            state["model_hole"] = state["opponents"][0]["cards"]
            state.update(balance=balance, phase="gameover" if balance == 0 else "finished", legal=[],
                         result={"title": event["title"], "net": -event["result"],
                                 "detail": event["detail"], "winner": event["winner"],
                                 "winners": event["winners"]})
            state["history"].append(f"{event['title']}. Your net: ${-event['result']:+d}.")
            self.hand = self.current = None

    def act(self, action, amount, turn_id):
        state = self.state
        if state["phase"] != "decision" or type(turn_id) is not int or turn_id != state["turn_id"]:
            raise ValueError("That turn is no longer available.")
        if action not in state["legal"]:
            raise ValueError("Choose a legal action.")
        choice = action
        if action == "raise":
            if type(amount) is not int or not state["min_bet"] <= amount <= state["max_bet"]:
                raise ValueError(f"Bet a whole amount from ${state['min_bet']} to ${state['max_bet']}.")
            choice = (action, amount)
        self.current = self.hand.send(choice)
        state.update(phase="playing", legal=[])
        self.apply_event(self.current)
        self.revision += 1

    def command(self, request):
        """JSON boundary shared by the worker and native regression tests."""
        data = json.loads(request)
        command = data["command"]
        delay = 0
        if command == "deal":
            self.deal(data.get("model"), data.get("opponent_count", 1), data.get("difficulty", "hard"))
        elif command == "action":
            self.act(data.get("action"), data.get("amount"), data.get("turn_id"))
            delay = 250
        elif command == "reset":
            self.reset()
        elif command == "step":
            delay = self.step()
        elif command != "state":
            raise ValueError("Unknown table command.")
        return json.dumps({"state": self.snapshot(), "delay": delay})
