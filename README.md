# Poker-AI

A small, reproducible experiment in evolving poker decisions with **NEAT** (NeuroEvolution of Augmenting Topologies). Inspired by [Blackjack-AI](https://github.com/kaclark/Blackjack-AI), this is a separate project ready for its own GitHub repository.

Training uses heads-up **fixed-limit Texas Hold'em**. Both players ante one chip. Each street allows one bet of 2 chips before the turn and 4 chips on the turn and river. Legal choices are fold, check/call, and bet/raise. At showdown, the best five of seven cards wins. Training has no stack limit. The playable tables add one to six opponents, a $200 stack, custom bet sizes, repeated raises while chips allow, and matched all-ins; there are no blinds or side pots.

Each genome is a feed-forward network with 12 normalized inputs (hole-card ranks, pair and suited flags, street, current made-hand category, board pair and suit texture, call price, pot size, raise availability, and position) and three action scores. Only legal actions compete for the highest score. The opponent is a simple stochastic tight or loose heuristic that sees only its own cards and public information. Fitness is **average net chips per hand** on a shared set of seeded deals. The seed also controls NEAT's mutations. Deals change each generation; a separate held-out seed evaluates the winner.

## Run

```bash
uv sync
uv run train.py train --generations 30 --hands 100
uv run train.py evaluate --model winner.pkl --hands 1000 --seed 9001
uv run train.py watch --model winner.pkl --hands 5
```

## Play in your browser

To serve the existing `winner.pkl` model with Docker on port 7373:

```bash
docker compose up -d --build
```

Open http://localhost:7373/. The container serves static files on port 7373; the host's Caddy handles HTTPS and reverse proxying. Rebuild after replacing `winner.pkl` to update the served model.
On a phone, open the HTTPS site in your browser and use **Add to Home Screen** or **Install app**. The mobile table uses smaller cards and keeps game controls near the table. The PWA caches the game files and Pyodide runtime for later offline visits once installation finishes; each tab still starts a fresh $200 session.

**Play with people** opens the shared-table mode. Create an account, then host or join a table with up to seven total seats and any mix of human and AI players. The host deals each hand; players have 90 seconds per turn before the table folds or checks for them. Each person starts with $200 play-money chips at a table and receives a fresh stack after going broke. Accounts, lifetime winnings, bug reports, and shared tables are saved in SQLite in the `poker_data` Docker volume. A live hand is checkpointed after each decision and resumes with the same cards, seats, stacks, and turn after a restart. Shared tables still require a live connection while playing.

The `tables` SQLite table stores the ID, host account, name, AI count, model, difficulty, update time, and a versioned JSON checkpoint. The checkpoint contains members, chip stacks, cards, hand seed, turn start time, and each decision. The server replays those decisions to restore an in-progress hand; it also saves the AI model graph with the table so a model rebuild cannot change that hand.

The main page shows **Sign in / Create account**. After signing in, it shows your username and lifetime net winnings; select it to open **My profile** with your shared hands played. Solo hands are local and do not affect account winnings.

Review submitted reports on the server with `docker compose exec poker-ai python bug_reports.py`. The command prints each report with its account name, table ID when available, and status.

Train first using the commands above, then build a static site from your trained model:

```bash
uv run web.py --model winner.pkl
```

Upload the **contents of `dist/`** to a static host such as GitHub Pages, Netlify, or Cloudflare Pages for solo play. Python runs through **Pyodide/WebAssembly in a browser worker**; the poker engine and the real `neat-python` feed-forward network run there. Solo play needs no gameplay API or Python application server. Shared tables and accounts require the Docker server above.

![Browser poker game running the trained NEAT model in Pyodide with six opponents](docs/screenshots/browser-hand.png)

For a local preview:

```bash
uv run web.py --model winner.pkl --open
```

This builds the site and opens a simple static file server at **http://127.0.0.1:8000**. Any static HTTP/HTTPS server can serve the output; opening `index.html` directly with `file://` does not work. Choose **1–6 opponents** and a **difficulty**, then click **Deal hand**. These settings can change between hands. The responsive table includes chip animations, hand history, and dismissible results in the window's **top-right corner**.

Run `uv run web.py` without `--model` to include every local model in the repository root and `models/`, or repeat `--model` to select several. Rebuild and upload `dist/` again after training new models. The build exports weights, biases, activation/aggregation functions, and evolved hidden nodes to JSON, and bundles the installed NEAT implementation with its license. Trusted pickle files are read only during the local build; none are shipped to or deserialized in the browser.

The solo table's first load downloads Pyodide **314.0.8** from jsDelivr, plus the bundled engine and model graphs. An internet connection to that CDN is required to initialize; after loading, solo hands run entirely in the browser without network requests. Shared tables require the server and a live connection.

**Hard** always uses the selected trained model. **Normal** substitutes a random legal action on 20% of decisions; **Easy** does so on 55%. Each opponent has an independent random stream. These are mistake settings, not measured skill ratings; the models were trained for heads-up play.

You start with **$200 in play-money chips**. Every player antes $1. The ante, bets, and calls come out of your stack. There is no per-street limit on the number of raises. On your turn, you may fold even if checking is free. After an opponent bets, you may call, raise, or fold while your stack and the remaining opponents allow it. Completed hands disable actions until **Deal hand** starts the next hand.

The usual minimum bet is $2 before the turn and $4 on the turn/river. A raise must be at least the previous raise increment, except when putting in your last chips. **Raise by** means extra chips on top of the displayed call cost: a $10 raise with $4 to call costs $14. The increment is capped at $100, and call plus raise cannot exceed your available chips. Short all-in raises do not reopen raising for players who already acted.

Every opponent's contribution is capped at your stack at the start of each hand, so all-ins can be fully matched without side pots. Once all remaining players are all-in, the board runs out without more decisions. Folded players cannot win the pot and their cards stay hidden. Ties split the pot, with odd chips assigned clockwise from the first seat. **Game Over** appears at $0; **Start a new $200 game** resets the bankroll and retains your table settings.

In solo play, each tab has its own in-memory bankroll and game. Refreshing the page or **New game** starts a fresh $200 session. Solo cards and trained model weights live on the client. Shared tables use server-owned cards, turns, and results. For HTTPS, use your static host's normal certificate and hosting configuration.

## Play on the desktop

Launch the Tcl/Tk table with:

```bash
uv run gui.py
```

Select any trained `.pkl` model in the picker (or use `--model path/to/model.pkl`), choose **1–6 opponents** and a difficulty, then click **Deal hand**. Your cards appear at the bottom; opponents' cards stay face down until showdown. Click the enabled Fold, Check/Call, or Bet/Raise button when it is your turn. The table shows the pot, board, action log, and your session winnings. You can save different training runs with `train --output another-model.pkl` and switch between them before dealing.

The desktop table uses the same $200 stack, multi-opponent rules, difficulties, and betting rules as the browser. When **Bet** or **Raise** is enabled, choose a whole-chip increment or use a preset. When raising, the hint includes the additional call cost. Existing models load unchanged; they were not trained against multiple opponents, variable bets, or stack limits.

Street announcements and hand results appear as nonblocking notices in the window's **top-right corner**, without covering the center of the table. Click a notice to dismiss it, let it disappear automatically, or deal the next hand immediately after a result. Chips animate toward the pot when a player bets or calls. Turn off **Animate table updates** for static notices. The action log keeps the full hand history until the next deal.

A live desktop hand with three opponents, custom raise controls, and the action log:

![Tcl/Tk poker table during the flop with three opponents and Raise enabled](docs/screenshots/desktop-hand.png)

The completed hand shows revealed cards, the updated bankroll, and a dismissible result notice while **Deal hand** remains available:

![Tcl/Tk poker table after winning a hand with a nonblocking result notice](docs/screenshots/desktop-result.png)

These screenshots show one local hand using `models/generation_030.pkl`, Normal difficulty, and seed 42; the result is an example of gameplay, not a strategy benchmark.

To play against models from different stages of learning, train with snapshots:

```bash
uv run train.py train --generations 30 --hands 100 --watch --save-every 5
```

The picker will include `models/generation_005.pkl`, `generation_010.pkl`, and so on. Snapshots and the final winner are local files and are excluded from Git.

Tkinter requires a desktop display and a Python installation with Tcl/Tk support. `uv sync` does not install Tkinter. Check the Python version with `uv run python --version`:

- On macOS with Homebrew Python, install the matching Tkinter package, for example `brew install python-tk@3.15` for Python 3.15.
- On Ubuntu/Debian with the system Python, run `sudo apt install python3-tk` (the package must match the Python version used by `uv`).

Verify Tkinter with `uv run python -m tkinter`, then run `uv run gui.py` again. Load only model files you trust.

Training prints population fitness each generation. To **watch learning live**, add `--watch` to the training command. It also reports each generation's champion on the same fixed benchmark deals, so the scores are comparable across generations. It replays one hand from that champion, showing the AI's hole cards, community cards, both players' actions, pot, and result. The opponent's hole cards stay hidden until showdown. `watch` replays a saved winner for as many hands as you like. Set `--delay 0` for instant output or a larger number for slower playback.

For a quick smoke run, use `--generations 2 --hands 10 --watch --delay 0`. More hands reduce fitness noise, at the cost of longer runs. The training command saves `winner.pkl`; load pickle files only from trusted sources.

The baseline opponent is intentionally simple. Positive results against it do not establish strong play against skilled humans or other poker agents. For better strategy research, add stronger opponent policies and evaluate across more held-out deals.

## Tests

```bash
uv run python -m unittest discover -v
```

Tests cover rankings, reproducibility, one to six opponents, difficulties, re-raises, free folds, split pots and odd chips, finite-stack settlement, all-in runouts, game over/restart, stale clicks across hands, independent browser sessions, hidden cards, static site packaging, and exact NEAT output parity after JSON export (including hidden nodes). Desktop interaction tests also check notice placement and require Tcl/Tk and a display; they skip when either is unavailable.

## Publish the browser game

```bash
uv run web.py --model winner.pkl
```

Deploy `dist/` as the static site root. Subdirectory hosting is supported because asset URLs are relative. The output includes the HTML/CSS/JavaScript, Python engine, bundled NEAT package and license, JSON models, and a model manifest. It contains no pickle files. `dist/` is generated and ignored by Git.
