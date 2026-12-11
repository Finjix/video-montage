"""System Python packages, FFmpeg on PATH, and verified downloads of models and animation tables.

Importing this module never installs anything."""
from __future__ import annotations

import hashlib
import http.client
import importlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "assets/runtime.json"
# Import name -> distribution, per feature. Everything lives in the system Python.
FEATURES = {"media": {"numpy": "numpy", "PIL": "Pillow"},
            "packaging": {"numpy": "numpy", "PIL": "Pillow", "cv2": "opencv-python-headless"},
            "asr": {"numpy": "numpy", "PIL": "Pillow", "qwen_asr": "qwen-asr", "transformers": "transformers",
                    "accelerate": "accelerate", "huggingface_hub": "huggingface-hub", "torch": "torch"}}
TORCH = "2.11.0"
PIP_INSTALL = "python -m pip install -r requirements.txt"


class RuntimeFailure(RuntimeError):
    """Unavailable runtime; retry the original command after fixing the reported cause."""


def cache() -> Path:
    root = Path(os.environ.get("VIDEO_MONTAGE_CACHE_DIR") or ROOT / "runtime-cache").resolve()
    return root


def manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def note(message: str):
    print(f"runtime: {message}", file=sys.stderr, flush=True)


def checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def valid(path: Path, spec: dict, *, remember=True) -> bool:
    if not path.is_file() or path.stat().st_size != spec["size"]:
        return False
    receipt = path.with_name(path.name + ".verified.json")
    stat = path.stat()
    signature = {"sha256": spec["sha256"], "size": stat.st_size, "mtime": stat.st_mtime_ns}
    try:
        if json.loads(receipt.read_text(encoding="utf-8")) == signature:
            return True
    except (OSError, ValueError):
        pass
    if checksum(path) != spec["sha256"]:
        return False
    if remember:
        save(receipt, signature)
    return True


def save(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + f".{os.getpid()}.partial")
    partial.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(partial, path)


@contextmanager
def locked(name: str):
    """OS locks are released on crashes, so abandoned setup cannot block future runs."""
    folder = cache() / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (hashlib.sha256(name.encode()).hexdigest() + ".lock")
    with path.open("a+b") as stream:
        stream.seek(0, 2)
        if not stream.tell():
            stream.write(b"0"); stream.flush()
        deadline = time.monotonic() + 1800
        while True:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise RuntimeFailure(f"Timed out waiting for {name}; retry the command")
                time.sleep(.1)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def fetch(path: Path, spec: dict) -> Path:
    """Resume a verified file from approved sources, without publishing partial downloads."""
    with locked(str(path)):
        if valid(path, spec):
            return path
        if os.environ.get("VIDEO_MONTAGE_OFFLINE") == "1":
            raise RuntimeFailure(f"Offline cache missing or damaged: {path}; retry online")
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".partial")
        failures = []
        for url in spec["urls"]:
            for attempt in range(2):
                try:
                    offset = partial.stat().st_size if partial.exists() else 0
                    if offset >= spec["size"]:
                        if offset == spec["size"] and checksum(partial) == spec["sha256"]:
                            os.replace(partial, path)
                            valid(path, spec)
                            return path
                        partial.unlink(); offset = 0
                    headers = {"User-Agent": "video-montage/0.2.0"}
                    if offset:
                        headers["Range"] = f"bytes={offset}-"
                    note(f"downloading {path.name} ({offset}/{spec['size']} bytes)")
                    request = urllib.request.Request(url, headers=headers)
                    with urllib.request.urlopen(request, timeout=45) as response:
                        resumed = response.status == 206 and response.headers.get("Content-Range", "").startswith(f"bytes {offset}-")
                        with partial.open("ab" if resumed else "wb") as output:
                            received = offset if resumed else 0
                            last_progress = time.monotonic()
                            while block := response.read(1024 * 1024):
                                received += len(block)
                                if received > spec["size"]:
                                    raise ValueError("download larger than declared size")
                                output.write(block)
                                if time.monotonic() - last_progress >= 10:
                                    note(f"{path.name}: {received}/{spec['size']} bytes")
                                    last_progress = time.monotonic()
                    if partial.stat().st_size != spec["size"] or checksum(partial) != spec["sha256"]:
                        partial.unlink(missing_ok=True)
                        raise ValueError("size or SHA-256 mismatch")
                    os.replace(partial, path)
                    valid(path, spec)
                    return path
                except (OSError, ValueError, http.client.HTTPException) as exc:
                    failures.append(f"{url}: {exc}")
                    if attempt == 0:
                        time.sleep(.25)
        raise RuntimeFailure(f"Cannot download {path.name}. Retry the original command. " + "; ".join(failures))


def device() -> str:
    forced = os.environ.get("VIDEO_MONTAGE_DEVICE", "auto")
    if forced not in ("auto", "cpu", "cuda"):
        raise RuntimeFailure("VIDEO_MONTAGE_DEVICE must be auto, cpu or cuda")
    if forced != "auto":
        return "cu128" if forced == "cuda" else "cpu"
    try:
        result = subprocess.run(["nvidia-smi"], capture_output=True, text=True, timeout=10,
                                creationflags=0x08000000 if os.name == "nt" else 0)
        match = re.search(r"CUDA(?: UMD)? Version:\s*(\d+)\.(\d+)", result.stdout)
        if result.returncode == 0 and match and tuple(map(int, match.groups())) >= (12, 8):
            return "cu128"
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "cpu"


