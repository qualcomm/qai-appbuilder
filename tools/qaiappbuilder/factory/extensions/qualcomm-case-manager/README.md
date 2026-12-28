# Qualcomm Case Manager

A built-in extension (source in `factory/extensions/qualcomm-case-manager/`). It helps you file
**Qualcomm technical-support cases** through the Qualcomm Case API: the assistant gathers the
details, looks up valid projects and problem areas, and saves a draft. **You** review the draft
and confirm it in the **Review & submit** dialog; only then is a case created, a comment added or a file
uploaded. The assistant cannot submit anything.

The behaviour follows Qualcomm's `qcom_case_create` skill and the Case API document (80-PM935-1 Rev. H), but
nothing of that skill is shipped or run: the extension has its own skill, `skills/case-create/SKILL.md`, which
the assistant loads when you ask for a case in your own words. It uses only the extension's tools
(`case_query`, `case_save_draft`), and you confirm every write in **Review & submit**. A test keeps the values
the skill mentions (case types, priorities, required and conditional fields, limits) in line with the code.

## Before you use it

Select the extension. Three buttons appear under the chat box: **Get started**, **Review & submit** and
**Settings**.

1. **Get a service account.** Case API access needs a dedicated service account with the
   `QCCASE_API_USER` role, provisioned through your Qualcomm TAM. A normal portal login does not work.
2. **Save it in Settings** (user name, password, and the request timeout). Both are stored encrypted; the
   user name is shown back, the password never is, and neither is sent to the model. **Test connection**
   checks the saved account by listing your projects (it is off while there are unsaved changes). The same
   form, with the same button, is also under **Settings > Extensions > Configure**: it is the app's own
   settings form, so both places always agree.
3. **Ask**, for example "file a Qualcomm case for the reboot we just analysed". The assistant writes the
   subject and description from what is already known, looks up your projects and problem areas, and
   asks for what is still missing in **one popup** (project by name, a suggested category, priority, case
   type, build ID, **customer tracking number**, contact e-mail). Then it saves a draft. Anything you leave
   unanswered you can complete in the form.
4. **Open Review & submit** (the button under the chat box, or type `/case`), open the draft and check it.
   The project box filters as you type. Click **Check**, read what will be sent, then **Confirm**. You can
   also start a draft yourself with **New case draft**.

The **customer tracking number is optional in the dialog**, but the Qualcomm service answers HTTP 500 when it is missing
(the API document marks it optional). If you leave it empty, the extension fills in `None` when a
new-case draft is saved (the service accepts repeated values).
The small (i) next to the field says what the number is for and that you can enter the real number of your
own issue-tracking system (for example a Jira ID). A value you typed is never replaced; "New from this template" starts empty (so `None`). The dialog shows the remaining API calls once the service has reported them (it does so on
some responses only; until then the line is simply not shown; the base limit is about 500 a day).

## What it can do

| Ask for | Where | Notes |
|---|---|---|
| Projects, valid problem areas, contacts, case list and details | tool `case_query` | read only; looking up a tracking number reads the whole case list (one call, can be slow) |
| Look for a case that already uses a tracking number | tool `case_query` (`list_cases` with a tracking number) | on request only; Check does not search; there is no button for it in the dialog |
| Open the dialog from the chat | `/case` (`/case guide`, `/case settings`, `/case help`) | |
| Prepare a new-case or existing-case draft (may be incomplete) | tool `case_save_draft` | writes a local file only |
| Complete a draft: dropdowns for project, category, priority, case type | **Review & submit** dialog | choices come from your account (cached 6 h) |
| Create a case | **Review & submit** dialog | you confirm |
| Add a comment (max 4000 bytes of UTF-8) to an existing case | **Review & submit** dialog | you confirm |
| Choose attachments | **Review & submit** dialog, **Choose files...** | system file dialog; the files are not copied |
| Upload attachments to a case | **Review & submit** dialog | you confirm; three stages: start, S3 PUT, finalize |

## What it cannot do

Close a case, change its priority or fields, escalate to the TAM, or notify you of Qualcomm's replies.

## Safety

* `case_query` and `case_save_draft` cannot reach a write. The `write/*` routes are called only by the dialog.
* **Check** only reads (project, problem-area combination, contact, case existence).
  Its token is random, valid for 5 minutes, runs once, and a second click is refused.
* A write is **never retried automatically**. After a timeout or an error the outcome may be unknown:
  check the case first. Every attempt leaves its own receipt in `<data dir>/extension/data/qualcomm-case-manager/receipts/`
  (kept for the record; a failed attempt does not block the next one).
* A case that was created keeps its number even if the read-back or an attachment fails.
* The API host is a constant, HTTPS only, redirects are not followed, and the app's proxy and TLS settings apply.
  Attachment uploads go to a signed Amazon S3 URL returned by the API, without the Authorization header.
* Logs (tag `[qualcomm-case-manager]`) never contain passwords, request/response bodies, proxy URLs or signed URLs.

## Layout

