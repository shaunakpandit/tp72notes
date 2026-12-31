from enum import Enum

from . import openrouter
from .config import Config

# Voice detection finds less than this in instruments and noise.
MINIMUM_SPEECH_SECONDS = 1


class Verdict(Enum):
    SPEECH = "speech"
    MUSIC = "music"
    BORDERLINE = "borderline"


def by_speech(speech_seconds: float, duration: float, config: Config) -> Verdict:
    """A low share of speech can be a song or a voice note with long pauses, so only the transcript can settle it."""
    if speech_seconds < MINIMUM_SPEECH_SECONDS:
        return Verdict.MUSIC
    return Verdict.SPEECH if speech_seconds / duration >= config.speech_ratio_threshold else Verdict.BORDERLINE


def by_transcript(transcript: str, config: Config) -> Verdict:
    """Asks a cheap model. If it can't, the answer is speech: a stray lyric in the notes beats a lost note."""
    if not transcript:
        return Verdict.MUSIC
    if not config.openrouter_key_file.exists():
        return Verdict.SPEECH
    try:
        answer = openrouter.ask(
            config.openrouter_key_file,
            config.openrouter_model,
            "This transcript came from a pocket recorder used for both voice memos and music. "
            "Reply with exactly one word: MUSIC if it is clearly song lyrics or the gibberish speech recognition makes of "
            "instruments and noise, otherwise NOTE. Someone talking is a NOTE, however short, rambling or about music."
            f"\n\nTranscript:\n{transcript[:500]}",
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"couldn't ask {config.openrouter_model} whether this is music, keeping it: {error!r}")
        return Verdict.SPEECH
    return Verdict.MUSIC if answer.upper().startswith("MUSIC") else Verdict.SPEECH
