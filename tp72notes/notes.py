import os
import subprocess
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .enrich import Details, NewNote

TODO_HEADING = "## Todo"
VOICE_HEADING = "## Voice notes"
NOT_NOTES = {"README.md", "CLAUDE.md", "todo.md"}


@dataclass(frozen=True)
class Entry:
    time: str  # HH:MM
    text: str
    details: Details = Details()


def section_end(lines: list[str], heading_index: int) -> int:
    """Index after the last non-blank line of the section starting at heading_index."""
    next_heading = next(
        (index for index in range(heading_index + 1, len(lines)) if lines[index].startswith(("# ", "## "))),
        len(lines),
    )
    return max(
        (index + 1 for index in range(heading_index, next_heading) if lines[index].strip()),
        default=heading_index + 1,
    )


def insert_into_section(lines: list[str], heading: str, new_lines: list[str], fallback_index: int) -> list[str]:
    if not new_lines:
        return lines
    if heading not in lines:
        padding = [""] if fallback_index > 0 and lines[fallback_index - 1].strip() else []
        trailing = [""] if fallback_index < len(lines) and lines[fallback_index].strip() else []
        return lines[:fallback_index] + padding + [heading] + new_lines + trailing + lines[fallback_index:]
    end = section_end(lines, lines.index(heading))
    return lines[:end] + new_lines + lines[end:]


def link(path: str, titles: dict[str, str], source: str) -> str:
    """A markdown link to the note at path, relative to the note at source."""
    return f"[{titles[path]}]({os.path.relpath(path, os.path.dirname(source))})"


def has_transcript(content: str | None, text: str) -> bool:
    return text in (content or "").split("\n")


def update_note(content: str | None, path: str, day: date, entries: list[Entry], titles: dict[str, str]) -> str:
    """The daily note at path with entries added; titles maps every linkable note path to its title."""
    lines = (content or f"# {day.isoformat()}\n\n{TODO_HEADING}\n").rstrip("\n").split("\n")
    tasks = dict.fromkeys(task for entry in entries for task in entry.details.tasks)
    entry_lines = []
    for entry in entries:
        entry_lines += ["", f"### {entry.time} {entry.details.title}".rstrip(), "", entry.text]
        if entry.details.related:
            entry_lines += ["", "Related: " + ", ".join(link(other, titles, path) for other in entry.details.related)]
    after_title = 1 if lines[0].startswith("# ") else 0
    todo_lines = [f"- [ ] {task}" for task in tasks if f"- [ ] {task}" not in lines]
    lines = insert_into_section(lines, TODO_HEADING, todo_lines, after_title)
    lines = insert_into_section(lines, VOICE_HEADING, entry_lines, len(lines))
    return "\n".join(lines) + "\n"


def stub(note: NewNote, daily_path: str, day: date, times: list[str], titles: dict[str, str]) -> str:
    source = f"[{day.isoformat()}]({os.path.relpath(daily_path, os.path.dirname(note.path))}) – voice note at {', '.join(times)}"
    related = [f"- {source}"] + [f"- {link(path, titles, note.path)}" for path in note.related]
    return "\n\n".join([f"# {note.title}", note.body, "## Related\n" + "\n".join(related)]) + "\n"


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"git {args[0]} failed:\n{result.stderr.strip()}")
    return result.stdout


def refresh_clone(clone: Path, url: str) -> None:
    """Makes the clone match the remote's default branch exactly, dropping anything a failed run left behind."""
    if not (clone / ".git").exists():
        clone.mkdir(parents=True, exist_ok=True)
        git(clone.parent, "clone", "--quiet", url, str(clone))
    git(clone, "fetch", "--quiet", "origin")
    git(clone, "reset", "--quiet", "--hard", "origin/HEAD")
    git(clone, "clean", "--quiet", "-fd")


def linkable_notes(clone: Path, daily_dir: str) -> dict[str, str]:
    """Path -> title for every note worth linking to: not daily notes, tooling or generated files."""
    titles = {}
    for path in git(clone, "ls-files", "-z", "*.md").split("\0"):
        if not path or path in NOT_NOTES or path.startswith((".", "tools/", daily_dir + "/")):
            continue
        lines = (clone / path).read_text(errors="replace").splitlines()
        titles[path] = next((line[2:].strip() for line in lines if line.startswith("# ")), "") or Path(path).stem
    return titles


def commit(clone: Path, message: str) -> None:
    git(clone, "add", "--all")
    # The repo's pre-commit hook syncs new checkboxes into todo.md.
    git(clone, "-c", "core.hooksPath=.githooks", "commit", "--quiet", "-m", message)