def missing_packages(feature: str) -> list[str]:
    import importlib.util
    return [dist for module, dist in FEATURES[feature].items() if importlib.util.find_spec(module) is None]


def ensure(feature: str):
    if feature == "base":
        return
    if feature not in FEATURES:
        raise RuntimeFailure(f"Unknown runtime feature: {feature}")
    if feature in ("media", "packaging"):
        if missing := missing_packages(feature):
            raise RuntimeFailure(f"Missing Python packages ({', '.join(missing)}); run {PIP_INSTALL} from the repo root")
        return
    ensure("media")
    if not missing_packages("asr"):
        return
    with locked("packages-asr"):
        importlib.invalidate_caches()
        if not missing_packages("asr"):
            return
        if os.environ.get("VIDEO_MONTAGE_OFFLINE") == "1":
            raise RuntimeFailure("ASR dependencies are not installed; retry online")
        selected = device()
        note(f"installing ASR dependencies into the system Python ({selected}; PyTorch is about 2.6 GB: "
             "allow 10-30 min on first use)")
        command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                   "-r", str(ROOT / "requirements" / "asr.txt"), f"torch=={TORCH}+{selected}",
                   "--extra-index-url", f"https://download.pytorch.org/whl/{selected}"]
        # pip shows no progress without a terminal: a heartbeat says the setup is still alive.
        done = threading.Event()

        def heartbeat(started=time.monotonic()):
            while not done.wait(60):
                note(f"still installing ASR dependencies ({(time.monotonic() - started) / 60:.0f} min)")
        threading.Thread(target=heartbeat, daemon=True).start()
        try:
            result = subprocess.run(command, stdout=sys.stderr, stderr=sys.stderr)
        finally:
            done.set()
        if result.returncode:
            raise RuntimeFailure("ASR dependency setup failed; retry the original command")
        importlib.invalidate_caches()


def binary(name: str) -> Path:
    """FFmpeg tool from the system PATH."""
    found = shutil.which(name)
    if not found:
        raise RuntimeFailure(f"{name} not found on PATH; install FFmpeg system-wide and add its bin folder to PATH")
    return Path(found)


class Executable(os.PathLike):
    """Resolve only when a command is actually constructed, never during module import."""
    def __init__(self, name):
        self.name = name

    def __fspath__(self):
        return str(binary(self.name))

    def __str__(self):
        return self.__fspath__()


def models() -> Path:
    ensure("asr")
    folder = cache() / "models"
    for name, spec in manifest()["models"].items():
        for filename, item in spec["files"].items():
            fetch(folder / name / filename, item)
    return folder


def animation(filename: str, digest: str) -> Path:
    spec = manifest()["animations"].get(filename)
    if not spec or spec["sha256"] != digest:
        raise RuntimeFailure(f"Unregistered animation table: {filename}")
    return fetch(cache() / "animations" / filename, spec)


def animation_tables(effects) -> dict[str, str]:
    """Table file -> sha256 of every large shader table the given subtitle entrances render with."""
    tables = {}

    def visit(item):
        if isinstance(item, dict):
            if item.get("table_file"):
                tables[item["table_file"]] = item.get("table_sha256")
            for child in item.values():
                visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)
    for effect in effects:
        path = ROOT / "assets/packaging/animations/parameters" / f"{effect}.json"
        if path.is_file():
            visit(json.loads(path.read_text(encoding="utf-8")))
    return tables


def prefetch_animations(effects, workers: int = 4) -> None:
    """Download the tables of these entrances in parallel up front (the renderer would fetch them one by one)."""
    from concurrent.futures import ThreadPoolExecutor
    specs = manifest()["animations"]
    missing = [(name, digest) for name, digest in animation_tables(effects).items()
               if name in specs and not valid(cache() / "animations" / name, specs[name], remember=False)]
    if not missing:
        return
    note(f"downloading {len(missing)} animation tables ({sum(specs[n]['size'] for n, _ in missing) // 1024 ** 2} MB)")
    with ThreadPoolExecutor(workers) as executor:
        list(executor.map(lambda row: animation(*row), missing))


def status(feature="base") -> dict:
    """Inspect only: no network, no import of optional libraries, no cache writes."""
    value = manifest()
    packages = {}
    for module, dist in FEATURES.get(feature, {}).items():
        try:
            version = importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            version = None
        packages[dist] = {"version": version}
    missing = missing_packages(feature) if feature in FEATURES else []
    tools = {}
    if feature in FEATURES:
        for name in ("ffmpeg", "ffprobe"):
            tools[name] = shutil.which(name)
            if not tools[name]:
                missing.append(name)
    if feature == "asr":
        for name, spec in value["models"].items():
            missing += [f"{name}/{file}" for file, item in spec["files"].items()
                        if not valid(cache() / "models" / name / file, item, remember=False)]
    return {"feature": feature, "cache_dir": str(cache()), "python": sys.executable,
            "packages": packages, "tools": tools, "missing": missing}
