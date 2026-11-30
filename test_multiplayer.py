"""Account, table, and result regression tests for shared play."""

import json
from pathlib import Path
import tempfile
from time import time
import unittest

from model_io import export_network
from multiplayer import Arena, GameError, TURN_SECONDS
from test_web import trained_network


class ArenaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        site = root / "site"
        (site / "models").mkdir(parents=True)
        (site / "manifest.json").write_text(json.dumps({"models": [
            {"name": "trained", "url": "models/model-000.json"}]}))
        (site / "models/model-000.json").write_text(json.dumps(export_network(trained_network()[1])))
        self.db = root / "poker.db"
        self.arena = Arena(self.db, site)
        self.alice_token, self.alice = self.arena.register("Alice", "correct-horse-123")
        self.bob_token, self.bob = self.arena.register("Bob", "correct-battery-456")

    def tearDown(self):
        self.arena.db.close()
        self.temp.cleanup()

    def play_to_end(self, table):
        for _ in range(500):
            if table.phase == "finished":
                return
            turn = table.current
            self.assertEqual(turn["kind"], "turn")
            user_id = table.seats[turn["actor"]]["user_id"]
            table.action(user_id, "call", None, table.turn_id)
        self.fail("Hand did not settle")

    def test_accounts_sessions_bugs_and_persistent_winnings(self):
        self.assertEqual(self.arena.authenticate(self.alice_token), self.alice["id"])
        with self.assertRaises(GameError):
            self.arena.login("Alice", "wrong-password")
        with self.assertRaises(GameError):
            self.arena.register("alice", "another-password-123")
        table = self.arena.create_table(self.alice["id"], "Friends", 0, "trained", "hard")
        self.arena.join(table["id"], self.bob["id"])
        game = self.arena.table(table["id"])
        game.start(self.alice["id"])
        alice_view = game.snapshot(self.alice["id"])
        self.assertEqual(len(next(p for p in alice_view["players"] if p["you"])["cards"]), 2)
        self.assertEqual(next(p for p in alice_view["players"] if not p["you"])["cards"], [None, None])
        with self.assertRaises(GameError):
            game.action(self.bob["id"] if game.seats[game.current["actor"]]["user_id"] == self.alice["id"]
                        else self.alice["id"], "call", None, game.turn_id)
        self.play_to_end(game)
        self.assertEqual(sum(game.result["nets"].values()), 0)
        self.assertEqual(self.arena.me(self.alice["id"])["hands"], 1)
        self.assertEqual(self.arena.me(self.bob["id"])["hands"], 1)
        report = self.arena.report_bug(self.alice["id"], "Cards overlap", "They overlap on my small phone.", table["id"])
        self.assertEqual(self.arena.my_bugs(self.alice["id"])[0]["id"], report["id"])
        self.assertEqual(self.arena.my_bugs(self.bob["id"]), [])
        restored = Arena(self.db, Path(self.temp.name) / "site")
        self.assertEqual(restored.authenticate(self.alice_token), self.alice["id"])
        self.assertEqual(restored.me(self.alice["id"])["winnings"], game.result["nets"][self.alice["id"]])
        self.assertEqual(len(restored.my_bugs(self.alice["id"])), 1)
        restored.db.close()

    def test_humans_can_share_table_with_ai(self):
        table = self.arena.create_table(self.alice["id"], "Mixed", 2, "trained", "normal")
        self.arena.join(table["id"], self.bob["id"])
        game = self.arena.table(table["id"])
        game.start(self.alice["id"])
        self.assertEqual(len(game.seats), 4)
        self.assertEqual(sum(seat["kind"] == "ai" for seat in game.seats.values()), 2)
        self.play_to_end(game)
        self.assertEqual(self.arena.me(self.alice["id"])["hands"], 1)
        self.assertEqual(self.arena.me(self.bob["id"])["hands"], 1)

    def restart_arena(self):
        self.arena.db.close()
        self.arena = Arena(self.db, Path(self.temp.name) / "site")

    def test_table_and_live_hand_resume_after_restart(self):
        created = self.arena.create_table(self.alice["id"], "Persistent", 2, "trained", "normal")
        table_id = created["id"]
        self.arena.join(table_id, self.bob["id"])
        self.restart_arena()
        game = self.arena.table(table_id)
        self.assertEqual(game.humans, [self.alice["id"], self.bob["id"]])
        self.assertEqual(self.arena.my_table(self.bob["id"]), table_id)
        game.start(self.alice["id"])
        for _ in range(20):
            if any("AI" in line and "Pot" in line for line in game.history):
                break
            turn = game.current
            game.action(game.seats[turn["actor"]]["user_id"], "call", None, game.turn_id)
        else:
            self.fail("AI did not act before the restart")
        before = game.snapshot(self.alice["id"])
        choices = list(game.choices)
        self.restart_arena()
        game = self.arena.table(table_id)
        after = game.snapshot(self.alice["id"])
        for field in ("phase", "hand_no", "board", "pot", "history", "players", "turn_player",
                      "turn_id", "legal", "to_call", "min_bet", "max_bet"):
            self.assertEqual(after[field], before[field], field)
        self.assertEqual(game.choices, choices)
        self.play_to_end(game)
        nets = game.result["nets"].copy()
        stacks = game.stacks.copy()
        self.restart_arena()
        game = self.arena.table(table_id)
        self.assertEqual(game.phase, "finished")
        self.assertEqual(game.result["nets"], nets)
        self.assertEqual(game.stacks, stacks)
        for user_id, net in nets.items():
            self.assertEqual(self.arena.me(user_id)["winnings"], net)
            self.assertEqual(self.arena.me(user_id)["hands"], 1)
        self.arena.settle(table_id, game.hand_no, nets)
        self.assertEqual(self.arena.me(self.alice["id"])["hands"], 1)
        self.arena.leave(table_id, self.bob["id"])
        self.restart_arena()
        self.assertEqual(self.arena.table(table_id).humans, [self.alice["id"]])

    def test_saved_table_keeps_its_ai_model_after_rebuild(self):
        created = self.arena.create_table(self.alice["id"], "Saved model", 1, "trained", "hard")
        (Path(self.temp.name) / "site/manifest.json").write_text('{"models": []}')
        self.restart_arena()
        self.assertEqual(self.arena.models, {})
        game = self.arena.table(created["id"])
        game.start(self.alice["id"])
        self.play_to_end(game)
        self.assertEqual(self.arena.me(self.alice["id"])["hands"], 1)

    def test_turn_timeout_survives_restart(self):
        created = self.arena.create_table(self.alice["id"], "Timed", 1, "trained", "hard")
        game = self.arena.table(created["id"])
        game.start(self.alice["id"])
        old_turn = game.turn_id
        game.turn_started = time() - TURN_SECONDS - 1
        self.arena.save_table(game)
        self.restart_arena()
        game = self.arena.table(created["id"])
        game.snapshot(self.alice["id"])
        self.assertTrue(game.phase == "finished" or game.turn_id > old_turn)
        self.assertTrue(any("timed out" in line for line in game.history))
        self.restart_arena()
        self.assertTrue(any("timed out" in line for line in self.arena.table(created["id"]).history))


if __name__ == "__main__":
    unittest.main()
