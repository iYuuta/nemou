"""NEW tests for the ported lib/vector.ts pgvector helpers."""

from __future__ import annotations

import pytest

from app.lib.vector import format_vector, to_vector_literal


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([1, 2, 3], "[1,2,3]"),
        ([0.1, 0.2, -0.25], "[0.1,0.2,-0.25]"),
        ([1.0], "[1]"),  # JS Number.toString: integer-valued float -> "1"
        ([-0.0], "[0]"),  # JS (-0).toString() -> "0"
        ([], "[]"),
    ],
)
def test_format_vector(values, expected):
    assert format_vector(values) == expected


def test_to_vector_literal_none_passthrough():
    assert to_vector_literal(None) is None


def test_to_vector_literal_empty_is_none():
    # `values && values.length > 0` — empty stores SQL NULL, not "[]".
    assert to_vector_literal([]) is None


def test_to_vector_literal_nonempty():
    assert to_vector_literal([1, 2]) == "[1,2]"
