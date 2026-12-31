import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

CONFIG_PATH = Path.home() / ".config/tp72notes/config.toml"


@dataclass(frozen=True)
class Config:
    notes_url: str = "git@github.com:shaunakpandit/notes.git"
    daily_dir: str = "daily"
    model: str = "large-v3-turbo"  # small is 3x faster but mishears names and technical words
    language: str | None = "en"
    include: tuple[str, ...] = ("**/*.wav",)
    exclude: tuple[str, ...] = ()
    speech_ratio_threshold: float = 0.4  # with less talking than this, the transcript decides whether it's music
    state_path: Path = Path.home() / ".local/state/tp72notes/processed.json"
    cache_dir: Path = Path.home() / ".cache/tp72notes"
    openrouter_key_file: Path = Path.home() / ".config/openrouter/api_key"
    openrouter_model: str = "anthropic/claude-haiku-5.5"

    @property
    def clone(self) -> Path:
        """This tool's own clone of the notes repo. It is reset to the remote on every run, so never point it at a clone people edit."""
        return self.cache_dir / "notes"


PATH_FIELDS = {"state_path", "cache_dir", "openrouter_key_file"}
TUPLE_FIELDS = {"include", "exclude"}


def coerce(key: str, value):
    if key in PATH_FIELDS:
        return Path(value).expanduser()
    if key in TUPLE_FIELDS:
        return tuple(value)
    return value


def load(path: Path = CONFIG_PATH) -> Config:
    if not path.exists():
        return Config()
    data = tomllib.loads(path.read_text())
    return replace(Config(), **{key: coerce(key, value) for key, value in data.items()})
