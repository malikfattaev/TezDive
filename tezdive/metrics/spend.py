"""What the models have cost in all, in dollars: {"anthropic": 13.69, "jev": 0.04}. The app's panel reads the file.

Counted from the tokens of each answer at the prices charged that day, so the provider's own bill is the exact one.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger(__name__)

# Dollars per million tokens.
PRICES = {
    "claude-sonnet-5-5": {"input": 2.0, "cache_read": 0.10, "cache_write": 2.50, "cache_write_1h": 4.0, "output": 10.0},
    "jev-1.16.0": {"input": 0.042},
}
# What is charged instead before a day.
UNTIL = {"jev-1.16.0": (datetime(2027, 1, 1, tzinfo=UTC), {"input": 0.021})}


def cost(model: str, usage: dict[str, int], at: datetime | None = None) -> float | None:
    """Dollars for one answer, or None for a model whose price is not known here. `at`: when (default: now)."""
    price = PRICES.get(model)
    if model in UNTIL and (at or datetime.now(UTC)) < UNTIL[model][0]:
        price = UNTIL[model][1]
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
                spent, whose = self._read(), "jev" if model.startswith("jev") else "anthropic"
                spent[whose] = round(spent[whose] + dollars, 6)
                self.path.parent.mkdir(parents=True, exist_ok=True)
                new = self.path.with_suffix(".new")
                new.write_text(json.dumps(spent, indent=1))
                os.replace(new, self.path)
            except OSError as e:
                log.warning("could not write what was spent: %s", e)

    def _read(self) -> dict[str, float]:
        spent = {"anthropic": 0.0, "jev": 0.0}
        try:
            for name, dollars in json.loads(self.path.read_text()).items():
                spent["jev" if name == "jev" else "anthropic"] += float(dollars)  # (it was kept by day before)
            return spent
        except FileNotFoundError:
            return spent
        except (ValueError, TypeError, AttributeError):
            log.warning("%s could not be read: counting from nothing", self.path)
            return {"anthropic": 0.0, "jev": 0.0}
