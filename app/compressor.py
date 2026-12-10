"""Core logic: scan a folder, preview presets on a sample, and compress files safely in place."""

import hashlib
import json
import logging
import os
import random
import shutil
import sqlite3
import subprocess
from pathlib import Path

from PIL import Image

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:
    pass

APP_DIR = Path(__file__).resolve().parent
DB_PATH = "media_index.db"  # relative to the current working directory
CONFIG_PATH = APP_DIR / "config.json"
LOG_PATH = APP_DIR / "log.txt"
PREVIEW_DIR = APP_DIR / "preview"
BATCH_SIZE = 100
SAMPLE_SEED = 0  # fixed so every run previews the same files

# Edit or add presets here; they appear in the window and in --preset.
# photo_max_edge: px on the long edge (larger photos are scaled down) | photo_quality: JPEG 1-100
# video_crf: lower = better quality, bigger file | video_speed: ffmpeg preset (slower = smaller) | video_max_height: px
PRESETS = {
    "High quality": {"photo_max_edge": 4032, "photo_quality": 88, "video_crf": 20, "video_speed": "slow", "video_max_height": 2160},
    "Balanced": {"photo_max_edge": 3000, "photo_quality": 85, "video_crf": 23, "video_speed": "medium", "video_max_height": 1080},
    "Small size": {"photo_max_edge": 1920, "photo_quality": 78, "video_crf": 28, "video_speed": "medium", "video_max_height": 720},
}
DEFAULT_PRESET = "Balanced"

# A file is only replaced if the compressed copy is at least this much smaller.
MIN_SAVING = 0.10

VIDEO_MIN_BYTES = 50 * 1024 * 1024
VIDEO_MIN_BITRATE = 3_000_000  # bits/s; below this, re-encoding rarely saves much
EFFICIENT_CODECS = {"hevc", "av1", "vp9"}

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi"}

# Windows attributes: OFFLINE | RECALL_ON_OPEN | RECALL_ON_DATA_ACCESS
CLOUD_ONLY_MASK = 0x1000 | 0x40000 | 0x400000

FFMPEG_DOWNLOAD_URL = "https://ffmpeg.org/download.html"
FFMPEG_HELP = (
    "ffmpeg was not found, so videos will be skipped.\n"
    f"Download it from {FFMPEG_DOWNLOAD_URL} (Windows builds), unzip it,\n"
    "then use 'Select ffmpeg folder...' and pick the folder containing ffmpeg.exe.\n"
    "Alternatively, run 'winget install ffmpeg' in a terminal and restart this program."
)

DEFAULT_CONFIG = {
    "folder": "",
    "ffmpeg_dir": "",
    "preset": DEFAULT_PRESET,
    "sample_photos": 10,
    "sample_videos": 3,
    "skip_cloud_only": False,
}

logger = logging.getLogger("compressor")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(_handler)


# =========================
# CONFIG / HELPERS
# =========================


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        cfg.update({k: v for k, v in saved.items() if k in DEFAULT_CONFIG})
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    try:
        clean = {k: cfg.get(k, v) for k, v in DEFAULT_CONFIG.items()}
        CONFIG_PATH.write_text(json.dumps(clean, indent=2), encoding="utf-8")
    except OSError:
        logger.warning("Could not save config")


def find_tool(name, folder=None):
    """Locates ffmpeg/ffprobe in the configured folder (or its bin/), then in PATH."""
    folder = load_config()["ffmpeg_dir"] if folder is None else folder
    if folder:
        found = shutil.which(name, path=os.pathsep.join([folder, os.path.join(folder, "bin")]))
        if found:
            return found
    return shutil.which(name)


def ffmpeg_available():
    return find_tool("ffmpeg") is not None


def format_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"
        n /= 1024


def get_type(ext):
    if ext in PHOTO_EXTS:
        return "photo"
    if ext in VIDEO_EXTS:
        return "video"
    return None


def is_cloud_only(path):
    return bool(getattr(os.stat(path), "st_file_attributes", 0) & CLOUD_ONLY_MASK)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


