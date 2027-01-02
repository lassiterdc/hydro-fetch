"""The comparison of what is served with the folder, against a local web server."""

from __future__ import annotations

import json
import shutil
import threading
from collections.abc import Callable, Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from .test_versions import PAGES, compare_served, make_result, versions


class Handler(SimpleHTTPRequestHandler):
    """A folder as a host serves it; `redirect` may send a request elsewhere first."""

    def __init__(self, *args, redirect: Callable[[str], str | None] | None = None, **kwargs):
        self.redirect = redirect
        super().__init__(*args, **kwargs)

    def do_GET(self):  # noqa: N802 (the name the server calls)
        target = self.redirect(self.path.partition("?")[0]) if self.redirect else None
        if target is None:
            super().do_GET()
            return
        self.send_response(302)
        self.send_header("Location", target)
        self.end_headers()

    def list_directory(self, path):
        self.send_error(404)  # a host lists no folder

    def log_message(self, *args):
        pass


@pytest.fixture
def serve() -> Iterator[Callable[..., str]]:
    """Serve a folder and give its address."""
    servers = []

    def start(folder: Path, redirect: Callable[[str], str | None] | None = None) -> str:
        folder.mkdir(parents=True, exist_ok=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(folder), redirect=redirect))
        servers.append(server)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        return f"http://127.0.0.1:{server.server_address[1]}/"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def published(tmp_path: Path, dev_pages: dict[str, str] | None = None) -> Path:
    """The folder of the development copy and one release."""
    dev = make_result(tmp_path / "dev", "dev", dev_pages)
    release = make_result(tmp_path / "release", "0.1.0")
    versions.assemble(dev, {"0.1.0": release}, tmp_path / "out")
    return tmp_path / "out"


def copy_of(result: Path, target: Path) -> Path:
    shutil.copytree(result / "site", target)
    return target


def test_the_folder_as_it_is_passes(tmp_path, serve):
    result = published(tmp_path)
    assert compare_served.compare(result, serve(result / "site")) == {"findings": [], "failures": []}


@pytest.mark.parametrize(
    "name", ["dev/guide/index.html", "0.1.0/_images/map.png", "dev/data/values.csv", "dev/searchindex.js"]
)
@pytest.mark.parametrize("kind", ["missing", "altered"])
def test_a_missing_or_altered_file_fails(tmp_path, serve, name, kind):
    result = published(tmp_path)
    served = copy_of(result, tmp_path / "served")
    if kind == "missing":
        (served / name).unlink()
    else:
        (served / name).write_bytes(b"something else")
    address, output = serve(served), tmp_path / "report.json"
    assert compare_served.main([str(result), "--address", address, "--output", str(output)]) == 1
    (finding,) = json.loads(output.read_text(encoding="utf-8"))["findings"]
    assert (finding["address"], finding["kind"]) == (name, kind)
    assert (finding["served"] is None) == (kind == "missing")


def test_a_link_into_an_older_release_has_to_lead_to_a_page(tmp_path, serve):
    pages = PAGES | {"index.html": "<a href='../0.1.0/guide/'>kept</a> <a href='/0.1.0/gone/'>gone</a>"}
    result = published(tmp_path, pages)
    failures = compare_served.compare(result, serve(result / "site"))["failures"]
    assert len(failures) == 1 and "0.1.0/gone/" in failures[0] and "404" in failures[0]


@pytest.mark.parametrize("gone", ["en/latest/usage/index.html", "dev/index.html", "0.1.0/index.html"])
def test_old_addresses_and_listed_versions_have_to_lead_to_a_page(tmp_path, serve, gone):
    result = published(tmp_path)
    served = copy_of(result, tmp_path / "served")
    (served / gone).unlink()
    assert compare_served.compare(result, serve(served))["failures"]


def test_an_old_address_whose_leading_page_points_nowhere_fails(tmp_path, serve):
    result = published(tmp_path)
    served = copy_of(result, tmp_path / "served")
    shutil.rmtree(served / "0.1.0" / "guide")
    failures = compare_served.compare(result, serve(served))["failures"]
    assert any("en/latest/usage/" in failure for failure in failures)


def test_a_host_that_answers_for_an_absent_address_fails(tmp_path, serve):
    result = published(tmp_path)
    address = serve(result / "site", lambda path: "/" if path.startswith("/no-such-version") else None)
    failures = compare_served.compare(result, address)["failures"]
    assert len(failures) == 1 and "must not exist" in failures[0]


def forwarding(new: str) -> Callable[[str], str | None]:
    return lambda path: f"{new}en/latest/{path.removeprefix('/en/latest/')}" if path.startswith("/en/latest/") else None


def test_forwarded_old_addresses_have_to_end_at_their_new_pages(tmp_path, serve):
    result = published(tmp_path)
    new = serve(result / "site")
    olds = ["", "usage/"]
    assert compare_served.forwarded(f"{serve(tmp_path / 'old', forwarding(new))}en/latest/", new, olds) == []
    to_the_root = serve(tmp_path / "root", lambda path: new if path.startswith("/en/latest/") else None)
    (problem,) = compare_served.forwarded(f"{to_the_root}en/latest/", new, olds)
    assert "usage/" in problem
    arguments = [str(result), "--address", new, "--forwarded", f"{to_the_root}en/latest/"]
    assert compare_served.main(arguments) == 1
