# SPDX-License-Identifier: Apache-2.0
"""Contextual bandit for learned policy selection.

The bandit only chooses among policies that are explicitly configured for a
load class. It never invents policy names and never bypasses the backend's
availability filtering. Learning is disabled by default so the rule map remains
the reproducible baseline.

Rewards are supplied by the loop:
  binary (default)  +1 passed / -1 failed or rolled back
  graded            verification score in [-1, 1], normalized by the configured
                    regression threshold; apply failures still use -1
"""

from __future__ import annotations

import json
import math
import os
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable

from .models import Observation


@dataclass(frozen=True)
class LearningConfig:
    enabled: bool = False
    exploration: float = 0.5
    candidates: dict[str, tuple[str, ...]] = field(default_factory=dict)
    state_path: str | None = None
    max_experiences: int = 512
    replay_every: int = 32
    reward_mode: str = "binary"
    # 折扣因子 ∈ [0,1]：1.0 = 累计均值（旧行为）；<1 = 近期奖励权重更高，
    # 适配非平稳奖励（调度器性能随负载/版本漂移）。0 表示只看最近一次奖励。
    discount: float = 1.0

    @classmethod
    def from_dict(cls, data: dict | None) -> "LearningConfig":
        data = data or {}
        reward_mode = str(data.get("reward_mode", "binary")).lower()
        if reward_mode not in ("binary", "graded"):
            raise ValueError("learning.reward_mode must be 'binary' or 'graded'")
        raw_candidates = data.get("candidates") or {}
        candidates: dict[str, tuple[str, ...]] = {}
        if isinstance(raw_candidates, dict):
            for load_class, values in raw_candidates.items():
                if isinstance(values, str):
                    entries = [values]
                elif isinstance(values, (list, tuple)):
                    entries = list(values)
                else:
                    continue
                names = tuple(
                    dict.fromkeys(
                        str(name) for name in entries if isinstance(name, str) and name
                    )
                )
                if names:
                    candidates[str(load_class)] = names

        state_path = data.get("state_path")
        return cls(
            enabled=bool(data.get("enabled", False)),
            exploration=max(0.0, float(data.get("exploration", 0.5))),
            candidates=candidates,
            state_path=None if state_path in (None, "") else str(state_path),
            max_experiences=max(1, int(data.get("max_experiences", 512))),
            replay_every=max(1, int(data.get("replay_every", 32))),
            reward_mode=reward_mode,
            discount=max(0.0, min(1.0, float(data.get("discount", 1.0)))),
        )


