"""Review tests of the features fact and the margins of one role."""

from __future__ import annotations

from datetime import date

import pytest

from hydro_fetch.product.options import RegistryError, days_read, margin_days, resolve
from tests.product.test_feature_facts import DIGEST, SPAN, _load, _option


def test_days_read_widens_the_span_of_a_later_step_by_the_margins_of_an_earlier_one(tmp_path):
    day = _option(margins={"input": {"cells": 0, "days_before": 1, "days_after": 0}})
    month = _option(margins={"input": {"cells": 0, "whole_period": "P1M"}})
    registry = _load(tmp_path, day=day, month=month)
    first = resolve("reducer", "day", registry=registry)
    second = resolve("reducer", "month", registry=registry)
    # The last step is widened first: the month, then the day before it.
    assert days_read([first, second], SPAN, registry=registry) == (date(2024, 6, 30), date(2024, 7, 31))
    assert margin_days(second, "input", SPAN, registry=registry) == (date(2024, 7, 1), date(2024, 7, 31))


def test_an_option_that_is_not_supported_cannot_state_features(tmp_path):
    option = {
        "text": "an entry of a test",
        "state": "ruled_out",
        "reason": "not wanted",
        "features": {"cells": "holds_point", "setting": "digest"},
        "settings": {"digest": DIGEST},
    }
    with pytest.raises(RegistryError, match="features"):
        _load(tmp_path, over=option)
