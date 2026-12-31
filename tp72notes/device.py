import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import tp7

FILENAME_TIME = re.compile(r"(\d{4}-\d{2}-\d{2}_\d{6})")
UNSET_CLOCK_YEAR = 1980
ATTEMPTS = 4


@dataclass(frozen=True)
class Recording:
    # shortcut: id is the device path, so a reused filename (possible while the clock is unset) is seen as done; add the file size if that happens.
    id: str
    recorded_at: datetime
    clock_unset: bool = False

    @property
    def is_memo(self) -> bool:
        """Made with the TP-7's memo button, so it's speech however long the pauses are."""
        return self.id.lower().startswith("memo/")


def recorded_at(name: str, now: datetime) -> tuple[datetime, bool]:
    """TP-7 names files YYYY-MM-DD_HHMMSS_NNN; an unset clock shows as 1980, so those fall back to now."""
    match = FILENAME_TIME.search(name)
    parsed = datetime.strptime(match.group(1), "%Y-%m-%d_%H%M%S") if match else None
    return (parsed, False) if parsed and parsed.year > UNSET_CLOCK_YEAR else (now, True)


def matches(path: str, patterns: tuple[str, ...]) -> bool:
    return any(Path(path).full_match(pattern, case_sensitive=False) for pattern in patterns)


def make_recordings(paths: list[str], include: tuple[str, ...], exclude: tuple[str, ...]) -> list[Recording]:
    now = datetime.now()
    return [
        Recording(path, *recorded_at(Path(path).name, now))
        for path in sorted(paths)
        if matches(path, include) and not matches(path, exclude)
    ]


def cache_path(recording: Recording, cache_dir: Path) -> Path:
    return cache_dir / recording.id.replace("/", "_")


def cache_copy(recording: Recording, cache_dir: Path, fetch: Callable[[Path], None]) -> None:
    target = cache_path(recording, cache_dir)
    if target.exists():
        return
    cache_dir.mkdir(parents=True, exist_ok=True)
    # Download under a temporary name so an interrupted transfer isn't mistaken for a cached file.
    partial = target.with_name(target.name + ".part")
    partial.unlink(missing_ok=True)
    fetch(partial)
    partial.rename(target)


def copy_from_directory(
    root: Path, cache_dir: Path, wanted: Callable[[list[str]], list[Recording]]
) -> tuple[list[Recording], list[Recording]]:
    recordings = wanted([str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()])
    for recording in recordings:
        cache_copy(recording, cache_dir, lambda partial: shutil.copyfile(root / recording.id, partial))
    return recordings, []


def copy_from_tp7(
    cache_dir: Path, wanted: Callable[[list[str]], list[Recording]]
) -> tuple[list[Recording], list[Recording]]:
    """Copies the wanted recordings into cache_dir and returns (copied, missed).

    If the TP-7 drops out of MTP mode it is switched back and the copy resumes; only ATTEMPTS failures without a
    single file copied in between give up.
    """
    recordings: list[Recording] = []
    failures = 0
    while True:
        try:
            with tp7.mtp_session() as session:
                files = session.list_files()
                recordings = wanted(list(files))
                for recording in recordings:
                    if not cache_path(recording, cache_dir).exists():
                        cache_copy(recording, cache_dir, lambda partial: session.download(*files[recording.id], partial))
                        failures = 0
            return recordings, []
        except tp7.DeviceError as error:
            failures += 1
            print(f"TP-7: {error} (attempt {failures} of {ATTEMPTS})", flush=True)
            if failures < ATTEMPTS:
                time.sleep(1)
                continue
            copied = [recording for recording in recordings if cache_path(recording, cache_dir).exists()]
            if not copied:
                raise
            return copied, [recording for recording in recordings if recording not in copied]
