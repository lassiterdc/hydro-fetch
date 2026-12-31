"""Hooks over the corpus tests: the environment check, waiting marks, and the run report.

Before any corpus test runs, the interpreter's packages, Python, machine type and process settings
are compared with the lock and ``settings.toml`` of the environment it names. On a
difference the selected corpus tests are replaced by one item that fails with VOID and names the
differences. Every table under ``tests/equivalence/new_code`` is read, not only the tables of
systems with a selected test, so a broken table or an entry in the wrong system's table fails the
run. A test whose legacy item has no entry in ``tests/equivalence/new_code/{system}.py``
gets a strict expected-failure mark that accepts only ``NotRegisteredError``, so one entry leaves
the other items waiting. Every test applies the calculation settings and restores the
earlier ones; a setting that does not read back gives VOID. The outcomes are counted per system in
``.equivalence/report.json``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hydro_fetch.equivalence import environment, reference_values, register
from hydro_fetch.equivalence import failure_report as report
from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.product import record as product_record

ROOT = Path(__file__).resolve().parents[3]
CORPUS = Path(__file__).resolve().parent
_STATE: dict[str, Any] = {}


@pytest.fixture(autouse=True)
def _version_of_the_source_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """The comparison environments run the source without installing it, so no version is known.

    A record refuses an unknown version, and the values compared do not depend on it.
    """
    if product_record.__version__ == "unknown":
        monkeypatch.setattr(product_record, "__version__", "0+comparison")


class CorpusErrorItem(pytest.Item):
    """One item standing in for corpus tests: the environment VOID or a table error."""

    equivalence_corpus = True

    def __init__(
        self,
        *args: Any,
        error: BaseException,
        system: str | None = None,
        environment_void: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._error = error
        self.equivalence_system = system
        self.equivalence_environment_void = environment_void

    def runtest(self) -> None:
        pytest.fail(str(self._error), pytrace=False)

    def reportinfo(self) -> tuple[Path, int, str]:
        return Path(str(self.config.rootpath)), 0, "equivalence corpus"


def _is_corpus(item: pytest.Item) -> bool:
    if getattr(item, "equivalence_corpus", False):
        return True
    path = getattr(item, "path", None)
    if path is None:
        return False
    try:
        return Path(path).resolve().is_relative_to(CORPUS)
    except OSError:
        return False


def _error_item(
    session: pytest.Session,
    name: str,
    error: BaseException,
    *,
    system: str | None = None,
    environment_void: bool = False,
) -> CorpusErrorItem:
    return CorpusErrorItem.from_parent(
        session,
        name=name,
        error=error,
        system=system,
        environment_void=environment_void,
        path=CORPUS / "conftest.py",
    )


def _replace(items: list[pytest.Item], removed: list[pytest.Item], inserted: list[pytest.Item]) -> None:
    removed_ids = {id(item) for item in removed}
    built: list[pytest.Item] = []
    placed = False
    for item in items:
        if id(item) in removed_ids:
            if not placed:
                built.extend(inserted)
                placed = True
            continue
        built.append(item)
    if not placed:
        built.extend(inserted)
    items[:] = built


def _chain_metadata() -> tuple[dict[str, tuple[str, ...]], str | None]:
    """The chains' named systems read from the corpus chains module, and any read error."""
    path = CORPUS / "chains.py"
    if not path.is_file():
        return {}, None
    try:
        module = reference_values.load_module_file(path, prefix="_corpus_chains")
    except reference_values.ReferenceValueError as error:
        return {}, f"{path}: cannot be read for chains: {error}"
    except Exception as error:
        return {}, f"{path}: cannot be read for chains: {type(error).__name__}: {error}"
    declared = getattr(module, "CHAINS", None)
    if not isinstance(declared, dict):
        return {}, f"{path}: declares no CHAINS table"
    found: dict[str, tuple[str, ...]] = {}
    for name, entry in declared.items():
        named = entry.get("systems") if isinstance(entry, dict) else None
        if not isinstance(named, list | tuple) or not named or not all(isinstance(s, str) for s in named):
            return {}, f"{path}: chain {name!r} declares no systems"
        found[str(name)] = tuple(named)
    return found, None


def _chain_name_of_test(name: str) -> str | None:
    return name.removeprefix("test_chain_") if name.startswith("test_chain_") else None


