# SPDX-License-Identifier: Apache-2.0
"""Decision log (JSONL) and offline replay."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from .models import Observation
from .router import LoadClass, Router


class DecisionLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: dict) -> None:
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_decisions(path: str | Path) -> Iterator[dict]:
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                yield record


@dataclass
class ReplayResult:
    total: int = 0
    matched: int = 0
    mismatches: list[dict] = field(default_factory=list)
    class_total: int = 0
    class_matched: int = 0
    class_mismatches: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.total > 0 and not self.mismatches

    @property
    def classification_ok(self) -> bool:
        return self.class_total > 0 and not self.class_mismatches

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "matched": self.matched,
            "mismatches": self.mismatches,
            "class_total": self.class_total,
            "class_matched": self.class_matched,
            "class_mismatches": self.class_mismatches,
        }


def replay(path: str | Path, router: Router) -> ReplayResult:
    """Re-evaluate recorded decisions with the current router config.

    Only router-triggered records are replayed; fallback/degraded records carry
    no features that go through classification.
    """
    router.reset()
    result = ReplayResult()
    for record in read_decisions(path):
        if record.get("trigger") != "router":
            continue
        features = record.get("features")
        if not isinstance(features, dict):
            continue
        try:
            observation = Observation.from_dict(features)
        except (ValueError, TypeError):
            continue

        from_class = record.get("load_class_from")
        if from_class:
            try:
                router.force_current(LoadClass(from_class))
            except ValueError:
                pass
        to_class = record.get("load_class_to")
        if to_class:
            try:
                router.prime_pending(LoadClass(to_class), int(record.get("confirm_windows", 1)))
            except ValueError:
                pass

        same_class = record.get("load_class_from") == record.get("load_class_to")
        decision = router.decide(observation, allow_same_class=same_class)
        expected = record.get("policy_to")
        actual = decision.policy if decision else None
        result.total += 1
        if actual == expected:
            result.matched += 1
        else:
            result.mismatches.append(
                {"ts": record.get("ts"), "expected": expected, "actual": actual}
            )

        expected_class = record.get("load_class_to")
        actual_class = decision.load_class.value if decision else None
        result.class_total += 1
        if actual_class == expected_class:
            result.class_matched += 1
        else:
            result.class_mismatches.append(
                {
                    "ts": record.get("ts"),
                    "expected": expected_class,
                    "actual": actual_class,
                }
            )
    return result
