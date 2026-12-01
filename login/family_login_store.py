"""Read and conditionally update the four family login files on GitHub."""

import base64
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from family_login_check import LoginRecord


_FILES = {
    "Arthur": "Arthur登入檔.md",
    "Joseph": "Joseph登入檔.md",
    "MOU": "MOU登入檔.md",
    "Lilian": "Lilian登入檔.md",
}
_CONTENTS = (
    "https://api.github.com/repos/a23882005/"
    "livingwaterai-family-login-public/contents/login/"
)
_BRANCH = "main"


class LoginStoreError(RuntimeError):
    """GitHub could not confirm the operation."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubLoginStore:
    """Implements LoginStore for the public login directory.

    Give the trusted runtime a token with Contents write access to this repo
    via FAMILY_LOGIN_GITHUB_TOKEN. Reading the public files requires no token.
    The caller is responsible for verifying the person and their conversation
    before requesting a change.
    """

    def __init__(self):
        self._token = os.environ.get("FAMILY_LOGIN_GITHUB_TOKEN", "").strip()
        self._opener = build_opener(_NoRedirect())

    def _request(self, url, *, payload=None):
        headers = {
            "Accept": "application/vnd.github+json",
            "Cache-Control": "no-cache",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        method = "GET"
        data = None
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if payload is not None:
            method = "PUT"
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        request = Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=15) as response:
                return json.load(response)
        except HTTPError:
            raise
        except (URLError, OSError, ValueError):
            raise LoginStoreError(f"GitHub {method} 未能確認結果") from None

    @staticmethod
    def _url(household):
        if household not in _FILES:
            raise ValueError("戶別不符")
        return _CONTENTS + quote(_FILES[household], safe="")

    def read(self, household):
        url = f"{self._url(household)}?{urlencode({'ref': _BRANCH})}"
        try:
            file = self._request(url)
        except HTTPError as error:
            raise LoginStoreError(f"GitHub 讀取登入檔失敗（HTTP {error.code}）") from None
        try:
            sha = file["sha"]
            if file["type"] != "file" or file["encoding"] != "base64":
                raise ValueError("登入檔類型不符")
            if not re.fullmatch(r"[0-9a-f]{40}", sha):
                raise ValueError("登入檔版本不符")
            encoded = "".join(file["content"].splitlines())
            markdown = base64.b64decode(encoded, validate=True).decode("utf-8")
            LoginRecord.parse(markdown)
        except (AttributeError, KeyError, TypeError, ValueError):
            raise LoginStoreError("GitHub 回傳的登入檔或版本不符") from None
        return markdown, sha

    def compare_and_set(self, household, version, markdown):
        url = self._url(household)
        record = LoginRecord.parse(markdown)
        if not self._token:
            raise LoginStoreError("未設定 GitHub 登入庫寫入憑證")
        previous, current_version = self.read(household)
        if current_version != version:
            return False
        newline = "\r\n" if "\r\n" in previous else "\n"
        lines = record.render().splitlines()
        updated = newline.join(lines)
        if previous.endswith("\n"):
            updated += newline
        if updated == previous:
            return True
        payload = {
            "message": f"Update {household} login status",
            "content": base64.b64encode(updated.encode("utf-8")).decode("ascii"),
            "sha": version,
            "branch": _BRANCH,
        }
        try:
            result = self._request(url, payload=payload)
        except HTTPError as error:
            if error.code in (409, 422) and self.read(household)[1] != version:
                return False
            raise LoginStoreError(f"GitHub 寫入登入檔失敗（HTTP {error.code}）") from None
        except LoginStoreError:
            observed, _ = self.read(household)
            if observed == updated:
                return True
            raise
        observed, observed_version = self.read(household)
        try:
            written_version = result["content"]["sha"]
        except (KeyError, TypeError):
            raise LoginStoreError("GitHub 未回傳寫入版本") from None
        if observed != updated or observed_version != written_version:
            raise LoginStoreError("GitHub 寫入後讀回不一致")
        return True
