// Python, the poker engine, and trained NEAT inference live in this worker.
import { loadPyodide } from "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/pyodide.mjs";

let python;
let timer;

async function fetchFile(path, binary = false) {
  const response = await fetch(new URL(path, import.meta.url));
  if (!response.ok) throw new Error(`Cannot load ${path} (${response.status}). Rebuild the static site with web.py.`);
  return binary ? new Uint8Array(await response.arrayBuffer()) : response.text();
}

function run(command) {
  python.globals.set("request_json", JSON.stringify(command));
  return JSON.parse(python.runPython("game.command(request_json)"));
}

function schedule(result) {
  clearTimeout(timer);
  if (result.state.phase === "playing") {
    timer = setTimeout(() => {
      try {
        const next = run({ command: "step" });
        self.postMessage({ type: "state", state: next.state });
        schedule(next);
      } catch (error) {
        self.postMessage({ type: "fatal", error: `The hand could not continue: ${error.message}. Reload to start a fresh game.` });
      }
    }, result.delay);
  }
}

async function initialize() {
  self.postMessage({ type: "loading", message: "Loading Python into your browser…" });
  python = await loadPyodide();
  self.postMessage({ type: "loading", message: "Loading the poker engine and trained NEAT models…" });
  const manifest = JSON.parse(await fetchFile("manifest.json"));
  if (manifest.format !== 1 || !manifest.models.length) throw new Error("Build the site with at least one trained model.");
  python.FS.mkdirTree("/poker");
  await Promise.all(["poker.py", "model_io.py", "browser_game.py", "neat.zip"].map(async (file) => {
    const contents = await fetchFile(`runtime/${file}`, file.endsWith(".zip"));
    python.FS.writeFile(`/poker/${file}`, contents);
  }));
  const models = Object.fromEntries(await Promise.all(manifest.models.map(async ({ name, url }) => [name, JSON.parse(await fetchFile(url))])));
  python.globals.set("models_json", JSON.stringify(models));
  python.globals.set("neat_version", manifest.neat_version);
  python.runPython(`
import sys, json
sys.path[:0] = ["/poker", "/poker/neat.zip"]
import neat
if neat.__version__ != neat_version:
    raise ValueError("The bundled NEAT version does not match the model build.")
from browser_game import BrowserGame
game = BrowserGame(json.loads(models_json))
# Validate every exported graph before enabling play.
from model_io import load_export
for model in game.models.values():
    load_export(model).activate([0.0] * 12)
`);
  self.postMessage({ type: "ready", state: run({ command: "state" }).state });
}

const ready = initialize().catch((error) => {
  self.postMessage({ type: "fatal", error: `Could not load the browser runtime: ${error.message}. Check your connection and reload.` });
  throw error;
});

self.onmessage = async ({ data: { id, command } }) => {
  try {
    await ready;
    const result = run(command);
    self.postMessage({ type: "response", id, state: result.state });
    schedule(result);
  } catch (error) {
    self.postMessage({ type: "response", id, error: error.message });
  }
};
