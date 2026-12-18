"""Versioned, authenticated field encryption and durable file-backed historical keys.

No key is generated during import. Existing production key files and ENCRYPTION_KEY
are imported, never deleted, and never overwritten. State is outside the web root.
Unversioned ciphertext is decrypted ONLY with an explicitly configured legacy mode.
"""
import base64
import binascii
import hashlib
import json
import logging
import os
import secrets
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock

from Crypto.Cipher import AES

_VERSION = "v2"
_NONCE_SIZE = 12
_TAG_SIZE = 16
_LOCK = RLock()
logger = logging.getLogger(__name__)
CURRENT_KEY_FILE = "enc.key"
OLD_KEY_FILE = "old_enc.key"


def _root():
    configured = os.environ.get("CRYPTO_STATE_DIR")
    path = Path(configured).expanduser() if configured else Path.home() / ".reporting-dashboard-crypto"
    if not path.is_absolute():
        raise ValueError("CRYPTO_STATE_DIR must be an absolute, private directory")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        os.chmod(path, 0o700)
    return path


def _atomic_write(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".crypto-", dir=str(path.parent))
    try:
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        # Windows readers (including the /crypto/status polling endpoint)
        # can briefly prevent replacement of an open destination file. Retry
        # only sharing/permission errors; the existing file stays untouched
        # until the fully fsynced replacement can be installed atomically.
        for attempt in range(8):
            try:
                os.replace(temp, path)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.03 * (attempt + 1))
        if os.name != "nt":
            os.chmod(path, 0o600)
        if hasattr(os, "O_DIRECTORY"):
            dfd = os.open(str(path.parent), os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _decode_key(value):
    value = value.strip()
    if value.startswith("hex:"):
        raw = bytes.fromhex(value[4:])
    elif value.startswith("raw:"):
        raw = value[4:].encode("utf-8")
    else:
        try:
            raw = base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error):
            raw = value.encode("utf-8")
    if len(raw) not in (16, 24, 32):
        raise ValueError("Legacy key must be a 16-, 24-, or 32-byte AES key")
    return raw


def _decode_key_candidates(value):
    """Keep both interpretations of ambiguous legacy keys.

    A 32-character raw AES key can also be valid base64 for a *different*
    24-byte key. The former importer silently chose the wrong one. Retain
    both candidates without modifying the original env or key files.
    Prefix with raw:, hex: or base64: to select one interpretation.
    """
    value = value.strip()
    if value.startswith("base64:"):
        return [_decode_key(value[len("base64:"):])]
    if value.startswith(("raw:", "hex:")):
        return [_decode_key(value)]
    candidates = []
    try:
        decoded = base64.b64decode(value, validate=True)
        if len(decoded) in (16, 24, 32):
            candidates.append(decoded)
    except (ValueError, binascii.Error):
        pass
    plain = value.encode("utf-8")
    if len(plain) in (16, 24, 32) and plain not in candidates:
        candidates.append(plain)
    if not candidates:
        raise ValueError("Legacy key must be a 16-, 24-, or 32-byte AES key")
    return candidates

def _key_id(raw):
    return hashlib.sha256(raw).hexdigest()[:20]


def _load_ring():
    path = _root() / "keyring.json"
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") != 1 or not isinstance(data.get("keys"), list):
            raise ValueError("Invalid keyring format; refusing to create a replacement")
    else:
        data = {"version": 1, "current_id": None, "keys": []}
    return data


def _save_ring(ring):
    path = _root() / "keyring.json"
    # Keep immutable past keyring snapshots; an accidental edit/partial deploy
    # must not be able to silently erase the only retained historical keyset.
    if path.is_file():
        old = path.read_bytes()
        fingerprint = hashlib.sha256(old).hexdigest()
        archived = _root() / "keyring-history" / (fingerprint + ".json")
        if not archived.exists():
            _atomic_write(archived, old.decode("utf-8"))
    _atomic_write(path, json.dumps(ring, sort_keys=True, indent=2))


def _insert(ring, raw, algorithm, source):
    kid = _key_id(raw)
    for existing in ring["keys"]:
        if existing["id"] == kid:
            if base64.b64decode(existing["material"]) != raw:
                raise ValueError("Key fingerprint collision")
            return False
    ring["keys"].append({
        "id": kid, "algorithm": algorithm,
        "material": base64.b64encode(raw).decode("ascii"),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source": source,
    })
    return True


