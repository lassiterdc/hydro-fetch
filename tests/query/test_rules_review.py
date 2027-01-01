"""Review checks of the list of rules over several fields."""

from __future__ import annotations

import pytest

from hydro_fetch.query import rules
from hydro_fetch.query.machine_file import MachineFile


def test_a_machine_without_a_mode_is_refused_by_a_listed_rule_alone(monkeypatch: pytest.MonkeyPatch):
    raw = {"description": "m", "outputs_root": "/out", "stores": {}, "run": {"modes": {}}}
    with pytest.raises(ValueError, match="at least one mode"):
        MachineFile.model_validate(raw)

    monkeypatch.setattr(rules, "RULES", {})

    # `local`, `batch_job` and `1_job_many_srun_tasks` are three fields: their rule has no other place.
    MachineFile.model_validate(raw)
