# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Read-only look at the target cluster. It creates and changes nothing.

    export CLUSTER_ENDPOINT=<cluster-id>.dsql.<region>.on.aws
    export CLUSTER_USER=admin
    python -m src.test_connection

Exit code 0: connected, and the demo tables are absent or empty.
Exit code 2: connected, but demo tables already hold rows, which src.app would delete.
"""

import sys

from src.db import create_dsql_engine, inspect_target


def main() -> int:
    engine = create_dsql_engine()
    try:
        info = inspect_target(engine)
    finally:
        engine.dispose()

    print(f"connected as : {info['user']}")
    print(f"target schema: {info['schema']}  (None means the schema does not exist yet)")
    print(f"schemas      : {', '.join(info['schemas']) or '(none)'}")
    print("tables       :" + ("" if info["tables"] else " (none)"))
    for name in info["tables"]:
        print(f"  {name}")

    occupied = {name: count for name, count in info["demo_rows"].items() if count}
    if occupied:
        print("\nDemo tables in the target schema already hold rows:")
        for name, count in occupied.items():
            print(f"  {name}: {count}")
        print("src.app would delete these rows. Use a different CLUSTER_SCHEMA.")
        return 2
    print("\nNo demo rows in the target schema. Safe to run src.app there.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
