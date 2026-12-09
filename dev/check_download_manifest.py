"""Check pinned remote model files against the manifest."""
import concurrent.futures
import hashlib
import json
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "assets/runtime.json"


def check(item):
    name, spec = item
    url = spec["urls"][0]
    if name.endswith(".safetensors"):
        request = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(request, timeout=45) as response:
            assert int(response.headers["Content-Length"]) == spec["size"], name
        return name
    with urllib.request.urlopen(url, timeout=45) as response:
        content = response.read()
    assert len(content) == spec["size"] and hashlib.sha256(content).hexdigest() == spec["sha256"], name
    return name


def main():
    value = json.loads(MANIFEST.read_text())
    files = [(f"{name}/{file}", spec) for name, model in value["models"].items() for file, spec in model["files"].items()]
    with concurrent.futures.ThreadPoolExecutor(4) as executor:
        for name in executor.map(check, files):
            print(f"verified remote: {name}", flush=True)


if __name__ == "__main__":
    main()
