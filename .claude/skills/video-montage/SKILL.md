---
name: video-montage
description: Produce or revise batches of Chinese 混剪 videos on Windows. Cut celebrity 口播 footage into short spoken montages and package them (subtitles, nameplates, text pin, disclaimer, BGM). B sides, end cards (尾板/落版) and final material names are not part of this skill; gof-package adds them to the finished montage videos.
---

# Video montage

## Runtime

- Windows 10/11 x64 with a local shell. Run everything from the repo root (the folder that holds `montage/`).
- Every command: `python -m montage <command> --job-dir <job_dir> ...` with the system Python (64-bit, 3.13+) and
  the system FFmpeg/FFprobe on PATH; no virtual environment. Packages are installed system-wide once with
  `python -m pip install -r requirements.txt`; if one is missing, install it that way. Beyond that, never install
  packages yourself: the speech libraries (PyTorch, CUDA or CPU build chosen automatically) install into the system
  Python on first use, and the speech models and animation tables download into `runtime-cache/`. Results go to
  stdout, progress to stderr.
- Speech is recognized locally by Qwen3-ASR during `prepare`. The first `prepare` on a machine downloads about 10 GB
  (PyTorch, two speech models) and can take 30-60 min; it prints progress lines. Wait for it to finish (settle the
  BGM meanwhile); never inspect or poll `runtime-cache`.
- Read the output, not the exit code (some shells report every failure as 1). `error:` or a list of problems: the
  input broke a rule; fix what it lists and run the same command again. `runtime error:` / `media error:`: fix the
  cause it names (network, disk, a moved file) and run it again. A Python traceback is a bug in `montage`: do not retry it
  unchanged; change the input that triggers it and name it in the final summary. Every command can be re-run and
  redoes only what changed.
- Use the `montage` commands for celebrity cutting and packaging. Make the editorial decisions yourself:
  transcript fixes, people, beats, accepted joins and packaging. Edit plans and subtitles individually and use
  `routes` for route generation.
- Scope ends at the packaged montage videos. Appending B sides and end cards (尾板/落版), whole-program loudness and
  final material names belong to gof-package (`D:\project\gof-package`); do not do them here. If the user asks
  for them, point to gof-package once the montage videos are published.
- Files you write (annotations, joins, plan, packaging config) are English, except speech, subtitle text and
  editorial evidence. Reply to the user in the user's language.

## Talking to the user

For a new batch, confirm the order in one message before media work: the video count, output folder, footage,
asset pack (text pins, disclaimer, BGM tracks found), cast and nameplates. List every gap
(a missing disclaimer, text pin or nameplate, too few source files) and ask the user to fill it. Run `init` before
asking so the message can name what the pack holds; `init` refuses an asset pack without text pins or with other
than one disclaimer, listing every gap at once. When the user fills gaps or changes the order, run `init` again
with `--job-dir` of the first run: it replaces that job until `prepare` has run, so no second folder is left behind.
Start `prepare` only after the user confirms and every gap is filled. The exception is BGM:
a shortfall is yours to download, so name it in the message but do not wait for it.

From then on, work to the published batch without asking. An open question never stops production: take the
default below, carry on, and report it in the final summary.

