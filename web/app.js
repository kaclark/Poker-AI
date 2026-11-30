"use strict";

const $ = (id) => document.getElementById(id);
if ("serviceWorker" in navigator && location.protocol !== "file:") {
  navigator.serviceWorker.register("./sw.js").catch(() => {});
}
const money = (amount) => `$${amount.toLocaleString("en-US")}`;
const signedMoney = (amount) => `${amount < 0 ? "−" : "+"}${money(Math.abs(amount))}`;
fetch("./api/me", {credentials: "same-origin", cache: "no-store"}).then((response) =>
  response.ok ? response.json() : null).then((data) => {
  if (!data?.user) return;
  $("account-link").textContent = `${data.user.username} · ${signedMoney(data.user.winnings)}`;
  $("account-link").setAttribute("aria-label", `View ${data.user.username}'s profile`);
}).catch(() => {});
let state = null;
let runtime;
let runtimeBroken = false;
let requestCounter = 0;
const requests = new Map();

function request(command) {
  return new Promise((resolve, reject) => {
    const id = ++requestCounter;
    requests.set(id, { resolve, reject });
    runtime.postMessage({ id, command });
  });
}
let pending = false;
let modelsKey = "";
let noticeKey = "";
let noticeTimer;
let historyKey = "";
let limitsKey = "";
let settingsKey = "";
let seatsKey = "";

function errorMessage(message = "") {
  $("error").textContent = message;
  $("error").hidden = !message;
}

function cards(id, values, count) {
  const container = $(id);
  const key = JSON.stringify(values);
  if (container.dataset.cards === key) return;
  const previous = container.children;
  const fragments = [];
  for (let i = 0; i < count; i++) {
    const value = values[i];
    const cardKey = JSON.stringify(value) ?? "undealt";
    // Keep unchanged cards in place when the board grows.
    if (previous[i] && previous[i].dataset.card === cardKey) {
      fragments.push(previous[i]);
      continue;
    }
    const card = document.createElement("div");
    card.className = "card";
    card.dataset.card = cardKey;
    if (i >= values.length) {
      card.classList.add("empty");
      card.setAttribute("aria-label", "Undealt card");
    } else if (value === null) {
      card.classList.add("back");
      card.setAttribute("aria-label", "Hidden model card");
    } else {
      const [rank, suit] = value;
      if (suit === 1 || suit === 2) card.classList.add("red");
      const rankText = ({11: "J", 12: "Q", 13: "K", 14: "A"})[rank] || String(rank);
      const suitText = ["♣", "♦", "♥", "♠"][suit];
      const rankNode = document.createElement("span");
      rankNode.className = "rank";
      rankNode.textContent = rankText;
      const suitNode = document.createElement("span");
      suitNode.className = "suit";
      suitNode.textContent = suitText;
      card.append(rankNode, suitNode);
      card.setAttribute("aria-label", `${rankText} of ${["clubs", "diamonds", "hearts", "spades"][suit]}`);
    }
    fragments.push(card);
  }
  container.replaceChildren(...fragments);
  container.dataset.cards = key;
}

function updateBetLabel() {
  $("raise").textContent = `${state?.to_call && state.phase === "decision" ? "Raise" : "Bet"} ${money(Number($("bet").value) || 0)}`;
}

function renderOpponents() {
  const key = state.opponents.map((opponent) => opponent.actor).join(",");
  if (seatsKey !== key) {
    seatsKey = key;
    $("opponent-seats").replaceChildren(...state.opponents.map((opponent) => {
      const seat = document.createElement("div");
      seat.className = "seat opponent";
      seat.dataset.actor = opponent.actor;
      const label = document.createElement("span");
      label.className = "seat-label";
      const hand = document.createElement("div");
      hand.className = "cards";
      hand.id = opponent.actor === 0 ? "model-cards" : `model-cards-${opponent.actor}`;
      hand.setAttribute("aria-label", `${opponent.label} cards`);
      seat.append(label, hand);
      return seat;
    }));
  }
  document.querySelector(".felt").dataset.opponents = state.opponent_count;
  for (const opponent of state.opponents) {
    const seat = $("opponent-seats").querySelector(`[data-actor="${opponent.actor}"]`);
    seat.classList.toggle("folded", opponent.folded);
    seat.querySelector(".seat-label").textContent = `${opponent.label}${opponent.folded ? " · folded" : opponent.all_in ? " · all-in" : ""}`;
    cards(opponent.actor === 0 ? "model-cards" : `model-cards-${opponent.actor}`, opponent.cards, 2);
  }
}

