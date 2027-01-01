"""A made-up dataset and its adapter over ``LocalSource``, used by the tests of the acquisition.

The source holds one folder for each day, ``{YYYY-MM-DD}/{HH}.bin``. This one file and the entry of
``registry`` are all the dataset needs.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from hydro_fetch.acquisition.source import Adapter, Answer, Asked, FoundFile
from hydro_fetch.failures import RetrievalError

ENTRY = {
    "text": "A made-up dataset of the acquisition tests.",
    "state": "supported",
    "quantities": {"rain": {"kind": "amount", "time": "period", "closing_file": "next_day"}},
    "classes": ["grid", "time_series"],
    "axes": ["valid_time", "horizontal"],
    "arose": "observed",
    "version": "1",
    "first_day": "2024-01-01",
    "grid": {"crs": "EPSG:4326", "x": [-130, -60], "y": [20, 55], "nx": 7000, "ny": 3500},
}


def registry(folder: Path, **entries: Any):
    """The shipped registry with the made-up dataset, and any other entries given."""
    import yaml

    from hydro_fetch.product import options

    raw = yaml.safe_load(Path(options.REGISTRY_PATH).read_text(encoding="utf-8"))
    raw["datasets"] = {**raw["datasets"], "made_up": ENTRY, **entries}
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "options.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return options.load_registry(path)


class MadeUp(Adapter):
    dataset = "made_up"
    waiting = timedelta(minutes=5)

    def make_source(self) -> Any:
        raise AssertionError("a test hands in the source")

    def look_up(self, asked: Asked) -> Answer:
        files: list[FoundFile] = []
        answered, holds, failed = set(), set(), []
        for day in asked.days:
            prefix = f"{day.isoformat()}/"
            try:
                listed = list(self.source().list(prefix))
            except RetrievalError as error:
                failed.append((prefix, str(error)))
                continue
            answered.add(day)
            if listed:
                holds.add(day)
            files += [
                FoundFile(item.name, item.address, (day,), "all", item.mark, length=item.length) for item in listed
            ]
        names = {item.name for item in files}
        gone = tuple(
            name
            for name, record in asked.recorded.items()
            if name not in names and {day.isoformat() for day in answered}.intersection(record.days)
        )
        return Answer(tuple(files), frozenset(answered), frozenset(holds), gone, tuple(failed))

    def unit_of(self, file: FoundFile) -> str:
        return f"{self.dataset}-{file.days[0]:%Y%m%d}"


ADAPTERS = (MadeUp,)
