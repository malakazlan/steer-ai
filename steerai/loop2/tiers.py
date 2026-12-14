"""Step 6 §3.3 ([V2.219] (7)): the model and effort of each role, for the model-tier experiment.

`FROZEN` is the step 3 freeze's model and effort for every role ([V2.185]; the goal check's
[V2.110] (2)). A run without `--tiers` runs on it. The flag names all four roles exactly once,
no spaces: `controller=MODEL@EFFORT,intake=MODEL@EFFORT,audit=MODEL@EFFORT,goal_check=MODEL@EFFORT`.
A model is an exact API model id; it also names a price file (`price.price_path`), so it is held
to the closed id alphabet below and can never be a path.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal, get_args

from steerai.loop2.cache_watch import Role

Effort = Literal["low", "medium", "high", "xhigh", "max"]
MODEL_ID: Final = re.compile(r"[a-z0-9][a-z0-9.\-]{0,63}")
"""An API model id: lower-case letters, digits, dots and hyphens, at most 64 characters (the
alphabet `prompt_inputs` closes a goal-check record's model to)."""


@dataclass(frozen=True)
class RoleModel:
    model: str
    """An exact API model id."""
    effort: Effort


@dataclass(frozen=True)
class Tiers:
    controller: RoleModel
    intake: RoleModel
    audit: RoleModel
    goal_check: RoleModel

    def of(self, role: Role) -> RoleModel:
        """The tier `role` runs on."""
        found: RoleModel = getattr(self, role)
        return found

    def as_json(self) -> dict[str, dict[str, str]]:
        """Every role's model and effort, as the chain eval header's `tiers` field holds them."""
        return {
            role: {"model": self.of(role).model, "effort": self.of(role).effort}
            for role in get_args(Role)
        }


FROZEN: Final = Tiers(
    controller=RoleModel("claude-opus-5", "medium"),
    intake=RoleModel("claude-opus-5", "medium"),
    audit=RoleModel("claude-opus-5", "medium"),
    goal_check=RoleModel("claude-opus-5", "low"),
)  # [V2.185], [V2.110] (2)


def parse_role_model(text: str) -> RoleModel:
    """`MODEL@EFFORT`; anything else is a `ValueError` with a closed `tiers_*` token."""
    model, at, effort = text.partition("@")
    if not at:
        raise ValueError("tiers_no_at")
    if not MODEL_ID.fullmatch(model):
        raise ValueError("tiers_model")
    if effort not in get_args(Effort):
        raise ValueError("tiers_effort")
    return RoleModel(model, effort)  # type: ignore[arg-type]  # checked against Effort above


def parse_tiers(text: str) -> Tiers:
    """The `--tiers` flag: all four roles exactly once, comma-separated, no spaces; a missing,
    repeated or unknown role, an empty model, a missing `@` or an effort outside `Effort` is a
    `ValueError`."""
    found: dict[str, RoleModel] = {}
    for part in text.split(","):
        role, eq, rest = part.partition("=")
        if not eq:
            raise ValueError("tiers_no_role")
        if role not in get_args(Role):
            raise ValueError("tiers_role")
        if role in found:
            raise ValueError("tiers_role_repeated")
        found[role] = parse_role_model(rest)
    if set(found) != set(get_args(Role)):
        raise ValueError("tiers_role_missing")
    return Tiers(**found)