```
extension.json          manifest: 2 tools, routes, the settings (account, timeout), the Test connection action, prompt
frontend/index.js       the mode toolbar and the Get started, Review & submit and Settings windows
python/qai_ext_qualcomm_case_manager/__init__.py  wire_into_chat(): the two tools and the routes
python/qai_ext_qualcomm_case_manager/ops.py         queries; check (prepare) and execute of a draft
python/qai_ext_qualcomm_case_manager/client.py      Case API client (no retries, no redirects)
python/qai_ext_qualcomm_case_manager/payload.py     field validation
python/qai_ext_qualcomm_case_manager/drafts.py      local drafts, attachment checks
python/qai_ext_qualcomm_case_manager/file_dialog.py the system "open file" dialog (ctypes, no tkinter)
python/qai_ext_qualcomm_case_manager/receipt.py     exclusive-create receipts
python/qai_ext_qualcomm_case_manager/confirm_gate.py two-stage write gate
python/qai_ext_qualcomm_case_manager/net.py         the only place that opens a connection
python/qai_ext_qualcomm_case_manager/config.py      what the app injects (credentials, timeout, proxy, TLS, data dir)
```

## Drafts and templates

Drafts are files in the extension's own data folder (`drafts/<id>.json`), on this computer only. They hold the
form text and the **paths and sizes** of attachments, never the file contents or the password. They stay until you
delete them. A **new-case** draft is kept even after it was submitted; a draft that **updates an existing case**
(a comment and/or attachments) is not kept: it is deleted as soon as everything went through.

The **Review & submit** list shows every draft, newest change first:

| Part | What it does |
|---|---|
| Name | the optional **draft name** if you gave one, otherwise the subject |
| Kind | **New case**, or **Update case <number>** (an update of an existing case; it is only still here because the update failed) |
| Status | new-case drafts only. **Submitted**: the service returned a case number for it (the number is shown). **Not submitted**: anything else, including every failure. An update draft has no status: it is still here, so it has not gone through |
| Modified | the time of the last save |
| Tabs and search | All / Not submitted / Submitted, each with its count; the search matches name, subject and case number |
| Paging | 10 at a time; **Show more** adds the next 10 (the list is never cut off) |
| Delete | per row, asks for a second click; it deletes only the draft, never attachment files or anything on the server |

**Templates.** The buttons at the bottom depend on the draft's status:

| Draft | Buttons |
|---|---|
| Not submitted | Delete draft, Save draft (and Check / Confirm) |
| Submitted | Delete draft, **New from this template**. The form is read only: this draft can no longer be changed or sent |

**New from this template** copies *everything* in the draft (name, subject, description, project, categories, priority,
type, contact, build ID, tracking number, attachment list; for an existing-case draft the case number and comment) into a
**new, unsaved** draft, and the buttons become Delete draft and Save draft. Nothing is stored until you click **Save
draft**; Back or Delete draft throws the copy away. Change what differs (usually the subject and description) and save
it: it has its own id and no case number, so it can be checked and submitted. Give the source a name (for example "Modem
issue template") to find it quickly.

A draft that already has a case number can **not** be sent a second time; that is the guard against creating a case twice.

**Updating an existing case** keeps no draft. When the comment and every attachment went through, the draft is deleted and
the list shows the result once. If something failed, the draft stays, trimmed to what is still to do (a comment that was
posted is not posted again), so you can check and send again.

**What counts as submitted.** For a new case only one thing counts: a valid case number came back. If the request was
rejected, timed out or returned no number, the draft stays *Not submitted* and can be checked and sent again. A timeout
or a 500 can still mean the case was created on the server, so look for it (by subject or customer tracking number)
before sending again: ask the assistant to search by the tracking number (it reads the whole case list once, so it can be
slow and uses one API call; Check does not do it). If a case was created but an
attachment failed, the draft is *Submitted* and the failed file is named in the result.

## Attachments

**Choose files...** opens the Windows file dialog on your computer and adds the files you pick. Only
the path and size are kept: nothing is copied, and a file is read and streamed to Qualcomm straight from
where it is when you confirm. The app and its backend run on your own computer, so the dialog is
shown to you. If it cannot open, paste the full paths instead (the box under the list).

There is **no limit on the size of an attachment**: the Case API document names none, the file is streamed
(never read into memory) and the service is the one that decides what it accepts. What is kept:

| Rule | Value |
|---|---|
| Number of files in one draft | at most 10 |
| A large file | over 100 MB the dialog warns that uploading may take a while and to keep the network up |
| An empty file | refused (there is nothing to send) |

Before sending, the file is looked at again: one that changed or disappeared after **Check** is skipped and
reported (the case stays). A transfer may stay silent for up to 300 s before it is given up, so a big file on
a slow link still goes through. If a transfer is cut off, or the upload link expires before it finishes, that
file is reported as failed and the case is kept; its receipt tells you what to check.
## Not verified

The tests use a fake Case API. **No request has been sent to the real service from this port.**
The highest priority is offered as the document spells it (`1 - Crititcal`); `1 - Critical` is also accepted. Which one the service wants is unconfirmed. The allowed
`FieldTest` values and the full list of categories that require `TestCase` are unconfirmed.
Try the read-only lookups with a real service account before relying on a write.