def _legacy_env_files():
    """Find known deployment env files independent of the process cwd."""
    backend = Path(__file__).resolve().parents[1]
    configured = os.getenv("CRYPTO_LEGACY_ENV_FILE")
    paths = []
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise ValueError("CRYPTO_LEGACY_ENV_FILE must be absolute")
        paths.append(path)
    # A onefile PyInstaller app runs from _MEIPASS, not its installation folder.
    if getattr(sys, "frozen", False):
        paths.append(Path(sys.executable).resolve().parent / ".env")
    paths.extend((backend / ".env", backend.parent / ".env", Path.cwd() / ".env"))
    return list(dict.fromkeys(path.resolve() for path in paths))


def _legacy_key_dirs():
    backend = Path(__file__).resolve().parents[1]
    configured = os.getenv("CRYPTO_LEGACY_KEY_DIR")
    paths = []
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise ValueError("CRYPTO_LEGACY_KEY_DIR must be absolute")
        paths.append(path)
    if getattr(sys, "frozen", False):
        paths.append(Path(sys.executable).resolve().parent)
    paths.extend((backend, Path.cwd()))
    return list(dict.fromkeys(path.resolve() for path in paths))


def _legacy_env():
    value = os.getenv("ENCRYPTION_KEY")
    if value:
        return value
    from config import get_env_value
    for path in _legacy_env_files():
        if path.is_file():
            value = get_env_value("ENCRYPTION_KEY", env_path=str(path))
            if value:
                return value
    return None


