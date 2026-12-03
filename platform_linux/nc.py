# SPDX-License-Identifier: GPL-3.0-only
"""A file-like TCP connection replacing anDrop's external /usr/bin/nc calls.

anDrop's sender spawns an nc child and treats its stdin/stdout as the socket.
On Linux a normal socket file descriptor already supports os.read, os.write,
os.set_blocking and select, so this is a thin wrapper rather than a process.
"""
import os
import socket
import sys


class NcSocket:
    pid = None

    def __init__(self, host, port, connect_timeout=3.0):
        self.returncode = None
        self.stdin = self.stdout = self
        local = os.environ.get('HUASHARE_ADDRESS')
        source = (local, 0) if local else None
        try:
            self._sock = socket.create_connection((host, int(port)), timeout=connect_timeout,
                                                  source_address=source)
            self._sock.settimeout(None)
        except OSError as error:
            print(f'huawei: connect failed: {type(error).__name__} errno={getattr(error, "errno", None)} '
                  f'target={_address_kind(host)} port={port}', file=sys.stderr, flush=True)
            self._sock, other = socket.socketpair()
            other.close()
            self.returncode = 1

    def fileno(self):
        return self._sock.fileno()

    def write(self, data):
        if self.returncode is not None:
            raise BrokenPipeError(32, 'nc has exited')
        self._sock.sendall(data)
        return len(data)

    def read(self, size=-1):
        return self._sock.recv(65536 if size is None or size < 0 else size)

    def flush(self):
        pass

    def poll(self):
        return self.returncode

    def close(self):
        if self.returncode is None:
            self.returncode = 0
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        try:
            self._sock.close()
        except OSError:
            pass

    terminate = kill = close

    def wait(self, timeout=None):
        return 0 if self.returncode is None else self.returncode


def _address_kind(host):
    import ipaddress
    try:
        ip = ipaddress.ip_address(str(host).split('%')[0])
    except ValueError:
        return 'unreadable'
    if ip.is_link_local:
        return f'link-local-ipv{ip.version}'
    if ip.version == 4 and ip in ipaddress.ip_network('100.64.0.0/10'):
        return 'shared-100.64/10'
    if ip.is_private:
        return f'private-ipv{ip.version}'
    return f'public-ipv{ip.version}' if ip.is_global else f'other-ipv{ip.version}'
