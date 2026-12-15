"""Stage 5 shared-core audit: storage preflight, validate= callback,
Radioss BRICK Isolid 1/17 and new element categories, deck helpers,
Particle palette tokens, and async read-task lifecycle."""
import threading

import pytest

from caelab_prep.application.storage import (
    ResourceCapacityError,
    available_memory,
    require_memory,
)
from caelab_prep.cae_core import CommandDispatcher, Document, PrepError
from caelab_prep.radioss.deck import DeckResource, _first_line, _text_lines
from caelab_prep.radioss.relations import node_support
from caelab_prep.ui.design.tokens import (
    ELEMENT_FAMILY_PALETTE_DARK,
    ELEMENT_FAMILY_PALETTE_LIGHT,
    element_family_palette,
)


# ---------------------------------------------------------------------------
# storage.py – ResourceCapacityError and require_memory
# ---------------------------------------------------------------------------


def test_resource_capacity_error_is_prep_error_and_value_error():
    exc = ResourceCapacityError("insufficient_memory", "not enough", {"required_bytes": 1, "available_bytes": 0, "resource": "memory"})
    assert isinstance(exc, PrepError)
    assert isinstance(exc, ValueError)
    assert exc.code == "insufficient_memory"


def test_require_memory_passes_when_sufficient():
    result = require_memory(100, available_bytes=1_000_000)
    assert result["minimum_memory_bytes"] == 100
    assert result["available_memory_bytes"] == 1_000_000


def test_require_memory_raises_resource_capacity_error_when_insufficient():
    with pytest.raises(ResourceCapacityError) as exc_info:
        require_memory(10_000, available_bytes=1_000)
    assert exc_info.value.code == "insufficient_memory"
    assert exc_info.value.details["required_bytes"] == 10_000
    assert exc_info.value.details["available_bytes"] == 1_000


def test_require_memory_negative_raises_value_error():
    with pytest.raises(ValueError):
        require_memory(-1, available_bytes=1_000_000)


def test_available_memory_returns_int_or_none():
    result = available_memory()
    assert result is None or (isinstance(result, int) and result >= 0)


# ---------------------------------------------------------------------------
# cae_core/document.py – CommandDispatcher validate= callback
# ---------------------------------------------------------------------------


from dataclasses import dataclass


@dataclass
class _Stub:
    id: str = "stub"
    kind: str = "test"
    value: int = 0

    def snapshot(self): return self.value
    def restore(self, state):
        if not isinstance(state, int): raise ValueError("not int")
        self.value = state
    def prepare_state(self, state): return state
    def state_token(self): return str(self.value)


def test_validate_callback_invoked_on_execute():
    resource = _Stub()
    document = Document("Test", resources={resource.id: resource})
    calls = []
    dispatcher = CommandDispatcher(document, validate=lambda s, a, r: calls.append(("execute", s)))
    dispatcher.execute(resource.id, 5, "set")
    assert len(calls) == 1
    assert calls[0] == ("execute", {resource.id: 5})


def test_validate_callback_invoked_on_execute_many():
    resource = _Stub()
    document = Document("Test", resources={resource.id: resource})
    calls = []
    dispatcher = CommandDispatcher(document, validate=lambda s, a, r: calls.append(("many", s)))
    dispatcher.execute_many({resource.id: 7}, "batch")
    assert len(calls) == 1
    assert calls[0] == ("many", {resource.id: 7})


def test_validate_callback_rejection_prevents_state_commit():
    resource = _Stub()
    document = Document("Test", resources={resource.id: resource})
    def reject(states, additions, removals):
        raise PrepError("rejected", "Validation rejected the state.")
    dispatcher = CommandDispatcher(document, validate=reject)
    with pytest.raises(PrepError, match="rejected"):
        dispatcher.execute(resource.id, 99, "set")
    assert resource.value == 0 and document.revision == 0


# ---------------------------------------------------------------------------
# ui/design/tokens.py – Particle palette tokens
# ---------------------------------------------------------------------------


def test_particle_token_in_light_palette():
    assert "Particle" in ELEMENT_FAMILY_PALETTE_LIGHT
    assert ELEMENT_FAMILY_PALETTE_LIGHT["Particle"] == "#cd8c39"


def test_particle_token_in_dark_palette():
    assert "Particle" in ELEMENT_FAMILY_PALETTE_DARK
    assert ELEMENT_FAMILY_PALETTE_DARK["Particle"] == "#efb756"


def test_element_family_palette_includes_particle_in_both_modes():
    light = element_family_palette("light")
    dark = element_family_palette("dark")
    assert light["Particle"] == "#cd8c39"
    assert dark["Particle"] == "#efb756"


# ---------------------------------------------------------------------------
# radioss/deck.py – _text_lines / _first_line helpers
# ---------------------------------------------------------------------------


def test_text_lines_matches_splitlines_for_lf_text():
    text = "line1\nline2\nline3\n"
    assert list(_text_lines(text)) == text.splitlines()


def test_text_lines_matches_splitlines_for_crlf_text():
    text = "alpha\r\nbeta\r\ngamma\r\n"
    assert list(_text_lines(text)) == text.splitlines()


def test_text_lines_handles_empty_string():
    assert list(_text_lines("")) == []


def test_first_line_returns_first_row():
    assert _first_line("hello\nworld\n") == "hello"