# =========================
# DATABASE
# =========================


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS media (
            id INTEGER PRIMARY KEY,
            path TEXT UNIQUE,
            filename TEXT,
            type TEXT,
            size_bytes INTEGER,
            downloaded INTEGER DEFAULT 0,
            processed INTEGER DEFAULT 0,
            compressed INTEGER DEFAULT 0,
            sha256 TEXT
        )
        """
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(media)")}
    for name, decl in (("mtime", "REAL"), ("new_size_bytes", "INTEGER")):
        if name not in cols:
            conn.execute(f"ALTER TABLE media ADD COLUMN {name} {decl}")
    conn.commit()
    return conn


def scan_files(conn, folder):
    c = conn.cursor()
    for root, _, files in os.walk(folder):
        for f in files:
            if ".tmp." in f or f.endswith(".bak"):
                continue
            mtype = get_type(Path(f).suffix.lower())
            if not mtype:
                continue

            full = os.path.join(root, f)
            try:
                st = os.stat(full)
            except OSError:
                continue

            row = c.execute("SELECT id, mtime FROM media WHERE path=?", (full,)).fetchone()
            if row is None:
                c.execute(
                    "INSERT INTO media(path,filename,type,size_bytes,mtime) VALUES(?,?,?,?,?)",
                    (full, f, mtype, st.st_size, st.st_mtime),
                )
            elif row[1] is None:
                c.execute("UPDATE media SET mtime=? WHERE id=?", (st.st_mtime, row[0]))
            elif abs(row[1] - st.st_mtime) > 1:
                # File changed outside this tool (our replacements keep the original mtime).
                c.execute(
                    "UPDATE media SET size_bytes=?, mtime=?, processed=0, compressed=0 WHERE id=?",
                    (st.st_size, st.st_mtime, row[0]),
                )
    conn.commit()


# =========================
# COMPRESSION
# =========================


def photo_convertible(path):
    with Image.open(path) as img:
        return "A" not in img.getbands() and "transparency" not in img.info  # JPEG would lose transparency


def compress_photo(path, out, preset):
    with Image.open(path) as img:
        exif = img.info.get("exif")
        img = img.convert("RGB")
        w, h = img.size
        scale = preset["photo_max_edge"] / max(w, h)
        if scale < 1:
            img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
        extra = {"exif": exif} if exif else {}
        img.save(
            out, "JPEG", quality=preset["photo_quality"], optimize=True, progressive=True,
            subsampling=2, **extra,  # 4:2:0, like most camera JPEGs
        )


def verify_photo(out):
    with Image.open(out) as img:
        img.load()
    return True


def probe_video(path):
    """Returns (codec, bitrate_bps_or_None), or None if ffprobe is unavailable or fails."""
    try:
        exe = find_tool("ffprobe")
        if not exe:
            return None
        r = subprocess.run(
            [exe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name,bit_rate:format=bit_rate", "-of", "json", path],
            capture_output=True, text=True,
        )
        data = json.loads(r.stdout)
        stream = (data.get("streams") or [{}])[0]
        rate = stream.get("bit_rate") or data.get("format", {}).get("bit_rate")
        return stream.get("codec_name"), int(rate) if rate else None
    except (OSError, ValueError):
        return None


def video_worth_compressing(path):
    info = probe_video(path)
    if not info:
        return True
    codec, bitrate = info
    if codec in EFFICIENT_CODECS:
        return False
    return bitrate is None or bitrate >= VIDEO_MIN_BITRATE


def probe_duration(path):
    try:
        exe = find_tool("ffprobe")
        if not exe:
            return None
        r = subprocess.run(
            [exe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path],
            capture_output=True, text=True,
        )
        return float(r.stdout.strip())
    except (OSError, ValueError):
        return None


def verify_video(src, out):
    new = probe_duration(out)
    if new is None:
        return False
    old = probe_duration(src)
    return old is None or abs(old - new) <= max(1.0, old * 0.02)


def compress_video(path, out, preset):
    # Try copying the audio first (lossless, fast); fall back to AAC for incompatible codecs.
    for audio in (["-c:a", "copy"], ["-c:a", "aac", "-b:a", "128k"]):
        cmd = [
            find_tool("ffmpeg"), "-y", "-nostdin", "-loglevel", "error", "-i", path,
            "-map_metadata", "0",
            "-vf", f"scale=-2:'min({preset['video_max_height']},ih)'",
            "-c:v", "libx264", "-preset", preset["video_speed"], "-crf", str(preset["video_crf"]),
            *audio, "-movflags", "+faststart", out,
        ]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0 and os.path.exists(out):
            return True
        logger.warning("ffmpeg failed for %s: %s", path, r.stderr[-500:])
        remove_quietly(out)
    return False


def encode(path, mtype, out, preset):
    """Writes a compressed copy to `out`. Returns False if it could not be verified."""
    if mtype == "photo":
        compress_photo(path, out, preset)
        return verify_photo(out)
    return compress_video(path, out, preset) and verify_video(path, out)


def target_path(path, mtype):
    p = Path(path)
    if mtype == "photo":
        return path if p.suffix.lower() in (".jpg", ".jpeg") else str(p.with_suffix(".jpg"))
    return path if p.suffix.lower() == ".mp4" else str(p.with_suffix(".mp4"))


# =========================
# REAL RUN (replaces originals)
# =========================


def process_file(path, mtype, preset, ffmpeg_ok, say):
    """Returns (compressed, bytes_saved, final_path)."""
    st = os.stat(path)

    if mtype == "photo":
        if not photo_convertible(path):
            return False, 0, path
    elif not ffmpeg_ok or st.st_size <= VIDEO_MIN_BYTES or not video_worth_compressing(path):
        return False, 0, path

    final = target_path(path, mtype)
    if final != path and os.path.exists(final):
        say(f"  Skipped: {os.path.basename(final)} already exists")
        return False, 0, path

    tmp = final + (".tmp.jpg" if mtype == "photo" else ".tmp.mp4")
    try:
        if not encode(path, mtype, tmp, preset):
            say("  Could not verify the compressed file; original kept")
            return False, 0, path

        new_size = os.path.getsize(tmp)
        if new_size > st.st_size * (1 - MIN_SAVING):
            say("  Skipped: saving too small to be worth re-encoding")
            return False, 0, path

        saved = st.st_size - new_size
        say(f"  Saves {format_size(saved)} ({new_size / st.st_size * 100:.0f}% of original)")

        bak = path + ".bak"
        shutil.move(path, bak)
        try:
            shutil.move(tmp, final)
        except Exception:
            shutil.move(bak, path)
            raise
        os.utime(final, (st.st_atime, st.st_mtime))
        os.remove(bak)
        return True, saved, final
    finally:
        remove_quietly(tmp)


def run(
    folder,
    preset_name=DEFAULT_PRESET,
    skip_cloud_only=False,
    log=print,
    progress=lambda done, total: None,
    should_stop=lambda: False,
):
    """Compresses every pending file under `folder`, replacing originals. Returns a stats dict."""
    folder = os.path.normpath(folder)
    preset = PRESETS[preset_name]
    stats = {"done": 0, "compressed": 0, "errors": 0, "cloud_skipped": 0, "saved_bytes": 0}

    def say(msg):
        logger.info(msg)
        log(msg)

    ffmpeg_ok = ffmpeg_available()
    if not ffmpeg_ok:
        say(FFMPEG_HELP)

    say(f"Preset: {preset_name}")
    say(f"Scanning {folder} ...")
    conn = init_db()
    try:
        scan_files(conn, folder)
        where = "processed=0 AND substr(path,1,?)=?"
        args = (len(folder), folder)
        total = conn.execute(f"SELECT COUNT(*) FROM media WHERE {where}", args).fetchone()[0]
        say(f"{total} file(s) to check.")

        last_id = 0
        while not should_stop():
            rows = conn.execute(
                f"SELECT id,path,type FROM media WHERE {where} AND id>? ORDER BY id LIMIT ?",
                (*args, last_id, BATCH_SIZE),
            ).fetchall()
            if not rows:
                break

            for mid, path, mtype in rows:
                if should_stop():
                    break
                last_id = mid
                stats["done"] += 1
                say(f"[{stats['done']}/{total}] {os.path.relpath(path, folder)}")
                try:
                    if not os.path.exists(path):
                        continue
                    if skip_cloud_only and is_cloud_only(path):
                        stats["cloud_skipped"] += 1
                        say("  Skipped: not downloaded from OneDrive")
                        continue

                    compressed, saved, final = process_file(path, mtype, preset, ffmpeg_ok, say)
                    stats["compressed"] += compressed
                    stats["saved_bytes"] += saved

                    st = os.stat(final)
                    conn.execute(
                        "UPDATE media SET path=?, filename=?, downloaded=1, processed=1, compressed=?,"
                        " new_size_bytes=?, mtime=?, sha256=? WHERE id=?",
                        (final, os.path.basename(final), int(compressed), st.st_size,
                         st.st_mtime, sha256_file(final), mid),
                    )
                    conn.commit()
                except Exception as e:
                    stats["errors"] += 1
                    logger.exception("Error processing %s", path)
                    say(f"  Error (file left untouched): {e}")
                progress(stats["done"], total)
    finally:
        conn.close()

    say(summary(stats, should_stop()))
    return stats


def summary(stats, stopped=False):
    lines = [
        "",
        "=== Stopped early ===" if stopped else "=== Finished ===",
        f"Files checked: {stats['done']}",
        f"Compressed: {stats['compressed']}",
        f"Space saved: {format_size(stats['saved_bytes'])}",
    ]
    if stats["cloud_skipped"]:
        lines.append(f"Skipped (not downloaded): {stats['cloud_skipped']}")
    if stats["errors"]:
        lines.append(f"Errors: {stats['errors']} (see {LOG_PATH.name} for details)")
    return "\n".join(lines)


# =========================
# SAMPLE PREVIEW (never touches originals)
# =========================


def pick_sample(rows, count, qualifies):
    """Deterministic pick of up to `count` files that pass `qualifies`. Returns (picked, checked)."""
    rows = sorted(rows)
    random.Random(SAMPLE_SEED).shuffle(rows)
    picked, checked = [], 0
    for path, size in rows:
        if len(picked) >= count:
            break
        checked += 1
        try:
            if qualifies(path):
                picked.append((path, size))
        except Exception:
            logger.warning("Could not read %s while picking a sample", path)
    return picked, checked


def saved_fraction(bucket):
    """Expected share of a type's bytes saved: measured saving x share of sample files that changed."""
    if not bucket["orig"]:
        return 0
    changed = bucket["files"] / (bucket["files"] + bucket["skipped"])
    return (1 - bucket["new"] / bucket["orig"]) * changed