| Situation | Default |
| --- | --- |
| Unclear speech | the most likely words from context, the scene and `assets/text-library.json` |
| Who is on screen | judge from the sheets (folder names are only a hint); tag doubtful shots so they are not planned |
| Too few coherent routes for the count, or a registered celebrity in no video | work down the ladder in [editing](../../../docs/editing.md#reaching-the-count) |
| Too few BGM tracks in the pack | download licensed tracks yourself ([packaging](../../../docs/packaging.md#bgm)) |
| BGM downloads fail from at least three different sources | `decide --key bgm_repetition --value true --instruction "fallback: <sources tried>"` |
| The ladder is exhausted and videos still lack three sources | `decide --key min_sources_per_output --value 2 --instruction "fallback: <why>"` for the rest |
| Layout, nameplate spot, text pin, entrance or font choice | the packaging defaults, adjusted only after looking at the sheets |

Stop to ask only when nothing can continue: the sources are missing or unreadable, or the first-use download has no
network. Say what you tried and the minimum you need.

## Workflow

Each montage video is 17–30 s, 1440×2560, 60 fps. See [workflow](../../../docs/workflow.md) for commands,
[editing](../../../docs/editing.md) for the cuts and [packaging](../../../docs/packaging.md) for the overlays and BGM.

1. `init --work-order -` (JSON on stdin) creates `<output_root>/自动化混剪_YYYYMMDD_HHMMSS/temp`, the job dir. Then
   send the confirmation message ([talking to the user](#talking-to-the-user)) and wait for the user's answer.
2. `prepare` analyses the footage (about 1 min per 10 sources once cached). While it runs, settle the BGM:
   `bgm-assets`, then `fetch-bgm` for any shortfall.
3. Read the whole catalog and every sheet, then `annotate --file` people, transcript fixes and the beats of every
   source, all in one file. Cut beats fine (one sentence where it stands alone) and give beats that make the same
   point the same `topic`, so every slot of a script has stand-ins from several sources. Every unit that `prepare`
   or `annotate` lists as "speech times off" (`! heard` / `! sound` in the catalog) would play other words than
   its subtitle, or cut a word off: measure its spoken span on the audio and set `times` (see
   [workflow](../../../docs/workflow.md#catalog-prepare)). A stray sound between words (a grunt or "额" at a shot
   change): measure it and set `mute` on that source, so every clip across it is silent there.
4. `routes` lists every clip that can be cut cleanly and every join that occurs in a route passing all machine
   checks (`reports/routes.md`; read all of it, in parts when it is long). Judge each join on its own words, write
   the ones you accept (clip to clip, or topic to topic when every pair reads) with a relation and a reason that
   quotes the linking words of both sides, then `routes --joins <file>` composes a draft plan for the whole batch
   within the batch limits (no two videos share more than 25% of their positions) and prints the cast split.
5. `check --plan` the draft and read `reports/scripts.md` as a viewer. To replace a video, change the joins (or the
   beats) and run `routes --joins` again: videos still chosen keep their plan IDs and renders. `render --plan` makes
   the clean videos, subtitle drafts and cut sheets; look at every sheet and subtitle file and fix the annotations,
   joins or subtitle files.
6. `package [--config]` makes the packaged montage videos and publishes them as
   `<output_root>/自动化混剪_YYYYMMDD_HHMMSS/<plan_id>.mp4`. Look at the packaged sheets; adjust the config and
   re-run when a nameplate or layout covers a face or a cue reads badly. Subtitles keep the default height (`y` 0.69)
   through every video; `package` moves only a cue that would cover a face. Check every sheet and set a cue's `y` only
   where a face is covered, never to clear a body, hands or props: a subtitle jumping between heights reads worse.
7. Report final count and folder, videos per celebrity and why any registered celebrity has none; transcript
   inferences and their basis; weak routes by `plan_id`; BGM tracks with license and why each fits; every fallback
   default you took. B sides, end cards and naming are done next with gof-package.

## Rules

1. **Honest work.** Judge only from the catalog, sheets, transcripts and reports you read. Never claim you listened,
   that a person reviewed, or that a check passed when it did not.
2. **ASR is a draft.** Correct misrecognitions in `annotate`. Never put words in a speaker's mouth: no ad copy, no
   invented lines.
3. **Spoken message.** Celebrities speak the message to camera. Acted scenes (reactions, gags, banter, role-play) are
   `scene` beats and never planned.
4. **Coherence first.** A video is one short spoken argument: opening, body, payoff or call to action, every join
   followed by a viewer who has not seen the sources. Coherence beats variety, cast mix and reuse limits.
5. **The count is the deliverable.** Deliver exactly the requested number of videos. Never edit
   `requested_outputs`, never stop short, never offer a smaller batch or a menu of rules to loosen. Source reuse is
   already allowed up to the batch limits.
6. **Every celebrity counts.** Each registered celebrity leads or joins videos when their footage allows; one with
   no video is a gap to work on, never an outcome to accept silently.
7. **Packaging.** Every montage video carries subtitles, nameplates, one text pin, the disclaimer and BGM. A text
   pin's copy matches the lead's gender: no 他 / male-voiced pin (老婆问我...) for a female lead, and the reverse. Subtitles
   stay at the default height unless they would cover a face.
8. **Output folder.** `package` publishes the montage videos as `<plan_id>.mp4` in the job's output folder; keep
   config and QA in the job directory (`temp/`) and reuse it for revisions.
