# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
"""
Test for simple switch example
Includes following tests:
 i. Ping test
 ii. iPerf forwarding test
 iii. Dynamic MAC table test
 iv. Link test
 v. Port RX/TX test
 vi. Static MAC table test
"""

from __future__ import annotations

import logging
import time

import pytest

from ksz8863_test_common import IPERF_BW_LIM
from ksz8863_test_common import MIN_TCP_THROUGHPUT
from ksz8863_test_common import MIN_UDP_THROUGHPUT
from ksz8863_test_common import KszTestbed
from ksz8863_test_common import assert_l2_contains
from ksz8863_test_common import assert_reachable
from ksz8863_test_common import capture_l2_both
from ksz8863_test_common import finish_tcpdump
from ksz8863_test_common import perform_transmission_test
from ksz8863_test_common import ping_ok
from ksz8863_test_common import run_iperf
from ksz8863_test_common import send_l2_broadcast_endnode
from ksz8863_test_common import send_l2_broadcast_host
from ksz8863_test_common import start_tcpdump_host
from ksz8863_test_common import tcpdump_cmd
from ksz8863_test_common import wait_dut_ip
from pytest_embedded import Dut

L2_TAP_MSG = 'This is ESP32 L2 TAP test msg'


def _to_colon_mac(mac: bytes | str) -> str:
    text = mac.decode('ascii') if isinstance(mac, bytes) else mac
    return text.replace(' ', ':').lower()


def _iperf_or_retry(proto: str, testbed: KszTestbed, min_bw: float) -> float:
    bandwidth = run_iperf(proto, testbed.endnode, testbed.host_ip(), IPERF_BW_LIM, 5)
    if bandwidth < min_bw:
        logging.warning(
            '%s bandwidth was less than expected. Trying again over a longer period to compensate transient drops.',
            proto.upper(),
        )
        bandwidth = run_iperf(proto, testbed.endnode, testbed.host_ip(), IPERF_BW_LIM, 60)
    logging.info('%s average bandwidth: %s Mbits/s', proto.upper(), bandwidth)
    if bandwidth < min_bw:
        raise RuntimeError(f'{proto.upper()} throughput expected {min_bw:.2f}, actual {bandwidth:.2f} Mbits/s')
    return bandwidth


def _set_port_tx_rx(dut: Dut, port: int, tx_en: bool, rx_en: bool) -> None:
    dut.write(f'switch -p {port} set tx {"1" if tx_en else "0"}\n')
    dut.write(f'switch -p {port} set rx {"1" if rx_en else "0"}\n')


def _esp_received_from(dut: Dut, mac: str, expected: bool) -> bool:
    if not expected:
        return False
    return dut.expect(rf'Host has received \d+ bytes from {mac}') is not None


def _apply_link_state(ksz_net: KszTestbed, runner_state: str, endnode_state: str) -> None:
    if runner_state == 'up':
        ksz_net.switch.switch_port_up(ksz_net.host_port)
    else:
        ksz_net.switch.switch_port_down(ksz_net.host_port)
    if endnode_state == 'up':
        ksz_net.switch.switch_port_up(ksz_net.endnode_port)
    else:
        ksz_net.switch.switch_port_down(ksz_net.endnode_port)
    time.sleep(1)


@pytest.mark.parametrize(
    'config, target',
    [
        pytest.param('default', 'esp32', marks=[pytest.mark.eth_ksz8863]),
    ],
    indirect=['target'],
)
def test_ksz8863_simple_switch_ping(dut: Dut, ksz_net: KszTestbed) -> None:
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
def test_ksz8863_simple_switch_iperf(dut: Dut, ksz_net: KszTestbed) -> None:
    """Forward unicast UDP/TCP traffic between runner and endnode."""
    dut_ip = wait_dut_ip(dut)
    ksz_net.attach_dut_network(dut_ip)
    ksz_net.wait_endnode_ip()

    _iperf_or_retry('udp', ksz_net, MIN_UDP_THROUGHPUT)
    _iperf_or_retry('tcp', ksz_net, MIN_TCP_THROUGHPUT)


