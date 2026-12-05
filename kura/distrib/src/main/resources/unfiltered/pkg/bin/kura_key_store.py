#!/usr/bin/env python3
# SPDX-License-Identifier: EPL-2.0
"""Private Core encryption-key provisioning; never rotate existing encrypted data."""
import array
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shlex
import socket
import stat
import struct
import subprocess
import sys
import types

CREDENTIAL = "kura_encryption_key"
LOADED_CREDENTIAL_PROOF_PROTOCOL = 1
PROPERTY = "org.eclipse.kura.core.crypto.secretKey"
CORE_DEFAULT = b"rv;ipse329183!@#"
OLD_DEVELOPMENT = b"kura-dev-key-005"
KEY_PATH = "/etc/kura/credentials/" + CREDENTIAL
RECEIPT_PATH = "/etc/kura/credentials/provisioned.json"
RING_CREDENTIAL = "kura_encryption_keyring"
RING_PATH = "/etc/kura/credentials/" + RING_CREDENTIAL
GENERATION_RECEIPT_PATH = "/etc/kura/credentials/key-generations.json"
GENERATION_FORMAT = "yofc-kura-gateway-key-generations-v1"
GENERATION_DROPIN = "/etc/systemd/system/kura.service.d/40-kura-key-generations.conf"
GENERATION_TEMPLATE = "share/key-management/key-generations.conf"
NETWORKING_DROPIN = "/usr/lib/systemd/system/kura.service.d/kura-networking.conf"
# Reviewed vendor copies of the Networking dependency drop-in: the original declaration and
# the R275 successor that also orders the legacy firewall launcher before every Kura start.
NETWORKING_DEPENDENCIES_SHAS = frozenset((
    "06589b8dede5926f63d760ec0a94a51aa6ef6ce6ddffee1c78dfcf978ec30473",
    "dd9d53c293cc833747dd454188c47e9b0f10a4eca0eb8ebc23c0025a6532a2bf",
))
RING_MAGIC = b"YOFC-KURA-KEYRING-v1\n"
LIFECYCLE_SOURCE_LIMIT = 160 * 1024
JOURNAL_SOURCE_LIMIT = 128 * 1024
FALLBACK_USER = "kurad"
FALLBACK_CREDENTIALS_DIRECTORY = "/var/lib/kura-credentials"
GENERATION_CREDENTIALS_DIRECTORY = "/var/lib/kura-generation-credentials"
CANONICAL_CREDENTIALS_DIRECTORY = "/etc/kura/credentials"
PR_SET_NO_NEW_PRIVS = 38


def fallback_runtime_identity():
    """Numeric identity of the direct-read runtime account, when installed."""
    try:
        entry = pwd.getpwnam(FALLBACK_USER)
    except KeyError:
        return None
    return entry.pw_uid, entry.pw_gid


def fallback_active():
    """True when a runtime-readable copy of the provisioned key exists because
    PID 1 on this host cannot inject systemd credentials. The canonical root
    0400 credential in /etc/kura/credentials stays untouched; the fallback
    directory holds a direct-read copy outside every Main access filter."""
    identity = fallback_runtime_identity()
    if identity is None:
        return False
    try:
        return os.stat(FALLBACK_CREDENTIALS_DIRECTORY + "/" + CREDENTIAL).st_uid == identity[0]
    except OSError:
        return False


