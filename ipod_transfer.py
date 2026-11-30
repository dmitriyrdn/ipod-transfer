"""Export a disk-mode iPod library with readable names and verified copies."""

import argparse
import hashlib
import io
import os
from pathlib import Path
import plistlib
import re
import shutil
import struct
import sys
import tempfile
import time
from datetime import datetime, timedelta

from mutagen import File as audio_tags, MutagenError


TEXT = {1: "Name", 2: "iPod Location", 3: "Album", 4: "Artist", 5: "Genre",
        6: "Kind", 8: "Comments", 9: "Category", 12: "Composer", 13: "Grouping",
        14: "Description", 18: "Subtitle", 19: "Show", 20: "Episode",
        21: "TV Network", 22: "Album Artist", 23: "Sort Artist", 24: "Keywords",
        27: "Sort Name", 28: "Sort Album", 29: "Sort Album Artist",
        30: "Sort Composer", 31: "Sort Show"}
NUMBERS = {16: "Track ID", 36: "Size", 40: "Total Time", 44: "Track Number",
           48: "Track Count", 52: "Year", 56: "Bit Rate", 68: "Start Time",
           72: "Stop Time", 80: "Play Count", 92: "Disc Number", 96: "Disc Count",
           108: "Bookmark", 156: "Skip Count"}
META = "_iPod Metadata"


def u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def record(data, pos, limit, tag, *, counted=False):
    if pos + 12 > limit or data[pos:pos + 4] != tag:
        raise ValueError(f"Expected {tag!r} at database offset {pos}")
    header, size = struct.unpack_from("<II", data, pos + 4)
    end = limit if counted else pos + size
    if header < 12 or not pos + header <= end <= limit:
        raise ValueError(f"Invalid {tag!r} length at offset {pos}")
    return pos + header, end


def fields(data, pos, end, count):
    values = {}
    for _ in range(count):
        body, stop = record(data, pos, end, b"mhod")
        kind = u32(data, pos + 12)
        if kind in TEXT:
            if body + 16 > stop:
                raise ValueError("Truncated database string")
            encoding, length = struct.unpack_from("<II", data, body)
            if body + 16 + length > stop:
                raise ValueError("Invalid database string length")
            value = data[body + 16:body + 16 + length]
            values[TEXT[kind]] = value.decode("utf-8" if encoding == 2 else "utf-16-le").rstrip("\0")
        pos = stop
    return values, pos


def read_library(data):
    pos, end = record(data, 0, len(data), b"mhbd")
    sections = {}
    while pos < end:
        body, stop = record(data, pos, end, b"mhsd")
        sections[u32(data, pos + 12)] = (body, stop)
        pos = stop
    if 1 not in sections:
        raise ValueError("No track list in iTunesDB")
    head, end = sections[1]
    pos, _ = record(data, head, end, b"mhlt", counted=True)
    tracks = []
    for _ in range(u32(data, head + 8)):
        body, stop = record(data, pos, end, b"mhit")
        if body - pos < 156:
            raise ValueError("Unsupported track header")
        track, _ = fields(data, body, stop, u32(data, pos + 12))
        for offset, key in NUMBERS.items():
            if pos + offset + 4 <= body:
                track[key] = u32(data, pos + offset)
        track.update({"Rating": data[pos + 31], "Compilation": bool(data[pos + 30]),
                      "Sample Rate": u32(data, pos + 60) >> 16,
                      "BPM": struct.unpack_from("<H", data, pos + 122)[0],
                      "Persistent ID": f"{struct.unpack_from('<Q', data, pos + 112)[0]:016X}"})
        for offset, key in [(32, "Date Modified"), (88, "Play Date UTC"),
                            (104, "Date Added"), (160, "Skip Date")]:
            if pos + offset + 4 <= body and (stamp := u32(data, pos + offset)):
                track[key] = datetime(1904, 1, 1) + timedelta(seconds=stamp)
        tracks.append(track)
        pos = stop
    if pos != end:
        raise ValueError("Track count does not match track list")
    playlists = []
    section = sections.get(3) or sections.get(2)
    if section:
        head, end = section
        pos, _ = record(data, head, end, b"mhlp", counted=True)
        for _ in range(u32(data, head + 8)):
            body, stop = record(data, pos, end, b"mhyp")
            info, child = fields(data, body, stop, u32(data, pos + 12))
            items = []
            for index in range(u32(data, pos + 16)):
                payload, nxt = record(data, child, stop, b"mhip")
                order = index
                # Older databases place the position MHOD just after the MHIP.
                bound = stop if payload == nxt else nxt
                for _ in range(u32(data, child + 12)):
                    content, payload_end = record(data, payload, bound, b"mhod")
                    if u32(data, payload + 12) == 100 and content + 4 <= payload_end:
                        order = u32(data, content)
                    payload = payload_end
                items.append((order, index, {"Track ID": u32(data, child + 24)}))
                child = max(nxt, payload)
            playlists.append({"Name": info.get("Name", "Playlist"),
                              "Master": bool(data[pos + 20]),
                              "Playlist Items": [item for _, _, item in sorted(items)]})
            pos = stop
    return tracks, playlists


