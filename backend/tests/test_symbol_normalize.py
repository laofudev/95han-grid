import pytest

from backend.app.domain.symbols import normalize_thscode


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("159530", "159530.SZ"),
        ("159530.SZ", "159530.SZ"),
        ("159530.SH", "159530.SZ"),
        ("sz159530", "159530.SZ"),
        ("SZ159530", "159530.SZ"),
        (" 159530.sz ", "159530.SZ"),
        ("510300", "510300.SH"),
        ("510300.SZ", "510300.SH"),
        ("sh510300", "510300.SH"),
        ("588000", "588000.SH"),
    ],
)
def test_normalize(raw, expected):
    assert normalize_thscode(raw) == expected
