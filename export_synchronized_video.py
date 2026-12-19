#!/usr/bin/env python3
"""Concatenate aligned videos and replace their audio from one reference recording.

The video streams are copied by default. Each reference-audio segment is trimmed,
pitch-corrected with FFmpeg's rubberband filter, and concatenated beside its video.
Progress reports both the unencoded video duration and the estimated wall-clock ETA.
"""

import argparse
import json
import math
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time


DEFAULT_OUTPUT_NAME = "synchronized_video.mp4"


def positive_float(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a positive, finite number")
    return number


def nonnegative_float(value):
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("must be a non-negative, finite number")
    return number


def ffmpeg_arguments(value):
    try:
        return shlex.split(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid argument list: {exc}") from exc


def load_alignment(path):
    results = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(results, dict) or not results:
        raise ValueError(f"No clip alignments found in {path}")
    for name, result in results.items():
        if not isinstance(result, dict):
            raise ValueError(f"Invalid alignment entry for {name}")
    return results


def extract_fit(result, name):
    try:
        start = float(result["reference_at_video_start"])
        tempo = float(result["reference_seconds_per_video_second"])
        duration = float(result["duration"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid alignment for {name}: {exc}") from exc
    if not all(math.isfinite(value) for value in (start, tempo, duration)):
        raise ValueError(f"Non-finite alignment value for {name}")
    if start < 0 or tempo <= 0 or duration <= 0:
        raise ValueError(f"Start must be nonnegative, and tempo and duration positive for {name}")
    return start, tempo, duration


def infer_reference(results, analysis_path):
    references = {
        result.get("reference") for result in results.values() if result.get("reference")
    }
    if len(references) == 1:
        return (analysis_path.parent / references.pop()).resolve()
    if len(references) > 1:
        raise ValueError("The alignment lists multiple references; specify --reference")
    raise ValueError("--reference is required when the alignment does not identify it")


def resolve_video(name, result, analysis_path, media_dir):
    if media_dir is not None:
        return (media_dir / name).resolve()

    # Prefer media moved beside the alignment over a stale absolute path. Fall
    # back to the original path recorded by measure_audio_drift.py when needed.
    beside_alignment = (analysis_path.parent / name).resolve()
    if beside_alignment.is_file():
        return beside_alignment
    original = result.get("video_path")
    if original:
        path = Path(original).expanduser()
        if not path.is_absolute():
            path = analysis_path.parent / path
        return path.resolve()
    return beside_alignment


def concat_file_line(path):
    """Quote one filename according to FFmpeg's concat-demuxer syntax."""
    escaped = str(path).replace("\\", "\\\\").replace("'", "'\\''")
    return f"file '{escaped}'"


def format_duration(seconds):
    """Format seconds as HH:MM:SS.s, clamping small negative progress rounding."""
    tenths = max(0, int(round(seconds * 10)))
    hours, remainder = divmod(tenths, 36_000)
    minutes, remainder = divmod(remainder, 600)
    seconds, tenths = divmod(remainder, 10)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{tenths}"


def build_parser():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Example:\n"
            "  %(prog)s --analysis alignment.json --output synchronized_video.mp4"
        ),
    )
    parser.add_argument("--analysis", type=Path, default=Path("alignment.json"),
                        help="alignment JSON from measure_audio_drift.py (default: %(default)s)")
    parser.add_argument("--reference", type=Path,
                        help="reference audio; inferred from the alignment when omitted")
    parser.add_argument("--media-dir", type=Path,
                        help="directory containing the videos; overrides paths in the alignment")
    parser.add_argument("--output", type=Path,
                        help=f"output MP4 (default: {DEFAULT_OUTPUT_NAME} beside the alignment)")
    parser.add_argument("--start-seconds", type=nonnegative_float, default=0.0,
                        help="requested start on the concatenated timeline (default: 0)")
    parser.add_argument("--end-seconds", type=positive_float,
                        help="requested exclusive end on the concatenated timeline "
                             "(default: end of the videos)")
    parser.add_argument("--ffmpeg", default="ffmpeg",
                        help="ffmpeg executable (default: %(default)s)")
    parser.add_argument("--tail-seconds", type=nonnegative_float, default=5.0,
                        help="extra source audio decoded for rubberband (default: %(default)s)")
    parser.add_argument("--sample-rate", type=int, default=48000,
                        help="AAC sample rate in Hz (default: %(default)s)")
    parser.add_argument("--channels", type=int, choices=(1, 2), default=2,
                        help="output audio channels (default: %(default)s)")
    parser.add_argument("--audio-bitrate", default="192k",
                        help="AAC audio bitrate (default: %(default)s)")
    parser.add_argument("--reencode-video", action="store_true",
                        help="reencode video as H.264 instead of copying it without quality loss")
    parser.add_argument("--preset", default="medium",
                        choices=("ultrafast", "superfast", "veryfast", "faster", "fast",
                                 "medium", "slow", "slower", "veryslow"),
                        help="x264 preset with --reencode-video (default: %(default)s)")
    parser.add_argument("--crf", type=int, default=18,
                        help="x264 quality, lower is better (default: %(default)s)")
    parser.add_argument("--progress-interval", type=positive_float, default=2.0,
                        help="seconds between progress reports (default: %(default)s)")
    parser.add_argument(
        "--extra-ffmpeg-args", type=ffmpeg_arguments, default=[], metavar="ARGUMENTS",
        help="additional FFmpeg output arguments, with shell-style quoting",
    )
    parser.add_argument("--overwrite", action="store_true",
                        help="overwrite an existing output (never permits overwriting an input)")
    return parser


def build_ffmpeg_command(args, reference, segments, concat_list, output, range_bounds=None):
    command = [
        args.ffmpeg, "-v", "error", "-y" if args.overwrite else "-n",
        "-f", "concat", "-safe", "0", "-i", str(concat_list),
    ]
    extra_ffmpeg_args = args.extra_ffmpeg_args
    extra_video_filters = []
    if range_bounds is not None and args.reencode_video:
        # FFmpeg cannot apply -vf to a stream that already comes from a complex
        # filtergraph. Chain simple output filters after the requested range trim.
        extra_ffmpeg_args = []
        index = 0
        while index < len(args.extra_ffmpeg_args):
            argument = args.extra_ffmpeg_args[index]
            if (argument in {"-vf", "-filter:v", "-filter:v:0"}
                    and index + 1 < len(args.extra_ffmpeg_args)):
                extra_video_filters.append(args.extra_ffmpeg_args[index + 1])
                index += 2
            else:
                extra_ffmpeg_args.append(argument)
                index += 1
    filters = []
    audio_labels = []
    for index, segment in enumerate(segments):
        source_duration = segment["tempo"] * segment["duration"] + args.tail_seconds
        command += [
            "-ss", f"{segment['start']:.12f}",
            "-t", f"{source_duration:.9f}",
            "-i", str(reference),
        ]
        label = f"audio{index}"
        audio_labels.append(f"[{label}]")
        filters.append(
            f"[{index + 1}:a]"
            f"aresample={args.sample_rate},"
            f"rubberband=tempo={segment['tempo']:.15f},"
            f"apad,atrim=duration={segment['duration']:.9f},"
            f"asetpts=PTS-STARTPTS[{label}]"
        )
    joined_audio = "joined_audio" if range_bounds is not None else "synchronized_audio"
    filters.append(
        "".join(audio_labels) + f"concat=n={len(segments)}:v=0:a=1[{joined_audio}]"
    )
    video_output = "0:v:0"
    if range_bounds is not None:
        range_start, range_end = range_bounds
        if args.reencode_video:
            video_filter = (
                f"trim=start={range_start:.9f}:end={range_end:.9f},"
                "setpts=PTS-STARTPTS"
            )
            if extra_video_filters:
                video_filter += "," + ",".join(extra_video_filters)
            filters.append(f"[0:v]{video_filter}[synchronized_video]")
            video_output = "[synchronized_video]"
        filters.append(
            f"[joined_audio]atrim=start={range_start:.9f}:end={range_end:.9f},"
            "asetpts=PTS-STARTPTS[synchronized_audio]"
        )
    command += [
        "-filter_complex_threads", "1",
        "-filter_complex", ";".join(filters),
        "-map", video_output, "-map", "[synchronized_audio]",
        "-map_metadata", "-1", "-map_chapters", "-1",
    ]
    if args.reencode_video:
        if not 0 <= args.crf <= 51:
            raise ValueError("--crf must be between 0 and 51")
        command += [
            "-c:v", "libx264", "-preset", args.preset, "-crf", str(args.crf),
            "-pix_fmt", "yuv420p",
        ]
    else:
        command += ["-c:v", "copy"]
    command += [
        "-c:a", "aac", "-b:a", args.audio_bitrate,
        "-ar", str(args.sample_rate), "-ac", str(args.channels),
        "-movflags", "+faststart",
    ]
    command += ["-progress", "pipe:1", "-nostats"]
    command += extra_ffmpeg_args
    command.append(str(output))
    return command


def report_progress(total_seconds, processed_seconds, elapsed_seconds, speed_text,
                    force=False, last_report=None, interval=2.0):
    now = time.monotonic()
    if not force and last_report is not None and now - last_report < interval:
        return last_report
    processed_seconds = min(total_seconds, max(0.0, processed_seconds))
    remaining_video = max(0.0, total_seconds - processed_seconds)
    if processed_seconds > 0:
        remaining_wall = remaining_video * elapsed_seconds / processed_seconds
        eta_text = format_duration(remaining_wall)
    else:
        eta_text = "--:--:--.-"
    text = (
        f"Video processed: {format_duration(processed_seconds)}/{format_duration(total_seconds)} | "
        f"Encoding ETA: {eta_text} | "
        f"Elapsed: {format_duration(elapsed_seconds)} | Speed: {speed_text}"
    )
    if sys.stdout.isatty():
        print("\r" + text.ljust(140), end="\n" if force else "", flush=True)
    else:
        print(text, flush=True)
    return now


def run_ffmpeg(command, total_seconds, progress_interval):
    began = time.monotonic()
    # A file cannot fill up and block FFmpeg while its stdout progress is consumed.
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as errors:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=errors,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        try:
            assert process.stdout is not None
            processed_seconds = 0.0
            speed_text = "estimating"
            last_report = None
            for raw_line in process.stdout:
                key, separator, value = raw_line.strip().partition("=")
                if not separator:
                    continue
                if key in {"out_time_ms", "out_time_us"}:
                    try:
                        # out_time_ms is historically expressed in microseconds too.
                        processed_seconds = max(processed_seconds, float(value) / 1_000_000)
                    except ValueError:
                        pass
                elif key == "speed":
                    speed_text = value.strip()
                elif key == "progress":
                    if value == "end":
                        processed_seconds = total_seconds
                    last_report = report_progress(
                        total_seconds,
                        processed_seconds,
                        time.monotonic() - began,
                        speed_text,
                        force=value == "end",
                        last_report=last_report,
                        interval=progress_interval,
                    )
            return_code = process.wait()
            errors.seek(0)
            error_output = errors.read().strip()
        except KeyboardInterrupt:
            process.terminate()
            process.wait()
            if sys.stdout.isatty():
                print()
            raise
    if return_code != 0:
        if sys.stdout.isatty() and last_report is not None:
            print()
        detail = f"\n{error_output}" if error_output else ""
        raise RuntimeError(f"FFmpeg export failed with exit code {return_code}.{detail}")
    elapsed = time.monotonic() - began
    print(f"Encoding wall time: {format_duration(elapsed)}", flush=True)


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    analysis_path = args.analysis.expanduser().resolve()
    if not analysis_path.is_file():
        parser.error(f"alignment file not found: {analysis_path}")
    try:
        results = load_alignment(analysis_path)
        reference = (args.reference.expanduser().resolve() if args.reference
                     else infer_reference(results, analysis_path))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    if not reference.is_file():
        parser.error(f"reference file not found: {reference}")
    if args.sample_rate <= 0:
        parser.error("--sample-rate must be positive")

    media_dir = args.media_dir.expanduser().resolve() if args.media_dir else None
    if media_dir is not None and not media_dir.is_dir():
        parser.error(f"video directory not found: {media_dir}")
    output = ((args.output.expanduser() if args.output
               else analysis_path.parent / DEFAULT_OUTPUT_NAME).resolve())
    segments = []
    try:
        for name, result in results.items():
            start, tempo, duration = extract_fit(result, name)
            video = resolve_video(name, result, analysis_path, media_dir)
            if not video.is_file():
                parser.error(f"video file not found: {video}")
            segments.append({
                "name": name,
                "video": video,
                "start": start,
                "tempo": tempo,
                "duration": duration,
            })
    except ValueError as exc:
        parser.error(str(exc))

    protected_paths = {video.resolve() for video in [reference, *(s["video"] for s in segments)]}
    if output in protected_paths:
        parser.error("the output path would overwrite an input media file")
    if output.exists() and not args.overwrite:
        parser.error(f"output exists (use --overwrite to replace it): {output}")
    output.parent.mkdir(parents=True, exist_ok=True)

    total_seconds = sum(segment["duration"] for segment in segments)
    range_requested = args.start_seconds > 0 or args.end_seconds is not None
    if range_requested and not args.reencode_video:
        parser.error("--start-seconds and --end-seconds require --reencode-video")
    requested_start = args.start_seconds
    requested_end = args.end_seconds if args.end_seconds is not None else total_seconds
    if requested_start >= total_seconds:
        parser.error(
            f"range start must be before the total video duration "
            f"({format_duration(total_seconds)})"
        )
    if requested_end <= requested_start:
        parser.error("range end must be greater than range start")
    if requested_end > total_seconds:
        parser.error(
            f"range end exceeds the total video duration ({format_duration(total_seconds)})"
        )

    print(f"Exporting {len(segments)} video clip(s) to {output}", flush=True)
    print(f"Total video duration: {format_duration(total_seconds)}", flush=True)
    if args.reencode_video:
        print("Video encoding: H.264", flush=True)
    else:
        print("Video stream: copied without reencoding; aligned audio: AAC", flush=True)
    if range_requested:
        print(
            f"Requested range: {format_duration(requested_start)} to "
            f"{format_duration(requested_end)}",
            flush=True,
        )

    range_duration = total_seconds
    with tempfile.TemporaryDirectory(prefix="audio-video-export-") as directory:
        range_bounds = None
        if range_requested:
            range_duration = requested_end - requested_start
            range_bounds = (requested_start, requested_end)
            print(f"Exported range duration: {format_duration(range_duration)}", flush=True)

        concat_list = Path(directory) / "videos.ffconcat"
        concat_list.write_text(
            "ffconcat version 1.0\n" +
            "".join(concat_file_line(segment["video"]) + "\n" for segment in segments),
            encoding="utf-8",
        )
        try:
            command = build_ffmpeg_command(
                args, reference, segments, concat_list, output, range_bounds=range_bounds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        run_ffmpeg(command, range_duration, args.progress_interval)
    print(f"Wrote {output}", flush=True)


if __name__ == "__main__":
    main()
