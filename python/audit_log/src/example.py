# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""An audit log keyed by time on Aurora DSQL.

Writes audit events from many connections for a few seconds, reports the
insert rate, then reads the newest events.
"""

import os
import threading
import time

import aurora_dsql_psycopg as dsql

WORKERS = int(os.environ.get("WORKERS", "32"))
SECONDS = int(os.environ.get("SECONDS", "30"))
BATCH = 1000  # events per transaction

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS audit_log (
    occurred_at TIMESTAMPTZ NOT NULL,
    event_id    UUID        NOT NULL DEFAULT gen_random_uuid(),
    actor_id    TEXT        NOT NULL,
    action      TEXT        NOT NULL,
    resource    TEXT        NOT NULL,
    PRIMARY KEY (occurred_at, event_id)
)
"""

INSERT_EVENTS = """
INSERT INTO audit_log (occurred_at, actor_id, action, resource)
SELECT clock_timestamp(),
       'user-' || (random() * 100000)::int,
       (ARRAY['login', 'read', 'update', 'delete', 'share'])[1 + floor(random() * 5)::int],
       'doc/' || (random() * 1000000)::int
FROM generate_series(1, %s)
"""

NEWEST_EVENTS = """
SELECT occurred_at, actor_id, action, resource FROM audit_log
ORDER BY occurred_at DESC LIMIT 5
"""


def write_events(pool, deadline, written, lock):
    while time.time() < deadline:
        pool.run_transaction(lambda conn: conn.execute(INSERT_EVENTS, (BATCH,)))
        with lock:
            written[0] += BATCH


def main():
    cluster_user = os.environ.get("CLUSTER_USER", None)
    assert cluster_user is not None, "CLUSTER_USER environment variable is not set"

    cluster_endpoint = os.environ.get("CLUSTER_ENDPOINT", None)
    assert cluster_endpoint is not None, "CLUSTER_ENDPOINT environment variable is not set"

    pool = dsql.create_pool(
        kwargs={"user": cluster_user, "host": cluster_endpoint},
        min_size=WORKERS,
        max_size=WORKERS,
        retry=True,  # retry OCC conflicts
        open=True,
    )
    try:
        pool.run_transaction(lambda conn: conn.execute(CREATE_TABLE))

        written, lock = [0], threading.Lock()
        deadline = time.time() + SECONDS
        threads = [
            threading.Thread(target=write_events, args=(pool, deadline, written, lock))
            for _ in range(WORKERS)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        print(f"Wrote {written[0]:,} events in {SECONDS}s: {written[0] / SECONDS:,.0f} events/s")

        start = time.time()
        with pool.connection() as conn:
            rows = conn.execute(NEWEST_EVENTS).fetchall()
        print(f"Newest 5 events ({(time.time() - start) * 1000:,.0f} ms):")
        for occurred_at, actor_id, action, resource in rows:
            print(f"  {occurred_at:%H:%M:%S.%f}  {actor_id:<11} {action:<7} {resource}")
    finally:
        pool.close()


if __name__ == "__main__":
    main()
