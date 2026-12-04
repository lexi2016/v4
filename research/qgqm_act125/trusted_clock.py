"""ACT-125 NTP transport via the already configured system SOCKS5 relay."""

from datetime import datetime
import ipaddress
import math
import re
import socket
import struct
import subprocess
from time import monotonic, sleep, time

from research.qgqm_act124 import qgqm_v1_2_runtime_sop_runner as sop


_MAX_QUORUM_ROUNDS = 3
_QUORUM_RETRY_DELAY_SECONDS = 0.2


def system_proxy():
    result = subprocess.run(["/usr/sbin/scutil", "--proxy"], capture_output=True, text=True,
                            timeout=3, check=True)
    values = dict(re.findall(r"^\s*(SOCKSEnable|SOCKSProxy|SOCKSPort)\s*:\s*([^\n]+)$",
                             result.stdout, flags=re.MULTILINE))
    host = values.get("SOCKSProxy", "").strip()
    port = values.get("SOCKSPort", "").strip()
    if values.get("SOCKSEnable", "").strip() != "1" or not host or not port.isascii() or not port.isdecimal():
        raise sop.NtpTransportUnavailable("ACT125_CONFIGURED_SOCKS5_RELAY_REQUIRED")
    if not 1 <= int(port) <= 65535:
        raise sop.NtpTransportUnavailable("ACT125_CONFIGURED_SOCKS5_PORT_INVALID")
    return host, int(port)


def _exact(sock, count):
    data = bytearray()
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise sop.NtpTransportUnavailable("ACT125_SOCKS5_CONTROL_CLOSED")
        data.extend(chunk)
    return bytes(data)


def _address(read, family):
    if family == 1:
        return str(ipaddress.IPv4Address(read(4)))
    if family == 4:
        return str(ipaddress.IPv6Address(read(16)))
    if family == 3:
        size = read(1)[0]
        if not size:
            raise sop.GateError("ACT125_SOCKS5_EMPTY_DOMAIN")
        try:
            return read(size).decode("ascii")
        except UnicodeDecodeError as exc:
            raise sop.GateError("ACT125_SOCKS5_INVALID_DOMAIN") from exc
    raise sop.GateError("ACT125_SOCKS5_REPLY_ADDRESS_TYPE_INVALID")


def _relay(control, proxy_host):
    control.sendall(b"\x05\x01\x00")
    if _exact(control, 2) != b"\x05\x00":
        raise sop.NtpTransportUnavailable("ACT125_SOCKS5_NO_AUTH_METHOD_UNAVAILABLE")
    control.sendall(b"\x05\x03\x00\x01" + bytes(6))
    ver, status, reserved, kind = _exact(control, 4)
    if (ver, reserved) != (5, 0):
        raise sop.GateError("ACT125_SOCKS5_ASSOCIATE_PROTOCOL_INVALID")
    if status != 0:
        raise sop.NtpTransportUnavailable("ACT125_SOCKS5_UDP_ASSOCIATE_UNAVAILABLE")
    address = _address(lambda n: _exact(control, n), kind)
    port = int.from_bytes(_exact(control, 2), "big")
    if not port:
        raise sop.GateError("ACT125_SOCKS5_UDP_RELAY_PORT_INVALID")
    if address in {"0.0.0.0", "::"}:
        address = proxy_host
    return address, port


def _unwrap(datagram, requested_host):
    if len(datagram) < 4 or datagram[:3] != bytes(3):
        raise sop.GateError("ACT125_SOCKS5_NTP_UDP_RESERVATION_OR_FRAGMENT_INVALID")
    position = 4

    def read(size):
        nonlocal position
        end = position + size
        if end > len(datagram):
            raise sop.GateError("ACT125_SOCKS5_NTP_UDP_HEADER_TRUNCATED")
        part = datagram[position:end]
        position = end
        return part

    host = _address(read, datagram[3])
    port = int.from_bytes(read(2), "big")
    if port != 123 or (datagram[3] == 3 and host != requested_host):
        raise sop.GateError("ACT125_SOCKS5_NTP_WRONG_SOURCE")
    return datagram[position:]


