# SPDX-License-Identifier: GPL-3.0-only
"""Linux network selection for anDrop's Huawei runtime.

anDrop's macOS code expects a LANAddress named "en0". This module keeps that
interface name because HuaweiRuntime.run() looks it up literally, but every
address and network comes from the real Linux interface selected by the CLI.
"""
import ipaddress
import os
import re
import socket
import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class LANAddress:
    interface: str
    address: str
    network: ipaddress.IPv4Network


def private_ipv4(value):
    try:
        ip = ipaddress.ip_address(value)
        return (ip.version == 4 and ip.is_private
                and not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_reserved))
    except (ValueError, TypeError):
        return False


def _skip_interface(name):
    prefixes = ('lo', 'tun', 'tap', 'docker', 'br-', 'virbr', 'veth', 'wg', 'meta', 'utun', 'zt')
    return name.startswith(prefixes)


def detect_address():
    """Pick one private IPv4 LAN address, avoiding VPN/tunnel/virtual links."""
    try:
        text = subprocess.check_output(['ip', '-4', '-o', 'addr', 'show'], text=True,
                                       stderr=subprocess.DEVNULL, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    found = []
    for line in text.splitlines():
        match = re.search(r'^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)', line)
        if not match:
            continue
        name, address, prefix = match.groups()
        if _skip_interface(name) or not private_ipv4(address) or address.startswith('169.254.'):
            continue
        found.append((name, address, int(prefix)))
    preferred = [item for item in found if item[0].startswith(('wlo', 'wlp', 'enp', 'eno', 'eth'))]
    item = (preferred or found or [None])[0]
    if item is None:
        return None
    return item


def selected():
    address = os.environ.get('HUASHARE_ADDRESS')
    prefix = os.environ.get('HUASHARE_PREFIX')
    if address:
        try:
            return LANAddress('en0', address, ipaddress.IPv4Network(f'{address}/{prefix or 24}', strict=False))
        except ValueError:
            return None
    detected = detect_address()
    if detected is None:
        return None
    name, address, prefix = detected
    return LANAddress('en0', address, ipaddress.IPv4Network(f'{address}/{prefix}', strict=False))


def interfaces():
    item = selected()
    return [] if item is None else [item]


def lan_addresses(peer=None):
    item = selected()
    return [] if item is None else [item.address]


def interface_for_address(address):
    item = selected()
    return None if item is None or item.address != address else item.interface


def direct_local_address(peer):
    item = selected()
    if item is None:
        return None
    try:
        return item.address if ipaddress.ip_address(peer) in item.network else None
    except ValueError:
        return None


def bind_interface(sock, interface):
    pass


def lan_socket(address, kind=socket.SOCK_STREAM):
    sock = socket.socket(socket.AF_INET, kind)
    try:
        sock.bind((address, 0))
        sock.setblocking(False)
        return sock
    except BaseException:
        sock.close()
        raise


def client_socket_factory(address):
    return lambda info: socket.socket(info[0], info[1], info[2])