def component(value, fallback):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value or "").strip().rstrip(". ")
    value = value.encode("utf-16-le")[:220].decode("utf-16-le", "ignore").rstrip(". ") or fallback
    if re.match(r"^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])(?:\.|$)", value, re.I):
        value = "_" + value
    return value


def safe_path(root, relative):
    candidate = root / relative
    if not candidate.resolve().is_relative_to(root):
        raise ValueError(f"Path escapes {root}: {relative}")
    return candidate


def plan(root, destination, tracks):
    music = root / "iPod_Control" / "Music"
    sources = {p.relative_to(root).as_posix().casefold(): p for p in music.rglob("*") if p.is_file()}
    used = set()
    ids = set()
    jobs = []
    for track in tracks:
        location = track.get("iPod Location", "").lstrip(":").replace(":", "/").casefold()
        if location not in sources:
            raise ValueError(f"Missing iPod file for track {track['Track ID']}: {location}")
        source = safe_path(root, sources[location].relative_to(root))
        if not source.resolve().is_relative_to(music.resolve()):
            raise ValueError(f"Media path escapes Music: {source}")
        required = {"Name": "title", "Artist": "artist", "Album": "album"}
        if any(not track.get(key) for key in required):
            try:
                tags = audio_tags(source, easy=True) or {}
            except MutagenError:
                tags = {}
            for key, tag in required.items():
                if not track.get(key) and tags.get(tag):
                    track[key] = " / ".join(str(s) for s in tags[tag] if str(s).strip())
        artist = track.get("Album Artist") or ("Various Artists" if track["Compilation"] else track.get("Artist"))
        folder = Path(component(artist, "Unknown Artist"), component(track.get("Album"), "Unknown Album"))
        if folder.parts[0].casefold() == META.casefold():
            folder = Path("_" + folder.parts[0], folder.parts[1])
        title = component(track.get("Name"), f"Untitled - {track['Track ID']}")
        disc, number = track.get("Disc Number", 0), track.get("Track Number", 0)
        prefix = f"{disc}-" if disc and (disc > 1 or track.get("Disc Count", 0) > 1) else ""
        if number:
            prefix += f"{number:02d} - "
        stem, ext = prefix + title, source.suffix.lower()
        relative = folder / (stem + ext)
        if track["Track ID"] in ids:
            raise ValueError("Duplicate library track ID")
        ids.add(track["Track ID"])
        while relative.as_posix().casefold() in used:
            stem += f" [{track['Track ID']}]"
            relative = folder / (stem + ext)
        used.add(relative.as_posix().casefold())
        output = safe_path(destination, relative)
        track["Location"] = output.as_uri()
        track["Track Type"] = "File"
        jobs.append((source, output))
    unmapped = set(sources) - {t["iPod Location"].lstrip(":").replace(":", "/").casefold() for t in tracks}
    if unmapped:
        raise ValueError(f"{len(unmapped)} files have no database entry, including {min(unmapped)}")
    return jobs


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def verified_copy(stream, target):
    if target.exists():
        if hashlib.file_digest(stream, "sha256").digest() != digest(target):
            raise ValueError(f"Destination already contains different data: {target}")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".ipod-", suffix=".part", delete=False) as tmp:
        staging = Path(tmp.name)
    try:
        checksum = hashlib.sha256()
        with staging.open("wb") as out:
            while chunk := stream.read(1024 * 1024):
                checksum.update(chunk)
                out.write(chunk)
        if checksum.digest() != digest(staging):
            raise OSError(f"Copy verification failed: {target}")
        if os.name == "nt":
            os.rename(staging, target)  # On Windows this fails if target exists.
        else:
            os.link(staging, target)
    finally:
        staging.unlink(missing_ok=True)


