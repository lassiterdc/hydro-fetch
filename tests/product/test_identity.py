"""Identity: merge order, final marks, history and reconstruction from the artifact alone."""

from __future__ import annotations

import pytest
import xarray as xr

from hydro_fetch.product.container import write_netcdf, write_zarr
from hydro_fetch.product.identity import (
    Identity,
    IdentityError,
    MethodStep,
    Parent,
    SourceEntry,
    derive,
    history,
    merge,
    reconstruct_identity,
)

JAN = ["2026-01-01T00:00Z", "2026-02-01T00:00Z"]
FEB = ["2026-02-01T00:00Z", "2026-03-01T00:00Z"]
BOTH = [JAN[0], FEB[1]]


def retrieved(dataset, version, span, variables=("rain",), arose="observed"):
    source = SourceEntry(dataset, version, arose)
    return Parent(Identity.from_source(source, variables), {"valid_time": span}, "source")


def final_marks(identity):
    return [entry.final for entry in identity.entries if entry.final]


def test_merge_gives_one_serialization_for_any_parent_order():
    parents = [retrieved("b", "1", JAN), retrieved("a", "1", FEB), retrieved("c", "1", JAN, ("temp",))]
    first = merge(parents).fields()
    assert merge(parents[::-1]).fields() == first
    assert merge([parents[1], parents[2], parents[0]]).fields() == first


def test_merge_of_365_equal_parents_equals_one():
    parent = retrieved("mrms", "12", JAN)
    assert merge([parent] * 365) == merge([parent])


def test_merge_of_one_source_over_many_spans_records_no_ranges():
    days = [retrieved("mrms", "12", [f"2026-01-{day:02d}", f"2026-01-{day + 1:02d}"]) for day in range(1, 20)]
    assert final_marks(merge(days)) == final_marks(days[0].identity)


def test_merge_keeps_swapped_roles_apart():
    a = retrieved("a", "1", JAN).identity
    b = retrieved("b", "1", JAN).identity
    step = MethodStep("correct", "ratio", produces=("rain",))

    def run(target, reference):
        parents = [Parent(target, role="target"), Parent(reference, role="reference")]
        return derive(parents, [step], variables=["rain"])

    assert run(a, b).steps[0].inputs == {"target": (a.sources[0].key,), "reference": (b.sources[0].key,)}
    assert run(a, b).fields() != run(b, a).fields()


def test_merge_orders_steps_after_their_inputs_and_chains_later_steps():
    steps = [MethodStep("z", "1", produces=("rain",)), MethodStep("a", "1", produces=("rain",))]
    identity = derive([retrieved("a", "1", JAN)], steps, variables=["rain"])
    first, second = identity.steps
    assert (first.decision, second.decision) == ("z", "a")
    assert second.inputs == {"input": (first.key,)}
    assert [entry.key for entry in identity.entries if entry.final] == [second.key]
    assert merge([Parent(identity)] * 2) == identity


def test_merge_refuses_a_key_that_does_not_match_its_content():
    fields = retrieved("a", "1", JAN).identity.fields()
    with pytest.raises(IdentityError):
        Identity.from_fields(fields["source_list"].replace('"version":"1"', '"version":"2"'), fields["step_list"])


def test_merge_refuses_coverage_it_cannot_record():
    parents = [retrieved("a", "1", JAN, ("rain",)), retrieved("a", "1", FEB, ("temp",))]
    with pytest.raises(IdentityError):
        merge(parents)


def test_final_marks_both_raw_and_corrected_rainfall():
    raw = retrieved("mrms", "12", JAN, ("rain_raw",))
    reference = Parent(retrieved("aorc", "1", JAN, ("rain_ref",)).identity, {"valid_time": JAN}, "reference")
    step = MethodStep("correct", "ratio", produces=("rain_corrected",))
    corrected = derive([raw, reference], [step], variables=["rain_corrected"], extent={"valid_time": JAN})
    both = derive(
        [raw, Parent(corrected, {"valid_time": JAN})],
        variables=["rain_raw", "rain_corrected"],
        extent={"valid_time": JAN},
    )
    marks = {type(entry).__name__: entry.final for entry in both.entries if entry.final}
    assert marks["SourceEntry"].variables == ("rain_raw",)
    assert marks["MethodStep"].variables == ("rain_corrected",)
    assert not marks["SourceEntry"].ranges and not marks["MethodStep"].ranges


def joined():
    return derive(
        [retrieved("mrms", "11", JAN), retrieved("mrms", "12", FEB)],
        variables=["rain"],
        extent={"valid_time": BOTH},
    )


def test_final_marks_of_a_two_version_join_record_each_range():
    ranges = {source.version: source.final.ranges for source in joined().sources if source.final}
    assert ranges == {"11": {"valid_time": [JAN]}, "12": {"valid_time": [FEB]}}


def test_history_returns_one_version_for_a_span_inside_it():
    found = history(joined(), "rain", {"valid_time": ["2026-01-05T00:00Z", "2026-01-09T00:00Z"]})
    assert [source.version for source in found.sources] == ["11"]
    assert found.covered


def test_history_returns_both_versions_across_the_join_and_names_what_is_uncovered():
    assert len(history(joined(), "rain", {"valid_time": BOTH}).sources) == 2
    beyond = history(joined(), "rain", {"valid_time": [JAN[0], "2026-04-01T00:00Z"]})
    assert beyond.uncovered == {"valid_time": [[FEB[1], "2026-04-01T00:00Z"]]}
    assert not beyond.sources
    assert not history(joined(), "temp").covered


def test_history_follows_a_step_to_its_sources():
    step = MethodStep("resample", "sum", produces=("rain",))
    identity = derive([retrieved("a", "1", JAN)], [step], variables=["rain"])
    found = history(identity, "rain")
    assert [entry.dataset for entry in found.sources] == ["a"]
    assert [entry.decision for entry in found.steps] == ["resample"]


def test_final_marks_are_limited_to_what_a_subset_holds():
    subset = derive([Parent(joined(), {"valid_time": BOTH})], variables=["rain"], extent={"valid_time": JAN})
    assert [source.version for source in subset.sources] == ["11"]
    assert subset == derive([retrieved("mrms", "11", JAN)], variables=["rain"], extent={"valid_time": JAN})


def test_final_marks_cover_every_held_variable_or_refuse():
    with pytest.raises(IdentityError):
        derive([retrieved("a", "1", JAN)], variables=["rain", "other"])


@pytest.mark.parametrize(("write", "name"), [(write_netcdf, "a.nc"), (write_zarr, "a.zarr")])
def test_reconstruct_identity_from_a_renamed_artifact(tmp_path, write, name):
    step = MethodStep("resample", "sum", settings={"minutes": 60}, produces=("rain",))
    identity = derive([retrieved("a", "1", JAN), retrieved("a", "2", FEB)], [step], variables=["rain"])
    data = xr.Dataset({"rain": ("t", [0.0, 1.0])})
    write(data, tmp_path / name, fields=identity.fields(), record="{}")
    renamed = tmp_path / "renamed"
    (tmp_path / name).rename(renamed)
    assert list(tmp_path.iterdir()) == [renamed]
    assert reconstruct_identity(renamed) == identity
