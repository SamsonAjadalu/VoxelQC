"""A loopback TCP relay with an ephemeral, mutually authenticated TLS channel."""

import asyncio
import socket
import ssl
import subprocess
import sys
from contextlib import suppress
from pathlib import Path


def make_credentials(directory):
    """Generate a private session CA and distinct server and client identities."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    ca = directory / "ca.pem"
    ca_key = directory / "ca.key"
    config = directory / "certificate.cnf"
    config.write_text("""[req]
distinguished_name = dn
prompt = no
x509_extensions = ca
[dn]
CN = VoxelQC session CA
[ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
[server]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:localhost
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid, issuer
[client]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = clientAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid, issuer
""", encoding="utf-8")

    def openssl(*args):
        command = ["openssl", *map(str, args)]
        if sys.platform == "win32":
            # WSL inherits the Windows working directory, including paths with spaces.
            command = ["wsl.exe", "--exec", "openssl",
                       *(arg.name if isinstance(arg, Path) else arg for arg in args)]
        result = subprocess.run(command, cwd=directory if sys.platform == "win32" else None,
                                capture_output=True, text=True, encoding="utf-8", check=False)
        if result.returncode:
            raise ValueError("Could not create the remote session credentials: " + result.stderr.strip())

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", "30",
            "-config", config, "-keyout", ca_key, "-out", ca)
    for role, name in (("server", "localhost"), ("client", "VoxelQC reviewer")):
        request, key, certificate = (directory / (role + suffix) for suffix in (".csr", ".key", ".pem"))
        openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=" + name,
                "-config", config, "-keyout", key, "-out", request)
        openssl("x509", "-req", "-in", request, "-CA", ca, "-CAkey", ca_key, "-CAcreateserial",
                "-days", "30", "-sha256", "-extfile", config, "-extensions", role, "-out", certificate)
    # The private CA key is unnecessary after the two identities are signed.
    ca_key.unlink()


def client_tls(directory):
    context = ssl.create_default_context(cafile=directory / "ca.pem")
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(directory / "client.pem", directory / "client.key")
    return context


def loopback_listener(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen()
        return sock
    except OSError:
        sock.close()
        raise


async def transfer(reader, writer):
    while chunk := await reader.read(64 * 1024):
        writer.write(chunk)
        await writer.drain()


async def close_stream(writer):
    writer.close()
    with suppress(OSError, TimeoutError):
        await asyncio.wait_for(writer.wait_closed(), 2)


class TLSRelay:
    """Forward ordinary browser TCP traffic over the authenticated SSH channel."""

    def __init__(self, tunnel_port, context):
        self.port, self.context = tunnel_port, context
        self.last_error = None

    async def handle(self, reader, writer):
        upstream = None
        copies = []
        try:
            remote_reader, upstream = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", self.port, ssl=self.context, server_hostname="localhost"),
                timeout=20)
            copies = [asyncio.create_task(transfer(reader, upstream)),
                      asyncio.create_task(transfer(remote_reader, writer))]
            done, _ = await asyncio.wait(copies, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (OSError, TimeoutError) as exc:
            self.last_error = str(exc)
        finally:
            for task in copies:
                task.cancel()
            await asyncio.gather(*copies, return_exceptions=True)
            await close_stream(writer)
            if upstream is not None:
                await close_stream(upstream)


async def check_viewer(port):
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 5)
    try:
        writer.write(f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
        response = await asyncio.wait_for(reader.readline(), 20)
        if not response.startswith((b"HTTP/1.1 200 ", b"HTTP/1.0 200 ")):
            raise OSError("The tunnel did not return the VoxelQC workspace.")
    finally:
        await close_stream(writer)
