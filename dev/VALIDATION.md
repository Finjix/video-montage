# Verification log

Newest entries last. Entries before 2026-11 describe the tool when it shipped as a Codex plugin (`plugin/`,
`dev/build_plugin.py`, -23 LUFS); entries from 2026-11 to 2026-12 describe it as a distributable Agent Skill
(`skill/video-montage/`, private Python launcher, `dev/check_skill.py`, `dev/test_bootstrap.py`). It is now a
repo-local workflow: the `montage` package at the repo root, run with the system Python as `python -m montage` (FFmpeg from PATH), and the
project skill `.claude/skills/video-montage/SKILL.md`. Reproduce from the repo root:

```powershell
python -m pip install -r requirements.txt
python -m montage runtime --feature packaging --install
python -B dev/run_tests.py
# Requires the repository's local .素材 folder and the asr feature; creates outputs outside the repository.
python -B dev/smoke/e2e.py
```

## 2026-10-21 plugin 0.2.0

Verified on Windows x64.

- 28 regression tests cover downloads, SHA-256 validation, source fallback, interrupted-file recovery, concurrent callers, offline reuse, immutable package boundaries, Unicode cache receipts, optional imports, GPU detection and inference fallback.
- Cold bootstrap passed with Python removed from PATH, Windows PowerShell 5.1, a plugin directory containing spaces and Chinese characters, and a separate empty cache. Chinese JSON on stdin, exit codes, subsequent offline runs and an unchanged plugin tree passed.
- CPU PyTorch 2.11.0 executed a matrix multiplication successfully. CUDA PyTorch 2.11.0+cu128 executed the same operation on the NVIDIA RTX 5060. CUDA libraries were reused from the migrated environment after RECORD hash verification; the cold CPU installation used the pinned upstream wheel.
- FFmpeg archive checksum and extracted executable checksums were verified. Pinned Hugging Face configuration/tokenizer files and model sizes matched. A real ModelScope fallback configuration matched its pinned hash. A real GitHub animation-table download and offline reuse passed.
- Ten existing local source videos produced three integration outputs: 21.4 s, 21.15 s and 19.05 s. Planning checks, clean-render QC, packaging and publication passed. Packaging a second time preserved the output hashes. The original packager reported several subtitle cues shorter than 800 ms; these are its existing non-blocking warnings. Generated annotations are test fixtures, not editorial approval of the content.
- Warm `prepare`, unchanged `annotate` and `check` passed with both networking and ASR model preparation explicitly blocked.
- The upload ZIP contains 63 files, approximately 2.72 MiB compressed / 6.76 MiB extracted, with one plugin root and no runtime binaries, model weights, animation tables or bytecode. Manifest fields, icon dimensions, resource references, archive limits and ZIP integrity passed.

## 2026-10-26 review pass

- 40 regression tests pass under the system Python 3.13 and the plugin's private Python, including the new `test_plan_routes.py` (plan robustness, `routes` clips/joins/draft on a synthetic catalog, incremental batch limits against `batch.audit`, PNG header check, aligner OOM fallback, tolerant token attachment).
- On the existing 10-source smoke catalog: `routes` found 90 cuttable clips and 2967 verified single-celebrity routes in about 6 s; `routes --joins` built a 3-output draft (and a 40-output draft in 1.8 s) that `check` accepted with no batch problems. `render` of the 3-output draft passed QC (-23.18 / -22.96 / -22.66 LUFS); `package` published all three (-23.1 / -22.86 / -22.88 LUFS) in 32 s, and an unchanged re-run took 0.8 s with identical output hashes.
- `init` through the `.cmd` launcher with Chinese JSON on stdin reported the asset pack (15 text pins, 1 disclaimer, 0 audio) and refused a two-source order for the default three-source rule.
- Not exercised here: `prepare` and `annotate` with text corrections (the ASR runtime and models are not cached on this machine), so the aligner-only load and batched alignment are covered by unit tests only.

## 2026-10-27 review pass

