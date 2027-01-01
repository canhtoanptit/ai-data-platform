"""The local signing key of the transaction-token service.

`make aep-up` mounts the key into `aep-api` before that service exists (WP-5.4), so it is generated here,
once: Docker would create a *directory* at a bind-mounted path that is missing. WP-5.4's `aep dev keys`
calls the same function. A development key only — elsewhere the key comes from the secret store (02 §19).

    python -m aep.devtools.dev_keys
"""

import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from aep.common.settings import SettingsError, load_settings

_KEY_BITS = 2048


def generate_dev_keys(path: Path | None = None) -> bool:
    """Write an RSA-2048 private key (PKCS#8 PEM, mode 0600) to `path` if nothing is there yet.

    `path` defaults to `AEP_TXN_SIGNING_KEY_FILE`. Returns True when a key was written, False when one was
    already present — an existing key is never replaced, because tokens signed with it may still be in use.
    """
    target = path if path is not None else Path(load_settings().txn_signing_key_file)
    if target.is_dir():
        raise IsADirectoryError(
            f"{target} is a directory — Docker creates one when the file is missing at `compose up`. "
            "Remove it and generate the key again."
        )
    if target.exists():
        return False
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=_KEY_BITS)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    # O_EXCL: if two runs race, the second fails instead of overwriting; 0600 is applied at creation, so the
    # key is never readable by others even for an instant.
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(pem)
    return True


def main() -> None:
    try:
        target = Path(load_settings().txn_signing_key_file)
    except SettingsError as exc:
        raise SystemExit(f"aep: {exc}") from None
    written = generate_dev_keys(target)
    print(f"{'wrote' if written else 'kept existing'} {target}")


if __name__ == "__main__":
    main()
