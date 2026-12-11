# Packaging

`package` burns the subtitles and overlays into each clean video, mixes the BGM, checks the result and publishes
it to the job's output folder. B sides, end cards and final names are added afterwards with gof-package.

## Config (`package --config <json>`, stored as `temp/config/packaging.json`)

```json
{"defaults": {"font": "w8", "game_flower": "ice2",
              "text_pins": ["D:/pack/文字钉/WZD02.png", "D:/pack/文字钉/WZD09.png"],
              "disclaimer": "D:/pack/免责/竖版免责声明.png",
              "bgm": ["D:/pack/bgm/a.mp3", "<path printed by fetch-bgm>"]},
 "outputs": {"P01": {"text_pin": "D:/pack/文字钉/WZD05.png", "bgm": "D:/pack/bgm/a.mp3",
                     "nameplates": {"person:wu-yue": "lower-right"},
                     "cues": [{"index": 1, "entrance": "shout_wave"},
                              {"index": 4, "text": "温度就是头等大事", "y": 0.82},
                              {"index": 6, "color": "white", "spans": [{"start": 2, "end": 4, "color": "yellow"}]}]}}}
```

- Lists in `defaults` are used round-robin over the outputs; an output's own value wins.
- Without a config: text pins rotate through the pack's pin folder (`文字钉`/`pin`), the single PNG in a
  `免责`/`disclaimer` folder is the disclaimer, and the BGM rotates through the pack's audio and registered downloads.