@pytest.mark.parametrize(
    'config, target',
    [
        pytest.param('default', 'esp32', marks=[pytest.mark.eth_ksz8863]),
    ],
    indirect=['target'],
)
def test_ksz8863_simple_switch_macdyntbl(dut: Dut, ksz_net: KszTestbed) -> None:
    """Check whether the Dynamic MAC table is populated and read as expected."""
    dut_ip = wait_dut_ip(dut)
    ksz_net.attach_dut_network(dut_ip)
    endnode_ip = ksz_net.wait_endnode_ip()

    runner_mac = ksz_net.host_mac()
    endnode_mac = ksz_net.endnode_mac()
    ping_ok(dut_ip)
    ping_ok(endnode_ip)

    attempts = 30
    while attempts > 0:
        dut.write('\n')
        dut.expect('ksz8863>')
        dut.write('switch show macdyntbl 6\n')

        entries_count = int(dut.expect(r'valid entries ([0-9]+)').group(1))
        dynamic_mac_table = []
        for _i in range(entries_count):
            mac = dut.expect(r'([0-9a-f]{2} [0-9a-f]{2} [0-9a-f]{2} [0-9a-f]{2} [0-9a-f]{2} [0-9a-f]{2})').group(0)
            dynamic_mac_table.append(_to_colon_mac(mac))

        # If both MAC addresses of ports the DUT is connected to are in the Dynamic MAC Table, then the test is successful
        if runner_mac in dynamic_mac_table and endnode_mac in dynamic_mac_table:
            break

        ping_ok(endnode_ip, count=1)
        attempts -= 1
        time.sleep(1)
    else:
        raise RuntimeError('Invalid Dynamic MAC Table - after 30s of attempts Dynamic MAC Table is still missing expected MAC addresses')


@pytest.mark.parametrize(
    'config, target',
    [
        pytest.param('default', 'esp32', marks=[pytest.mark.eth_ksz8863]),
    ],
    indirect=['target'],
)
def test_ksz8863_simple_switch_link(dut: Dut, ksz_net: KszTestbed) -> None:
    """Check link-down detection and that L2 TAP broadcasts follow port state."""
    # Port 2 links after Port 1; IP alone does not guarantee Port 2 is up.
    dut.expect(r'Ethernet Link Up Port 2')
    dut_ip = wait_dut_ip(dut)
    ksz_net.attach_dut_network(dut_ip)

    ksz_net.switch.switch_port_down(ksz_net.endnode_port)
    dut.expect(r'Ethernet Link Down Port 2')
    ksz_net.switch.switch_port_down(ksz_net.host_port)
    dut.expect(r'Ethernet Link Down Port 1')

    ksz_net.switch.switch_port_up(ksz_net.endnode_port)
    dut.expect(r'Ethernet Link Up Port 2')
    ksz_net.switch.switch_port_up(ksz_net.host_port)
    dut.expect(r'Ethernet Link Up Port 1')

    link_test_conditions = [
        ('down', 'down', False, False),
        ('up', 'down', True, False),
        ('down', 'up', False, True),
        ('up', 'up', True, True),
    ]
    try:
        for runner_state, endnode_state, runner_rx, endnode_rx in link_test_conditions:
            _apply_link_state(ksz_net, runner_state, endnode_state)
            host_out, endnode_out = capture_l2_both(ksz_net.endnode, ksz_net.host_if, ksz_net.endnode_if)
            port_desc = f'Switch runner port is {runner_state}, endnode port is {endnode_state}'
            try:
                assert_l2_contains(host_out, L2_TAP_MSG, runner_rx, 'Runner')
                assert_l2_contains(endnode_out, L2_TAP_MSG, endnode_rx, 'Endnode')
            except RuntimeError as exc:
                raise RuntimeError(f'{exc} {port_desc}') from exc
    finally:
        ksz_net.restore_ports()


