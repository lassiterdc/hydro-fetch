"""The claim on a raw store: one winner, an end that sticks, and the two-machine probe."""

from __future__ import annotations

import errno
import json
import multiprocessing
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from hydro_fetch.acquisition import claim_check
from hydro_fetch.acquisition.claim import (
    ClaimEndedError,
    ClaimError,
    NoHardLinksError,
    StoreClaimed,
    claim_store,
    claimed,
    give_back,
    join_claim,
    require,
    state_ended,
)

_ROUNDS = 200
_SRC = Path(__file__).resolve().parents[2] / "src"


def _env() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(_SRC) if not existing else f"{_SRC}{os.pathsep}{existing}"
    return env


def _race_worker(rank, plan, barrier, queue):
    for index, (root, run) in enumerate(plan):
        barrier.wait(timeout=120)
        try:
            claim = claim_store(root, run)
        except StoreClaimed as exc:
            recorded = json.loads((Path(root) / "claims" / f"{exc.holder.number}.json").read_text())
            queue.put(
                (
                    rank,
                    index,
                    "refused",
                    {
                        "lost_creation": exc.lost_creation,
                        "run": exc.run,
                        "host": exc.host,
                        "time": exc.time,
                        "message": str(exc),
                        "holder_start": exc.holder.start,
                        "file_start": recorded["start"],
                    },
                )
            )
        else:
            queue.put(
                (
                    rank,
                    index,
                    "won",
                    {
                        "lost_creation": False,
                        "run": claim.run,
                        "host": claim.host,
                        "time": claim.time,
                        "message": "",
                        "holder_start": claim.start,
                        "file_start": claim.start,
                    },
                )
            )
        barrier.wait(timeout=120)


def _run_race(base: Path, same_run: bool) -> None:
    plans = []
    for rank in (0, 1):
        plan = []
        for index in range(_ROUNDS):
            root = str(base / f"round-{index:05d}")
            run = "run-a" if same_run or rank == 0 else "run-b"
            plan.append((root, run))
        plans.append(plan)
    context = multiprocessing.get_context("fork")
    barrier = context.Barrier(3)
    queue = context.Queue()
    processes = [context.Process(target=_race_worker, args=(rank, plans[rank], barrier, queue)) for rank in (0, 1)]
    for process in processes:
        process.start()
    try:
        for index in range(_ROUNDS):
            barrier.wait(timeout=60)
            by_rank = {}
            for _ in range(2):
                rank, got_index, outcome, payload = queue.get(timeout=60)
                assert got_index == index
                by_rank[rank] = (outcome, payload)
            barrier.wait(timeout=60)
            winners = [rank for rank, (outcome, _) in by_rank.items() if outcome == "won"]
            assert len(winners) == 1, f"round {index}: {by_rank}"
            loser = 1 - winners[0]
            winner_outcome, winner_payload = by_rank[winners[0]]
            loser_outcome, loser_payload = by_rank[loser]
            assert winner_outcome == "won"
            assert loser_outcome == "refused"
            assert loser_payload["run"] == winner_payload["run"]
            assert winner_payload["run"] in loser_payload["message"]
            assert loser_payload["host"] == winner_payload["host"] == socket.gethostname()
            assert winner_payload["host"] in loser_payload["message"]
            assert loser_payload["time"] == winner_payload["time"]
            assert winner_payload["time"] in loser_payload["message"]
            assert loser_payload["holder_start"] == loser_payload["file_start"]
            assert loser_payload["holder_start"] == winner_payload["holder_start"]
    finally:
        for process in processes:
            process.join(timeout=60)
            if process.is_alive():
                process.terminate()
    assert [process.exitcode for process in processes] == [0, 0]


def test_two_processes_starting_together_have_one_winner_for_two_runs(tmp_path):
    _run_race(tmp_path, same_run=False)


def test_two_processes_starting_together_have_one_winner_for_one_run_started_twice(tmp_path):
    _run_race(tmp_path, same_run=True)


def test_claim_refuses_while_open_and_names_the_holder(tmp_path):
    root = tmp_path / "store"
    claim = claim_store(root, "run-a")
    assert claim.number == 1
    assert claim.run == "run-a"
    assert claim.host == socket.gethostname()
    assert claim.process == os.getpid()
    assert claim.time.endswith("Z")
    with pytest.raises(StoreClaimed) as caught:
        claim_store(root, "run-a")
    assert caught.value.run == "run-a"
    assert caught.value.host == socket.gethostname()
    assert caught.value.time == claim.time
    assert "run-a" in str(caught.value)
    assert socket.gethostname() in str(caught.value)
    assert claim.time in str(caught.value)


