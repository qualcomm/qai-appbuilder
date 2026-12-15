# Qualcomm Package Manager

A built-in extension (source in `factory/extensions/qualcomm-package-manager/`). It lets the
assistant look things up in **Qualcomm Software Center (QSC)** through the QSC Public API:
change requests (CRs), builds, releases, Diff packages, tools and licenses. It can also
add CRs to an ST or create a Standard Request, in two ways: by chatting (the assistant collects
the numbers, checks them, and submits only after you answer yes), or in the **Request CR delivery**
dialog, where you fill in a form, check it and confirm it yourself.

It is a port of the external `qpm-skill`, rebuilt around what an extension offers: the API key
lives in the app's secret store, requests use the app's proxy and TLS setting, a write
is confirmed in a dialog by the user instead of by a typed code, and everything stays in one
process.

## Before you use it

Select the extension. Three buttons appear under the chat box: **Get started** (these steps and
the things you can ask; clicking an example closes the dialog and sends it to the chat),
**Request CR delivery** (changes QSC, see below) and **Settings** (your key and user ID). The text of the
dialogs is fixed; the model is not involved.

### The `/qpm` command

Instead of opening the Extension menu you can type, in any conversation:

| Type | What happens |
|---|---|
| `/qpm` | Selects Package Manager and opens **Get started** |
| `/qpm settings` | Selects it and opens **Settings** (API key, user ID) |
| `/qpm submit` | Selects it and opens **Request CR delivery** |
| `/qpm guide` | Same as `/qpm` |
| `/qpm help` | Shows this list in the chat; opens nothing |

While you type, a hint list above the box shows the matching commands. After `/qpm ` it lists these
four words (`settings`, `submit`, `guide`, `help`); Tab or Enter fills one in. They are declared as
`subcommands` in `extension.json` and must match what `open_qpm` understands (a test checks it).

Selecting the extension this way is the same as picking it from the menu: this tab is in
Package Manager mode, so the extension's prompt is added to the turns that follow, until you
leave with the ✕ on the tag. The command is never sent to the model and talks to nobody (no QSC
call, the key is not read). An unknown word shows the list and opens nothing. If another extension
already uses `/qpm`, the name that sorts first keeps it; this one is then always reachable as
`/qualcomm-package-manager:qpm`. The command lives in `extension.json` (`ui.commands`, with a
`command_only` action, so it adds no button) and `open_qpm` in `qpm_ext/__init__.py`.

```
[1 Get a key on the QSC site] -> [2 Save it in Settings] -> [3 Click an example or ask]
```

