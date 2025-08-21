# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
"""
Test for two ports example
Includes following tests:
 i. Two ports link test
 ii. Two ports transmit test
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
def test_ksz8863_two_ports_link(dut: Dut, ksz_net: KszTestbed) -> None:
    """Check that the host device reacts to link being set up and down on both ports."""
    dut.expect('main_task: Returned from app_main()')

    ksz_net.switch.switch_port_down(ksz_net.host_port)
    dut.expect(r'Ethernet Link Down Port 1')
    ksz_net.switch.switch_port_up(ksz_net.host_port)
    dut.expect(r'Ethernet Link Up Port 1')

    ksz_net.switch.switch_port_down(ksz_net.endnode_port)
    dut.expect(r'Ethernet Link Down Port 2')
    ksz_net.switch.switch_port_up(ksz_net.endnode_port)
    dut.expect(r'Ethernet Link Up Port 2')


@pytest.mark.parametrize(
    'config, target',
    [
        pytest.param('default', 'esp32', marks=[pytest.mark.eth_ksz8863]),
    ],
    indirect=['target'],
)
def test_ksz8863_two_ports_test_messages(dut: Dut, ksz_net: KszTestbed) -> None:
    """Check that both ports are sending test messages periodically."""
    dut_ip = wait_dut_ip(dut)
    ksz_net.attach_dut_network(dut_ip)
    assert_reachable(dut_ip, 'ESP KSZ8863 port')

    host_out, endnode_out = capture_l2_both(ksz_net.endnode, ksz_net.host_if, ksz_net.endnode_if, timeout=3)
    assert_l2_contains(host_out, 'This is ESP32 L2 TAP test msg from Port: 1', True, 'Runner')
    assert_l2_contains(endnode_out, 'This is ESP32 L2 TAP test msg from Port: 2', True, 'Endnode')
