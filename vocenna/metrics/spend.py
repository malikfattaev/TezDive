"""What the model has cost in all, in dollars: {"anthropic": 13.69}. The app's panel reads the file.

Counted from the tokens of each answer at the prices charged that day, so the provider's own bill is the exact one.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

log = logging.getLogger(__name__)

# Dollars per million tokens.
PRICES = {
    "claude-sonnet-5-5": {"input": 2.0, "cache_read": 0.10, "cache_write": 2.50, "cache_write_1h": 4.0, "output": 10.0},
}
def cost(model: str, usage: dict[str, int]) -> float | None:
    """Dollars for one answer, or None for a model whose price is not known here."""
    price = PRICES.get(model)
    return None if price is None else sum(usage.get(k, 0) * p for k, p in price.items()) / 1e6


class Spend:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def add(self, model: str, usage: dict[str, int]) -> None:
        """Reads and writes the file: call it off the event loop. Never raises for a bad file."""
        dollars = cost(model, usage)
        if dollars is None:
            log.warning("the price of %s is not known: not counted", model)
            return
        with self._lock:
            try:
                spent = {"anthropic": round(self._read() + dollars, 6)}
                self.path.parent.mkdir(parents=True, exist_ok=True)
                new = self.path.with_suffix(".new")
                new.write_text(json.dumps(spent, indent=1))
                os.replace(new, self.path)
            except OSError as e:
                log.warning("could not write what was spent: %s", e)

    def _read(self) -> float:
        try:
            # (it was kept by day before: "2026-12-23")
            return sum(float(dollars) for name, dollars in json.loads(self.path.read_text()).items()
                       if name == "anthropic" or name[:1].isdigit())
        except FileNotFoundError:
            return 0.0
        except (ValueError, TypeError, AttributeError):
            log.warning("%s could not be read: counting from nothing", self.path)
            return 0.0