- Input: the two Codex runs of 2026-10-26 (batches 142413 and 195854). Both hit `routes` writing `reports/routes.md` before `reports/` existed; parallel `fetch-bgm` calls collided on one temporary file after waiting ~17 min on the dependency lock; every failure showed as exit 1 under `pwsh -Command`; both agents generated joins as a cross product of openings and endings with shared reasons; openings such as 再去砍树 / 为什么呢 passed `check`; a joins change renumbered the plan and re-rendered 36 of 40 videos; 29 animation tables downloaded one at a time inside `package`.
- 67 regression tests pass under the system Python 3.13 and the private Python of the Codex-installed plugin (new: merged detections stay unstable edges, annotation shape errors, CPU aligner OOM raises, subtitle fallback and number/idiom cases, quoted per-join reasons, leaning openings, restated joins, stable plan IDs and the cast line). `dev/test_bootstrap.py` passes again after its fixtures were updated to the current `init` checks (three sources, a PNG header).
- Real footage, `dev/smoke/e2e.py` with the installed runtime cache (ASR on the RTX 5060): init → prepare (10 sources, 238 units, 99 shots) → annotate → check → render (-23.15 / -22.75 / -22.65 LUFS) → package published all three; an unchanged second `package` kept identical hashes.
- `routes` on that catalog, 40 s limit: 39 344 verified routes, 1 563 joins, 73 openings (HEAD before this pass: 48 021 / 1 622 / 76; the difference is the new opening and restatement checks). `routes --joins` with 356 quoted joins built the 3-output draft and printed `cast: 吴樾 2, 林子聪 1, 许君聪 1`.
- `python dev/build_plugin.py` passes (67 files, 3.08 MB ZIP).

## 2026-10-29 nameplate placement

- Input: the 55-video batch in `D:\四明星50条`, where the fixed upper-left plate covered faces. On its 220 nameplate windows (YuNet faces on frames every 12 frames), the old spot touched a face in 51 windows (11 over 10% of the face). The new default picks 174 upper-left, 30 upper-right, 14 lower-left and 2 lower-right; 12 windows touch a face at every spot (at most 6.6%) and get a note: one opener whose speaker leans across the frame and extreme close-ups.
- 91 regression tests pass under the private Python (new `test_nameplates.py`: trimming at frame scale for 1440 and 1080 artwork, spot geometry, placement order, least-covered fallback, cached face checks, configured spots with notes).
- A scratch copy of that job with 6 of its videos: `package` found faces under 24 nameplates in 5.5 s, published all six (-23.0..-22.7 LUFS); the plates are cut to 285x908 and sit at their spots above the subtitles.
- `dev/smoke/e2e.py` on real footage: END_TO_END_PASS (one plate note on P01); `python dev/build_plugin.py` passes (70 files, 3.3 MB ZIP, the YuNet model adds 232 KB).
- Follow-up (user: a plate at the far frame edge sat too far from the speaker, P39): plates now stand beside the face
  on their side and move out only to clear faces and shoulders; one-frame detections are ignored (P39's game art
  had pushed its plate to x 1044, now 564). On the 220 windows: 103 upper-left, 98 upper-right, 17 lower-left,
  2 lower-right; the same 12 windows touch a face at every spot. 93 regression tests pass.

## 2026-11-17 release review

- Review before release: `init` now lists every gap of a work order in one refusal (asset pack with what it holds,
  nameplates, cast decisions, source count) and `init --job-dir` replaces a job that has not been prepared, so a
  changed order after the start confirmation leaves no second delivery folder; its next-step line points to the
  confirmation instead of `prepare`. `package` reports a deleted subtitle file for that video instead of aborting
  the run. The launcher prints `runtime error:` like the CLI and removes its uv extraction folder.
- 102 regression tests pass under the system Python 3.13 (new `test_job_init.py`); `dev/test_bootstrap.py` passes
  (cold start, Unicode path, JSON stdin, offline reuse, skill folder unchanged); `dev/check_skill.py` passes
  (66 files, 7.3 MB); `dev/check_download_manifest.py` verified every pinned model file and the FFmpeg archive; the
  pinned animation tables at commit 31afb920 answer on raw.githubusercontent.com.