- Nameplate windows come from the plan (first solo appearance) and the artwork from the work order; only their spot is
  configured here ([nameplates](#nameplates)).
- A cue override names its 1-based `index`; adding the cue `text` makes the override skip (with a note) if that cue's
  text changes later. Fields: `color`, `spans`, `font_size`, `entrance`, `x`, `y`, `max_width`.

## Overlays

Exactly one text pin per video, shown for its whole length: choose pins whose copy fits the video's message (read
them in `catalog/assets.jpg`), spread them over the batch, and check on the packaged sheet that the pin covers no
face, subtitle or nameplate. A pin's copy must fit who speaks: with a female lead never use a pin that says 他 or
speaks as a man (老婆问我...), with a male lead none that says 她 or speaks as a woman (老公...); leave such pins out
of `defaults.text_pins`. The disclaimer covers the whole video. Overlays are the pack's transparent 9:16 PNGs;
never create or edit artwork.

## Nameplates

`package` cuts each celebrity's nameplate PNG to its visible plate (`temp/nameplates/<person>.png`, at frame scale)
and stands it beside the speaker at one of four spots: a side (`left`/`right` of the speaker) and a height (`upper`
at the artwork's height, `lower` ending above the subtitles): `upper-left`, `upper-right`, `lower-left`,
`lower-right`. On its side the plate stands next to the face and moves toward the frame edge only as far as it must
to clear every face (and, where it can, the shoulders); with no face found it keeps the artwork's margin. Without a
config entry it takes the nearest spot that leaves every face clear, the artwork's side first among equals. A face
found on fewer than a third of the sampled frames (game art, a pattern) is ignored. When every spot
touches a face (a two-shot on a sofa, a speaker filling the frame), the plate shrinks to 85%, 70%, then 60% of
its size until a spot is clear; with none clear even at 60%, the smallest size's least-covering spot is used.

Look at the nameplate tiles (labelled with their spot, e.g. `f96 upper-right`) that open each `<plan_id>-final.jpg`. Choose another spot
in `outputs.<plan_id>.nameplates` (`{"<person_id>": "<spot>"}`) when the plate covers the face, a hand gesture or
the phone showing the game, or sits on the side the speaker turns to. A note names every automatic plate that touches a
face at all four spots (extreme close-ups, a speaker leaning across the frame) and every configured spot that covers a
face while another spot is clear; for the first, pick the spot that hides the least of the face (hair or an ear over
an eye or the mouth) and record it in the config, which ends the note.

## Subtitle design

Select only from the library (`assets/packaging/design/catalog.json`):

| Kind | IDs | Use |
| --- | --- | --- |
| font | `w8` (default, heavy), `fangtang` (rounder) | one font per video |
| flower | `ice2` (default game-name flower), `ice1`, `fire1` | game names; `fire1` for hot emotion (larger files) |
| entrance | `none`, `bounce_up`, `shout_wave`, `ice_drift` | quiet narration / short positive hooks / emotional peaks (at most 5 characters) / icy mood and game names |

Defaults: every cue yellow `#FFDE00` at size 8, game names in their flower at size 9, the first cue with an entrance
(rotating over the batch), a standalone game-name cue with a 200 ms `ice_drift`, the rest static. A batch of 3+
videos uses all three entrances (`package` adds a missing one on a short quiet cue), and with 6+ animated cues no
entrance exceeds 70%.

Validated style: white `#FFFFFF` only beside yellow emphasis in the same cue; sizes 8 and 9 only; one line of at most
10 characters; an entrance settles within half of its cue; at most one standalone game-name cue per video, on screen
at least 0.8 s. Keep most narration static; give entrances to the opening, key selling points and emotional lines,
never strong effects back to back.

Layout: every subtitle sits at the default `y` 0.69, the same height through the video. `package` moves a cue only
when it would cover a face: it samples the faces on every 12th frame of the clean video, and a cue that would cover
one moves to the nearest height that clears it (downward first: 0.73, 0.77, 0.81, 0.85, then 0.65 up to 0.53,
between the text pin and the disclaimer). A cue over a face at every height keeps the least-covering height and gets
a warning. Bodies, hands, props and small figures never move a cue, and no cue's `y` is set in the config for them:
a subtitle jumping between heights reads worse than one over a torso. A cue whose `y` the config sets stays there;
set one only where a face is covered (an extreme close-up: about 0.80-0.84, under the chin). Check every moved or
warned cue on the packaged sheet: the subtitle must not hide a face.

## Subtitle drafts

Drafts follow the corrected words: cues of at most 10 characters, aimed at 1.2-2.5 s, never splitting a word, a
number from its classifier, a reduplication (蹭蹭) or a library term, never starting with a dependent particle
(的, 了...). Read every draft and merge or re-split cues where the meaning reads badly (e.g. 那战力可不得 / 蹭蹭往上涨啊,
not 那战力可 / 不得蹭蹭往上涨啊). Cues under 0.8 s and dependent heads are reported as notes: merge a short cue into
its neighbour where the 10-character limit allows (move the boundary time), and re-split a dependent head; leave a
note only where no change reads better.

## BGM

**Style:** light, playful, fashionable, strong groove and a clear beat, like a commercial ad (about 115-125 BPM:
dance-pop, synth-pop, funk, disco, upbeat house). Calm, ambient, chill, lounge, piano, orchestral or children's music
is wrong even when licensed.

**Count:** one track serves at most eight videos of a batch (40 videos need 5 tracks); `package` hands tracks out
round-robin. `bgm-assets` prints the inventory, `tracks_needed` and whether downloads are required. Fill any
shortfall yourself, from several different sources and creators. Only a `bgm_repetition` decision lets one track
serve more than eight videos.

**Licenses:** commercial use with no attribution, share-alike or no-derivatives terms: `cc0`, `public-domain`,
`pixabay` (Pixabay Content License), `mixkit` (Mixkit License). Read the license on the track's own page. Sources to
mix: Mixkit (direct `https://assets.mixkit.co/music/<id>/<id>.mp3`), Internet Archive CC0 items
(`archive.org/metadata/<id>`, `archive.org/download/<id>/<file>`), Wikimedia Commons CC0 audio, Free Music Archive
(CC0 filter), Pixabay Music. Register each track:

```text
python -m montage fetch-bgm --job-dir <job_dir> --url <direct audio link>
  --license mixkit --license-url <license page> --license-evidence "<statement quoted from the page>"
  --source-page <track page> --title "<title>" --creator "<artist>" --instrumental
```

`--source-page` is the track's own page (where you read the license), not a genre listing. `fetch-bgm` downloads
with a browser user agent and the source page as referer (falling back to the system curl), checks the audio
(length >= 20 s, level) and stores the file and its license evidence in `<job_dir>/config/bgm/`. Several
`fetch-bgm` calls may run at once, also while `prepare` runs.
For a file you fetched another way, download it into `<job_dir>/config/bgm/` first and pass `--file <path>`; leave no
copy elsewhere. `--asset-audio-unsuitable "<reason>"` registers downloads even though the pack has audio that cannot
serve as music (only sound effects, for example).

## Loudness

Voices are balanced per clip at render time. `package` sets the BGM gain so the voice stays at least 4 dB above the
music, then corrects the packaged mix to -12 LUFS (+/- 1 LU, true peak at most -1 dBTP).
Delivery uses 1440x2560 at 60 fps CFR, H.264 CRF 22 in yuv420p, and stereo AAC at 44.1 kHz and 192 kbps.
gof-package normalizes the finished A + B + end-card program to −12 LUFS.
