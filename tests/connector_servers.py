"""Throwaway servers for connection profile tests: a MySQL server that does the real
protocol over real TLS, and an SSH server (Paramiko) that forwards to it. Both listen on
loopback, so tests patch the connector's refusal of loopback destinations.
"""

from __future__ import annotations

import datetime
import socket
import ssl
import struct
import threading

import paramiko
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from pymysql.constants import CLIENT

DB_HOST = "db.company.test"
SSH_HOST = "bastion.company.test"
NOW = datetime.datetime.now(datetime.timezone.utc)


def _pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM)


def key_pem(key, passphrase=None, fmt=serialization.PrivateFormat.PKCS8):
    encryption = (serialization.BestAvailableEncryption(passphrase.encode()) if passphrase
                  else serialization.NoEncryption())
    return key.private_bytes(serialization.Encoding.PEM, fmt, encryption)


def ssh_key_file(path, passphrase=None):
    key = ed25519.Ed25519PrivateKey.generate()
    path.write_bytes(key_pem(key, passphrase, serialization.PrivateFormat.OpenSSH))
    return paramiko.PKey.from_path(str(path), password=passphrase.encode() if passphrase else None)


class Pki:
    """A CA, a server certificate for DB_HOST and client certificates."""

    def __init__(self, folder, name="Profile Test CA"):
        self.folder = folder
        self.ca_key = ec.generate_private_key(ec.SECP256R1())
        self.ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        self.ca = (x509.CertificateBuilder().subject_name(self.ca_name).issuer_name(self.ca_name)
                   .public_key(self.ca_key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(NOW - datetime.timedelta(days=2))
                   .not_valid_after(NOW + datetime.timedelta(days=30))
                   .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                   .sign(self.ca_key, hashes.SHA256()))
        self.ca_path = self.write("ca.pem", _pem(self.ca))
        self.server_cert, self.server_key = self.issue("server", DB_HOST, ExtendedKeyUsageOID.SERVER_AUTH)

    def write(self, name, data):
        path = self.folder / name
        path.write_bytes(data)
        return str(path)

    def issue(self, stem, common_name, usage, *, expired=False, passphrase=None):
        key = ec.generate_private_key(ec.SECP256R1())
        end = NOW - datetime.timedelta(hours=1) if expired else NOW + datetime.timedelta(days=30)
        builder = (x509.CertificateBuilder()
                   .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)]))
                   .issuer_name(self.ca_name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number())
                   .not_valid_before(NOW - datetime.timedelta(days=1)).not_valid_after(end)
                   .add_extension(x509.ExtendedKeyUsage([usage]), critical=False))
        if usage == ExtendedKeyUsageOID.SERVER_AUTH:
            builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(common_name)]), critical=False)
        cert = builder.sign(self.ca_key, hashes.SHA256())
        return (self.write(f"{stem}.crt", _pem(cert)),
                self.write(f"{stem}.key", key_pem(key, passphrase)))

    def client(self, stem="client", **options):
        return self.issue(stem, "dba", ExtendedKeyUsageOID.CLIENT_AUTH, **options)


def _listener():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(16)
    return server


def _packet(seq, payload):
    return struct.pack("<I", len(payload))[:3] + bytes([seq]) + payload


def _lenenc(value: bytes) -> bytes:
    return bytes([len(value)]) + value


OK = b"\x00\x00\x00\x02\x00\x00\x00"
EOF = b"\xfe\x00\x00\x02\x00"


