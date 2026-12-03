from datetime import datetime, timezone
import unittest

import arthur_conversation_lease as lease


class ArthurContinuationTest(unittest.TestCase):
    key = "Arthur20990101000001"
    older_key = "Arthur20990101000000"

    def receipt(self, key):
        return f"登入成功｜本次登入編號：\n{key}"

    def snapshot(self, key=None, status="登入", version="test-blob"):
        return lease.Snapshot(version, lease.LoginRecord(key or self.key, status))

    def test_matching_continuation_returns_no_private_authority(self):
        payload = {
            "sha": "test-blob",
            "encoding": "utf-8",
            "content": self.snapshot().record.markdown(),
        }
        snapshot = lease.Snapshot.from_github(payload)
        self.assertIsNone(lease.check_continuation(self.receipt(self.key), snapshot))
        self.assertFalse(hasattr(lease, "MenuAuthorization"))
        self.assertFalse(hasattr(lease, "authorize"))

    def test_mismatched_latest_reply_stops(self):
        with self.assertRaisesRegex(PermissionError, "LOGIN_RECEIPT_MISMATCH"):
            lease.check_continuation(self.receipt(self.older_key), self.snapshot())

    def test_logged_out_state_stops(self):
        with self.assertRaisesRegex(PermissionError, "CONVERSATION_NO_LONGER_ACTIVE"):
            lease.check_continuation(self.receipt(self.key), self.snapshot(status="登出"))

    def test_missing_reply_stops(self):
        with self.assertRaisesRegex(PermissionError, "ORIGINAL_LOGIN_REPLY_MISSING"):
            lease.check_continuation(None, self.snapshot())

    def test_malformed_reply_stops(self):
        with self.assertRaisesRegex(ValueError, "LOGIN_RECEIPT_FORMAT"):
            lease.check_continuation("> " + self.receipt(self.key), self.snapshot())

    def test_login_receipt_requires_matching_github_readback(self):
        previous = self.snapshot(self.older_key, status="登出")
        now = datetime(2099, 1, 2, tzinfo=timezone.utc)
        change = lease.prepare_login(
            lease.prompt_to_login(previous), previous, confirmed=True, now=now
        )
        actual = lease.Snapshot("after", change.record)
        self.assertEqual(lease.complete_login(change, actual), self.receipt(change.record.key))
        with self.assertRaisesRegex(ValueError, "GITHUB_READBACK_MISMATCH"):
            lease.complete_login(change, previous)

    def test_new_registration_requires_confirmation_and_current_snapshot(self):
        before = self.snapshot(self.older_key, status="登出")
        prompt = lease.prompt_to_login(before)
        now = datetime(2099, 1, 2, tzinfo=timezone.utc)
        self.assertIsNone(lease.prepare_login(prompt, before, confirmed=False, now=now))
        with self.assertRaisesRegex(PermissionError, "SELECTION_CHANGED"):
            lease.prepare_login(prompt, self.snapshot(), confirmed=True, now=now)

    def test_logout_keeps_key_and_uses_compare_and_swap_version(self):
        snapshot = self.snapshot()
        change = lease.prepare_logout(self.receipt(self.key), snapshot)
        self.assertEqual(change.version, snapshot.version)
        self.assertEqual(change.record, lease.LoginRecord(self.key, "登出"))
        with self.assertRaisesRegex(PermissionError, "LOGIN_RECEIPT_MISMATCH"):
            lease.prepare_logout(self.receipt(self.older_key), snapshot)


if __name__ == "__main__":
    unittest.main()
