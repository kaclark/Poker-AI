"""Interactive table rules, independently of either user interface."""

import unittest
from unittest.mock import patch

from poker import play_table, table_opponents


def call(_features, _legal):
    return "call"


def raise_when_legal(_features, legal):
    return "raise" if "raise" in legal else "call"


class InteractiveTableTests(unittest.TestCase):
    def test_repeated_full_raises_remain_available_until_stack_limit(self):
        events = []
        play_table((raise_when_legal,), raise_when_legal, 0, 200, events.append)
        actions = [event for event in events if event["kind"] == "action"]
        self.assertGreater(sum(event["action"] == "raise" for event in actions), 2)
        turns = [event for event in events if event["kind"] == "turn"]
        for turn in turns:
            if turn["max_bet"] > 0:
                self.assertIn("raise", turn["legal"])
                self.assertIsNone(turn["raise_disabled_reason"])
            else:
                self.assertEqual(turn["legal"], ("fold", "call"))
                self.assertIn("needed to call", turn["raise_disabled_reason"])
        self.assertEqual(events[-1]["paid"], [200, 200])

    def test_six_opponents_cannot_exhaust_raises_before_human_turn(self):
        events = []

        def human(_features, legal):
            self.assertIn("raise", legal)
            turn = events[-1]
            self.assertEqual(turn["to_call"], 12)
            self.assertEqual(turn["balance"], 199)
            return "fold"

        play_table((raise_when_legal,) * 6, human, 2, 200, events.append)

    def test_checking_does_not_prevent_a_later_check_raise(self):
        events = []
        checked = False

        def check_then_raise(_features, legal):
            nonlocal checked
            if not checked:
                checked = True
                return "call"
            return raise_when_legal(_features, legal)

        play_table((check_then_raise,), raise_when_legal, 0, 200, events.append)
        actions = [event["action"] for event in events if event["kind"] == "action"]
        self.assertEqual(actions[:3], ["check", "bet", "raise"])

    def test_fold_is_legal_even_when_checking_is_free(self):
        turns = []

        def fold(_features, legal):
            turns.append(legal)
            return "fold"

        events = []
        net = play_table((call,), fold, 1, 200, events.append)
        self.assertIn("fold", turns[0])
        self.assertEqual(net, -1)
        self.assertFalse(events[-1]["showdown"])

    def test_one_to_six_opponents_conserve_chips_and_have_unique_cards(self):
        for count in range(1, 7):
            for stack in (1, 2, 5, 200):
                for seed in range(4):
                    with self.subTest(count=count, stack=stack, seed=seed):
                        events = []
                        net = play_table((raise_when_legal,) * count, raise_when_legal,
                                         seed, stack, events.append)
                        start, end = events[0], events[-1]
                        self.assertEqual(len(start["players"]), count + 1)
                        cards = [card for player in start["players"] for card in player["hole"]]
                        board = [event for event in events if event["kind"] == "street"][-1]["board"]
                        cards.extend(board)
                        self.assertEqual(len(cards), len(set(cards)))
                        self.assertTrue(all(1 <= paid <= stack for paid in end["paid"]))
                        self.assertEqual(sum(end["paid"]), sum(end["payouts"]))
                        self.assertEqual(net, end["payouts"][1] - end["paid"][1])
                        self.assertGreaterEqual(stack + net, 0)
                        self.assertEqual(len(board), 5)

    def test_split_pot_distributes_every_odd_chip(self):
        draws = [(6, 0), (8, 1), (6, 1), (10, 2), (2, 1), (3, 2),
                 (2, 0), (3, 1), (4, 2), (5, 3), (9, 0)]
        events = []
        with patch("poker.random.Random.shuffle", lambda _rng, deck: deck.__setitem__(slice(None), draws[::-1])):
            play_table((call, call), call, 0, 1, events.append)
        self.assertEqual(events[-1]["winners"], [0, 1])
        self.assertEqual(events[-1]["payouts"], [2, 1, 0])
        self.assertEqual(events[-1]["title"], "Split pot")

    def test_folded_players_do_not_act_again_or_win_pots(self):
        calls = []

        def fold(_features, _legal):
            calls.append(True)
            return "fold"

        events = []
        net = play_table((call,) * 5, fold, 1, 20, events.append)
        self.assertEqual(len(calls), 1)
        self.assertEqual(net, -1)
        self.assertNotIn(1, events[-1]["winners"])
        self.assertNotIn(1, events[-1]["active"])

    def test_difficulty_is_seeded_and_hard_always_uses_model(self):
        features, legal = (0.0,) * 12, ("fold", "call", "raise")
        for difficulty in ("easy", "normal", "hard"):
            first = table_opponents(raise_when_legal, 3, difficulty, 42)
            second = table_opponents(raise_when_legal, 3, difficulty, 42)
            actions = [[policy(features, legal) for _ in range(80)] for policy in first]
            self.assertEqual(actions, [[policy(features, legal) for _ in range(80)] for policy in second])
            if difficulty == "hard":
                self.assertTrue(all(action == "raise" for player in actions for action in player))
            else:
                self.assertGreater(len(set(actions[0])), 1)
                self.assertNotEqual(actions[0], actions[1])
        for count, difficulty in ((0, "hard"), (7, "hard"), (True, "hard"), (1, "unknown")):
            with self.assertRaises(ValueError):
                table_opponents(call, count, difficulty, 42)


if __name__ == "__main__":
    unittest.main()