def test_two_starts_of_one_run_differ_in_the_start_mark(tmp_path):
    root = tmp_path / "store"
    first = claim_store(root, "run-a")
    give_back(first)
    second = claim_store(root, "run-a")
    assert second.number == 2
    assert second.start != first.start


def test_claimed_gives_back_on_success_and_on_failure(tmp_path):
    root = tmp_path / "store"
    with claimed(root, "run-a") as claim:
        assert claim.number == 1
        require(claim)
        assert (root / "claims" / "1.json").is_file()
        assert not (root / "claims" / "1.end.json").exists()
    assert (root / "claims" / "1.end.json").is_file()
    with pytest.raises(ClaimEndedError):
        require(claim)
    with pytest.raises(RuntimeError), claimed(root, "run-b") as claim_b:
        assert claim_b.number == 2
        raise RuntimeError("run failed")
    assert (root / "claims" / "2.end.json").is_file()
    third = claim_store(root, "run-b")
    assert third.number == 3
    # claims are never deleted
    for number in (1, 2, 3):
        assert (root / "claims" / f"{number}.json").is_file()
    assert (root / "claims" / "3.end.json").exists() is False


def test_killed_run_is_refused_until_its_end_is_stated(tmp_path):
    root = tmp_path / "store"
    killed = claim_store(root, "run-a")
    with pytest.raises(StoreClaimed) as caught:
        claim_store(root, "run-b")
    assert caught.value.run == "run-a"
    assert caught.value.host == socket.gethostname()
    assert caught.value.time == killed.time
    state_ended(root, killed.number, "dana")
    assert (root / "claims" / f"{killed.number}.end.json").is_file()
    fresh = claim_store(root, "run-a")
    assert fresh.number == killed.number + 1
    assert fresh.start != killed.start
    require(fresh)


def test_repeated_statement_does_not_end_a_newer_claim(tmp_path):
    root = tmp_path / "store"
    first = claim_store(root, "run-a")
    state_ended(root, first.number, "dana")
    second = claim_store(root, "run-a")
    assert second.number == 2
    end_file = root / "claims" / f"{first.number}.end.json"
    before = end_file.read_bytes()
    state_ended(root, first.number, "dana")
    state_ended(root, first.number, "someone-else")
    assert end_file.read_bytes() == before
    require(second)
    with pytest.raises(StoreClaimed):
        claim_store(root, "run-b")
    give_back(second)
    assert claim_store(root, "run-b").number == 3


def test_state_ended_refuses_a_number_with_no_claim(tmp_path):
    root = tmp_path / "store"
    claim_store(root, "run-a")
    with pytest.raises(ClaimError):
        state_ended(root, 9, "dana")
    with pytest.raises(ValueError):
        state_ended(root, 1, "")
    with pytest.raises(ValueError):
        state_ended(root, 0, "dana")


def test_join_claim_returns_the_open_claim_of_that_run_only(tmp_path):
    root = tmp_path / "store"
    assert join_claim(root, "run-a") is None
    claim = claim_store(root, "run-a")
    assert join_claim(root, "run-a") == claim
    assert join_claim(root, "run-b") is None
    state_ended(root, claim.number, "dana")
    assert join_claim(root, "run-a") is None


def test_a_file_system_without_hard_links_is_refused_by_name(tmp_path, monkeypatch):
    root = tmp_path / "store"

    def no_link(*_args):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "link", no_link)
    with pytest.raises(NoHardLinksError) as caught:
        claim_store(root, "run-a")
    assert "hard link" in str(caught.value).lower()
    claims = root / "claims"
    assert not (claims / "1.json").exists()
    assert list(claims.iterdir()) == []


def test_bad_names_are_refused(tmp_path):
    for bad in ("", "a/b", "..", ".", "run name", "run\n", "run-1/.."):
        with pytest.raises(ValueError):
            claim_store(tmp_path / "store", bad)
    assert not (tmp_path / "store").exists()