function render(next) {
  if (runtimeBroken) return;
  if (state && next.revision < state.revision) return;
  const oldPot = state?.pot;
  if (next.phase === "ready" && state?.hands) $("bet").value = 2;
  state = next;
  const active = ["playing", "decision"].includes(state.phase);
  const yourTurn = state.phase === "decision";
  const legal = state.legal;
  const gameover = state.phase === "gameover";
  $("balance").textContent = money(state.balance);
  $("pot").textContent = money(state.pot);
  $("street").textContent = gameover ? "GAME OVER" : state.street.toUpperCase();
  $("hand-number").textContent = state.hands ? `HAND ${String(state.hands).padStart(2, "0")}` : "YOUR FIRST HAND AWAITS";
  $("all-in").hidden = !(active && state.balance === 0);
  $("turn-indicator").textContent = gameover ? "GAME OVER" : yourTurn ? "YOUR TURN" : active ? "IN PLAY" : "READY";
  $("turn-indicator").classList.toggle("active", yourTurn);
  const models = JSON.stringify(state.models);
  if (modelsKey !== models) {
    modelsKey = models;
    $("model").replaceChildren(...state.models.map((model) => new Option(model, model)));
    if (state.model && state.models.includes(state.model)) $("model").value = state.model;
    else if (state.models.includes("winner.pkl")) $("model").value = "winner.pkl";
  }
  $("model").disabled = active || pending;
  const settings = `${state.opponent_count}:${state.difficulty}`;
  if (settings !== settingsKey) {
    settingsKey = settings;
    $("opponent-count").value = state.opponent_count;
    $("difficulty").value = state.difficulty;
  }
  $("opponent-count").disabled = active || pending;
  $("difficulty").disabled = active || pending;
  $("new-game").disabled = active || pending;
  $("deal").disabled = active || pending || gameover || !state.models.length;
  $("deal").textContent = gameover ? "Out of chips" : active ? "Hand in progress" : "Deal hand";
  $("status").textContent = gameover ? "Your stack is empty. Start a fresh $200 game to try again."
    : !state.models.length ? "No models yet. Train a model and rebuild the static site."
    : yourTurn ? (state.to_call ? `${money(state.to_call)} to call. ${legal.includes("raise") ? "Call, raise, or fold." : "Call or fold."}` : "Your turn. Check, bet, or fold.")
    : active && state.human_folded ? "You folded. The remaining opponents are finishing the hand."
    : active ? (state.balance === 0 ? "You’re all-in. Let’s see the rest of the board." : "The hand is playing out…")
    : state.result ? `${state.result.title}. ${signedMoney(state.result.net)} this hand.`
    : "Your $200 stack is ready. Choose an opponent and deal.";
  $("session").textContent = state.hands ? `${state.hands} ${state.hands === 1 ? "hand" : "hands"} played · ${signedMoney(state.balance - 200)} from $200` : "A fresh $200 stack. Make it last.";
  if (active) $("session").textContent = `${state.hands} ${state.hands === 1 ? "hand" : "hands"} played · ${money(state.balance)} available`;
  $("fold").disabled = pending || !yourTurn || !legal.includes("fold");
  $("call").disabled = pending || !yourTurn || !legal.includes("call");
  $("raise").disabled = pending || !yourTurn || !legal.includes("raise");
  $("call").textContent = state.to_call && yourTurn ? `Call ${money(state.to_call)}` : "Check";
  const canBet = yourTurn && legal.includes("raise") && !pending;
  $("bet-label").textContent = state.to_call && yourTurn ? "Raise by" : "Bet amount";
  $("bet").disabled = !canBet;
  document.querySelectorAll("[data-bet]").forEach((button) => { button.disabled = !canBet; });
  const min = Math.max(1, state.min_bet);
  const max = Math.max(min, state.max_bet);
  const limits = `${state.hands}:${state.turn_id}:${min}:${max}`;
  if (limits !== limitsKey && canBet) {
    limitsKey = limits;
    $("bet").min = min;
    $("bet").max = max;
    $("bet").value = Math.max(min, Math.min(max, Number($("bet").value) || min));
  }
  $("bet-hint").textContent = canBet ? (state.to_call ? `${money(min)}–${money(max)} extra, plus the ${money(state.to_call)} call.` : `${money(min)}–${money(max)} · whole chips only`)
    : yourTurn ? (state.raise_disabled_reason || "No raise available on this turn.") : "Bets are limited to your available chips.";
  updateBetLabel();
  renderOpponents();
  cards("human-cards", state.human_hole, 2);
  cards("board", state.board, 5);
  const history = JSON.stringify(state.history);
  if (history !== historyKey) {
    historyKey = history;
    const nearBottom = $("history").scrollHeight - $("history").scrollTop - $("history").clientHeight < 50;
    if (state.history.length) {
      $("history").replaceChildren(...state.history.map((text) => {
        const item = document.createElement("li");
        item.textContent = text;
        item.classList.toggle("round", text.startsWith("—"));
        return item;
      }));
    } else {
      const item = document.createElement("li");
      item.className = "empty-history";
      item.textContent = "Every decision tells a story. Your first hand starts here.";
      $("history").replaceChildren(item);
    }
    $("history-count").textContent = `${state.history.filter((text) => text.includes(":")).length} actions`;
    if (nearBottom || !active) $("history").scrollTop = $("history").scrollHeight;
  }
  if (oldPot !== undefined && state.pot > oldPot && oldPot > 0 && $("motion").checked) {
    $("chip-motion").textContent = money(state.pot - oldPot);
    $("chip-motion").classList.remove("moving");
    void $("chip-motion").offsetWidth;
    $("chip-motion").classList.add("moving");
  }
  const key = state.result ? `${state.hands}:${state.phase}:${state.result.net}` : "";
  if (key !== noticeKey) {
    noticeKey = key;
    clearTimeout(noticeTimer);
    $("outcome").hidden = !key;
    if (key) {
      $("result-kicker").textContent = gameover ? "OUT OF CHIPS" : "HAND COMPLETE";
      $("result-title").textContent = gameover ? "Game over" : state.result.title;
      $("result-net").textContent = gameover ? "$0 remaining" : signedMoney(state.result.net);
      $("result-detail").textContent = gameover ? `Your $200 run lasted ${state.hands} ${state.hands === 1 ? "hand" : "hands"}. Ready for another?` : state.result.detail;
      $("outcome").classList.toggle("loss", !state.result.winners.includes(1));
      $("restart").hidden = !gameover;
      if (!gameover) noticeTimer = setTimeout(() => { $("outcome").hidden = true; }, 5500);
    }
  }
  if (state.error) errorMessage(state.error);
}

