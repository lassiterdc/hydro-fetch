"""Tests of the value codec that stores a mapping of named outputs without pickle."""

from __future__ import annotations

import ast
import io
import re
import tomllib
import zipfile
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from hydro_fetch.equivalence import compare, value_codec
from hydro_fetch.equivalence.licence import Exact


def _samples() -> dict[str, dict[str, object]]:
    """Outputs of every kind and stored dtype the comparator handles."""
    return {
        "integers": {"matrix": np.arange(6, dtype="int32").reshape(2, 3)},
        "floats": {"with nan, inf and negative zero": np.array([1.5, np.nan, -0.0, np.inf])},
        "complex": {"pair": np.array([1 + 2j, 3 - 1j])},
        "text and bytes": {
            "text": np.array(["a", "é"]),
            "bytes": np.array([b"a", b"bc"]),
            "wide text": np.array(["ab", "c"], dtype="U7"),
        },
        "times": {
            "dates with NaT": np.array(["2020-01-01", "NaT"], dtype="M8[s]"),
            "spans": np.array([1, 2], dtype="m8[ms]"),
        },
        "booleans": {"flags": np.array([True, False])},
        "layout": {
            "empty": np.empty((0, 3)),
            "zero dimensional": np.array(5.0),
            "fortran ordered": np.asfortranarray(np.arange(6.0).reshape(2, 3)),
        },
        "numpy scalars": {"float32": np.float32(3.5), "datetime": np.datetime64("2020-01-01", "ns")},
        "python numbers": {
            "int": 7,
            "big int": 2**70,
            "float": 1.25,
            "complex": 1j,
            "bool": True,
        },
        "objects": {
            "elements of every stored type": np.array(
                [1, None, "x", 2**70, (1, "a"), 1.5, b"q", True, 1j], dtype=object
            ),
        },
        "data array": {
            "with labels": xr.DataArray(
                np.arange(6.0).reshape(2, 3),
                dims=("x", "y"),
                coords={"x": [1, 2], "y": list("abc")},
                name="v",
                attrs={"units": "m", "levels": np.arange(3)},
            ),
            "with a gap": xr.DataArray(np.array([1.0, np.nan]), dims="time", coords={"time": [1, 2]}, name="rain"),
        },
        "dataset": {
            "rain and peak": xr.Dataset(
                {"rain": ("x", np.arange(3.0)), "peak": ("x", np.array(["a", "b", "c"]))},
                coords={"x": [0, 1, 2], "aux": ("x", np.array(list("pqr")))},
                attrs={"title": "run"},
            )
        },
    }


SAMPLES = _samples()


@pytest.mark.parametrize("name", list(SAMPLES))
def test_every_stored_kind_round_trips_exactly(name):
    outputs = SAMPLES[name]
    back = value_codec.decode(value_codec.encode(outputs))
    assert list(back) == sorted(outputs)
    result = compare.compare({key: Exact() for key in outputs}, outputs, back)
    assert result.only_old == ()
    assert result.only_new == ()
    assert all(output.agrees for output in result.outputs.values())
    for key, value in outputs.items():
        if compare._kind(value) == "numpy":
            assert type(back[key]) is type(value)
            if isinstance(value, np.ndarray):
                assert back[key].dtype == value.dtype
                assert back[key].shape == value.shape


def test_the_samples_cover_every_kind_the_comparator_names():
    kinds = {compare._kind(value) for outputs in SAMPLES.values() for value in outputs.values()}
    assert kinds == {"numpy", "DataArray", "Dataset"}
    assert kinds == value_codec.declared_kinds()
    assert value_codec.handled_kinds() == value_codec.declared_kinds()


def test_the_declared_kinds_reader_sees_a_kind_added_to_the_comparator(monkeypatch):
    def kind_with_an_extra(value):
        if isinstance(value, bytearray):
            return "Zarr"
        return "numpy"

    monkeypatch.setattr(compare, "_kind", kind_with_an_extra)
    assert "Zarr" in value_codec.declared_kinds()
    assert value_codec.handled_kinds() != value_codec.declared_kinds()


