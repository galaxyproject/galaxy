from dataclasses import (
    dataclass,
    replace,
)

import pytest

from galaxy.security.staging_signer import StagingUrlSigner

SECRET = "0123456789abcdef"


@dataclass(frozen=True)
class Transfer:
    job_id: int = 7
    kind: str = "dataset"
    object_id: int = 42
    path: str = ""
    expires: int = 2_000_000_000

    def sign(self, signer: StagingUrlSigner) -> str:
        return signer.sign(self.job_id, self.kind, self.object_id, self.path, self.expires)

    def refusal(self, signer: StagingUrlSigner, signature: str, now: float):
        return signer.refusal(self.job_id, self.kind, self.object_id, self.path, self.expires, signature, now=now)


SIGNED = Transfer()
BEFORE_EXPIRY = SIGNED.expires - 1


def test_signed_transfer_is_not_refused():
    signer = StagingUrlSigner(SECRET)
    assert SIGNED.refusal(signer, SIGNED.sign(signer), now=BEFORE_EXPIRY) is None


@pytest.mark.parametrize(
    "altered",
    [
        replace(SIGNED, job_id=8),
        replace(SIGNED, kind="metadata_file"),
        replace(SIGNED, object_id=43),
        replace(SIGNED, path="../dataset_43.dat"),
        replace(SIGNED, expires=SIGNED.expires + 3600),
    ],
)
def test_url_altered_in_any_part_is_refused_as_a_bad_signature(altered):
    signer = StagingUrlSigner(SECRET)
    assert altered.refusal(signer, SIGNED.sign(signer), now=BEFORE_EXPIRY) == "bad signature"


def test_expired_url_is_refused_as_expired():
    signer = StagingUrlSigner(SECRET)
    assert SIGNED.refusal(signer, SIGNED.sign(signer), now=SIGNED.expires) == "expired"


def test_url_signed_with_another_secret_is_refused_as_a_bad_signature():
    signature = SIGNED.sign(StagingUrlSigner("another secret"))
    assert SIGNED.refusal(StagingUrlSigner(SECRET), signature, now=BEFORE_EXPIRY) == "bad signature"


def test_url_signed_with_another_secret_is_refused_as_a_bad_signature_even_once_expired():
    # An id_secret that differs between the Galaxy processes issuing and answering URLs shows as a bad signature.
    signature = SIGNED.sign(StagingUrlSigner("another secret"))
    assert SIGNED.refusal(StagingUrlSigner(SECRET), signature, now=SIGNED.expires) == "bad signature"


@pytest.mark.parametrize("signature", ["", "not-hex", "é" * 64])
def test_malformed_signature_is_refused_as_a_bad_signature(signature):
    assert SIGNED.refusal(StagingUrlSigner(SECRET), signature, now=BEFORE_EXPIRY) == "bad signature"
