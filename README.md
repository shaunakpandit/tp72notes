# TP-7 to notes

Record voice notes on a Teenage Engineering TP-7 through the day, plug it into thoth, and they turn up in the notes repo:

- **Transcripts** in that day's `daily/YYYY-MM-DD.md` under `## Voice notes`, word for word, transcribed locally. Days you didn't plug in are backfilled.
- **Tasks** you mention become checkboxes under `## Todo`; the notes repo's hook collects them into `todo.md`.
- **Links** to existing notes on the same subject.
- **New notes** for ideas that deserve their own, filed by the conventions in the notes repo's `CLAUDE.md` and linked both ways.

It works whichever USB mode the TP-7 is in, and never deletes anything from it.

## Setup on NixOS

```nix
imports = [ tp72notes.nixosModules.default ];
services.tp72notes = { enable = true; user = "hugh"; };
```

The user needs an SSH key without a passphrase that can push to the notes repo, and an [OpenRouter](https://openrouter.ai) key in `~/.config/openrouter/api_key`. Without the key you still get transcripts, and sentences starting with "todo" become tasks.

Watch a run with `journalctl -fu tp72notes`. Once it prints "copied" the TP-7 can be unplugged. Leave it unplugged for 20 seconds before plugging it in again, or the reconnect is taken for a USB mode change.

## By hand

```sh
tp72notes --list        # what's on the TP-7; a quick check that switching modes works
tp72notes --dry-run     # print the change to the notes without pushing it
tp72notes --force ID    # redo a recording that was skipped as music, e.g. recordings/2026-11-14_190821_000.wav
```

Optional `~/.config/tp72notes/config.toml`; every key is in [config.py](tp72notes/config.py):

```toml
model = "large-v3-turbo"        # faster-whisper model
exclude = []                    # e.g. ["recordings/1980-*"] to skip recordings made before the clock was set
speech_ratio_threshold = 0.4    # with a lower share of talking, the model decides from the transcript if it's music
openrouter_model = "anthropic/claude-haiku-5.5"
```

## How it works

- **USB mode** ([tp7.py](tp72notes/tp7.py)). In normal mode the TP-7 is an audio and MIDI device with no file access. A SysEx message switches it to MTP. It leaves MTP when a session closes, and opening a session per file (as `mtp-getfile` does) knocks it out early, so everything is copied in one session. If it still drops out, it is switched back and the copy resumes. The handshake was worked out by [totocaster/tp7](https://github.com/totocaster/tp7).
- **One run per plug-in.** Each mode change looks like a new USB device, so the service stays up until the TP-7 is really unplugged.
- **Notes repo.** It uses its own clone in `~/.cache/tp72notes/notes`, reset to the remote on every run, so it never touches a clone you edit. A recording counts as done only after the push succeeds.
- **What leaves the machine.** Audio stays local. Transcripts, note paths and titles, and the notes repo's `CLAUDE.md` go to OpenRouter.

## Development

```sh
nix develop
python -m unittest
python -m tp72notes --dry-run --device-path ~/tp7    # use copied files instead of the TP-7
```
