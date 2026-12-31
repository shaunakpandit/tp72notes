import ctypes
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from tp72notes import __main__, device, enrich, notes, state, tp7
from tp72notes.classify import Verdict, by_speech, by_transcript
from tp72notes.config import Config
from tp72notes.enrich import Details, NewNote
from tp72notes.notes import Entry
from tp72notes.todos import extract_todos


def update_note(content, day, entries, tasks=(), titles=None):
    entries = [Entry(time, text) for time, text in entries]
    if tasks:
        entries.append(Entry("23:59", "tasks", Details(tasks=list(tasks))))
    return notes.update_note(content, f"daily/{day}.md", day, entries, titles or {})

EXISTING = """# 2026-11-06

## Todo


## Glance configuration

I want glance reconfigured
"""


class TodoTest(unittest.TestCase):
    def test_extracts_todo_sentences(self):
        text = "Had a good day. Todo, buy milk. To do: call mum! Nothing else. todo fix the bike"
        self.assertEqual(extract_todos(text), ["buy milk", "call mum", "fix the bike"])

    def test_ignores_todo_mid_sentence(self):
        self.assertEqual(extract_todos("I have a lot todo today. Toddler is fine."), [])


class NoteTest(unittest.TestCase):
    def test_creates_new_note_with_task_and_links(self):
        details = Details("Milk", ["Buy milk"], ["dev/gowifi.md", "daily2/x.md"])
        titles = {"dev/gowifi.md": "GoWifi", "daily2/x.md": "X"}
        day = date(2026, 11, 14)
        result = notes.update_note(None, "daily/2026-11-14.md", day, [Entry("09:30", "Todo buy milk.", details)], titles)
        self.assertEqual(
            result,
            "# 2026-11-14\n\n## Todo\n- [ ] Buy milk\n\n## Voice notes\n\n### 09:30 Milk\n\nTodo buy milk.\n"
            "\nRelated: [GoWifi](../dev/gowifi.md), [X](../daily2/x.md)\n",
        )

    def test_keeps_what_was_already_in_the_note(self):
        result = update_note(EXISTING, date(2026, 11, 6), [("10:00", "Some thought.")])
        self.assertEqual(result, EXISTING + "\n## Voice notes\n\n### 10:00\n\nSome thought.\n")

    def test_adds_tasks_to_existing_todo_section(self):
        result = update_note(EXISTING, date(2026, 11, 6), [], ["call mum"])
        self.assertTrue(result.startswith("# 2026-11-06\n\n## Todo\n- [ ] call mum\n\n\n## Glance configuration\n"))

    def test_appends_to_existing_voice_section(self):
        first = update_note(None, date(2026, 11, 14), [("09:30", "First.")])
        second = update_note(first, date(2026, 11, 14), [("12:00", "Second.")])
        self.assertTrue(second.endswith("### 09:30\n\nFirst.\n\n### 12:00\n\nSecond.\n"))

    def test_adds_todo_heading_after_title_when_missing(self):
        result = update_note("# 2026-11-01\n\nprose\n", date(2026, 11, 1), [], ["x"])
        self.assertTrue(result.startswith("# 2026-11-01\n\n## Todo\n- [ ] x\n\nprose\n"))

    def test_stub_links_back_to_the_voice_note(self):
        note = NewNote("dev/plantwatch.md", "Plant watch", "Waters plants.", [0], ["dev/gowifi.md"])
        self.assertEqual(
            notes.stub(note, "daily/2026-11-14.md", date(2026, 11, 14), ["09:30"], {"dev/gowifi.md": "GoWifi"}),
            "# Plant watch\n\nWaters plants.\n\n## Related\n"
            "- [2026-11-14](../daily/2026-11-14.md) – voice note at 09:30\n- [GoWifi](gowifi.md)\n",
        )


