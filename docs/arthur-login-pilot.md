# Arthur 登入續接施工回件

## 目前進度

Arthur 的可見登入編號、GitHub 登記、私有工作區與 Space 逐字同步、原對話續接已在隔離環境接通。Arthur 正式 Instructions、Sources、登入檔及其餘三戶保留現行版本。正式切換待兩項來源確認。

- Arthur 專用私有 Space，以及 `Arthur登入檔對話副本.md` 的正式位置與檔案權限。程式需要取得原文與版本，以及帶原版本寫入的方式。
- ChatGPT 正式入口在新執行環境取得平台核實的目前對話身分，並讀回本對話先前已驗密、已確認登記的回件。平台讀回來源必須標明回件原本由哪個對話的登入流程寫出。

## 程式與流程

- `login/family_login_check.py` 支援 Arthur 的新 Key 及秒級起訖時間。歷史數字 Key 和其他三戶的原格式沿用。
- `login/family_login_store.py` 使用 GitHub 提供的版本條件寫入，以四欄原文做寫後核對。
- `login/arthur_login.py` 接既有本人驗密函式與受信任的 GitHub、Arthur Space、原對話回件、私有工作區。驗密通過後從當次台灣時間產生 Key，固定原到期時間。若同一秒有兩次驗密，只允許其中一筆提交，其餘收到衝突。Space 中斷從原對話已確認的 GitHub 登記補存，沿用原 Key 和起訖時間。
- 可見回覆使用「登入成功｜本次登入編號 ArthurYYYYMMDDHHMMSS」。原對話續接使用平台核實的回件來源，核對 GitHub 與 Space，再把當則授權交給現行選單 12。
- 登出及逾時以原對話的 Key 和 GitHub 當下版本提交。兩處同步完成後回覆狀態。若原登記已被替換，舊對話停在登記核對。

## 驗證

執行 `python tests/test_arthur_login.py`。13 項測試使用隔離資料及測試回件來源，涵蓋原 Key 與 24 小時期限、重開程序、同秒衝突、切換後舊對話拒絕、貼上或分支回件拒絕、Space 中斷補存、登出與逾時。

另以現行本人驗密函式及現行選單 12（LivingWaterAI `795e1df9`）實際執行一條整合。以合成帳號驗密一次，移除原工作區，另開 Python 程序從測試回件續接，取得 `REVIEW_TARGET_READY`、`LONG_TERM` 第 4 版、1 筆，且期限與合成帳本前後一致。正式 Arthur 帳本讀回留待 T42 真人驗收。