def _parse_ntp(recv, tx, host, wall_sent, wall_received, elapsed):
    if len(recv) < 48 or abs(wall_received - wall_sent - elapsed) > 0.05:
        raise sop.GateError("NTP_INVALID_REPLY_OR_LOCAL_CLOCK_STEP")
    flags, stratum = recv[:2]
    if (flags >> 6 == 3 or (flags >> 3) & 7 not in (3, 4) or flags & 7 != 4
            or not 1 <= stratum <= 15 or recv[24:32] != tx):
        raise sop.GateError("NTP_UNSYNCHRONIZED_OR_UNMATCHED")
    t2 = sop._ntp_value(recv[32:40])
    t3 = sop._ntp_value(recv[40:48])
    if not wall_sent - 10 < t2 <= t3 < wall_received + 10:
        raise sop.GateError("NTP_INVALID_SERVER_TIMES")
    delay = wall_received - wall_sent - (t3 - t2)
    if delay < -0.02:
        raise sop.GateError("NTP_INVALID_NEGATIVE_DELAY")
    dispersion = int.from_bytes(recv[8:12], "big") / 65536
    offset = ((t2 - wall_sent) + (t3 - wall_received)) / 2
    return sop.NtpReading(host, offset, max(0.0, delay), dispersion)


def query_via_proxy(host, proxy):
    if host not in sop._DEFAULT_NTP_HOSTS:
        raise sop.GateError("ACT125_NTP_PEER_NOT_APPROVED")
    wire_host = host.encode("ascii")
    envelope = b"\x00\x00\x00\x03" + bytes([len(wire_host)]) + wire_host + b"\x00\x7b"
    with socket.create_connection(proxy, timeout=1.0) as control:
        relay = _relay(control, proxy[0])
        family, socktype, proto, _, endpoint = socket.getaddrinfo(relay[0], relay[1], type=socket.SOCK_DGRAM)[0]
        with socket.socket(family, socktype, proto) as datagram:
            datagram.settimeout(1.7)
            datagram.connect(endpoint)
            started = monotonic()
            wall_sent = time() + sop._EPOCH
            integral = math.floor(wall_sent)
            if not 0 <= integral < sop._NTP_FRACTION:
                raise sop.GateError("UNSUPPORTED_NTP_ERA")
            tx = struct.pack("!II", integral, int((wall_sent - integral) * sop._NTP_FRACTION))
            datagram.send(envelope + b"\x23" + bytes(39) + tx)
            packet = datagram.recv(1024)
            wall_received = time() + sop._EPOCH
            elapsed = monotonic() - started
    return _parse_ntp(_unwrap(packet, host), tx, host, wall_sent, wall_received, elapsed)


class RoutedTrustedClock:
    """Same fixed peer/uncertainty and wall-clock policy as ACT-124."""

    def __init__(self):
        self._proxy = system_proxy()
        self._sample = None
        self.last_readings = ()

    def __call__(self):
        real, steady = time(), monotonic()
        prior = self._sample
        if prior is not None and abs((real - prior[0]) - (steady - prior[1])) > 0.05:
            self._sample = None
            self.last_readings = ()
            raise sop.GateError("LOCAL_WALL_CLOCK_STEP")
        if prior is None or steady - prior[1] >= 30:
            self._sample = None
            self.last_readings = ()
            for attempt in range(_MAX_QUORUM_ROUNDS):
                _require_stable_wall(real, steady)
                try:
                    readings = sop.clock_health(query=lambda host: query_via_proxy(host, self._proxy))
                except sop.GateError as exc:
                    if exc.args != ("NTP_QUORUM_UNAVAILABLE",) or attempt == _MAX_QUORUM_ROUNDS - 1:
                        raise
                else:
                    break
                finally:
                    _require_stable_wall(real, steady)
                sleep(_QUORUM_RETRY_DELAY_SECONDS)
            self.last_readings = readings
            self._sample = time(), monotonic()
        return datetime.now(sop.SHANGHAI)


def _require_stable_wall(real, steady):
    if abs((time() - real) - (monotonic() - steady)) > 0.05:
        raise sop.GateError("LOCAL_WALL_CLOCK_STEP")
