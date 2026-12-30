"""Which waiting listings a run scores, and what happens to a page that was refused."""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest
import requests

from sourcer import db, score_listings
from sourcer.apply import verify
from sourcer.apply.recheck import Official

BUSY = "workday fetch failed: 429 Client Error: Too Many Requests for url: https://a.wd1.x.com/y"


def add(conn: sqlite3.Connection, posting_row: Any, title: str, **over: Any) -> int:
    fields = {
        "score": None,
        "source": "simplify",
        "location": "New York, NY",
        "employment_type": "full time",
        "url": f"https://example.com/{title.replace(' ', '-')}",
        **over,
    }
    db.insert_posting(conn, posting_row(title=title, **fields))
    conn.commit()
    return int(conn.execute("SELECT max(id) FROM postings").fetchone()[0])


def picked(conn: sqlite3.Connection, limit: int) -> list[str]:
    return [r["title"] for r in score_listings.select_rows(conn, limit)]


def test_internships_the_policy_refuses_do_not_keep_full_time_roles_out(
    tmp_db: sqlite3.Connection, posting_row: Any
) -> None:
    for i in range(12):  # more than four times the limit, all too old to score
        add(
            tmp_db,
            posting_row,
            f"Old Intern {i}",
            employment_type="intern",
            posted_at="2000-01-01",
        )
    # older still, so any window of the newest rows would miss it but for the policy
    add(tmp_db, posting_row, "Data Analyst", posted_at=None)
    assert picked(tmp_db, 2) == ["Data Analyst"]


def test_internships_and_full_time_roles_take_turns(
    tmp_db: sqlite3.Connection, posting_row: Any
) -> None:
    for i in range(3):
        add(tmp_db, posting_row, f"Data Intern {i}", employment_type="intern")
        add(tmp_db, posting_row, f"Data Analyst {i}")
    first_four = picked(tmp_db, 4)
    assert sum("Intern" in t for t in first_four) == 2
    # one kind alone still fills the run
    tmp_db.execute("DELETE FROM postings WHERE employment_type='intern'")
    assert len(picked(tmp_db, 3)) == 3


@pytest.mark.parametrize(
    ("notes", "again"),
    [
        (None, True),
        (f"listing unreadable: {BUSY}", True),  # from before tries were counted
        (f"listing unreadable: (try 3) {BUSY}", True),
        (f"listing unreadable: (try 4) {BUSY}", False),
        ("listing unreadable: page not readable", False),
        ("listing unreadable: (try 1) not on the ashby board (likely closed)", False),
        ("listing unreadable: fetch failed: 404 Client Error for url: https://x.com/429", False),
        ("a note of the candidate's own", True),
    ],
)
def test_only_a_passing_refusal_is_read_again(notes: str | None, again: bool) -> None:
    assert score_listings.may_read(notes) is again


def test_each_refusal_is_counted_and_a_page_that_reads_clears_the_note(
    tmp_db: sqlite3.Connection, posting_row: Any
) -> None:
    pid = add(tmp_db, posting_row, "Data Analyst")

    def note() -> str | None:
        got: str | None = tmp_db.execute(
            "SELECT notes FROM postings WHERE id=?", (pid,)
        ).fetchone()[0]
        return got

    looked = {"stale": None, "board": Official(True), "text": None, "why": BUSY}
    for n in (1, 2):
        (row,) = score_listings.select_rows(tmp_db, 5)
        score_listings.finish(tmp_db, row, looked, None, None)
        assert note() == f"listing unreadable: (try {n}) {BUSY}"
    (row,) = score_listings.select_rows(tmp_db, 5)
    read = {**looked, "text": "The posting. " * 60, "parsed": None, "err": "no reply"}
    score_listings.finish(tmp_db, row, read, None, None)
    assert note() is None


def test_a_page_refused_before_waits_behind_new_ones(
    tmp_db: sqlite3.Connection, posting_row: Any
) -> None:
    refused = add(tmp_db, posting_row, "Refused Analyst", posted_at="2026-08-24")
    tmp_db.execute(
        "UPDATE postings SET notes=? WHERE id=?", (f"listing unreadable: {BUSY}", refused)
    )
    add(tmp_db, posting_row, "New Analyst", posted_at="2026-08-20")
    assert picked(tmp_db, 5) == ["New Analyst", "Refused Analyst"]


def test_workday_requests_are_spaced_and_stop_at_the_first_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, slept = [100.0], []
    monkeypatch.setattr(verify.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(verify.time, "sleep", slept.append)
    turn = verify.WorkdayTurn(gap_s=1.5, rest_s=600)
    assert [turn.take() for _ in range(3)] == [True] * 3
    assert slept == [1.5, 3.0]
    turn.heard(200)
    assert turn.take()
    turn.heard(429)
    assert not turn.take()
    clock[0] += 601
    assert turn.take()


def test_after_a_refusal_no_workday_page_is_asked_for_and_no_try_is_counted(
    tmp_db: sqlite3.Connection, posting_row: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def refuse(url: str, **_: Any) -> requests.Response:
        asked.append(url)
        r = requests.Response()
        r.status_code, r.reason, r.url = 429, "Too Many Requests", url
        return r

    monkeypatch.setattr(score_listings.net, "get", refuse)
    site = "https://acme.wd1.myworkdayjobs.com/Careers/job/NY"
    first = score_listings.fetch_description(f"{site}/Analyst_R1")
    second = score_listings.fetch_description(f"{site}/Analyst_R2")
    assert len(asked) == 1 and score_listings.PASSING_RE.search(first[1] or "")
    assert second == (None, score_listings.NOT_ASKED)

    pid = add(tmp_db, posting_row, "Data Analyst")
    (row,) = score_listings.select_rows(tmp_db, 5)
    looked = {"stale": None, "board": Official(None), "text": None, "why": second[1]}
    assert score_listings.finish(tmp_db, row, looked, None, None) == score_listings.NOT_ASKED
    got = tmp_db.execute("SELECT notes FROM postings WHERE id=?", (pid,)).fetchone()[0]
    assert got is None
