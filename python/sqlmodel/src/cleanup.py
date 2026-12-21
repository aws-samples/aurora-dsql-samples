# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Remove the demo data.

    python -m src.cleanup                 delete every row, keep the tables
    python -m src.cleanup --drop-tables   also drop the tables (the cluster is untouched)

Dropping tables needs the table owner. If admin created the tables, run this as admin.
"""

import argparse

from sqlmodel import SQLModel

import src.models  # noqa: F401
from src.db import create_dsql_engine, drop_tables


def delete_all_rows(engine, batch_size: int = 1000) -> None:
    """Child tables first, so foreign keys are never violated. Each batch is its own
    statement, which keeps every transaction under the 3,000-row limit."""
    with engine.connect() as conn:  # AUTOCOMMIT engine: one statement per transaction
        for table in reversed(SQLModel.metadata.sorted_tables):
            while True:
                # Table names come from SQLModel.metadata, never from user input, and batch_size is
                # cast to int, so this f-string cannot carry injected SQL.
                result = conn.exec_driver_sql(
                    f'DELETE FROM "{table.name}" WHERE id IN (SELECT id FROM "{table.name}" LIMIT {int(batch_size)})'
                )
                if result.rowcount < batch_size:
                    break


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--drop-tables", action="store_true", help="drop the tables as well")
    args = parser.parse_args()

    engine = create_dsql_engine()
    try:
        delete_all_rows(engine)
        print("Deleted all demo rows.")
        if args.drop_tables:
            drop_tables(engine)
            print("Dropped the demo tables.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
