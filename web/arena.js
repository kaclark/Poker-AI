"use strict";

if ("serviceWorker" in navigator) navigator.serviceWorker.register("./sw.js").catch(() => {});

const $ = (id) => document.getElementById(id);
const chips = (value) => `$${Number(value).toLocaleString("en-US")}`;
const signedChips = (value) => `${value < 0 ? "−" : "+"}${chips(Math.abs(value))}`;
let account = null;
let tableId = null;
let current = null;
let busy = false;
let models = [];

async function api(path, data) {
  const response = await fetch(path, {method: data === undefined ? "GET" : "POST",
    headers: data === undefined ? {} : {"Content-Type": "application/json"},
    body: data === undefined ? undefined : JSON.stringify(data), credentials: "same-origin"});
  const result = await response.json().catch(() => {
    throw new Error("Shared tables need the Docker hosted server. Use the solo table on static hosts.");
  });
  if (!response.ok) throw new Error(result.error || "Request failed.");
  return result;
}

function message(text = "") {
  $("message").textContent = text;
  $("message").hidden = !text;
}

function show(view) {
  for (const id of ["auth-view", "lobby-view", "game-view"]) $(id).hidden = id !== view;
  $("logout").hidden = view === "auth-view";
  $("profile-button").hidden = view === "auth-view";
}

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function card(value) {
  if (value === undefined) return node("span", "", "card empty");
  if (value === null) return node("span", "♠", "card back");
  const [rank, suit] = value;
  const label = ({11: "J", 12: "Q", 13: "K", 14: "A"})[rank] || String(rank);
  const face = node("span", label + ["♣", "♦", "♥", "♠"][suit],
    `card${suit === 1 || suit === 2 ? " red" : ""}`);
  face.setAttribute("aria-label", `${label} of ${["clubs", "diamonds", "hearts", "spades"][suit]}`);
  return face;
}

function cards(container, values, count) {
  container.replaceChildren(...Array.from({length: count}, (_, index) => card(values[index])));
}

function renderLobby(tables, leaders) {
  show("lobby-view");
  $("account-summary").textContent = `${account.username} · ${signedChips(account.winnings)} lifetime net · ${account.hands} hands`;
  $("table-list").replaceChildren();
  if (!tables.length) $("table-list").append(node("p", "No tables yet. Create one to start playing."));
  for (const table of tables) {
    const item = node("article");
    const details = node("div");
    details.append(node("strong", table.name), node("small",
      `${table.humans}/${table.capacity} humans · ${table.ai_count} AI · ${table.phase}`));
    const button = node("button", "Join");
    button.disabled = table.phase === "playing" || table.humans >= table.capacity;
    button.addEventListener("click", () => run(async () => {
      await api(`/api/tables/${table.id}/join`, {});
      tableId = table.id;
      await refreshTable();
    }));
    item.append(details, button);
    $("table-list").append(item);
  }
  $("leaderboard").replaceChildren(...leaders.map((player) =>
    node("li", `${player.username} · ${chips(player.winnings)} (${player.hands} hands)`)));
}

async function refreshLobby() {
  const [tables, leaders, me] = await Promise.all([
    api("/api/tables"), api("/api/leaderboard"), api("/api/me")]);
  account = me.user;
  models = tables.models;
  $("ai-model").replaceChildren(...models.map((model) => new Option(model, model)));
  if (me.table_id) {
    tableId = me.table_id;
    await refreshTable();
  } else renderLobby(tables.tables, leaders.players);
}

function seatView(player, active) {
  const seat = node("div", undefined, `seat${player.folded ? " folded" : ""}${active ? " active" : ""}`);
  seat.append(node("span", player.you ? "YOU" : player.label, "seat-name"));
  const row = node("div", undefined, "card-row");
  cards(row, player.cards, 2);
  seat.append(row);
  if (player.stack !== null) seat.append(node("span", chips(player.stack), "seat-stack"));
  return seat;
}

function renderTable(table) {
  current = table;
  show("game-view");
  $("game-title").textContent = table.name;
  $("game-details").textContent = `${table.humans}/${table.capacity} humans · ${table.ai_count} AI · ${table.model} · ${table.difficulty}`;
  $("game-pot").textContent = chips(table.pot);
  $("game-street").textContent = table.street;
  cards($("game-board"), table.board, 5);
  const own = table.players.find((player) => player.you);
  const others = table.players.filter((player) => !player.you);
  $("other-players").replaceChildren(...others.map((player) =>
    seatView(player, table.turn_player === player.label)));
  $("your-seat").replaceChildren(own ? seatView(own, table.legal.length > 0) : node("p", "Waiting to be seated"));
  $("members").replaceChildren(...table.members.map((member) =>
    node("li", `${member.username} · ${chips(member.stack)}`)));
  $("start-hand").hidden = !table.host || table.phase === "playing";
  $("start-hand").disabled = table.humans + table.ai_count < 2;
  $("waiting-note").textContent = table.phase === "waiting" ? "Waiting for the host to deal."
    : table.phase === "finished" ? "Hand complete. The host can deal again." : "Hand in progress.";
  const yourTurn = table.legal.length > 0;
  const result = table.result;
  const net = result?.nets?.[account.id];
  $("turn-status").textContent = yourTurn ? `${chips(table.to_call)} to call. Choose your move.`
    : table.phase === "playing" ? `${table.turn_player} is thinking…`
    : result ? `${result.winners.join(" and ")} won. Your net: ${signedChips(net)}.`
    : "The host can deal when at least two seats are ready.";
  $("turn-timer").textContent = table.phase === "playing" ? `${table.seconds_left}s left on this turn` : "";
  $("bet-amount").min = Math.max(1, table.min_bet);
  $("bet-amount").max = table.max_bet;
  $("bet-amount").disabled = !table.legal.includes("raise");
  if (Number($("bet-amount").value) < table.min_bet) $("bet-amount").value = table.min_bet;
  for (const action of ["fold", "call", "raise"]) $(action + "-action").disabled = !table.legal.includes(action);
  $("call-action").textContent = table.to_call ? `Call ${chips(table.to_call)}` : "Check";
  $("raise-action").textContent = table.to_call ? "Raise" : "Bet";
  const history = $("game-history");
  const nearBottom = history.scrollHeight - history.scrollTop - history.clientHeight < 30;
  history.replaceChildren(...table.history.map((entry) => node("li", entry)));
  if (nearBottom) history.scrollTop = history.scrollHeight;
}