@pytest.mark.parametrize(
    'config, target',
    [
        pytest.param('default', 'esp32', marks=[pytest.mark.eth_ksz8863]),
    ],
    indirect=['target'],
)
def test_ksz8863_simple_switch_txrx(dut: Dut, ksz_net: KszTestbed) -> None:
    """Check whether configuring RX/TX capabilities on ports works."""
    dut_ip = wait_dut_ip(dut)
    ksz_net.attach_dut_network(dut_ip)
    ksz_net.wait_endnode_ip()

    # TX here refers to transmission from KSZ8863. Disabling TX on Port 1 means the runner
    # does not receive. Disabling RX on Port 1 means the runner cannot transmit through the switch.
    tx_rx_test_conditions = [
        (True, False, False, True, (False, True)),
        (True, True, True, True, (True, True)),
        (False, True, True, False, (True, False)),
        (False, False, False, False, (False, False)),
    ]
    try:
        for p1_tx, p1_rx, p2_tx, p2_rx, expected in tx_rx_test_conditions:
            dut.write('\n')
            dut.expect('ksz8863>')
            _set_port_tx_rx(dut, 1, p1_tx, p1_rx)
            _set_port_tx_rx(dut, 2, p2_tx, p2_rx)

            result = perform_transmission_test(ksz_net.endnode, ksz_net.host_if, ksz_net.endnode_if)
            if result != expected:
                raise RuntimeError(f'The resulting Success/Failure pattern {result} did not match the expected {expected}')
    finally:
        _set_port_tx_rx(dut, 1, True, True)
        _set_port_tx_rx(dut, 2, True, True)


@pytest.mark.parametrize(
    'config, target',
    [
        pytest.param('default', 'esp32', marks=[pytest.mark.eth_ksz8863]),
    ],
    indirect=['target'],
)
def test_ksz8863_simple_switch_macstatbl(dut: Dut, ksz_net: KszTestbed) -> None:
    """Check whether the static MAC table is readable, writable, and takes effect."""
    dut_ip = wait_dut_ip(dut)
    ksz_net.attach_dut_network(dut_ip)
    ksz_net.wait_endnode_ip()

    runner_mac = ksz_net.host_mac()
    endnode_mac = ksz_net.endnode_mac()
    # Forwarding rule (Port 3, Port 2, Port 1) -> (endnode/esp from runner, runner/esp from endnode, runner/endnode from ESP)
    macstatbl_test_conditions: list[tuple[str, tuple[bool, bool], tuple[bool, bool], tuple[bool, bool]]] = [
        ('000', (False, False), (False, False), (False, False)),
        ('001', (False, False), (True, False), (True, False)),
        ('010', (True, False), (False, False), (False, True)),
        ('011', (True, False), (True, False), (True, True)),
        ('100', (False, True), (False, True), (False, False)),
        ('101', (False, True), (True, True), (True, False)),
        ('110', (True, True), (False, True), (False, True)),
        ('111', (True, True), (True, True), (True, True)),
    ]

    for forwarding, runner_bcast, endnode_bcast, esp_bcast in macstatbl_test_conditions:
        mac_sta_tbl_entry = f'0 ff:ff:ff:ff:ff:ff {forwarding} E-- 0'
        dut.write('\n')
        dut.expect('ksz8863>')
        dut.write(f'switch set macstatbl "{mac_sta_tbl_entry}"\n')
        time.sleep(0.5)

        ksz_net.endnode.exec_cmd_async(tcpdump_cmd(ksz_net.endnode_if))
        time.sleep(1)
        send_l2_broadcast_host(ksz_net.host_if, 'Broadcast')
        endnode_received_from_runner = 'Broadcast' in ksz_net.endnode.get_async_res()
        rbcast_result = (endnode_received_from_runner, _esp_received_from(dut, runner_mac, runner_bcast[1]))
        if rbcast_result != runner_bcast:
            raise RuntimeError(f'Results of runner broadcast did not match expected. Expected {runner_bcast}, got {rbcast_result}')

        host_cap = start_tcpdump_host(ksz_net.host_if)
        try:
            time.sleep(1)
            send_l2_broadcast_endnode(ksz_net.endnode, ksz_net.endnode_if, 'Broadcast')
            runner_received_from_endnode = 'Broadcast' in finish_tcpdump(host_cap)
        except Exception:
            if host_cap.poll() is None:
                host_cap.kill()
            raise
        ebcast_result = (runner_received_from_endnode, _esp_received_from(dut, endnode_mac, endnode_bcast[1]))
        if ebcast_result != endnode_bcast:
            raise RuntimeError(f'Results of endnode broadcast did not match expected. Was expecting {endnode_bcast}, got {ebcast_result}')

        host_out, endnode_out = capture_l2_both(ksz_net.endnode, ksz_net.host_if, ksz_net.endnode_if)
        hbcast_result = (L2_TAP_MSG in host_out, L2_TAP_MSG in endnode_out)
        if hbcast_result != esp_bcast:
            raise RuntimeError(f'Results of ESP broadcast did not match expected. Was expecting {esp_bcast}, got {hbcast_result}')