def _install_registration_reader(lines: tuple[tuple[int, int], ...] = ()) -> None:
    """Make the equivalence decorator read registration through the table, not table text."""
    from hydro_fetch.equivalence import licence

    _STATE["registration_reader"] = licence.new_code_registered

    def registered(root: Path, item: str) -> bool:
        return red.registered(root, item, lines=lines)

    licence.new_code_registered = registered


def _restore_registration_reader() -> None:
    previous = _STATE.pop("registration_reader", None)
    if previous is None:
        return
    from hydro_fetch.equivalence import licence

    licence.new_code_registered = previous


def _reset() -> None:
    _restore_registration_reader()
    _STATE.clear()
    _STATE.update(
        {
            "report": None,
            "systems": {},
            "retrofit": {},
            "waiting": set(),
            "observed": {},
            "item_systems": {},
            "lines": {},
        }
    )
    report.clear_accepted_corrections()


def pytest_configure(config: pytest.Config) -> None:
    _reset()


def pytest_unconfigure(config: pytest.Config) -> None:
    _restore_registration_reader()


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(session: pytest.Session, config: pytest.Config, items: list[pytest.Item]) -> None:
    selected = [item for item in items if _is_corpus(item)]
    if not selected:
        return
    _reset()
    try:
        known = red.registered_systems(ROOT)
    except Exception as error:
        _STATE["report"] = red.RunReport.empty(())
        _replace(items, selected, [_error_item(session, "register-error", error)])
        return
    run_report = red.RunReport.empty(sorted(known))
    _STATE["report"] = run_report
    try:
        mismatches = environment.compare(environment.current_name()) + reference_values.environment_differences(ROOT)
    except Exception as error:
        cause = f"the environment cannot be compared: {type(error).__name__}: {error}"
        run_report.record_environment_void([cause])
        void = _error_item(
            session,
            "environment-void",
            report.VoidError(report.void(cause)),
            environment_void=True,
        )
        _replace(items, selected, [void])
        return
    if mismatches:
        run_report.record_environment_void(mismatches)
        void = _error_item(
            session,
            "environment-void",
            report.VoidError(report.void(red.environment_void(mismatches))),
            environment_void=True,
        )
        _replace(items, selected, [void])
        return
    try:
        red.check_tables(ROOT, known)
    except red.TableError as error:
        _replace(items, selected, [_error_item(session, "table-files", error)])
        return
    chain_systems, chain_error = _chain_metadata()
    if chain_error is not None:
        _replace(items, selected, [_error_item(session, "chain-table", red.TableError(chain_error))])
        return
    complete = {record.name for record in register.system_records(ROOT) if record.complete}
    try:
        item_systems = red.systems_by_item(ROOT)
        rows = red.item_rows(ROOT)
    except Exception as error:
        _replace(items, selected, [_error_item(session, "register-error", error)])
        return
    _STATE["item_systems"] = item_systems
    needed: dict[str, list[tuple[pytest.Item, str, tuple[tuple[int, int], ...]]]] = {}
    unattributed: list[tuple[pytest.Item, str]] = []
    for item in selected:
        obj = getattr(item, "obj", None)
        key = red.item_of(obj)
        if key is None:
            stem = Path(str(getattr(item, "path", ""))).stem
            _STATE["systems"][item.nodeid] = (stem,) if stem in known else ()
            continue
        lines = red.lines_of(obj) or ()
        row = rows.get(key)
        owner = register.owner_of(row, lines) if row is not None else None
        if row is None or owner is None or not owner.system:
            unattributed.append((item, key))
            continue
        system = owner.system
        _STATE["lines"][item.nodeid] = lines
        chain_name = _chain_name_of_test(item.name)
        chain = chain_systems.get(chain_name) if chain_name is not None else None
        if chain is None:
            _STATE["systems"][item.nodeid] = (system,)
        else:
            _STATE["waiting"].add(item.nodeid)
            _STATE["systems"][item.nodeid] = (system,) if set(chain) <= complete else ()
        needed.setdefault(system, []).append((item, key, lines))
    replacements: list[tuple[list[pytest.Item], CorpusErrorItem]] = []
    if unattributed:
        keys = ", ".join(sorted({key for _, key in unattributed}))
        error = red.TableError(f"items with no register system: {keys}")
        item = _error_item(session, "unattributed-items", error)
        replacements.append(([entry for entry, _ in unattributed], item))
    readings: dict[str, red.Table] = {}
    table_errors: dict[str, BaseException] = {}
    for system in sorted(set(known) | set(needed)):
        table_file = ROOT / red.NEW_CODE / f"{system}.py"
        if system not in needed and not table_file.is_file():
            continue
        try:
            readings[system] = red.read_table(ROOT, system)
        except Exception as error:
            table_errors[system] = error
    for system, error in table_errors.items():
        item = _error_item(session, f"table-error-{system}", error, system=system)
        replacements.append(([entry for entry, _, _ in needed.get(system, [])], item))
    for removed, replacement in replacements:
        _replace(items, removed, [replacement])
    for system, pairs in needed.items():
        table = readings.get(system)
        if table is None:
            continue
        for item, key, lines in pairs:
            found = table.get(key, lines)
            if found is None:
                item.add_marker(red.waiting_mark(key, lines))
                _STATE["waiting"].add(item.nodeid)
            else:
                _STATE["retrofit"][item.nodeid] = found.retrofit


