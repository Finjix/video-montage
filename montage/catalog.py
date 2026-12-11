"""Source catalog: frame clock, camera cuts, speech units with clean cut frames, and one contact sheet per source.

`prepare` analyses every source once. `annotate` applies the agent's people, speaker and transcript
corrections (corrected text inherits the recognized words' times) and rewrites the catalog.
"""
from __future__ import annotations

import math
import re
import subprocess
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from montage import asr as ASR
from montage import rules, text_library
from montage.common import FFMPEG, FFPROBE, FONT, REJECTED, digest, log, pool, probe, read, run, write

THUMB_W, THUMB_H = 64, 114
CUT_DIFFERENCE = 0.07       # adjacent-frame mean difference that marks a camera cut / unstable edge
SOFT_CUT, ISOLATION = 0.03, 3.0  # a same-background cut (zoom-in, jump cut) stays under CUT_DIFFERENCE but towers over every neighbour
ENDPOINT_DIFFERENCE = 0.12  # 13-frame endpoint distance at a clip edge (dissolves, fast zooms)
EDGE_SECONDS = 0.5          # time at each clip edge that must stay free of dissolves, flashes and fast motion
ZOOM_STEP, ZOOM_ISOLATION = 0.005, 4.0  # a punch-in / snap zoom: >= 0.5 % scale in one frame, 4x every neighbour
ZOOM_NEIGHBOURS, ZOOM_CUT_GUARD = 5, 5    # frames compared on each side; frames beside a camera cut carry no scale
HOP = 0.01                  # energy envelope resolution (seconds)
CLAUSE_PAUSE = 0.35         # a pause this long always ends a unit
SENTENCE_PAUSE = 0.6
LEAD, TAIL = 0.02, 0.03     # kept beyond the energy island around the words
GROW_LEFT, GROW_RIGHT = 0.12, 0.25  # an island grows through audible onset/decay at most this far
SILENT_EDGE = 0.045         # muted audio at every clip edge (the cut check reads 40 ms)
BED_MARGIN = 6.0            # speech onset/decay rises this far above a music or ambience bed under the voice
MAX_HEAD, MAX_TAIL = 0.45, 0.55  # longest pause kept before / after the speech of a clip
HEARD_RECALL, HEARD_PRECISION = 0.5, 0.4   # share of a unit's text heard in its span alone / of what is heard there
                                          # that is its text; below either, the span holds other words
UNTIMED = 0.3               # audible sound this long beside a unit's protected span, before the neighbouring words: the
                            # recognized times are off (speech said later or earlier) and no clip may be cut there
STRONG = "。！？!?…"
WEAK = "，、；：,;:"
SHEET_TILE = (135, 240)
BEAT_KINDS = ("talk", "scene")                 # talk: a message that stands alone for the viewer; scene: acting that needs the other lines
BEAT_ROLES = ("hook", "body", "payoff", "cta")  # position in a video: opener, middle, result, call to action
UNIT_RANGE = re.compile(r"U\d+(?:\.\d+)?(?:-U\d+(?:\.\d+)?)?")
TOPIC = re.compile(r"[a-z0-9][a-z0-9-]{1,39}")  # beats sharing a topic make the same point and can stand in for each other
BEAT_FIELDS = ("units", "kind", "role", "gist", "topic", "also", "opening", "closing")


# ----------------------------------------------------------------------------------- media analysis

def video_clock(path: Path) -> dict:
    """Constant frame rate from timestamp 0, read from packet timestamps (no decode)."""
    info = probe(path)
    stream = next((row for row in info["streams"] if row["codec_type"] == "video"), None)
    if stream is None:
        raise ValueError(f"{path.name}: no video stream")
    fps = Fraction(stream["avg_frame_rate"])
    tick = Fraction(stream["time_base"])
    output = run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts",
                  "-of", "csv=p=0", path])
    stamps = sorted(int(value) for value in output.split() if value.strip().lstrip("-").isdigit())
    if fps <= 0 or not stamps:
        raise ValueError(f"{path.name}: unreadable frame timestamps")
    tolerance = max(tick / 2, Fraction(1, 1_000_000))
    if any(abs(stamp * tick - Fraction(index) / fps) > tolerance for index, stamp in enumerate(stamps)):
        raise ValueError(f"{path.name}: variable frame rate or nonzero start; make a constant-frame-rate copy first")
    audio = any(row["codec_type"] == "audio" for row in info["streams"])
    return {"fps_num": fps.numerator, "fps_den": fps.denominator, "frames": len(stamps),
            "duration": round(float(len(stamps) / fps), 6), "width": int(stream["width"]),
            "height": int(stream["height"]), "audio": audio}


def tiny(frame: np.ndarray) -> np.ndarray:
    """16x19 grey fingerprint of a 64x114 RGB thumbnail (render lineage checks)."""
    return (frame.reshape(19, 6, 16, 4, 3).mean(axis=(1, 3, 4)) * 255).astype(np.uint8)


def frame_zoom(before: np.ndarray, after: np.ndarray, iterations: int = 4) -> float:
    """Log scale from one grey thumbnail to the next (zoom about the centre plus a shift), by reweighted least
    squares on brightness constancy: pixels a gesture or a face moves through count less than the whole frame,
    so only a camera or digital zoom reads as scale."""
    h, w = before.shape
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    rx, ry = xs - (w - 1) / 2, ys - (h - 1) / 2
    log_scale, tx, ty = 0.0, 0.0, 0.0
    weight = np.ones_like(before)
    for _ in range(iterations):
        factor = math.exp(-log_scale)
        sx, sy = (w - 1) / 2 + rx * factor - tx, (h - 1) / 2 + ry * factor - ty
        x0 = np.clip(np.floor(sx).astype(int), 0, w - 2)
        y0 = np.clip(np.floor(sy).astype(int), 0, h - 2)
        fx, fy = np.clip(sx - x0, 0, 1), np.clip(sy - y0, 0, 1)
        warped = (before[y0, x0] * (1 - fx) * (1 - fy) + before[y0, x0 + 1] * fx * (1 - fy)
                  + before[y0 + 1, x0] * (1 - fx) * fy + before[y0 + 1, x0 + 1] * fx * fy)
        gy, gx = np.gradient(warped)
        jacobian = np.stack([-(gx * rx + gy * ry), -gx, -gy], -1)
        error = after - warped
        valid = ((sx > 1) & (sx < w - 2) & (sy > 1) & (sy < h - 2)).ravel()
        rows, values, weights = jacobian.reshape(-1, 3)[valid], error.ravel()[valid], weight.ravel()[valid]
        delta = np.linalg.lstsq(rows * weights[:, None], values * weights, rcond=None)[0]
        log_scale, tx, ty = log_scale + float(delta[0]), tx + float(delta[1]), ty + float(delta[2])
        residual = np.abs(error - jacobian @ delta)
        spread = 1.4826 * float(np.median(residual)) + 1e-4
        weight = 1.0 / (1.0 + (residual / (2.5 * spread)) ** 2)
    return log_scale


