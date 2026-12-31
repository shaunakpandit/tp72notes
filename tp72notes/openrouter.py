import json
import time
import urllib.error
import urllib.request
from pathlib import Path

URL = "https://openrouter.ai/api/v1/chat/completions"
ATTEMPTS = 3


def ask(key_file: Path, model: str, prompt: str, schema: dict | None = None) -> str:
    body = {"model": model, "messages": [{"role": "user", "content": prompt}]}
    if schema:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "answer", "strict": True, "schema": schema},
        }
        # Only route to providers that enforce the schema.
        body["provider"] = {"require_parameters": True}
    request = urllib.request.Request(
        URL,
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {key_file.read_text().strip()}",
            "Content-Type": "application/json",
        },
    )
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return json.load(response)["choices"][0]["message"]["content"].strip()
        except (OSError, KeyError) as error:  # HTTP and network errors; OpenRouter also reports some failures as a 200 without choices
            rejected = isinstance(error, urllib.error.HTTPError) and error.code < 500 and error.code != 429
            if rejected or attempt == ATTEMPTS:
                raise
            time.sleep(5 * attempt)
    raise AssertionError("unreachable")