def copy_file(source, target):
    for attempt in range(1, 4):
        try:
            with source.open("rb") as stream:
                verified_copy(stream, target)
            return
        except OSError as exc:
            if attempt == 3 or not source.is_file():
                raise OSError(f"{source} -> {target}: {exc}") from exc
            print(f"Retrying {source.name} after I/O error: {exc}", file=sys.stderr, flush=True)
            time.sleep(attempt)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", help="mounted iPod root")
    parser.add_argument("--destination", help="PC library folder")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="inspect library and exit")
    mode.add_argument("--yes", action="store_true", help="export without confirmation")
    args = parser.parse_args(argv)
    drive = args.source or input("iPod drive [E:/]: ").strip() or "E:/"
    if re.fullmatch(r"[A-Za-z]:", drive):
        drive += "/"
    root = Path(drive).resolve()
    dest = Path(args.destination or input("Music folder [F:/ipod music]: ").strip() or "F:/ipod music").resolve()
    if dest.is_relative_to(root) or root.is_relative_to(dest):
        raise ValueError("Choose a destination outside the iPod")
    control = safe_path(root, "iPod_Control")
    db = safe_path(root, "iPod_Control/iTunes/iTunesDB")
    data = db.read_bytes()
    tracks, playlists = read_library(data)
    jobs = plan(root, dest, tracks)
    archive = []
    for subdir in ("iTunes", "Artwork", "Device"):
        for source in sorted((control / subdir).rglob("*")):
            if source.is_file():
                archive.append((safe_path(root, source.relative_to(root)),
                                safe_path(dest, Path(META) / source.relative_to(control))))
    library = {"Major Version": 1, "Minor Version": 1, "Tracks": {str(t["Track ID"]): t for t in tracks},
               "Playlists": playlists}
    # Binary-only fields and artwork are retained in the original databases alongside the XML.
    xml = plistlib.dumps(library, sort_keys=False)
    index = safe_path(dest, Path(META) / "Library.xml")
    remaining = sum(s.stat().st_size for s, d in jobs + archive if not d.exists())
    ancestor = next(p for p in (dest, *dest.parents) if p.exists())
    print(f"{len(tracks):,} tracks, {len(playlists)} playlists. Destination: {dest}")
    print(f"New files require {remaining / 2**30:.2f} GiB. Free: {shutil.disk_usage(ancestor).free / 2**30:.2f} GiB.")
    for _, output in jobs[:3]:
        print(f"  {output.relative_to(dest)}")
    if args.preview or (not args.yes and input("Export and verify this library? [y/N] ").strip().lower() not in ("y", "yes")):
        return
    if shutil.disk_usage(ancestor).free < remaining + len(xml):
        raise OSError("Insufficient destination space")
    for source, output in archive:
        copy_file(source, output)
    if digest(safe_path(dest, Path(META) / "iTunes/iTunesDB")) != hashlib.sha256(data).digest():
        raise ValueError("iTunesDB changed during export. Try again with syncing paused.")
    failed = []
    for i, (source, output) in enumerate(jobs, 1):
        try:
            copy_file(source, output)
        except OSError as exc:
            if not db.is_file() or not dest.is_dir() or not shutil.disk_usage(dest).free:
                raise
            print(f"Failed: {exc}", file=sys.stderr, flush=True)
            failed.append(source)
        if i == 1 or i % 100 == 0 or i == len(jobs):
            print(f"Verified {i - len(failed):,}/{len(jobs):,} tracks", flush=True)
    if failed:
        raise OSError(f"{len(failed)} tracks failed, including {failed[0]}. Re-run to retry.")
    verified_copy(io.BytesIO(xml), index)
    print(f"Library metadata: {index}")


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    try:
        main()
    except (OSError, ValueError, KeyError, struct.error) as exc:
        sys.exit(f"Export stopped: {exc}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("Export cancelled. Run again to verify and resume.")
