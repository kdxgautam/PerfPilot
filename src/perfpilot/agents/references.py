"""Run-scoped, typed evidence references shown to the model instead of canonical hashes.

The model sees short references such as ``FN-3f9a1c-001`` (runtime function), ``SRC-3f9a1c-002``
(source chunk) and ``DEF-3f9a1c-001`` (symbol definition). Each embeds a six-hex-character run
namespace, so a reference copied from another run is rejected even when its ordinal exists
here. The host maps every reference to exactly one canonical identity, never guesses, and
records two levels per identity: *referenced* (the model was shown the reference) and *content
exposed* (the model received the evidence itself). Only content-exposed evidence can be cited.
Canonical identities stay in every stored artifact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal, cast

Kind = Literal["FN", "SRC", "DEF"]
KINDS: dict[Kind, str] = {
    "FN": "runtime function",
    "SRC": "source chunk",
    "DEF": "symbol definition",
}
REFERENCE = re.compile(r"(FN|SRC|DEF)-([0-9a-f]{6})-(\d{3,4})")
MAX_REFERENCES = 9999
MAX_VALID_HINTS = 8


class ReferenceProblem(ValueError):
    """A correctable reference mistake. The message is the stable error code."""

    def __init__(
        self,
        code: str,
        received: str,
        expected: tuple[Kind, ...],
        valid: list[str],
        hint: str,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.received = received
        self.expected = expected
        self.valid = valid
        self.hint = hint

    def feedback(self) -> dict[str, object]:
        """Bounded model feedback; lists only references the model was already given."""
        return {
            "error": self.code,
            "received": self.received[:80],
            "expected": " or ".join(f"{kind}-<run>-<number>" for kind in self.expected),
            "valid_refs": self.valid[:MAX_VALID_HINTS],
            "hint": self.hint,
        }


@dataclass
class EvidenceRegistry:
    """One registry per workflow run; references never resolve across runs."""

    run_id: str
    _refs: dict[tuple[Kind, str], str] = field(default_factory=dict)
    _canonical: dict[tuple[Kind, int], str] = field(default_factory=dict)
    _exposed: set[tuple[Kind, str]] = field(default_factory=set)
    _next: dict[Kind, int] = field(default_factory=lambda: {"FN": 1, "SRC": 1, "DEF": 1})

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[0-9a-f]{6,}", self.run_id):
            raise ValueError("Run id must start with at least six lowercase hex characters")

    @property
    def namespace(self) -> str:
        return self.run_id[:6]

    def ref(self, kind: Kind, canonical: str) -> str:
        """The stable reference for a canonical identity, assigned on first use."""
        if not canonical:
            raise ValueError("Empty canonical identity")
        key = (kind, canonical)
        if key not in self._refs:
            number = self._next[kind]
            if number > MAX_REFERENCES:
                raise ValueError("Evidence reference space exhausted")
            self._next[kind] = number + 1
            self._refs[key] = f"{kind}-{self.namespace}-{number:03d}"
            self._canonical[(kind, number)] = canonical
        return self._refs[key]

    def expose(self, kind: Kind, canonical: str) -> str:
        """Record that the model received this evidence itself; returns its reference."""
        reference = self.ref(kind, canonical)
        self._exposed.add((kind, canonical))
        return reference

    def is_exposed(self, kind: Kind, canonical: str) -> bool:
        return (kind, canonical) in self._exposed

    def references(self, kind: Kind, *, exposed_only: bool = False) -> list[str]:
        return [
            reference
            for (k, canonical), reference in self._refs.items()
            if k == kind and (not exposed_only or (k, canonical) in self._exposed)
        ]

    def resolve(
        self, value: object, expected: tuple[Kind, ...], *, require_exposed: bool = False
    ) -> tuple[Kind, str]:
        """Exact resolution to (kind, canonical id); raises ReferenceProblem otherwise."""
        received = value if isinstance(value, str) else repr(value)
        text = received.strip()

        def problem(code: str, hint: str) -> ReferenceProblem:
            valid = [
                r for kind in expected for r in self.references(kind, exposed_only=require_exposed)
            ]
            return ReferenceProblem(code, received, expected, valid, hint)

        match = REFERENCE.fullmatch(text)
        if match is None:
            if len(REFERENCE.findall(text)) > 1:
                hint = "Pass exactly one reference per value; do not join references."
            else:
                hint = (
                    "Use a reference exactly as shown, for example "
                    f"{expected[0]}-{self.namespace}-001; never a hash, path or prose."
                )
            raise problem("REF_MALFORMED", hint)
        kind, namespace, number = cast(Kind, match[1]), match[2], int(match[3])
        if namespace != self.namespace:
            raise problem(
                "REF_FOREIGN_RUN",
                f"References from other runs are invalid; this run uses -{self.namespace}-.",
            )
        if kind not in expected:
            raise problem(
                "REF_WRONG_TYPE",
                f"{text} is a {KINDS[kind]} ({kind}); this argument needs "
                + " or ".join(f"a {KINDS[k]} ({k})" for k in expected)
                + ".",
            )
        canonical = self._canonical.get((kind, number))
        if canonical is None:
            raise problem("REF_UNKNOWN", "Use only references that appeared in supplied evidence.")
        if require_exposed and (kind, canonical) not in self._exposed:
            raise problem(
                "REF_NOT_CONTENT_EXPOSED",
                "Cite only evidence whose content you received; read it first.",
            )
        return kind, canonical
