"""Static builds and browser sessions, using the same Python code as Pyodide."""

import json
from pathlib import Path
import pickle
import random
import tempfile
import unittest
from zipfile import ZipFile

import neat

from browser_game import BrowserGame
from model_io import export_network, load_export, network_policy
from poker import play_table, table_opponents
from train import load_config
from web import build_site


def trained_network():
    rng = random.getstate()
    random.seed(42)
    try:
        config = load_config()
        config.genome_config.innovation_tracker = neat.InnovationTracker()
        genome = neat.DefaultGenome(1)
        genome.configure_new(config.genome_config)
        genome.mutate_add_node(config.genome_config)
        return genome, neat.nn.FeedForwardNetwork.create(genome, config)
    finally:
        random.setstate(rng)


class ExportTests(unittest.TestCase):
    def test_neat_outputs_and_legal_choices_survive_json_export_with_hidden_nodes(self):
        _genome, original = trained_network()
        data = json.loads(json.dumps(export_network(original), allow_nan=False))
        restored = load_export(data)
        self.assertGreater(len(restored.node_evals), 3)
        rng = random.Random(9001)
        for _ in range(100):
            features = [rng.uniform(-1, 1) for _ in range(12)]
            self.assertEqual(original.activate(features), restored.activate(features))
            for legal in (("fold", "call", "raise"), ("call",), ("fold", "call")):
                self.assertEqual(network_policy(original)(features, legal),
                                 network_policy(restored)(features, legal))

    def test_rejects_mismatched_model_format(self):
        data = export_network(trained_network()[1])
        for change in ({"format": 2}, {"features": []}, {"outputs": [0]}, {"actions": []}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                load_export({**data, **change})

    def test_build_includes_only_static_assets_and_json_models(self):
        genome, _network = trained_network()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model = root / "trained.pkl"
            with model.open("wb") as file:
                pickle.dump(genome, file)
            output = root / "site"
            manifest = build_site(output, [model])
            self.assertEqual(manifest["models"][0]["name"], "trained.pkl")
            self.assertEqual(manifest["neat_version"], neat.__version__)
            exported = json.loads((output / manifest["models"][0]["url"]).read_text())
            self.assertEqual(len(load_export(exported).activate([0] * 12)), 3)
            for file in ("index.html", "app.js", "worker.js", "style.css", "sw.js",
                         "arena.html", "arena.css", "arena.js",
                         "manifest.webmanifest", "icon-192.png", "icon-512.png", "runtime/poker.py",
                         "runtime/browser_game.py", "runtime/model_io.py", "runtime/NEAT-LICENSE.txt"):
                self.assertTrue((output / file).is_file(), file)
            self.assertFalse(list(output.rglob("*.pkl")))
            with ZipFile(output / "runtime/neat.zip") as archive:
                self.assertIn("neat/nn/feed_forward.py", archive.namelist())
            html = (output / "index.html").read_text()
            self.assertIn('src="./app.js?', html)
            self.assertIn('href="./manifest.webmanifest"', html)
            app_manifest = json.loads((output / "manifest.webmanifest").read_text())
            self.assertEqual(app_manifest["display"], "standalone")
            self.assertEqual(app_manifest["scope"], "./")
            self.assertEqual({icon["sizes"] for icon in app_manifest["icons"]}, {"192x192", "512x512"})
            self.assertNotIn('href="/', html)
            self.assertIn('new Worker(', (output / "app.js").read_text())

    def test_build_requires_a_pretrained_model(self):
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
            build_site(Path(directory), [])


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.model = export_network(trained_network()[1])
        self.game = BrowserGame({"trained.json": self.model}, seed=0)

    def advance(self):
        for _ in range(10000):
            if self.game.state["phase"] != "playing":
                return self.game.snapshot()
            self.game.step()
        self.fail("Hand failed to reach a decision or settle")

    def test_browser_and_desktop_settle_identically_for_one_to_six_opponents(self):
        for count in range(1, 7):
            for stack in (1, 2, 200):
                for seed in (0, 1, 42):
                    with self.subTest(count=count, stack=stack, seed=seed):
                        self.game = BrowserGame({"trained.json": self.model}, seed=seed - 1)
                        self.game.state["balance"] = stack
                        self.game.deal("trained.json", count, "normal")
                        state = self.advance()
                        while state["phase"] == "decision":
                            self.game.act("call", None, state["turn_id"])
                            state = self.advance()
                        opponents = table_opponents(network_policy(load_export(self.model)), count, "normal", seed)
                        net = play_table(opponents, lambda _features, _legal: "call", seed, stack)
                        self.assertEqual(state["balance"], stack + net)
                        self.assertEqual(state["result"]["net"], net)
                        self.assertEqual(len(state["board"]), 5)
                        self.assertEqual(state["phase"], "gameover" if stack + net == 0 else "finished")

    def test_invalid_bets_and_stale_turns_leave_chips_and_decision_unchanged(self):
        self.game.deal("trained.json")  # seed 1: human first
        state = self.advance()
        for amount in (0, -1, 101, 2.5, True):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                self.game.act("raise", amount, state["turn_id"])
            self.assertEqual(self.game.snapshot(), state)
        self.game.act("raise", 25, state["turn_id"])
        self.assertEqual(self.game.state["balance"], 174)
        with self.assertRaises(ValueError):
            self.game.act("raise", 25, state["turn_id"])
        with self.assertRaises(ValueError):
            self.game.reset()

    def test_fold_hides_cards_and_new_game_preserves_settings(self):
        self.game.deal("trained.json", 6, "hard")
        state = self.advance()
        self.assertTrue(all(opponent["cards"] == [None, None] for opponent in state["opponents"]))
        self.game.act("fold", None, state["turn_id"])
        state = self.advance()
        self.assertEqual(state["balance"], 199)
        self.assertEqual(state["result"]["net"], -1)
        self.assertNotIn(1, state["result"]["winners"])
        self.game.reset()
        self.assertEqual(self.game.state["balance"], 200)
        self.assertEqual(self.game.state["opponent_count"], 6)
        self.assertEqual(self.game.state["difficulty"], "hard")
        self.game.deal("trained.json", 6, "hard")
        new_state = self.advance()
        self.assertGreater(new_state["turn_id"], state["turn_id"])
        with self.assertRaises(ValueError):
            self.game.act("fold", None, state["turn_id"])

    def test_gameover_blocks_dealing_until_reset(self):
        self.game.state["balance"] = 0
        self.game.state["phase"] = "gameover"
        with self.assertRaises(ValueError):
            self.game.deal("trained.json")
        self.game.reset()
        self.assertEqual(self.game.state["balance"], 200)
        self.game.deal("trained.json")
        self.assertEqual(self.advance()["phase"], "decision")

    def test_invalid_settings_and_models_do_not_start_a_hand(self):
        for count, difficulty in ((0, "hard"), (7, "hard"), (True, "hard"), (1, "unknown")):
            with self.subTest(count=count, difficulty=difficulty), self.assertRaises(ValueError):
                self.game.deal("trained.json", count, difficulty)
            self.assertEqual(self.game.state["hands"], 0)
        with self.assertRaises(ValueError):
            self.game.deal("../unknown.pkl")

    def test_json_commands_include_models_and_reject_unknown_operations(self):
        state = json.loads(self.game.command('{"command":"state"}'))["state"]
        self.assertEqual(state["models"], ["trained.json"])
        with self.assertRaises(ValueError):
            self.game.command('{"command":"unknown"}')


if __name__ == "__main__":
    unittest.main()
