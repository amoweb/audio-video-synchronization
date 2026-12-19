# Audio synchronization scripts

FRENCH. Sychronisation d'une piste audio avec des clips vidéos et application automatique à un projet Blender.

These scripts synchronize one continuous reference recording with the audio from one or more video clips. They estimate a constant offset **and** a linear clock-rate difference for every clip.

The workflow has four independent stages:

1. **`measure_audio_drift.py`** measures synchronization and writes JSON plus a portable plain-text report.
2. **`render_synced_audio.py`** renders one synchronized WAV per video with FFmpeg (no Blender required).
3. **`apply_blender_sync.py`** applies the same measurements to Blender Video Sequencer strips.
4. **`export_synchronized_video.py`** concatenates the videos and their synchronized reference audio into one MP4.

The measurement, WAV-rendering, and video-export scripts can be used without Blender. The Blender script consumes the same JSON file but is optional.

This Blender project is composed of 5 videos
![Blender project](images/blender.png)

## Requirements

- Python 3.9 or newer
- [NumPy](https://numpy.org/) for `measure_audio_drift.py`
- `ffmpeg` and `ffprobe` on `PATH` (or supplied with `--ffmpeg` / `--ffprobe`)
- An FFmpeg build with the **`rubberband` audio filter** for `render_synced_audio.py` and `export_synchronized_video.py`
- Blender with the Video Sequencer `strips` and sound-retiming APIs for `apply_blender_sync.py`; it was originally developed against Blender 5.3

Install the Python dependencies in the environment used to run the scripts:

```bash
python3 -m pip install -r scripts/requirements.txt
```

FFmpeg, FFprobe, and Blender are external applications, not Python packages, so they are not listed in `requirements.txt`.

To check whether the renderer's tempo filter is available:

```bash
ffmpeg -filters | grep rubberband
```

## Easy Tkinter GUI

Launch the graphical interface with the same Python environment used for the dependencies:

```bash
python3 scripts/audio_sync_gui.py
```

The GUI runs the existing scripts as subprocesses and does not replace or duplicate their synchronization logic. It is a three-step wizard with **Previous** and **Next** buttons:

1. **Media** is shown first: choose the reference audio, add/remove videos, and reorder them with **Move up/down**. Select a clip to edit its reference-start override. An empty first start means `0`; leave later contiguous clips empty to infer their starts, and set another value after a gap or overlap.
2. **Measure drift**: choose the alignment JSON destination and analysis settings. The matching plain-text report is generated automatically.
3. **Export**: choose **WAV files**, **Blender project**, or **Video (MP4)** from the export-type selector. Only the settings and run button for the selected output are shown:
   - **WAV files**: choose an existing alignment, WAV destination, sample rate, channel count, and bit depth.
   - **Blender project**: choose the Blender executable, input/output projects, alignment, video directory, and optional scene settings.
   - **Video (MP4)**: choose the alignment, video directory, and MP4 destination, then export the concatenated clips with synchronized reference audio. Optional start/end fields select only part of the concatenated output and are enabled only when H.264 reencoding is checked. Choose fast lossless video-stream copying or H.264 reencoding with preset and CRF controls, and configure AAC audio and progress reporting. **Extra FFmpeg arguments** accepts additional output options with shell-style quoting; for example, use `-vf "hqdn3d=4:3:6:4.5"` with H.264 reencoding.

By default, the GUI writes `alignment.json`, `alignment.txt`, `audio-render-plan.json`, and `synchronized_video.mp4` directly in the selected media directory (normally the video directory). Synchronized WAV files go into its `synchronized_audio` subdirectory.

For video export, an existing destination triggers a confirmation dialog when **Overwrite existing output** is not checked. Accepting replaces only that destination for the current export; declining preserves the file and starts no task. The checkbox bypasses this per-export confirmation.

Commands and their output appear in the **Activity** pane. The interface remains responsive while tasks run, and **Stop task** cancels the current process and its children. Paths containing spaces are passed directly to the scripts without shell quoting.

Tkinter is included with most Python installations but may require a separate system package on Linux. For example, on Debian/Ubuntu:

```bash
sudo apt install python3-tk
```

The command-line workflows below remain available and accept the same alignment files as the GUI.

## Timing model

For each video, the fit is:

```text
reference_time = reference_at_video_start + slope * video_time
```

Where:

- times are in seconds;
- `reference_at_video_start` is the position in the reference recording corresponding to video time zero;
- `slope` (`reference_seconds_per_video_second`) is the number of reference seconds consumed for each video second;
- `clock_difference_ppm = (slope - 1) * 1,000,000`.

Consequently:

- **source segment duration** for a video of duration `D` is `slope * D`;
- **playback speed in video seconds per reference second** is `1 / slope`;
- **tempo in source seconds per output second**, as used by this renderer's FFmpeg filter chain, is `slope`.

This distinction matters because different editing applications use “speed,” “rate,” and “tempo” with opposite conventions.

## 1. Measure offset and drift

Run the command from the project directory. List videos in the order their audio appears in the reference recording. Supply the first clip's approximate reference start with `VIDEO=COARSE_START_SECONDS`; for later **contiguous** clips, just supply `VIDEO`:

```bash
python3 scripts/measure_audio_drift.py \
  --reference ZOOM0016.MP3 \
  --video C0001.MP4=667.943 \
  --video C0002.MP4 \
  --video C0003.MP4 \
  --video C0004.MP4 \
  --video C0005.MP4
```

For the first clip, the coarse start is the approximate reference time corresponding to video time zero. A local search first covers `--search-pad` on either side. If no reliable local fit is found, the script automatically correlates separated queries with the entire reference at a lower sample rate, requires those matches to agree on one offset, and then refines that estimate at the full analysis rate. Thus an unavailable rough estimate can be entered as `0`; an accurate estimate avoids the additional global search. Automatic results use `coarse_start_source=global_search` and retain the original estimate in `initial_coarse_reference_start`. If the globally located clip still lacks enough precise fit points, the fit is retried with queries at least three times longer (minimum 60 seconds, capped by the clip duration), and `query_length_seconds` records the duration used.

For each subsequent clip without `=SECONDS`, the script uses the previous clip's fitted `reference_at_video_end` as its coarse start. This automatically accounts for the durations and fitted clock rates of all preceding clips. The JSON and text reports identify these starts as `coarse_start_source=inferred_from_previous_clip`.

This inference assumes there is **no gap or overlap** between consecutive clips in the reference recording. Supply an explicit `=SECONDS` value for the first clip after a gap or overlap, or whenever clip order does not match reference order. That explicit value resets the sequence for any following clips:

```bash
  --video camera-a.mp4=120.0 \
  --video camera-b.mp4 \
  --video camera-after-gap.mp4=940.5 \
  --video camera-d.mp4
```

Default outputs:

```text
alignment.json
alignment.txt
```

Choose other locations explicitly:

```bash
python3 scripts/measure_audio_drift.py \
  --reference /media/recorder.wav \
  --video /media/camera-a.mp4=12.5 \
  --video /media/camera-b.mp4 \
  --output results/drift.json \
  --text-output results/drift.txt
```

Useful analysis parameters:

| Option | Default | Purpose |
|---|---:|---|
| `--sample-rate HZ` | `8000` | Mono analysis sample rate for the precise fit. |
| `--coarse-sample-rate HZ` | `1000` | Lower rate used for the automatic full-reference search. |
| `--query-length SECONDS` | `20` | Audio duration used for each correlation. |
| `--search-pad SECONDS` | `1.5` | Search margin on either side of the expected match. |
| `--query-fractions F1,F2,...` | `0.04,0.22,0.40,0.58,0.76,0.94` | Relative positions sampled in each clip. |
| `--fit-residual-threshold-ms MS` | `5` | Maximum residual for a measurement to belong to the accepted fit. |
| `--min-fit-points N` | `4` | Minimum reliable, mutually consistent measurements required. |
| `--min-correlation SCORE` | `0.04` | Minimum absolute correlation for a measurement to enter the fit. |
| `--no-text-output` | off | Write JSON only. |

Measurements below the absolute correlation threshold are excluded. The precise fit requires
at least `--min-fit-points` measurements supporting one linear model within
`--fit-residual-threshold-ms`. The global search also requires several separated queries to
agree before it can seed that precise fit. If both stages fail, the command reports an error
instead of writing an unreliable alignment; check that both recordings contain the same audio.

Use `python3 scripts/measure_audio_drift.py --help` for the complete CLI. Video basenames must be unique because they identify clips in the JSON output.

### Using the text report in other software

The `.txt` file contains only the start and end positions in the reference audio and the computed speed for each video:

```text
C0001.MP4:
start=667.943
end=1942.845
speed=1.0001
```

`start` and `end` are seconds in the reference recording. `speed` is the fitted slope in **reference seconds per video second**: `1.0` is normal speed, and multiplying it by 100 gives a percentage. If another application expects video seconds per reference second, use `1 / speed` instead.

Align the source interval from `start` to `end` to the video from its beginning to its end. Detailed correlation measurements and fit diagnostics remain available in the JSON file and command/GUI activity output.

### JSON structure

The top-level JSON object is keyed by video basename. Every entry contains `duration`, `reference`, `reference_at_video_start`, `reference_seconds_per_video_second`, endpoint/drift diagnostics, and a `measurements` array. `render_synced_audio.py` and `apply_blender_sync.py` require at least:

```json
{
  "C0001.MP4": {
    "duration": 1273.6,
    "reference_at_video_start": 667.9,
    "reference_seconds_per_video_second": 1.0001,
    "reference": "/absolute/path/to/ZOOM0016.MP3"
  }
}
```

The reference path can instead be passed explicitly to both consumers.

## 2. Render synchronized WAV files without Blender

```bash
python3 scripts/render_synced_audio.py \
  --analysis alignment.json \
  --output-dir synchronized_audio
```

The reference path is inferred from the generated alignment. Override it with `--reference PATH` when moving files or using a hand-written alignment.

Defaults are 24-bit PCM WAV, 44.1 kHz, stereo. Examples of available controls:

```bash
python3 scripts/render_synced_audio.py \
  --analysis results/drift.json \
  --reference /media/recorder.wav \
  --output-dir exports/audio \
  --sample-rate 48000 \
  --channels 1 \
  --bits 24 \
  --tail-seconds 5 \
  --artist "Zoom recorder" \
  --overwrite
```

By default FFmpeg refuses to overwrite an existing output. `--overwrite` enables replacement. A detailed render plan is written as `audio-render-plan.json` beside the analysis unless `--plan-output` is supplied. Use `--ffmpeg PATH` if FFmpeg is not on `PATH`.

## 3. Apply synchronization in Blender

Load the input project with Blender and pass script options after `--`:

```bash
blender --background Untitled.blend \
  --python scripts/apply_blender_sync.py -- \
  --analysis alignment.json \
  --media-dir . \
  --scene Edit \
  --fps 50 \
  --add-missing-videos \
  --fit-scene-to-videos \
  --require-contiguous \
  --output-blend Untitled.synced.blend
```

For each analyzed video, the script:

- finds the movie strip by source basename;
- creates or reuses a reference-audio strip;
- applies the measured offset and per-clip retiming with pitch correction;
- makes audio strip boundaries match the corresponding movie boundaries;
- retains and mutes the corresponding camera audio;
- writes an `AUDIO_SYNC_INFO` text block and a JSON report to Blender's output.

The scene defaults to Blender's active scene, and its frame rate is preserved unless `--fps` or `--fps-base` is supplied. Movie strips must already exist unless `--add-missing-videos` is used; newly added movies are appended after the last existing movie and include muted camera soundtracks.

Channel defaults are reference audio on 1, added camera audio on 2, and added video on 3. Override them with `--audio-channel`, `--camera-channel`, and `--video-channel`.

NOTE. You can do this manually by adding one reference audio per video. For each audio strip, in the Properties window, check Sound --> Preserver pitch, and set the start date in the Time tab to make the Playhead offset match the start date of alignement.txt. Then define the speed with the menu Strip --> Retiming --> Set speed.

### Saving and backups

- With no `--output-blend`, the script saves beside the input as `INPUT_NAME.synced.blend`.
- To overwrite the loaded project explicitly, set `--output-blend` to that same file. The input is copied to `INPUT_NAME.before-audio-sync.blend` first; an existing backup is not overwritten.
- `--backup PATH` chooses a particular backup of the loaded project.
- `--no-save` modifies the open Blender session without saving, which is useful interactively or for inspection.
- New/updated media paths are stored relative to the output `.blend` by default. Use `--absolute-paths` to store absolute paths.
- `--report-output PATH` additionally writes the Blender synchronization report to a JSON file.
- `--fit-scene-to-videos` and `--require-contiguous` are opt-in; general projects need not have contiguous movies or a scene range determined by them.

When `.blend` filenames or media directories contain spaces, quote the paths in the shell. In particular, run the examples from the project root so `--media-dir .` resolves to the directory containing the video files.

## 4. Export one synchronized MP4

`export_synchronized_video.py` uses the same alignment JSON without requiring Blender. It
concatenates videos in alignment order and replaces their original sound with the matching
reference-audio segment for each clip, including its measured offset and pitch-corrected
clock-drift adjustment:

```bash
python3 scripts/export_synchronized_video.py \
  --analysis alignment.json \
  --media-dir . \
  --output synchronized_video.mp4
```

`--media-dir` is optional. Without it, a video beside the alignment is preferred, then the
`video_path` recorded in the JSON is used. The reference path is likewise inferred from the
alignment unless `--reference` is supplied. If `--output` is omitted, the script writes
`synchronized_video.mp4` beside the alignment. Existing outputs require `--overwrite`, and an
output is never allowed to overwrite an input video or the reference recording.

To export only part of the concatenated result, provide its start and/or end in seconds:

```bash
python3 scripts/export_synchronized_video.py \
  --analysis alignment.json \
  --output excerpt.mp4 \
  --reencode-video \
  --start-seconds 120 \
  --end-seconds 300
```

Positions refer to the concatenated video, not to an individual source clip. The start defaults
to zero and the end defaults to the end of the last clip. Range options require H.264 reencoding,
which makes the requested end exclusive and cuts precise; the GUI disables both fields while
reencoding is unchecked, and the CLI rejects them without `--reencode-video`. Progress uses the
requested range duration rather than the full concatenated duration.

By default, video streams are copied without reencoding or quality loss. This requires streams
compatible with FFmpeg's concat demuxer, as is normally the case for clips from one camera.
Audio defaults to stereo AAC at 48 kHz and 192 kbit/s. Use `--audio-bitrate`, `--channels`, and
`--sample-rate` to change those settings. To reencode the video as H.264 instead, use:

```bash
python3 scripts/export_synchronized_video.py \
  --analysis alignment.json \
  --output synchronized_video.mp4 \
  --reencode-video --preset medium --crf 18
```

Use `--extra-ffmpeg-args` to insert additional output arguments immediately before the output
filename. The option's contents use shell-style quoting. For example:

```bash
python3 export_synchronized_video.py \
  --analysis alignment.json \
  --output denoised_video.mp4 \
  --reencode-video \
  --extra-ffmpeg-args '-vf "hqdn3d=4:3:6:4.5"'
```

Simple `-vf`/`-filter:v` filters are also supported together with a start/end range. Other
arguments must still be valid for the selected FFmpeg configuration and export settings.

Progress is reported every two seconds by default. `Video remaining` is the duration not yet
written, while `Encoding ETA (wall clock)` estimates the real waiting time from the actual
elapsed time and output duration processed so far:

```text
Video remaining: 00:45:00.0 | Encoding ETA (wall clock): 00:05:00.0 | Video processed: 00:15:00.0/01:00:00.0 | Elapsed: 00:01:40.0 | Speed: 9.00x
```

The ETA naturally fluctuates with encoding load and is unavailable until some output has been
written. Use `--progress-interval SECONDS` to change the reporting period. As with the WAV
renderer, `--tail-seconds` supplies extra reference audio to rubberband before exact trimming.
See `python3 scripts/export_synchronized_video.py --help` for all options.
