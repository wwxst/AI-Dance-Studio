"""Command-line entry point for DanceEnhance DE1."""
import argparse
import json
from dataclasses import asdict
from pathlib import Path

from .danceenhance import (
    EnhanceConfig,
    analyze_video,
    create_comparison_sheet,
    enhance_video,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    analyze = commands.add_parser("analyze", help="inspect a local video and write a JSON quality report")
    analyze.add_argument("input", type=Path)
    analyze.add_argument("--report", type=Path)
    analyze.add_argument("--sample-fps", type=float, default=2.0)
    analyze.add_argument("--max-frames", type=int, default=60)

    enhance = commands.add_parser("enhance", help="create a new MP4 with conservative CPU processing")
    enhance.add_argument("input", type=Path)
    enhance.add_argument("output", type=Path)
    enhance.add_argument("--denoise-strength", type=float, default=0.0)
    enhance.add_argument("--brightness", type=float, default=0.0)
    enhance.add_argument("--contrast", type=float, default=1.0)
    enhance.add_argument("--saturation", type=float, default=1.0)
    enhance.add_argument("--crf", type=int, default=18)
    enhance.add_argument("--preset", choices=[
        "ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"
    ], default="medium")
    enhance.add_argument("--comparison-sheet", type=Path)

    args = parser.parse_args(argv)
    try:
        if args.command == "analyze":
            report = analyze_video(
                args.input, sample_fps=args.sample_fps, max_frames=args.max_frames
            )
            encoded = json.dumps(report, ensure_ascii=False, indent=2)
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                with args.report.open("x", encoding="utf-8") as stream:
                    stream.write(encoded + "\n")
            print(encoded)
            return 0

        config = EnhanceConfig(
            denoise_strength=args.denoise_strength,
            brightness=args.brightness,
            contrast=args.contrast,
            saturation=args.saturation,
            crf=args.crf,
            preset=args.preset,
        )
        result = enhance_video(args.input, args.output, config)
        response = {"result": asdict(result)}
        if args.comparison_sheet:
            sheet = create_comparison_sheet(args.input, args.output, args.comparison_sheet)
            response["comparison_sheet"] = str(sheet)
        print(json.dumps(response, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        parser.exit(1, f"error: {type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