def visual_series(path: Path, frames: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Per-frame adjacent difference, 13-frame endpoint distance, zoom (log scale from the previous frame) and
    fingerprints on 64x114 thumbnails."""
    size = THUMB_W * THUMB_H * 3
    command = [str(FFMPEG), "-v", "error", "-nostdin", "-threads", "0", "-i", str(path), "-an",
               "-vf", f"scale={THUMB_W}:{THUMB_H}:flags=area,format=rgb24", "-fps_mode", "passthrough",
               "-f", "rawvideo", "-"]
    adjacent = np.zeros(frames, np.float32)
    endpoint = np.full(frames, np.nan, np.float32)
    zoom = np.zeros(frames, np.float32)
    prints = np.zeros((frames, 19, 16), np.uint8)
    window: deque = deque(maxlen=13)
    count = 0
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        while (block := process.stdout.read(size)) and len(block) == size:
            frame = np.frombuffer(block, np.uint8).astype(np.float32) / 255
            if count >= frames:
                count += 1
                continue
            prints[count] = tiny(frame.reshape(THUMB_H, THUMB_W, 3))
            if window:
                adjacent[count] = float(np.mean(np.abs(frame - window[-1])))
                zoom[count] = frame_zoom(window[-1].reshape(THUMB_H, THUMB_W, 3).mean(axis=2),
                                         frame.reshape(THUMB_H, THUMB_W, 3).mean(axis=2))
            window.append(frame)
            if len(window) == 13:
                endpoint[count - 12] = float(np.mean(np.abs(window[-1] - window[0])))
            count += 1
    if count != frames:
        raise ValueError(f"{path.name}: decoded {count} frames, timestamps list {frames}")
    return adjacent, endpoint, zoom, prints


def camera_cuts(adjacent: np.ndarray) -> list[int]:
    """Frames that start a new shot: a spike well above its neighbourhood, so steady motion and duplicated-frame
    flicker are not cuts. A softer single-frame spike ISOLATION times above every neighbour is a cut too: a zoom-in on
    the same set or a jump cut differs little per pixel, and a few frames of it at a clip edge flash on screen.
    The onset of a motion burst can still read as a cut; annotations can merge it."""
    cuts = []
    for i in range(1, len(adjacent)):
        value = adjacent[i]
        if value <= SOFT_CUT:
            continue
        around = np.concatenate([adjacent[max(1, i - 8):i], adjacent[i + 1:i + 9]])
        hard = value > CUT_DIFFERENCE and not (around.size and value < 3 * float(np.percentile(around, 75)))
        soft = not around.size or value >= ISOLATION * float(np.max(around))
        if not (hard or soft):
            continue
        if cuts and i - cuts[-1] < 6:
            if value > adjacent[cuts[-1]]:
                cuts[-1] = i
            continue
        cuts.append(i)
    return cuts


def mask_cuts(adjacent: np.ndarray, endpoint: np.ndarray, cuts: list[int]) -> tuple[np.ndarray, np.ndarray]:
    """A plain camera cut near a clip edge is not instability: it only makes the edge shot short, and the plan
    solver already keeps every shot of a video at least MIN_SHOT frames long."""
    adjacent, endpoint = adjacent.copy(), endpoint.copy()
    for cut in cuts:
        adjacent[cut] = 0.0
        endpoint[max(0, cut - 12):cut] = 0.0    # endpoint[i] compares frames i and i + 12
    return adjacent, endpoint


def edge_frames(fps: float) -> int:
    return max(13, round(EDGE_SECONDS * fps))


def zooming(zoom: np.ndarray | None, frames: int, cuts: list[int]) -> np.ndarray:
    """Frames where the framing snaps closer or wider (a punch-in, the start of a quick push, a whip): one frame
    scales far more than its neighbours, so a speaker leaning in or gesturing does not count. Right after a cut to
    another clip such a snap reads as a jump; inside a clip it is the source's own move and stays."""
    flags = np.zeros(frames, bool)
    if zoom is None or len(zoom) != frames:
        return flags
    size = np.abs(zoom.astype(np.float64))
    size[0] = 0.0
    for cut in cuts:
        size[max(0, cut - ZOOM_CUT_GUARD):cut + ZOOM_CUT_GUARD + 1] = 0.0
    for frame in np.nonzero(size >= ZOOM_STEP)[0]:
        around = np.concatenate([size[max(0, frame - ZOOM_NEIGHBOURS):frame], size[frame + 1:frame + ZOOM_NEIGHBOURS + 1]])
        flags[frame] = not around.size or size[frame] >= ZOOM_ISOLATION * float(np.max(around))
    return flags


def head_stable(adjacent: np.ndarray, endpoint: np.ndarray, frame: int, edge: int, zoom: np.ndarray | None = None) -> bool:
    """A clip may start at `frame`: no transition or zoom inside its first `edge` frames."""
    end = min(len(adjacent), frame + edge)
    if end - frame < 13:
        return False
    if zoom is not None and zoom[frame + 1:end].any():
        return False
    return float(np.max(adjacent[frame + 1:end])) <= CUT_DIFFERENCE and not endpoint[frame] > ENDPOINT_DIFFERENCE


def tail_stable(adjacent: np.ndarray, endpoint: np.ndarray, frame: int, edge: int, zoom: np.ndarray | None = None) -> bool:
    """A clip may end before `frame` (exclusive): no transition or zoom inside its last `edge` frames."""
    start = max(0, frame - edge)
    if frame - start < 13 or frame > len(adjacent):
        return False
    if zoom is not None and zoom[start + 1:frame].any():
        return False
    return float(np.max(adjacent[start + 1:frame])) <= CUT_DIFFERENCE and not endpoint[frame - 13] > ENDPOINT_DIFFERENCE


def audio_samples(path: Path) -> np.ndarray:
    result = subprocess.run([str(FFMPEG), "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0", "-vn",
                             "-ac", "1", "-ar", str(ASR.SAMPLE_RATE), "-f", "f32le", "-"], capture_output=True)
    if result.returncode:
        raise RuntimeError(f"{path.name}: cannot decode audio")
    return np.frombuffer(result.stdout, dtype="<f4").copy()


def energy(samples: np.ndarray) -> np.ndarray:
    """dBFS per 10 ms hop over a 20 ms window."""
    hop = round(ASR.SAMPLE_RATE * HOP)
    count = len(samples) // hop
    if not count:
        return np.zeros(0, np.float32)
    power = (samples[:count * hop].reshape(count, hop) ** 2).mean(axis=1)
    smoothed = np.convolve(power, [0.5, 0.5], mode="same")
    return (10 * np.log10(np.maximum(smoothed, 1e-12))).astype(np.float32)


# ----------------------------------------------------------------------------------- speech units

def split_units(words: list[dict]) -> list[dict]:
    """Clauses: end at punctuation or a pause; `sentence_end` marks complete sentences."""
    units, current = [], []
    for index, word in enumerate(words):
        current.append(word)
        following = words[index + 1] if index + 1 < len(words) else None
        tail = word["word"].rstrip()
        gap = following["start"] - word["end"] if following else math.inf
        strong = tail.endswith(tuple(STRONG))
        if following is None or strong or tail.endswith(tuple(WEAK)) or gap >= CLAUSE_PAUSE:
            units.append({"words": current, "sentence_end": strong or gap >= SENTENCE_PAUSE})
            current = []
    return units


def threshold(env: np.ndarray) -> float:
    """Level below which audio is a pause. A source with music or ambience mixed under the voice never reaches
    -35 dBFS between words; its pauses are measured against that bed instead."""
    floor = float(np.percentile(env, 10)) if env.size else -90.0
    return max(min(-35.0, max(floor + 10.0, -50.0)), floor + BED_MARGIN)


def island(env: np.ndarray, limit: float, start: float, end: float, lower: float, upper: float) -> tuple[float, float]:
    """Grow a word span through adjacent audible energy (breath, decay), never into the neighbouring words."""
    left, right = int(round(start / HOP)), int(round(end / HOP))
    floor, ceiling = max(int(math.ceil(lower / HOP)), left - round(GROW_LEFT / HOP)), min(int(upper / HOP), right + round(GROW_RIGHT / HOP))
    while left > floor and left - 1 < len(env) and env[left - 1] > limit:
        left -= 1
    while right < ceiling and right < len(env) and env[right] > limit:
        right += 1
    return min(start, left * HOP), max(end, right * HOP)


def sound_edge(env: np.ndarray, limit: float, edge: float, bound: float) -> float:
    """Where audible sound starting at `edge` dies away towards `bound` (either direction), bridging dips shorter
    than a pause."""
    step, gap = (1 if bound >= edge else -1), round(ASR.PAUSE_MIN / HOP)
    index = int(round(edge / HOP)) if step > 0 else int(round(edge / HOP)) - 1
    reached, quiet = edge, 0
    while 0 <= index < len(env) and (index * HOP < bound if step > 0 else (index + 1) * HOP > bound) and quiet < gap:
        if env[index] > limit:
            reached, quiet = ((index + 1) * HOP if step > 0 else index * HOP), 0
        else:
            quiet += 1
        index += step
    return min(reached, bound) if step > 0 else max(reached, bound)


def apply_times(sid: str, units: list[dict], times: dict, duration: float) -> list[dict]:
    """Spoken spans the agent measured on the audio: a unit's words are stretched onto [start, end]."""
    unknown = set(times) - {unit["id"] for unit in units}
    if unknown:
        raise ValueError(f"{sid} times: unknown units {sorted(unknown)}")
    result = []
    for unit in units:
        if unit["id"] not in times:
            result.append(unit)
            continue
        start, end = times[unit["id"]]
        if end > duration + 1e-6:
            raise ValueError(f"{sid} times {unit['id']}: ends at {end} s, after the source ({duration:.2f} s)")
        old_start, old_end = unit["words"][0]["start"], unit["words"][-1]["end"]
        scale = (end - start) / max(old_end - old_start, 1e-6)
        words = [{**word, "start": round(start + (word["start"] - old_start) * scale, 3),
                  "end": round(start + (word["end"] - old_start) * scale, 3)} for word in unit["words"]]
        result.append({**unit, "words": words, "timed": True})
    for before, after in zip(result, result[1:]):
        if (before.get("timed") or after.get("timed")) and before["words"][-1]["end"] > after["words"][0]["start"] + 1e-6:
            raise ValueError(f"{sid} times: {before['id']} (to {before['words'][-1]['end']:.2f} s) overlaps {after['id']} "
                             f"(from {after['words'][0]['start']:.2f} s); time both from the audio")
    return result


def unit_text(words: list[dict]) -> str:
    return "".join(word["word"] for word in words).strip()


def finish_units(units: list[dict], env: np.ndarray, clock: dict, series: tuple) -> list[dict]:
    """Protected speech span and clean in/out frames of every unit (neighbours bound the cut window). `series` is
    (adjacent, endpoint) plus the per-frame zoom in catalogs prepared with it."""
    fps = clock["fps_num"] / clock["fps_den"]
    limit = threshold(env)
    for index, unit in enumerate(units):
        words = unit["words"]
        lower = units[index - 1]["words"][-1]["end"] if index else 0.0
        upper = units[index + 1]["words"][0]["start"] if index + 1 < len(units) else clock["duration"]
        lo, hi = island(env, limit, words[0]["start"], words[-1]["end"], lower, upper)
        unit["protect"] = [round(max(lower, lo - LEAD), 3), round(min(upper, hi + TAIL), 3)]
    for index, unit in enumerate(units):
        # Sound no word covers right beside a unit means its times (or a neighbour's) are off: speech would be cut.
        before = units[index - 1] if index else None
        after = units[index + 1] if index + 1 < len(units) else None
        unit["untimed"] = []
        if not (unit.get("timed") or (after or {}).get("timed")):
            reach = sound_edge(env, limit, unit["protect"][1], after["words"][0]["start"] if after else clock["duration"])
            if reach - unit["protect"][1] >= UNTIMED:
                unit["untimed"].append(["after", round(unit["protect"][1], 2), round(reach, 2)])
        if not (unit.get("timed") or (before or {}).get("timed")):
            reach = sound_edge(env, limit, unit["protect"][0], before["words"][-1]["end"] if before else 0.0)
            if unit["protect"][0] - reach >= UNTIMED:
                unit["untimed"].append(["before", round(reach, 2), round(unit["protect"][0], 2)])
    adjacent, endpoint = mask_cuts(series[0], series[1], clock["cuts"])
    zoom = zooming(series[2] if len(series) > 2 else None, clock["frames"], clock["cuts"])
    edge = edge_frames(fps)
    for index, unit in enumerate(units):
        # A neighbour's decay outside this unit's protected span is muted by render; only its words bound the window.
        before = units[index - 1]["words"][-1]["end"] if index else 0.0
        after = units[index + 1]["words"][0]["start"] if index + 1 < len(units) else clock["duration"]
        first = math.ceil(max(before, unit["protect"][0] - MAX_HEAD) * fps - 1e-9)
        last = math.floor((unit["protect"][0] - SILENT_EDGE) * fps + 1e-9)
        sides = {side for side, *_ in unit["untimed"]}
        unit["in_frames"] = [] if "before" in sides else \
            ranges(f for f in range(max(0, first), last + 1) if head_stable(adjacent, endpoint, f, edge, zoom))
        first = math.ceil((unit["protect"][1] + SILENT_EDGE) * fps - 1e-9)
        last = math.floor(min(after, unit["protect"][1] + MAX_TAIL) * fps + 1e-6)
        if index + 1 == len(units):              # speech running to the source's end may end with it (nothing follows)
            first, last = min(first, clock["frames"]), max(last, clock["frames"])
        unit["out_frames"] = [] if "after" in sides else ranges(f for f in range(first, min(clock["frames"], last) + 1)
                                                                  if tail_stable(adjacent, endpoint, f, edge, zoom))
        unit["text"] = unit_text(unit["words"])
        unit["start"], unit["end"] = unit["words"][0]["start"], unit["words"][-1]["end"]
    return units


def ranges(frames) -> list[list[int]]:
    result = []
    for frame in frames:
        if result and frame == result[-1][1] + 1:
            result[-1][1] = frame
        else:
            result.append([frame, frame])
    return result


from montage.timeline import expand, rejected_entries, rejected_hits


# ----------------------------------------------------------------------------------- sheets

def fingerprints(path: Path) -> np.ndarray:
    """Fingerprints of every frame of a rendered video (same scaling path as the source analysis)."""
    data = run([FFMPEG, "-v", "error", "-nostdin", "-threads", "0", "-i", path, "-an", "-vf",
                f"scale={THUMB_W}:{THUMB_H}:flags=area,format=rgb24", "-fps_mode", "passthrough", "-f", "rawvideo", "-"], binary=True)
    frames = np.frombuffer(data, np.uint8).reshape(-1, THUMB_H, THUMB_W, 3).astype(np.float32) / 255
    return np.stack([tiny(frame) for frame in frames]) if len(frames) else np.zeros((0, 19, 16), np.uint8)


def grab(path: Path, numbers: list[int], size=SHEET_TILE) -> dict[int, Image.Image]:
    """Decode selected frames at tile size in one pass."""
    wanted = sorted(set(numbers))
    if not wanted:
        return {}
    expression = "+".join(f"eq(n\\,{n})" for n in wanted)
    width, height = size
    data = run([FFMPEG, "-v", "error", "-nostdin", "-i", path, "-an", "-vf",
                f"select='{expression}',scale={width}:{height}:flags=area,format=rgb24", "-fps_mode", "passthrough",
                "-f", "rawvideo", "-"], binary=True)
    frame = width * height * 3
    if len(data) != frame * len(wanted):
        raise RuntimeError(f"{path.name}: decoded {len(data) // frame} of {len(wanted)} sheet frames")
    return {n: Image.frombytes("RGB", (width, height), data[i * frame:(i + 1) * frame]) for i, n in enumerate(wanted)}


def label_font(size: int = 16):
    try:
        return ImageFont.truetype(str(FONT), size)
    except OSError:
        return ImageFont.load_default()


def tile_sheet(tiles: list[tuple[Image.Image, str]], target: Path, columns: int = 8, title: str = "") -> Path:
    width, height = SHEET_TILE
    rows = max(1, math.ceil(len(tiles) / columns))
    top = 34 if title else 0
    sheet = Image.new("RGB", (columns * width, top + rows * (height + 22)), "#151515")
    draw = ImageDraw.Draw(sheet)
    font = label_font()
    if title:
        draw.text((6, 6), title, fill="white", font=label_font(20))
    for index, (image, label) in enumerate(tiles):
        x, y = (index % columns) * width, top + (index // columns) * (height + 22)
        sheet.paste(image, (x, y + 20))
        draw.text((x + 3, y + 1), label, fill="#ffd400", font=font)
    target.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(target, quality=85)
    return target


def asset_sheet(asset_root: Path, target: Path) -> Path | None:
    """Every 9:16 overlay PNG of the asset pack, cropped to its visible content (text pins, nameplates, disclaimer)."""
    width, gap = 540, 26
    crops = []
    for path in sorted(asset_root.rglob("*.png")):
        with Image.open(path) as image:
            if image.width * 16 != image.height * 9:
                continue
            rgba = image.convert("RGBA")
        box = rgba.getchannel("A").getbbox()
        if not box:
            continue
        crop = rgba.crop(box)
        scale = min(width / crop.width, 220 / crop.height)
        crop = crop.resize((max(1, round(crop.width * scale)), max(1, round(crop.height * scale))))
        crops.append((crop, path.name))
    if not crops:
        return None
    columns = 2
    rows = [crops[i:i + columns] for i in range(0, len(crops), columns)]
    heights = [max(c.height for c, _ in row) + gap for row in rows]
    sheet = Image.new("RGB", (columns * width, sum(heights) + 34), "#5a5a5a")
    draw = ImageDraw.Draw(sheet)
    draw.text((6, 6), f"assets {asset_root}", fill="white", font=label_font(20))
    y = 34
    for row, height in zip(rows, heights):
        for column, (crop, name) in enumerate(row):
            draw.text((column * width + 4, y + 2), name, fill="#ffd400", font=label_font())
            sheet.paste(crop, (column * width, y + gap - 4), crop)
        y += height
    target.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(target, quality=88)
    return target


def source_sheet(path: Path, sid: str, shots: list[list[int]], target: Path) -> Path:
    middles = [(start + end) // 2 for start, end in shots]
    images = grab(path, middles)
    tiles = [(images[m], f"{sid} #{i} f{s}-{e - 1}") for i, ((s, e), m) in enumerate(zip(shots, middles), 1)]
    return tile_sheet(tiles, target, title=f"{sid} {path.name}")


# ----------------------------------------------------------------------------------- prepare

def shots_of(cuts: list[int], frames: int) -> list[list[int]]:
    edges = [0, *cuts, frames]
    return [[a, b] for a, b in zip(edges, edges[1:]) if b > a]


def analyse(source: dict, clock: dict, directory: Path) -> dict:
    """Visual pass of one source (CPU): differences, fingerprints, camera cuts and the contact sheet."""
    started = time.monotonic()
    path = Path(source["path"])
    adjacent, endpoint, zoom, prints = visual_series(path, clock["frames"])
    np.savez_compressed(directory / f"{source['id']}.npz", adjacent=adjacent, endpoint=endpoint, zoom=zoom, prints=prints)
    cuts = camera_cuts(adjacent)
    shots = shots_of(cuts, clock["frames"])
    sheet = source_sheet(path, source["id"], shots, directory / f"{source['id']}.jpg")
    log(f"prepare: {source['id']} pictures analysed ({clock['frames']} frames, {len(shots)} shots, {time.monotonic() - started:.1f} s)")
    return {**source, **clock, "cuts": cuts, "sheet": str(sheet)}


def renumber_shots(note: dict, before: list[list[int]], after: list[list[int]]) -> dict:
    """Shot-keyed notes moved onto the new shots covering the same frames: each new shot inherits the old shot it
    starts in, and only the first of them keeps a merge (it undoes the cut that started the old shot)."""
    parent = [next(old for old, (start, end) in enumerate(before, 1) if start <= first < end) for first, _ in after]
    result = dict(note)
    if "shots" in note:
        shots = {}
        for number, old in enumerate(parent, 1):
            row = dict(note["shots"].get(str(old), {}))
            if number > 1 and parent[number - 2] == old:
                row.pop("merge", None)
            if row:
                shots[str(number)] = row
        result["shots"] = shots
    if "cameras" in note:
        result["cameras"] = [[number for number, old in enumerate(parent, 1) if old in group] for group in note["cameras"]]
    return result


def keep_shot_notes(job: Path, before: list[dict], after: list[dict]) -> None:
    """A re-run that finds other camera cuts (a newer detector) renumbers shots; annotations keyed by shot number
    follow their frames so they stay valid, as unit IDs do."""
    path = job / "config/annotations.json"
    if not path.is_file():
        return
    annotations = read(path)
    previous = {row["id"]: row for row in before}
    moved = []
    for source in after:
        note = annotations.get("sources", {}).get(source["id"])
        old = previous.get(source["id"])
        if (not note or not {"shots", "cameras"} & set(note) or not old or old["sha256"] != source["sha256"]
                or old["frames"] != source["frames"] or old["cuts"] == source["cuts"]):
            continue
        annotations["sources"][source["id"]] = renumber_shots(note, shots_of(old["cuts"], old["frames"]),
                                                              shots_of(source["cuts"], source["frames"]))
        moved.append(source["id"])
    if moved:
        write(path, annotations)
        log(f"prepare: camera cuts changed in {', '.join(moved)}; shot notes in config/annotations.json were renumbered "
            "to the new shots (re-read catalog.md before editing shot notes again)")


def recognition_context(order: dict, library: dict) -> str:
    names = [entry["text"] for entry in library["entries"]] + [row["name"] for row in order["celebrities"]]
    return " ".join(dict.fromkeys(names))


def prepare(job: Path, state: dict, *, fresh: bool = False) -> dict:
    """Pictures are analysed on the CPU workers while speech is recognized on the GPU.

    Speech results are reused on a re-run (unit IDs, and the annotations keyed by them, stay valid) unless `fresh`.
    """
    directory = job / "catalog"
    directory.mkdir(parents=True, exist_ok=True)
    sources = state["sources"]
    previous = read(directory / "asr.json") if (directory / "asr.json").is_file() and not fresh else {}
    known = previous.get("_sources", {})
    kept = [source["id"] in previous and known.get(source["id"]) == source["sha256"] for source in sources]
    with pool(len(sources)) as executor:
        clocks = list(executor.map(lambda source: video_clock(Path(source["path"])), sources))
        futures = [executor.submit(analyse, source, clock, directory) for source, clock in zip(sources, clocks)]
        with ThreadPoolExecutor(4) as decoder:
            samples = list(decoder.map(lambda pair: audio_samples(Path(pair[0]["path"])) if pair[1]["audio"]
                                       else np.zeros(0, np.float32), zip(sources, clocks)))
        envelopes = [energy(audio) for audio in samples]
        for source, env in zip(sources, envelopes):
            np.save(directory / f"{source['id']}-energy.npy", env)
        context = recognition_context(state["order"], text_library.load(job))
        rows = [dict(previous[source["id"]]) if keep else None for source, keep in zip(sources, kept)]
        fresh_ids = [index for index, keep in enumerate(kept) if not keep]
        if len(fresh_ids) < len(sources):
            log(f"prepare: reusing the recognized speech of {len(sources) - len(fresh_ids)} sources")
        if fresh_ids:
            log(f"prepare: recognizing speech of {len(fresh_ids)} sources")
            started = time.monotonic()
            for index, words in zip(fresh_ids, ASR.recognize([samples[i] for i in fresh_ids], context)):
                rows[index] = {"words": words}
            log(f"prepare: speech recognized for {len(fresh_ids)} sources ({time.monotonic() - started:.1f} s)")
        # Whole-source times drift by up to a clause: re-time the words by the stretches each is heard in.
        # Speech kept from an earlier run keeps its units (annotations refer to their IDs).
        todo = [index for index, row in enumerate(rows) if "stretches" not in row]
        if todo:
            started = time.monotonic()
            heard = ASR.hear_stretches([samples[i] for i in todo],
                                       [ASR.stretches(envelopes[i], threshold(envelopes[i]), HOP) for i in todo], context)
            for index, pieces in zip(todo, heard):
                row, env = rows[index], envelopes[index]
                if kept[index] and "split" not in row:
                    row["split"] = [len(unit["words"]) for unit in split_units(row["words"])]
                duration = len(samples[index]) / ASR.SAMPLE_RATE
                row["stretches"] = pieces
                row["words"] = ASR.snap(ASR.anchor(row["words"], pieces, duration), env, threshold(env), duration, HOP)
            log(f"prepare: speech of {len(todo)} sources anchored to {sum(map(len, heard))} stretches "
                f"({time.monotonic() - started:.1f} s)")
        analysed = [future.result() for future in futures]
    raw = {row["id"]: speech for row, speech in zip(analysed, rows)}
    write(directory / "asr.json", {**raw, "_sources": {s["id"]: s["sha256"] for s in sources}})
    if (directory / "sources.json").is_file():
        keep_shot_notes(job, read(directory / "sources.json"), analysed)
    write(directory / "sources.json", analysed)
    asset_sheet(Path(state["order"]["asset_root"]), directory / "assets.jpg")
    return build(job, state)


# ----------------------------------------------------------------------------------- annotations

def load_annotations(job: Path) -> dict:
    path = job / "config/annotations.json"
    return read(path) if path.is_file() else {"sources": {}}


def check_annotations(value: dict, state: dict) -> dict:
    if not isinstance(value, dict) or not isinstance(value.get("sources", {}), dict):
        raise ValueError("annotations need {\"sources\": {\"S01\": {...}}}")
    known = {row["id"] for row in state["sources"]}
    allowed = {"people", "speaker", "shots", "cameras", "text", "times", "mute", "speakers", "exclude", "notes", "beats"}
    for sid, row in value["sources"].items():
        if sid not in known:
            raise ValueError(f"unknown source {sid}")
        if not isinstance(row, dict) or set(row) - allowed:
            raise ValueError(f"{sid}: allowed fields are {sorted(allowed)}")
        shapes = {"people": list, "shots": dict, "cameras": list, "speakers": dict, "text": dict, "times": dict, "exclude": list}
        for field, kind in shapes.items():
            if not isinstance(row.get(field, kind()), kind):
                raise ValueError(f"{sid} {field}: expected a {'list' if kind is list else 'mapping'} (see the annotation format)")
        for number, shot in row.get("shots", {}).items():
            if not str(number).isdigit() or not isinstance(shot, dict) or set(shot) - {"people", "merge"} \
                    or not isinstance(shot.get("people", []), list):
                raise ValueError(f"{sid} shot {number!r}: a shot note is {{\"people\": [...]}} and/or {{\"merge\": true}}, keyed by shot number")
        if any(not isinstance(group, list) or not all(type(n) is int for n in group) for group in row.get("cameras", [])):
            raise ValueError(f"{sid} cameras: a list of shot-number lists, e.g. [[1, 3, 5], [2, 4]]")
        if any(not isinstance(unit, str) for unit in row.get("exclude", [])):
            raise ValueError(f"{sid} exclude: a list of unit IDs")
        beats = row.get("beats", [])
        if not isinstance(beats, list):
            raise ValueError(f"{sid}: beats is a list of {{units, kind, role, gist[, topic]}}")
        for number, beat in enumerate(beats, 1):
            where = f"{sid} beat {number}"
            if not isinstance(beat, dict) or not {"units", "kind", "role", "gist"} <= set(beat) <= set(BEAT_FIELDS):
                raise ValueError(f"{where}: a beat has units, kind, role and gist, and optionally {', '.join(BEAT_FIELDS[4:])}")
            for flag, verb in (("opening", "open"), ("closing", "end")):
                if flag in beat and beat[flag] is not False:
                    raise ValueError(f"{where}: {flag} is only ever false (a beat no video may {verb} on); leave it out otherwise")
            if "also" in beat and (not isinstance(beat["also"], list) or not all(isinstance(t, str) and TOPIC.fullmatch(t)
                                                                                 for t in beat["also"])):
                raise ValueError(f"{where}: also is a list of topic slugs (other points the beat makes)")
            if "topic" in beat and (not isinstance(beat["topic"], str) or not TOPIC.fullmatch(beat["topic"])):
                raise ValueError(f"{where}: topic is a short English slug such as \"chop-trees-first\" (lowercase letters, "
                                 f"digits, -), got {beat['topic']!r}")
            if not isinstance(beat["units"], str) or not UNIT_RANGE.fullmatch(beat["units"]):
                raise ValueError(f"{where}: units look like \"U06-U10\" or \"U06\", got {beat['units']!r}")
            if beat["kind"] not in BEAT_KINDS or beat["role"] not in BEAT_ROLES:
                raise ValueError(f"{where}: kind is one of {list(BEAT_KINDS)}, role one of {list(BEAT_ROLES)}")
            if not isinstance(beat["gist"], str) or len(rules.normalize(beat["gist"])) < 12:
                raise ValueError(f"{where}: gist must say in a sentence what the beat says and does for the video")
        for person in [*row.get("people", []), *[p for shot in row.get("shots", {}).values() for p in shot.get("people", [])],
                       *([row["speaker"]] if row.get("speaker") else []), *row.get("speakers", {}).values()]:
            if not rules.person_id(person):
                raise ValueError(f"{sid}: person IDs look like person:wu-yue, got {person!r}")
        for key, span in row.get("times", {}).items():
            if not (isinstance(span, list) and len(span) == 2 and all(type(t) in (int, float) for t in span)
                    and 0 <= span[0] < span[1]):
                raise ValueError(f"{sid} times {key}: the spoken span measured on the audio, [start, end] in source seconds")
        if not isinstance(row.get("mute", []), list) or not all(
                isinstance(span, list) and len(span) == 2 and all(type(t) in (int, float) for t in span) and 0 <= span[0] < span[1]
                for span in row.get("mute", [])):
            raise ValueError(f"{sid} mute: a list of [start, end] in source seconds (a stray sound between words to silence)")
        for key, text in row.get("text", {}).items():
            if not (isinstance(text, str) or (isinstance(text, list) and text and all(isinstance(t, str) and t.strip() for t in text))):
                raise ValueError(f"{sid} {key}: corrected text is a string ('' deletes the unit) or a list of strings (splits it)")
    return value


def raw_units(words: list[dict], split: list[int] | None = None) -> list[dict]:
    """Units of the recognized words: clauses, or the word counts `split` keeps from an earlier run."""
    if split and sum(split) == len(words):
        units, cursor = [], 0
        for count in split:
            taken, cursor = words[cursor:cursor + count], cursor + count
            following = words[cursor] if cursor < len(words) else None
            gap = following["start"] - taken[-1]["end"] if following else math.inf
            units.append({"words": taken, "sentence_end": taken[-1]["word"].rstrip().endswith(tuple(STRONG)) or gap >= SENTENCE_PAUSE})
    else:
        units = split_units(words)
    for number, unit in enumerate(units, 1):
        unit["id"] = f"U{number:02d}"
    return units


def apply_text(sid: str, units: list[dict], edits: dict) -> list[dict]:
    """Corrected text replaces a unit's words, re-timed over the unit's recognized words."""
    unknown = set(edits) - {unit["id"] for unit in units}
    if unknown:
        raise ValueError(f"{sid}: unknown units {sorted(unknown)}")
    result = []
    for unit in units:
        edit = edits.get(unit["id"])
        if edit is None:
            result.append(unit)
            continue
        pieces = edit if isinstance(edit, list) else [edit]
        if not "".join(pieces).strip():
            continue
        words = ASR.retime(unit["words"], "".join(pieces))
        if not words:
            raise ValueError(f"{sid} {unit['id']}: corrected text has no letters to time")
        if len(pieces) == 1:
            result.append({"id": unit["id"], "words": words, "sentence_end": unit["sentence_end"], "edited": True})
            continue
        cursor = 0
        for number, piece in enumerate(pieces, 1):
            length = len(rules.normalize(piece))
            taken, count = [], 0
            while cursor < len(words) and count < length:
                taken.append(words[cursor])
                count += len(rules.normalize(words[cursor]["word"]))
                cursor += 1
            if not taken:
                raise ValueError(f"{sid} {unit['id']}: split piece {number} has no words")
            result.append({"id": f"{unit['id']}.{number}", "words": taken, "edited": True,
                           "sentence_end": unit["sentence_end"] if number == len(pieces) else piece.rstrip()[-1:] in STRONG})
    return result


def resolve_beats(sid: str, units: list[dict], specs: list[dict]) -> list[dict]:
    """The agent's beats as ordered, non-overlapping runs of unit IDs (IDs B01... follow the order in the source)."""
    ids = [unit["id"] for unit in units]
    found = []
    for number, spec in enumerate(specs, 1):
        first, _, last = spec["units"].partition("-")
        last = last or first
        missing = [value for value in (first, last) if value not in ids]
        if missing:
            raise ValueError(f"{sid} beat {number} ({spec['units']}): no unit {', '.join(missing)} (a corrected or split unit "
                             "has its own ID; check the catalog)")
        a, b = ids.index(first), ids.index(last)
        if b < a:
            raise ValueError(f"{sid} beat {number} ({spec['units']}): units out of order")
        found.append((a, b, spec))
    found.sort(key=lambda row: row[0])
    for (a, b, spec), (c, _, other) in zip(found, found[1:]):
        if c <= b:
            raise ValueError(f"{sid}: beats {spec['units']} and {other['units']} overlap")
    return [{"id": f"B{number:02d}", "units": ids[a:b + 1], "kind": spec["kind"], "role": spec["role"], "gist": spec["gist"].strip(),
             "topic": spec.get("topic"), "also": list(spec.get("also", [])), "opening": spec.get("opening", True),
             "closing": spec.get("closing", True)} for number, (a, b, spec) in enumerate(found, 1)]


def build(job: Path, state: dict) -> dict:
    """Recompute units from the recognized words plus annotations and write catalog.json / catalog.md."""
    directory = job / "catalog"
    sources = read(directory / "sources.json")
    raw = read(directory / "asr.json")
    annotations = check_annotations(load_annotations(job), state)
    registered = {row["person_id"] for row in state["celebrities"]}
    spellings = text_library.spellings(text_library.load(job))
    catalog = []
    for source in sources:
        sid = source["id"]
        note = annotations["sources"].get(sid, {})
        env = np.load(directory / f"{sid}-energy.npy")
        series = np.load(directory / f"{sid}.npz")
        merged = {int(number) for number, row in note.get("shots", {}).items() if row.get("merge")}
        cuts = [cut for number, cut in enumerate(source["cuts"], 2) if number not in merged]
        units = apply_text(sid, raw_units(raw[sid]["words"], raw[sid].get("split")), note.get("text", {}))
        units = [{**unit, "words": text_library.respell(unit["words"], spellings)} for unit in units]
        units = apply_times(sid, units, note.get("times", {}), source["duration"])
        # A merged detection (flash, fast motion) is no camera change: it stays an unstable edge, not a masked cut.
        units = finish_units(units, env, {**source, "cuts": cuts},
                             (series["adjacent"], series["endpoint"], series["zoom"] if "zoom" in series.files else None))
        mute = sorted([float(a), float(b)] for a, b in note.get("mute", []))
        for a, b in mute:
            spoken = [w["word"] for unit in units for w in unit["words"] if w["start"] < b and w["end"] > a]
            if spoken:
                raise ValueError(f"{sid} mute [{a}, {b}] overlaps spoken words {''.join(spoken)}; set `times` of that unit first")
        deleted = {uid for uid, text in note.get("text", {}).items() if not "".join(text if isinstance(text, list) else [text]).strip()}
        known = {unit["id"] for unit in units} | deleted
        for field in ("exclude", "speakers"):
            unknown = sorted(set(note.get(field, [])) - known)
            if unknown:
                raise ValueError(f"{sid} {field}: no unit {', '.join(unknown)} (a corrected or split unit has its own ID; "
                                 "check the catalog)")
        cameras = {shot: f"{sid}:cam{index}" for index, group in enumerate(note.get("cameras", []), 1) for shot in group}
        people_default = note.get("people", [])
        shots = []
        for number, (start, end) in enumerate(shots_of(source["cuts"], source["frames"]), 1):
            override = note.get("shots", {}).get(str(number), {})
            if number in merged and shots:
                shots[-1]["end"] = end
                shots[-1]["numbers"].append(number)
                continue
            shots.append({"number": number, "numbers": [number], "start": start, "end": end,
                          "people": override.get("people", people_default),
                          "family": cameras.get(number, f"{sid}:shot{number}")})
        speaker_default = note.get("speaker") or (people_default[0] if len([p for p in people_default if p in registered]) == 1 else None)
        excluded = set(note.get("exclude", []))
        beats = resolve_beats(sid, units, note.get("beats", []))
        beat_of = {unit_id: beat["id"] for beat in beats for unit_id in beat["units"]}
        for unit in units:
            unit["speaker"] = note.get("speakers", {}).get(unit["id"], speaker_default)
            unit["excluded"] = unit["id"] in excluded
            unit["beat"] = beat_of.get(unit["id"])
            fps = source["fps_num"] / source["fps_den"]
            unit["rejected"] = rejected_hits(source, math.floor(unit["protect"][0] * fps), math.ceil(unit["protect"][1] * fps))
        catalog.append({key: source[key] for key in ("id", "path", "name", "sha256", "fps_num", "fps_den", "frames",
                                                      "duration", "width", "height", "sheet")}
                       | {"cuts": cuts, "shots": shots, "units": units, "beats": beats, "mute": mute,
                          "annotated": sid in annotations["sources"]})
    hear(job, state, catalog)
    value = {"sources": catalog, "annotations_digest": digest(annotations)}
    write(directory / "catalog.json", value)
    (directory / "catalog.md").write_text(markdown(value, registered), encoding="utf-8")
    return value


DIGITS = "零一二三四五六七八九"


def spoken_number(match: re.Match) -> str:
    """An Arabic number as it is said (32 -> 三十二, 4 -> 四), so 32个 and 三十二个 compare equal."""
    value = int(match[0])
    if value >= 10000:
        return "".join(DIGITS[int(d)] for d in match[0])
    parts, zero = [], False
    for unit, size in (("千", 1000), ("百", 100), ("十", 10), ("", 1)):
        digit, value = divmod(value, size)
        if digit:
            parts.append(("零" if zero and parts else "") + ("" if unit == "十" and digit == 1 and not parts else DIGITS[digit]) + unit)
            zero = False
        elif parts:
            zero = True
    return "".join(parts) or "零"


def heard_match(text: str, heard: str) -> tuple[float, float]:
    """(share of `text` found in `heard`, share of `heard` that is `text`), letters only, in order."""
    want, got = (ASR._folded(re.sub(r"\d+", spoken_number, value)) for value in (text, heard))
    if not want:
        return 1.0, 1.0
    same = sum(block.size for block in SequenceMatcher(None, want, got, autojunk=False).get_matching_blocks())
    return same / len(want), same / len(got) if got else 0.0


def hear(job: Path, state: dict, catalog: list[dict]) -> None:
    """Transcribe the protected span of every unit in a beat on its own (what a clip lets the viewer hear) and block
    cuts at a unit whose span holds other words: the recognized times are off, often by a whole clause. Spans the
    agent timed are not checked. Results are cached per source hash and span."""
    path = job / "catalog/heard.json"
    cache = read(path) if path.is_file() else {}
    wanted = []
    for source in catalog:
        planned = {uid for beat in source["beats"] for uid in beat["units"]}
        for unit in source["units"]:
            if unit["id"] in planned and not unit.get("timed") and not unit["excluded"]:
                wanted.append((source, unit, f"{source['sha256'][:16]}:{unit['protect'][0]:.2f}-{unit['protect'][1]:.2f}"))
    missing = {key: (source, unit) for source, unit, key in wanted if key not in cache}
    if missing:
        log(f"catalog: hearing {len(missing)} unit spans on their own")
        context = recognition_context(state["order"], text_library.load(job))
        paths = {source["id"]: source["path"] for source, _ in missing.values()}
        with ThreadPoolExecutor(4) as decoder:
            audio = dict(zip(paths, decoder.map(lambda sid: audio_samples(Path(paths[sid])), paths)))
        items = list(missing.values())
        heard = ASR.hear_stretches([audio[source["id"]] for source, _ in items],
                                   [[tuple(unit["protect"])] for _, unit in items], context)
        cache.update(zip(missing, (rows[0][2] for rows in heard)))
        write(path, cache)
    for source, unit, key in wanted:
        recall, precision = heard_match(unit["text"], cache[key])
        if recall < HEARD_RECALL or precision < HEARD_PRECISION:
            unit["heard"] = cache[key]
            unit["in_frames"], unit["out_frames"] = [], []


def markdown(catalog: dict, registered: set[str]) -> str:
    lines = ["# Source catalog", "",
             "Units are clauses; `|` marks a sentence end. `in`/`out`: the clip may start before / end after this unit",
             "(clean silence and a stable picture). `x` excluded, `R` user-rejected interval, `*` corrected text,",
             "`t` times measured by the agent. `! sound` lines: audio no word covers beside the unit (its recognized times",
             "are off); no clip is cut there until `times` gives the spoken span measured on the audio. `! heard` lines: the",
             "unit's span played alone holds other words (times off by a clause); it cannot start or end a clip until timed.",
             "`>> Bnn` opens a beat the agent defined (kind/role #topic: gist); units outside every beat cannot be planned.", ""]
    for source in catalog["sources"]:
        fps = source["fps_num"] / source["fps_den"]
        lines.append(f"## {source['id']} {source['name']}")
        lines.append(f"{source['duration']:.1f} s, {source['frames']} frames @ {fps:.3f} fps, "
                     f"{source['width']}x{source['height']}. Sheet: {source['sheet']}")
        shots = " · ".join(f"{shot['number']} f{shot['start']}-{shot['end'] - 1} ({(shot['end'] - shot['start']) / fps:.1f}s"
                           + (f" {','.join(p.split(':', 1)[1] for p in shot['people'])}" if shot["people"] else "") + ")"
                           for shot in source["shots"])
        lines.append(f"Shots: {shots}")
        if not source["annotated"]:
            lines.append("People: not annotated yet")
        if not source.get("beats"):
            lines.append("Beats: none yet (the source cannot be planned until its beats are annotated)")
        lines.append("")
        beats = {beat["units"][0]: beat for beat in source.get("beats", [])}
        by_id = {unit["id"]: unit for unit in source["units"]}
        for unit in source["units"]:
            if unit["id"] in beats:
                beat = beats[unit["id"]]
                limits = [text for text, ok in (("cannot start a clip", by_id[beat["units"][0]]["in_frames"]),
                                                ("cannot end a clip", by_id[beat["units"][-1]]["out_frames"])) if not ok]
                lines.append(f">> {beat['id']} {beat['units'][0]}-{beat['units'][-1]} {beat['kind']}/{beat['role']}"
                             + (f" #{beat['topic']}" if beat.get("topic") else "") + "".join(f" +{t}" for t in beat.get("also", []))
                             + ("" if beat.get("opening", True) else " (never first)") + ("" if beat.get("closing", True) else " (never last)")
                             + (f" ({', '.join(limits)}; join a neighbour)" if limits else "") + f": {beat['gist']}")
            first = math.floor(unit["start"] * fps)
            last = math.ceil(unit["end"] * fps)
            shot_numbers = [shot["number"] for shot in source["shots"] if shot["start"] < last and shot["end"] > first]
            flags = ("in " if unit["in_frames"] else "-- ") + ("out" if unit["out_frames"] else "---")
            marks = ("x" if unit["excluded"] else "") + ("R" if unit["rejected"] else "") + ("*" if unit.get("edited") else "") \
                + ("t" if unit.get("timed") else "")
            speaker = f" [{unit['speaker'].split(':', 1)[1]}]" if unit.get("speaker") and unit["speaker"] not in registered else ""
            lines.append(f"{unit['id']:<6} {unit['start']:6.2f}-{unit['end']:6.2f}  {flags}  sh{','.join(map(str, shot_numbers)):<6}"
                         f"{marks:<3} {unit['text']}{' |' if unit['sentence_end'] else ''}{speaker}")
            if "heard" in unit:
                lines.append(f"       ! heard in {unit['protect'][0]:.2f}-{unit['protect'][1]:.2f}: {unit['heard'] or '(no speech)'}"
                             f" -- listen, then set times.{unit['id']}")
            for side, start, end in unit.get("untimed", []):
                lines.append(f"       ! sound {start:.2f}-{end:.2f} {side} the words that no word covers: listen, then set "
                             f"times.{unit['id']} (cannot {'end' if side == 'after' else 'start'} a clip here)")
        lines.append("")
    return "\n".join(lines)
