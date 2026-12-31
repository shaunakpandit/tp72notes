import argparse
import faulthandler
import sys
import traceback
from functools import partial
from itertools import groupby
from pathlib import Path

from . import device, notes, state, tp7
from .classify import Verdict
from .config import Config, load
from .enrich import enrich
from .transcribe import UnreadableAudio, load_model, transcribe

PUSH_ATTEMPTS = 3

Transcribed = list[tuple[device.Recording, str]]


def write_day(config: Config, recordings: Transcribed) -> None:
    """Adds one day's transcripts, and any notes they call for, to the clone."""
    day = recordings[0][0].recorded_at.date()
    daily_path = f"{config.daily_dir}/{day.isoformat()}.md"
    daily = config.clone / daily_path
    content = daily.read_text() if daily.exists() else None
    # Already there if a run pushed but was killed before it saved its state.
    fresh = [
        (recording.recorded_at.strftime("%H:%M"), text)
        for recording, text in recordings
        if not notes.has_transcript(content, text)
    ]
    if not fresh:
        return
    titles = notes.linkable_notes(config.clone, config.daily_dir)
    details, new_notes = enrich(config, day.isoformat(), fresh, titles)
    titles |= {note.path: note.title for note in new_notes}
    for note in new_notes:
        path = config.clone / note.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(notes.stub(note, daily_path, day, [fresh[index][0] for index in note.sources], titles))
    entries = [notes.Entry(time, text, detail) for (time, text), detail in zip(fresh, details, strict=True)]
    daily.parent.mkdir(parents=True, exist_ok=True)
    daily.write_text(notes.update_note(content, daily_path, day, entries, titles))


def publish(config: Config, transcribed: Transcribed, dry_run: bool) -> None:
    by_time = sorted(transcribed, key=lambda pair: pair[0].recorded_at)
    days = [list(group) for _, group in groupby(by_time, key=lambda pair: pair[0].recorded_at.date())]
    for attempt in range(1, PUSH_ATTEMPTS + 1):
        notes.refresh_clone(config.clone, config.notes_url)
        for recordings in days:
            write_day(config, recordings)
        if not notes.git(config.clone, "status", "--porcelain"):
            return
        if dry_run:
            notes.git(config.clone, "add", "--all")
            print(notes.git(config.clone, "diff", "--cached"))
            return
        names = ", ".join(recordings[0][0].recorded_at.date().isoformat() for recordings in days)
        notes.commit(config.clone, f"voice notes: {names}")
        try:
            notes.git(config.clone, "push", "--quiet", "origin", "HEAD")
            return
        except RuntimeError as error:  # most likely someone pushed in between: redo it on top of theirs
            if attempt == PUSH_ATTEMPTS:
                raise
            print(error)


def run(config: Config, device_path: Path | None, force: set[str], dry_run: bool) -> bool:
    """Returns whether everything on the device was handled."""
    processed = state.load(config.state_path)

    def wanted(paths: list[str]) -> list[device.Recording]:
        recordings = device.make_recordings(paths, config.include, config.exclude)
        return [recording for recording in recordings if recording.id not in processed or recording.id in force]

    copy = partial(device.copy_from_directory, device_path) if device_path else device.copy_from_tp7
    # Everything is copied before the slow part, so the TP-7 can be unplugged once this line is printed.
    recordings, missed = copy(config.cache_dir, wanted)
    print(f"{len(recordings)} new recordings copied", flush=True)

    transcribed, outcomes, unreadable = [], {}, 0
    for recording in recordings:
        try:
            result = transcribe(
                device.cache_path(recording, config.cache_dir), config, force=recording.is_memo or recording.id in force
            )
        except UnreadableAudio as error:
            print(f"unreadable, trying again next time: {recording.id}: {error}", flush=True)
            unreadable += 1
            continue
        undated = " (TP-7 clock not set, dated today)" if recording.clock_unset else ""
        print(f"{result.verdict.value:6} {result.speech_ratio:.2f} {recording.id}{undated}", flush=True)
        outcomes[recording.id] = {"verdict": result.verdict.value, "date": recording.recorded_at.date().isoformat()}
        if result.text:
            transcribed.append((recording, result.text))

    load_model.cache_clear()  # over 1 GB, and --until-unplugged can keep this process around for days
    if transcribed:
        publish(config, transcribed, dry_run)
    if not dry_run:
        state.save(config.state_path, processed | outcomes)
        # The originals stay on the TP-7.
        for recording in recordings:
            device.cache_path(recording, config.cache_dir).unlink()
    skipped = sum(outcome["verdict"] == Verdict.MUSIC.value for outcome in outcomes.values())
    print(f"done: {len(transcribed)} transcribed, {skipped} skipped as music, {len(missed) + unreadable} left for next time")
    return not missed


def main() -> None:
    faulthandler.enable()  # a crash inside libmtp then says which call it was in
    parser = argparse.ArgumentParser(prog="tp72notes", description="Turn TP-7 voice notes into linked daily notes.")
    parser.add_argument("--list", action="store_true", help="switch the TP-7 to MTP mode, list its files and stop")
    parser.add_argument("--dry-run", action="store_true", help="print the change to the notes; don't push or record state")
    parser.add_argument("--device-path", type=Path, help="read recordings from this directory instead of the TP-7")
    parser.add_argument("--force", action="append", default=[], metavar="ID", help="reprocess ID and treat it as speech")
    parser.add_argument("--config", type=Path, help="config file path")
    parser.add_argument(
        "--until-unplugged",
        action="store_true",
        help="afterwards, wait for the TP-7 to be unplugged (for the plug-in service: the TP-7 reconnects by itself when"
        " it leaves MTP mode, which would otherwise start another run)",
    )
    args = parser.parse_args()
    if args.list:
        try:
            with tp7.mtp_session() as session:
                files = session.list_files()
        except tp7.DeviceError as error:
            sys.exit(f"failed: {error}")
        for path, (_, size) in sorted(files.items()):
            print(f"{size / 1e6:9.1f} MB  {path}")
        return
    try:
        complete = run(load(args.config) if args.config else load(), args.device_path, set(args.force), args.dry_run)
    except (tp7.DeviceError, RuntimeError) as error:
        print(f"failed: {error}", file=sys.stderr, flush=True)
        complete = False
    except Exception:  # reported now rather than when the TP-7 is unplugged
        traceback.print_exc()
        complete = False
    finally:
        if args.until_unplugged:
            tp7.wait_until_unplugged()
    sys.exit(0 if complete else 1)


if __name__ == "__main__":
    main()