def preview(
    folder,
    photos=10,
    videos=3,
    skip_cloud_only=False,
    log=print,
    progress=lambda done, total: None,
    should_stop=lambda: False,
):
    """Compresses the same sample of files with every preset into PREVIEW_DIR. Returns the results dict."""
    folder = os.path.normpath(folder)

    def say(msg):
        logger.info(msg)
        log(msg)

    ffmpeg_ok = ffmpeg_available()
    if not ffmpeg_ok:
        say(FFMPEG_HELP)

    say(f"Scanning {folder} ...")
    conn = init_db()
    try:
        scan_files(conn, folder)
        rows = conn.execute(
            "SELECT path,type,size_bytes FROM media WHERE processed=0 AND substr(path,1,?)=?",
            (len(folder), folder),
        ).fetchall()
        already = conn.execute(
            "SELECT COUNT(*) FROM media WHERE processed=1 AND substr(path,1,?)=?", (len(folder), folder)
        ).fetchone()[0]
    finally:
        conn.close()

    if already:
        say(f"{already} file(s) were already processed in an earlier run and are left out of the preview.")
    rows = [r for r in rows if os.path.exists(r[0]) and not (skip_cloud_only and is_cloud_only(r[0]))]
    photo_rows = [(p, s) for p, t, s in rows if t == "photo"]
    video_rows = [(p, s) for p, t, s in rows if t == "video" and s > VIDEO_MIN_BYTES] if ffmpeg_ok else []

    say("Choosing sample files (this may download them from OneDrive)...")
    photo_sample, photos_checked = pick_sample(photo_rows, photos, photo_convertible)
    video_sample, videos_checked = pick_sample(video_rows, videos, video_worth_compressing)
    sample = [(p, "photo", s) for p, s in photo_sample] + [(p, "video", s) for p, s in video_sample]
    if not sample:
        say("No files in this folder need compression.")
        return {}

    shutil.rmtree(PREVIEW_DIR, ignore_errors=True)
    results = {
        n: {t: {"files": 0, "skipped": 0, "orig": 0, "new": 0} for t in ("photo", "video")} for n in PRESETS
    }
    steps, step = len(sample) * len(PRESETS), 0

    for i, (path, mtype, size) in enumerate(sample, 1):
        if should_stop():
            break
        rel = os.path.relpath(path, folder)
        say(f"[{i}/{len(sample)}] {rel} ({format_size(size)})")
        for name, preset in PRESETS.items():
            if should_stop():
                break
            out = PREVIEW_DIR / name / target_path(rel, mtype)
            bucket = results[name][mtype]
            try:
                out.parent.mkdir(parents=True, exist_ok=True)
                if not encode(path, mtype, str(out), preset):
                    say(f"  {name}: could not compress")
                elif os.path.getsize(out) > size * (1 - MIN_SAVING):
                    remove_quietly(out)
                    bucket["skipped"] += 1
                    say(f"  {name}: unchanged (saving under {MIN_SAVING:.0%}, not worth it)")
                else:
                    new = os.path.getsize(out)
                    bucket["files"] += 1
                    bucket["orig"] += size
                    bucket["new"] += new
                    say(f"  {name}: {format_size(new)} ({new / size * 100:.0f}% of original)")
            except Exception as e:
                logger.exception("Preview failed for %s", path)
                say(f"  {name}: error ({e})")
                remove_quietly(out)
            step += 1
            progress(step, steps)

    # Scale totals by the share of checked files that qualified for compression.
    photo_hit_rate = len(photo_sample) / photos_checked if photos_checked else 0
    video_hit_rate = len(video_sample) / videos_checked if videos_checked else 0
    photo_total = sum(s for _, s in photo_rows) * photo_hit_rate
    video_total = sum(s for _, s in video_rows) * video_hit_rate
    say(preview_summary(results, len(photo_sample), len(video_sample), photo_total, video_total, should_stop()))
    return results


def preview_summary(results, n_photos, n_videos, photo_total, video_total, stopped=False):
    lines = [
        "",
        "=== Stopped early ===" if stopped else "=== Preview results ===",
        f"Sample: {n_photos} photo(s), {n_videos} video(s). Open the preview folder to compare quality:",
        f"{PREVIEW_DIR}\\<preset name>\\",
    ]
    for name, buckets in results.items():
        lines += ["", name]
        for label, key in (("Photos", "photo"), ("Videos", "video")):
            b = buckets[key]
            if b["files"]:
                lines.append(
                    f"  {label}: {b['files']} compressed, {format_size(b['orig'])} -> {format_size(b['new'])}"
                    f" ({b['new'] / b['orig'] * 100:.0f}% of original)"
                    + (f"; {b['skipped']} unchanged" if b["skipped"] else "")
                )
            elif b["skipped"]:
                lines.append(f"  {label}: nothing to compress ({b['skipped']} unchanged)")
        est = saved_fraction(buckets["photo"]) * photo_total + saved_fraction(buckets["video"]) * video_total
        lines.append(f"  Rough estimate of space saved on the whole folder: ~{format_size(est)}")
    return "\n".join(lines)
