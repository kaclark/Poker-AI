"""Browser sessions and HTTP boundaries, without a desktop dependency."""

import http.client
import json
import threading
import time
import unittest

from poker import play_hand
from web import GameSession, PokerServer, load_policy


def always_bet(_features, legal):
    return "raise" if "raise" in legal else "call"


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.game = GameSession(policy_loader=lambda _name: always_bet, pace=0)

    def tearDown(self):
        self.game.close()

    def wait_for(self, *phases):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            state = self.game.snapshot()
            if state["phase"] in phases:
                return state
            time.sleep(0.002)
        self.fail(f"Session did not reach {phases}: {self.game.snapshot()}")

    def test_bankroll_game_over_and_restart(self):
        seed = next(seed for seed in range(100) if play_hand(
            always_bet, seed, opponent_policy=lambda _features, _legal: "call", effective_stack=2) == 2)
        self.game.seed_base = seed - 1
        self.game.state["balance"] = 2
        self.game.deal("test.pkl")
        state = self.wait_for("decision")
        self.assertEqual(state["model_hole"], [None, None])
        self.assertEqual(state["balance"], 1)
        self.game.act("call", None, state["turn_id"])
        end = self.wait_for("gameover")
        self.assertEqual(end["balance"], 0)
        self.assertEqual(end["legal"], [])
        self.assertNotIn(None, end["model_hole"])
        with self.assertRaises(ValueError):
            self.game.deal("test.pkl")
        self.game.reset()
        self.assertEqual(self.game.snapshot()["balance"], 200)
        self.assertEqual(self.game.snapshot()["hands"], 0)
        self.assertEqual(self.game.snapshot()["phase"], "ready")

    def test_invalid_amounts_and_duplicate_actions_do_not_spend_chips(self):
        self.game.seed_base = 0  # human acts first on seed 1
        self.game.deal("test.pkl")
        state = self.wait_for("decision")
        turn = state["turn_id"]
        for amount in (0, -1, 101, 2.5, True):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                self.game.act("raise", amount, turn)
            self.assertEqual(self.game.snapshot()["balance"], 199)
        with self.assertRaises(ValueError):
            self.game.reset()
        with self.assertRaises(ValueError):
            self.game.deal("test.pkl")
        self.game.act("raise", 100, turn)
        with self.assertRaises(ValueError):
            self.game.act("raise", 100, turn)
        state = self.wait_for("decision", "finished", "gameover")
        if state["phase"] == "decision":
            self.assertLessEqual(state["max_bet"], state["balance"])

    def test_fold_keeps_model_cards_hidden_and_only_loses_committed_chips(self):
        self.game.seed_base = 1  # model acts first on seed 2
        self.game.deal("test.pkl")
        state = self.wait_for("decision")
        self.game.act("fold", None, state["turn_id"])
        end = self.wait_for("finished")
        self.assertEqual(end["balance"], 199)
        self.assertEqual(end["model_hole"], [None, None])
        self.assertEqual(end["result"]["net"], -1)

    def test_cannot_load_arbitrary_pickle_paths(self):
        for name in ("../winner.pkl", "/tmp/unknown.pkl", "web.py"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                load_policy(name)

    def test_multi_opponent_settings_and_hidden_cards_survive_reset(self):
        self.game.seed_base = 0
        self.game.deal("test.pkl", 6, "hard")
        state = self.wait_for("decision")
        self.assertEqual(state["opponent_count"], 6)
        self.assertEqual(state["difficulty"], "hard")
        self.assertEqual(len(state["opponents"]), 6)
        self.assertTrue(all(opponent["cards"] == [None, None] for opponent in state["opponents"]))
        self.assertEqual(state["balance"], 199)
        self.game.act("fold", None, state["turn_id"])
        end = self.wait_for("finished")
        self.assertEqual(end["balance"], 199)
        self.assertEqual(len(end["opponents"]), 6)
        self.game.reset()
        state = self.game.snapshot()
        self.assertEqual(state["opponent_count"], 6)
        self.assertEqual(state["difficulty"], "hard")
        self.assertEqual(state["balance"], 200)

    def test_raises_and_folds_available_on_correct_turn_and_stale_hand_rejected(self):
        self.game.seed_base = 1  # model opens on seed 2
        self.game.deal("test.pkl")
        state = self.wait_for("decision")
        first_turn = state["turn_id"]
        self.assertGreater(state["to_call"], 0)
        self.assertIn("raise", state["legal"])
        self.game.act("raise", state["min_bet"], first_turn)
        state = self.wait_for("decision")
        self.assertGreater(state["turn_id"], first_turn)
        self.game.act("fold", None, state["turn_id"])
        self.wait_for("finished", "gameover")
        self.game.deal("test.pkl")
        state = self.wait_for("decision")
        self.assertIn("fold", state["legal"])
        self.assertGreater(state["turn_id"], first_turn)
        with self.assertRaises(ValueError):
            self.game.act("fold", None, first_turn)

    def test_invalid_settings_do_not_start_a_hand(self):
        for count, difficulty in ((0, "hard"), (7, "hard"), (True, "hard"), (2, "unknown")):
            with self.subTest(count=count, difficulty=difficulty), self.assertRaises(ValueError):
                self.game.deal("test.pkl", count, difficulty)
            self.assertEqual(self.game.snapshot()["hands"], 0)


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.server = PokerServer(("127.0.0.1", 0))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, method, path, data=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        body = json.dumps(data) if data is not None else None
        request_headers = {"Content-Type": "application/json", **(headers or {})}
        connection.request(method, path, body, request_headers)
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def test_independent_cookie_sessions_start_with_200(self):
        first = self.request("GET", "/api/state")
        second = self.request("GET", "/api/state")
        self.assertEqual(json.loads(first[2])["balance"], 200)
        self.assertNotEqual(first[1]["Set-Cookie"], second[1]["Set-Cookie"])
        cookie = first[1]["Set-Cookie"].split(";", 1)[0]
        same = self.request("GET", "/api/state", headers={"Cookie": cookie})
        self.assertNotIn("Set-Cookie", same[1])
        self.assertIn("HttpOnly", first[1]["Set-Cookie"])

    def test_http_serves_only_browser_assets_and_rejects_cross_origin_writes(self):
        self.assertEqual(self.request("GET", "/")[0], 200)
        self.assertEqual(self.request("GET", "/winner.pkl")[0], 404)
        self.assertEqual(self.request("GET", "/../poker.py")[0], 404)
        self.assertEqual(self.request("POST", "/api/reset", {}, {"Origin": "https://example.com"})[0], 403)
        self.assertEqual(self.request("POST", "/api/deal", {"model": "../winner.pkl"})[0], 400)
        self.assertEqual(self.request("GET", "/api/state", headers={"Host": "example.com"})[0], 403)


if __name__ == "__main__":
    unittest.main()
