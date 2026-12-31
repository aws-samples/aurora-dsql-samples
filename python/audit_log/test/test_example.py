# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import os

import pytest

os.environ.setdefault("SECONDS", "5")
os.environ.setdefault("WORKERS", "4")

from example import main  # noqa: E402


# Smoke test that the example runs end to end
def test_example():
    try:
        main()
    except Exception as e:
        pytest.fail(f"Unexpected exception: {e}")
