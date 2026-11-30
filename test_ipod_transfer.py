import io
from contextlib import redirect_stdout
from pathlib import Path
import plistlib
import struct
import tempfile
import unittest
from unittest.mock import patch

from ipod_transfer import META, component, copy_file, main, plan, read_library, verified_copy


def block(tag, length, payload=b"", *, count=None, numbers=None):
    header = bytearray(length)
    header[:4] = tag
    struct.pack_into("<II", header, 4, length, length + len(payload) if count is None else count)
    for offset, number in (numbers or {}).items():
        struct.pack_into("<I", header, offset, number)
    return bytes(header) + payload


def string(kind, value):
    raw = value.encode("utf-16-le")
    return block(b"mhod", 24, struct.pack("<IIII", 1, len(raw), 0, 0) + raw, numbers={12: kind})


def library():
    tracks = []
    for track_id, filename in [(10, "ABCD"), (11, "WXYZ")]:
        values = {1: "Été / 東京", 2: f":iPod_Control:Music:F00:{filename}.mp3",
                  3: "CON", 4: "Soloist", 22: "Ensemble"}
        tracks.append(block(b"mhit", 244, b"".join(string(k, v) for k, v in values.items()),
                            numbers={12: len(values), 16: track_id, 44: 1, 80: 42, 92: 1, 96: 2}))
    songs = block(b"mhlt", 92, b"".join(tracks), count=2)
    members = []
    for order, track_id in [(1, 10), (0, 11)]:
        position = block(b"mhod", 24, struct.pack("<I", order), numbers={12: 100})
        members.append(block(b"mhip", 76, position, numbers={12: 1, 24: track_id}))
    playlist = block(b"mhyp", 184, string(1, "In reverse") + b"".join(members), numbers={12: 1, 16: 2})
    sections = (block(b"mhsd", 96, songs, numbers={12: 1})
                + block(b"mhsd", 96, block(b"mhlp", 92, playlist, count=1), numbers={12: 3}))
    return block(b"mhbd", 244, sections)


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "device"
        self.dest = self.root.parent / "export"
        self.control = self.root / "iPod_Control"
        self.music = self.control / "Music/F00"
        self.music.mkdir(parents=True)
        (self.control / "iTunes").mkdir()
        (self.control / "iTunes/iTunesDB").write_bytes(library())
        for name in ("ABCD", "WXYZ"):
            (self.music / f"{name}.mp3").write_bytes(name.encode())
        self.args = ["--source", str(self.root), "--destination", str(self.dest)]

    def test_interactive_export_and_resume(self):
        with patch("builtins.input", side_effect=[str(self.root), str(self.dest), "y"]):
            main([])
        main(self.args + ["--yes"])
        index = plistlib.loads((self.dest / META / "Library.xml").read_bytes())
        self.assertEqual(index["Tracks"]["10"]["Play Count"], 42)
        self.assertEqual(index["Playlists"][0]["Playlist Items"], [{"Track ID": 11}, {"Track ID": 10}])
        album = self.dest / "Ensemble/_CON"
        expected = album / "1-01 - Été _ 東京.mp3"
        self.assertEqual(expected.read_bytes(), b"ABCD")
        self.assertEqual(index["Tracks"]["10"]["Location"], expected.as_uri())
        self.assertEqual((album / "1-01 - Été _ 東京 [11].mp3").read_bytes(), b"WXYZ")
        self.assertEqual((self.dest / META / "iTunes/iTunesDB").read_bytes(), library())
        expected.write_bytes(b"mine")
        with self.assertRaisesRegex(ValueError, "different data"):
            main(self.args + ["--yes"])
        self.assertEqual(expected.read_bytes(), b"mine")

    def test_preview_and_decline(self):
        main(self.args + ["--preview"])
        with patch("builtins.input", return_value=""):
            main(self.args)
        self.assertFalse(self.dest.exists())

    def test_embedded_tags_fill_only_missing_fields(self):
        tracks, _ = read_library(library())
        del tracks[0]["Album"]
        with patch("ipod_transfer.audio_tags", return_value={"album": ["Recovered"], "title": ["Other"]}):
            jobs = plan(self.root, self.dest, tracks)
        self.assertEqual(jobs[0][1].parent.name, "Recovered")
        self.assertEqual(tracks[0]["Name"], "Été / 東京")

    def test_incomplete_or_unsafe_library(self):
        with self.assertRaises(ValueError):
            read_library(library()[:-1])
        tracks, _ = read_library(library())
        with self.assertRaisesRegex(ValueError, "no database entry"):
            plan(self.root, self.dest, tracks[:1])
        tracks[0]["iPod Location"] = ":..:private.mp3"
        with self.assertRaisesRegex(ValueError, "Missing iPod file"):
            plan(self.root, self.dest, tracks)
        with self.assertRaisesRegex(ValueError, "outside the iPod"):
            main(["--source", str(self.root), "--destination", str(self.music), "--yes"])
        self.assertEqual(component("..", "Unknown"), "Unknown")

    def test_read_failure_leaves_no_partial_song(self):
        class BrokenStream(io.BytesIO):
            def read(self, size):
                if self.tell():
                    raise OSError("device disconnected")
                return super().read(size)

        with self.assertRaisesRegex(OSError, "disconnected"):
            verified_copy(BrokenStream(b"partial"), self.dest / "song.mp3")
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_transient_read_failure_reopens_source(self):
        calls = []
        def transient(stream, target):
            calls.append(stream.read(1))
            if len(calls) == 1:
                raise OSError("device busy")
        with patch("ipod_transfer.verified_copy", side_effect=transient), patch("ipod_transfer.time.sleep"):
            copy_file(self.music / "ABCD.mp3", self.dest / "copy.mp3")
        self.assertEqual(calls, [b"A", b"A"])


if __name__ == "__main__":
    unittest.main()