class FakeMySQL:
    """TLS, optional required client certificate, mysql_clear_password, and the few
    statements the connector sends. It records what it received."""

    def __init__(self, pki, *, password="secret-password", require_client_cert=False, offer_tls=True):
        self.password, self.offer_tls = password, offer_tls
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(pki.server_cert, pki.server_key)
        if require_client_cert:
            self.context.verify_mode = ssl.CERT_REQUIRED
            self.context.load_verify_locations(pki.ca_path)
        self.received_passwords, self.queries, self.client_certificates = [], [], []
        self.read_only = b"1"
        self.open_sessions = 0
        self.server = _listener()
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.server.close()

    def _accept(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    @staticmethod
    def _read(stream):
        header = stream.read(4)
        if len(header) < 4:
            raise EOFError
        return header[3], stream.read(header[0] | header[1] << 8 | header[2] << 16)

    def _greeting(self):
        caps = (CLIENT.LONG_PASSWORD | CLIENT.PROTOCOL_41 | CLIENT.SECURE_CONNECTION | CLIENT.CONNECT_WITH_DB
                | CLIENT.PLUGIN_AUTH | CLIENT.PLUGIN_AUTH_LENENC_CLIENT_DATA
                | (CLIENT.SSL if self.offer_tls else 0))
        return (b"\x0a8.4.0\0" + struct.pack("<I", 1) + b"A" * 8 + b"\0" + struct.pack("<H", caps & 0xFFFF)
                + bytes([255]) + struct.pack("<H", 2) + struct.pack("<H", caps >> 16) + bytes([21])
                + b"\0" * 10 + b"B" * 12 + b"\0caching_sha2_password\0")

    def _serve(self, connection):
        self.open_sessions += 1
        try:
            connection.settimeout(10)
            connection.sendall(_packet(0, self._greeting()))
            # Exactly the 36 bytes of the TLS request, so no TLS bytes are swallowed.
            request = b""
            while len(request) < 36:
                chunk = connection.recv(36 - len(request))
                if not chunk:
                    return
                request += chunk
            tls = self.context.wrap_socket(connection, server_side=True)
            connection = tls
            if tls.getpeercert(binary_form=True):
                self.client_certificates.append(tls.getpeercert(binary_form=True))
            stream = tls.makefile("rb")
            seq, _ = self._read(stream)
            tls.sendall(_packet(seq + 1, b"\xfemysql_clear_password\0"))
            seq, answer = self._read(stream)
            password = answer.rstrip(b"\0").decode("latin-1")
            self.received_passwords.append(password)
            if password != self.password:
                tls.sendall(_packet(seq + 1, b"\xff" + struct.pack("<H", 1045) + b"#28000Access denied"))
                return
            tls.sendall(_packet(seq + 1, OK))
            while True:
                _, command = self._read(stream)
                if command[0] == 1:  # COM_QUIT
                    return
                sql = command[1:].decode("utf-8", "replace")
                self.queries.append(sql)
                tls.sendall(self._answer(sql))
        except (OSError, EOFError, ssl.SSLError):
            pass
        finally:
            connection.close()
            self.open_sessions -= 1

    def _answer(self, sql):
        if "@@SESSION.transaction_read_only" in sql:
            return self._rows("transaction_read_only", [self.read_only])
        if sql.startswith("SHOW DATABASES"):
            return self._rows("Database", [b"appdb"])
        return _packet(1, OK)

    def _rows(self, name, values):
        column = b"".join(_lenenc(part) for part in (b"def", b"", b"", b"", name.encode(), b""))
        column += b"\x0c" + struct.pack("<HIBHB", 33, 255, 253, 0, 0) + b"\0\0"
        packets = [b"\x01", column, EOF] + [_lenenc(value) for value in values] + [EOF]
        return b"".join(_packet(index + 1, payload) for index, payload in enumerate(packets))


class FakeSSH:
    """An SSH server that allows one user by key or password and forwards direct-tcpip
    to wherever `route` says."""

    def __init__(self, route, *, user="jump", password="ssh-password", public_key=None, host_key=None):
        self.route, self.user, self.password = route, user, password
        self.public_key = public_key
        self.host_key = host_key or paramiko.RSAKey.from_private_key(
            __import__("io").StringIO(key_pem(
                rsa.generate_private_key(public_exponent=65537, key_size=2048),
                fmt=serialization.PrivateFormat.TraditionalOpenSSL).decode()))
        self.auth_attempts, self.forwards, self.transports = [], [], []
        self.server = _listener()
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.server.close()
        self.drop()

    def drop(self):
        for transport in self.transports:
            transport.close()

    def active(self):
        return [t for t in self.transports if t.is_active()]

    def _accept(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection):
        transport = paramiko.Transport(connection)
        transport.add_server_key(self.host_key)
        self.transports.append(transport)
        destinations = {}
        outer = self

        class Server(paramiko.ServerInterface):
            def get_allowed_auths(self, username):
                return "publickey,password"

            def check_auth_password(self, username, password):
                outer.auth_attempts.append("password")
                ok = username == outer.user and password == outer.password
                return paramiko.AUTH_SUCCESSFUL if ok else paramiko.AUTH_FAILED

            def check_auth_publickey(self, username, key):
                outer.auth_attempts.append("publickey")
                ok = (username == outer.user and outer.public_key is not None
                      and key.asbytes() == outer.public_key.asbytes())
                return paramiko.AUTH_SUCCESSFUL if ok else paramiko.AUTH_FAILED

            def check_channel_direct_tcpip_request(self, chanid, origin, destination):
                outer.forwards.append(destination)
                destinations[chanid] = destination
                return paramiko.OPEN_SUCCEEDED

        try:
            transport.start_server(server=Server())
            while transport.is_active():
                channel = transport.accept(0.2)
                if channel is not None:
                    self._forward(channel, destinations[channel.get_id()])
        except (OSError, EOFError, paramiko.SSHException):
            pass

    def _forward(self, channel, destination):
        upstream = socket.create_connection(self.route(destination), timeout=10)

        def pump(receive, send):
            try:
                while data := receive(32768):
                    send(data)
            except Exception:  # either side closing ends the forward
                pass
            for end in (channel, upstream):
                try:
                    end.close()
                except Exception:  # the client has already gone
                    pass

        for pair in ((channel.recv, upstream.sendall), (upstream.recv, channel.sendall)):
            threading.Thread(target=pump, args=pair, daemon=True).start()
