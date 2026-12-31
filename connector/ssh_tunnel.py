"""One SSH forward for one MySQL connection.

No port is opened for others to connect to: the forwarded channel is bridged to one end of
a private socket pair and the MySQL driver gets the other end. Closing that end, however it
happens, closes the channel and the SSH connection.

The server's host key must be exactly the approved one, and it is checked before anything
is sent to authenticate. Unknown keys are never accepted, ssh_config and known_hosts are
not read, no command is run, and the agent is never forwarded.
"""

from __future__ import annotations

import base64
import logging
import socket
import threading
import weakref

import paramiko

from connector.access import SshSettings, check_local_path, fingerprint

SSH_TIMEOUT_SECONDS = 10
_CHUNK = 32768
_MAX_KEY_BYTES = 64 * 1024

# Paramiko logs server names and failures; nothing from it belongs in the application log.
logging.getLogger("paramiko").addHandler(logging.NullHandler())
logging.getLogger("paramiko").propagate = False


class TunnelError(Exception):
    """The message is a stable error code."""


_live: "weakref.WeakSet[Tunnel]" = weakref.WeakSet()


class Tunnel:
    def __init__(self, transport: paramiko.Transport, channel):
        self.transport, self.channel = transport, channel
        self.client, self._bridge = socket.socketpair()
        self._closed = threading.Lock()
        self.threads = [threading.Thread(target=target, name="ssh-forward", daemon=True)
                        for target in (self._send, self._receive)]
        for thread in self.threads:
            thread.start()
        _live.add(self)

    def _send(self) -> None:
        try:
            while data := self._bridge.recv(_CHUNK):
                self.channel.sendall(data)
        except Exception:
            pass
        self.close()

    def _receive(self) -> None:
        try:
            while data := self.channel.recv(_CHUNK):
                self._bridge.sendall(data)
        except Exception:
            pass
        self.close()

    @property
    def closed(self) -> bool:
        return not self.transport.is_active()

    def close(self) -> None:
        if not self._closed.acquire(blocking=False):
            return
        # shutdown() wakes both pump threads and gives the MySQL side end of file.
        try:
            self._bridge.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        for item in (self._bridge, self.channel, self.transport):
            try:
                item.close()
            except Exception:
                pass
        _live.discard(self)


def close_all() -> None:
    for tunnel in list(_live):
        tunnel.close()
        try:
            tunnel.client.close()
        except OSError:
            pass


def live_count() -> int:
    return len(_live)


def _transport(address: str, family: int, port: int, key_types: tuple[str, ...] | None) -> paramiko.Transport:
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.settimeout(SSH_TIMEOUT_SECONDS)
        sock.connect((address, port))
    except TimeoutError:
        sock.close()
        raise TunnelError("ssh_timeout") from None
    except OSError:
        sock.close()
        raise TunnelError("ssh_unreachable") from None
    transport = paramiko.Transport(sock)
    transport.banner_timeout = transport.handshake_timeout = transport.auth_timeout = SSH_TIMEOUT_SECONDS
    try:
        if key_types:
            options = transport.get_security_options()
            options.key_types = key_types
        transport.start_client(timeout=SSH_TIMEOUT_SECONDS)
        # Paramiko returns, without raising, when the timeout passes: check it finished.
        transport.get_remote_server_key()
    except Exception:
        transport.close()
        raise TunnelError("ssh_handshake_failed") from None
    return transport


def fetch_host_key(address: str, family: int, port: int) -> tuple[str, str]:
    """(key type, base64 key) of an SSH server, for the user to approve. No login is tried."""
    transport = _transport(address, family, port, None)
    try:
        key = transport.get_remote_server_key()
        return key.get_name(), base64.b64encode(key.asbytes()).decode("ascii")
    finally:
        transport.close()


def _load_key(ssh: SshSettings, passphrase: str | None) -> paramiko.PKey:
    path = check_local_path(ssh.key_path)
    try:
        with open(path, "rb") as handle:
            if len(handle.read(_MAX_KEY_BYTES + 1)) > _MAX_KEY_BYTES:
                raise TunnelError("ssh_key_invalid")
        # Bytes: Paramiko 5 hands this straight to cryptography.
        key = paramiko.PKey.from_path(path, password=passphrase.encode("utf-8") if passphrase else None)
    except TunnelError:
        raise
    except OSError:
        raise TunnelError("ssh_key_unavailable") from None
    except paramiko.PasswordRequiredException:
        raise TunnelError("ssh_passphrase_required") from None
    except TypeError:
        # cryptography raises TypeError for an encrypted PEM key with no passphrase.
        raise TunnelError("ssh_passphrase_required" if not passphrase else "ssh_key_invalid") from None
    except Exception:
        raise TunnelError("ssh_key_invalid") from None
    if ssh.cert_path:
        try:
            key.load_certificate(check_local_path(ssh.cert_path))
        except Exception:
            raise TunnelError("ssh_certificate_invalid") from None
    return key


def agent_fingerprints() -> list[str]:
    """Fingerprints of the keys the running SSH agent holds."""
    agent = None
    try:
        agent = paramiko.Agent()
        return [fingerprint(base64.b64encode(key.asbytes()).decode("ascii")) for key in agent.get_keys()]
    except Exception:
        raise TunnelError("ssh_agent_unavailable") from None
    finally:
        if agent is not None:
            agent.close()


def _authenticate(transport: paramiko.Transport, ssh: SshSettings, secret: str | None) -> None:
    agent = None
    try:
        if ssh.method == "password":
            if not secret:
                raise TunnelError("ssh_secret_required")
            transport.auth_password(ssh.user, secret)
        elif ssh.method == "key":
            transport.auth_publickey(ssh.user, _load_key(ssh, secret))
        else:
            agent = paramiko.Agent()
            # Only the approved key is offered, so other keys cannot use up the server's tries.
            key = next((k for k in agent.get_keys() if fingerprint(
                base64.b64encode(k.asbytes()).decode("ascii")) == ssh.agent_fingerprint), None)
            if key is None:
                raise TunnelError("ssh_agent_key_not_found")
            transport.auth_publickey(ssh.user, key)
    except TunnelError:
        raise
    except Exception:
        raise TunnelError("ssh_auth_failed") from None
    finally:
        if agent is not None:
            agent.close()
    if not transport.is_authenticated():
        raise TunnelError("ssh_auth_failed")


def open_tunnel(ssh: SshSettings, *, address: str, family: int, destination: tuple[str, int],
                secret: str | None, on_host_verified=None) -> Tunnel:
    """A tunnel through the bastion at `address` (already DNS-checked) to `destination`
    (the database's already approved IP and port)."""
    pinned = base64.b64decode(ssh.host_key)
    # An RSA host key is used with SHA-2 signatures only.
    key_types = ("rsa-sha2-512", "rsa-sha2-256") if ssh.host_key_type == "ssh-rsa" else (ssh.host_key_type,)
    transport = _transport(address, family, ssh.port, key_types)
    try:
        if transport.get_remote_server_key().asbytes() != pinned:
            raise TunnelError("ssh_host_key_mismatch")
        if on_host_verified:
            on_host_verified()
        _authenticate(transport, ssh, secret)
        try:
            channel = transport.open_channel(
                "direct-tcpip", destination, ("127.0.0.1", 0), timeout=SSH_TIMEOUT_SECONDS)
        except Exception:
            raise TunnelError("ssh_forward_failed") from None
        return Tunnel(transport, channel)
    except BaseException:
        transport.close()
        raise
