# iPod Transfer

> **Use at your own risk.** This script was entirely vibe-coded.

Export a disk-mode iPod to a PC. The tool reads the classic iTunesDB, matches each track to its file under `iPod_Control/Music`, and copies it into an artist and album folder. It opens the iPod read-only.

## Run on Windows

Install Python 3.11 or newer. In the project folder, run the following commands once to install the tag reader:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Double-click **ipod-transfer.cmd**, enter the iPod drive and destination folder, review the preview, and type **y** to export. Press Enter to accept a displayed default.

From PowerShell, preview the names, track count and disk space:

```powershell
.\ipod-transfer.cmd --source E:/ --destination "F:/ipod music" --preview
```

Start or resume the verified transfer:

```powershell
.\ipod-transfer.cmd --source E:/ --destination "F:/ipod music" --yes
```

You can also run `.\.venv\Scripts\python.exe ipod_transfer.py` with the same arguments. Keep the iPod connected and pause library syncing until the export finishes.

## Files and metadata

- Music uses `Album Artist/Album/01 - Title.ext`. Album artist falls back to the track artist, or Various Artists for compilations. Multi-disc releases include the disc number. Tracks without track numbers use their titles. When title, artist or album is missing from iTunesDB, the tool checks the file's embedded tags. Unknown Artist and Unknown Album fill any remaining gaps.
- Names keep Unicode. Windows-reserved characters and device names are made safe, long components are shortened, and duplicate filenames receive a track ID. The index keeps the full names. These paths are reconstructed from tags. The original pre-sync PC folder layout may be unavailable.
- The audio files are byte-for-byte copies. Their embedded tags, lyrics and artwork travel with them. Device-only fields, such as ratings and play counts, are in `_iPod Metadata/Library.xml`. This iTunes-style property list includes ordered playlists, persistent IDs, original iPod paths and file URLs pointing at the exported tracks. Moving the export folder changes those URLs.
- The same metadata folder includes verified copies of the original `iTunes`, `Artwork` and `Device` directories, including thumbnail files and fields unique to the device. Some artwork and metadata may exist only in these archives. Keep this folder with the music.

## Verification and interruption

Each new file is hashed during copying. The tool reads the destination back and verifies its SHA-256 before giving it the final filename. Re-running with the same paths compares existing files against the source and continues. A different file at an intended path stops the export. Choose a fresh destination for a changed library. A hard power loss can leave a temporary `.ipod-*.part` file.

Transient I/O failures get up to three attempts. If an individual track remains unreadable, the tool reports its path, continues copying the other tracks, and exits with an error. The library XML is written after every track has been verified.

Supports mounted iPods with an uncompressed, little-endian `iPod_Control/iTunes/iTunesDB`. Preview checks that all media files are accounted for. An unavailable track, an unindexed file, an unsupported database or insufficient space produces an error. The export preserves existing media formats and any existing DRM.

Run the regression suite with `.\.venv\Scripts\python.exe -m unittest -v`. Binary layout reference: [libgpod's iTunesDB reader](https://github.com/gtkpod/libgpod/blob/master/src/itdb_itunesdb.c).
