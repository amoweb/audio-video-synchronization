#!/usr/bin/env python3
"""Measure offsets and linear audio-clock drift between videos and a reference.

The fitted model is:
    reference_time = intercept + slope * video_time

``slope`` is expressed in reference seconds per video second.  In addition to
machine-readable JSON, a portable plain-text report is written by default.
"""

import argparse
from itertools import combinations
import json
import math
import subprocess
from pathlib import Path

import numpy as np

DEFAULT_QUERY_FRACTIONS = (0.04, 0.22, 0.40, 0.58, 0.76, 0.94)


class NoReliableFitError(RuntimeError):
    """Raised when correlation measurements cannot support a trustworthy fit."""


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


def parse_fractions(value):
    try:
        fractions = [float(item.strip()) for item in value.split(",") if item.strip()]
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a comma-separated list of numbers") from exc
    if len(fractions) < 2:
        raise argparse.ArgumentTypeError("at least two query fractions are required")
    if any(not math.isfinite(item) or not 0 <= item <= 1 for item in fractions):
        raise argparse.ArgumentTypeError("query fractions must be between 0 and 1")
    return fractions


def parse_video(value):
    """Parse VIDEO_PATH or VIDEO_PATH=COARSE_REFERENCE_START_SECONDS."""
    filename, separator, offset = value.rpartition("=")
    if not separator:
        return Path(value).expanduser(), None
    if not filename:
        raise argparse.ArgumentTypeError("use VIDEO_PATH or VIDEO_PATH=COARSE_START_SECONDS")
    try:
        coarse_start = float(offset)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("the coarse reference start must be a number") from exc
    if not math.isfinite(coarse_start):
        raise argparse.ArgumentTypeError("the coarse reference start must be finite")
    return Path(filename).expanduser(), coarse_start


def run_stdout(command):
    return subprocess.run(command, check=True, stdout=subprocess.PIPE).stdout


def decode(path, sample_rate, ffmpeg, seek=None, duration=None):
    command = [ffmpeg, "-v", "error"]
    if seek is not None:
        command += ["-ss", f"{seek:.9f}"]
    if duration is not None:
        command += ["-t", f"{duration:.9f}"]
    command += [
        "-i", str(path), "-map", "0:a:0", "-vn", "-ac", "1",
        "-ar", str(sample_rate), "-f", "f32le", "-",
    ]
    return np.frombuffer(run_stdout(command), dtype="<f4").copy()


