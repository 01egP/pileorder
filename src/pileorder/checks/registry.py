"""Which checks apply to which field — decided once per run, not per value."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType

from pileorder.checks.builtin import EnumCheck, LimitsCheck, RegexCheck, RequiredCheck, TypeCheck
from pileorder.interfaces import FieldCheck
from pileorder.models import JobSpec

DEFAULT_CHECKS: tuple[FieldCheck, ...] = (RequiredCheck(), TypeCheck(), EnumCheck(), LimitsCheck(), RegexCheck())


def build_checks(
    spec: JobSpec, checks: Sequence[FieldCheck] = DEFAULT_CHECKS
) -> Mapping[str, tuple[FieldCheck, ...]]:
    """Field name → the checks that apply to it, in a stable order."""
    return MappingProxyType({f.name: tuple(c for c in checks if c.applies_to(f)) for f in spec.fields})
