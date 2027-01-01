# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Run a unit of work in a fresh transaction and retry it on an Aurora DSQL OCC conflict.

Aurora DSQL uses optimistic concurrency control. Two transactions that change the same
row do not block each other. The second to commit fails with SQLSTATE 40001
(error code OC000 or OC001) and must be retried from the start.

Why this sample has its own helper: the Aurora DSQL connector offers a built-in retry,
but it works through the connector's own pool and run_transaction(). A SQLAlchemy
Session owns its transaction, so the connector never sees the unit of work. The retry
therefore wraps the whole Session here.
"""

import random
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional, TypeVar

from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session

T = TypeVar("T")

OCC_SQLSTATE = "40001"
OCC_CODES = ("OC000", "OC001")


@dataclass
class RetryStats:
    """Thread-safe counters, handy for showing how often conflicts happen."""

    attempts: int = 0
    retries: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(self, retried: bool) -> None:
        with self._lock:
            self.attempts += 1
            if retried:
                self.retries += 1


def is_occ_error(exc: BaseException) -> bool:
    """True for an OCC conflict. The SQLSTATE is the reliable signal. The message check is a
    fallback and is deliberately narrow: a bare '40001' could appear in an unrelated message
    (a port, an id) and trigger a pointless retry."""
    original = getattr(exc, "orig", exc)
    state = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
    if state == OCC_SQLSTATE:
        return True
    message = str(original)
    return f"SQLSTATE {OCC_SQLSTATE}" in message or any(code in message for code in OCC_CODES)


def run_in_transaction(
    engine: Engine,
    work: Callable[[Session], T],
    *,
    max_retries: int = 5,
    base_delay: float = 0.05,
    stats: Optional[RetryStats] = None,
) -> T:
    """
    Call work(session) in a new transaction and commit. On an OCC conflict, roll back and
    run work again with a new session, so it re-reads current data. The conflict can
    surface on any statement or on COMMIT, so the whole block sits inside the try.

    Pass an engine from transaction_engine(). On the AUTOCOMMIT engine every statement
    commits immediately, so there is nothing to retry as a unit.

    Because work may run more than once, keep it free of side effects outside the database.
    Errors that are not OCC conflicts, including your own domain errors, are not retried.
    """
    for attempt in range(max_retries + 1):
        try:
            with Session(engine, expire_on_commit=False) as session:
                result = work(session)
                session.commit()
            if stats:
                stats.record(retried=attempt > 0)
            return result
        except DBAPIError as exc:
            if not is_occ_error(exc) or attempt == max_retries:
                raise
            backoff = base_delay * 2**attempt
            time.sleep(backoff + random.uniform(0, backoff))  # exponential backoff with jitter
    raise RuntimeError("unreachable")
