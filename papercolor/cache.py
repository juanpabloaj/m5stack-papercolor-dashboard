"""Best-effort local JSON state. Each provider writes its own file."""

import hashlib
import json
import logging
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Callable, TypeVar
from urllib.error import HTTPError

logger = logging.getLogger("papercolor_dashboard")
T = TypeVar("T")


def fingerprint(*parts: object) -> str:
    encoded = json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class LocalState:
    root: Path | None

    def read(self, name: str) -> dict:
        if self.root is None:
            return {}
        try:
            value = json.loads((self.root / f"{name}.json").read_text("utf-8"))
            return value if isinstance(value, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            logger.warning("Cannot read %s cache: %s", name, exc)
            return {}

    def write(self, name: str, data: dict) -> None:
        if self.root is None:
            return
        temp = None
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with NamedTemporaryFile("w", dir=self.root, delete=False, encoding="utf-8") as f:
                temp = Path(f.name)
                json.dump(data, f)
            temp.replace(self.root / f"{name}.json")
        except OSError as exc:
            logger.warning("Cannot save %s cache: %s", name, exc)
            if temp is not None:
                with suppress(OSError):
                    temp.unlink(missing_ok=True)

    def resolve(
        self, name: str, now: datetime, max_minutes: int, key: str,
        fetch: Callable[[], dict], parse: Callable[[dict], T],
    ) -> tuple[T, bool]:
        """Fetch first. Reparse a recent, matching snapshot only on failure."""
        try:
            raw = fetch()
            value = parse(raw)
        except Exception as exc:
            if isinstance(exc, HTTPError) and exc.code in (401, 403):
                raise
            entry = self.read(name)
            stamp = entry.get("timestamp")
            if (
                entry.get("key") != key
                or not isinstance(stamp, (float, int))
                or not 0 <= now.timestamp() - stamp < max_minutes * 60
                or not isinstance(entry.get("payload"), dict)
            ):
                raise
            logger.warning("Using cached %s after %s", name, type(exc).__name__)
            return parse(entry["payload"]), True

        self.write(name, {"key": key, "timestamp": now.timestamp(), "payload": raw})
        return value, False
