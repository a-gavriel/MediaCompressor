# MediaCompressor

Shrinks large photos and videos in a folder (for example your OneDrive camera roll) to save disk space, while keeping dates and metadata.

## Getting started

1. Install [Python](https://www.python.org/downloads/). During setup, tick **Add python.exe to PATH**.
2. Get ffmpeg (needed for videos): use the **Download ffmpeg** button in the window, unzip it anywhere, then press **Select ffmpeg folder...** and pick the folder containing `ffmpeg.exe`. The choice is remembered. (`winget install ffmpeg` also works.) Without ffmpeg, only photos are compressed.
3. Double-click **run.bat**. The first run installs what it needs.
4. Choose your folder and press **Preview samples (all presets)**. A small sample of your files is compressed with every preset into `app\preview\<preset>\`. Your originals are never touched.
5. Open the preview folder (button in the window), compare the results, and read the size summary in the log.
6. Pick the **Quality** you prefer and press **Compress** to process the whole folder.

You can stop at any time with **Stop** and continue later; progress is remembered.

## What it does

- Photos are re-saved as JPEG (scaled down only if larger than the preset's limit). Date taken, GPS and other EXIF data are kept. PNGs with transparency are left alone.
- A file is only replaced if the new version is at least 10% smaller (`MIN_SAVING` in `app/compressor.py`); otherwise the original is kept to avoid needless quality loss.
- Videos over 50 MB are re-encoded to H.264 MP4, unless they are already HEVC/AV1/VP9 or have a low bitrate.
- Three presets (High quality, Balanced, Small size) are defined at the top of `app/compressor.py` and can be edited or extended.
- File modification dates are preserved.
- The original is only replaced after the new file has been checked and is smaller.
- Files whose format changes (`.png`, `.mov`, etc.) get the new extension (`.jpg` / `.mp4`).

## Command line (optional)

```
run.bat --folder "C:\Users\you\OneDrive\Pictures" --preview
run.bat --folder "C:\Users\you\OneDrive\Pictures" --preset "Small size"
```

Options: `--preview`, `--sample-photos N`, `--sample-videos N`, `--preset NAME`, `--skip-cloud-only`, `--yes` (no confirmation).

## FAQ

**Is it safe?**
Each file is compressed to a temporary file, verified, and only then swapped in. If anything fails, the original stays. Errors are written to `app\log.txt`.

**Can I undo it?**
No. Originals are replaced, so run the preview first and keep a separate backup if the files matter. OneDrive's recycle bin may still help for files in OneDrive.

**How much space will I save?**
The preview log shows measured sizes for the sample and a rough estimate for the whole folder. Videos are slow to encode, so the default sample is 10 photos and 3 videos; adjust it in the window. The same files are used for every preset so results are comparable.

**Some files are not downloaded from OneDrive.**
Processing a file downloads it first, which can be slow. Tick **Skip files not yet downloaded** to leave those alone.

**Where is my data stored?**
Everything lives in the `app` folder: `media_index.db` (progress), `config.json` (last settings), `log.txt`, `preview` (sample output; cleared on each preview).