"""Private keys on disk, encrypted with a passphrase.

A sealed key file is one line of JSON: a random salt, a random nonce and the
key under AES-256-GCM. The encryption key comes from the passphrase through
scrypt. The file's purpose ("lineage", "memory", "ring" or "agent") is
authenticated too, so one kind of key file cannot stand in for another.

Limits: a sealed key is only as strong as its passphrase, and a lost passphrase
cannot be recovered. While the runtime is open it holds its keys in memory.
Sealing an existing plain file does not wipe old copies from backups or disk.
"""

from __future__ import annotations

import base64
import getpass
import json
import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Callable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .errors import LoomVerathError

FORMAT = "loom-sealed-key/1"  # fixes the cost below, so a file cannot ask for a weaker one
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**16, 8, 2
MIN_PASSPHRASE = 12
MAX_KEY_FILE = 100_000
KEYS_ENV = "LOOM_VERATH_PASSPHRASE"
RING_ENV = "LOOM_VERATH_RING_PASSPHRASE"

Passphrase = str | Callable[[], str] | None


class KeyLocked(LoomVerathError):
    """A key file is sealed and the right passphrase was not given."""


def check_passphrase(passphrase: str) -> str:
    if len(passphrase) < MIN_PASSPHRASE:
        raise ValueError(f"A key passphrase needs at least {MIN_PASSPHRASE} characters.")
    return passphrase


@lru_cache(maxsize=8)
def _derive(passphrase: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P).derive(passphrase.encode("utf-8"))


@lru_cache(maxsize=4)
def _salt(passphrase: str) -> bytes:
    """One salt per passphrase and run, so approving many agents derives once. Nonces are never reused."""
    return os.urandom(16)


def _bound(purpose: str) -> bytes:
    return json.dumps([FORMAT, purpose]).encode("ascii")


def is_sealed(data: bytes) -> bool:
    return data.lstrip().startswith(b"{")


def seal(data: bytes, purpose: str, passphrase: str) -> bytes:
    salt, nonce = _salt(check_passphrase(passphrase)), os.urandom(12)
    box = AESGCM(_derive(passphrase, salt)).encrypt(nonce, data, _bound(purpose))
    parts = {"salt": salt, "nonce": nonce, "box": box}
    return json.dumps({"format": FORMAT, **{name: base64.b64encode(part).decode("ascii") for name, part in parts.items()}}).encode("ascii") + b"\n"


def unseal(data: bytes, purpose: str, passphrase: Passphrase) -> bytes:
    """The plain key. A file that was never sealed is returned as it is."""
    if not is_sealed(data):
        return data
    try:
        document = json.loads(data)
        if document["format"] != FORMAT:
            raise ValueError
        salt, nonce, box = (base64.b64decode(document[name], validate=True) for name in ("salt", "nonce", "box"))
        if len(salt) != 16 or len(nonce) != 12:
            raise ValueError
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError("This is not a sealed key file this version can read.") from exc
    secret = passphrase() if callable(passphrase) else passphrase
    if not secret:
        raise KeyLocked(f"The {purpose} key is sealed. Give its passphrase.")
    try:
        return AESGCM(_derive(secret, salt)).decrypt(nonce, box, _bound(purpose))
    except InvalidTag as exc:
        raise KeyLocked(f"Wrong passphrase for the {purpose} key, or the file was changed.") from exc


def read_key(path: Path, purpose: str, passphrase: Passphrase = None) -> bytes:
    with Path(path).open("rb") as handle:
        data = handle.read(MAX_KEY_FILE + 1)
    if len(data) > MAX_KEY_FILE:
        raise ValueError(f"{path} is too large to be a key file.")
    return unseal(data, purpose, passphrase)


def load_or_create(path: Path, purpose: str, make: Callable[[], bytes], passphrase: Passphrase = None) -> bytes:
    """Read a runtime key, or make it on first use.

    A new key is sealed if the passphrase is given as text, or if another key
    beside it is sealed. A callable alone is only asked to open sealed files.
    """
    path = Path(path)
    if path.exists():
        return read_key(path, purpose, passphrase)
    data = make()
    beside = any(is_sealed(item.read_bytes()) for item in path.parent.iterdir() if item.is_file())
    write_key(path, data, purpose, passphrase if beside or isinstance(passphrase, str) else None)
    return data


def _write_new(path: Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def write_key(path: Path, data: bytes, purpose: str, passphrase: Passphrase = None) -> None:
    """Write a new key file for its owner only. Never overwrites. Sealed if a passphrase is given."""
    secret = passphrase() if callable(passphrase) else passphrase
    _write_new(Path(path), seal(data, purpose, secret) if secret else data)


def reseal(targets: list[tuple[Path, str]], old: Passphrase, new: str) -> list[str]:
    """Seal key files under ``new``, whatever they are under now. Returns the purposes changed.

    Every new file is written and read back before the first old one is replaced.
    If it is interrupted halfway, run it again: files already done are recognised.
    """
    check_passphrase(new)
    staged: list[tuple[Path, Path, str]] = []
    try:
        for path, purpose in targets:
            current = path.read_bytes()
            if is_sealed(current):
                try:
                    unseal(current, purpose, new)
                    continue
                except KeyLocked:
                    pass
            plain = unseal(current, purpose, old)
            temporary = path.with_name(f".{path.name}.new")
            temporary.unlink(missing_ok=True)
            _write_new(temporary, seal(plain, purpose, new))
            staged.append((temporary, path, purpose))
            if read_key(temporary, purpose, new) != plain:
                raise OSError(f"{path} could not be written safely; nothing was changed.")
        for temporary, path, _ in staged:
            os.replace(temporary, path)
    finally:
        for temporary, _, _ in staged:
            temporary.unlink(missing_ok=True)
    return [purpose for _, _, purpose in staged]


def key_files(data_dir: Path, key_dir: Path | None = None) -> list[tuple[Path, str]]:
    """The runtime's own key files, and the agent key files in ``key_dir``."""
    own = Path(data_dir) / "keys"
    found = [(own / "lineage_ed25519.pem", "lineage"), (own / "memory.fernet", "memory")]
    found = [(path, purpose) for path, purpose in found if path.exists()]
    if key_dir is not None:
        found += [(path, "agent") for path in sorted(Path(key_dir).glob("*.pem")) if not path.name.startswith(".")]
    return found


class Asker:
    """Gets a passphrase once: from the environment, or by asking at the keyboard."""

    def __init__(self, variable: str, what: str):
        self.variable, self.what = variable, what
        self.known: str | None = os.environ.pop(variable, None)  # not passed on to other programs

    def _ask(self, prompt: str) -> str:
        if not sys.stdin.isatty():
            raise KeyLocked(f"A passphrase is needed for {self.what}. Set {self.variable}, or run this at a keyboard.")
        return getpass.getpass(prompt)

    def current(self) -> str:
        if self.known is None:
            self.known = self._ask(f"Passphrase for {self.what}: ")
        return self.known

    def new(self) -> str:
        """The passphrase to seal a new file with. Typed twice, because a typo cannot be undone."""
        if self.known is None:
            first = check_passphrase(self._ask(f"New passphrase for {self.what} (it cannot be recovered): "))
            if self._ask("Type it again: ") != first:
                raise ValueError("The two passphrases differ. Nothing was written.")
            self.known = first
        return check_passphrase(self.known)
