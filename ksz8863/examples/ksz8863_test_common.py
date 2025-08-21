# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
"""
Shared network-testbed helpers for KSZ8863 example tests.
"""

from __future__ import annotations

import base64
import io
import ipaddress
import logging
import os
import re
import socket
import subprocess
import time

from concurrent.futures import Future
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import paramiko  # type: ignore
import psutil

from pytest_embedded import Dut

# Testbed configuration (same names/roles as the ESP-IDF bridge example)
ETHVM_ENDNODE_USER = 'ci.ethvm'
ETHERNET_TEST_USER = os.getenv('ETHERNET_TEST_USER')
ETHERNET_TEST_PASSWORD = os.getenv('ETHERNET_TEST_PASSWORD')

L2_ETH_TYPE = 0x7000
IPERF_BW_LIM = 95
MIN_UDP_THROUGHPUT = 5
MIN_TCP_THROUGHPUT = 4


def _to_str(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


def _privileged(cmd: list[str]) -> list[str]:
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        return cmd
    return ['sudo', *cmd]


class EndnodeSsh:
    def __init__(self, host_ip: str, usr: str, passwd: str | None = None):
        key_string = os.getenv('CI_ETHVM_KEY')
        key = None
        if key_string:
            decoded_key_string = base64.b64decode(key_string)
            key = paramiko.Ed25519Key.from_private_key(io.StringIO(decoded_key_string.decode('utf-8')))

        self.host_ip = host_ip
        self.ssh_client = paramiko.SSHClient()
        self.ssh_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.ssh_client.connect(hostname=self.host_ip, username=usr, pkey=key, password=passwd)
        self.executor: ThreadPoolExecutor | None = None
        self.async_result: Future[str] | None = None

    def exec_cmd(self, cmd: str) -> str:
        _, stdout, stderr = self.ssh_client.exec_command(cmd)

        out = stdout.read().decode().strip()
        error = stderr.read().decode().strip()
        # tcpdump (and similar) print diagnostics on stderr while the capture is on stdout
        if error:
            logging.debug('ssh_endnode stderr: %s', error)
        return '\n'.join(part for part in (out, error) if part)

    def exec_cmd_async(self, cmd: str) -> None:
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.async_result = self.executor.submit(self.exec_cmd, cmd)

    def get_async_res(self) -> str:
        if self.async_result is None:
            return ''
        return self.async_result.result(10)

    def close(self) -> None:
        self.ssh_client.close()


class SwitchSsh:
    EDGE_SWITCH_5XP = 0
    EDGE_SWITCH_10XP = 1
    CISCO_CBS = 2
    DEVICE_AUTO = 3

    __switches = {
        'cisco_s300': ['inventory', r'DESCR: \"(CBS\d+\S*|Catalyst \d+\S*)'],
        'ubiquiti_edgeswitch': ['info', r'System Name\s*: (EdgeSwitch.*)\n'],
    }

    def __init__(self, host_ip: str, usr: str, passwd: str, device_type: int):
        self.host_ip = host_ip
        self.device_type = device_type
        self.first_run = False
        self.ssh_client: Any
        self.type = ''

        if device_type == self.EDGE_SWITCH_5XP:
            self.ssh_client = paramiko.SSHClient()
            self.ssh_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            self.ssh_client.connect(hostname=self.host_ip, username=usr, password=passwd)
        elif device_type == self.EDGE_SWITCH_10XP:
            self.connect('ubiquiti_edgeswitch', host_ip, usr, passwd)
            self.type = 'ubiquiti_edgeswitch'
        elif device_type == self.CISCO_CBS:
            self.type = 'cisco_s300'
            self.connect('cisco_s300', host_ip, usr, passwd)
        elif device_type == self.DEVICE_AUTO:
            import netmiko

            for switch in self.__switches:
                logging.info('Trying to connect to "%s" at %s', switch, host_ip)
                self.connect(switch, host_ip, usr, passwd)
                try:
                    regex = self.__switches[switch][1]
                    info = self.ssh_client.send_command(
                        command_string=f'show {self.__switches[switch][0]}',
                        expect_string=regex,
                    )
                    self.type = switch
                    found_name = re.search(regex, info, re.DOTALL)
                    if found_name is not None:
                        logging.info('Found switch %s', found_name.group(1))
                    break
                except netmiko.exceptions.ReadTimeout:
                    self.close()
                    logging.warning('switch timeout while probing %s', switch)
                    continue
            else:
                raise RuntimeError('appropriate switch not found')
        else:
            raise ValueError(f'unsupported switch device_type: {device_type}')

    def connect(self, device_type: str, host_ip: str, usr: str, passwd: str) -> None:
        from netmiko import ConnectHandler

        switch = {
            'device_type': device_type,
            'host': host_ip,
            'username': usr,
            'password': passwd,
        }
        self.ssh_client = ConnectHandler(**switch)

    def exec_cmd(self, cmd: str | list[str]) -> str:
        if self.device_type == self.EDGE_SWITCH_5XP:
            _, stdout, stderr = self.ssh_client.exec_command(cmd)

            out = stdout.read().decode().strip()
            error = stderr.read().decode().strip()

            if error != 'TSW Init OK!':
                raise RuntimeError(f'switch_5xp exec_cmd error: {error}')
        else:
            logging.info('Switch executing command: %s', cmd)
            if self.first_run is False:
                self.ssh_client.config_mode()
                self.first_run = True
            out = self.ssh_client.send_config_set(
                cmd,
                cmd_verify=False,
                exit_config_mode=False,
                enter_config_mode=False,
            )
        return out  # type: ignore[return-value]

    def _iface(self, port: int) -> str:
        return 'interface GigabitEthernet ' + str(port)

    def switch_port_down(self, port: int) -> None:
        if self.device_type == self.EDGE_SWITCH_5XP:
            command = '/usr/bin/tswconf debug phy set ' + str(port - 1) + ' 0 0x800'
            self.exec_cmd(command)
        else:
            self.exec_cmd([self._iface(port), 'shutdown'])

    def switch_port_up(self, port: int) -> None:
        if self.device_type == self.EDGE_SWITCH_5XP:
            command = '/usr/bin/tswconf debug phy set ' + str(port - 1) + ' 0 0x1000'
            self.exec_cmd(command)
        else:
            self.exec_cmd([self._iface(port), 'no shutdown'])

    def set_port_autoneg(self, port: int, autoneg: bool) -> None:
        if self.device_type == self.EDGE_SWITCH_5XP:
            raise NotImplementedError('autoneg control is not supported on EdgeSwitch 5XP')
        if self.type == 'ubiquiti_edgeswitch':
            if autoneg is True:
                self.exec_cmd([self._iface(port), 'speed auto'])
                self.exec_cmd([self._iface(port), 'duplex auto'])
            else:
                logging.warning('you must use "set_port_speed" or "set_port_duplex"')
        elif autoneg is True:
            self.exec_cmd([self._iface(port), 'negotiation', 'no speed', 'no duplex'])
        else:
            self.exec_cmd([self._iface(port), 'no negotiation'])

    def set_port_speed(self, port: int, speed: int) -> None:
        if self.device_type == self.EDGE_SWITCH_5XP:
            raise NotImplementedError('speed control is not supported on EdgeSwitch 5XP')
        self.exec_cmd([self._iface(port), 'speed ' + str(speed)])

    def set_port_duplex(self, port: int, duplex: str) -> None:
        if self.device_type == self.EDGE_SWITCH_5XP:
            raise NotImplementedError('duplex control is not supported on EdgeSwitch 5XP')
        self.exec_cmd([self._iface(port), 'duplex ' + duplex])

    def close(self) -> None:
        if self.device_type == self.EDGE_SWITCH_5XP:
            self.ssh_client.close()
        else:
            self.ssh_client.disconnect()


def get_endnode_mac_by_interface(endnode: EndnodeSsh, if_name: str) -> str:
    ip_info = endnode.exec_cmd(f'ip addr show {if_name}')
    regex = if_name + r':.*?link/ether ([0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2})'
    mac_addr = re.search(regex, ip_info, re.DOTALL)
    if mac_addr is None:
        return ''
    return mac_addr.group(1)


def get_endnode_ip_by_interface(endnode: EndnodeSsh, if_name: str) -> str:
    ip_info = endnode.exec_cmd(f'ip addr show {if_name}')
    regex = if_name + r':.*?inet (\d+[.]\d+[.]\d+[.]\d+)\/'
    ip_addr = re.search(regex, ip_info, re.DOTALL)
    if ip_addr is None:
        return ''
    return ip_addr.group(1)


def _host_addresses(interface_name: str, family: int) -> list[Any]:
    try:
        addresses = psutil.net_if_addrs()[interface_name]
    except KeyError as exc:
        raise ValueError(f'You must specify a valid interface name ({interface_name}).') from exc
    return [addr for addr in addresses if addr.family == family]


def get_host_ip_by_interface(interface_name: str, ip_type: int = socket.AF_INET) -> str:
    for addr in _host_addresses(interface_name, ip_type):
        return str(addr.address).replace(f'%{interface_name}', '')
    return ''


def get_host_interface_name_in_same_net(ip_addr: str) -> str:
    ip_net = ipaddress.IPv4Network(f'{ip_addr}/24', strict=False)
    for interface in psutil.net_if_addrs():
        try:
            addr = get_host_ip_by_interface(interface)
        except ValueError:
            continue
        if addr and ipaddress.IPv4Address(addr) in ip_net:
            return str(interface)
    return ''


def get_host_mac_by_interface(interface_name: str, addr_type: int = psutil.AF_LINK) -> str:
    for addr in _host_addresses(interface_name, addr_type):
        return str(addr.address).replace(f'%{interface_name}', '')
    return ''


def get_host_brcast_ip_by_interface(interface_name: str, ip_type: int = socket.AF_INET) -> str:
    for addr in _host_addresses(interface_name, ip_type):
        if addr.broadcast:
            return str(addr.broadcast).replace(f'%{interface_name}', '')
    return ''


def get_host_info() -> tuple[int, int]:
    # Get switch configuration info from the IP address of the `switch` interface (new runners)
    switch_if_ip = get_host_ip_by_interface('switch', socket.AF_INET)
    ip_parts = switch_if_ip.split('.')
    if len(ip_parts) == 4:  # noqa: PLR2004
        sw_num = int(ip_parts[2])
        port_num = int(ip_parts[3])
        return sw_num, port_num
    raise RuntimeError('Unexpected switch IP address')


def wait_dut_ip(dut: Dut) -> str:
    dut.expect('Ethernet Got IP Address')
    return _to_str(dut.expect(r'ETHIP:(\d+\.\d+\.\d+\.\d+)').group(1))


def ping_ok(ip: str, count: int = 2) -> bool:
    return subprocess.call(['ping', ip, '-c', str(count)]) == 0  # noqa: S603, S607


def assert_reachable(ip: str, name: str) -> None:
    if not ping_ok(ip):
        raise RuntimeError(f'{name} is not reachable')


def run_iperf(  # noqa: PLR0913
    proto: str,
    endnode: EndnodeSsh,
    server_ip: str,
    bandwidth_lim: int = 10,
    interval: int = 5,
    server_if: str = '',
    client_if: str = '',
) -> float:
    proto_args = [] if proto == 'tcp' else ['-u']

    if ipaddress.ip_address(server_ip).is_multicast:
        server_proc = subprocess.Popen(  # noqa: S603, S607
            ['iperf', '-u', '-s', '-i', '1', '-t', str(interval), '-B', f'{server_ip}%{server_if}'],  # noqa: S607
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        endnode_ip = get_endnode_ip_by_interface(endnode, client_if)
        if endnode_ip == '':
            raise RuntimeError('End node IP address not found')
        client_res = endnode.exec_cmd(f'iperf -u -c {server_ip} -t {interval} -i 1 -b {bandwidth_lim}M --ttl 5 -B {endnode_ip}')
        if server_proc.wait(10) is None:
            server_proc.terminate()
    else:
        server_proc = subprocess.Popen(  # noqa: S603, S607
            ['iperf', *proto_args, '-s', '-i', '1', '-t', str(interval)],  # noqa: S607
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        proto_opt = ' '.join(proto_args)
        client_res = endnode.exec_cmd(f'iperf {proto_opt} -c {server_ip} -t {interval} -i 1 -b {bandwidth_lim}M'.replace('  ', ' '))
        if server_proc.wait(10) is None:
            server_proc.terminate()

    try:
        server_res = server_proc.communicate(timeout=15)[0]
    except subprocess.TimeoutExpired:
        server_proc.kill()
        server_res = server_proc.communicate()[0]

    logging.info('iperf client:\n%s', client_res)
    logging.info('iperf server:\n%s', server_res)

    server_bandwidth_log_pattern = r'(\d+\.\d+)\s*-\s*(\d+.\d+)\s+sec\s+[\d.]+\s+MBytes\s+([\d.]+)\s+Mbits\/sec'
    performance = re.search(server_bandwidth_log_pattern, server_res, re.DOTALL)
    if performance is None:
        return -1.0
    return float(performance.group(3))


def send_unicast_msg_host_to_endnode(endnode: EndnodeSsh, endnode_ip: str, port: int, test_msg: str) -> str:
    endnode.exec_cmd_async(f'timeout 4s nc -u -w 0 -l -p {port}')
    time.sleep(1)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(test_msg.encode('utf-8'), (endnode_ip, port))
    except OSError as exc:
        logging.error('Host unicast send failed %s', exc)
        sock.close()
        return ''

    nc_endnode_out = endnode.get_async_res()
    sock.close()
    return nc_endnode_out


def send_unicast_msg_endnode_to_host(endnode: EndnodeSsh, host_ip: str, port: int, test_msg: str) -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.settimeout(5)
    try:
        sock.bind(('', port))  # noqa: S104
    except OSError as exc:
        logging.error('Host bind failed %s', exc)
        sock.close()
        return ''

    time.sleep(1)
    endnode.exec_cmd(f'echo -n "{test_msg}" | nc -w0 -u {host_ip} {port}')

    nc_host_out = ''
    try:
        nc_host_out = sock.recv(1500).decode('utf-8')
    except TimeoutError:
        logging.error('Host recv timed out after 5 seconds')
    except OSError as exc:
        logging.error('Host recv failed %s', exc)

    sock.close()
    return nc_host_out


def perform_transmission_test(endnode: EndnodeSsh, host_if: str, endnode_if: str) -> tuple[bool, bool]:
    """Send a unicast UDP message in both directions. Returns (host→endnode, endnode→host)."""
    endnode_ip = get_endnode_ip_by_interface(endnode, endnode_if)
    host_ip = get_host_ip_by_interface(host_if)
    if not endnode_ip or not host_ip:
        raise RuntimeError('Host or endnode IP address not found')

    test_msg = 'Transmission'
    r2e_success = test_msg in send_unicast_msg_host_to_endnode(endnode, endnode_ip, 12345, test_msg)
    e2r_success = test_msg in send_unicast_msg_endnode_to_host(endnode, host_ip, 12346, test_msg)
    return (r2e_success, e2r_success)


# TODO: check, it looks fishy, could I use scapy instead?
def _l2_broadcast_script(if_name: str, eth_type: int, payload: str, count: int, interval: float) -> str:
    return (
        'import socket\n'
        'import time\n'
        f'iface = {if_name!r}\n'
        f'payload = {payload.encode("utf-8")!r}\n'
        "mac = open(f'/sys/class/net/{iface}/address').read().strip()\n"
        "src = bytes.fromhex(mac.replace(':', ''))\n"
        f'pkt = bytes.fromhex("ffffffffffff") + src + ({eth_type}).to_bytes(2, "big") + payload\n'
        'sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)\n'
        'sock.bind((iface, 0))\n'
        'try:\n'
        f'    for _ in range({count}):\n'
        '        sock.send(pkt)\n'
        f'        time.sleep({interval})\n'
        'finally:\n'
        '    sock.close()\n'
    )


def send_l2_broadcast_host(if_name: str, payload: str, eth_type: int = L2_ETH_TYPE) -> None:
    script = _l2_broadcast_script(if_name, eth_type, payload, 5, 0.3)
    proc = subprocess.run(  # noqa: S603
        _privileged(['python3', '-']),
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f'Host L2 broadcast failed: {proc.stderr or proc.stdout}')


def send_l2_broadcast_endnode(
    endnode: EndnodeSsh,
    if_name: str,
    payload: str,
    eth_type: int = L2_ETH_TYPE,
) -> str:
    script = _l2_broadcast_script(if_name, eth_type, payload, 5, 0.3)
    b64 = base64.b64encode(script.encode()).decode()
    cmd = f'echo {b64} | base64 -d | sudo python3 -'
    return endnode.exec_cmd(cmd)


def tcpdump_cmd(if_name: str, timeout: int = 5) -> str:
    return f'timeout {timeout} tcpdump -p -n -A -l -i {if_name} ether proto 0x7000'


def start_tcpdump_host(if_name: str, timeout: int = 5) -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603
        _privileged(tcpdump_cmd(if_name, timeout).split()),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def finish_tcpdump(proc: subprocess.Popen[str]) -> str:
    out, _ = proc.communicate()
    return out or ''


def tcpdump_host(if_name: str, timeout: int = 5) -> str:
    proc = subprocess.run(  # noqa: S603
        _privileged(tcpdump_cmd(if_name, timeout).split()),
        text=True,
        capture_output=True,
        check=False,
    )
    return '\n'.join(part for part in (proc.stdout, proc.stderr) if part)


def tcpdump_endnode(endnode: EndnodeSsh, if_name: str, timeout: int = 5) -> str:
    return endnode.exec_cmd(tcpdump_cmd(if_name, timeout))


def capture_l2_both(endnode: EndnodeSsh, host_if: str, endnode_if: str, timeout: int = 5) -> tuple[str, str]:
    endnode.exec_cmd_async(tcpdump_cmd(endnode_if, timeout))
    time.sleep(0.5)
    host_out = tcpdump_host(host_if, timeout)
    endnode_out = endnode.get_async_res()
    return host_out, endnode_out


def assert_l2_contains(output: str, needle: str, should_contain: bool, who: str) -> None:
    present = needle in output
    if should_contain and not present:
        logging.error(output)
        raise RuntimeError(f'{who} should have received {needle!r}, but did not')
    if not should_contain and present:
        logging.error(output)
        raise RuntimeError(f'{who} should not have received {needle!r}, but did')


class KszTestbed:
    """Runner (local host) + endnode VM + infrastructure switch used by KSZ8863 tests."""

    def __init__(  # noqa: PLR0913
        self,
        endnode: EndnodeSsh,
        switch: SwitchSsh,
        host_port: int,
        endnode_port: int,
        endnode_if: str,
        host_if: str = '',
    ) -> None:
        self.endnode = endnode
        self.switch = switch
        self.host_port = host_port
        self.endnode_port = endnode_port
        self.endnode_if = endnode_if
        self.host_if = host_if

    def attach_dut_network(self, dut_ip: str) -> None:
        env_if = os.getenv('ETH_TEST_IF', '')
        if env_if:
            self.host_if = env_if
        else:
            self.host_if = get_host_interface_name_in_same_net(dut_ip)
        if not self.host_if:
            raise RuntimeError(f'Host interface in the same network as {dut_ip} not found')

        if not self.endnode_if:
            self.endnode_if = 'dut_p2'

        logging.info('Host IF %s MAC %s IP %s', self.host_if, self.host_mac(), self.host_ip())
        logging.info('Endnode IF %s MAC %s', self.endnode_if, self.endnode_mac())

    def host_mac(self) -> str:
        return get_host_mac_by_interface(self.host_if).lower()

    def host_ip(self) -> str:
        return get_host_ip_by_interface(self.host_if)

    def endnode_mac(self) -> str:
        return get_endnode_mac_by_interface(self.endnode, self.endnode_if).lower()

    def endnode_ip(self) -> str:
        return get_endnode_ip_by_interface(self.endnode, self.endnode_if)

    def wait_endnode_ip(self, bounce: bool = False) -> str:
        if not self.endnode_if:
            raise RuntimeError('Endnode interface is not known; call attach_dut_network() first')
        if bounce:
            self.endnode.exec_cmd(f'sudo ip link set down dev {self.endnode_if}')
            self.endnode.exec_cmd(f'sudo ip link set up dev {self.endnode_if}')
        for i in range(15):
            ip_addr = self.endnode_ip()
            if ip_addr:
                logging.info('Endnode IP %s', ip_addr)
                return ip_addr
            time.sleep(1)
            logging.info('End node waiting for DHCP IP addr, %isec...', i)
        raise RuntimeError('End node IP address not found')

    def restore_ports(self) -> None:
        self.switch.switch_port_up(self.host_port)
        self.switch.switch_port_up(self.endnode_port)

    def close(self) -> None:
        try:
            self.restore_ports()
        except Exception as exc:
            logging.warning('Failed to restore switch ports: %s', exc)
        self.endnode.close()
        self.switch.close()


def connect_ksz_testbed() -> KszTestbed:
    endnode_if = 'dut_p2'
    subprocess.call(['sudo', 'ip', 'link', 'set', 'down', 'dev', endnode_if])  # noqa: S603, S607

    sw_num, port_num = get_host_info()
    port_num_endnode = int(port_num) + 1
    dev_user = ETHERNET_TEST_USER or ''
    dev_password = ETHERNET_TEST_PASSWORD or ''
    if not dev_user:
        raise RuntimeError('ETHERNET_TEST_USER is required to control the testbed switch')

    endnode = EndnodeSsh(f'10.10.{sw_num}.{port_num_endnode}', ETHVM_ENDNODE_USER)
    try:
        switch = SwitchSsh(f'10.10.{sw_num}.100', dev_user, dev_password, SwitchSsh.DEVICE_AUTO)
    except Exception:
        endnode.close()
        raise

    testbed = KszTestbed(endnode, switch, int(port_num), port_num_endnode, endnode_if)
    try:
        testbed.restore_ports()
    except Exception:
        testbed.close()
        raise
    logging.info('KSZ testbed: switch 10.10.%s.100 host port %s endnode port %s', sw_num, port_num, port_num_endnode)
    return testbed