async function mutate(command, data) {
  if (pending) return;
  pending = true;
  if (state) render(state);
  errorMessage();
  try {
    const next = await request({ command, ...data });
    pending = false;
    render(next);
  } catch (error) {
    errorMessage(error.message);
  } finally {
    pending = false;
    if (state) render(state);
  }
}

$("deal").addEventListener("click", () => mutate("deal", { model: $("model").value,
  opponent_count: Number($("opponent-count").value), difficulty: $("difficulty").value }));
$("new-game").addEventListener("click", () => mutate("reset", {}));
$("restart").addEventListener("click", () => mutate("reset", {}));
$("dismiss").addEventListener("click", () => { $("outcome").hidden = true; });
$("settings-toggle").addEventListener("click", () => {
  const open = $("settings-toggle").getAttribute("aria-expanded") !== "true";
  $("settings-toggle").setAttribute("aria-expanded", String(open));
  $("settings-toggle").textContent = open ? "Hide table settings" : "Table settings";
  $("mobile-settings").classList.toggle("open", open);
});
$("bet").addEventListener("input", updateBetLabel);
for (const action of ["fold", "call", "raise"]) {
  $(action).addEventListener("click", () => {
    if (!state) return;
    const amount = Number($("bet").value);
    if (action === "raise" && (!Number.isInteger(amount) || amount < state.min_bet || amount > state.max_bet)) {
      errorMessage(`Choose a whole-chip bet from ${money(state.min_bet)} to ${money(state.max_bet)}.`);
      $("bet").focus();
      return;
    }
    mutate("action", { action, amount, turn_id: state.turn_id });
  });
}
document.querySelectorAll("[data-bet]").forEach((button) => {
  button.addEventListener("click", () => {
    const preset = button.dataset.bet;
    $("bet").value = preset === "min" ? state.min_bet : preset === "max" ? state.max_bet : Math.max(state.min_bet, Math.min(state.max_bet, Number(preset)));
    updateBetLabel();
  });
});
$("motion").checked = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const applyMotion = () => document.body.classList.toggle("reduced-motion", !$("motion").checked);
$("motion").addEventListener("change", applyMotion);
applyMotion();

function runtimeFailure(message) {
  runtimeBroken = true;
  errorMessage(message);
  for (const { reject } of requests.values()) reject(new Error(message));
  requests.clear();
  document.querySelectorAll("button, select, input").forEach((control) => { control.disabled = true; });
  $("status").textContent = "Reload the page to restart the browser runtime.";
}

// No API requests: the worker owns the entire table and trained-model inference.
if (location.protocol === "file:") {
  runtimeFailure("Open this site through a static HTTP/HTTPS host, rather than opening index.html directly.");
} else {
  $("new-game").disabled = true;
  $("model").disabled = true;
  $("opponent-count").disabled = true;
  $("difficulty").disabled = true;
  runtime = new Worker(new URL("worker.js", document.baseURI), { type: "module" });
  runtime.onmessage = ({ data }) => {
    if (data.type === "loading") $("status").textContent = data.message;
    else if (data.type === "fatal") runtimeFailure(data.error);
    else if (data.type === "response") {
      const task = requests.get(data.id);
      if (!task) return;
      requests.delete(data.id);
      if (data.error) task.reject(new Error(data.error));
      else task.resolve(data.state);
    } else if (data.type === "ready" || data.type === "state") render(data.state);
  };
  runtime.onerror = (event) => runtimeFailure(event.message || "Could not start the browser runtime. Check your connection and reload.");
}
