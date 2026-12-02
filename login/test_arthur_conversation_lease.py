from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from arthur_conversation_lease import (
    LoginRecord,
    OriginalLoginReply,
    Snapshot,
    authorize,
    complete_login,
    prepare_login,
    prepare_logout,
    prompt_to_login,
)


class ArthurMenuLoginTest(unittest.TestCase):
    current_id = "test-original-conversation"
    old_key = "Arthur20990101000000"
    active_key = "Arthur20990101000001"
    header = "登入成功｜本次登入編號："

    def reply(self, key, conversation_id=None):
        return OriginalLoginReply(conversation_id or self.current_id, f"{self.header}\n{key}")

    def login(self, replies, status="登入", current_id=current_id):
        snapshot = Snapshot("test-blob", LoginRecord(self.active_key, status))
        return authorize(replies, current_id, snapshot, client_id="test-client")

    def test_only_the_most_recent_original_reply_is_used(self):
        result = self.login([self.reply(self.old_key), self.reply(self.active_key)])
        self.assertEqual(result.require_login(), "AR")
        self.assertEqual(result.client_id, "test-client")

    def test_latest_mismatch_does_not_retry_an_earlier_matching_reply(self):
        with self.assertRaisesRegex(PermissionError, "LOGIN_RECEIPT_MISMATCH"):
            self.login([self.reply(self.active_key), self.reply(self.old_key)])

    def test_malformed_latest_reply_does_not_retry_an_earlier_matching_reply(self):
        with self.assertRaisesRegex(ValueError, "LOGIN_RECEIPT_FORMAT"):
            self.login([self.reply(self.active_key), self.reply("invalid-number")])

    def test_user_text_and_other_conversations_are_not_original_replies(self):
        pasted = f"{self.header}\n{self.active_key}"
        inherited = self.reply(self.active_key, conversation_id="test-other-conversation")
        with self.assertRaisesRegex(PermissionError, "ORIGINAL_LOGIN_REPLY_MISSING"):
            self.login([pasted, inherited])

    def test_missing_platform_origin_is_distinct_from_missing_reply(self):
        with self.assertRaisesRegex(PermissionError, "CONVERSATION_SOURCE_UNAVAILABLE"):
            self.login(None)

    def test_logged_out_registration_is_rejected(self):
        with self.assertRaisesRegex(PermissionError, "CONVERSATION_NO_LONGER_ACTIVE"):
            self.login([self.reply(self.active_key)], status="登出")

    def test_new_process_uses_only_verified_reply_and_github_snapshot(self):
        module_dir = str(Path(__file__).resolve().parent)
        code = """
import sys
sys.path.insert(0, sys.argv[1])
from arthur_conversation_lease import LoginRecord, OriginalLoginReply, Snapshot, authorize
conversation, content, key = sys.argv[2:]
reply = OriginalLoginReply(conversation, content)
snapshot = Snapshot("test-blob", LoginRecord(key, "登入"))
print(authorize([reply], conversation, snapshot, client_id="test-client").require_login())
"""
        with TemporaryDirectory() as workdir:
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    code,
                    module_dir,
                    self.current_id,
                    self.reply(self.active_key).text,
                    self.active_key,
                ],
                cwd=workdir,
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(list(Path(workdir).iterdir()), [])
        self.assertEqual(result.stdout.strip(), "AR")

    def test_login_completion_returns_original_receipt_after_github_readback(self):
        previous = Snapshot("before", LoginRecord(self.old_key, "登出"))
        prompt = prompt_to_login(self.current_id, previous)
        change = prepare_login(
            prompt,
            self.current_id,
            previous,
            confirmed=True,
            now=datetime(2099, 1, 2, tzinfo=timezone.utc),
        )
        actual = Snapshot("after", change.record)
        self.assertEqual(
            complete_login(change, actual, self.current_id),
            f"{self.header}\n{change.record.key}",
        )

    def test_logout_only_changes_status_of_the_matching_registration(self):
        snapshot = Snapshot("test-blob", LoginRecord(self.active_key, "登入"))
        change = prepare_logout(
            [self.reply(self.active_key)],
            self.current_id,
            snapshot,
            client_id="test-client",
        )
        self.assertEqual(change.version, snapshot.version)
        self.assertEqual(change.record, LoginRecord(self.active_key, "登出"))


if __name__ == "__main__":
    unittest.main()