def media_duration(path, ffprobe):
    text = run_stdout([
        ffprobe, "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ])
    try:
        value = float(text)
    except ValueError as exc:
        raise RuntimeError(f"ffprobe returned no usable duration for {path}") from exc
    if not math.isfinite(value) or value <= 0:
        raise RuntimeError(f"Invalid duration for {path}: {value}")
    return value


def next_pow2(number):
    return 1 << (number - 1).bit_length()


def correlate(reference, query):
    """Return sub-sample match position in reference samples and NCC score."""
    reference = np.diff(reference.astype(np.float64))
    query = np.diff(query.astype(np.float64))
    query -= query.mean()
    n, m = len(reference), len(query)
    if n < m or m < 2:
        raise RuntimeError("The reference search window is shorter than the query audio")
    query_energy = float(np.sum(query * query))
    if query_energy <= 1e-20:
        raise RuntimeError("Cannot correlate a silent or constant query segment")

    size = next_pow2(n + m - 1)
    corr = np.fft.irfft(
        np.fft.rfft(reference, size) * np.fft.rfft(query[::-1], size), size
    )[m - 1:n]
    cumulative = np.concatenate(([0.0], np.cumsum(reference * reference)))
    local_energy = cumulative[m:] - cumulative[:-m]
    score = corr / np.sqrt(np.maximum(local_energy, 1e-20) * query_energy)
    absolute = np.abs(score)
    best = int(np.argmax(absolute))
    position = float(best)
    if 0 < best < len(absolute) - 1:
        left, center, right = absolute[best - 1:best + 2]
        denominator = left - 2 * center + right
        if abs(denominator) > 1e-15:
            position += float(np.clip(0.5 * (left - right) / denominator, -0.5, 0.5))
    return position, float(score[best])


def fit_alignment(measurements, threshold_seconds, min_fit_points, min_correlation,
                  clip_name):
    """Fit only measurements that agree on both offset and linear clock drift.

    A least-squares fit through random correlation peaks can have residuals of
    seconds while looking superficially plausible. Try many pair-defined lines
    instead and require enough reliable, mutually consistent inliers.
    """
    t = np.array([item["video_time"] for item in measurements])
    r = np.array([item["reference_time"] for item in measurements])
    reliable = np.array([
        abs(item["correlation"]) >= min_correlation for item in measurements
    ])
    reliable_indices = np.flatnonzero(reliable)
    best = None
    for first, second in combinations(reliable_indices, 2):
        if t[first] == t[second]:
            continue
        slope = (r[second] - r[first]) / (t[second] - t[first])
        intercept = r[first] - slope * t[first]
        if not math.isfinite(slope) or not math.isfinite(intercept) or slope <= 0:
            continue
        previous_inliers = None
        for _ in range(len(measurements) + 1):
            residuals = r - (intercept + slope * t)
            inliers = reliable & (np.abs(residuals) < threshold_seconds)
            if inliers.sum() < min_fit_points or np.unique(t[inliers]).size < 2:
                break
            if previous_inliers is not None and np.array_equal(inliers, previous_inliers):
                break
            slope, intercept = np.polyfit(t[inliers], r[inliers], 1)
            previous_inliers = inliers

        if not math.isfinite(slope) or not math.isfinite(intercept) or slope <= 0:
            continue
        residuals = r - (intercept + slope * t)
        inliers = reliable & (np.abs(residuals) < threshold_seconds)
        if inliers.sum() < min_fit_points or np.unique(t[inliers]).size < 2:
            continue
        inlier_residuals = np.abs(residuals[inliers])
        score = (
            int(inliers.sum()),
            -float(np.mean(inlier_residuals ** 2)),
            -float(np.max(inlier_residuals)),
        )
        if best is None or score > best[0]:
            best = (score, slope, intercept, residuals, inliers)

    if best is None:
        reliable_count = int(reliable.sum())
        if reliable_count < min_fit_points:
            detail = (
                f"only {reliable_count} correlation(s) reached the absolute threshold "
                f"{min_correlation:g}; {min_fit_points} are required"
            )
        else:
            detail = (
                f"fewer than {min_fit_points} reliable measurements agree within "
                f"{threshold_seconds * 1000:g} ms"
            )
        raise NoReliableFitError(
            f"No reliable fit for {clip_name}: {detail}. "
            "Check that the media and reference recording contain the same audio."
        )

    _score, slope, intercept, residuals, inliers = best
    return slope, intercept, residuals, inliers


def locate_clip(path, reference, sample_rate, clip_duration, args):
    """Locate a clip in the entire reference using lower-rate correlations."""
    query_length = min(args.query_length, clip_duration)
    if query_length <= 0:
        raise RuntimeError(f"No audio duration available in {path}")

    measurements = []
    print(f"Searching the entire reference for {path.name}...", flush=True)
    for fraction in args.query_fractions:
        video_time = min(clip_duration * fraction, clip_duration - query_length)
        query = decode(path, sample_rate, args.ffmpeg, video_time, query_length)
        match, score = correlate(reference, query)
        reference_time = match / sample_rate
        measurements.append({
            "video_time": video_time,
            "reference_time": reference_time,
            "correlation": score,
        })
        print(
            f"  Global match: video={video_time:.3f}s, "
            f"reference={reference_time:.3f}s, correlation={score:.4f}",
            flush=True,
        )

    # A low-rate global peak only needs to seed the accurate local measurements.
    # Consensus across separated queries prevents an isolated noise peak from
    # becoming the coarse start; measure_clip still applies the strict final fit.
    slope, intercept, _residuals, inliers = fit_alignment(
        measurements,
        threshold_seconds=0.25,
        min_fit_points=args.min_fit_points,
        min_correlation=args.min_correlation,
        clip_name=f"{path.name} global search",
    )
    print(
        f"Global estimate for {path.name}: {intercept:.6f}s "
        f"({int(inliers.sum())} agreeing queries, slope {slope:.9f}); "
        "refining at full analysis rate...",
        flush=True,
    )
    return intercept


def measure_clip(path, coarse_start, reference, sample_rate, clip_duration, args,
                 coarse_start_source, query_length=None):
    requested_query_length = args.query_length if query_length is None else query_length
    query_length = min(requested_query_length, clip_duration)
    if query_length <= 0:
        raise RuntimeError(f"No audio duration available in {path}")

    measurements = []
    print(f"Measuring {path.name}...", flush=True)
    for fraction in args.query_fractions:
        video_time = min(clip_duration * fraction, clip_duration - query_length)
        expected = coarse_start + video_time
        reference_start = expected - args.search_pad
        first = max(0, math.floor(reference_start * sample_rate))
        last = min(
            len(reference),
            math.ceil((expected + query_length + args.search_pad) * sample_rate),
        )
        ref_window = reference[first:last]
        query = decode(path, sample_rate, args.ffmpeg, video_time, query_length)
        match, score = correlate(ref_window, query)
        reference_time = first / sample_rate + match / sample_rate
        measurements.append({
            "video_time": video_time,
            "reference_time": reference_time,
            "offset_from_coarse": reference_time - expected,
            "correlation": score,
        })

    threshold_seconds = args.fit_residual_threshold_ms / 1000.0
    slope, intercept, residuals, used_for_fit = fit_alignment(
        measurements,
        threshold_seconds=threshold_seconds,
        min_fit_points=args.min_fit_points,
        min_correlation=args.min_correlation,
        clip_name=path.name,
    )

    for measurement, residual, use in zip(measurements, residuals, used_for_fit):
        measurement["fit_residual_ms"] = float(residual * 1000)
        measurement["used_for_fit"] = bool(use)
        if not use:
            print("  Check: " + json.dumps(measurement), flush=True)

    return {
        "video": path.name,
        "video_path": str(path),
        "reference": str(args.reference),
        "duration": clip_duration,
        "coarse_reference_start": coarse_start,
        "coarse_start_source": coarse_start_source,
        "query_length_seconds": query_length,
        "reference_at_video_start": float(intercept),
        "reference_seconds_per_video_second": float(slope),
        "clock_difference_ppm": float((slope - 1) * 1e6),
        "linear_drift_over_clip_ms": float((slope - 1) * clip_duration * 1000),
        "reference_at_video_end": float(intercept + slope * clip_duration),
        "source_segment_duration": float(slope * clip_duration),
        "max_residual_ms_after_fit": float(np.max(np.abs(residuals)) * 1000),
        "fit_point_count": int(used_for_fit.sum()),
        "measurements": measurements,
    }


def number(value):
    """Use enough precision to transfer sub-frame timing to another program."""
    return format(value, ".15g")


def text_report(results):
    """Return only the values needed to synchronize each clip in another editor.

    Start and end are seconds in the reference audio. Speed is measured in
    reference seconds per video second; multiply by 100 for a percentage.
    """
    sections = []
    for name, result in results.items():
        sections.append("\n".join([
            f"{name}:",
            f"start={number(result['reference_at_video_start'])}",
            f"end={number(result['reference_at_video_end'])}",
            f"speed={number(result['reference_seconds_per_video_second'])}",
        ]))
    return "\n\n".join(sections) + "\n"


def build_parser():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Example:\n"
            "  %(prog)s --reference recorder.mp3 \\\n"
            "    --video camera1.mp4=120.0 --video camera2.mp4"
        ),
    )
    parser.add_argument("--reference", type=Path, required=True,
                        help="reference audio file (or a video containing that audio)")
    parser.add_argument("--video", dest="videos", type=parse_video, action="append", required=True,
                        metavar="PATH[=SECONDS]",
                        help="video and optional coarse start; required for the first clip and after gaps")
    parser.add_argument("--output", type=Path, default=Path("alignment.json"),
                        help="JSON output (default: %(default)s)")
    parser.add_argument("--text-output", type=Path,
                        help="plain-text output (default: JSON output path with a .txt suffix)")
    parser.add_argument("--no-text-output", action="store_true", help="only write JSON")
    parser.add_argument("--sample-rate", type=positive_int, default=8000,
                        help="analysis sample rate in Hz (default: %(default)s)")
    parser.add_argument("--coarse-sample-rate", type=positive_int, default=1000,
                        help="lower sample rate for automatic full-reference search "
                             "(default: %(default)s)")
    parser.add_argument("--query-length", type=positive_float, default=20.0,
                        help="duration of each query in seconds (default: %(default)s)")
    parser.add_argument("--search-pad", type=nonnegative_float, default=1.5,
                        help="search margin around the coarse alignment in seconds (default: %(default)s)")
    parser.add_argument("--query-fractions", type=parse_fractions,
                        default=list(DEFAULT_QUERY_FRACTIONS), metavar="F1,F2,...",
                        help="relative query positions in each video (default: %(default)s)")
    parser.add_argument("--fit-residual-threshold-ms", type=positive_float, default=5.0,
                        help="maximum residual for accepted fit points in milliseconds "
                             "(default: %(default)s)")
    parser.add_argument("--min-fit-points", type=positive_int, default=4,
                        help="minimum reliable measurements in an accepted fit "
                             "(default: %(default)s)")
    parser.add_argument("--min-correlation", type=nonnegative_float, default=0.04,
                        help="minimum absolute correlation for a fit measurement "
                             "(default: %(default)s)")
    parser.add_argument("--ffmpeg", default="ffmpeg", help="ffmpeg executable (default: %(default)s)")
    parser.add_argument("--ffprobe", default="ffprobe", help="ffprobe executable (default: %(default)s)")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    args.reference = args.reference.expanduser().resolve()
    args.output = args.output.expanduser().resolve()
    args.videos = [(path.resolve(), start) for path, start in args.videos]

    if not args.reference.is_file():
        parser.error(f"reference file not found: {args.reference}")
    if args.videos[0][1] is None:
        parser.error("the first --video needs =SECONDS; later contiguous clips can omit it")
    names = [path.name for path, _ in args.videos]
    if len(names) != len(set(names)):
        parser.error("video filenames must be unique because they are used as JSON keys")
    for path, _ in args.videos:
        if not path.is_file():
            parser.error(f"video file not found: {path}")
    if args.min_fit_points > len(args.query_fractions):
        parser.error("--min-fit-points cannot exceed the number of query fractions")
    if args.min_fit_points < 2:
        parser.error("--min-fit-points must be at least 2")

    text_output = None
    if not args.no_text_output:
        text_output = (args.text_output or args.output.with_suffix(".txt")).expanduser().resolve()
        if text_output == args.output:
            parser.error("JSON and text output paths must be different")

    print(f"Decoding reference at {args.sample_rate} Hz...", flush=True)
    reference = decode(args.reference, args.sample_rate, args.ffmpeg)
    if reference.size < 2:
        parser.error("the reference contains no decodable audio")

    all_results = {}
    previous_result = None
    coarse_reference = None
    for path, provided_start in args.videos:
        clip_duration = media_duration(path, args.ffprobe)
        if provided_start is None:
            coarse_start = previous_result["reference_at_video_end"]
            coarse_start_source = "inferred_from_previous_clip"
            print(
                f"Inferred {path.name} coarse start from the previous clip: "
                f"{coarse_start:.6f}s",
                flush=True,
            )
        else:
            coarse_start = provided_start
            coarse_start_source = "provided"
        try:
            result = measure_clip(
                path, coarse_start, reference, args.sample_rate, clip_duration, args,
                coarse_start_source,
            )
        except NoReliableFitError as local_error:
            print(f"{local_error}\nFalling back to automatic global search.", flush=True)
            if coarse_reference is None:
                print(
                    f"Decoding reference for global search at "
                    f"{args.coarse_sample_rate} Hz...",
                    flush=True,
                )
                coarse_reference = decode(
                    args.reference, args.coarse_sample_rate, args.ffmpeg,
                )
                if coarse_reference.size < 2:
                    parser.error("the reference contains no decodable global-search audio")
            initial_coarse_start = coarse_start
            initial_coarse_source = coarse_start_source
            coarse_start = locate_clip(
                path, coarse_reference, args.coarse_sample_rate, clip_duration, args,
            )
            try:
                result = measure_clip(
                    path, coarse_start, reference, args.sample_rate, clip_duration, args,
                    "global_search",
                )
            except NoReliableFitError as refined_error:
                longer_query = min(clip_duration, max(60.0, args.query_length * 3))
                if longer_query <= min(args.query_length, clip_duration):
                    raise
                print(
                    f"{refined_error}\nRetrying the precise fit with "
                    f"{longer_query:g}s queries...",
                    flush=True,
                )
                result = measure_clip(
                    path, coarse_start, reference, args.sample_rate, clip_duration, args,
                    "global_search", query_length=longer_query,
                )
            result["initial_coarse_reference_start"] = initial_coarse_start
            result["initial_coarse_start_source"] = initial_coarse_source
        previous_result = result
        all_results[path.name] = result
        print(json.dumps({
            key: value for key, value in result.items()
            if key not in {"measurements", "video_path", "reference"}
        }), flush=True)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(all_results, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {args.output}", flush=True)

    if text_output is not None:
        text_output.parent.mkdir(parents=True, exist_ok=True)
        text_output.write_text(text_report(all_results), encoding="utf-8")
        print(f"Wrote {text_output}", flush=True)


if __name__ == "__main__":
    main()
