"""Arthur pilot contracts with synthetic stores and a synthetic trusted host."""
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "login"))

from arthur_login import ArthurLogin, RegisteredLogin, VerifiedLoginReceipt, VerifiedLoginReply
from family_login_check import LoginRecord
from family_login_store import GitHubConnectorLoginFile, LoginStoreError

START = datetime(2026, 12, 2, 4, 52, 1, tzinfo=timezone.utc)
EMPTY = "Key \n起始時間 \n結束時間 \nStatus 未啟用\n"


class TestFile:
    def __init__(self, path, default):
        self.path = path
        self.default = default
        self.interrupt = False

    def read(self, household=None):
        if household is not None and household != "Arthur":
            raise AssertionError("wrong household")
        if not self.path.exists():
            return self.default, "0"
        data = json.loads(self.path.read_text())
        return data["text"], data["version"]

    def replace(self, version, markdown):
        if self.interrupt:
            raise OSError("synthetic interruption")
        if self.read()[1] != version:
            return False
        self.path.write_text(json.dumps({"text": markdown, "version": str(int(version) + 1)}))
        return True

    def compare_and_set(self, household, version, markdown):
        assert household == "Arthur"
        return self.replace(version, markdown)


def encode_receipt(receipt):
    return {**asdict(receipt), "expires_at": receipt.expires_at.isoformat()}


def decode_receipt(data):
    return VerifiedLoginReceipt(
        data["conversation_id"], data["key"], data["client_id"], datetime.fromisoformat(data["expires_at"])
    )


class TestConversation:
    def __init__(self, folder, conversation_id, inherited=None):
        self.folder = folder
        self.conversation_id = conversation_id
        self.inherited = inherited
        self.pasted_text = ""

    def current_conversation_id(self):
        return self.conversation_id

    def record_pending_sync(self, registered):
        path = self.folder / (self.conversation_id + "-pending.json")
        path.write_text(json.dumps({
            "receipt": encode_receipt(registered.receipt),
            "markdown": registered.markdown,
        }))

    def read_pending_sync(self):
        path = self.folder / (self.conversation_id + "-pending.json")
        if not path.exists():
            return None
        data = json.loads(path.read_text())
        return RegisteredLogin(decode_receipt(data["receipt"]), data["markdown"])

    def record_verified_login(self, reply):
        path = self.folder / (self.conversation_id + "-receipt.json")
        path.write_text(json.dumps({
            "receipt": encode_receipt(reply.receipt),
            "message": reply.message,
        }))

    def read_verified_login(self):
        path = self.folder / ((self.inherited or self.conversation_id) + "-receipt.json")
        if not path.exists():
            return None
        data = json.loads(path.read_text())
        return VerifiedLoginReply(decode_receipt(data["receipt"]), data["message"])


class Pilot:
    def __init__(self, path):
        self.root = path
        self.now = START
        self.verified = 0
        self.github = TestFile(path / "synthetic-github.json", EMPTY)
        self.space = TestFile(path / "synthetic-space.json", None)

    def verify(self, password):
        self.verified += 1
        if password != "fixture-only":
            raise PermissionError("invalid password")
        return self.now

    def copy(self, markdown):
        workspace = self.root / "workspace"
        workspace.mkdir(exist_ok=True)
        path = workspace / "AR.github-login.md"
        path.write_bytes(markdown.encode("utf-8"))
        return path.read_bytes().decode("utf-8")

    def flow(self, chat_id="original", inherited=None, with_space=True):
        return ArthurLogin(
            client_id="fixture-client",
            verify_password=self.verify,
            github=self.github,
            space=self.space if with_space else None,
            conversation=TestConversation(self.root, chat_id, inherited),
            save_workspace_copy=self.copy,
            clock=lambda: self.now,
        )

    def login(self, chat_id="original"):
        flow = self.flow(chat_id)
        pending = flow.prepare_login("fixture-only")
        registered = flow.register_login(pending)
        return flow, registered, flow.finish_login(registered)


class ArthurLoginTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pilot = Pilot(self.root)

    def test_password_is_checked_once_and_three_copies_agree(self):
        flow = self.pilot.flow()
        with self.assertRaises(PermissionError):
            flow.prepare_login("incorrect")
        self.assertEqual(self.pilot.github.read()[0], EMPTY)
        self.assertIsNone(self.pilot.space.read()[0])
        _, registered, result = self.pilot.login()
        self.assertEqual(self.pilot.verified, 2)
        self.assertEqual(result.message.split("\n\n"), [
            "🌿 Arthur，登入成功！",
            "已完成本人驗密、24 小時登記及登入證明讀回確認。 ✅",
            "本次登入編號：Arthur20261202125201",
            "有效至 **2026 年 12 月 3 日 12:52:01（台灣時間）**。",
            "☰ **Menu**：輸入「Menu」展開功能選單。",
            "💡 **操作小幫手**：輸入「操作小幫手」查看使用指南。",
        ])
        self.assertEqual(registered.receipt.expires_at, START + timedelta(hours=24))
        self.assertEqual(self.pilot.github.read()[0], registered.markdown)
        self.assertEqual(self.pilot.space.read()[0], registered.markdown)
        self.assertEqual((self.root / "workspace" / "AR.github-login.md").read_text(), registered.markdown)
        self.assertEqual(flow.conversation.read_verified_login(), VerifiedLoginReply(registered.receipt, result.message))

    def test_fresh_python_process_resumes_original_and_preserves_expiry(self):
        _, registered, _ = self.pilot.login()
        shutil.rmtree(self.root / "workspace")
        run = subprocess.run(
            [sys.executable, __file__, "--fresh", str(self.root)],
            check=True, capture_output=True, text=True
        )
        output = json.loads(run.stdout)
        self.assertEqual(output, {
            "status": "MENU12_AUTHORIZED", "account": "AR",
            "expires_at": registered.receipt.expires_at.isoformat(), "password_calls": 0,
        })
        self.assertFalse((self.root / "workspace").exists())

    def test_new_chat_supersedes_old_and_old_logout_cannot_change_new(self):
        old, _, _ = self.pilot.login()
        self.pilot.now += timedelta(seconds=1)
        new, reg_new, result = self.pilot.login("new")
        self.assertEqual(result.status, "LOGIN_CONFIRMED")
        self.assertEqual(old.resume().status, "GITHUB_REGISTRATION_CHANGED")
        self.assertEqual(old.logout().status, "GITHUB_REGISTRATION_CHANGED")
        self.assertEqual(new.resume().status, "MENU12_AUTHORIZED")
        self.assertEqual(self.pilot.github.read()[0], reg_new.markdown)
        self.assertEqual(self.pilot.space.read()[0], reg_new.markdown)

    def test_same_second_registrations_have_one_winner(self):
        first = self.pilot.flow()
        second = self.pilot.flow("second")
        first_attempt = first.prepare_login("fixture-only")
        second_attempt = second.prepare_login("fixture-only")
        reg = first.register_login(first_attempt)
        with self.assertRaisesRegex(RuntimeError, "REGISTRATION_CONFLICT"):
            second.register_login(second_attempt)
        with self.assertRaisesRegex(RuntimeError, "ALREADY_USED"):
            second.prepare_login("fixture-only")
        self.assertIsNone(second.conversation.read_verified_login())
        self.assertEqual(first.finish_login(reg).status, "LOGIN_CONFIRMED")

    def test_paste_quote_and_inherited_assistant_receipt_do_not_authorize(self):
        _, reg, result = self.pilot.login()
        pasted = self.pilot.flow("pasted")
        pasted.conversation.pasted_text = reg.receipt.key
        quoted = self.pilot.flow("quoted")
        quoted.conversation.pasted_text = "\n".join("> " + line for line in result.message.splitlines())
        fork = self.pilot.flow("fork", inherited="original")
        for flow in (pasted, quoted, fork):
            with self.subTest(conversation=flow.conversation.conversation_id):
                self.assertEqual(flow.resume().status, "ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")
                self.assertEqual(flow.logout().status, "ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")

    def test_visible_number_must_be_unique_and_match_verified_reply_key(self):
        flow, reg, result = self.pilot.login()
        label = "本次登入編號："
        visible_line = label + reg.receipt.key
        cases = {
            "full text without provenance": result.message,
            "changed number": VerifiedLoginReply(reg.receipt, result.message.replace(
                visible_line, label + "Arthur20261202125202")),
            "missing line": VerifiedLoginReply(reg.receipt, result.message.replace(visible_line, "")),
            "ambiguous duplicate": VerifiedLoginReply(reg.receipt, result.message + "\n\n" + visible_line),
        }
        for name, reply in cases.items():
            with (
                self.subTest(name=name),
                patch.object(flow.conversation, "read_verified_login", return_value=reply),
                patch.object(self.pilot.github, "read", side_effect=AssertionError("unexpected GitHub read")),
                patch.object(self.pilot.space, "read", side_effect=AssertionError("unexpected Space read")),
            ):
                outcome = flow.authorize_work()
                self.assertEqual(outcome.status, "ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")
                self.assertIsNone(outcome.auth)

    def test_space_copy_can_resume_same_operation_in_a_fresh_flow(self):
        flow = self.pilot.flow()
        reg = flow.register_login(flow.prepare_login("fixture-only"))
        self.pilot.space.interrupt = True
        interrupted = flow.finish_login(reg)
        self.assertEqual(interrupted.status, "SPACE_COPY_PENDING")
        self.assertIsNone(interrupted.message)
        self.assertIsNone(flow.conversation.read_verified_login())
        self.assertEqual(self.pilot.github.read(), (reg.markdown, "1"))
        self.pilot.space.interrupt = False
        next_flow = Pilot(self.root).flow()
        result = next_flow.retry_sync()
        self.assertEqual(result.status, "LOGIN_CONFIRMED")
        self.assertEqual(next_flow.conversation.read_verified_login(), VerifiedLoginReply(reg.receipt, result.message))
        self.assertEqual(self.pilot.github.read(), (reg.markdown, "1"))
        self.assertEqual(self.pilot.space.read()[0], reg.markdown)
        self.assertEqual(self.pilot.verified, 1)

    def test_stale_pending_copy_does_not_overwrite_new_space(self):
        flow = self.pilot.flow()
        reg = flow.register_login(flow.prepare_login("fixture-only"))
        self.pilot.now += timedelta(seconds=1)
        _, newer, _ = self.pilot.login("new")
        self.assertEqual(flow.finish_login(reg).status, "GITHUB_REGISTRATION_CHANGED")
        self.assertEqual(self.pilot.space.read()[0], newer.markdown)

    def test_mismatched_copies_stop_without_menu_authorization(self):
        flow, reg, _ = self.pilot.login()
        self.pilot.space.replace("1", reg.markdown.replace("\n", "\r\n"))
        result = flow.resume()
        self.assertEqual(result.status, "SPACE_COPY_MISMATCH")
        self.assertIsNone(result.auth)

    def test_expires_at_original_second_and_synchronizes(self):
        flow, reg, _ = self.pilot.login()
        self.pilot.now = reg.receipt.expires_at - timedelta(seconds=1)
        self.assertEqual(flow.resume().status, "MENU12_AUTHORIZED")
        self.pilot.now = reg.receipt.expires_at
        self.assertEqual(flow.resume().status, "逾時")
        self.assertEqual(self.pilot.github.read()[0], reg.markdown.replace("Status 登入", "Status 逾時"))
        self.assertEqual(self.pilot.space.read()[0], self.pilot.github.read()[0])

    def test_logout_sync_retry_uses_same_key_and_no_extra_github_write(self):
        flow, reg, _ = self.pilot.login()
        self.pilot.space.interrupt = True
        self.assertEqual(flow.logout().status, "SPACE_COPY_PENDING")
        closed = reg.markdown.replace("Status 登入", "Status 登出")
        self.assertEqual(self.pilot.github.read(), (closed, "2"))
        self.pilot.space.interrupt = False
        self.assertEqual(flow.logout().status, "登出")
        self.assertEqual(self.pilot.github.read(), (closed, "2"))
        self.assertEqual(self.pilot.space.read()[0], closed)
        self.assertEqual(flow.resume().status, "LOGIN_INACTIVE")

    def test_expiry_sync_can_be_retried_by_the_original_menu_request(self):
        flow, reg, _ = self.pilot.login()
        self.pilot.now = reg.receipt.expires_at
        self.pilot.space.interrupt = True
        self.assertEqual(flow.resume().status, "SPACE_COPY_PENDING")
        self.pilot.space.interrupt = False
        retry = flow.resume()
        self.assertEqual(retry.status, "LOGIN_INACTIVE")
        self.assertIsNone(retry.auth)
        self.assertEqual(self.pilot.github.read()[1], "2")
        self.assertEqual(self.pilot.space.read()[0], self.pilot.github.read()[0])

    def test_missing_space_stops_before_password_or_write(self):
        with self.assertRaisesRegex(RuntimeError, "DESTINATION_OR_CONTEXT_UNVERIFIED"):
            self.pilot.flow(with_space=False).prepare_login("fixture-only")
        self.assertEqual(self.pilot.verified, 0)
        self.assertEqual(self.pilot.github.read()[0], EMPTY)

    def test_existing_numeric_format_and_other_houses_are_preserved(self):
        legacy = LoginRecord.from_verified_at(START)
        self.assertEqual(legacy.key, "20261202125201")
        self.assertEqual(len(legacy.start), 12)
        self.assertEqual(LoginRecord.parse(legacy.render()), legacy)
        new = LoginRecord.from_verified_at(START, household="Arthur")
        with self.assertRaises(LoginStoreError):
            GitHubConnectorLoginFile("Joseph", link_id="fixture").prepare_update(
                {"encoding": "utf-8", "content": EMPTY, "sha": "0"},
                version="0", markdown=new.render(),
            )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fresh"]:
        pilot = Pilot(Path(sys.argv[2]))
        value = pilot.flow().resume()
        print(json.dumps({
            "status": value.status, "account": value.auth.require_login(),
            "expires_at": value.auth.expires_at.isoformat(), "password_calls": pilot.verified,
        }))
    else:
        unittest.main(verbosity=2)
