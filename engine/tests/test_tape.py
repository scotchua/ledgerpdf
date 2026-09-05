import importlib
import json
import sys
import types

import pytest


class _PdfObject(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self[name] = value


class _Stream(_PdfObject):
    pass


class _Pdf:
    def make_stream(self, content):
        stream = _Stream()
        stream.content = content
        return stream

    def make_indirect(self, value):
        return value


@pytest.fixture
def appearance(monkeypatch):
    class Name(str):
        pass

    for value in (
        "Annot",
        "Courier",
        "Font",
        "Form",
        "Stamp",
        "Type1",
        "XObject",
    ):
        setattr(Name, value, Name(f"/{value}"))

    pikepdf = types.ModuleType("pikepdf")
    pikepdf.Array = list
    pikepdf.Dictionary = _PdfObject
    pikepdf.Name = Name
    pikepdf.String = str
    pikepdf.Stream = _Stream
    pikepdf.Pdf = _Pdf
    pikepdf.Object = _PdfObject
    monkeypatch.setitem(sys.modules, "pikepdf", pikepdf)
    sys.modules.pop("workpaper_engine.appearance", None)
    module = importlib.import_module("workpaper_engine.appearance")
    yield module
    sys.modules.pop("workpaper_engine.appearance", None)


def render_tape_data(appearance, tape_data):
    geom = appearance.PageGeom((0.0, 0.0, 612.0, 792.0), 0)
    annotation = appearance.make_tape(
        _Pdf(),
        geom,
        0.5,
        0.5,
        ["       0.00", "*      0.00"],
        tape_data,
        "test-tape",
    )
    return json.loads(annotation[appearance.Name("/WPT_Data")])


def test_whole_cent_tape_metadata_round_trips_without_coercion(appearance) -> None:
    tape = {
        "entries": [
            {"value": 1200, "op": "+"},
            {"value": 50, "op": "-"},
        ],
        "running_cents": [120000, 115000],
        "total_cents": 115000,
    }

    assert render_tape_data(appearance, tape) == tape


@pytest.mark.xfail(
    strict=True,
    reason="the Python engine renders tape metadata but has no arithmetic evaluator",
)
@pytest.mark.parametrize(
    ("entries", "running_cents"),
    [
        ([{"value": 0.1, "op": "+"}, {"value": 0.2, "op": "+"}], [10, 30]),
        (
            [
                {"value": 1200, "op": "+"},
                {"value": 340, "op": "+"},
                {"value": 50, "op": "-"},
            ],
            [120000, 154000, 149000],
        ),
        (
            [
                {"value": 100, "op": "+"},
                {"value": 3, "op": "÷"},
                {"value": 3, "op": "×"},
            ],
            [10000, 3333, 9999],
        ),
        ([{"value": 250, "op": "-"}], [-25000]),
    ],
)
def test_tape_arithmetic_uses_running_whole_cents(
    appearance, entries, running_cents
) -> None:
    result = render_tape_data(appearance, {"entries": entries})

    assert result["running_cents"] == running_cents
    assert result["total_cents"] == running_cents[-1]
    assert all(isinstance(value, int) for value in result["running_cents"])


@pytest.mark.xfail(
    strict=True,
    reason="the Python engine does not validate tape metadata before rendering it",
)
@pytest.mark.parametrize(
    ("tape_data", "message"),
    [
        ({"entries": "100.00", "total": 100}, "malformed tape"),
        (
            {"entries": [{"value": 100, "op": "+"}], "total": 99},
            "unbalanced tape",
        ),
        (
            {"entries": [{"value": 100, "op": "^"}], "total": 100},
            "unsupported operation",
        ),
    ],
)
def test_invalid_tape_is_refused(appearance, tape_data, message) -> None:
    with pytest.raises(ValueError, match=message):
        render_tape_data(appearance, tape_data)