class EnrichTest(unittest.TestCase):
    KNOWN = {"dev/gowifi.md": "GoWifi", "notes/music.md": "Music"}

    def parse(self, recordings=(), new_notes=()):
        return enrich.parse(json.dumps({"recordings": list(recordings), "new_notes": list(new_notes)}), 2, self.KNOWN)

    def new_note(self, **changes):
        return {"path": "dev/plantwatch.md", "title": "Plant watch", "body": "x", "sources": [1], "related": []} | changes

    def test_drops_links_to_notes_that_do_not_exist(self):
        details, _ = self.parse([{"index": 0, "title": "A", "tasks": ["one\n- [ ] two"], "related": ["dev/gowifi.md", "dev/made-up.md"]}])
        self.assertEqual(details, [Details("A", ["one - [ ] two"], ["dev/gowifi.md"]), Details()])

    def test_new_note_is_linked_from_its_recording_and_has_no_checkboxes(self):
        details, new_notes = self.parse(new_notes=[self.new_note(body="Idea.\n- [ ] check sensors", sources=[1, 9])])
        self.assertEqual((new_notes[0].body, new_notes[0].sources), ("Idea.\n- check sensors", [1]))
        self.assertEqual((details[0].related, details[1].related), ([], ["dev/plantwatch.md"]))

    def test_new_notes_cannot_overwrite_or_leave_the_note_folders(self):
        for path in ("dev/gowifi.md", "../evil.md", "/etc/x.md", "newfolder/x.md", ".githooks/x.md", "dev/../x.md", "x.md", "dev/a.sh"):
            with self.subTest(path):
                self.assertEqual(self.parse(new_notes=[self.new_note(path=path)])[1], [])

    def test_falls_back_to_spoken_todos_when_the_model_is_unreachable(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "key"
            key.write_text("k")
            config = replace(Config(), openrouter_key_file=key, cache_dir=Path(directory))
            with patch("tp72notes.openrouter.ask", side_effect=OSError("offline")):
                details, new_notes = enrich.enrich(config, "2026-11-14", [("09:30", "Todo, buy milk.")], {})
        self.assertEqual((details, new_notes), ([Details(tasks=["buy milk"])], []))


class ClassifyTest(unittest.TestCase):
    def test_only_recordings_without_speech_are_music_outright(self):
        self.assertEqual(by_speech(0.2, 60, Config()), Verdict.MUSIC)
        self.assertEqual(by_speech(8, 60, Config()), Verdict.BORDERLINE)
        self.assertEqual(by_speech(48, 60, Config()), Verdict.SPEECH)
        self.assertEqual(by_speech(0, 0, Config()), Verdict.MUSIC)

    def test_unclear_recordings_are_kept_unless_the_model_says_music(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "key"
            config = replace(Config(), openrouter_key_file=key)
            self.assertEqual(by_transcript("Some thought.", config), Verdict.SPEECH)
            key.write_text("k")
            with patch("tp72notes.openrouter.ask", side_effect=OSError("offline")):
                self.assertEqual(by_transcript("Some thought.", config), Verdict.SPEECH)
            with patch("tp72notes.openrouter.ask", return_value="MUSIC"):
                self.assertEqual(by_transcript("La la la.", config), Verdict.MUSIC)


class FilesTest(unittest.TestCase):
    def test_state_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested/state.json"
            self.assertEqual(state.load(path), {})
            state.save(path, {"a": {"verdict": "music"}})
            self.assertEqual(state.load(path), {"a": {"verdict": "music"}})

    def test_picks_recordings_with_globs(self):
        paths = ["memo.WAV", "tracks/song.wav", "notes/a.wav", "readme.txt"]
        recordings = device.make_recordings(paths, ("**/*.wav",), ("tracks/**",))
        self.assertEqual([recording.id for recording in recordings], ["memo.WAV", "notes/a.wav"])

    def test_dates_from_filename_with_unset_clock_fallback(self):
        names = ["recordings/1980-01-01_000000_000.wav", "recordings/2026-11-14_190821_000.wav"]
        unset, dated = device.make_recordings(names, ("**/*.wav",), ())
        self.assertTrue(unset.clock_unset)
        self.assertEqual(unset.recorded_at.date(), datetime.now().date())
        self.assertEqual((dated.recorded_at, dated.clock_unset), (datetime(2026, 11, 14, 19, 8, 21), False))


class SwitchTest(unittest.TestCase):
    """Bytes from the exchange captured on a real TP-7: github.com/totocaster/tp7 docs/tp7-handshake.md."""

    def test_requests_match_the_captured_ones(self):
        self.assertEqual(tp7.te_request(0x19, 1, tp7.GREET).hex(), "f00020761940600101f7")
        self.assertEqual(tp7.te_request(0x19, 5, tp7.MODE, tp7.MTP_PAYLOAD).hex(), "f00020761940600504000103f7")

    def test_reads_a_reply_through_clock_bytes_and_other_messages(self):
        reading, writing = os.pipe()
        self.addCleanup(os.close, reading)
        self.addCleanup(os.close, writing)
        os.write(writing, bytes.fromhex("903c40" "f07e19060200f7" "f8f00020fe761940200504f800f7"))
        self.assertEqual(tp7.read_sysex(reading, bytes.fromhex("f0002076")).hex(), "f000207619402005" "0400")


class ListFilesTest(unittest.TestCase):
    def test_does_not_read_entries_after_libmtp_frees_them(self):
        entries = [tp7.MtpFile(item_id=index, filename=b"%d.wav" % index, filesize=1, filetype=1) for index in range(3)]
        for entry, following in zip(entries, entries[1:]):
            entry.next = ctypes.pointer(following)

        class Library:
            LIBMTP_Clear_Errorstack = LIBMTP_Get_Errorstack = staticmethod(lambda handle: None)
            LIBMTP_Get_Files_And_Folders = staticmethod(lambda *_: ctypes.pointer(entries[0]))
            # What freeing may do: other data takes the entry's place. Zeroes end the list early instead of crashing.
            LIBMTP_destroy_file_t = staticmethod(lambda entry: ctypes.memset(entry, 0, ctypes.sizeof(tp7.MtpFile)))

        files = tp7.Session(Library(), None).list_folder(1, tp7.ROOT, "")
        self.assertEqual(list(files), ["0.wav", "1.wav", "2.wav"])


class CopyTest(unittest.TestCase):
    def copy(self, files_per_session):
        """Runs copy_from_tp7 with sessions that drop out after copying the given number of files."""
        limits = iter(files_per_session)

        class Session:
            def __init__(self):
                self.left = next(limits)

            def list_files(self):
                return {f"memo/2026-11-14_19000{index}_000.wav": (index, 1) for index in range(3)}

            def download(self, item_id, size, target):
                if self.left == 0:
                    target.write_bytes(b"")
                    raise tp7.DeviceError("dropped")
                self.left -= 1
                target.write_bytes(b"x")

        @contextmanager
        def session():
            yield Session()

        with tempfile.TemporaryDirectory() as directory, patch("tp72notes.tp7.mtp_session", session), patch("time.sleep"):
            copied, missed = device.copy_from_tp7(Path(directory), lambda paths: device.make_recordings(paths, ("**/*",), ()))
            self.assertEqual({path.read_bytes() for path in Path(directory).glob("*.wav")}, {b"x"} if copied else set())
        return len(copied), len(missed)

    def test_resumes_after_the_tp7_leaves_mtp_mode(self):
        self.assertEqual(self.copy([1, 0, 1, 0, 0, 1]), (3, 0))

    def test_keeps_what_was_copied_when_it_gives_up(self):
        self.assertEqual(self.copy([2, 0, 0, 0]), (2, 1))

    def test_fails_when_nothing_could_be_copied(self):
        with self.assertRaises(tp7.DeviceError):
            self.copy([0, 0, 0, 0])


class PublishTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        identity = {f"GIT_{who}_{what}": "test" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}
        environment = patch.dict(os.environ, identity | {"GIT_CONFIG_GLOBAL": os.devnull})
        environment.start()
        self.addCleanup(environment.stop)
        self.other = root / "other"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "notes", root / "remote.git"], check=True)
        subprocess.run(["git", "clone", "-q", root / "remote.git", self.other], check=True, capture_output=True)
        self.push_from_elsewhere("dev/gowifi.md", "# GoWifi\n")
        self.config = replace(Config(), notes_url=str(root / "remote.git"), cache_dir=root / "cache", openrouter_key_file=root / "none")
        self.transcribed = [(device.Recording("memo/a.wav", datetime(2026, 11, 14, 9, 30)), "Todo buy milk.")]

    def push_from_elsewhere(self, path, content):
        (self.other / path).parent.mkdir(exist_ok=True)
        (self.other / path).write_text(content)
        for arguments in (["add", "-A"], ["commit", "-qm", path], ["push", "-q", "origin", "HEAD"]):
            subprocess.run(["git", "-C", self.other, *arguments], check=True)

    def pushed(self, path):
        return notes.git(Path(self.config.notes_url), "show", f"notes:{path}")

    def test_publishing_twice_adds_the_transcript_once(self):
        for _ in range(2):
            __main__.publish(self.config, self.transcribed, dry_run=False)
        self.assertEqual(self.pushed("daily/2026-11-14.md").count("Todo buy milk."), 1)

    def test_keeps_both_changes_when_someone_pushes_in_between(self):
        commit, pushes = notes.commit, iter(["# 2026-11-14\n\nwritten by hand\n"])

        def commit_after_other_push(clone, message):
            commit(clone, message)
            for content in pushes:
                self.push_from_elsewhere("daily/2026-11-14.md", content)

        with patch("tp72notes.notes.commit", commit_after_other_push):
            __main__.publish(self.config, self.transcribed, dry_run=False)
        note = self.pushed("daily/2026-11-14.md")
        self.assertIn("written by hand", note)
        self.assertIn("Todo buy milk.", note)

    def test_dry_run_pushes_nothing(self):
        __main__.publish(self.config, self.transcribed, dry_run=True)
        self.assertEqual(notes.git(Path(self.config.notes_url), "ls-tree", "-r", "--name-only", "notes"), "dev/gowifi.md\n")


if __name__ == "__main__":
    unittest.main()
