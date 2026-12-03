from __future__ import annotations

import json

import pytest

from entsoe_snapshots import cli
from entsoe_snapshots.client import Response
from entsoe_snapshots.errors import TokenRejected

from conftest import DUMMY_TOKEN, fixture


class FakeClient:
    def __init__(self, answers):
        self.answers = answers

    def fetch(self, params):
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return Response(200, "text/xml", answer)

    def redact(self, text):
        return text.replace(DUMMY_TOKEN, "<token>")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    query_file = tmp_path / "queries.json"
    query_file.write_text(json.dumps({
        "store": "archive",
        "queries": [{"name": "test-load", "dates": ["2026-11-29"],
                     "params": {"documentType": "A65", "processType": "A16",
                                "outBiddingZone_Domain": "10YTEST-ZONE---X"}}],
    }), encoding="utf-8")
    answers = []
    seen = {}

    def make_client(token, interval):
        seen["token"] = token
        return FakeClient(answers)

    monkeypatch.setattr(cli, "make_client", make_client)
    monkeypatch.setenv("ENTSOE_API_TOKEN", DUMMY_TOKEN)
    monkeypatch.delenv("ENTSOE_SNAPSHOTS_STORE", raising=False)
    return query_file, tmp_path / "archive", answers, seen


def test_record_list_diff_as_of_round_trip(setup, capsys, tmp_path):
    query_file, archive, answers, seen = setup
    answers.extend([fixture("load_v1.xml"), fixture("load_v1_again.xml"), fixture("load_v2.xml")])
    for _ in range(3):
        assert cli.main(["record", "--config", str(query_file)]) == 0
    assert seen["token"] == DUMMY_TOKEN
    out = capsys.readouterr().out
    assert out.count("new copy") == 2 and "same as the last copy" in out

    assert cli.main(["list", "--store", str(archive), "--query", "test-load"]) == 0
    listing = capsys.readouterr().out.strip().splitlines()
    assert len(listing) == 3 and "same as" in listing[1]

    assert cli.main(["diff", "--store", str(archive), "--query", "test-load", "--day", "2026-11-29"]) == 0
    text = capsys.readouterr().out
    assert "2 changed, 0 added, 0 removed" in text
    assert "2026-11-29T01:00Z  quantity  40250 -> 40310" in text
    assert "before  fetch 1 at" in text and "after   fetch 3 at" in text

    assert cli.main(["diff", "--store", str(archive), "--query", "test-load", "--from", "1", "--to", "2", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["changes"] == []

    rows = json.loads((cli.main(["list", "--store", str(archive), "--json"]), capsys.readouterr().out)[1])
    instant = rows[1]["fetched_at"]
    out_file = tmp_path / "held.xml"
    assert cli.main(["as-of", instant, "--store", str(archive), "--query", "test-load", "--out", str(out_file)]) == 0
    assert out_file.read_bytes() == fixture("load_v1.xml")


def test_as_of_before_the_archive_began_exits_1(setup, capsys):
    query_file, archive, answers, _ = setup
    answers.append(fixture("load_v1.xml"))
    cli.main(["record", "--config", str(query_file)])
    capsys.readouterr()
    code = cli.main(["as-of", "2000-01-01T00:00:00Z", "--store", str(archive), "--query", "test-load"])
    assert code == 1
    assert "nothing before it can be recovered" in capsys.readouterr().err


def test_rejected_token_exits_3(setup, capsys):
    query_file, _, answers, _ = setup
    answers.append(TokenRejected("ENTSO-E refused the API token (HTTP 401)."))
    assert cli.main(["record", "--config", str(query_file)]) == 3
    assert "refused the API token" in capsys.readouterr().err


def test_missing_token_is_explained(tmp_path, monkeypatch, capsys):
    query_file = tmp_path / "q.json"
    query_file.write_text(json.dumps({"queries": [{"name": "x", "days": [0], "params": {"documentType": "A65"}}]}),
                          encoding="utf-8")
    monkeypatch.delenv("ENTSOE_API_TOKEN", raising=False)
    assert cli.main(["record", "--config", str(query_file), "--store", str(tmp_path / "a")]) == 1
    assert "ENTSOE_API_TOKEN" in capsys.readouterr().err


def test_list_without_archive_says_so(tmp_path, capsys):
    assert cli.main(["list", "--store", str(tmp_path / "nowhere")]) == 1
    assert "no archive" in capsys.readouterr().err
