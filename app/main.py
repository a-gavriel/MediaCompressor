"""Entry point. Opens the window by default; pass --folder to run from the terminal."""

import argparse
import os
import signal
import sys

import compressor


def run_cli(args):
    if not os.path.isdir(args.folder):
        sys.exit(f"Folder not found: {args.folder}")

    if not args.preview and not args.yes:
        print("This will REPLACE your original files with compressed versions and cannot be undone.")
        print("Tip: run with --preview first to compare the presets on a sample.")
        if input("Type 'yes' to continue: ").strip().lower() != "yes":
            sys.exit("Cancelled.")

    stopped = False

    def request_stop(*_):
        nonlocal stopped
        stopped = True
        print("Stopping after the current file...")

    signal.signal(signal.SIGINT, request_stop)

    if args.preview:
        compressor.preview(
            args.folder,
            photos=args.sample_photos,
            videos=args.sample_videos,
            skip_cloud_only=args.skip_cloud_only,
            should_stop=lambda: stopped,
        )
    else:
        compressor.run(
            args.folder,
            preset_name=args.preset,
            skip_cloud_only=args.skip_cloud_only,
            should_stop=lambda: stopped,
        )


def main():
    cfg = compressor.load_config()
    parser = argparse.ArgumentParser(description="Compress photos and videos in a folder.")
    parser.add_argument("--folder", help="Folder to process (omit to open the window)")
    parser.add_argument("--preview", action="store_true", help="Compress a sample with every preset; originals are untouched")
    parser.add_argument("--sample-photos", type=int, default=cfg["sample_photos"], help="Photos in the preview sample")
    parser.add_argument("--sample-videos", type=int, default=cfg["sample_videos"], help="Videos in the preview sample")
    parser.add_argument("--preset", choices=list(compressor.PRESETS), default=compressor.DEFAULT_PRESET, help="Quality preset for the real run")
    parser.add_argument("--skip-cloud-only", action="store_true", help="Skip files not downloaded from OneDrive")
    parser.add_argument("--yes", action="store_true", help="Don't ask for confirmation")
    args = parser.parse_args()

    if args.folder:
        run_cli(args)
    else:
        import gui

        gui.launch()


if __name__ == "__main__":
    main()
