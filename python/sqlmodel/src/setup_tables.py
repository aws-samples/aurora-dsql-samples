# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Create the schema (if needed) and the tables, and nothing else. Run it as admin when the
application will connect as a least-privilege role that has no DDL rights.

    export CLUSTER_ENDPOINT=<cluster-id>.dsql.<region>.on.aws
    export CLUSTER_USER=admin
    export CLUSTER_SCHEMA=grocery
    python -m src.setup_tables
"""

from src.db import (
    ADMIN_USER, create_dsql_engine, create_tables, ensure_schema, get_required_env, resolve_schema,
)


def main() -> None:
    user = get_required_env("CLUSTER_USER")
    if user != ADMIN_USER:
        raise SystemExit("Run this as admin (CLUSTER_USER=admin): creating tables needs DDL rights.")
    engine = create_dsql_engine()
    try:
        ensure_schema(engine, resolve_schema(user))
        create_tables(engine)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
