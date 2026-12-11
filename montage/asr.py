"""Speech recognition by the local Qwen3-ASR-1.7B with Qwen3-ForcedAligner-0.6B word times (GPU when CUDA works),
snapping and anchoring of the word times to the audio, and re-timing of corrected text.

The recognizer hears each whole source; its word boundaries are re-timed by the speech stretches each word is heard
in on its own and snapped onto the pauses in the audio. Corrected text needs no model: it inherits the times of the
recognized words it matches.
"""
from __future__ import annotations

import os
import re
import threading
import unicodedata
from difflib import SequenceMatcher

import numpy as np

from montage import runtime

SAMPLE_RATE = 16000
MIN_WORD_SECONDS = 0.04
MIN_HEARD_SECONDS = 0.5              # shorter spans are padded with silence before they are heard
HEAR_BATCH = 16                      # short spans heard per batch on the GPU (whole sources use batch_size())
LANGUAGE = "Chinese"


# ----------------------------------------------------------------------------------- recognizer

def quiet_ml() -> None:
    """Silence model-loading progress bars and generation warnings nobody reads."""
    os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("TQDM_DISABLE", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    import warnings
    warnings.filterwarnings("ignore")


def batch_size(target: str) -> int:
    """Largest batch that stays inside GPU memory (spilling into shared memory makes Windows GPUs crawl)."""
    if not target.startswith("cuda"):
        return 4
    import torch
    gigabytes = torch.cuda.get_device_properties(0).total_memory / 1024 ** 3
    return 8 if gigabytes >= 12 else 4 if gigabytes >= 7.5 else 2


def _dtype(torch, target: str):
    if not target.startswith("cuda"):
        return torch.float32
    return torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16


def _on_device(load):
    """Load on CUDA when it works, otherwise on the CPU."""
    import torch
    try:
        if torch.cuda.is_available():
            return load("cuda:0")
    except (RuntimeError, OSError) as exc:
        runtime.note(f"CUDA unavailable, falling back to CPU: {exc}")
        free_gpu()
    return load("cpu")


def free_gpu() -> None:
    try:
        import torch
        torch.cuda.empty_cache()
    except (ImportError, RuntimeError, OSError):
        pass


def out_of_memory(error: BaseException) -> bool:
    return "out of memory" in str(error).lower() or type(error).__name__ == "OutOfMemoryError"


def build(target: str | None = None):
    """Load the recognizer with its aligner; falls back to CPU when CUDA is unusable."""
    model_root = runtime.models()
    quiet_ml()
    import torch
    from transformers.utils import logging as hf_logging
    from qwen_asr import Qwen3ASRModel
    hf_logging.set_verbosity_error()

    def load(target: str):
        kwargs = {"dtype": _dtype(torch, target), "device_map": target}
        model = Qwen3ASRModel.from_pretrained(
            str(model_root / "Qwen3-ASR-1.7B"), forced_aligner=str(model_root / "Qwen3-ForcedAligner-0.6B"),
            forced_aligner_kwargs=dict(kwargs), max_inference_batch_size=batch_size(target), max_new_tokens=1024, **kwargs)
        generation = getattr(getattr(model, "model", None), "generation_config", None)
        if generation is not None and generation.pad_token_id is None:
            generation.pad_token_id = generation.eos_token_id
        return model
    return load(target) if target else _on_device(load)


_LOCK = threading.RLock()          # one model per process; one inference at a time
_MODEL = None


def model():
    """The recognizer, loaded once per process (prepare recognizes, then hears unit spans with the same model)."""
    global _MODEL
    with _LOCK:
        if _MODEL is None:
            runtime.note("loading the Qwen3 speech recognizer")
            _MODEL = build()
        return _MODEL


def _cpu_fallback(note: str):
    global _MODEL
    free_gpu()
    runtime.note(note)
    _MODEL = build("cpu")
    return _MODEL


# ----------------------------------------------------------------------------------- recognition

def _ascii_edge(text: str, last: bool) -> bool:
    letters = [ch for ch in text if ch.isalnum()]
    return bool(letters) and (letters[-1] if last else letters[0]).isascii()


def _locate(text: str, token: str, cursor: int) -> tuple[int, int] | None:
    """Span of `token` in `text` from `cursor`: exact, else the next characters that fold to it (全角 digits, case)."""
    found = text.find(token, cursor)
    if found >= 0:
        return found, found + len(token)
    wanted = _folded(token)
    start = cursor
    while start < len(text) and not _folded(text[start]):
        start += 1
    end, folded = start, ""
    while end < len(text) and len(folded) < len(wanted):
        folded += _folded(text[end])
        end += 1
    return (start, end) if folded and folded == wanted else None


def attach_punctuation(text: str, items) -> list[dict]:
    """Aligned tokens keep the punctuation that follows them (subtitles and sentence splits read it).

    Words carry the recognized text's own characters (a space before an English word stays in front of it); a token
    that cannot be found at all is skipped (its time goes to the neighbours) instead of failing the run.
    """
    words, cursor, lead = [], 0, ""
    for item in items:
        token = item.text
        span = _locate(text, token, cursor) if token else None
        if span is None:
            continue
        found, stop = span
        skipped = text[cursor:found]
        kept = skipped.rstrip()
        if words:
            words[-1]["word"] += kept
        else:
            lead = kept
        lead += skipped[len(kept):]
        start, end = float(item.start_time), float(item.end_time)
        words.append({"word": lead + text[found:stop], "start": start, "end": max(start, end)})
        lead, cursor = "", stop
    if words:
        words[-1]["word"] += text[cursor:]
    return words


def regularize(words: list[dict], duration: float, origin: float = 0.0) -> list[dict]:
    """Give every word a positive, ordered span; recognized times can be zero-length or overlap."""
    cursor = origin
    for word in words:
        start = min(max(word["start"], cursor), origin + duration - MIN_WORD_SECONDS)
        end = min(max(word["end"], start), origin + duration)
        if end - start < MIN_WORD_SECONDS:
            start -= min(MIN_WORD_SECONDS - (end - start), start - cursor)
            end = min(max(end, start + MIN_WORD_SECONDS), origin + duration)
        word["start"], word["end"] = round(start, 3), round(end, 3)
        cursor = end
    return words


def _transcribe(audios: list[np.ndarray], context: str, stamps: bool, batch: int | None = None) -> list:
    """One batched Qwen pass over `audios`. GPU memory exhaustion retries one at a time, then on the CPU."""
    with _LOCK:
        active = model()

        def run(chosen, indices, size):
            previous = chosen.max_inference_batch_size
            chosen.max_inference_batch_size = size or previous
            try:
                return chosen.transcribe([(audios[i], SAMPLE_RATE) for i in indices], context=context,
                                         language=LANGUAGE, return_time_stamps=stamps)
            finally:
                chosen.max_inference_batch_size = previous
        indices = list(range(len(audios)))
        try:
            return run(active, indices, batch)
        except RuntimeError as error:
            if not out_of_memory(error):
                raise
            free_gpu()
            runtime.note("GPU memory exhausted; recognizing one at a time")
        output = []
        try:
            for i in indices:
                output += run(active, [i], 1)
        except RuntimeError as again:
            if not out_of_memory(again):
                raise
            cpu = _cpu_fallback("GPU memory still exhausted; recognizing on the CPU")
            output += run(cpu, indices[len(output):], None)
        return output


def recognize(audios: list[np.ndarray], context: str = "") -> list[list[dict]]:
    """Batched recognition with forced-aligner word times: one word list (punctuation attached) in source seconds
    per source."""
    present = [i for i, audio in enumerate(audios) if len(audio)]
    results: list[list[dict]] = [[] for _ in audios]
    if not present:
        return results
    output = _transcribe([audios[i] for i in present], context, stamps=True)
    for i, row in zip(present, output):
        text = (row.text or "").strip()
        if text and row.time_stamps is not None:
            results[i] = regularize(attach_punctuation(text, row.time_stamps.items), len(audios[i]) / SAMPLE_RATE)
    return results


def _span(samples: np.ndarray, span: tuple[float, float]) -> np.ndarray:
    first, last = max(0, round(span[0] * SAMPLE_RATE)), min(len(samples), round(span[1] * SAMPLE_RATE))
    piece = np.asarray(samples[first:last], dtype=np.float32)
    short = round(MIN_HEARD_SECONDS * SAMPLE_RATE) - len(piece)
    return np.pad(piece, (0, short)) if len(piece) and short > 0 else piece


def hear_many(pieces: list[np.ndarray], context: str) -> list[str]:
    """Plain text of many short audio pieces, each heard on its own (no word times): batched, shortest first so a
    batch pads little."""
    texts = [""] * len(pieces)
    todo = sorted((i for i, piece in enumerate(pieces) if len(piece)), key=lambda i: len(pieces[i]))
    if not todo:
        return texts
    for i, row in zip(todo, _transcribe([pieces[i] for i in todo], context, stamps=False, batch=HEAR_BATCH)):
        texts[i] = re.sub(r"\s+", " ", row.text or "").strip()
    return texts


# ----------------------------------------------------------------------------------- snapping to the audio

PAUSE_MIN = 0.08          # a quiet run this long between words is a pause
SNAP_REACH = 1.5          # a word boundary moves at most this far to reach a pause
SKIP_CLAUSE, SKIP_WORD = 1.2, 0.12   # cost of leaving a clause / plain word boundary where recognition put it
WIDE_GAP = 0.6            # a gap recognition leaves this wide has its two edges snapped on their own
SQUEEZED = 0.08           # seconds per character below which a snapped word was squeezed (and shrank to < 60 %)


def quiet_runs(env: np.ndarray, limit: float, hop: float) -> list[tuple[float, float]]:
    """[start, end] seconds of every pause: below `limit` for PAUSE_MIN, or any quiet at the very start or end."""
    runs, index, count = [], 0, len(env)
    quiet = env < limit
    while index < count:
        if not quiet[index]:
            index += 1
            continue
        stop = index
        while stop < count and quiet[stop]:
            stop += 1
        if (stop - index) * hop >= PAUSE_MIN or index == 0 or stop == count:
            runs.append((index * hop, stop * hop))
        index = stop
    return runs


def _assign(targets: list[float], skips: list[float], runs: list[tuple[float, float]],
            shares: list[bool], blocked: set[int] = frozenset()) -> list[int | None]:
    """Each boundary to a pause, in order, or none: least total distance plus skip costs. A pause serves one
    boundary, except that a boundary flagged in `shares` may take the pause of the boundary before it. `blocked`
    boundaries stay unassigned."""
    count, total = len(targets), len(runs)
    free = np.full((count + 1, total + 1), np.inf)      # first i boundaries placed, pauses below k only
    last = np.full((count + 1, total + 1), np.inf)      # ... and boundary i-1 took pause k-1
    free_move = np.zeros((count + 1, total + 1), np.int8)   # 0 skip the boundary, 1 skip the pause, 2 take it
    last_move = np.zeros((count + 1, total + 1), np.int8)   # 0 a pause of its own, 1 shared with boundary i-2
    free[0] = 0.0
    for i in range(1, count + 1):
        t, skip = targets[i - 1], skips[i - 1]
        free[i, 0] = free[i - 1, 0] + skip
        for k in range(1, total + 1):
            a, b = runs[k - 1]
            distance = max(a - t, t - b, 0.0)
            if distance <= SNAP_REACH and i - 1 not in blocked:
                own, shared = free[i - 1, k - 1] + distance, last[i - 1, k] + distance if shares[i - 1] else np.inf
                last[i, k], last_move[i, k] = (own, 0) if own <= shared else (shared, 1)
            options = (free[i - 1, k] + skip, free[i, k - 1], last[i, k])
            free_move[i, k] = int(np.argmin(options))
            free[i, k] = options[free_move[i, k]]
    chosen: list[int | None] = [None] * count
    table, i, k = "free", count, total
    while i > 0:
        if table == "last":
            chosen[i - 1] = k - 1
            table = "free" if last_move[i, k] == 0 else "last"
            i, k = (i - 1, k - 1) if table == "free" else (i - 1, k)
        elif k == 0 or free_move[i, k] == 0:
            i -= 1
        elif free_move[i, k] == 1:
            k -= 1
        else:
            table = "last"
    return chosen


def snap(words: list[dict], env: np.ndarray, limit: float, duration: float, hop: float = 0.01) -> list[dict]:
    """Move the recognized word boundaries onto the pauses really in the audio (they can be a second off).

    Boundaries are matched to pauses in order. Where recognition leaves a wide gap (it may have skipped audio), the end of
    one word and the start of the next are matched on their own. Words between snapped edges are stretched to fit."""
    if not words:
        return words
    words = [dict(word) for word in words]
    runs = quiet_runs(env, limit, hop)
    edges = [("start", 0, words[0]["start"], SKIP_CLAUSE)]     # (kind, index of the word after the boundary, target, skip)
    for index, (a, b) in enumerate(zip(words, words[1:]), 1):
        clause = a["word"].rstrip()[-1:] in "。！？!?…，、；：,;:" or b["start"] - a["end"] >= 0.2
        if b["start"] - a["end"] >= WIDE_GAP:
            edges += [("end", index, a["end"], SKIP_CLAUSE), ("start", index, b["start"], SKIP_CLAUSE)]
        else:
            edges.append(("both", index, (a["end"] + b["start"]) / 2, SKIP_CLAUSE if clause else SKIP_WORD))
    edges.append(("end", len(words), words[-1]["end"], SKIP_CLAUSE))
    shares = [kind == "start" and before[0] == "end" for (kind, *_), before in zip(edges, [("",)] + edges)]
    blocked: set[int] = set()
    while True:
        chosen = _assign([edge[2] for edge in edges], [edge[3] for edge in edges], runs, shares, blocked)
        moved = _place(words, edges, chosen, runs, duration)
        culprit = _squeezed(words, moved, edges, chosen, runs)
        if culprit is None:
            return regularize(moved, duration)
        blocked.add(culprit)


def _place(words: list[dict], edges: list[tuple], chosen: list[int | None], runs: list[tuple[float, float]],
           duration: float) -> list[dict]:
    """Snapped edges on their pauses, every other time mapped piecewise-linearly between them."""
    words = [dict(word) for word in words]
    points, fixed = [(0.0, 0.0)], {}
    for (kind, index, target, _), run in zip(edges, chosen):
        if run is None:
            continue
        quiet_from, quiet_to = runs[run]
        if kind in ("end", "both"):
            fixed[(index - 1, "end")] = quiet_from
            points.append((min(words[index - 1]["end"], target), quiet_from))
        if kind in ("start", "both"):
            fixed[(index, "start")] = quiet_to
            points.append((max(words[index]["start"], target), quiet_to))
    points.append((max(duration, points[-1][0]), max(duration, points[-1][1])))
    old = np.maximum.accumulate(np.array([p[0] for p in points])) + np.arange(len(points)) * 1e-9
    new = np.maximum.accumulate(np.array([p[1] for p in points]))
    for index, word in enumerate(words):
        for edge in ("start", "end"):
            word[edge] = fixed.get((index, edge), float(np.interp(word[edge], old, new)))
    return words


def _squeezed(before: list[dict], after: list[dict], edges: list[tuple], chosen: list[int | None],
              runs: list[tuple[float, float]]) -> int | None:
    """The snapped boundary to let go of when snapping squeezed a word (two boundaries took pauses too close
    together): of the two around the worst such word, the one that moved farther."""
    worst, culprit = None, None
    for index, (old, new) in enumerate(zip(before, after)):
        letters = max(1, len(_folded(old["word"])))
        span, was = max(new["end"] - new["start"], 0.0), old["end"] - old["start"]
        if span / letters >= SQUEEZED or span >= 0.6 * was:
            continue
        snapped = [e for e, run in enumerate(chosen) if run is not None]     # edge e sits before word edges[e][1]
        left = [e for e in snapped if edges[e][1] <= index][-1:]
        right = [e for e in snapped if edges[e][1] > index][:1]
        candidates = left + right
        if candidates and (worst is None or span / letters < worst):
            distance = lambda e: max(runs[chosen[e]][0] - edges[e][2], edges[e][2] - runs[chosen[e]][1], 0.0)
            worst, culprit = span / letters, max(candidates, key=distance)
    return culprit




# ----------------------------------------------------------------------------------- anchoring to speech stretches

BRIDGE = 0.15             # quiet shorter than this inside speech does not end a stretch
MIN_STRETCH = 0.12        # shorter sound (a click, a breath) is no stretch
MAX_STRETCH = 4.0         # a longer stretch (speech over a bed) is split at its quietest moment


def stretches(env: np.ndarray, limit: float, hop: float = 0.01) -> list[tuple[float, float]]:
    """[start, end] seconds of the audible stretches: above `limit`, bridged over short quiet, long ones split."""
    loud, bridge, found, index = env > limit, round(BRIDGE / hop), [], 0
    while index < len(env):
        if not loud[index]:
            index += 1
            continue
        stop = index
        while stop < len(env) and loud[stop:stop + bridge].any():
            stop += 1
        if (stop - index) * hop >= MIN_STRETCH:
            found.append((index, stop))
        index = stop
    result, smooth = [], np.convolve(env, np.ones(10) / 10, mode="same") if len(env) else env
    while found:
        first, last = found.pop(0)
        if (last - first) * hop <= MAX_STRETCH:
            result.append((first * hop, last * hop))
            continue
        quarter = (last - first) // 4
        split = first + quarter + int(np.argmin(smooth[first + quarter:last - quarter]))
        found[:0] = [(first, split), (split, last)]
    return result


def anchor(words: list[dict], pieces_heard: list[tuple[float, float, str]], duration: float) -> list[dict]:
    """Re-time recognized words by the speech stretches each was heard in.

    Recognized times over a whole source drift (a clause early or late), but a stretch transcribed alone says which
    words it holds. Each word's letters are matched in order against the stretches' texts; a word takes the share of
    its stretch its letters take there, and a word nobody matched shares the time between its matched neighbours."""
    if not words or not pieces_heard:
        return words
    slots = []                                       # (start, end) of every letter heard, in order
    for start, end, text in pieces_heard:
        letters = _folded(text)
        step = (end - start) / max(1, len(letters))
        slots += [(start + step * i, start + step * (i + 1)) for i in range(len(letters))]
    heard = "".join(_folded(text) for *_, text in pieces_heard)
    said, owner = "", []
    for number, word in enumerate(words):
        letters = _folded(word["word"])
        said += letters
        owner += [number] * len(letters)
    spans: list[list[float] | None] = [None] * len(words)
    for block in SequenceMatcher(None, said, heard, autojunk=False).get_matching_blocks():
        for offset in range(block.size):
            number, (start, end) = owner[block.a + offset], slots[block.b + offset]
            span = spans[number]
            spans[number] = [start, end] if span is None else [min(span[0], start), max(span[1], end)]
    if not any(spans):
        return words
    result = [dict(word) for word in words]
    index = 0
    while index < len(result):
        if spans[index] is not None:
            result[index]["start"], result[index]["end"] = spans[index]
            index += 1
            continue
        stop = index
        while stop < len(result) and spans[stop] is None:
            stop += 1
        left = spans[index - 1][1] if index else (spans[stop][0] if stop < len(result) else 0.0)
        right = spans[stop][0] if stop < len(result) else min(duration, left + 0.25 * (stop - index))
        weights = [max(1, len(_folded(result[i]["word"]))) for i in range(index, stop)]
        cursor, total = left, sum(weights)
        for i, weight in zip(range(index, stop), weights):
            result[i]["start"], cursor = cursor, cursor + (max(right, left) - left) * weight / total
            result[i]["end"] = cursor
        index = stop
    return regularize(result, duration)


def hear_text(samples: np.ndarray, span: tuple[float, float], context: str) -> str:
    """The words in one short span of a source's audio, heard on their own (plain text, no times)."""
    return hear_many([_span(samples, span)], context)[0]


def hear_stretches(audios: list[np.ndarray], spans: list[list[tuple[float, float]]], context: str
                   ) -> list[list[tuple[float, float, str]]]:
    """Every stretch of every source heard on its own, all in batched passes: (start, end, text) per source."""
    jobs = [(index, span) for index, rows in enumerate(spans) for span in rows]
    if not jobs:
        return [[] for _ in audios]
    texts = hear_many([_span(audios[index], span) for index, span in jobs], context)
    result: list[list[tuple[float, float, str]]] = [[] for _ in audios]
    for (index, (start, end)), text in zip(jobs, texts):
        result[index].append((start, end, text))
    return result


# ----------------------------------------------------------------------------------- corrected text

def _folded(value: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", value).lower() if ch.isalnum())


def tokens(text: str) -> list[str]:
    """Words of a corrected text: one per CJK character, one per run of ASCII letters/digits (with the space before
    it), punctuation stuck to the token before it (leading punctuation to the first one)."""
    found, lead = [], ""
    for match in re.finditer(r"\s*[A-Za-z0-9０-９Ａ-Ｚａ-ｚ]+(?:['’][A-Za-z]+)*|\s*\w|[^\w]+", text):
        piece = match[0]
        if not _folded(piece):
            if found:
                found[-1] += piece.rstrip() if piece.strip() else ""
            else:
                lead += piece.strip()
            continue
        if not found or not _ascii_edge(found[-1], True) or not _ascii_edge(piece, False):
            piece = piece.lstrip()
        found.append(lead + piece)
        lead = ""
    return found


def retime(words: list[dict], text: str) -> list[dict]:
    """Corrected text over the time span of the recognized `words` it replaces: characters it shares with them keep
    their times, new characters share the time between their matched neighbours."""
    if not words or not _folded(text):
        return []
    old, times = [], []
    for word in words:
        letters = _folded(word["word"])
        span = word["end"] - word["start"]
        for index, letter in enumerate(letters):
            old.append(letter)
            times.append((word["start"] + span * index / len(letters), word["start"] + span * (index + 1) / len(letters)))
    pieces_, owner = tokens(text), []
    for number, piece in enumerate(pieces_):
        owner += [number] * len(_folded(piece))
    new = "".join(_folded(piece) for piece in pieces_)
    begin, finish = words[0]["start"], words[-1]["end"]
    slots: list[tuple[float, float] | None] = [None] * len(new)
    for block in SequenceMatcher(None, "".join(old), new, autojunk=False).get_matching_blocks():
        for offset in range(block.size):
            slots[block.b + offset] = times[block.a + offset]
    index = 0
    while index < len(new):
        if slots[index] is not None:
            index += 1
            continue
        stop = index
        while stop < len(new) and slots[stop] is None:
            stop += 1
        left = slots[index - 1][1] if index else begin
        right = slots[stop][0] if stop < len(new) else finish
        right = max(right, left)
        step = (right - left) / (stop - index)
        for position in range(index, stop):
            slots[position] = (left + step * (position - index), left + step * (position - index + 1))
        index = stop
    result = []
    for number, piece in enumerate(pieces_):
        spans = [slots[i] for i, o in enumerate(owner) if o == number]
        result.append({"word": piece, "start": spans[0][0], "end": max(spans[-1][1], spans[0][0])})
    return regularize(result, max(finish - begin, MIN_WORD_SECONDS * len(result)), begin)
