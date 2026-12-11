"""Check the pinned remote model files and animation tables against the manifest."""
import concurrent.futures
import hashlib
import json
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "assets/runtime.json"


def check(item):
    """Weights and animation tables by size (HEAD); small model files by size and SHA-256."""
    name, spec = item
    url = spec["urls"][0]
    if not name.startswith("model:") or name.endswith(".safetensors"):
        request = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(request, timeout=45) as response:
            assert int(response.headers["Content-Length"]) == spec["size"], name
        return name
    with urllib.request.urlopen(url, timeout=45) as response:
        content = response.read()
    assert len(content) == spec["size"] and hashlib.sha256(content).hexdigest() == spec["sha256"], name
    return name


def main():
    value = json.loads(MANIFEST.read_text(encoding="utf-8"))
    files = [(f"model:{name}/{file}", spec) for name, model in value["models"].items() for file, spec in model["files"].items()]
    files += list(value["animations"].items())
    with concurrent.futures.ThreadPoolExecutor(4) as executor:
        for name in executor.map(check, files):
            print(f"verified remote: {name}", flush=True)


if __name__ == "__main__":
    main()
