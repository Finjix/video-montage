"""Check the pinned remote animation tables against the manifest (sizes, via HEAD)."""
import concurrent.futures
import json
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "assets/runtime.json"


def check(item):
    name, spec = item
    request = urllib.request.Request(spec["urls"][0], method="HEAD")
    with urllib.request.urlopen(request, timeout=45) as response:
        assert int(response.headers["Content-Length"]) == spec["size"], name
    return name


def main():
    value = json.loads(MANIFEST.read_text(encoding="utf-8"))
    with concurrent.futures.ThreadPoolExecutor(4) as executor:
        for name in executor.map(check, value["animations"].items()):
            print(f"verified remote: {name}", flush=True)


if __name__ == "__main__":
    main()
