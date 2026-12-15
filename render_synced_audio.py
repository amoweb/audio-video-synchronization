#!/usr/bin/env python3
"""Render one synchronized WAV per video from a measured alignment file."""

import argparse
import json
import math
import subprocess
import time
from pathlib import Path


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


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def load_alignment(path):
    results = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(results, dict) or not results:
        raise ValueError(f"No clip alignments found in {path}")
    return results


def extract_fit(result):
    try:
        return {
            "intercept": float(result["reference_at_video_start"]),
            "slope": float(result["reference_seconds_per_video_second"]),
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            "Alignment entries need reference_at_video_start and "
            "reference_seconds_per_video_second"
        ) from exc


def infer_reference(results, analysis_path):
    references = {
        result.get("reference") for result in results.values()
        if isinstance(result, dict) and result.get("reference")
    }
    if len(references) == 1:
        # New measurement files contain absolute paths. Resolving here also makes
        # hand-written relative paths useful; relative paths are analysis-relative.
        return (analysis_path.parent / references.pop()).resolve()
    if len(references) > 1:
        raise ValueError("The alignment lists multiple references; specify --reference")
    raise ValueError("--reference is required when the alignment does not identify it")


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--analysis", type=Path,
                        default=Path("alignment.json"),
                        help="alignment JSON from measure_audio_drift.py (default: %(default)s)")
    parser.add_argument("--reference", type=Path,
                        help="reference audio; inferred from new alignment files when omitted")
    parser.add_argument("--output-dir", type=Path, default=Path("synchronized_audio"),
                        help="directory for synchronized WAV files (default: %(default)s)")
    parser.add_argument("--plan-output", type=Path,
                        help="render-plan JSON (default: audio-render-plan.json beside the analysis)")
    parser.add_argument("--sample-rate", type=positive_int, default=44100,
                        help="output sample rate in Hz (default: %(default)s)")
    parser.add_argument("--channels", type=positive_int, default=2,
                        help="output channel count (default: %(default)s)")
    parser.add_argument("--bits", type=int, choices=(16, 24, 32), default=24,
                        help="PCM bit depth (default: %(default)s)")
    parser.add_argument("--tail-seconds", type=nonnegative_float, default=5.0,
                        help="extra source audio decoded to avoid rubberband starvation (default: %(default)s)")
    parser.add_argument("--artist",
                        help="optional artist metadata (no artist is written by default)")
    parser.add_argument("--overwrite", action="store_true",
                        help="overwrite existing outputs (default: fail if an output exists)")
    parser.add_argument("--ffmpeg", default="ffmpeg", help="ffmpeg executable (default: %(default)s)")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    analysis_path = args.analysis.expanduser().resolve()
    if not analysis_path.is_file():
        parser.error(f"alignment file not found: {analysis_path}")
    results = load_alignment(analysis_path)
    try:
        reference = (args.reference.expanduser().resolve() if args.reference
                     else infer_reference(results, analysis_path))
    except ValueError as exc:
        parser.error(str(exc))
    if not reference.is_file():
        parser.error(f"reference file not found: {reference}")

    output_dir = args.output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    plan_output = (args.plan_output.expanduser().resolve() if args.plan_output
                   else analysis_path.parent / "audio-render-plan.json")
    codec = {16: "pcm_s16le", 24: "pcm_s24le", 32: "pcm_s32le"}[args.bits]
    plan = {}

    for name, result in results.items():
        try:
            fit = extract_fit(result)
            start = fit["intercept"]
            tempo = fit["slope"]
            duration = float(result["duration"])
        except (KeyError, TypeError, ValueError) as exc:
            parser.error(f"Invalid alignment for {name}: {exc}")
        if not all(math.isfinite(value) for value in (start, tempo, duration)):
            parser.error(f"Non-finite alignment value for {name}")
        if tempo <= 0 or duration <= 0:
            parser.error(f"Tempo and duration must be positive for {name}")

        source_duration = tempo * duration + args.tail_seconds
        output = output_dir / f"{Path(name).stem}_synchronized.wav"
        if output.name in plan:
            parser.error(f"Multiple clips would write the same output: {output.name}")
        plan[output.name] = {
            "source_file": str(reference),
            "source_start_seconds": start,
            "source_seconds_per_output_second": tempo,
            "output_duration_seconds": duration,
            "codec": f"WAV (PCM), {args.bits}-bit, {args.sample_rate} Hz, {args.channels} channel(s)",
            "corresponding_video": result.get("video", name),
        }
        audio_filter = (
            f"aresample={args.sample_rate},rubberband=tempo={tempo:.15f},"
            f"apad,atrim=duration={duration:.9f},asetpts=PTS-STARTPTS"
        )
        command = [
            args.ffmpeg, "-v", "error", "-xerror", "-y" if args.overwrite else "-n",
            "-ss", f"{start:.12f}", "-t", f"{source_duration:.9f}", "-i", str(reference),
            "-vn", "-af", audio_filter, "-map_metadata", "-1",
            "-c:a", codec, "-ar", str(args.sample_rate), "-ac", str(args.channels),
            "-metadata", f"title={Path(name).stem} - synchronized recorder audio",
            "-metadata",
            f"comment=Aligned to {name}; source offset {start:.9f} s; tempo {tempo:.12f}",
        ]
        if args.artist:
            command += ["-metadata", f"artist={args.artist}"]
        command.append(str(output))

        print(f"Rendering {output.name}...", flush=True)
        began = time.monotonic()
        subprocess.run(command, check=True)
        print(f"Finished in {time.monotonic() - began:.1f}s", flush=True)

    plan_output.parent.mkdir(parents=True, exist_ok=True)
    plan_output.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {plan_output}", flush=True)
    print("All synchronized WAV files are ready.", flush=True)


if __name__ == "__main__":
    main()
