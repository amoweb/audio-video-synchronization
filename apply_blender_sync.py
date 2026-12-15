#!/usr/bin/env python3
"""Apply measured offsets and drift to strips in Blender's Video Sequencer.

Run with Blender, placing this script's options after ``--``:
    blender --background project.blend --python apply_blender_sync.py -- \
        --analysis alignment.json --media-dir .
"""

import argparse
import json
import math
import os
import shutil
from pathlib import Path

import bpy


def positive_float(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a positive, finite number")
    return number


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def script_arguments():
    import sys

    return sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []


def load_alignment(path):
    results = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(results, dict) or not results:
        raise ValueError(f"No clip alignments found in {path}")
    for name, result in results.items():
        if not isinstance(result, dict):
            raise ValueError(f"Invalid alignment entry for {name}")
        for field in (
            "reference_at_video_start",
            "reference_seconds_per_video_second",
            "duration",
        ):
            if field not in result:
                raise ValueError(f"Alignment entry {name} is missing {field}")
        values = [float(result[field]) for field in (
            "reference_at_video_start",
            "reference_seconds_per_video_second",
            "duration",
        )]
        if not all(math.isfinite(value) for value in values):
            raise ValueError(f"Non-finite alignment value for {name}")
        if values[1] <= 0 or values[2] <= 0:
            raise ValueError(f"Slope and video duration must be positive for {name}")
    return results


def infer_reference(results):
    references = {
        result.get("reference") for result in results.values() if result.get("reference")
    }
    if len(references) == 1:
        return Path(references.pop())
    if len(references) > 1:
        raise ValueError("The alignment lists multiple references; specify --reference")
    raise ValueError("--reference is required when the alignment does not identify it")


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--analysis", type=Path,
                        default=Path("alignment.json"),
                        help="alignment JSON from measure_audio_drift.py (default: %(default)s)")
    parser.add_argument("--media-dir", type=Path, default=Path.cwd(),
                        help="directory containing the videos (default: current directory)")
    parser.add_argument("--reference", type=Path,
                        help="reference audio, relative to --media-dir; inferred from new alignments")
    parser.add_argument("--scene",
                        help="scene name (default: Blender's active scene)")
    parser.add_argument("--fps", type=positive_int,
                        help="set scene FPS (default: keep the scene setting)")
    parser.add_argument("--fps-base", type=positive_float,
                        help="set scene FPS base (default: keep the scene setting)")
    parser.add_argument("--output-blend", type=Path,
                        help="output project (default: INPUT_NAME.synced.blend)")
    parser.add_argument("--backup", type=Path,
                        help="backup of the input before overwriting it")
    parser.add_argument("--no-save", action="store_true",
                        help="modify the open Blender session without saving a .blend file")
    parser.add_argument("--add-missing-videos", action="store_true",
                        help="append missing movie strips and muted camera soundtracks")
    parser.add_argument("--fit-scene-to-videos", action="store_true",
                        help="set the scene frame range to the aligned movie strips")
    parser.add_argument("--require-contiguous", action="store_true",
                        help="verify that filename-sorted movie strips touch without gaps")
    parser.add_argument("--audio-channel", type=positive_int, default=1,
                        help="channel for synchronized reference audio (default: %(default)s)")
    parser.add_argument("--camera-channel", type=positive_int, default=2,
                        help="channel for added camera audio (default: %(default)s)")
    parser.add_argument("--video-channel", type=positive_int, default=3,
                        help="channel for added movie strips (default: %(default)s)")
    parser.add_argument("--absolute-paths", action="store_true",
                        help="store absolute media paths instead of Blender-relative paths")
    parser.add_argument("--report-output", type=Path,
                        help="also write the Blender synchronization report as JSON")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(script_arguments() if argv is None else argv)
    analysis_path = args.analysis.expanduser().resolve()
    media_dir = args.media_dir.expanduser().resolve()
    if not analysis_path.is_file():
        parser.error(f"alignment file not found: {analysis_path}")
    results = load_alignment(analysis_path)
    names = sorted(results)

    try:
        reference = args.reference if args.reference else infer_reference(results)
    except ValueError as exc:
        parser.error(str(exc))
    reference = reference.expanduser()
    if not reference.is_absolute():
        reference = media_dir / reference
    reference = reference.resolve()
    if not reference.is_file():
        parser.error(f"reference file not found: {reference}")

    scene = bpy.data.scenes.get(args.scene) if args.scene else bpy.context.scene
    if scene is None:
        parser.error(f"scene not found: {args.scene}")
    editor = scene.sequence_editor
    if editor is None:
        parser.error(f"scene has no sequence editor: {scene.name}")
    if not hasattr(editor, "strips"):
        parser.error("This script requires a Blender version with the SequenceEditor.strips API")

    if args.fps is not None:
        scene.render.fps = args.fps
    if args.fps_base is not None:
        scene.render.fps_base = args.fps_base
    fps = scene.render.fps / scene.render.fps_base
    if fps <= 0:
        parser.error("the scene's effective frame rate must be positive")

    current_blend = Path(bpy.data.filepath).resolve() if bpy.data.filepath else None
    output_blend = None
    if not args.no_save:
        if args.output_blend:
            output_blend = args.output_blend.expanduser().resolve()
        elif current_blend:
            output_blend = current_blend.with_name(
                f"{current_blend.stem}.synced{current_blend.suffix or '.blend'}"
            )
        else:
            parser.error("--output-blend is required for an unsaved Blender project")
    path_base = (output_blend.parent if output_blend else
                 current_blend.parent if current_blend else Path.cwd())

    def stored_media_path(path):
        if args.absolute_paths:
            return str(path)
        try:
            relative = os.path.relpath(path, path_base)
        except ValueError:
            return str(path)
        return "//" + Path(relative).as_posix()

    movies = {
        Path(strip.filepath).name: strip
        for strip in editor.strips_all if strip.type == "MOVIE"
    }
    missing = [name for name in names if name not in movies]
    if missing and not args.add_missing_videos:
        parser.error(
            "movie strips not found: " + ", ".join(missing) +
            "; use --add-missing-videos to create them"
        )

    # Append missing clips after the current last movie rather than inserting
    # them into occupied timeline space.
    next_start = max(
        (strip.frame_final_end for strip in movies.values()),
        default=scene.frame_start,
    )
    for name in missing:
        video_path = media_dir / name
        if not video_path.is_file():
            parser.error(f"video file not found: {video_path}")
        movie = editor.strips.new_movie(
            name, str(video_path), channel=args.video_channel, frame_start=next_start,
        )
        movie.filepath = stored_media_path(video_path)
        camera_sound = editor.strips.new_sound(
            f"{Path(name).stem}_camera_audio", str(video_path),
            channel=args.camera_channel, frame_start=next_start,
        )
        camera_sound.sound.filepath = stored_media_path(video_path)
        camera_sound.mute = True
        movies[name] = movie
        next_start = movie.frame_final_end

    external = [
        strip for strip in editor.strips_all
        if strip.type == "SOUND" and strip.sound
        and Path(strip.sound.filepath).name == reference.name
    ]
    external.sort(key=lambda strip: strip.frame_final_start)
    while len(external) < len(names):
        index = len(external)
        name = names[index]
        strip = editor.strips.new_sound(
            f"{Path(name).stem}_{reference.stem}_synchronized", str(reference),
            channel=args.audio_channel, frame_start=movies[name].frame_final_start,
        )
        external.append(strip)

    report_by_video = {}
    synchronized = {}
    for index, name in enumerate(names):
        strip = external[index]
        movie = movies[name]
        data = results[name]
        source_start = float(data["reference_at_video_start"])
        speed = float(data["reference_seconds_per_video_second"])
        source_end = source_start + speed * float(data["duration"])
        full_frames = strip.content_duration
        trim_start = round(source_start * fps)
        trim_end_frame = round(source_end * fps)
        trim_end = full_frames - trim_end_frame

        # Use handle offsets, not content trims: these trims do not move source
        # content or unexpectedly compensate strip placement in Blender 5.3.
        strip.retiming_keys.reset()
        strip.content_trim_start = 0
        strip.content_trim_end = 0
        strip.left_handle_offset = trim_start
        strip.right_handle_offset = trim_end
        strip.content_start = movie.frame_final_start - trim_start
        strip.sound.filepath = stored_media_path(reference)
        strip.sound_offset = source_start - trim_start / fps
        strip.pitch_correction = True
        strip.show_waveform = True
        strip.show_retiming_keys = False
        strip.channel = args.audio_channel
        strip.mute = False
        strip.volume = 1.0
        strip.name = f"{Path(name).stem}_{reference.stem}_synchronized"

        for other in editor.strips_all:
            other.select = False
        strip.select = True
        editor.active_strip = strip
        result = bpy.ops.sequencer.retiming_segment_speed_set(speed=speed * 100.0)
        if "FINISHED" not in result:
            raise RuntimeError(f"Blender could not retime {name}: {result}")

        # Quantize the visible endpoint to the exact movie endpoint while keeping
        # the source-content position of the retiming key.
        old_right = strip.frame_final_end
        for key in strip.retiming_keys:
            if key.timeline_frame == old_right:
                key.timeline_frame = movie.frame_final_end
                break
        else:
            raise RuntimeError(f"No endpoint retiming key found for {name}")

        synchronized[name] = strip
        report_by_video[name] = {
            "video": name,
            "audio_strip": strip.name,
            "timeline_start_frame": strip.frame_final_start,
            "timeline_end_frame_exclusive": strip.frame_final_end,
            "source_start_seconds": source_start,
            "speed_percent_before_frame_rounding": speed * 100.0,
            "source_subframe_offset_seconds": strip.sound_offset,
            "retiming_keys": [key.timeline_frame for key in strip.retiming_keys],
        }

    # Keep original camera tracks available as muted reference tracks.
    for strip in editor.strips_all:
        if (strip.type == "SOUND" and strip.sound
                and Path(strip.sound.filepath).name in names):
            strip.mute = True

    # Blender's overlap handling can adjust an earlier strip while a neighboring
    # strip is retimed. Repeat normalization so a later correction cannot leave
    # an earlier strip clamped to the neighbor's old position.
    for _ in range(len(names) + 1):
        for name in names:
            strip = synchronized[name]
            movie = movies[name]
            strip.channel = args.audio_channel
            delta = movie.frame_final_start - strip.frame_final_start
            if delta:
                strip.content_start += delta
            old_right = strip.frame_final_end
            if old_right != movie.frame_final_end:
                for key in strip.retiming_keys:
                    if key.timeline_frame == old_right:
                        key.timeline_frame = movie.frame_final_end
                        break
                else:
                    raise RuntimeError(f"Final endpoint retiming key not found for {name}")
        if all(
            (synchronized[name].frame_final_start, synchronized[name].frame_final_end)
            == (movies[name].frame_final_start, movies[name].frame_final_end)
            for name in names
        ):
            break
    else:
        mismatches = [
            f"{name}: audio=({synchronized[name].frame_final_start}, "
            f"{synchronized[name].frame_final_end}), "
            f"video=({movies[name].frame_final_start}, {movies[name].frame_final_end})"
            for name in names
            if (synchronized[name].frame_final_start, synchronized[name].frame_final_end)
            != (movies[name].frame_final_start, movies[name].frame_final_end)
        ]
        raise RuntimeError("Audio/video bounds mismatch: " + "; ".join(mismatches))

    for name in names:
        strip = synchronized[name]
        if not strip.pitch_correction or strip.mute or len(strip.retiming_keys) < 2:
            raise RuntimeError(f"Retiming verification failed for {name}")
        report_by_video[name].update({
            "timeline_start_frame": strip.frame_final_start,
            "timeline_end_frame_exclusive": strip.frame_final_end,
            "retiming_keys": [key.timeline_frame for key in strip.retiming_keys],
        })

    if args.require_contiguous:
        for previous_name, name in zip(names, names[1:]):
            if movies[previous_name].frame_final_end != movies[name].frame_final_start:
                raise RuntimeError(
                    f"Movies are not contiguous: {previous_name} and {name}"
                )

    if args.fit_scene_to_videos:
        selected_movies = [movies[name] for name in names]
        scene.frame_start = min(movie.frame_final_start for movie in selected_movies)
        scene.frame_end = max(movie.frame_final_end for movie in selected_movies) - 1

    scene["Audio synchronization"] = (
        f"{reference.name} aligned to {', '.join(names)} with per-clip offsets "
        "and pitch-corrected retiming; camera audio muted."
    )
    report = [report_by_video[name] for name in names]
    notes = bpy.data.texts.get("AUDIO_SYNC_INFO") or bpy.data.texts.new("AUDIO_SYNC_INFO")
    notes.clear()
    notes.write(
        "Automatic audio alignment\n"
        "=========================\n"
        f"Source: {reference.name} (original file, no pre-rendered replacement audio).\n"
        f"Channel {args.audio_channel}: synchronized recorder audio.\n"
        f"Channel {args.camera_channel}: original camera audio, retained but muted.\n"
        f"Channel {args.video_channel}: video when added by this script.\n"
        f"Timeline: {fps:g} fps.\n\n"
        + json.dumps(report, indent=2)
    )

    print("SYNC_REPORT=" + json.dumps(report, indent=2), flush=True)
    if args.report_output:
        report_output = args.report_output.expanduser().resolve()
        report_output.parent.mkdir(parents=True, exist_ok=True)
        report_output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print("REPORT_FILE=" + str(report_output), flush=True)

    if args.no_save:
        print("Blender session modified; saving disabled by --no-save.", flush=True)
        return

    output_blend.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if current_blend and (args.backup or current_blend == output_blend):
        backup = (args.backup.expanduser().resolve() if args.backup else
                  current_blend.with_name(f"{current_blend.stem}.before-audio-sync.blend"))
        backup.parent.mkdir(parents=True, exist_ok=True)
        if not backup.exists():
            shutil.copy2(current_blend, backup)
    bpy.ops.wm.save_as_mainfile(filepath=str(output_blend))
    print("SAVED=" + str(output_blend), flush=True)
    if backup:
        print("BACKUP=" + str(backup), flush=True)


if __name__ == "__main__":
    main()
