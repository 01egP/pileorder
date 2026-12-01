"""Field checks: cheap, deterministic rules run on every returned item.

A failed check never retries a unit — the unit is `done` and flagged `needs_review`. The model's own
"confidence" is not a check and is never asked for.
"""

from pileorder.checks.builtin import EnumCheck, LimitsCheck, RegexCheck, RequiredCheck, TypeCheck
from pileorder.checks.registry import DEFAULT_CHECKS, build_checks

__all__ = ["DEFAULT_CHECKS", "EnumCheck", "LimitsCheck", "RegexCheck", "RequiredCheck", "TypeCheck", "build_checks"]