@pytest.mark.parametrize("name", list(SAMPLES))
def test_the_bytes_of_a_mapping_are_the_same_on_every_encoding(name):
    outputs = SAMPLES[name]
    first = value_codec.encode(outputs)
    assert value_codec.encode(outputs) == first
    assert value_codec.encode(dict(reversed(list(outputs.items())))) == first
    with zipfile.ZipFile(io.BytesIO(first)) as archive:
        assert {info.date_time for info in archive.infolist()} == {(1980, 1, 1, 0, 0, 0)}
        assert {info.compress_type for info in archive.infolist()} == {zipfile.ZIP_STORED}
        assert {info.create_system for info in archive.infolist()} == {3}


def test_an_empty_mapping_round_trips():
    assert value_codec.decode(value_codec.encode({})) == {}


def test_a_subclass_reads_back_as_its_base_class_and_is_refused():
    class _SubArray(xr.DataArray):
        __slots__ = ()

    array = xr.DataArray(np.array([1.0]), dims="x")
    with pytest.raises(value_codec.CodecError, match="exactly"):
        value_codec.encode({"out": _SubArray(array)})


def test_encode_refuses_something_that_is_not_a_mapping_or_a_text_name():
    with pytest.raises(value_codec.CodecError, match="list"):
        value_codec.encode(cast(Any, [1, 2]))
    with pytest.raises(value_codec.CodecError, match="int"):
        value_codec.encode(cast(Any, {1: np.arange(3)}))


@pytest.mark.parametrize(
    "value",
    [
        pd.DataFrame({"a": [1]}),
        pd.Series([1]),
        pd.Index([1]),
        [1, 2],
        (1, 2),
        {"a": 1},
        "text",
        None,
        np.ma.masked_array([1, 2]),
        np.array([(1, 2)], dtype=[("a", "i4"), ("b", "i4")]),
    ],
    ids=["DataFrame", "Series", "Index", "list", "tuple", "dict", "str", "None", "masked array", "structured array"],
)
def test_a_value_of_a_kind_the_comparator_turns_away_is_refused_by_name(value):
    with pytest.raises(value_codec.CodecError, match=type(value).__name__):
        value_codec.encode({"out": value})


@pytest.mark.parametrize(
    ("value", "dtype_text"),
    [
        (np.array([np.float64(1.0)], dtype=object), "float64"),
        (np.array([object()], dtype=object), "object"),
        (xr.DataArray(pd.array([1, None, 3], dtype="Int64"), dims="time"), "Int64"),
    ],
    ids=["numpy scalar in an object array", "arbitrary object", "extension dtype"],
)
def test_a_dtype_or_element_outside_the_stored_list_is_refused_naming_it(value, dtype_text):
    with pytest.raises(value_codec.CodecError, match=re.escape(dtype_text)):
        value_codec.encode({"out": value})


def test_a_codec_that_reads_back_a_different_dtype_makes_encode_refuse(monkeypatch):
    original = value_codec._decode_leaf

    def widening(arrays, node):
        leaf = original(arrays, node)
        return leaf.astype("int64") if isinstance(leaf, np.ndarray) and leaf.dtype.kind == "i" else leaf

    outputs = {"matrix": np.arange(3, dtype="int32")}
    assert value_codec.decode(value_codec.encode(outputs))["matrix"].dtype == np.dtype("int32")  # control
    monkeypatch.setattr(value_codec, "_decode_leaf", widening)
    with pytest.raises(value_codec.CodecError, match="exactly"):
        value_codec.encode(outputs)


def test_the_label_of_a_fixed_mapping_is_the_pinned_one():
    data = value_codec.encode({"matrix": np.arange(6, dtype="<i8").reshape(2, 3)})
    assert value_codec.label(data) == "npz-bytes:1:9715da634bbd353bfd1527cad241ee0b5c2f71e7ec5ccd09d53a0b805c0b20c7"


class _Creates:
    """An object whose pickle opens a file for writing when it is loaded."""

    def __init__(self, path: str):
        self.path = path

    def __reduce__(self):
        return (open, (self.path, "w"))


def _archive_with_a_pickled_member(tmp_path: Path) -> tuple[bytes, Path]:
    """An archive shaped like the codec's whose array member is a pickle that creates a file when loaded."""
    marker = tmp_path / "pickle-ran"
    payload = np.empty(1, dtype=object)
    payload[0] = _Creates(str(marker))
    buffer = io.BytesIO()
    descriptor = value_codec.descriptor_text(value_codec.encode({"out": np.arange(3.0)}))
    np.savez(buffer, a0=payload, descriptor=np.frombuffer(descriptor.encode("ascii"), dtype=np.uint8))
    return buffer.getvalue(), marker