class ContextualBandit:
    """Discounted UCB1 over (load context, policy) pairs.

    ``config.discount < 1`` 用指数折扣给近期奖励更高权重，适配非平稳奖励；
    ``discount == 1`` 退化为累计均值的标准 UCB1。经验重放有界（max_experiences），
    与折扣配合即“有界内存 + 近期加权”的滑动窗口折扣 UCB。
    """

    def __init__(self, config: LearningConfig | None = None):
        self.config = config or LearningConfig()
        self._contexts: dict[str, dict] = {}
        self._experiences: deque[dict] = deque(maxlen=self.config.max_experiences)
        self.updates = 0
        self._selections = 0
        self.last_error: str | None = None
        self._load()

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    @staticmethod
    def context_key(load_class: str, observation: Observation | None) -> str:
        if observation is None:
            return f"{load_class}/unknown"
        util_bucket = min(9, max(0, int(observation.util * 10)))
        nr_bucket = min(9, max(0, int(observation.nr_running)))
        p99 = max(0.0, float(observation.runq_p99_us))
        p99_bucket = 0 if p99 <= 0 else min(9, max(0, int(math.log10(p99))))
        return f"{load_class}/u{util_bucket}/n{nr_bucket}/p{p99_bucket}"

    def candidates(
        self,
        load_class: str,
        default: str,
        available: Iterable[str] | None = None,
    ) -> list[str]:
        configured = self.config.candidates.get(load_class, ())
        names: list[str] = []
        for name in (default, *configured):
            if name and name not in names:
                names.append(name)
        if available is not None:
            allowed = set(available)
            names = [name for name in names if name in allowed]
        return names

    def select(
        self,
        context: str,
        load_class: str,
        default: str,
        available: Iterable[str] | None = None,
    ) -> str:
        names = self.candidates(load_class, default, available)
        if not names:
            raise ValueError(
                f"no available learning candidate for {load_class!r}"
            )
        if not self.enabled or len(names) == 1:
            return names[0]

        arms = self._contexts.get(context, {}).get("arms", {})
        total = sum(float(arm.get("n", 0)) for arm in arms.values())

        # 冷启动：未访问过的臂按确定性轮转各试一次（无论 exploration 是否开启），
        # 否则无数据时会永远停在第一个臂，退化成固定规则。
        unvisited = [
            name
            for name in names
            if float((arms.get(name) or {}).get("n", 0)) == 0
        ]
        if unvisited:
            chosen = unvisited[self._selections % len(unvisited)]
            self._selections += 1
            return chosen

        if self.config.exploration <= 0:
            # 全部访问过：纯贪心，按均值最大化（并列取靠前）。
            self._selections += 1
            best_name = names[0]
            best_mean = float("-inf")
            for name in names:
                mean = self._mean(arms.get(name))
                if mean > best_mean:
                    best_mean = mean
                    best_name = name
            return best_name

        # 全部访问过：UCB1 贪心 + 探索奖励。
        self._selections += 1
        best_name = names[0]
        best_score = float("-inf")
        for name in names:
            count = float((arms.get(name) or {}).get("n", 0))
            bonus = self.config.exploration * math.sqrt(
                math.log(total + 1) / count
            )
            score = self._mean(arms.get(name)) + bonus
            if score > best_score:
                best_score = score
                best_name = name
        return best_name

    def update(self, context: str, policy: str, reward: float) -> bool:
        if not self.enabled:
            return False
        try:
            value = float(reward)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(value):
            return False
        value = max(-1.0, min(1.0, value))

        bucket = self._contexts.setdefault(context, {"arms": {}, "n": 0})
        arm = bucket["arms"].setdefault(policy, {"n": 0, "total": 0.0})
        discount = self.config.discount
        arm["n"] = discount * float(arm["n"]) + 1.0
        arm["total"] = discount * float(arm["total"]) + value
        bucket["n"] = discount * float(bucket["n"]) + 1.0
        self._experiences.append(
            {"context": context, "policy": policy, "reward": value}
        )
        self.updates += 1
        if self.updates % self.config.replay_every == 0:
            self.replay()
        self._save()
        return True

    def replay(self) -> None:
        """Rebuild arm statistics from the retained experiences."""
        self._contexts = {}
        for experience in self._experiences:
            context = str(experience["context"])
            policy = str(experience["policy"])
            reward = float(experience["reward"])
            bucket = self._contexts.setdefault(context, {"arms": {}, "n": 0})
            arm = bucket["arms"].setdefault(policy, {"n": 0, "total": 0.0})
            discount = self.config.discount
            arm["n"] = discount * float(arm["n"]) + 1.0
            arm["total"] = discount * float(arm["total"]) + reward
            bucket["n"] = discount * float(bucket["n"]) + 1.0

    def reconfigure(self, config: LearningConfig) -> None:
        old_path = self.config.state_path
        self.config = config
        self._experiences = deque(self._experiences, maxlen=config.max_experiences)
        if config.state_path and config.state_path != old_path:
            self._contexts = {}
            self._experiences = deque(maxlen=config.max_experiences)
            self._load()

    def stats(self, context: str) -> dict:
        return json.loads(json.dumps(self._contexts.get(context, {})))

    def _mean(self, arm: dict | None) -> float:
        if not arm or float(arm.get("n", 0)) == 0:
            return 0.0
        return float(arm.get("total", 0.0)) / float(arm.get("n", 0))

    def _load(self) -> None:
        path = self.config.state_path
        if not path or not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            self.last_error = f"cannot load learning state: {exc}"
            return

        if not isinstance(data, dict):
            self.last_error = "cannot load learning state: root must be a JSON object"
            return

        contexts = data.get("contexts")
        if isinstance(contexts, dict):
            for context, bucket in contexts.items():
                if not isinstance(bucket, dict) or not isinstance(bucket.get("arms"), dict):
                    continue
                arms = {}
                for policy, arm in bucket["arms"].items():
                    if not isinstance(arm, dict):
                        continue
                    try:
                        count = float(arm.get("n", 0))
                        total = float(arm.get("total", 0.0))
                    except (TypeError, ValueError):
                        continue
                    arms[str(policy)] = {"n": count, "total": total}
                try:
                    context_count = float(bucket.get("n", 0))
                except (TypeError, ValueError):
                    context_count = 0
                self._contexts[str(context)] = {
                    "arms": arms,
                    "n": context_count,
                }

        experiences = data.get("experiences")
        if isinstance(experiences, list):
            for item in experiences:
                if not isinstance(item, dict):
                    continue
                try:
                    self._experiences.append(
                        {
                            "context": str(item["context"]),
                            "policy": str(item["policy"]),
                            "reward": float(item["reward"]),
                        }
                    )
                except (KeyError, TypeError, ValueError):
                    continue
        try:
            self.updates = int(data.get("updates", 0))
        except (TypeError, ValueError):
            self.updates = 0

    def _save(self) -> None:
        path = self.config.state_path
        if not path:
            return
        payload = {
            "schema_version": "0.1",
            "contexts": self._contexts,
            "experiences": list(self._experiences),
            "updates": self.updates,
        }
        tmp_path = f"{path}.tmp.{os.getpid()}"
        try:
            parent = os.path.dirname(os.path.abspath(path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(tmp_path, path)
            self.last_error = None
        except OSError as exc:
            self.last_error = f"cannot save learning state: {exc}"
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
