from dataclasses import replace

import pytest

from hydro_fetch.product.profile import Field, load_profile
from hydro_fetch.product.transform import Disposition, TransformError, identity_map


def test_every_profile_field_has_a_disposition_for_every_class():
    profile = load_profile()
    for class_name in profile.classes:
        assert set(identity_map(class_name)) == set(profile.fields)


def test_a_core_field_without_a_rule_is_refused_by_name():
    profile = load_profile()
    added = Field("vintage", "core", "deterministic", "exact", "an entry of a test")
    with pytest.raises(TransformError, match="vintage"):
        identity_map("grid", profile=replace(profile, fields={**profile.fields, "vintage": added}))


def test_physical_and_extension_fields_follow_the_class():
    grid = identity_map("grid", stated={"units"})
    series = identity_map("time_series", stated={"feature_id"})
    assert grid["units"] is Disposition.UPDATE
    assert grid["crs"] is Disposition.CARRY
    assert grid["datum"] is grid["feature_id"] is Disposition.SUPERSEDE
    assert series["feature_id"] is Disposition.UPDATE
    assert series["feature_authority"] is Disposition.CARRY


@pytest.mark.parametrize("arguments", [("swath",), ("grid", ("colour",))])
def test_undeclared_class_or_field_is_refused(arguments):
    with pytest.raises(TransformError):
        identity_map(*arguments)


def test_a_field_the_profile_does_not_carry_is_always_updated():
    assert load_profile().fields["quantity_kind"].carried is False
    assert identity_map("grid")["quantity_kind"] is Disposition.UPDATE
    profile = load_profile()
    field = Field("unfetched", "extension", "deterministic", "exact", "an entry of a test", carried=False)
    grid = replace(profile.classes["grid"], extension_fields=("unfetched",))
    patched = replace(profile, fields={**profile.fields, "unfetched": field}, classes={**profile.classes, "grid": grid})
    assert identity_map("grid", profile=patched)["unfetched"] is Disposition.UPDATE