async function refreshTable() {
  if (!tableId) return;
  try {
    renderTable(await api(`/api/tables/${tableId}`));
  } catch (error) {
    if (error.message === "Table not found.") {
      tableId = null;
      await refreshLobby();
    } else throw error;
  }
}

async function run(operation) {
  if (busy) return;
  busy = true;
  message();
  try { await operation(); }
  catch (error) { message(error.message); }
  finally { busy = false; }
}

$("auth-form").addEventListener("submit", (event) => {
  event.preventDefault();
  run(async () => {
    const result = await api("/api/login", {username: $("username").value,
      password: $("password").value});
    account = result.user;
    await refreshLobby();
    await openRequestedDialog();
  });
});
$("register").addEventListener("click", () => run(async () => {
  const result = await api("/api/register", {username: $("username").value,
    password: $("password").value});
  account = result.user;
  await refreshLobby();
  await openRequestedDialog();
}));
$("logout").addEventListener("click", () => run(async () => {
  await api("/api/logout", {});
  account = null;
  tableId = null;
  show("auth-view");
}));
$("refresh-tables").addEventListener("click", () => run(refreshLobby));
$("create-form").addEventListener("submit", (event) => {
  event.preventDefault();
  run(async () => {
    const table = await api("/api/tables", {name: $("table-name").value,
      ai_count: Number($("ai-count").value), model: $("ai-model").value,
      difficulty: $("ai-difficulty").value});
    tableId = table.id;
    renderTable(table);
  });
});
$("leave-table").addEventListener("click", () => run(async () => {
  await api(`/api/tables/${tableId}/leave`, {});
  tableId = null;
  current = null;
  await refreshLobby();
}));
$("start-hand").addEventListener("click", () => run(async () => {
  renderTable(await api(`/api/tables/${tableId}/start`, {}));
}));
for (const action of ["fold", "call", "raise"]) {
  $(action + "-action").addEventListener("click", () => run(async () => {
    if (!current) return;
    const amount = action === "raise" ? Number($("bet-amount").value) : null;
    renderTable(await api(`/api/tables/${tableId}/action`,
      {action, amount, turn_id: current.turn_id}));
  }));
}

async function openHelp() {
  if (!account) {
    message("Sign in or create an account to report a bug.");
    $("username").focus();
    return;
  }
  $("bug-status").textContent = "";
  const reports = await api("/api/bugs");
  $("my-bugs").replaceChildren(...reports.reports.map((report) =>
    node("li", `#${report.id} · ${report.subject} · ${report.status}`)));
  $("help-dialog").showModal();
}
async function openProfile() {
  if (!account) return;
  const result = await api("/api/me");
  account = result.user;
  $("profile-name").textContent = account.username;
  $("profile-winnings").textContent = signedChips(account.winnings);
  $("profile-hands").textContent = String(account.hands);
  $("profile-table").textContent = result.table_id ? "You are seated at a shared table." : "You are not seated at a shared table.";
  $("profile-dialog").showModal();
}
async function openRequestedDialog() {
  if (location.hash === "#help") await openHelp();
  else if (location.hash === "#profile") await openProfile();
}
$("profile-button").addEventListener("click", () => run(openProfile));
$("close-profile").addEventListener("click", () => $("profile-dialog").close());
$("profile-help").addEventListener("click", () => {
  $("profile-dialog").close();
  run(openHelp);
});
$("help-button").addEventListener("click", () => run(openHelp));
$("close-help").addEventListener("click", () => $("help-dialog").close());
$("bug-form").addEventListener("submit", (event) => {
  event.preventDefault();
  run(async () => {
    const report = await api("/api/bugs", {subject: $("bug-subject").value,
      description: $("bug-description").value, table_id: tableId});
    $("bug-status").textContent = `Report #${report.id} saved to your account.`;
    $("bug-subject").value = "";
    $("bug-description").value = "";
    const reports = await api("/api/bugs");
    $("my-bugs").replaceChildren(...reports.reports.map((item) =>
      node("li", `#${item.id} · ${item.subject} · ${item.status}`)));
  });
});

show("auth-view");
api("/api/me").then(async (result) => {
  account = result.user;
  await refreshLobby();
  await openRequestedDialog();
}).catch((error) => { if (!error.message.includes("Sign in")) message(error.message); });
setInterval(() => {
  if (!account || busy || document.hidden) return;
  (tableId ? refreshTable() : refreshLobby()).catch((error) => message(error.message));
}, 1500);
