"""On-disk response cache keyed by the SHA-256 of the canonical request."""

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from themis_llm.models import LLMResponse

CACHE_DIR_ENV = "THEMIS_LLM_CACHE_DIR"


def resolve_cache_dir(cache_dir: Path | None = None) -> Path:
    """Resolve the cache directory.

    Precedence: injected ``cache_dir``, then ``THEMIS_LLM_CACHE_DIR``, then
    ``~/.cache/themisql/llm`` (outside the repository).
    """

    if cache_dir is not None:
        return Path(cache_dir).expanduser()
    env_dir = os.environ.get(CACHE_DIR_ENV)
    if env_dir:
        return Path(env_dir).expanduser()
    return Path.home() / ".cache" / "themisql" / "llm"


def build_cache_key(
    *,
    system_prompt: str,
    user_prompt: str,
    model: str,
    base_url_host: str,
    temperature: float,
    output_schema: dict[str, Any],
) -> str:
    """Return the SHA-256 hex digest of the canonical request.

    Canonicalization includes the model and provider base URL host and uses
    sorted keys and compact JSON separators so equivalent payloads produce the
    same key regardless of dictionary insertion order.
    """

    canonical_request = {
        "system_prompt": system_prompt,
        "user_prompt": user_prompt,
        "model": model,
        "base_url_host": base_url_host,
        "temperature": temperature,
        "output_schema": output_schema,
    }
    encoded = json.dumps(
        canonical_request,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class ResponseCache:
    """JSON file cache with atomic writes; corrupt entries count as misses."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def path_for(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def get(self, key: str) -> LLMResponse | None:
        path = self.path_for(key)
        try:
            raw = path.read_text(encoding="utf-8")
            return LLMResponse.model_validate_json(raw)
        except (OSError, ValueError, ValidationError):
            return None

    def put(self, key: str, response: LLMResponse) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.path_for(key)
        payload = json.dumps(
            response.model_dump(mode="json"),
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
        )
        tmp_path = self._write_temp(payload)
        try:
            os.replace(tmp_path, target)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    def _write_temp(self, payload: str) -> Path:
        fd, raw_path = tempfile.mkstemp(
            dir=self.directory,
            prefix=".themis-llm-",
            suffix=".tmp",
            text=True,
        )
        tmp_path = Path(raw_path)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        return tmp_path
