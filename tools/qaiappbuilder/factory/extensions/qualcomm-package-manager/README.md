# Qualcomm Package Manager

A built-in extension (source in `factory/extensions/qualcomm-package-manager/`). It lets the
assistant look things up in **Qualcomm Software Center (QSC)** through the QSC Public API:
change requests (CRs), builds, releases, Diff packages, tools and licenses. It can also
**prepare** adding CRs to a request or creating a Standard Request, but it only **submits**
when you click a button.

It is a port of the external `qpm-skill`, rebuilt around what an extension offers: the API key
lives in the app's secret store, requests use the app's proxy and TLS setting, the write is
confirmed by a button instead of a typed code, and everything stays in one process.

## Before you use it

Select the extension and click **Get started** under the chat box: a dialog with these steps, a
box to save the key, and the things you can ask. Clicking one of those examples closes the dialog
and sends it to the chat. The text is fixed; the model is not involved.

```
[1 Get a key on the QSC site] -> [2 Save it in the dialog] -> [3 Click an example or ask]
```

1. **Get your own API key** on the Qualcomm Software Center site (official steps:
   <https://api-docs.qualcomm.com/qualcomm-software-center/getting-started>):
   log in with your Qualcomm account, click your username > **Settings** > **API Keys** tab >
   **Generate**, then copy the key. A new key replaces the old one; a key expires after 6 months.
2. **Save it**: paste the key into the dialog's box and click **Save**. It is stored encrypted
   and is never shown again (the same field is on the extension card's Settings). Optionally set
   **QSC user ID** on the card's Settings (needed only to list your own Standard Requests).
3. **Ask**, or click an example in the dialog.

Buttons under the chat box: **Get started**, and **Confirm QSC write** / **Cancel QSC write**
(only meaningful after the assistant prepared a write).

The dialog is `web/index.js`. It talks to two routes of this extension: `GET status` (is a key
saved? never the key) and `POST key` (save it).

Your account must be entitled to the QSC API. A `401`/`403` is an access problem, not proof that
an ID is wrong. The extension talks only to `https://api.qualcomm.com`.

## What it can do

| Ask for | Tool | Notes |
|---|---|---|
| CRs of an ST, CR details, builds of an ST, download links | `qpm_query` | read only |
| Your own Standard Requests, per-CR delivery status of one | `qpm_query` | read only |
| Find a tool, check a feature license | `qpm_query` | read only |
| Is a CR already fixed in a build, CR differences between two builds, known issues | `qpm_query` | start a background job and return a `job_id`; ask again later (`check_job`) |
| Were CRs released with an ST, can a Diff be downloaded | `qpm_query` | read only |
| Download a Diff package to a folder | `qpm_download_diff` | writes files; needs an absolute folder you named |
| Add CRs to a request / create a Standard Request | `qpm_prepare_write` | **prepares only** |

## Writes: prepare, then your click

Adding CRs and creating a Standard Request change data in QSC. The assistant can only
*prepare* them. There is **no tool that confirms**.

1. The assistant calls `qpm_prepare_write`. It needs a baseline build, and every CR must be
   `Not Fixed` there. `Fixed` CRs are left out; `NotApplicable`, `Queued`, missing or unknown
   results stop the operation. This check cannot be skipped.
2. It shows you the complete summary.
3. Click **Confirm QSC write** (or **Cancel QSC write**) under the input box.

Guarantees, each covered by a test:

* the code is valid for 5 minutes;
* it belongs to the conversation that prepared it: another chat tab cannot use it;
* it runs at most once: a second click, or a click while it is still running, is refused;
* if two writes are waiting in one conversation, nothing runs until you cancel one;
* a failed or timed-out write is **never retried automatically**. The outcome is unknown until
  you check QSC.

A successful reply from QSC is not proof the data was saved. After adding CRs the extension
reads QSC back; a CR that does not appear yet is reported as *not yet verified*, not as failed.

## What it cannot do

* Create a new CR (CRs are created by Qualcomm; you can only request existing ones).
* Ship or publish a release, or approve one.
* Show failed builds, their logs or reasons (QSC release lists contain successful builds only).
* Reach support **Cases**: use the Qualcomm Case tooling for those.
* Trigger Diff generation: if a Diff is not generated yet, do that on the QPM web page.

## Logs

Records go to the app log (`<data dir>/logs/backend.log`) like every extension's. The app's log
format does not print the logger name, so the host starts **every message with `[qualcomm-package-manager]`**:
filter for that text. Only the method, the path and the status code are logged. The API key, the
proxy URL, request bodies, response bodies and pre-signed download links are never logged.

## Data it keeps

`<data dir>/extensions-data/qualcomm-package-manager/ledger.db`: the verdicts of "is this CR in
that build" so a later question can be compared with an earlier answer. It is deleted when you
remove the extension with *delete data* ticked.

## Layout

```
extension.json          manifest: 3 tools, 2 buttons, settings, prompt
prompts/active.md       rules the model follows in this mode
web/index.js            the Get started dialog (front end, fixed text)
qpm_ext/__init__.py     activate(): tools, the two buttons, the two routes; which door each intent may use
qpm_ext/dispatcher.py   intent -> skill routing, and the four doors (read/download/prepare/confirm)
qpm_ext/confirm_gate.py the two-stage write gate
qpm_ext/qsc_client.py   QSC HTTP client (retries, paging)
qpm_ext/net.py          the only place that opens a connection (app proxy, TLS, https only)
qpm_ext/config.py       what the app injects: key, user id, timeout, proxy, TLS, data dir
qpm_ext/skills/         one module per kind of lookup
```

## Not verified

The tests use a fake QSC. **No request has been sent to the real QSC API from this port**, so the
endpoints, field names and the observed behaviours noted in the code (for example that the CR
search endpoint has answered `500` for some accounts) come from the original `qpm-skill` and are
unconfirmed here. Try the read-only lookups with a real key before relying on a write.

## Tests

`tests/unit/factory/test_qualcomm_package_manager_extension.py` loads the extension through the
real `UserExtensionHost` and checks the properties above (which door each tool may reach, the
confirmation rules, live key / proxy / TLS, https only, log content, unload).