def publish_fallback_copy():
    """Root reads the canonical 0400 credentials and materializes the
    runtime copy: the active key plus the generation ring when published."""
    identity = fallback_runtime_identity()
    require(identity is not None, "Credential fallback requires the runtime account")
    uid, gid = identity
    directory = Path(FALLBACK_CREDENTIALS_DIRECTORY)
    if not directory.exists():
        directory.mkdir(mode=0o700)
    os.chown(directory, uid, gid)
    os.chmod(directory, 0o700)
    names = [CREDENTIAL] + [name for name in (RING_CREDENTIAL, "key-generations.json")
                            if (Path(CANONICAL_CREDENTIALS_DIRECTORY) / name).exists()]
    for name in names:
        source = Path(CANONICAL_CREDENTIALS_DIRECTORY) / name
        if not source.exists():
            require(name == CREDENTIAL, "Fallback requires the provisioned key")
            continue
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            value = os.read(fd, 1024 * 64)
        finally:
            os.close(fd)
        require(len(value) > 0 and len(value) <= 64 * 1024, "Invalid provisioned credential length")
        temporary = directory / (name + ".fallback-new")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o400)
        try:
            os.write(fd, value)
            os.fchmod(fd, 0o400)
            os.fchown(fd, uid, gid)
            os.fsync(fd)
        finally:
            os.close(fd)
        target = directory / name
        if os.path.lexists(target):
            os.unlink(target)
        os.link(temporary, target, follow_symlinks=False)
        os.unlink(temporary)
    handle = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)
    fd = os.open(directory / CREDENTIAL, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        active = os.read(fd, 64)
    finally:
        os.close(fd)
    require(len(active) in (16, 24, 32), "Invalid fallback encryption-key length")


def credential_probe():
    """Decide whether the installed Main unit will actually receive its
    LoadCredential. Container runtime adapters (LXC/OrbStack) drop a global
    ``service.d`` drop-in holding an empty ``LoadCredential=`` that clears
    credential loading for every system service, even though the kernel and
    PID 1 are fully capable of injecting credentials. Transient probe units
    do not read that directory, and ``systemctl show`` renders the property
    as ``[unprintable]`` on both kinds of host, so neither can tell the two
    apart. The authoritative signal is the effective unit text: the last
    ``LoadCredential=`` assignment across the vendor unit and its drop-ins.
    "absent" selects the direct-read variant; any uncertainty keeps the
    canonical injection contract."""
    if sys.platform != "linux" or not os.path.isdir("/run/systemd/system"):
        return "present"
    try:
        shown = subprocess.run(["/bin/systemctl", "cat", "kura.service"],
                               capture_output=True, text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return "present"
    last = None
    for line in shown.stdout.splitlines():
        # Drop-in separators are comments; only real assignments count.
        if line.startswith("#") or line.startswith("["):
            continue
        if line.startswith("LoadCredential="):
            last = line
    if last is None:
        # The unit carries no credential at all (unexpected); leave the
        # canonical contract so the normal startup check reports it.
        return "present"
    return "present" if last[len("LoadCredential="):].strip() else "absent"


def generation_projection_published(directory):
    try:
        metadata = directory.lstat()
    except FileNotFoundError:
        return False
    mode = stat.S_IMODE(metadata.st_mode)
    require(stat.S_ISDIR(metadata.st_mode) and metadata.st_uid == metadata.st_gid == 0
            and mode in (0o700, 0o710), "Unsafe generation credential directory")
    # The worker grants managed-account traversal only after publishing the
    # projected set. A private reservation must not shadow the legacy key.
    return mode == 0o710


def credential_fallback_setup():
    """Materialize the direct-read key copy after the runtime account exists
    (fresh installs call this from the installer, post user creation)."""
    require(os.geteuid() == 0, "Credential fallback setup requires the package administrator")
    account = fallback_runtime_identity()
    require(account is not None, "Credential fallback requires the runtime account")
    projection = Path(GENERATION_CREDENTIALS_DIRECTORY)
    store = Store()
    with store.locked():
        if generation_projection_published(projection):
            require(os.getxattr(projection, 'system.posix_acl_access') == credential_reader_acl(account[0], 7, 1),
                    "Unsafe generation credential directory")
            for path in (KEY_PATH, RING_PATH, GENERATION_RECEIPT_PATH):
                target = projection / Path(path).name
                require(stat.S_IMODE(target.lstat().st_mode) == 0o440
                        and store.read(target, private=True, limit=2048, loaded_for_uid=account[0])
                        == store.read(store.path(path), private=True, limit=2048),
                        "Projected generation credentials differ from the original")
            store.stable()
            return dict(fallback=True)
        if projection.exists():
            require(not any(projection.iterdir()) and not any(os.path.lexists(store.path(path))
                        for path in (RING_PATH, GENERATION_RECEIPT_PATH)),
                    "Generation credential projection has not completed")
        canonical = store.path(KEY_PATH)
        require(os.path.lexists(canonical), "Credential fallback requires the provisioned key")
        if credential_probe() == "absent" or fallback_active():
            publish_fallback_copy()
            return dict(fallback=True)
    return dict(fallback=False)

class Refused(RuntimeError):
    pass

def require(ok, message):
    if not ok:
        raise Refused(message + "; existing Kura data and keys must be preserved")

def effective_key(value):
    return value if len(value) in (16, 24, 32) else CORE_DEFAULT

def generation_require(ok):
    require(ok, "Invalid key-generation credential or retained receipt")


def paired_lifecycle():
    """Incoming policy uses incoming bytes; installed policy reads checked source only."""
    embedded=any(name in globals() for name in ('_KURA_EMBEDDED_LIFECYCLE_SOURCE','_KURA_EMBEDDED_JOURNAL_SOURCE'))
    journal=None
    if embedded:
        source=globals().get('_KURA_EMBEDDED_LIFECYCLE_SOURCE');journal=globals().get('_KURA_EMBEDDED_JOURNAL_SOURCE')
        require(isinstance(source, bytes) and 0 < len(source) <= LIFECYCLE_SOURCE_LIMIT
            and isinstance(journal, bytes) and 0 < len(journal) <= JOURNAL_SOURCE_LIMIT,
            'Incoming key policy is not paired with its package readers')
    else:
        filename=globals().get('__file__')
        require(isinstance(filename,str) and Path(filename).is_absolute(),'Key policy has no protected source identity')
        anchor=Path(filename).resolve(strict=True);owner=anchor.lstat().st_uid;path=anchor.with_name('kura_key_service_lifecycle.py')
        for entry,regular in ((anchor.parent,False),(anchor,True),(path,True)):
            m=entry.lstat();require((stat.S_ISREG(m.st_mode) if regular else stat.S_ISDIR(m.st_mode))
                and m.st_uid==owner and not m.st_mode&0o022 and (not regular or m.st_nlink==1),
                'Key policy companion is not protected')
        identity=lambda m:(m.st_dev,m.st_ino,m.st_uid,m.st_gid,m.st_mode,m.st_nlink,m.st_size,m.st_mtime_ns,m.st_ctime_ns)
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
        try:
            before=os.fstat(fd);require(stat.S_ISREG(before.st_mode) and before.st_uid==owner and before.st_nlink==1
                and not before.st_mode&0o022 and 0<before.st_size<=LIFECYCLE_SOURCE_LIMIT,'Unsafe key policy companion source')
            source=os.read(fd,LIFECYCLE_SOURCE_LIMIT + 1)
            require(len(source)==before.st_size and identity(before)==identity(os.fstat(fd))==identity(path.lstat()),
                'Key policy companion source changed')
        finally:os.close(fd)
    module=types.ModuleType('_kura_key_policy_lifecycle');module.__file__='<paired key-policy lifecycle>'
    if embedded:module.__dict__['_KURA_EMBEDDED_JOURNAL_SOURCE']=journal
    exec(compile(source,module.__file__,'exec',dont_inherit=True),module.__dict__)
    require(isinstance(getattr(module,'Lifecycle',None),type) and isinstance(getattr(module,'Refused',None),type)
        and issubclass(module.Refused,RuntimeError) and all(callable(getattr(module.Lifecycle,name,None)) for name in ('check_records','fence')),
        'Unsupported key policy companion interface')
    return module

def key_generation_entries(raw):
    """Strict private codec; never infer a missing generation or try alternate keys."""
    generation_require(isinstance(raw, bytes) and len(RING_MAGIC) + 3 <= len(raw) <= 512)
    generation_require(raw.startswith(RING_MAGIC))
    count, active, legacy = raw[len(RING_MAGIC):len(RING_MAGIC) + 3]
    generation_require(2 <= count <= 8 and active < count and legacy < count and active != legacy)
    offset = len(RING_MAGIC) + 3
    keys, ids = [], []
    for number in range(count):
        generation_require(offset < len(raw))
        size = raw[offset]
        offset += 1
        generation_require(size in (16, 24, 32) and offset + size <= len(raw))
        generation_require(number != active or size == 32)
        key = raw[offset:offset + size]
        offset += size
        identity = hashlib.sha256(key).hexdigest()
        generation_require(identity not in ids)
        keys.append(key)
        ids.append(identity)
    generation_require(offset == len(raw))
    return keys, active, legacy

def encode_key_generations(keys, active, legacy):
    generation_require(isinstance(keys, list) and 2 <= len(keys) <= 8
                       and type(active) is int and type(legacy) is int
                       and 0 <= active < len(keys) and 0 <= legacy < len(keys))
    generation_require(all(isinstance(key, bytes) and len(key) in (16, 24, 32) for key in keys))
    raw = RING_MAGIC + bytes((len(keys), active, legacy)) + b"".join(bytes((len(key),)) + key for key in keys)
    key_generation_entries(raw)
    return raw

def key_generations(raw):
    """The exact Java reader credential, shared by Root backup and startup policy."""
    keys, active, legacy = key_generation_entries(raw)
    ids = [hashlib.sha256(key).hexdigest() for key in keys]
    return keys[active], dict(ringSha256=hashlib.sha256(raw).hexdigest(), activeKeySha256=ids[active],
                             legacyKeySha256=ids[legacy], keySha256s=ids)

def generation_pairs(items):
    value = {}
    for key, item in items:
        generation_require(key not in value)
        value[key] = item
    return value

def generation_receipt(raw):
    generation_require(isinstance(raw, bytes) and 0 < len(raw) <= 2048)
    try:
        proof = json.loads(raw.decode("utf-8"), object_pairs_hook=generation_pairs,
                           parse_constant=lambda _: generation_require(False))
    except (ValueError, UnicodeError, RecursionError):
        raise Refused("Invalid retained generation receipt; preserve keys and data") from None
    generation_require(isinstance(proof, dict) and set(proof) ==
                       {"schema", "purpose", "ringSha256", "activeKeySha256", "legacyKeySha256", "keySha256s"})
    generation_require(type(proof["schema"]) is int and proof["schema"] == 1 and proof["purpose"] == GENERATION_FORMAT)
    def digest(value):
        generation_require(isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value))
    for name in ("ringSha256", "activeKeySha256", "legacyKeySha256"):
        digest(proof[name])
    ids = proof["keySha256s"]
    generation_require(isinstance(ids, list) and 2 <= len(ids) <= 8)
    for identity in ids:
        digest(identity)
    generation_require(len(set(ids)) == len(ids) and proof["activeKeySha256"] in ids
                       and proof["legacyKeySha256"] in ids and proof["activeKeySha256"] != proof["legacyKeySha256"])
    return {k: v for k, v in proof.items() if k not in ("schema", "purpose")}

class Store:
    def __init__(self, root=Path("/"), owner=None):
        self.root = Path(root).absolute()
        self.owner = os.geteuid() if owner is None else owner
        self.observed = {}
        self.main_mask_snapshot = None

    def path(self, absolute):
        p = Path(absolute)
        require(p.is_absolute() and ".." not in p.parts, "Invalid key-policy path")
        return self.root / p.relative_to("/")

    def read(self, path, private=False, limit=65536, owners=None, loaded_for_uid=None):
        path = Path(path)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        try:
            m = os.fstat(fd)
            require(stat.S_ISREG(m.st_mode) and m.st_nlink == 1,
                    "Unsafe key-policy file type or link count")
            private_mode = (loaded_permissions_private(fd,m,loaded_for_uid)
                            if private and loaded_for_uid is not None
                            else not m.st_mode & (0o077 if private else 0o022))
            require(m.st_uid in ({self.owner} if owners is None else owners) and private_mode,
                    "Unsafe key-policy file ownership or mode")
            require(m.st_size <= limit, "Key-policy file exceeds its limit")
            chunks = []
            total = 0
            while total <= limit:
                chunk = os.read(fd,limit+1-total)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            data = b"".join(chunks)
            require(len(data) <= limit and len(data) == m.st_size,
                    "Key-policy read is incomplete or exceeds its limit")
            after = os.fstat(fd)
            current = path.lstat()
            require((m.st_dev,m.st_ino,m.st_size,m.st_mtime_ns,m.st_ctime_ns)
                    == (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns)
                    and (m.st_dev,m.st_ino) == (current.st_dev,current.st_ino),
                    "Key-policy source changed while being read")
            identity = (m.st_dev,m.st_ino,m.st_uid,m.st_gid,stat.S_IMODE(m.st_mode),
                        m.st_size,m.st_mtime_ns,m.st_ctime_ns,m.st_nlink)
            self.observed[path] = (identity,hashlib.sha256(data).digest(),private,owners,loaded_for_uid,limit)
            return data
        finally:
            os.close(fd)

    def private_dir(self, path):
        path = Path(path)
        if not path.exists() and not path.is_symlink():
            self.private_dir(path.parent)
            path.mkdir(mode=0o700)
        m = path.lstat()
        require(stat.S_ISDIR(m.st_mode) and m.st_uid == self.owner
                and not m.st_mode & 0o022, "Unsafe key-policy directory")
        if path == self.path("/etc/kura/credentials"):
            require(not m.st_mode & 0o077, "Credential directory is not private")

    @contextlib.contextmanager
    def locked(self):
        directory = self.path("/etc/kura/credentials")
        self.private_dir(self.root)
        self.private_dir(self.path("/etc"))
        self.private_dir(self.path("/etc/kura"))
        self.private_dir(directory)
        fd = os.open(directory / ".provision.lock",
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            m = os.fstat(fd)
            require(stat.S_ISREG(m.st_mode) and m.st_nlink == 1
                    and m.st_uid == self.owner and not m.st_mode & 0o077,
                    "Unsafe key-policy lock")
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def stable(self):
        for path,(identity,digest,private,owners,loaded_for_uid,limit) in list(self.observed.items()):
            data = self.read(path,private=private,limit=limit,owners=owners,loaded_for_uid=loaded_for_uid)
            now = self.observed[path]
            require(now[:2] == (identity,digest) and hashlib.sha256(data).digest() == digest,
                    "Key-policy source changed before publication")
        if self.main_mask_snapshot is not None:
            require(self.main_masks() == self.main_mask_snapshot,
                    'Main service mask changed before key preparation completed')

    def main_masks(self):
        """Recognize only Root-owned fixed Main /dev/null masks, never key sources.

        Do not follow or generalize regular/admin overrides. A mask can preserve
        an existing key, but cannot bootstrap credentials or replace a source.
        """
        values = {}
        for prefix in ('/etc', '/run'):
            path = self.path(prefix + '/systemd/system/kura.service')
            if not os.path.lexists(path):
                values[str(path)] = None
                continue
            current = self.root
            for part in ('', *path.parent.relative_to(self.root).parts):
                current = current / part
                m = current.lstat()
                require(stat.S_ISDIR(m.st_mode) and m.st_uid == self.owner and not m.st_mode & 0o022,
                        'Unsafe Main service mask directory')
            m = path.lstat()
            require(stat.S_ISLNK(m.st_mode) and m.st_uid == self.owner and m.st_nlink == 1,
                    'An overriding Kura unit requires reviewed key migration')
            target = os.readlink(path)
            identity = lambda s: (s.st_dev, s.st_ino, s.st_uid, s.st_gid, s.st_mode,
                                  s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
            require(target == '/dev/null' and identity(m) == identity(path.lstat()),
                    'An overriding Kura unit requires reviewed key migration')
            values[str(path)] = identity(m)
        return values

    def publish(self, path, value, mode=0o400):
        path = Path(path)
        self.private_dir(path.parent)
        if os.path.lexists(path):
            require(self.read(path, private=True, limit=max(64,len(value))) == value,
                    "Existing private key-policy value conflicts")
            return
        temporary = path.parent / (".key-publish-" + secrets.token_hex(12))
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
        try:
            offset = 0
            while offset < len(value):
                written = os.write(fd,value[offset:])
                require(written > 0, "Private key publication stopped before completion")
                offset += written
            os.fchmod(fd, mode)
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(temporary, path, follow_symlinks=False)
        finally:
            temporary.unlink()
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def key(self, path, owners=None):
        value = self.read(path, private=True, limit=32, owners=owners)
        require(len(value) in (16,24,32), "Invalid persisted encryption-key length")
        return value

    def check_networking_dropin(self, source):
        vendor = self.path(NETWORKING_DROPIN)
        if source == self.path(NETWORKING_DROPIN.removeprefix("/usr")):
            library = self.path("/lib")
            alias = library.lstat()
            require(stat.S_ISLNK(alias.st_mode) and alias.st_uid == self.owner
                    and os.readlink(library) in ("usr/lib", "/usr/lib")
                    and source.resolve(strict=True) == vendor,
                    "Unexpected Networking drop-in alias")
        else:
            require(source == vendor, "Unexpected Networking drop-in path")
        for parent in vendor.relative_to(self.root).parents:
            metadata = (self.root / parent).lstat()
            require(stat.S_ISDIR(metadata.st_mode) and metadata.st_uid == self.owner
                    and not metadata.st_mode & 0o022, "Unsafe Networking drop-in directory")
        raw = self.read(vendor, limit=4096)
        require(hashlib.sha256(raw).hexdigest() in NETWORKING_DEPENDENCIES_SHAS,
                "Unexpected Networking drop-in for published credentials")

    def dropins_safe(self, published=False):
        dangerous = ("EnvironmentFile","LoadCredential","LoadCredentialEncrypted",
                     "SetCredential","SetCredentialEncrypted","ImportCredential","ExecStart","ExecStartPre")
        sensitive = ("KURA_CRYPTO_SECRET_KEY","CREDENTIALS_DIRECTORY","KURA_JVM_ARGS_FILE",
                     "JAVA_TOOL_OPTIONS","JDK_JAVA_OPTIONS","_JAVA_OPTIONS")
        for prefix in ("/etc","/run","/usr/lib","/lib"):
            for folder in ("service.d","kura.service.d"):
                directory = self.path(prefix + "/systemd/system/" + folder)
                if not directory.exists():
                    continue
                require(not directory.is_symlink(), "Symlinked systemd drop-in directory")
                for source in sorted(directory.glob("*.conf")):
                    if source == self.path("/run/systemd/system/service.d/zzz-lxc-service.conf"):
                        api = paired_lifecycle()
                        try:
                            api.Lifecycle(self.root, self.owner).check_container_adapter()
                        except api.Refused as error:
                            raise Refused(str(error)) from error
                        continue
                    if published:
                        if source in (self.path(NETWORKING_DROPIN),
                                      self.path(NETWORKING_DROPIN.removeprefix("/usr"))):
                            self.check_networking_dropin(source)
                            continue
                        require(source == self.path(GENERATION_DROPIN),
                                "Unexpected Main drop-in alongside published generation credentials")
                        continue  # The publication validator checks this file under the provisioning lock.
                    text = self.read(source).decode("utf-8")
                    for line in text.splitlines():
                        line = line.strip()
                        if not line or line.startswith(("#",";")) or "=" not in line:
                            continue
                        name,value = line.split("=",1)
                        relevant = name.strip() in dangerous or (
                            name.strip() == "Environment" and any(x in value for x in sensitive))
                        require(not relevant, "Custom key/startup drop-in requires a reviewed migration")

    def check_published_maintenance(self, api, lifecycle, metadata, receipt):
        fence = lifecycle.fence()
        require(fence is not None, "Published credentials require the original maintenance fence")
        lifecycle.check_extended_journal()
        current = lifecycle.state / "generation-current.json"
        publication = api.validate_publication(api.decode(lifecycle.read(current, 8192)))
        slot = lifecycle.state / "generations" / publication["preparationId"]
        require(publication["generation"] == metadata and
                api.decode(lifecycle.read(slot / "history.json", 8192))["provisioned"] == receipt,
                "Active credentials differ from the published generation")
        recovery = api.decode(lifecycle.read(slot / "publication-recovery.json", 16384))
        require(recovery["publication"] == publication, "Original publication recovery receipt differs")
        secret = lifecycle.read(lifecycle.state / "journal.key", 32)
        require(len(secret) == 32, "Invalid original journal key")
        for operation in ("operationId", "verificationId"):
            api.archive_entry(lifecycle, dict(directory="operations", operationId=publication[operation]), secret)

        home = self.path("/opt/eclipse/kura").resolve(strict=True)
        binding = lifecycle.generation_assets()
        original_cohort = publication["cohortSha256"]
        require(api.published_cohort_matches(original_cohort, binding),
                "Installed readers or launchers differ from the published cohort")
        if "_KURA_EMBEDDED_LIFECYCLE_SOURCE" in globals():
            incoming = globals().get("_KURA_INCOMING_KEY_MANIFEST_SHA256")
            if incoming != binding['manifestSha256']:
                predecessors = globals().get("_KURA_INCOMING_KEY_PREDECESSORS", ())
                require(fence['firstAction'] == 'upgrade' and binding['manifestSha256'] in predecessors
                        and api.published_cohort_matches(original_cohort, binding, predecessors),
                        "Incoming release needs a reviewed generation cohort migration")
                starts = [api.validate_record(api.decode(lifecycle.read(path)), path.name[:-5])
                          for path in (lifecycle.state / "operations").iterdir()]
                accepted = [record["response"] for record in starts
                            if record["action"] == "generation-core-start" and record["state"] == "SUCCEEDED"
                            and record["response"]["publicationId"] == publication["operationId"]]
                require(len(accepted) == 1 and accepted[0]["cohortSha256"] == original_cohort
                        and accepted[0]["activeKeySha256"] == metadata["activeKeySha256"]
                        and accepted[0]["ringSha256"] == metadata["ringSha256"],
                        "Cohort replacement requires the original completed generation startup")
        dropin = self.path(GENERATION_DROPIN)
        lifecycle.directory(dropin.parent, private=True)
        require(stat.S_IMODE(dropin.lstat().st_mode) == 0o400 and
                self.read(dropin, private=True) == lifecycle.read(home / GENERATION_TEMPLATE, private=False),
                "Published credential drop-in differs from its paired template")

    def unit_key(self, source):
        environment = {}
        credential = None
        executable = None
        section = ""
        for raw in self.read(source).decode("utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith(("#",";")):
                continue
            if line.startswith("["):
                section = line
                continue
            if section != "[Service]" or "=" not in line:
                continue
            name,value = line.split("=",1)
            name = name.strip()
            if name in ("Environment","EnvironmentFile","LoadCredential","LoadCredentialEncrypted",
                        "SetCredential","SetCredentialEncrypted","ImportCredential","ExecStart"):
                require("\\" not in value and "%" not in value,
                        "Escaped or dynamic legacy key configuration requires review")
            if name == "Environment":
                if not value.strip():
                    environment.clear()
                else:
                    for item in shlex.split(value):
                        require("=" in item, "Invalid legacy environment assignment")
                        k,v = item.split("=",1)
                        environment[k] = v
            elif name == "EnvironmentFile" and value.strip():
                raise Refused("Legacy EnvironmentFile requires a reviewed key migration; existing Kura data and keys must be preserved")
            elif name == "LoadCredential":
                if not value.strip():
                    credential = None
                else:
                    words = shlex.split(value)
                    require(len(words) == 1, "Ambiguous legacy credential")
                    ident,separator,location = words[0].partition(":")
                    if ident == CREDENTIAL:
                        require(separator and location.startswith("/"), "Unresolved legacy credential source")
                        credential = self.key(self.path(location))
            elif name in ("LoadCredentialEncrypted","SetCredential","SetCredentialEncrypted","ImportCredential"):
                require(not value.strip(), "Custom credential provisioning requires review")
            elif name == "ExecStart":
                executable = shlex.split(value)
        if credential is not None:
            return credential
        require(executable in [
            ["/bin/sh","/opt/eclipse/kura/bin/start_kura_background.sh"],
            ["/bin/bash","/opt/eclipse/kura/bin/start_kura_background.sh"]],
            "Unknown legacy Kura launcher")
        require(not any(environment.get(k) for k in
                        ("KURA_JVM_ARGS_FILE","JAVA_TOOL_OPTIONS","JDK_JAVA_OPTIONS","_JAVA_OPTIONS","CREDENTIALS_DIRECTORY")),
                "Custom legacy JVM/credential settings require review")
        return effective_key(environment.get("KURA_CRYPTO_SECRET_KEY","").encode("utf-8"))

    def running_key(self):
        if self.root != Path("/") or not sys.platform.startswith("linux"):
            return None
        pidfile = self.path("/var/run/kura.pid")
        if not os.path.lexists(pidfile):
            return None
        allowed = {self.owner}
        try:
            allowed.add(pwd.getpwnam("kurad").pw_uid)
        except KeyError:
            pass
        raw = self.read(pidfile, owners=allowed, limit=64).decode("ascii").strip()
        require(raw.isdigit() and str(int(raw)) == raw and int(raw) > 1, "Invalid existing Kura PID")
        proc = Path("/proc")/raw
        if not proc.exists():
            return None
        process_state = (proc/"stat").read_text().rsplit(")",1)[1].split()
        if process_state[0] in ("Z","X"):
            return None
        before = process_state[19]
        argv = (proc/"cmdline").read_bytes().split(b"\0")
        envbytes = (proc/"environ").read_bytes()
        require(len(envbytes) <= 1024*1024 and sum(map(len,argv)) <= 1024*1024,
                "Existing Kura process metadata exceeds its limit")
        jars = [argv[i+1] for i,item in enumerate(argv[:-1]) if item == b"-jar"]
        require(Path(os.readlink(proc/"exe")).name == "java" and len(jars)==1
                and jars[0].startswith(b"/opt/eclipse/kura/plugins/org.eclipse.equinox.launcher-")
                and jars[0].endswith(b".jar"),
                "Existing PID does not identify the installed Kura JVM")
        environment = dict(item.split(b"=",1) for item in envbytes.split(b"\0") if b"=" in item)
        value = None
        directory = environment.get(b"CREDENTIALS_DIRECTORY")
        if directory:
            location = directory.decode("utf-8")
            require(location.startswith("/") and ".." not in Path(location).parts,
                    "Unsafe running credential location")
            path = proc/"root"/location.lstrip("/")/CREDENTIAL
            if os.path.lexists(path):
                process_uid = int((proc/"status").read_text().split("Uid:")[1].split()[0])
                value = effective_key(self.read(path,private=True,limit=4096,
                    owners={self.owner,process_uid},loaded_for_uid=process_uid))
        if value is None:
            require(not any(item.startswith(b"@") for item in argv)
                    and not any(environment.get(k.encode()) for k in
                                ("JAVA_TOOL_OPTIONS","JDK_JAVA_OPTIONS","_JAVA_OPTIONS")),
                    "Running JVM argument files/options require reviewed key migration")
            marker = ("-D"+PROPERTY+"=").encode()
            property_values = [item[len(marker):] for item in argv if item.startswith(marker)]
            supplied = property_values[-1] if property_values and property_values[-1] else environment.get(b"KURA_CRYPTO_SECRET_KEY",b"")
            value = effective_key(supplied)
        after = (proc/"stat").read_text().rsplit(")",1)[1].split()[19]
        require(before == after, "Existing JVM identity changed during key capture")
        return value

    def check_publication_layout(self, has_dropin, published):
        require(has_dropin == published, "Incomplete published generation configuration")

    def prepare(self, action):
        require(action in ("install","upgrade","auto","package"), "Unsupported key provisioning action")
        self.observed.clear()
        self.main_mask_snapshot = None
        with self.locked():
            has_dropin = os.path.lexists(self.path(GENERATION_DROPIN))
            published = os.path.lexists(self.path("/var/lib/kura-key-service/generation-current.json"))
            self.check_publication_layout(has_dropin, published)
            if published:
                require(action in ("install", "upgrade", "package") and
                        os.path.lexists(self.path(RING_PATH)) and os.path.lexists(self.path(GENERATION_RECEIPT_PATH)),
                        "Published credentials require complete package maintenance inputs")
            self.dropins_safe(published)
            self.main_mask_snapshot = self.main_masks()
            canonical = self.path(KEY_PATH)
            runtime_identity = fallback_runtime_identity()
            canonical_owners = {self.owner, runtime_identity[0]} if runtime_identity else None
            current = self.key(canonical, owners=canonical_owners) \
                if os.path.lexists(canonical) else None
            record_path = self.path(RECEIPT_PATH)
            receipt = json.loads(self.read(record_path,private=True)) if os.path.lexists(record_path) else None
            if receipt is not None:
                require(isinstance(receipt,dict) and current is not None
                        and set(receipt)=={"schema","keySha256","origin","legacyKey","unitDigests"}
                        and receipt["schema"]==1
                        and receipt["keySha256"]==hashlib.sha256(current).hexdigest()
                        and receipt["origin"] in ("fresh","legacy","canonical")
                        and receipt["legacyKey"] == (current in (CORE_DEFAULT,OLD_DEVELOPMENT))
                        and isinstance(receipt["unitDigests"],list)
                        and len(receipt["unitDigests"]) <= 3
                        and all(isinstance(x,str) and len(x)==64
                                and all(c in "0123456789abcdef" for c in x)
                                for x in receipt["unitDigests"]),
                        "Encryption-key receipt is inconsistent")
            if any(value is not None for value in self.main_mask_snapshot.values()):
                require(current is not None and receipt is not None and type(receipt['schema']) is int,
                        'A masked Main service requires its original provisioned key and receipt')
            if action == "package":
                # Post-unpack may only consume preinst's complete original credentials.
                # It cannot create a missing key or borrow ordinary startup authority.
                require(current is not None and receipt is not None,
                        "Package installation requires the original provisioned key")
                api=paired_lifecycle();lifecycle=api.Lifecycle(self.root,self.owner)
                try:
                    lifecycle.check_records()
                    fence=lifecycle.fence()
                    require(fence is not None,
                            "Package key preparation requires installation maintenance")
                except api.Refused:
                    raise Refused("Unresolved or unsafe package operation; preserve original UUID and credentials") from None
            if any(os.path.lexists(self.path(p)) for p in (RING_PATH, GENERATION_RECEIPT_PATH)):
                # Never generate a replacement or resolve retired legacy sources in a generation-aware store.
                require(current is not None and receipt is not None and type(receipt["schema"]) is int,
                        "Generation credentials are incomplete; restore the original set")
                active, metadata = key_generations(self.read(self.path(RING_PATH), private=True, limit=512))
                trusted = generation_receipt(self.read(self.path(GENERATION_RECEIPT_PATH), private=True, limit=2048))
                generation_require(active == current and metadata == trusted)
                # Pre-unpack must validate with the incoming package, never an old
                # installed helper, sys.modules, bytecode cache or the working directory.
                api=paired_lifecycle();lifecycle = api.Lifecycle(self.root, self.owner)
                try:
                    lifecycle.check_records()
                    if published:
                        try:
                            self.check_published_maintenance(api, lifecycle, metadata, receipt)
                        except (KeyError, TypeError):
                            raise Refused("Invalid original generation maintenance records") from None
                    require(action != "auto" or lifecycle.fence() is None, "Generation maintenance is not complete")
                except api.Refused:
                    raise Refused("Unresolved or unsafe generation operation; preserve original UUID and credentials") from None
                self.stable()
                return dict(keyReady=True, source=receipt["origin"], legacyKey=receipt["legacyKey"])
            if action == "package":
                self.stable()
                return dict(keyReady=True, source=receipt["origin"], legacyKey=receipt["legacyKey"])
            units = [self.path(x) for x in ("/usr/lib/systemd/system/kura.service",
                                          "/lib/systemd/system/kura.service")]
            units = list(dict.fromkeys(p.resolve() for p in units if os.path.lexists(p)))
            require(len(units) <= 1, "Ambiguous installed Kura unit")
            retained = self.path("/var/lib/kura-retained")
            if retained.exists():
                unit = retained/"systemd/kura.service"
                if unit.exists():
                    units.append(unit)
            candidates = [self.unit_key(unit) for unit in units]
            archive = retained/"encryption"/CREDENTIAL
            if os.path.lexists(archive):
                candidates.append(self.key(archive))
            live = self.running_key()
            if live is not None:
                candidates.append(live)
            require(not candidates or all(x == candidates[0] for x in candidates),
                    "Existing key sources disagree")
            selected = candidates[0] if candidates else None
            if selected is not None and current is not None:
                require(selected == current, "Existing canonical and legacy keys disagree")
            existing = action == "upgrade" or retained.exists()
            home = self.path("/opt/eclipse/kura")
            if home.exists():
                if action != "auto":
                    existing = True
                else:
                    factory = home/"install/snapshot_0.xml"
                    snapshot = home/"user/snapshots/snapshot_0.xml"
                    pristine = factory.is_file() and snapshot.is_file() and factory.read_bytes()==snapshot.read_bytes()
                    pristine = pristine and not any((home/"data").glob("*")) and not any((home/"user/snapshots").glob("snapshot_[1-9]*"))
                    existing = existing or not pristine
            require(selected is not None or current is not None and receipt is not None or not existing,
                    "Existing encrypted state has no verified key source")
            value = current if current is not None else selected
            origin = "canonical" if current is not None else "legacy"
            if value is None:
                value = secrets.token_bytes(32)
                origin = "fresh"
            self.stable()
            if current is None:
                self.publish(canonical,value)
            if receipt is None:
                receipt = dict(schema=1,keySha256=hashlib.sha256(value).hexdigest(),
                               origin=origin,legacyKey=value in (CORE_DEFAULT,OLD_DEVELOPMENT),
                               unitDigests=sorted({hashlib.sha256(self.read(unit)).hexdigest() for unit in units}))
                self.publish(record_path,(json.dumps(receipt,sort_keys=True)+"\n").encode(),0o600)
            # Kernels that cannot inject systemd credentials take the direct-read
            # variant: root materializes a runtime-owned copy of the provisioned
            # key outside every Main access filter. A fresh install applies this
            # after the runtime account exists (credential-fallback-setup);
            # upgrades apply it here directly.
            if runtime_identity is not None and (credential_probe() == "absent" or fallback_active()):
                publish_fallback_copy()
            return dict(keyReady=True,source=receipt["origin"],legacyKey=receipt["legacyKey"])

    def archive(self, destination):
        self.observed.clear()
        with self.locked():
            value = self.key(self.path(KEY_PATH))
            destination = Path(destination)
            self.private_dir(destination)
            require(not destination.stat().st_mode & 0o077, "Key archive is not private")
            self.publish(destination/CREDENTIAL,value)
            receipt = self.read(self.path(RECEIPT_PATH),private=True)
            self.publish(destination/"provisioned.json",receipt,0o600)

    def verify_migration(self, saved, target):
        self.observed.clear()
        with self.locked():
            receipt = json.loads(self.read(self.path(RECEIPT_PATH),private=True))
            require(isinstance(receipt,dict), "Invalid encryption-key receipt")
            saved_digest = hashlib.sha256(self.read(Path(saved))).hexdigest()
            require(saved_digest in receipt.get("unitDigests",[])
                    or self.unit_key(Path(saved)) == self.key(self.path(KEY_PATH)),
                    "Restored data key differs from the provisioned key")
            require(self.unit_key(Path(target)) == self.key(self.path(KEY_PATH)),
                    "Installed service does not use the provisioned key")

def credential_reader_acl(uid, owner_permissions, reader_permissions):
    undefined = 0xffffffff
    return struct.pack("<I", 2) + b"".join(
        struct.pack("<HHI", *entry) for entry in
        ((1, owner_permissions, undefined), (2, reader_permissions, uid), (4, 0, undefined),
         (16, reader_permissions, undefined), (32, 0, undefined)))


def loaded_permissions_private(fd, metadata, reader_uid=None):
    mode = stat.S_IMODE(metadata.st_mode)
    if not mode & 0o077:
        return True
    # systemd may retain root ownership and grant only this service UID read
    # access through a POSIX ACL. The group mode bits then describe the ACL
    # mask, while the owning group itself has no access. Never accept a plain
    # group-readable file or additional users/groups on that account.
    if mode != 0o440 or metadata.st_uid != 0:
        return False
    try:
        acl = os.getxattr(fd,"system.posix_acl_access")
    except (AttributeError,OSError):
        return False
    reader_uid = os.geteuid() if reader_uid is None else reader_uid
    return acl == credential_reader_acl(reader_uid, 4, 4)

def read_loaded(directory, name, limit, *, with_metadata=False):
    source = directory / name
    fd = os.open(source,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    try:
        m = os.fstat(fd)
        require(stat.S_ISREG(m.st_mode) and m.st_nlink==1 and loaded_permissions_private(fd,m)
                and m.st_uid in (0,os.geteuid()),
                "Unsafe loaded Kura encryption credential")
        value = os.read(fd, limit + 1)
        current = os.fstat(fd)
        path_state = source.lstat()
        require(0 < len(value) <= limit and m.st_size==len(value),
                "Invalid loaded Kura encryption credential")
        require((m.st_dev,m.st_ino,m.st_size,m.st_mtime_ns,m.st_ctime_ns)
                == (current.st_dev,current.st_ino,current.st_size,current.st_mtime_ns,current.st_ctime_ns)
                and (m.st_dev,m.st_ino)==(path_state.st_dev,path_state.st_ino),
                "Loaded Kura encryption credential changed")
        return (value,m) if with_metadata else value
    finally:
        os.close(fd)

def loaded_credential_directory(*, allow_canonical=False):
    directory = Path(os.environ.get("CREDENTIALS_DIRECTORY", ""))
    if directory.is_absolute():
        return directory
    projection = Path(GENERATION_CREDENTIALS_DIRECTORY)
    if generation_projection_published(projection):
        return projection
    if allow_canonical:
        fallback = Path(FALLBACK_CREDENTIALS_DIRECTORY)
        return fallback if os.access(fallback / CREDENTIAL, os.R_OK) else Path(CANONICAL_CREDENTIALS_DIRECTORY)
    require(fallback_active(), "Kura encryption credential is unavailable")
    return Path(FALLBACK_CREDENTIALS_DIRECTORY)


def loaded_credential_proof(name):
    """ACL/identity receipt for the same-UID Java reader. No raw bytes or Root RPC."""
    limits={CREDENTIAL:32,RING_CREDENTIAL:512}
    require(name in limits,'Unsupported loaded credential')
    value,m=read_loaded(loaded_credential_directory(),name,limits[name],with_metadata=True)
    identity=(m.st_dev,m.st_ino,m.st_uid,m.st_gid,m.st_mode,m.st_nlink,m.st_size,m.st_mtime_ns,m.st_ctime_ns)
    print(':'.join(map(str,('v'+str(LOADED_CREDENTIAL_PROOF_PROTOCOL),name,*identity,hashlib.sha256(value).hexdigest()))))

def root_exchange(request, *, descriptor=False):
    # Fixed local RPC. No keys, commands, user paths or retry are transmitted.
    require(sys.platform == "linux", "Credential startup admission requires the supported local Root service")
    descriptors = []
    def receive(connection, size):
        if not descriptor:
            return connection.recv(size)
        data, ancillary, flags, _ = connection.recvmsg(size, socket.CMSG_SPACE(4 * array.array('i').itemsize), socket.MSG_CMSG_CLOEXEC)
        for level, kind, raw in ancillary:
            require(level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS, 'Unexpected Root lease control message')
            values = array.array('i')
            require(len(raw) % values.itemsize == 0, 'Invalid Root lease descriptor')
            values.frombytes(raw)
            descriptors.extend(values)
        require(not flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC) and len(descriptors) <= 1,
                'Ambiguous Root lease descriptor')
        return data
    def read_exact(connection, size):
        value = bytearray()
        while len(value) < size:
            chunk = receive(connection, size - len(value))
            require(bool(chunk), "Incomplete Root generation admission response")
            value.extend(chunk)
        return bytes(value)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(3)
            connection.connect("/run/kura-key-service/control.sock")
            peer = connection.getsockopt(socket.SOL_SOCKET, getattr(socket, "SO_PEERCRED", 17), struct.calcsize("3i"))
            require(struct.unpack("3i", peer)[1] == 0, "Root generation admission peer is not trusted")
            raw = json.dumps(request, sort_keys=True, separators=(",", ":")).encode("ascii")
            connection.sendall(struct.pack("!I", len(raw)) + raw)
            connection.shutdown(socket.SHUT_WR)
            size = struct.unpack("!I", read_exact(connection, 4))[0]
            require(0 < size <= 2048, "Invalid Root generation admission response")
            response = json.loads(read_exact(connection, size).decode("utf-8"), object_pairs_hook=generation_pairs,
                                  parse_constant=lambda _: generation_require(False))
            require(receive(connection, 1) == b"", "Trailing Root generation admission response")
        require(isinstance(response, dict) and type(response.get('schema')) is int and response['schema'] == 1,
                'Invalid Root admission response')
        if descriptor:
            require(len(descriptors) == 1 and 'error' not in response, 'Root writer lease was not granted')
            return response, descriptors.pop()
        return response
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise Refused("Root startup admission unavailable; preserve original operation and keys") from None
    finally:
        for received in descriptors:
            os.close(received)

def root_start_admission(request, expected_response):
    response = root_exchange(request)
    require(isinstance(response, dict) and type(response.get("schema")) is int
            and response == expected_response,
            "Root generation startup admission refused; preserve original operation and keys")

def generation_start_admission(metadata):
    expected = {name: metadata[name] for name in ("ringSha256", "activeKeySha256")}
    root_start_admission(dict(schema=1, action="generation-start-admission", **expected),
                         dict(schema=1, state="GENERATION_READY", **expected))

def credential_start_admission(key_sha256, ring_sha256):
    expected = dict(keySha256=key_sha256, ringSha256=ring_sha256)
    root_start_admission(dict(schema=1, action="credential-start-admission", **expected),
                         dict(schema=1, state="CREDENTIAL_READY", **expected))

def loaded_binding(require_generations=False):
    directory = loaded_credential_directory()
    value = read_loaded(directory, CREDENTIAL, 32)
    require(len(value) in (16, 24, 32), "Invalid loaded Kura encryption credential")
    names = (RING_CREDENTIAL, "key-generations.json")
    present = any(os.path.lexists(directory / name) for name in names)
    metadata = None
    if require_generations or present:
        raw = read_loaded(directory, RING_CREDENTIAL, 512)
        active, metadata = key_generations(raw)
        proof = generation_receipt(read_loaded(directory, "key-generations.json", 2048))
        generation_require(active == value and metadata == proof)
    return dict(keySha256=hashlib.sha256(value).hexdigest(), ringSha256=metadata['ringSha256'] if metadata else None), metadata

def check_loaded(require_generations=False, require_root=False):
    binding, metadata = loaded_binding(require_generations)
    if require_root:
        credential_start_admission(binding['keySha256'], binding['ringSha256'])
    elif metadata is not None:
        generation_start_admission(metadata)


def require_no_new_privileges():
    require(sys.platform == 'linux', 'Managed Main requires Linux process admission')
    prctl = ctypes.CDLL(None).prctl
    prctl.argtypes = (ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong)
    prctl.restype = ctypes.c_int
    require(prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) == 0, 'Cannot enforce NoNewPrivs for managed Main')


def exec_java(arguments):
    require(bool(arguments), 'Missing managed Java arguments')
    # Published launchers can restore the legacy option verbatim. Keep Java
    # endpoint identification tied to the configured DNS name or literal IP.
    for index, argument in enumerate(arguments):
        if argument == '-jar':
            break
        if argument == '-Djdk.tls.trustNameService=true':
            arguments[index] = '-Djdk.tls.trustNameService=false'
    # All packaged Main launchers converge here, including guarded recovery.
    # Preserve the same process across admission and exec.
    require_no_new_privileges()
    recovery = None
    if 'KURA_CONTROLLED_RECOVERY_ID' in os.environ or os.path.lexists('/var/lib/kura-recovery-launch'):
        home = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(home / 'bin'))
        import kura_recovery_launch as launch
        recovery = launch.selected(home)
    if recovery is not None:
        path, plan = recovery
        require(all(not option.startswith(('@', '-Dkura.recovery.request', '-Dosgi.startLevel', '-Dosgi.clean'))
                    for option in arguments), 'Conflicting controlled recovery JVM arguments')
    binding, _ = loaded_binding()
    response, descriptor = root_exchange(dict(schema=1, action='writer-lease-acquire', **binding), descriptor=True)
    try:
        names = {'schema', 'state', 'peerPid', 'startTicks', 'lockDevice', 'lockInode', 'keySha256', 'ringSha256', 'cohortSha256'}
        require(set(response) == names and response['state'] == 'WRITER_LEASE_GRANTED'
                and type(response['peerPid']) is int and response['peerPid'] == os.getpid()
                and isinstance(response['startTicks'], str) and response['startTicks'].isdigit()
                and all(response[k] == binding[k] for k in binding)
                and type(response['lockDevice']) is int and response['lockDevice'] >= 0
                and type(response['lockInode']) is int and response['lockInode'] > 0,
                'Invalid Root writer lease')
        generation_require(isinstance(response['cohortSha256'], str) and re.fullmatch('[0-9a-f]{64}', response['cohortSha256']) is not None)
        metadata = os.fstat(descriptor)
        require(stat.S_ISREG(metadata.st_mode) and metadata.st_uid == 0 and metadata.st_nlink == 1
                and stat.S_IMODE(metadata.st_mode) == 0o600 and metadata.st_size == 0
                and metadata.st_dev == response['lockDevice'] and metadata.st_ino == response['lockInode']
                and fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY,
                'Invalid Root writer descriptor')
        if recovery is not None:
            launch.claim(path, plan, response)
            arguments = ['-Dosgi.startLevel=6', '-Dkura.recovery.request=' + str(path / launch.REQUEST), *arguments]
            if 'guarded' in plan:
                arguments = ['-Dosgi.clean=false', '-Dkura.management.recovery.completion.enabled=true', *arguments]
            if os.path.lexists(Path(launch.ROOT) / launch.SELECTION):
                arguments.insert(0, '-Dkura.management.recovery.verification.enabled=true')
        # One reserved, inheritable descriptor carries the kernel lease across exec.
        if descriptor != 9:
            os.dup2(descriptor, 9, inheritable=True)
            os.close(descriptor)
            descriptor = 9
        else:
            os.set_inheritable(descriptor, True)
        os.execvp('java', ['java', *arguments])
    finally:
        os.close(descriptor)

def lock_launcher_instance():
    # FD 8 shares an open file description with the launcher and its future JVM.
    data = Path(__file__).resolve().parents[1] / 'data'
    info = data.lstat()
    require(stat.S_ISDIR(info.st_mode) and os.path.samestat(info, os.fstat(8)),
            'Invalid Kura instance lock directory')
    try:
        fcntl.flock(8, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise Refused('Kura is already running or starting for this installation') from None


def main(argv):
    try:
        require(bool(argv), "Missing key-policy command")
        if argv[0] == 'exec-java':
            exec_java(argv[1:])
            return 0
        if len(argv)==2 and argv[0]=='loaded-credential-proof':
            loaded_credential_proof(argv[1])
            return 0
        if argv == ["select-credential-directory"]:
            print(loaded_credential_directory(allow_canonical=True))
            return 0
        if argv == ["check-loaded-managed", "--lock-instance"]:
            lock_launcher_instance()
            check_loaded(require_root=True)
            return 0
        if argv in (["check-loaded"], ["check-loaded-generations"], ["check-loaded-managed"]):
            check_loaded(require_generations=argv == ["check-loaded-generations"], require_root=argv == ["check-loaded-managed"])
            return 0
        require(os.geteuid()==0, "Key provisioning requires the package administrator")
        store = Store()
        if len(argv)==1 and argv[0]=="credential-fallback-setup":
            result = credential_fallback_setup()
            print("Kura encryption key fallback is active."
                  if result["fallback"] else "Kura credential injection is available; fallback not applied.")
        elif len(argv)==2 and argv[0]=="prepare":
            result = store.prepare(argv[1])
            print("Kura encryption key is ready; legacy data was not reencrypted."
                  if result["legacyKey"] else "Kura private encryption key is ready.")
        elif len(argv)==2 and argv[0]=="archive":
            store.archive(argv[1])
        elif len(argv)==3 and argv[0]=="verify-migration":
            store.verify_migration(argv[1],argv[2])
        else:
            raise Refused("Unsupported key-policy command")
        return 0
    except (Refused,OSError,ValueError,UnicodeError) as error:
        # Paths, unit contents, environment values and key material are not logged.
        print("Kura encryption-key policy refused: "+(str(error) if isinstance(error,Refused) else "invalid or unavailable private state; preserve existing data"),file=sys.stderr)
        return 1

if __name__=="__main__":
    sys.exit(main(sys.argv[1:]))