- Not run: `dev/smoke/e2e.py` on real footage (no runtime cache on this machine; it needs the ~10 GB ASR download).

## 2026-12-09 repo-local workflow

- Converted from a distributable skill to a repo-local workflow: `montage/` at the repo root (`python -m montage`),
  `assets/`, `docs/`, `.claude/skills/video-montage/SKILL.md`. The `.cmd`/`.ps1` launcher, the uv and private
  Python bootstrap, `dev/check_skill.py` and `dev/test_bootstrap.py` were removed. NumPy, Pillow and OpenCV come
  from `requirements.txt`; the ASR libraries still install on first use, now with `pip --require-hashes` into the
  running venv. FFmpeg, models and animation tables download into `runtime-cache/` at the repo root.
- 123 regression tests pass under `.venv` (Python 3.14.10); `runtime --feature packaging` passes against the moved
  cache. Not run: the ASR install and `dev/smoke/e2e.py`.

## 2026-12-09 system-level runtime

- No virtual environment: packages are installed into the system Python (`requirements.txt` with lower bounds,
  OpenCV as `opencv-python-headless`), and the ASR libraries install there on first use from `requirements/asr.txt`
  plus `torch==2.11.0+cpu|cu128` from the PyTorch index (no hash locks). FFmpeg/FFprobe come from PATH instead of a
  pinned download; only models and animation tables are still downloaded and checksummed into `runtime-cache/`.
- 124 regression tests pass with the system Python 3.14.10 (NumPy 2.5.5, Pillow 13.0.0, OpenCV headless 5.1.0.95)
  and the system FFmpeg n8.1.3, media tests included. Not run: the ASR install and `dev/smoke/e2e.py`.

## 2026-12-10 Gemini transcription

- The local Qwen3-ASR / ForcedAligner stack is gone (no PyTorch, Transformers or model downloads; `requirements/asr.txt`
  and the model entries of `assets/runtime.json` removed). `prepare` sends each source's audio to Gemini
  (`gemini-3.8-flash` via the Lumos winky gateway, the key shared with video-boomer through lumos-api) in pieces of at
  most ~75 s split at the quietest moment, then snaps the word boundaries onto the pauses in the audio. Corrected text
  in `annotate` inherits the recognized words' times; no model.
- Gemini's raw word times drifted up to ~1 s on real footage: on `0924-成功学` 8 of 46 clause boundaries fell in a real
  pause before snapping, 26 after (the rest are commas in fast speech with no pause). Snapping releases a boundary
  when it would squeeze a word below 80 ms per character.
- 97 regression tests pass. `dev/smoke/e2e.py` on real footage: END_TO_END_PASS (10 sources, 268 units, 99 shots;
  `prepare` 2.3 min); `dev/check_cached_workflow.py` passes with recognition blocked. Two runs on the same audio
  differ in a few characters and times (Gemini is not deterministic); `asr.json` keeps the first result.

## 2026-12-11 back to the local Qwen3 ASR

- Gemini transcription was too slow; `montage/gemini.py`, the `gemini-key` command and `lumos-api` are removed and
  the Qwen3-ASR-1.7B / Qwen3-ForcedAligner-0.6B path is back (`requirements/asr.txt`, the model entries of
  `assets/runtime.json`, PyTorch install on first use). `recognize` keeps the word-list shape; the stretches of every
  source and the planned unit spans are heard with the same model in batched passes without timestamps, then the
  words are anchored and snapped as before. Corrected text still inherits the recognized words' times (no aligner).
- First install on the RTX 5060 (CUDA UMD 13.5): torch 2.11.0+cu128 for Python 3.14 plus qwen-asr 0.0.6 (pip moved
  Pillow 13.0.0 to 12.3.0); the two models from the pinned manifest. A 17.8 s source: model load 13 s, `recognize`
  20 s cold / 3 s warm, `hear_text` of a 0.75 s span 0.3 s, `hear_stretches` of its 13 stretches 0.9 s.
- 131 regression tests pass; `runtime --feature asr` passes.