def test_first_line_on_empty_string_returns_empty():
    assert _first_line("") == ""


# ---------------------------------------------------------------------------
# radioss/deck.py – new element type categories and mesh_projection
# ---------------------------------------------------------------------------

_SPHCEL_DECK = (
    "/BEGIN\nTest\n      2024         0\n"
    "                  Mg                  mm                   s\n"
    "                  Mg                  mm                   s\n"
    "/MAT/LAW1/1\nSteel\n             7.8e-09\n              210000                 0.3\n"
    "/PROP/SOLID/2\nSolid prop\n         1         1         0\n"
    "/PART/3\nPart 3\n         2         1         0\n"
    "/NODE\n"
    "         1                   0                   0                   0\n"
    "         2                  10                   0                   0\n"
    "/SPHCEL/3\n"
    "         1         1\n"
    "         2         2\n"
    "/END\n"
)


def _make_resource(text):
    return DeckResource(text.encode("latin1"), name="test_0000.rad")


def test_sphcel_category():
    resource = _make_resource(_SPHCEL_DECK)
    sphcel_cards = [c for c in resource.cards if "SPHCEL" in c.keyword.upper()]
    assert sphcel_cards and sphcel_cards[0].category == "Elements"


def test_spring_penta6_pyra5_category():
    for root in ("SPRING", "PENTA6", "PYRA5"):
        keyword = f"/{root}/5"
        # _category is a static method; test via a minimal parsing
        result = DeckResource._category(keyword)
        assert result == "Elements", f"{root} should map to Elements"


def test_sphcel_mesh_projection_produces_vertex_cells():
    resource = _make_resource(_SPHCEL_DECK)
    proj = resource.mesh_projection()
    sphcel_cells = [c for c in proj["cells"] if c["formulation"] == "SPHCEL"]
    assert len(sphcel_cells) == 2
    for cell in sphcel_cells:
        assert cell["type"] == "vertex"
        assert cell["nodes"] == [cell["id"]]  # single-node element: nodes=[element_id]


# ---------------------------------------------------------------------------
# radioss/relations.py – BRICK Isolid 1/17 support
# ---------------------------------------------------------------------------

_BRICK_DECK_TPL = (
    "/BEGIN\nBrick test\n      2024         0\n"
    "                  Mg                  mm                   s\n"
    "                  Mg                  mm                   s\n"
    "/MAT/LAW1/1\nSteel\n             7.8e-09\n              210000                 0.3\n"
    "/PROP/SOLID/2\nSolid prop\n{isolid_row}\n"
    "/PART/3\nPart 3\n         2         1         0\n"
    "/NODE\n"
    "         1                   0                   0                   0\n"
    "         2                  10                   0                   0\n"
    "         3                  10                  10                   0\n"
    "         4                   0                  10                   0\n"
    "         5                   0                   0                  10\n"
    "         6                  10                   0                  10\n"
    "         7                  10                  10                  10\n"
    "         8                   0                  10                  10\n"
    "/BRICK/3\n"
    "         1         1         2         3         4         5         6         7         8\n"
    "/END\n"
)


def _brick_support(isolid_row, node_id=1):
    deck = _BRICK_DECK_TPL.format(isolid_row=isolid_row)
    resource = _make_resource(deck)
    proj = resource.mesh_projection()
    result = node_support([resource], proj, [node_id])
    return result[0]


def test_brick_isolid1_is_supported():
    support = _brick_support("         1         1         0")
    assert support["translations"] is True
    assert support["status"] == "supported"


def test_brick_isolid17_small_strain_lagrangian_is_supported():
    support = _brick_support("        17         4         0")
    assert support["translations"] is True
    assert support["status"] == "supported"


def test_brick_unsupported_isolid_produces_diagnostic():
    support = _brick_support("         2         1         0")
    assert support["translations"] is False
    codes = [d["code"] for d in support["diagnostics"]]
    assert any("dof_support_unknown" in c for c in codes)


def test_brick_isolid17_wrong_ismstr_produces_diagnostic():
    # Isolid=17 but Ismstr=1 (not 4) should not be accepted
    support = _brick_support("        17         1         0")
    assert support["translations"] is False
    codes = [d["code"] for d in support["diagnostics"]]
    assert any("dof_support_unknown" in c for c in codes)


# ---------------------------------------------------------------------------
# ui/source_models.py – _ReviewReadTask completed event
# ---------------------------------------------------------------------------


def test_review_read_task_sets_completed_event_after_run():
    pytest.importorskip("PySide6")
    from caelab_prep.ui.source_models import _ReviewReadTask

    result_holder = []

    def work():
        result_holder.append("done")

    task = _ReviewReadTask(work)
    assert not task.completed.is_set()
    assert task.delivered is False
    task.run()
    assert task.completed.is_set()
    assert result_holder == ["done"]


def test_review_read_task_sets_completed_even_when_work_raises():
    pytest.importorskip("PySide6")
    from caelab_prep.ui.source_models import _ReviewReadTask

    def failing():
        raise RuntimeError("task failure")

    task = _ReviewReadTask(failing)
    # FileTask.run() catches exceptions internally and emits failed signal;
    # completed must still be set so lifecycle tracking works correctly.
    task.run()
    assert task.completed.is_set()