def test_two_machine_command_runs_locally_and_one_host_gives_no_verdict(tmp_path):
    directory = tmp_path / "probe"
    env = _env()
    command = [sys.executable, "-m", "hydro_fetch.acquisition.claim_check", "run", str(directory)]
    processes = [
        subprocess.Popen(
            [*command, "--rank", str(rank), "--starts", "20"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for rank in (0, 1)
    ]
    for process in processes:
        out, err = process.communicate(timeout=120)
        assert process.returncode == 0, (out, err)
    summary = subprocess.run(
        [sys.executable, "-m", "hydro_fetch.acquisition.claim_check", "summary", str(directory)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert summary.returncode == 3, (summary.stdout, summary.stderr)
    lines = summary.stdout.strip().splitlines()
    assert lines[-1] == "no verdict"
    assert socket.gethostname() in summary.stdout
    for rank in (0, 1):
        data = json.loads((directory / f"result-{rank}.json").read_text())
        assert data["rank"] == rank
        assert data["host"] == socket.gethostname()
        assert data["starts"] == 20
        assert len(data["results"]) == 20
    left = json.loads((directory / "result-0.json").read_text())["results"]
    right = json.loads((directory / "result-1.json").read_text())["results"]
    for a, b in zip(left, right, strict=True):
        assert (a == "won") + (b == "won") == 1


def _write_result(directory: Path, rank: int, host: str, starts: int, results: list[str]) -> None:
    data = {"schema": 1, "rank": rank, "host": host, "starts": starts, "results": results}
    (directory / f"result-{rank}.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(
    ("left", "right", "text", "code"),
    [
        # Two winners of one start are proof enough, whatever else is lacking.
        (("h1", 2, ["won", "won"]), ("h2", 2, ["won", "won"]), "not supported", 0),
        (("h1", 2, ["won", "won"]), ("h2", 2, ["won", "lost"]), "not supported", 0),
        # A result file with fewer starts than asked for gives no verdict.
        (("h1", 3, ["won", "won", "won"]), ("h2", 3, ["lost"]), "no verdict", 3),
        # Both files name the same host.
        (("same", 2, ["won", "won"]), ("same", 2, ["lost", "lost"]), "no verdict", 3),
        # A start had no winner.
        (("h1", 2, ["won", "refused"]), ("h2", 2, ["lost", "refused"]), "not supported", 0),
        # No start was lost at the creation of the claim, so the two never met.
        (("h1", 2, ["won", "won"]), ("h2", 2, ["refused", "refused"]), "no verdict", 3),
        # Exactly one winner in every start and at least one lost at the creation.
        (("h1", 2, ["won", "lost"]), ("h2", 2, ["lost", "won"]), "supported", 0),
    ],
)
def test_summary_gives_each_verdict_of_the_table(tmp_path, left, right, text, code):
    for rank, (host, starts, results) in enumerate((left, right)):
        _write_result(tmp_path, rank, host, starts, results)
    verdict = claim_check.summarize(tmp_path)
    assert verdict.text == text
    assert verdict.code == code
    assert verdict.lines[-1] == text


def test_summary_with_an_absent_or_unreadable_result_file_is_no_verdict(tmp_path):
    _write_result(tmp_path, 0, "h1", 1, ["won"])
    verdict = claim_check.summarize(tmp_path)
    assert verdict.text == "no verdict"
    assert verdict.code == 3
    (tmp_path / "result-1.json").write_text("{not json", encoding="utf-8")
    verdict = claim_check.summarize(tmp_path)
    assert verdict.text == "no verdict"
    assert verdict.code == 3


def test_summary_prints_hosts_counts_and_the_verdict_last(tmp_path, capsys):
    _write_result(tmp_path, 0, "node-a", 2, ["won", "lost"])
    _write_result(tmp_path, 1, "node-b", 2, ["lost", "won"])
    code = claim_check.main(["summary", str(tmp_path)])
    assert code == 0
    printed = capsys.readouterr().out.strip().splitlines()
    assert printed[-1] == "supported"
    assert "node-a" in printed[0] and "node-b" in printed[1]
    assert "won 1, lost 1, refused 0" in printed[0]


def test_wrong_arguments_exit_with_two(tmp_path):
    with pytest.raises(SystemExit) as caught:
        claim_check.main(["run", str(tmp_path), "--rank", "2", "--starts", "1"])
    assert caught.value.code == 2
    with pytest.raises(SystemExit) as caught:
        claim_check.main(["run", str(tmp_path), "--rank", "0", "--starts", "0"])
    assert caught.value.code == 2


def test_a_failure_to_run_the_probe_exits_with_one(tmp_path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("occupied", encoding="utf-8")
    assert claim_check.main(["run", str(blocker), "--rank", "0", "--starts", "1"]) == 1


def test_claim_check_and_records_load_without_science_packages_or_boto3():
    code = (
        "import sys\n"
        "import hydro_fetch.acquisition.claim_check\n"
        "import hydro_fetch.acquisition.records\n"
        "bad = [name for name in ('numpy', 'xarray', 'boto3') if name in sys.modules]\n"
        "print(','.join(bad))\n"
        "sys.exit(1 if bad else 0)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], env=_env(), capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