def pytest_runtest_setup(item: pytest.Item) -> None:
    """Read registration through the table only while a corpus test runs."""
    if _is_corpus(item):
        _install_registration_reader(_STATE.get("lines", {}).get(item.nodeid, ()))
    else:
        _restore_registration_reader()


def pytest_runtest_teardown(item: pytest.Item) -> None:
    if _is_corpus(item):
        _restore_registration_reader()


@pytest.fixture(autouse=True)
def _equivalence_calculation_settings() -> Any:
    with red.calculation_settings():
        yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]) -> Any:
    outcome = yield
    result = outcome.get_result()
    if not _is_corpus(item):
        return
    observed = _STATE["observed"].setdefault(item.nodeid, {})
    error = call.excinfo.value if call.excinfo is not None else None
    observed[result.when] = (result, error)
    if result.when == "teardown":
        _record_outcome(item)


def _exception_outcome(error: BaseException | None) -> str:
    if isinstance(error, report.VoidError):
        return "VOID"
    return "failed"


def _classify(nodeid: str, setup: Any, call: Any, teardown: Any) -> str:
    setup_result, setup_error = setup
    call_result, call_error = call
    teardown_result, teardown_error = teardown
    if setup_result is not None and setup_result.failed:
        return _exception_outcome(setup_error)
    if setup_result is not None and setup_result.skipped:
        if hasattr(setup_result, "wasxfail") and nodeid in _STATE["waiting"]:
            return "waiting"
        return "skipped"
    if call_result is not None:
        if call_result.failed:
            return _exception_outcome(call_error)
        if call_result.skipped:
            if hasattr(call_result, "wasxfail") and nodeid in _STATE["waiting"]:
                return "waiting"
            return "skipped"
    if teardown_result is not None and teardown_result.failed:
        return _exception_outcome(teardown_error)
    if call_result is not None and call_result.passed:
        if _STATE["retrofit"].get(nodeid, False):
            return "retrofit"
        return "passed"
    return "skipped"


def _record_outcome(item: pytest.Item) -> None:
    observed = _STATE["observed"].pop(item.nodeid, {})
    outcome = _classify(
        item.nodeid,
        observed.get("setup", (None, None)),
        observed.get("call", (None, None)),
        observed.get("teardown", (None, None)),
    )
    if getattr(item, "equivalence_environment_void", False):
        return
    run_report = _STATE.get("report")
    if run_report is None:
        return
    systems = _STATE["systems"].get(item.nodeid)
    if not systems:
        single = getattr(item, "equivalence_system", None)
        systems = (single,) if single else ()
    for system in systems:
        run_report.record(system, outcome)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    run_report = _STATE.get("report")
    if run_report is None:
        return
    systems = _STATE.get("item_systems") or {}
    if not systems:
        try:
            systems = red.systems_by_item(ROOT)
        except Exception:
            systems = {}
    for correction in report.accepted_corrections():
        system = systems.get(correction.item)
        if system is not None:
            run_report.record_correction(system)
    run_report.write(red.report_path(ROOT))
    _restore_registration_reader()
