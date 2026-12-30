"""A local HTTPS server for tests, with a certificate made for it. Needs the ``cryptography`` package."""

from __future__ import annotations

import datetime
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import (
    hashes,
    serialization,
)
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from .local_hosts import (
    LocalServer,
    TLS_HOSTNAME,
)


def _write_self_signed_certificate(hostname: str, certificate_path: str, key_path: str) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    Path(certificate_path).write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    Path(key_path).write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )


@pytest.fixture
def local_https_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LocalServer]:
    """An HTTPS server whose certificate is valid for ``TLS_HOSTNAME`` only."""
    directory = tmp_path_factory.mktemp("tls")
    ca_path = str(directory / "certificate.pem")
    key_path = str(directory / "key.pem")
    _write_self_signed_certificate(TLS_HOSTNAME, ca_path, key_path)
    server = LocalServer(ca_path=ca_path, key_path=key_path)
    try:
        yield server
    finally:
        server.stop()
