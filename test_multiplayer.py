"""Account, table, and result regression tests for shared play."""

import json
from pathlib import Path
import tempfile
import unittest

from model_io import export_network
from multiplayer import Arena, GameError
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


if __name__ == "__main__":
    unittest.main()
