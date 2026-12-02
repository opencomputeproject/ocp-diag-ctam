"""
Copyright (c) Google LLC

This source code is licensed under the MIT license found in the
LICENSE file in the root directory of this source tree.

:Description: pytest configuration of the CTAM unit tests: CTAM modules import each other as top-level
              packages (e.g. ``from utils.host_connection import ...``), so put ctam/ on the path.
"""

import os
import sys

UNIT_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CTAM_DIR = os.path.join(os.path.dirname(UNIT_TESTS_DIR), "ctam")
for path in (CTAM_DIR, UNIT_TESTS_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)
