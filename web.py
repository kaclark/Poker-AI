"""Build a static Pyodide table from models trained beforehand."""

import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import distribution, version
import json
from pathlib import Path
import shutil
import webbrowser
from zipfile import ZIP_DEFLATED, ZipFile

import neat

from model_io import export_network
from train import ROOT, load_network


def build_site(output: Path, models=None):
    output = output.resolve()
    if output == ROOT or output in ROOT.parents or output.is_relative_to(ROOT / "web"):
        raise ValueError("Choose a separate output directory, such as dist/.")
    models = list(models) if models is not None else sorted((*ROOT.glob("*.pkl"), *ROOT.glob("models/*.pkl")))
    if not models:
        raise ValueError("Train a model first, or pass --model path/to/model.pkl.")
    # Validate all trusted local models before writing any output.
    exports = [(Path(path), export_network(load_network(path))) for path in models]
    output.mkdir(parents=True, exist_ok=True)
    for name in ("index.html", "style.css", "app.js", "worker.js", "sw.js",
                 "arena.html", "arena.css", "arena.js",
                 "manifest.webmanifest", "icon-192.png", "icon-512.png"):
        shutil.copy2(ROOT / "web" / name, output / name)
    runtime = output / "runtime"
    runtime.mkdir(exist_ok=True)
    for name in ("poker.py", "model_io.py", "browser_game.py"):
        shutil.copy2(ROOT / name, runtime / name)
    # Ship the exact pure-Python NEAT implementation used during export.
    package_root = Path(neat.__file__).parent
    with ZipFile(runtime / "neat.zip", "w", ZIP_DEFLATED) as archive:
        for path in sorted(package_root.rglob("*.py")):
            archive.write(path, str(Path("neat") / path.relative_to(package_root)))
    metadata = distribution("neat-python")
    licenses = [path for path in metadata.files or [] if path.name.startswith("LICENSE")]
    if not licenses:
        raise ValueError("The neat-python distribution is missing its license.")
    (runtime / "NEAT-LICENSE.txt").write_text(metadata.locate_file(licenses[0]).read_text())
    model_dir = output / "models"
    model_dir.mkdir(exist_ok=True)
    for stale in model_dir.glob("model-*.json"):
        stale.unlink()
    manifest = {"format": 1, "neat_version": version("neat-python"), "models": []}
    names = set()
    for index, (path, data) in enumerate(exports):
        name = str(path.resolve().relative_to(ROOT)) if path.resolve().is_relative_to(ROOT) else path.name
        if name in names:
            raise ValueError(f"Duplicate model name: {name}")
        names.add(name)
        filename = f"models/model-{index:03d}.json"
        (output / filename).write_text(json.dumps(data, allow_nan=False))
        manifest["models"].append({"name": name, "url": filename})
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist", help="static site directory (default: dist)")
    parser.add_argument("--model", type=Path, action="append", help="trusted trained pickle; repeat to select models")
    parser.add_argument("--serve", action="store_true", help="preview built files using a static HTTP server")
    parser.add_argument("--open", action="store_true", help="serve and open the static preview in your browser")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    try:
        manifest = build_site(args.output, args.model)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(f"Built {len(manifest['models'])} trained models into {args.output.resolve()}", flush=True)
    print("Upload this directory to any static host. Gameplay and NEAT inference run in the browser.", flush=True)
    if args.serve or args.open:
        handler = partial(SimpleHTTPRequestHandler, directory=str(args.output.resolve()))
        with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
            url = f"http://127.0.0.1:{server.server_port}/"
            print(f"Static preview: {url} (Ctrl+C to stop)", flush=True)
            if args.open:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
