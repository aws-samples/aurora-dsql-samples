# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for the OCC retry helper: which errors count as conflicts, when it retries, and how the
backoff grows. No AWS credentials, network or cluster are needed. Run with:

    pytest test/test_retry.py
"""

import pytest
from sqlalchemy.exc import OperationalError

from src import retry, services
from src.retry import RetryStats, is_occ_error, run_in_transaction


class OccOrig(Exception):
    sqlstate = "40001"


def occ_error(message="OC000 mutation conflicts with another transaction"):
    return OperationalError("stmt", {}, OccOrig(message))


def plain_error(message):
    return OperationalError("stmt", {}, Exception(message))


# ----------------------------- classification -------------------------------- #
def test_sqlstate_40001_is_an_occ_error():
    assert is_occ_error(occ_error())


@pytest.mark.parametrize(
    "message",
    [
        "ERROR: change conflicts with another transaction, please retry: (OC000)",
        "ERROR: schema has been updated by another transaction (OC001)",
        "ERROR: serialization failure, SQLSTATE 40001",
    ],
)
def test_dsql_error_text_without_a_sqlstate_attribute_is_an_occ_error(message):
    assert is_occ_error(plain_error(message))


@pytest.mark.parametrize(
    "message",
    [
        "connection to server at 10.0.4.0, port 40001 failed",  # a bare 40001 must not match
        "order 40001 not found",
        "could not connect: connection refused",
        "ERROR: duplicate key value violates unique constraint",
    ],
)
def test_unrelated_errors_are_not_occ_errors(message):
    assert not is_occ_error(plain_error(message))


# ----------------------------- retry behaviour ------------------------------- #
def test_retries_on_occ_then_succeeds(engine):
    calls = {"n": 0}
    stats = RetryStats()

    def work(session):
        calls["n"] += 1
        if calls["n"] < 3:
            raise occ_error()
        return "ok"

    assert run_in_transaction(engine, work, base_delay=0, stats=stats) == "ok"
    assert calls["n"] == 3
    assert stats.attempts == 1 and stats.retries == 1


def test_gives_up_after_max_retries(engine):
    calls = {"n": 0}

    def work(session):
        calls["n"] += 1
        raise occ_error()

    with pytest.raises(OperationalError):
        run_in_transaction(engine, work, max_retries=2, base_delay=0)
    assert calls["n"] == 3  # the first try plus two retries


def test_business_errors_are_not_retried(engine):
    calls = {"n": 0}

    def work(session):
        calls["n"] += 1
        raise services.InsufficientStock("nope")

    with pytest.raises(services.InsufficientStock):
        run_in_transaction(engine, work, base_delay=0)
    assert calls["n"] == 1


def test_non_occ_database_errors_are_not_retried(engine):
    calls = {"n": 0}

    def work(session):
        calls["n"] += 1
        raise plain_error("connection refused")

    with pytest.raises(OperationalError):
        run_in_transaction(engine, work, base_delay=0)
    assert calls["n"] == 1


def test_each_retry_gets_a_fresh_session(engine):
    # Keep the session objects themselves, not id(session). A freed object's id can be reused
    # by the next one, which made an earlier version of this test fail at random.
    sessions = []

    def work(session):
        sessions.append(session)
        if len(sessions) < 3:
            raise occ_error()

    run_in_transaction(engine, work, base_delay=0)
    assert len(sessions) == 3
    assert len({id(s) for s in sessions}) == 3  # all alive at once, so the ids are truly distinct


def test_backoff_doubles_and_jitter_stays_within_bounds(engine, monkeypatch):
    """Delay i must be in [base * 2**i, 2 * base * 2**i): exponential growth plus up to 100% jitter."""
    delays = []
    monkeypatch.setattr(retry.time, "sleep", delays.append)
    base = 0.05

    def work(session):
        raise occ_error()

    with pytest.raises(OperationalError):
        run_in_transaction(engine, work, max_retries=4, base_delay=base)

    assert len(delays) == 4
    for i, delay in enumerate(delays):
        assert base * 2**i <= delay < 2 * base * 2**i, (i, delay)


# ----------------------------- details the mutation sweep found untested ------ #
def test_a_sqlstate_alone_is_enough_to_recognise_a_conflict():
    class StateOnly(Exception):
        sqlstate = "40001"

    assert is_occ_error(OperationalError("stmt", {}, StateOnly("serialization failure")))


def test_a_pgcode_alone_is_enough_to_recognise_a_conflict():
    class CodeOnly(Exception):
        pgcode = "40001"

    assert is_occ_error(OperationalError("stmt", {}, CodeOnly("serialization failure")))


def test_default_is_five_retries_which_means_six_attempts(engine, monkeypatch):
    monkeypatch.setattr(retry.time, "sleep", lambda _: None)
    calls = {"n": 0}

    def work(session):
        calls["n"] += 1
        raise occ_error()

    with pytest.raises(OperationalError):
        run_in_transaction(engine, work)
    assert calls["n"] == 6


def test_one_conflict_then_success_counts_exactly_one_retry(engine, monkeypatch):
    monkeypatch.setattr(retry.time, "sleep", lambda _: None)
    stats = RetryStats()
    state = {"failed": False}

    def work(session):
        if not state["failed"]:
            state["failed"] = True
            raise occ_error()

    run_in_transaction(engine, work, stats=stats)
    assert (stats.attempts, stats.retries) == (1, 1)


def test_a_clean_first_attempt_counts_no_retry(engine):
    stats = RetryStats()
    run_in_transaction(engine, lambda session: None, stats=stats)
    assert (stats.attempts, stats.retries) == (1, 0)