def test_reading_an_archive_with_a_pickled_member_runs_nothing(tmp_path):
    data, marker = _archive_with_a_pickled_member(tmp_path)
    with pytest.raises(value_codec.CodecError):
        value_codec.decode(data)
    assert not marker.exists()


def test_the_pickled_archive_does_run_code_when_pickles_are_allowed(tmp_path):
    data, marker = _archive_with_a_pickled_member(tmp_path)
    with np.load(io.BytesIO(data), allow_pickle=True) as archive:
        archive["a0"]
    assert marker.exists()


def test_the_codec_module_can_load_a_pickle_nowhere():
    tree = ast.parse(Path(value_codec.__file__).read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
    } | {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert not imported & {"pickle", "dill", "cloudpickle", "shelve", "marshal"}
    enabled = [
        keyword
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for keyword in node.keywords
        if keyword.arg == "allow_pickle"
        and not (isinstance(keyword.value, ast.Constant) and keyword.value.value is False)
    ]
    assert enabled == []


def _rewrite(data: bytes, change) -> bytes:
    """The same archive with its arrays changed by `change(arrays)`, written by the codec's own packer."""
    arrays = value_codec._unpack(data)
    change(arrays)
    return value_codec._pack(arrays)


def test_decode_refuses_bytes_that_are_not_a_codec_archive():
    with pytest.raises(value_codec.CodecError, match="not a readable"):
        value_codec.decode(b"this is not an archive")
    without = _rewrite(value_codec.encode({"out": np.arange(3.0)}), lambda arrays: arrays.pop("descriptor"))
    with pytest.raises(value_codec.CodecError, match="no descriptor"):
        value_codec.decode(without)


def test_decode_refuses_an_archive_of_another_codec_version():
    descriptor = value_codec.descriptor_text(value_codec.encode({"out": np.arange(3.0)})).replace(
        "value-codec:1", "value-codec:99"
    )
    data = _rewrite(
        value_codec.encode({"out": np.arange(3.0)}),
        lambda arrays: arrays.__setitem__("descriptor", np.frombuffer(descriptor.encode("ascii"), dtype=np.uint8)),
    )
    with pytest.raises(value_codec.CodecError, match="value-codec:99"):
        value_codec.decode(data)


def test_decode_refuses_an_array_whose_dtype_disagrees_with_the_descriptor():
    data = value_codec.encode({"out": np.arange(3, dtype="<i8")})
    swapped = _rewrite(data, lambda arrays: arrays.__setitem__("a0", arrays["a0"].astype("<f8")))
    with pytest.raises(value_codec.CodecError, match="<i8"):
        value_codec.decode(swapped)


def test_the_descriptor_is_toml_that_states_every_output_and_its_kind():
    outputs = {
        "rain": np.arange(3, dtype="float32"),
        "depth": xr.DataArray(np.array([1, 2]), dims="x", name="depth"),
    }
    document = tomllib.loads(value_codec.descriptor_text(value_codec.encode(outputs)))
    assert document["codec"] == "value-codec:1"
    listed = {item["name"]: item for item in document["outputs"]}
    assert listed["str:p:rain"]["kind"] == "numpy"
    assert listed["str:p:rain"]["body"]["leaf"]["dtype"] == "<f4"
    assert listed["str:p:depth"]["kind"] == "DataArray"


def test_awkward_text_in_names_labels_and_attrs_round_trips_and_the_descriptor_still_parses():
    awkward = 'q"uo\\te\n\U0001f600 \ud800'
    outputs = {
        awkward: xr.DataArray([1.0], dims=awkward, coords={awkward: [awkward]}, name=awkward, attrs={awkward: awkward}),
        "numpy": np.array([awkward], dtype=object),
    }
    data = value_codec.encode(outputs)
    tomllib.loads(value_codec.descriptor_text(data))
    back = value_codec.decode(data)
    assert set(back) == set(outputs)
    result = compare.compare({key: Exact() for key in outputs}, outputs, back)
    assert all(output.agrees for output in result.outputs.values())


def test_the_labelled_digest_names_its_rule_and_version():
    data = value_codec.encode({"a": np.arange(3.0)})
    rule, version, digest = value_codec.label(data).split(":")
    assert (rule, version) == (value_codec.RULE, str(value_codec.CODEC_VERSION))
    assert len(digest) == 64
    assert value_codec.label(data[:-1] + bytes([data[-1] ^ 1])) != value_codec.label(data)
