"""M17 typed, run-scoped evidence references."""

import pytest

from perfpilot.agents.references import EvidenceRegistry, ReferenceProblem

RUN_A = "a1b2c3" + "0" * 26
RUN_B = "d4e5f6" + "0" * 26
FN_X = "1" * 64
FN_Y = "2" * 64


def code(registry, value, expected, **kwargs):
    with pytest.raises(ReferenceProblem) as raised:
        registry.resolve(value, expected, **kwargs)
    return raised.value


def test_references_are_typed_stable_and_resolve_exactly():
    registry = EvidenceRegistry(RUN_A)
    first = registry.ref("FN", FN_X)
    assert first == "FN-a1b2c3-001"
    assert registry.ref("FN", FN_Y) == "FN-a1b2c3-002"
    assert registry.ref("FN", FN_X) == first
    assert registry.ref("SRC", "chunk") == "SRC-a1b2c3-001"
    assert registry.resolve(f"  {first} ", ("FN",)) == ("FN", FN_X)


def test_foreign_run_with_same_ordinal_and_different_identity_is_rejected():
    a, b = EvidenceRegistry(RUN_A), EvidenceRegistry(RUN_B)
    ref_a = a.ref("FN", FN_X)
    ref_b = b.ref("FN", FN_Y)
    assert ref_a.rsplit("-", 1)[1] == ref_b.rsplit("-", 1)[1] == "001"
    assert a.resolve(ref_a, ("FN",)) == ("FN", FN_X)
    assert code(a, ref_b, ("FN",)).code == "REF_FOREIGN_RUN"
    assert code(b, ref_a, ("FN",)).code == "REF_FOREIGN_RUN"


@pytest.mark.parametrize(
    "value",
    [
        FN_X,  # canonical hash instead of a reference
        "380dc9d2e7dfee370ef10ca0a29afecc8534a7d42a492ec0c1e13a0b38e0e1dc024479cda3358a336714",
        "definition:" + FN_X,
        "FN-a1b2c3-001FN-a1b2c3-002",
        "FN-a1b2c3-001,FN-a1b2c3-002",
        '{"runtime_id": "FN-a1b2c3-001"}',
        "fn-a1b2c3-001",
        "FN-a1b2c3-1",
        "",
        None,
    ],
)
def test_malformed_concatenated_or_wrapped_values_never_resolve(value):
    registry = EvidenceRegistry(RUN_A)
    registry.ref("FN", FN_X)
    registry.ref("FN", FN_Y)
    problem = code(registry, value, ("FN",))
    assert problem.code == "REF_MALFORMED"
    if isinstance(value, str) and value.count("FN-") > 1:
        assert "exactly one reference" in problem.hint


def test_wrong_type_and_unknown_references_are_distinct():
    registry = EvidenceRegistry(RUN_A)
    fn = registry.ref("FN", FN_X)
    registry.ref("SRC", "chunk")
    wrong = code(registry, fn, ("SRC", "DEF"))
    assert wrong.code == "REF_WRONG_TYPE" and wrong.valid == ["SRC-a1b2c3-001"]
    assert code(registry, "FN-a1b2c3-999", ("FN",)).code == "REF_UNKNOWN"


def test_citation_requires_content_exposure_not_just_a_reference():
    registry = EvidenceRegistry(RUN_A)
    seen = registry.ref("SRC", "listed-only")
    read = registry.expose("SRC", "read")
    problem = code(registry, seen, ("SRC",), require_exposed=True)
    assert problem.code == "REF_NOT_CONTENT_EXPOSED"
    assert problem.valid == [read]  # hints list only exposed evidence for citation
    assert registry.resolve(read, ("SRC",), require_exposed=True) == ("SRC", "read")
    # A definition reference never makes a chunk content-exposed by itself.
    registry.ref("DEF", "def-of-listed")
    assert not registry.is_exposed("SRC", "listed-only")


def test_feedback_is_bounded_and_lists_only_known_references():
    registry = EvidenceRegistry(RUN_A)
    for n in range(20):
        registry.ref("SRC", f"chunk-{n}")
    feedback = code(registry, "x" * 500, ("SRC",)).feedback()
    assert feedback["error"] == "REF_MALFORMED"
    assert len(feedback["received"]) == 80
    assert len(feedback["valid_refs"]) == 8
    assert all(r.startswith("SRC-a1b2c3-") for r in feedback["valid_refs"])
    assert "chunk-" not in str(feedback)  # canonical identities never leak


def test_registry_requires_a_hex_run_namespace():
    with pytest.raises(ValueError):
        EvidenceRegistry("not-hex")
