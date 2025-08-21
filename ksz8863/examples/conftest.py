# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
import sys

from collections.abc import Generator
from pathlib import Path

import pytest

_KSZ_ROOT = Path(__file__).resolve().parent
if str(_KSZ_ROOT) not in sys.path:
    sys.path.insert(0, str(_KSZ_ROOT))

from ksz8863_test_common import KszTestbed  # noqa: E402
from ksz8863_test_common import connect_ksz_testbed  # noqa: E402


@pytest.fixture(scope='session')
def ksz_net() -> Generator[KszTestbed, None, None]:
    testbed = connect_ksz_testbed()
    try:
        yield testbed
    finally:
        testbed.close()


@pytest.fixture(autouse=True)
def _restore_switch_ports(ksz_net: KszTestbed) -> Generator[None, None, None]:
    yield
    ksz_net.restore_ports()
