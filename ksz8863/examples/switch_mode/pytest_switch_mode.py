# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
"""
Test for managed switch example
Includes following tests:
 i. Ping test
 ii. Tailtag test
"""

import pytest

from ksz8863_test_common import KszTestbed
from ksz8863_test_common import assert_l2_contains
from ksz8863_test_common import assert_reachable
from ksz8863_test_common import capture_l2_both
from ksz8863_test_common import wait_dut_ip
from pytest_embedded import Dut


@pytest.mark.parametrize(
    'config, target',
    [
        pytest.param('default', 'esp32', marks=[pytest.mark.eth_ksz8863]),
    ],
    indirect=['target'],
)
def test_ksz8863_managed_switch_ping(dut: Dut, ksz_net: KszTestbed) -> None:
    """Check whether the DUT and the endnode are pingable from the runner."""
    dut_ip = wait_dut_ip(dut)
    ksz_net.attach_dut_network(dut_ip)
    ksz_net.wait_endnode_ip(bounce=True)

    assert_reachable(dut_ip, 'ESP KSZ8863')
    assert_reachable(ksz_net.endnode_ip(), 'End node')


@pytest.mark.parametrize(
    'config, target',
    [
        pytest.param('default', 'esp32', marks=[pytest.mark.eth_ksz8863]),
    ],
    indirect=['target'],
)
def test_ksz8863_managed_switch_tailtag(dut: Dut, ksz_net: KszTestbed) -> None:
    """Check that tail tagging delivers each port's L2 TAP message only to that port."""
    dut_ip = wait_dut_ip(dut)
    ksz_net.attach_dut_network(dut_ip)

    host_out, endnode_out = capture_l2_both(ksz_net.endnode, ksz_net.host_if, ksz_net.endnode_if)

    assert_l2_contains(host_out, 'This is ESP32 L2 TAP test msg for Port 1', True, 'Runner')
    assert_l2_contains(host_out, 'This is ESP32 L2 TAP test msg for Port 2', False, 'Runner')
    assert_l2_contains(endnode_out, 'This is ESP32 L2 TAP test msg for Port 2', True, 'Endnode')
    assert_l2_contains(endnode_out, 'This is ESP32 L2 TAP test msg for Port 1', False, 'Endnode')
