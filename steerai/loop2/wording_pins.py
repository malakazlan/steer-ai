"""[V2.119] (3): the wording hashes of the controller's, the intake's and the audit's rules.

A version label proves nothing: these hashes are of the texts themselves (the rules, the schemas
the prompts show, the repair legend and the system blocks each builder renders on fixed input),
so a stored run's wording can be compared with a new freeze's. The module imports only what the
step 3 freeze 6135c82 already had, so the same function is run against a freeze's own code: run
as a script (`python -P -B wording_pins.py`) with the freeze's root on `PYTHONPATH`, it prints
the hashes of the code it imported and where that code lives (`chain_rerun` checks both).
"""

from __future__ import annotations

import hashlib
import json
import sys
from typing import Final

from steerai.loop2 import controller

GOAL: Final = "type Ada Lovelace as the full name and keep Kenya selected"
TASK_FENCE: Final = "pinfence01"
SCREEN_FENCE: Final = "pinscreen01"


def _sha(doc: object) -> str:
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode("utf-8")).hexdigest()


def wording_sha256() -> dict[str, str]:
    """The SHA-256 of each judge's and the controller's wording, by role."""
    decide, _ = controller.build_prompt(
        GOAL, [], [], [], "t", [], task_fence=TASK_FENCE, screen_fence=SCREEN_FENCE
    )
    intake, _ = controller.build_intake_prompt(GOAL, [], task_fence=TASK_FENCE)
    audit, _ = controller.build_audit_prompt(
        GOAL, [], "t", [], task_fence=TASK_FENCE, screen_fence=SCREEN_FENCE
    )
    return {
        "controller": _sha(
            {
                "version": controller.PROMPT_VERSION,
                "rules": controller.SYSTEM_RULES,
                "schema_first": controller._prompt_schema(first_turn=True),
                "schema_later": controller._prompt_schema(first_turn=False),
                "legend": list(controller.REPAIR_LEGEND.items()),
                "system": decide,
            }
        ),
        "intake": _sha(
            {
                "version": controller.INTAKE_PROMPT_VERSION,
                "rules": controller.INTAKE_RULES,
                "system": intake,
            }
        ),
        "audit": _sha(
            {
                "version": controller.AUDIT_PROMPT_VERSION,
                "rules": controller.AUDIT_RULES,
                "system": audit,
            }
        ),
    }


def main() -> int:
    """Print the hashes and the file of the controller module they were computed from."""
    row = {"wording_sha256": wording_sha256(), "module": controller.__file__}
    sys.stdout.write(json.dumps(row, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover - run by chain_rerun against a freeze
    sys.exit(main())
