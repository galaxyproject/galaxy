import smtplib
import ssl
from types import SimpleNamespace

import pytest

from galaxy import util


class FakeSMTP:
    """Stands in for smtplib.SMTP and smtplib.SMTP_SSL, recording what send_mail does with the connection."""

    starttls_error: Exception | None = None

    def __init__(self, host, port=0, context=None, timeout=None):
        self.host = host
        self.port = port
        self.context = context
        self.timeout = timeout
        self.credentials = None
        self.messages = []
        self.closed = False

    def starttls(self, context=None):
        if self.starttls_error:
            raise self.starttls_error
        self.context = context

    def login(self, user, password):
        self.credentials = (user, password)

    def send_message(self, msg):
        self.messages.append(msg)

    def quit(self):
        self.closed = True


class FakeSMTPWithoutStartTLS(FakeSMTP):
    starttls_error = smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server.")


class FakeSMTPWithUntrustedCertificate(FakeSMTP):
    starttls_error = ssl.SSLCertVerificationError("certificate verify failed")

    def quit(self):
        # smtplib closes the connection when the TLS handshake fails.
        super().quit()
        raise smtplib.SMTPServerDisconnected("Server not connected")


@pytest.fixture
def connections(monkeypatch):
    """The connections send_mail opens, as (class name, connection) pairs."""
    opened = []

    def connect_with(name, fake_class):
        def connect(*args, **kwargs):
            connection = fake_class(*args, **kwargs)
            opened.append((name, connection))
            return connection

        return connect

    def use(fake_class):
        monkeypatch.setattr(smtplib, "SMTP", connect_with("SMTP", fake_class))
        monkeypatch.setattr(smtplib, "SMTP_SSL", connect_with("SMTP_SSL", fake_class))

    use(FakeSMTP)
    return SimpleNamespace(opened=opened, use=use)


def _config(**kwargs):
    return SimpleNamespace(
        **{"smtp_server": "mail.example.org:587", "smtp_username": None, "smtp_password": None, **kwargs}
    )


def _send(connections, timeout=None, **config) -> FakeSMTP:
    util.send_mail("galaxy@example.org", "user@example.org", "Subject", "Body", _config(**config), timeout=timeout)
    assert len(connections.opened) == 1
    name, connection = connections.opened[0]
    assert name == ("SMTP_SSL" if config.get("smtp_ssl") else "SMTP")
    assert connection.closed
    return connection


CREDENTIALS = {"smtp_username": "galaxy", "smtp_password": "secret"}


def _assert_verifies_certificate(context: ssl.SSLContext):
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname


def _assert_does_not_verify_certificate(context: ssl.SSLContext):
    assert context.verify_mode == ssl.CERT_NONE
    assert not context.check_hostname


def test_certificate_verified_with_smtp_ssl(connections):
    connection = _send(connections, smtp_ssl=True)
    _assert_verifies_certificate(connection.context)
    assert len(connection.messages) == 1


def test_certificate_not_verified_for_starttls_without_credentials(connections):
    # Such a connection falls back to no encryption at all, so a certificate that fails verification must not stop mail.
    connection = _send(connections)
    _assert_does_not_verify_certificate(connection.context)
    assert len(connection.messages) == 1


@pytest.mark.parametrize("smtp_ssl", [False, True])
def test_certificate_verified_against_host_without_port(connections, smtp_ssl):
    # smtplib checks the certificate against the host it is given, so the port must not be part of it.
    connection = _send(connections, smtp_ssl=smtp_ssl)
    assert (connection.host, connection.port) == ("mail.example.org", 587)


@pytest.mark.parametrize("smtp_ssl", [False, True])
def test_timeout_passed_with_host_and_port(connections, smtp_ssl):
    connection = _send(connections, timeout=30, smtp_ssl=smtp_ssl)
    assert (connection.host, connection.port, connection.timeout) == ("mail.example.org", 587, 30)


def test_default_port_used_without_port(connections):
    connection = _send(connections, smtp_server="mail.example.org")
    assert (connection.host, connection.port) == ("mail.example.org", 0)


@pytest.mark.parametrize("smtp_ssl", [False, True])
def test_certificate_verification_can_be_disabled(connections, smtp_ssl):
    connection = _send(connections, smtp_ssl=smtp_ssl, smtp_verify_certificate=False, **CREDENTIALS)
    _assert_does_not_verify_certificate(connection.context)
    assert len(connection.messages) == 1


@pytest.mark.parametrize("smtp_ssl", [False, True])
@pytest.mark.parametrize("smtp_server", ["localhost", "localhost:25", "127.0.0.1:587", "LOCALHOST", "::1"])
def test_certificate_of_server_on_this_machine_not_verified(connections, smtp_server, smtp_ssl):
    connection = _send(connections, smtp_server=smtp_server, smtp_ssl=smtp_ssl, **CREDENTIALS)
    _assert_does_not_verify_certificate(connection.context)
    assert len(connection.messages) == 1


@pytest.mark.parametrize("smtp_ssl", [False, True])
def test_credentials_sent_over_encrypted_connection(connections, smtp_ssl):
    connection = _send(connections, smtp_ssl=smtp_ssl, **CREDENTIALS)
    _assert_verifies_certificate(connection.context)
    assert connection.credentials == ("galaxy", "secret")
    assert len(connection.messages) == 1


def test_credentials_not_sent_without_starttls(connections):
    connections.use(FakeSMTPWithoutStartTLS)
    with pytest.raises(smtplib.SMTPException, match="unencrypted") as exc_info:
        _send(connections, **CREDENTIALS)
    # Password reset shows this message to anonymous users.
    assert "mail.example.org" not in str(exc_info.value)
    _, connection = connections.opened[0]
    assert connection.credentials is None
    assert connection.messages == []
    assert connection.closed


def test_credentials_sent_to_server_on_this_machine_without_starttls(connections):
    connections.use(FakeSMTPWithoutStartTLS)
    connection = _send(connections, smtp_server="localhost:2525", **CREDENTIALS)
    assert connection.credentials == ("galaxy", "secret")
    assert len(connection.messages) == 1


def test_mail_without_credentials_sent_without_starttls(connections):
    connections.use(FakeSMTPWithoutStartTLS)
    connection = _send(connections)
    assert connection.credentials is None
    assert len(connection.messages) == 1


def test_failed_certificate_verification_reported(connections):
    connections.use(FakeSMTPWithUntrustedCertificate)
    with pytest.raises(ssl.SSLCertVerificationError):
        _send(connections, **CREDENTIALS)
    _, connection = connections.opened[0]
    assert connection.credentials is None
    assert connection.messages == []