1. **Get your own API key** on the Qualcomm Software Center site (official steps:
   <https://api-docs.qualcomm.com/qualcomm-software-center/getting-started>):
   log in with your Qualcomm account, click your username > **Settings** > **API Keys** tab >
   **Generate**, then copy the key. A new key replaces the old one; a key expires after 6 months.
2. **Save it**: click **Settings**, paste the key and click **Save**. It is stored encrypted
   and is never shown again. In the same dialog you can enter your **QSC user ID**, the requester
   identifier used by QSC. It may be a user name or an e-mail address. It is needed only to list your
   own Standard Requests; it is stored encrypted next to the key and shown back so you can check it.
   It is not validated: a wrong ID simply lists nothing, and you are responsible for it. An empty list
   is normal and does not prove the identifier is missing or incorrect. Then click **Test connection**
   to check that the saved key works (it is off while there are unsaved changes).
   This is the app's own settings form: the same one, with the same button, is under
   **Settings > Extensions > Configure**, so both places always agree.

   **Request timeout (s)** (default 60, 5 to 600) is how long to wait for QSC to answer **one request**.
   Raise it on a slow network. Creating a Standard Request and downloading a diff always wait at least
   60 s, and a longer value applies to them too. It is not the total time of an operation: failed
   reads are retried (up to 3 times, with back-off), and background searches poll every 30 s for up
   to 10 to 30 minutes. Creating a Standard Request is still sent exactly once and never retried.
3. **Ask**, or click an example in the dialog.

The dialogs are in `web/index.js`. They talk to the extension through four routes: `GET status`
(is a key saved? the user ID; never the key) and `POST write/prepare`, `POST write/confirm`,
`POST write/cancel` (Request CR delivery). The key, the user ID and the timeout are saved by the app's
settings form from `settings[]` in `extension.json`, not by a route of this extension, and
**Test connection** is an action declared there (`ui.actions`, `in_settings`).

If you ask the assistant for "my Standard Requests" before a user ID is saved, it tells you to
open **Settings**. The QSC API has no call that returns the current user, so the extension cannot
find the ID by itself, and it does not say where to look for it in QSC.

Your account must be entitled to the QSC API. A `401`/`403` is an access problem, not proof that
an ID is wrong. The extension talks only to `https://api.qualcomm.com`.

## When QSC returns an error

The assistant reports QSC's own words: the HTTP status, QSC's `message` and its `traceId` (only
these two fields of the answer are read; anything else in it is dropped). For a 5xx such as
"Unexpected upstream error" the error is on QSC's side, so quote the `traceId` to QSC support. The
log records the same message and `traceId` after `[qualcomm-package-manager]`. A wrong or missing
CR number is **not** a 5xx: QSC answers 200 with an empty list.
## What it can do

| Ask for | Tool | Notes |
|---|---|---|
| CRs of an ST, CR details, builds of an ST, download links | `qpm_query` | read only |
| Your own Standard Requests, per-CR delivery status of one | `qpm_query` | read only |
| Find a tool, check a feature license | `qpm_query` | read only |
| Is a CR already fixed in a build (`search_cr`, including aliases) | `qpm_query` | waits inside one tool call; returns only the final result or failure/timeout/stop error; no model `check_job` polling |
| CR differences between two builds, known issues | `qpm_query` | start a background job and return a `job_id`; ask again later (`check_job`) |
| Were CRs released with an ST, can a Diff be downloaded | `qpm_query` | read only |
| Download a Diff package to a folder | `qpm_download_diff` | writes files; needs an absolute folder you named |
| Check an add-CRs / create-SR request (nothing is sent) | `qpm_check_write` | asks QSC read-only questions |
| Save an ST create / update form and open the Request CR delivery window (nothing is sent) | `qpm_draft_st` | edit |
| Send the request that was just checked | `qpm_submit_write` | only after you answered yes; once, never retried |

## Writes: two doors, one rule

Adding CRs and creating a Standard Request change data in QSC. **Either way a write needs a passed
check first and your explicit yes, runs once, and is never retried.**

### In the chat (Get started > Change QSC)

Click **Add CRs to an ST** or **Create a Standard Request (SR)** in **Get started**. The assistant
tells you what it needs (ST number or software product, CR numbers, baseline build; optional
comments), runs `qpm_check_write`, and either lists the problems (a CR already `Fixed`, a bad
number, an unknown build...) or shows what would be sent and asks you. Reply **yes** and it calls
`qpm_submit_write`. Change anything and it checks again; a new check replaces the old one. A check
belongs to its conversation, expires after 5 minutes, and runs at most once. The tools take no
confirmation code, so the model cannot make one up.

### In the dialog

Click **Request CR delivery** under the input box. It has two tabs:

* **Add CRs to ST**: the Service Request / Task (ST) number, the CR numbers (at most 30) and a baseline build.
* **Create SR**: the software product, the CR numbers (at most 20), a baseline build, and
  optionally a product family and comments.

1. Fill in the form and click **Check**. The extension asks QSC whether each CR is `Not Fixed` in
   the baseline build. `Fixed` CRs are left out; `Queued`, missing or unknown results, and a CR
   that is `NotApplicable` on every image, stop the operation. A CR is judged on the images it
   applies to: `NotApplicable` on one image does not hide a fix that is still missing on
   another, and the confirmation lists which image says what. This check cannot be skipped. **Only read-only queries are sent; no QSC write is submitted yet.**
2. The dialog shows what would be sent. If you change any field or tab, the check is withdrawn.
3. Click **Confirm and submit to QSC**, or **Cancel**. The dialog then shows QSC's answer.

In the dialog the confirmation is your click; the assistant never sees its token. Guarantees, each
covered by a test:

* the check is valid for 5 minutes, and its token is random and 128 bits long;
* the token runs at most once: a second click, or a click while it is still running, is refused;
* the form is validated before QSC is asked (CR numbers are digits, the counts are limited);
* a failed or timed-out write is **never retried automatically**. The outcome is unknown until
  you check QSC.

The assistant can also help beforehand with read-only lookups (is a CR already in a build, what
are my requests).
A successful reply from QSC is not proof the data was saved. After adding CRs the extension
reads QSC back; a CR that does not appear yet is reported as *not yet verified*, not as failed.
For Create SR, `201` plus a validated resource ID confirms creation. `cr_list_matches` only
means the read-back CR ID set matches the submission, not that CRs were accepted or delivered.
The read-back request status and each CR's actual status are retained; `Rejected` does not
undo the fact that the Standard Request was created.

Search results with fewer rows than their reported total are marked incomplete, not paged
speculatively (the search endpoint has no documented pagination). Incomplete search results
stop writes. A search that says Complete but leaves requested CRs out (QSC has done this) is
not trusted: the missing CRs are asked for again, one by one, and any CR that still has no
row is listed as `[no result]` - never silently dropped and never read as Not Fixed. Multiple image rows for one CR are aggregated consistently for display, the ledger
and pre-write checks: unknown or queued evidence blocks submission. `NotApplicable` rows
describe one image only and are not compared with the others: a CR is `NotApplicable` only
when every image says so; otherwise only all applicable rows being Fixed means Fixed. Diff availability requires one explicit AVAILABLE response for every
requested distro; missing or ambiguous distro evidence is not downloadable.

Async jobs use a cooperative monotonic deadline starting before submission, checked around
polling and result pagination. In-flight network requests and retries may overrun that budget;
it is not a guaranteed hard wall-clock cutoff.

For `search_cr`, the extension entry point **forces `wait=True`**, even for aliases or a
model-supplied `wait=false`. The worker polls internally at intervals of **at least 30 seconds**
and reuses the completion response (no extra results GET). Some CR × build pairs never leave
`Pending` on QSC, and one such CR keeps its whole batch `Pending`. So the batch gets **180 seconds**
(`SEARCH_STALL_S`); if QSC still says `Pending`, every CR is submitted on its own (polled in
parallel, same budget). CRs that finish get their normal verdict and ledger entry; CRs still
`Pending` are reported as **`Stuck`** with their requestId and are never written to the ledger.
Worst case is about 6-7 minutes. A single failed poll (e.g. a gateway 502) no longer fails the
job; three in a row do. Delta / knownIssues retain their 600-second background budget. Search
never returns an intermediate job id for the LLM to poll with `check_job`: it returns the final
answer (possibly with Stuck CRs), an API failure, or an extension-unload/disable error. This is not an infinite wait. Host Stop/cancel can interrupt
the tool await; Python worker threads and in-flight HTTP calls are not forcibly killed and may
continue until the cooperative deadline or extension unload. Host repeated-tool safeguards
remain enabled.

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
extension.json          manifest: 2 tools, 4 routes, the settings (key, user ID, timeout), the Test connection action, prompt
prompts/active.md       rules the model follows in this mode
web/index.js            the Get started, Request CR delivery and Settings dialogs (Settings = the app's form)
qpm_ext/__init__.py     activate(): the two tools, the four routes (status, form checks, write/prepare|confirm|cancel) and the Test connection action
qpm_ext/dispatcher.py   intent -> skill routing, and the four doors (read/download/prepare/confirm); the last two are reachable only from the dialog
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

## Safety and API verification notes

- Add CRs targets `/chipSoftware/serviceRequests/{st_id}/changeRequests`, never a Standard Request ID from `/standardRequests`. `st_id` is preferred; legacy `sr_id` means an ST ID only. Conflicting aliases are refused.
- Add-CR writes use a single non-retrying POST. Every returned item must have the requested `changeRequestId`, a message, and an explicit null `error`; non-null errors fail, missing/ambiguous items are unknown. Submission acceptance and build-list read-back are separate states; neither proves pending-action approval or delivery. Check QSC before resubmitting any unknown outcome.
- When creating an SR ends with an unknown outcome (5xx, network error, 2xx without an ID), the extension reads (never writes) your SR list and compares it with the list taken at the check stage: a new SR with the same product and exactly the same CRs is reported as probably created (do not submit again); if none shows up it says so but never calls a resubmit safe, because QSC lists can lag. The create itself is still sent once and never retried.
- Create SR requires HTTP 201 and a valid resource ID from the body or Location. Unexpected 2xx or no ID is unknown. Read-back failure or missing CRs is explicitly unverified, not fully verified.
- QSC has answered the same CR on the same build differently over time (a verdict that turned into 0 rows and came back). The ledger remembers the last answer per CR and build; when a new answer differs (or comes back empty after a real one) the search output and the write confirmation show `[changed] ... was X on <date>, now Y`, and the header says when the search was read. QSC's staleness window is not known.
- Search uses `crStatus`, then `status`, then only a literal boolean `isIncluded`. Missing/unknown evidence never means Not Fixed; a status value outside the known list holds the CR back as `Unknown` and is shown by its raw value, so a value QSC adds later is visible instead of anonymous. Delta/known-issues pages retain complete data up to safety limits, with explicit truncation warnings. Downloads require a successful release check and `diff.all_available == true`.
- The official Usage Guide documents repeated `filter=field=value` parameters, unlike this port's existing colon/comma filter syntax. Current syntax is retained **pending read-only verification**, not declared official. The Usage Guide does not describe `/softwareProducts/diffStatus`; endpoint support and its response fields remain **unverified**, not official guarantees.
