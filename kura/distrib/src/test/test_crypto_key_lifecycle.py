"""Core key lifecycle contracts: preserve encrypted data, reject ambiguous upgrades."""
import hashlib
import contextlib
import io
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HELPER = Path(__file__).resolve().parents[1] / "main/resources/unfiltered/pkg/bin/kura_key_store.py"
spec = importlib.util.spec_from_file_location("kura_key_policy",HELPER)
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)

class EncryptionKeyLifecycleTests(unittest.TestCase):
    def setUp(self):
        previous_umask = os.umask(0o077)
        self.addCleanup(os.umask,previous_umask)
        self.temp = tempfile.TemporaryDirectory(prefix="kura-key-policy-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = policy.Store(self.root)
        self.key = self.store.path(policy.KEY_PATH)

    def put(self, absolute, value, mode=0o600):
        path = self.store.path(absolute)
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(value if isinstance(value,bytes) else value.encode())
        path.chmod(mode)
        return path

    def legacy(self, value="0123456789abcdef"):
        return self.put("/usr/lib/systemd/system/kura.service",
            "[Service]\nUser=kurad\nExecStart=/bin/sh /opt/eclipse/kura/bin/start_kura_background.sh\n"
            "Environment=KURA_CRYPTO_SECRET_KEY="+value+"\n",0o644)

    def current_unit(self):
        return self.put("/usr/lib/systemd/system/kura.service",
            "[Service]\nUser=kurad\nExecStartPre=/usr/bin/python3 -I /opt/eclipse/kura/bin/kura_key_store.py check-loaded\n"
            "ExecStart=/bin/sh /opt/eclipse/kura/bin/start_kura_background.sh\n"
            "LoadCredential=kura_encryption_key:"+policy.KEY_PATH+"\n",0o644)

    def main_mask(self, prefix='/etc', target='/dev/null'):
        path=self.store.path(prefix+'/systemd/system/kura.service')
        path.parent.mkdir(parents=True,exist_ok=True)
        path.symlink_to(target)
        return path

    def test_fixed_main_masks_preserve_only_original_provisioned_credentials(self):
        self.store.prepare('install');self.current_unit()
        receipt=self.store.path(policy.RECEIPT_PATH)
        before=(self.key.read_bytes(),receipt.read_bytes(),self.key.stat().st_ino,receipt.stat().st_ino)
        for prefix in ('/etc','/run'):
            with self.subTest(prefix=prefix):
                mask=self.main_mask(prefix);inode=mask.lstat().st_ino
                self.store.prepare('upgrade');self.store.stable()
                self.assertEqual(before,(self.key.read_bytes(),receipt.read_bytes(),self.key.stat().st_ino,receipt.stat().st_ino))
                self.assertEqual('/dev/null',os.readlink(mask));self.assertEqual(inode,mask.lstat().st_ino)
                mask.unlink()

    def test_mask_cannot_bootstrap_a_key_or_recreate_a_missing_receipt(self):
        self.legacy();mask=self.main_mask()
        with self.assertRaises(policy.Refused):self.store.prepare('upgrade')
        self.assertFalse(self.key.exists());self.assertFalse(self.store.path(policy.RECEIPT_PATH).exists())
        mask.unlink();self.store.prepare('install');self.current_unit();self.main_mask()
        before=self.key.read_bytes();self.store.path(policy.RECEIPT_PATH).unlink()
        with self.assertRaises(policy.Refused):self.store.prepare('upgrade')
        self.assertEqual(before,self.key.read_bytes());self.assertFalse(self.store.path(policy.RECEIPT_PATH).exists())

    def test_regular_or_other_link_overrides_are_still_refused(self):
        self.store.prepare('install');self.current_unit();before=self.key.read_bytes()
        for regular in (False,True):
            with self.subTest(regular=regular):
                path=self.store.path('/etc/systemd/system/kura.service');path.parent.mkdir(parents=True,exist_ok=True)
                if regular:path.write_bytes(b'[Service]\nRoot site configuration\n')
                else:path.symlink_to(self.key)
                with self.assertRaises(policy.Refused):self.store.prepare('upgrade')
                self.assertEqual(before,self.key.read_bytes());self.assertTrue(os.path.lexists(path));path.unlink()

    def test_mask_parent_symlink_or_write_permission_is_not_adopted(self):
        self.store.prepare('install');self.current_unit();mask=self.main_mask('/run')
        mask.parent.chmod(0o777)
        with self.assertRaises(policy.Refused):self.store.prepare('upgrade')
        mask.parent.chmod(0o700);actual=mask.parent.with_name('actual');mask.parent.rename(actual)
        mask.parent.symlink_to(actual,target_is_directory=True)
        with self.assertRaises(policy.Refused):self.store.prepare('upgrade')

    def test_mask_add_remove_or_replacement_refuses_stable_publication(self):
        self.store.prepare('install');self.current_unit()
        self.store.prepare('upgrade');mask=self.main_mask()
        with self.assertRaises(policy.Refused):self.store.stable()
        self.store.prepare('upgrade');mask.unlink()
        with self.assertRaises(policy.Refused):self.store.stable()
        mask=self.main_mask();self.store.prepare('upgrade')
        replacement=mask.with_name('replacement');replacement.symlink_to('/dev/null');replacement.replace(mask)
        with self.assertRaises(policy.Refused):self.store.stable()

    def test_stability_preserves_the_original_read_bound(self):
        original = b"p" * (128 * 1024)
        archive = self.put("/packages/retained.dp", original)
        with self.assertRaisesRegex(policy.Refused, "exceeds its limit"):
            self.store.read(archive)
        self.assertEqual(original, self.store.read(archive, limit=len(original)))
        self.store.stable()

        archive.write_bytes(original + b"p")
        with self.assertRaisesRegex(policy.Refused, "exceeds its limit"):
            self.store.stable()
        replacement = self.put("/packages/replacement.dp", original)
        replacement.replace(archive)
        with self.assertRaisesRegex(policy.Refused, "source changed"):
            self.store.stable()

    def test_fresh_install_gets_private_random_key_and_is_byte_idempotent(self):
        self.assertEqual(self.store.prepare("install")["source"],"fresh")
        value = self.key.read_bytes()
        self.assertEqual(len(value),32)
        self.assertEqual(self.key.stat().st_mode&0o777,0o400)
        self.assertEqual(self.key.parent.stat().st_mode&0o777,0o700)
        receipt = self.store.path(policy.RECEIPT_PATH)
        before = (value,receipt.read_bytes(),self.key.stat().st_ino,receipt.stat().st_ino)
        self.current_unit()
        self.store.prepare("upgrade")
        self.assertEqual(before,(self.key.read_bytes(),receipt.read_bytes(),self.key.stat().st_ino,receipt.stat().st_ino))

    def test_independent_installs_do_not_share_an_encryption_key(self):
        self.store.prepare("install")
        second = self.root/"another-host"
        second.mkdir(mode=0o700)
        policy.Store(second).prepare("install")
        self.assertNotEqual(self.key.read_bytes(),(second/policy.KEY_PATH.lstrip("/")).read_bytes())

    def test_legacy_unit_key_is_preserved_before_old_state_changes(self):
        self.legacy()
        snapshot = self.put("/opt/eclipse/kura/user/snapshots/snapshot_4.xml",b"opaque-encrypted-existing-snapshot")
        store = self.put("/opt/eclipse/kura/data/store.save",b"opaque-encrypted-existing-store")
        before = (snapshot.read_bytes(),store.read_bytes())
        result = self.store.prepare("upgrade")
        self.assertEqual(self.key.read_bytes(),b"0123456789abcdef")
        self.assertEqual(result["source"],"legacy")
        self.assertEqual(before,(snapshot.read_bytes(),store.read_bytes()))

    def test_legacy_missing_custom_key_preserves_the_actual_core_default(self):
        self.put("/usr/lib/systemd/system/kura.service",
            "[Service]\nExecStart=/bin/sh /opt/eclipse/kura/bin/start_kura_background.sh\n",0o644)
        result = self.store.prepare("upgrade")
        self.assertEqual(self.key.read_bytes(),policy.CORE_DEFAULT)
        self.assertTrue(result["legacyKey"])

    def test_invalid_legacy_custom_key_preserves_old_core_fallback(self):
        self.legacy("invalid")
        self.store.prepare("upgrade")
        self.assertEqual(self.key.read_bytes(),policy.CORE_DEFAULT)

    def test_private_credential_bytes_take_precedence_over_legacy_environment(self):
        value = bytes(range(32))
        self.put("/etc/legacy-kura-key",value,0o400)
        unit = self.legacy()
        unit.write_text(unit.read_text()+"LoadCredential=kura_encryption_key:/etc/legacy-kura-key\n")
        self.store.prepare("upgrade")
        self.assertEqual(self.key.read_bytes(),value)

    def test_missing_existing_key_never_creates_a_replacement_for_data(self):
        existing = self.put("/opt/eclipse/kura/data/store.save",b"existing-ciphertext")
        with self.assertRaises(policy.Refused):
            self.store.prepare("upgrade")
        self.assertFalse(self.key.exists())
        self.assertEqual(existing.read_bytes(),b"existing-ciphertext")

    def test_existing_canonical_and_legacy_conflict_is_not_overwritten(self):
        self.store.prepare("install")
        before = self.key.read_bytes()
        self.legacy()
        with self.assertRaises(policy.Refused):
            self.store.prepare("upgrade")
        self.assertEqual(self.key.read_bytes(),before)

    def test_live_key_disagreement_refuses_before_key_publication(self):
        self.legacy()
        self.store.running_key = lambda: b"different-key-16"
        with self.assertRaises(policy.Refused):
            self.store.prepare("upgrade")
        self.assertFalse(self.key.exists())

    def test_symlinked_key_cannot_redirect_publication(self):
        target = self.put("/outside",b"outside-value",0o400)
        self.key.parent.mkdir(parents=True,mode=0o700)
        self.key.symlink_to(target)
        with self.assertRaises((policy.Refused,OSError)):
            self.store.prepare("install")
        self.assertEqual(target.read_bytes(),b"outside-value")

    def test_hardlinked_key_is_refused(self):
        self.store.prepare("install")
        os.link(self.key,self.root/"second-link")
        with self.assertRaises(policy.Refused):
            self.store.prepare("auto")

    def test_fifo_key_is_refused_without_waiting_for_a_writer(self):
        self.key.parent.mkdir(parents=True,mode=0o700)
        os.mkfifo(self.key,0o600)
        with self.assertRaises(policy.Refused):
            self.store.prepare("install")

    def test_symlinked_credential_ancestor_is_refused(self):
        outside = self.root/"outside-directory"
        outside.mkdir(mode=0o700)
        (self.root/"etc").symlink_to(outside)
        with self.assertRaises(policy.Refused):
            self.store.prepare("install")
        self.assertEqual(list(outside.iterdir()),[])

    def test_nonprivate_existing_key_is_refused_without_rewriting_it(self):
        self.store.prepare("install")
        value = self.key.read_bytes()
        self.key.chmod(0o644)
        with self.assertRaises(policy.Refused):
            self.store.prepare("auto")
        self.assertEqual(self.key.read_bytes(),value)

    def test_malformed_receipt_never_rotates_existing_key(self):
        self.store.prepare("install")
        before = self.key.read_bytes()
        self.store.path(policy.RECEIPT_PATH).write_text("[]")
        with self.assertRaises(policy.Refused):
            self.store.prepare("auto")
        self.assertEqual(self.key.read_bytes(),before)

    def test_custom_environment_file_requires_review_before_data_changes(self):
        unit = self.legacy()
        unit.write_text(unit.read_text()+"EnvironmentFile=/etc/custom-secret\n")
        snapshot = self.put("/opt/eclipse/kura/user/snapshots/snapshot_1.xml",b"ciphertext")
        with self.assertRaises(policy.Refused):
            self.store.prepare("upgrade")
        self.assertFalse(self.key.exists())
        self.assertEqual(snapshot.read_bytes(),b"ciphertext")

    def test_key_startup_dropin_requires_review(self):
        self.legacy()
        self.put("/etc/systemd/system/kura.service.d/secret.conf",
                 "[Service]\nEnvironment=KURA_CRYPTO_SECRET_KEY=another-key-1234\n",0o644)
        with self.assertRaises(policy.Refused):
            self.store.prepare("upgrade")
        self.assertFalse(self.key.exists())

    def test_networking_capability_dropin_is_not_a_key_override(self):
        self.legacy()
        self.put("/usr/lib/systemd/system/kura.service.d/kura-networking.conf",
                 "[Service]\nAmbientCapabilities=CAP_NET_ADMIN\n",0o644)
        self.store.prepare("upgrade")
        self.assertEqual(self.key.read_bytes(),b"0123456789abcdef")

    def test_published_keys_accept_only_the_vendor_networking_dependency(self):
        dependencies = ("[Unit]\nWants=NetworkManager.service ModemManager.service\n"
                        "After=NetworkManager.service ModemManager.service\n")
        vendor = self.put(policy.NETWORKING_DROPIN, dependencies, 0o644)
        self.store.path("/lib").symlink_to("usr/lib")
        self.store.dropins_safe(published=True)
        self.store.stable()
        vendor.write_text(dependencies + "[Service]\nAmbientCapabilities=cap_net_admin\n")
        with self.assertRaisesRegex(policy.Refused, "Unexpected Networking drop-in"):
            self.store.dropins_safe(published=True)
        vendor.write_text(dependencies)
        self.put("/etc/systemd/system/kura.service.d/kura-networking.conf", dependencies, 0o644)
        with self.assertRaisesRegex(policy.Refused, "Unexpected Main drop-in"):
            self.store.dropins_safe(published=True)
        self.store.path("/etc/systemd/system/kura.service.d/kura-networking.conf").unlink()
        vendor.chmod(0o666)
        with self.assertRaisesRegex(policy.Refused, "Unsafe key-policy file"):
            self.store.dropins_safe(published=True)

    def test_published_keys_accept_the_reviewed_firewall_ordered_networking_drop_in(self):
        # R291: the Networking successor also orders the legacy firewall launcher before Kura.
        dependencies = ("[Unit]\nWants=NetworkManager.service ModemManager.service firewall.service\n"
                        "After=NetworkManager.service ModemManager.service firewall.service\n")
        vendor = self.put(policy.NETWORKING_DROPIN, dependencies, 0o644)
        self.store.path("/lib").symlink_to("usr/lib")
        self.store.dropins_safe(published=True)
        self.store.stable()
        vendor.write_text(dependencies + "[Unit]\nWants=site.service\n")
        with self.assertRaisesRegex(policy.Refused, "Unexpected Networking drop-in"):
            self.store.dropins_safe(published=True)

    def test_retained_key_archive_can_recover_without_any_new_key(self):
        self.store.prepare("install")
        value = self.key.read_bytes()
        destination = self.store.path("/var/lib/kura-retained/encryption")
        self.store.archive(destination)
        self.key.rename(self.key.with_name("previous-key-retained"))
        self.store.path(policy.RECEIPT_PATH).rename(self.key.parent/"previous-receipt-retained")
        self.store.prepare("install")
        self.assertEqual(self.key.read_bytes(),value)
        self.assertEqual((destination/policy.CREDENTIAL).read_bytes(),value)

    def test_archive_conflict_keeps_both_original_key_values(self):
        self.store.prepare("install")
        before = self.key.read_bytes()
        destination = self.store.path("/var/lib/kura-retained/encryption")
        destination.mkdir(parents=True,mode=0o700)
        (destination/policy.CREDENTIAL).write_bytes(b"conflicting-key!")
        (destination/policy.CREDENTIAL).chmod(0o400)
        with self.assertRaises(policy.Refused):
            self.store.archive(destination)
        self.assertEqual(self.key.read_bytes(),before)
        self.assertEqual((destination/policy.CREDENTIAL).read_bytes(),b"conflicting-key!")

    def test_saved_unit_is_verified_without_reverting_credential_unit(self):
        legacy = self.legacy()
        saved = self.put("/opt/eclipse/.kura-preserve/systemd/kura.service",legacy.read_bytes(),0o600)
        self.store.prepare("upgrade")
        target = self.current_unit()
        original_target = target.read_bytes()
        self.store.verify_migration(saved,target)
        self.assertEqual(target.read_bytes(),original_target)
        self.assertNotIn(b"Environment=KURA_CRYPTO_SECRET_KEY",target.read_bytes())

    def test_removed_legacy_credential_source_can_use_the_admitted_unit_digest(self):
        source = self.put("/etc/legacy-key",bytes(range(32)),0o400)
        unit = self.legacy()
        unit.write_text(unit.read_text()+"LoadCredential=kura_encryption_key:/etc/legacy-key\n")
        saved = self.put("/opt/eclipse/.kura-preserve/systemd/kura.service",unit.read_bytes(),0o600)
        self.store.prepare("upgrade")
        source.rename(source.with_suffix(".retained"))
        target = self.current_unit()
        self.store.verify_migration(saved,target)
        self.assertEqual(self.key.read_bytes(),bytes(range(32)))

    def test_changed_unit_source_is_refused(self):
        unit = self.legacy()
        self.store.read(unit)
        unit.write_text(unit.read_text()+"# concurrent edit\n")
        with self.assertRaises(policy.Refused):
            self.store.stable()

    def test_loaded_credential_check_does_not_fall_back_to_environment_key(self):
        folder = self.root/"loaded"
        folder.mkdir(mode=0o700)
        key = folder/policy.CREDENTIAL
        env = dict(os.environ,CREDENTIALS_DIRECTORY=str(folder),
                   KURA_CRYPTO_SECRET_KEY="0123456789abcdef")
        def run():
            return subprocess.run([sys.executable,"-I",str(HELPER),"check-loaded"],
                                  env=env,capture_output=True,text=True)
        self.assertNotEqual(run().returncode,0)
        key.write_bytes(b"invalid")
        key.chmod(0o400)
        self.assertNotEqual(run().returncode,0)
        value = bytes(range(32))
        key.chmod(0o600)
        key.write_bytes(value)
        self.assertEqual(run().returncode,0)
        key.chmod(0o644)
        self.assertNotEqual(run().returncode,0)

    def test_projection_reservation_does_not_shadow_the_legacy_credential(self):
        projection = self.root / "projection"
        fallback = self.root / "fallback"
        fallback.mkdir()
        (fallback / policy.CREDENTIAL).write_bytes(bytes(range(32)))
        with patch.object(policy, "GENERATION_CREDENTIALS_DIRECTORY", str(projection)), \
                patch.object(policy, "FALLBACK_CREDENTIALS_DIRECTORY", str(fallback)), \
                patch.object(policy, "fallback_active", return_value=True), patch.dict(os.environ, CREDENTIALS_DIRECTORY=""):
            self.assertEqual(fallback, policy.loaded_credential_directory())
            with patch.object(Path, "lstat", return_value=SimpleNamespace(st_uid=0, st_gid=0, st_mode=0o40700)):
                self.assertEqual(fallback, policy.loaded_credential_directory())
                self.assertEqual(fallback, policy.loaded_credential_directory(allow_canonical=True))
            with patch.object(Path, "lstat", return_value=SimpleNamespace(st_uid=0, st_gid=0, st_mode=0o40710)):
                self.assertEqual(projection, policy.loaded_credential_directory())
            with patch.object(Path, "lstat", return_value=SimpleNamespace(st_uid=0, st_gid=0, st_mode=0o120700)):
                with self.assertRaisesRegex(policy.Refused, "Unsafe generation credential directory"):
                    policy.loaded_credential_directory(allow_canonical=True)

    def test_installer_fallback_refuses_an_unfinished_projection_with_generation_state(self):
        self.store.prepare("install")
        projection = self.root / "projection"
        projection.mkdir(mode=0o700)
        with patch.object(policy, "GENERATION_CREDENTIALS_DIRECTORY", str(projection)), \
                patch.object(policy, "Store", return_value=self.store), patch.object(policy.os, "geteuid", return_value=0), \
                patch.object(policy, "fallback_runtime_identity", return_value=(61721, 61721)), \
                patch.object(policy, "generation_projection_published", return_value=False), \
                patch.object(policy, "credential_probe", return_value="absent"), patch.object(policy, "publish_fallback_copy") as publish:
            self.assertEqual({"fallback": True}, policy.credential_fallback_setup())
            self.put(policy.GENERATION_RECEIPT_PATH, b"retained receipt")
            with self.assertRaisesRegex(policy.Refused, "projection has not completed"):
                policy.credential_fallback_setup()
            publish.assert_called_once()

class LoadedCredentialAclTests(unittest.TestCase):
    UID = 61721

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="kura-native-acl-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.key = self.folder/policy.CREDENTIAL
        self.key.write_bytes(bytes(range(32)))
        self.key.chmod(0o440)
        # Observed systemd 255 ACL: root owner, named service reader, empty
        # owning group/other entries. No key bytes are part of this fixture.
        self.entries = [(1,4,0xffffffff),(2,4,self.UID),(4,0,0xffffffff),
                        (16,4,0xffffffff),(32,0,0xffffffff)]
        self.original_fstat = os.fstat

    def run_check(self,entries=None,version=2,missing_acl=False,truncate=False,
                  privileged_capture=False,capture_uid=None,proof=False):
        raw = struct.pack("<I",version)+b"".join(struct.pack("<HHI",*entry)
            for entry in (self.entries if entries is None else entries))
        if truncate:
            raw = raw[:-1]
        def native_stat(fd):
            actual = self.original_fstat(fd)
            values = {name:getattr(actual,name) for name in
                ["st_mode","st_gid","st_nlink","st_size","st_dev","st_ino","st_mtime_ns","st_ctime_ns"]}
            return SimpleNamespace(st_uid=0,**values)
        with patch.dict(os.environ,CREDENTIALS_DIRECTORY=str(self.folder)), \
                patch.object(policy.os,"geteuid",return_value=0 if privileged_capture else self.UID), \
                patch.object(policy.os,"fstat",side_effect=native_stat), \
                patch.object(policy.os,"getxattr",return_value=raw,create=True,
                    side_effect=OSError("No ACL") if missing_acl else None):
            if proof:
                output=io.StringIO()
                with contextlib.redirect_stdout(output),contextlib.redirect_stderr(io.StringIO()):
                    result=policy.main(['loaded-credential-proof',policy.CREDENTIAL])
                if proof=='refused':
                    self.assertEqual(1,result);self.assertEqual('',output.getvalue());return
                self.assertEqual(0,result)
                values=output.getvalue().strip().split(':')
                self.assertEqual(12,len(values));self.assertEqual(['v1',policy.CREDENTIAL],values[:2])
                self.assertEqual('0',values[4])
                self.assertEqual(str(0o100440),values[6])
                self.assertEqual(hashlib.sha256(bytes(range(32))).hexdigest(),values[11])
                self.assertNotIn(bytes(range(32)).hex(),output.getvalue())
            elif privileged_capture:
                store=policy.Store(self.folder,owner=0)
                self.assertEqual(store.read(self.key,private=True,owners={0},loaded_for_uid=capture_uid),bytes(range(32)))
                store.stable()
            else:
                policy.check_loaded()

    def test_upgrade_capture_uses_the_actual_service_uid_and_revalidates_it(self):
        self.run_check(privileged_capture=True,capture_uid=self.UID)
        with self.assertRaises(policy.Refused):
            self.run_check(privileged_capture=True,capture_uid=self.UID+1)

    def test_canonical_private_reads_do_not_accept_service_delegation(self):
        with self.assertRaises(policy.Refused):
            self.run_check(privileged_capture=True)

    def test_native_systemd_acl_grants_only_the_service_user(self):
        self.run_check()

    def test_java_proof_is_readonly_available_to_the_service_uid_and_contains_no_key(self):
        self.run_check(proof=True)
        self.run_check(proof='refused',missing_acl=True)

    def test_plain_group_readable_key_is_still_refused(self):
        with self.assertRaises(policy.Refused):
            self.run_check(missing_acl=True)

    def test_additional_acl_reader_is_refused(self):
        with self.assertRaises(policy.Refused):
            self.run_check(entries=self.entries[:2]+[(2,4,self.UID+1)]+self.entries[2:])

    def test_owning_group_access_is_refused(self):
        entries=list(self.entries)
        entries[2]=(4,4,0xffffffff)
        with self.assertRaises(policy.Refused):
            self.run_check(entries=entries)

    def test_acl_for_another_service_uid_is_refused(self):
        entries=list(self.entries)
        entries[1]=(2,4,self.UID+1)
        with self.assertRaises(policy.Refused):
            self.run_check(entries=entries)

    def test_malformed_or_writable_acl_is_refused(self):
        writable=list(self.entries)
        writable[3]=(16,6,0xffffffff)
        public=list(self.entries)
        public[4]=(32,4,0xffffffff)
        for options in [dict(version=1),dict(truncate=True),
                        dict(entries=writable),dict(entries=public)]:
            with self.subTest(options=options),self.assertRaises(policy.Refused):
                self.run_check(**options)

if __name__=="__main__":
    unittest.main()

