"""Speech recognition by Gemini (word texts with times) and re-timing of corrected text.

Each source's audio goes to Gemini in pieces of at most about a minute, split at the quietest moment; the word
boundaries it returns are then snapped onto the pauses in the audio. Corrected text needs no model: it inherits the
times of the recognized words it matches.
"""
from __future__ import annotations

import base64
import io
import re
import unicodedata
import wave
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

import numpy as np

from montage import gemini, runtime

SAMPLE_RATE = 16000
MIN_WORD_SECONDS = 0.04
PIECE_SECONDS = 75.0                 # a source longer than this is sent in pieces
SPLIT_WINDOW = (45.0, 60.0)          # each piece ends at the quietest moment this far into it
WORKERS = 16                         # Gemini requests in flight

PROMPT = """这是一段中文口播视频的音频（长 {duration:.2f} 秒）。逐词转写听到的话，并给出每个词在这段音频里的开始、结束秒数
（精确到 0.01 秒，从这段音频开头算起）。
要求：
- 只写真的说出来的话：不补字、不改写、不概括、不删口头禅；没有人说话就返回空列表。
- 一个词一项：中文按词切（一般 1-4 个字），英文一个单词一项。标点（，。？！、）按语气和停顿加在它前面那个词的末尾。
- 时间贴着声音：开始是这个词第一个音发出的时刻，结束是最后一个音结束的时刻；词与词之间的停顿不算进词里。
- 背景音乐里的歌词、旁人的笑声和欢呼不算。
- 可能出现的人名、游戏名和专有名词（听到时按这个写法写）：{context}
只输出 JSON：{{"words":[{{"w":"大家好，","s":0.12,"e":0.68}}]}}"""


# ----------------------------------------------------------------------------------- recognition

def _energy(samples: np.ndarray, hop: int = SAMPLE_RATE // 100) -> np.ndarray:
    count = len(samples) // hop
    power = (samples[:count * hop].reshape(count, hop) ** 2).mean(axis=1) if count else np.zeros(0)
    return 10 * np.log10(np.maximum(power, 1e-12))


def pieces(samples: np.ndarray) -> list[tuple[int, int]]:
    """Sample ranges sent one request each; long audio is split in its quietest 0.3 s inside SPLIT_WINDOW."""
    total = len(samples)
    if total <= PIECE_SECONDS * SAMPLE_RATE:
        return [(0, total)] if total else []
    env = np.convolve(_energy(samples), np.ones(30) / 30, mode="same")
    result, start = [], 0
    while total - start > PIECE_SECONDS * SAMPLE_RATE:
        lo, hi = (start // 160 + round(edge * 100) for edge in SPLIT_WINDOW)
        split = (lo + int(np.argmin(env[lo:hi]))) * 160
        result.append((start, split))
        start = split
    result.append((start, total))
    return result


def wav_part(samples: np.ndarray) -> dict:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(SAMPLE_RATE)
        output.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(buffer.getvalue()).decode()}}


def seconds(value) -> float:
    """A time from the reply: seconds, or "m:ss.xx" / "h:mm:ss.xx"."""
    if isinstance(value, str) and ":" in value:
        total = 0.0
        for part in value.strip().split(":"):
            total = total * 60 + float(part)
        return total
    return float(value)


def _ascii_edge(text: str, last: bool) -> bool:
    letters = [ch for ch in text if ch.isalnum()]
    return bool(letters) and (letters[-1] if last else letters[0]).isascii()


def parse_words(reply, duration: float, origin: float = 0.0) -> list[dict]:
    """Gemini's word list in source seconds: ordered, inside the piece, an English word after another one keeps the
    space before it (subtitles read it)."""
    rows = reply.get("words", []) if isinstance(reply, dict) else reply if isinstance(reply, list) else []
    words = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = re.sub(r"\s+", " ", str(row.get("w") or row.get("word") or row.get("text") or "")).strip()
        try:
            start, end = seconds(row.get("s", row.get("start"))), seconds(row.get("e", row.get("end")))
        except (TypeError, ValueError):
            continue
        if not text or not np.isfinite(start) or not np.isfinite(end):
            continue
        start = min(max(start, 0.0), duration)
        words.append({"word": text, "start": origin + start, "end": origin + min(max(end, start), duration)})
    words.sort(key=lambda word: word["start"])
    for previous, word in zip(words, words[1:]):
        if _ascii_edge(previous["word"], True) and _ascii_edge(word["word"], False):
            word["word"] = " " + word["word"]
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


def transcribe_piece(samples: np.ndarray, context: str) -> dict:
    duration = len(samples) / SAMPLE_RATE
    prompt = PROMPT.format(duration=duration, context=context or "（无）")
    return gemini.generate([prompt, wav_part(samples)], json_out=True, thinking="high", temperature=0)


def recognize(audios: list[np.ndarray], context: str = "", workers: int = WORKERS) -> list[list[dict]]:
    """Word lists (punctuation attached) in source seconds, one per source; every piece is its own request."""
    jobs = [(index, start, stop) for index, audio in enumerate(audios) for start, stop in pieces(audio)]
    if not jobs:
        return [[] for _ in audios]
    runtime.ensure("asr")
    gemini.key()
    with ThreadPoolExecutor(min(workers, len(jobs))) as executor:
        replies = list(executor.map(lambda job: transcribe_piece(audios[job[0]][job[1]:job[2]], context), jobs))
    results: list[list[dict]] = [[] for _ in audios]
    for (index, start, stop), reply in zip(jobs, replies):
        results[index] += parse_words(reply, (stop - start) / SAMPLE_RATE, start / SAMPLE_RATE)
    return [regularize(words, len(audio) / SAMPLE_RATE) if words else [] for words, audio in zip(results, audios)]


# ----------------------------------------------------------------------------------- snapping to the audio

PAUSE_MIN = 0.08          # a quiet run this long between words is a pause
SNAP_REACH = 1.5          # a word boundary moves at most this far to reach a pause
SKIP_CLAUSE, SKIP_WORD = 1.2, 0.12   # cost of leaving a clause / plain word boundary where Gemini put it
WIDE_GAP = 0.6            # a gap Gemini leaves this wide has its two edges snapped on their own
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
    """Move Gemini's word boundaries onto the pauses really in the audio (its times can be a second off).

    Boundaries are matched to pauses in order. Where Gemini leaves a wide gap (it may have skipped audio), the end of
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