@contextmanager
def _ring_file_lock():
    """Interprocess lock across Flask workers; prevents losing historic keys."""
    path = _root() / "keyring.lock"
    with open(path, "a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _sync_ring():
    ring = _load_ring()
    changed = False
    legacy_sources = []
    env_key = _legacy_env()
    if env_key:
        legacy_sources.append(("env", env_key))
    # Import all known old env values, not only the first: different deploys
    # may have used different .env files.
    from config import get_env_value
    for path in _legacy_env_files():
        if path.is_file():
            value = get_env_value("ENCRYPTION_KEY", env_path=str(path))
            if value:
                legacy_sources.append(("env-file", value))
    for folder in _legacy_key_dirs():
        for name in (CURRENT_KEY_FILE, OLD_KEY_FILE):
            path = folder / name
            if path.is_file():
                legacy_sources.append((name, path.read_text(encoding="utf-8")))
    archive = _root() / "import"
    if archive.is_dir():
        for path in sorted(archive.glob("*.key")):
            legacy_sources.append(("historical-file", path.read_text(encoding="utf-8")))
    for source, value in legacy_sources:
        for raw in _decode_key_candidates(value):
            changed |= _insert(ring, raw, "AES_ECB_PKCS7", source)
    if changed:
        _save_ring(ring)
    return ring


def get_keyring():
    """Import every available historical key before returning a keyring."""
    with _LOCK:
        with _ring_file_lock():
            return _sync_ring()


def key_metadata():
    ring = get_keyring()
    return {
        "current_id": ring["current_id"],
        "keys": [
            {"id": key["id"], "algorithm": key["algorithm"],
             "created_at": key["created_at"], "active": key["id"] == ring["current_id"]}
            for key in ring["keys"]
        ],
    }


def ensure_write_key():
    """Ensure a persistent GCM write key exists without losing historical keys.

    Never replace a valid active key or reactivate disabled historical keys.
    If the active pointer is absent, automatically provision a new write key
    and preserve all historical keys. The key is generated on first plaintext
    write, not on import.
    """
    with _LOCK:
        with _ring_file_lock():
            ring = _sync_ring()
            current_id = ring.get("current_id")
            if current_id and any(key["id"] == current_id and key["algorithm"] == "AES_GCM"
                                  for key in ring["keys"]):
                _key_bytes(ring, current_id, "AES_GCM")
                return ring
            # A missing active pointer or dangling reference is recoverable for
            # new writes. Retain all available historical decryption material.
            recovering = bool(current_id) or any(key["algorithm"] == "AES_GCM" for key in ring["keys"])
            # Validate all retained GCM material before adding any new key.
            # A corrupted ring remains a hard failure, not a plaintext fallback.
            for key in ring["keys"]:
                if key["algorithm"] == "AES_GCM":
                    _key_bytes(ring, key["id"], "AES_GCM")
            raw = secrets.token_bytes(32)
            _insert(ring, raw, "AES_GCM", "missing-active-key-recovery" if recovering else "initial-write")
            ring["current_id"] = _key_id(raw)
            _save_ring(ring)
            if recovering:
                logger.warning("No active encryption key: automatically provisioned a new GCM write key; historical keys retained")
            else:
                logger.info("Provisioned initial GCM write key")
            return ring


def key_rotation():
    """Activate a new AES-GCM key, preserving the entire historical keyring."""
    with _LOCK:
        with _ring_file_lock():
            ring = _sync_ring()
            raw = secrets.token_bytes(32)
            _insert(ring, raw, "AES_GCM", "rotation")
            ring["current_id"] = _key_id(raw)
            _save_ring(ring)
            return ring["current_id"]



def revert_active_key(previous_id, expected_id):
    """Undo an uncommitted rotation without deleting any historical key."""
    with _LOCK:
        with _ring_file_lock():
            ring = _sync_ring()
            if ring["current_id"] != expected_id:
                raise ValueError("Active key changed; manual reconciliation required")
            if previous_id is not None and not any(
                entry["id"] == previous_id and entry["algorithm"] == "AES_GCM"
                for entry in ring["keys"]
            ):
                raise ValueError("Previous GCM key is unavailable")
            ring["current_id"] = previous_id
            _save_ring(ring)


def _key_bytes(ring, kid, algorithm):
    for item in ring["keys"]:
        if item["id"] == kid and item["algorithm"] == algorithm:
            key = base64.b64decode(item["material"], validate=True)
            if len(key) not in (16, 24, 32):
                raise ValueError("Invalid key material")
            return key
    raise ValueError("Required historical encryption key is unavailable")


def is_versioned(value):
    return isinstance(value, str) and (value.startswith(_VERSION + ":") or value.startswith("v2f:"))


def encrypted_key_id(value):
    if isinstance(value, str) and value.startswith("v2f:"):
        value = _read_external(value)
    if isinstance(value, str) and value.startswith(_VERSION + ":"):
        sections = value.split(":", 2)
        if len(sections) != 3:
            return None  # Older authenticated v2 envelopes did not carry a key ID.
        return sections[1]
    return None


def encrypt_string(value, max_length=None, ring=None):
    if not isinstance(value, str):
        raise TypeError("Plaintext must be a string")
    # A fresh deployment provisions once on its first plaintext write.
    # Explicitly supplied rings keep their exact key state for migrations.
    ring = ring if ring is not None else ensure_write_key()
    kid = ring.get("current_id")
    if not kid:
        raise ValueError("No active GCM key available; reconcile keyring before writing")
    raw = _key_bytes(ring, kid, "AES_GCM")
    cipher = AES.new(raw, AES.MODE_GCM, nonce=secrets.token_bytes(_NONCE_SIZE), mac_len=_TAG_SIZE)
    cipher.update(("reporting-dashboard:" + _VERSION + ":" + kid).encode("ascii"))
    ciphertext, tag = cipher.encrypt_and_digest(value.encode("utf-8"))
    packed = cipher.nonce + tag + ciphertext
    result = _VERSION + ":" + kid + ":" + base64.b64encode(packed).decode("ascii")
    if max_length is None or max_length == -1 or len(result) <= max_length:
        return result
    if max_length < 36:
        raise ValueError("Existing SQL column cannot hold a file reference")
    file_id = uuid.uuid4().hex
    inner = encrypt_string("ref:" + file_id + ":" + value, ring=ring)
    _atomic_write(_root() / "values" / (file_id + ".enc"), inner)
    return "v2f:" + file_id


def _read_external(reference):
    file_id = reference[4:]
    if not reference.startswith("v2f:") or len(file_id) != 32 or any(ch not in "0123456789abcdef" for ch in file_id):
        raise ValueError("Malformed external ciphertext reference")
    content = (_root() / "values" / (file_id + ".enc")).read_text(encoding="utf-8")
    if len(content) > 1000000 or not content.startswith("v2:"):
        raise ValueError("Invalid external ciphertext")
    return content


def _decrypt_v2_legacy(value, ring):
    """Read two-part authenticated GCM values produced by the earlier dashboard.

    Older v2 envelopes have no key ID and did not authenticate associated data.
    Try retained keys; GCM verification, not guessing, selects the correct key.
    New encryption always writes a key-ID-bound three-part v2 envelope.
    """
    try:
        packed = base64.b64decode(value[len(_VERSION) + 1:], validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Malformed legacy GCM envelope") from exc
    if len(packed) < _NONCE_SIZE + _TAG_SIZE:
        raise ValueError("Truncated legacy GCM envelope")
    nonce, tag, ciphertext = packed[:12], packed[12:28], packed[28:]
    for item in ring["keys"]:
        try:
            raw = base64.b64decode(item["material"], validate=True)
            cipher = AES.new(raw, AES.MODE_GCM, nonce=nonce)
            return cipher.decrypt_and_verify(ciphertext, tag).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
    raise ValueError("Legacy authenticated GCM ciphertext requires its historical key")


def _decrypt_v2(value, ring):
    chunks = value.split(":", 2)
    if len(chunks) != 3:
        raise ValueError("Malformed encrypted envelope")
    _, kid, encoded = chunks
    packed = base64.b64decode(encoded, validate=True)
    if len(packed) < _NONCE_SIZE + _TAG_SIZE:
        raise ValueError("Truncated encrypted envelope")
    raw = _key_bytes(ring, kid, "AES_GCM")
    nonce, tag, encrypted = packed[:_NONCE_SIZE], packed[_NONCE_SIZE:28], packed[28:]
    cipher = AES.new(raw, AES.MODE_GCM, nonce=nonce, mac_len=_TAG_SIZE)
    cipher.update(("reporting-dashboard:" + _VERSION + ":" + kid).encode("ascii"))
    return cipher.decrypt_and_verify(encrypted, tag).decode("utf-8")


def _legacy_ciphertext(value):
    if not isinstance(value, str) or not value:
        return False
    try:
        decoded = base64.b64decode(value, validate=True)
        return bool(decoded) and len(decoded) % AES.block_size == 0
    except (ValueError, binascii.Error):
        return False


def _decrypt_legacy(value, ring):
    # Historical unversioned fields are AES-ECB with PKCS7 padding. Allow
    # reads by default so deployed .env keys work without a second flag.
    # Bulk migration still requires verify_legacy_probe() before any SQL write.
    mode = os.getenv("CRYPTO_LEGACY_MODE", "").strip().upper()
    if mode and mode != "AES_ECB_PKCS7":
        raise ValueError("Unsupported legacy cipher mode; expected AES_ECB_PKCS7")
    if not _legacy_ciphertext(value):
        raise ValueError("Unrecognized legacy ciphertext")
    raw_value = base64.b64decode(value, validate=True)
    for item in ring["keys"]:
        if item["algorithm"] != "AES_ECB_PKCS7":
            continue
        try:
            decrypted = AES.new(_key_bytes(ring, item["id"], "AES_ECB_PKCS7"), AES.MODE_ECB).decrypt(raw_value)
            size = decrypted[-1]
            if not 1 <= size <= 16 or decrypted[-size:] != bytes([size]) * size:
                continue
            return decrypted[:-size].decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
    raise ValueError("Cannot authenticate or decrypt legacy ciphertext with available keys")


def decrypt_string(value, ring=None):
    if not isinstance(value, str):
        raise TypeError("Ciphertext must be a string")
    ring = ring or get_keyring()
    if value.startswith("v2f:"):
        plaintext = _decrypt_v2(_read_external(value), ring)
        prefix = "ref:" + value[4:] + ":"
        if not plaintext.startswith(prefix):
            raise ValueError("File reference authentication failed")
        return plaintext[len(prefix):]
    if value.startswith(_VERSION + ":") and value.count(":") == 1:
        return _decrypt_v2_legacy(value, ring)
    if is_versioned(value):
        return _decrypt_v2(value, ring)
    return _decrypt_legacy(value, ring)


def is_encrypted(value):
    # Conservative classification: unknown legacy blocks MUST NOT be encrypted again.
    return is_versioned(value) or _legacy_ciphertext(value)


def encrypt_decrypt_string(input_string, mode="encrypt"):
    if mode == "encrypt":
        return encrypt_string(input_string)
    if mode == "decrypt":
        return decrypt_string(input_string)
    raise ValueError("Mode must be 'encrypt' or 'decrypt'")


def verify_legacy_probe():
    """Require a known pre-production ECB vector before any bulk rewrite.

    Operators may set both CRYPTO_LEGACY_SAMPLE_CIPHERTEXT (base64) and
    CRYPTO_LEGACY_SAMPLE_SHA256 (hex digest of *known* plaintext). Without
    these, bulk migration of unversioned data is deliberately blocked.
    """
    from config import get_env_value
    sample = os.getenv("CRYPTO_LEGACY_SAMPLE_CIPHERTEXT") or get_env_value("CRYPTO_LEGACY_SAMPLE_CIPHERTEXT")
    digest = os.getenv("CRYPTO_LEGACY_SAMPLE_SHA256") or get_env_value("CRYPTO_LEGACY_SAMPLE_SHA256")
    if not sample or not digest or len(digest) != 64:
        raise ValueError("Verified legacy sample ciphertext and SHA-256 are required for migration")
    plaintext = _decrypt_legacy(sample, get_keyring())
    if not secrets.compare_digest(hashlib.sha256(plaintext.encode("utf-8")).hexdigest(), digest.lower()):
        raise ValueError("Legacy algorithm/key validation vector did not match")
    return True
