from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from arthur_conversation_lease import (
    Connection,
    LoginRecord,
    OriginalLoginReply,
    Snapshot,
    authorize,
    authorize_private_connection,
)


class ArthurMenu12Test(unittest.TestCase):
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

    def test_other_menu_path_still_authorizes_with_existing_private_evidence(self):
        connection = Connection(self.current_id, self.active_key)
        snapshot = Snapshot("test-blob", LoginRecord(self.active_key, "登入"))
        result = authorize_private_connection(
            connection,
            self.current_id,
            self.reply(self.active_key).text,
            snapshot,
            client_id="test-client",
        )
        self.assertEqual(result.require_login(), "AR")


if __name__ == "__main__":
    unittest.main()
