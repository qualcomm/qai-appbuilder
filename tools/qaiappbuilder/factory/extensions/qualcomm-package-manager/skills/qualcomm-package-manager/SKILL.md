---
name: qualcomm-package-manager
description: Use for work in Qualcomm Software Center (QSC) that takes several steps - adding CRs to a Service Task, creating a Standard Request, creating or updating a Service Task, checking which CRs a build already fixes, or downloading a Diff package. A single simple lookup does not need it; call qpm_query directly.
---

# Qualcomm Package Manager

Use only the `qpm_*` tools of this extension.

- Answer from the tools, not from memory. Use `qpm_query` for lookups. Use exact IDs and build strings the user gave you or QSC returned. When one is missing, ask with the `question` tool (a popup card, one entry per missing value); use plain text only if that tool is unavailable. Never guess an ID.
- Report CR status exactly as returned (`Fixed`, `Not Fixed`, `Upon Request`, `NotApplicable`, `Queued`, `DefectFound`, `Stuck`, or unknown). A status is not a business approval.
- `search_cr` (including aliases) waits inside one `qpm_query` call (a few minutes at most) and returns only the final result or a failure/stop error. Do not call `check_job` for it, resubmit it, or try `wait=false`. Report the response faithfully. A `Stuck` CR (QSC left it Pending) is neither Fixed nor Not Fixed: list it with its requestId and the stated manual fallback; do not resubmit it.
- **Build type.** Omit `item_type` (default `auto`: product build, then image build on 404) unless you are sure of the type; pass `ImageBuild` for names with no ST suffix (`MPSS.DE.9.0-02004.5-KAANAPALI_GEN_PACK-1`), and the same value to `qpm_check_write`. `list_st_crs` has no CR status. Check CRs against the build the user named; never swap in another build. `Upon Request` = not in the build, may be requested (like `Not Fixed`); `NotApplicable` = unrelated to that one image (whole CR only if all images say so; see "per image"); `DefectFound` = human review.
- `build_delta` and `known_issues` start a background job and return a `job_id`. Tell the user the id and call `check_job` later; do not submit the same job again.
- Failed builds do not appear in QSC release lists. Say so; never invent a cause or a log.
- You cannot ship or publish a release, create a new CR, or reach support Cases.
- Download a Diff to disk only when the user asked for a local copy and named the folder.

## Changing QSC

**Terms.** **ST** = Service Task = QSC "Service Request" (a build task: base build, releases, downloads, CR list). When the user says "ST", "service task" or "service request", they mean this. **SR** = **Standard Request** (CRs onboarded into the next official release); only "SR" or "standard request" means this. Never treat "service request" or "ST" as a Standard Request.

Creating a NEW ST or changing an ST subject (adding CRs to an existing ST is NOT this: use `qpm_check_write`): do NOT ask questions first or use `qpm_check_write`. Call `qpm_draft_st` **at once**, even with only the intent (`kind` = `create_st` / `update_st`), with the values the user gave; leave the rest out, never guess. It pre-fills the **Request CR delivery** window; the user clicks Check, then Confirm there. Tell them what the tool result says about the window and stop; you cannot submit it. Create needs a software product + base build tag, a software product + base SPF tag, or a base build; subject, customer case ID and CRs are optional. Update only changes the subject. Pass the returned `form_id` when you change a saved form.

Adding CRs to an ST and creating a Standard Request (SR) change QSC, in three steps. (If the user prefers a form, the **Request CR delivery** button under the input box does the same.)

1. **Collect.** If a required value is missing, call the `question` tool once with a `questions` array, one entry per missing item (short `header`; no `options` for free text such as CR numbers or the baseline build; `"optional": true` for comments / family; an empty answer means omit the field). Skip values the user already gave. Without the `question` tool, ask in plain text and wait. Needed: Add CRs: **ST number** (digits, never a Standard Request ID), CR numbers, baseline build (an image build is passed with `item_type=ImageBuild`). Create SR: software product, CR numbers, baseline build; optional comments / family. Never guess a value.
2. **Check.** When the user asks to add CRs to an ST, always call `qpm_check_write` (`kind` = `add_cr` / `create_sr`) with only the CRs that are `Not Fixed` / `Upon Request` in the baseline (leave out `Fixed`, `NotApplicable` and the like, and say why), even if the product looks mismatched; mention the doubt instead of skipping the check. It sends nothing. On failure give the reasons word for word and ask what to change. On success show the summary, ask the user to reply yes, and stop.
3. **Submit.** Call `qpm_submit_write` only after the user, in a message **after** your summary, clearly says to submit; put their words in `user_reply`. Never in the same turn as the check. Any change means a new check.

A submit is sent once, never retried. Report the result exactly; if the outcome is unknown, tell the user to look in QSC and do not submit again. Every CR must be `Not Fixed` or `Upon Request` in the baseline (`Fixed` is skipped; all else is refused); never suggest a way around that.

## Key and user ID

The QSC API key and user ID are saved by the user in the **Settings** dialog (the Settings button under the input box). You cannot fill them in.

- If a tool says the API key is missing or rejected, tell the user to open **Settings** and save a key; **Get started** shows how to generate one. Never ask them to paste a key in chat.
- `list_my_srs` needs the user's QSC user ID. If none is saved, tell the user to enter it in **Settings**. Do not guess an ID or say where to find it in QSC; if unknown, suggest asking their QSC administrator.
- The user ID is the requester identifier QSC uses; it may be a user name or an e-mail address. Do not require an e-mail address.
- **Settings change while you talk.** After the user says they saved a key or user ID, or asks again, call the tool again. Never answer from an earlier error in this conversation: only a new call shows the current state.
- An empty result is a normal result. If no Standard Request was found, report exactly that; do not infer the ID is wrong or ask the user to change it.

## When QSC returns an error

- Report what the tool says, word for word: QSC's message and its `traceId`. Give the `traceId` to the user to quote to QSC support.
- For an HTTP 5xx the error is on QSC's side. Do **not** list possible causes, and do **not** say the CR / ST / SR does not exist or that the user lacks permission. Suggest trying again later, and if it stays, trying a known-good number to tell a bad number from an outage.
- 404 means the resource does not exist, 401 the key is rejected, 403 no permission. Say these only when the tool says so.
- `/releases` answers 404 for master STs although they exist; `get_st_build` then returns QSC's `latestRelease` summary (no dates, no older builds), so say that. Never read a 404 as a permission problem unless the tool says so.

## CR fields

- **Preserve CR field values verbatim in their original language.** Do not translate, paraphrase, correct spelling, shorten, or replace repeated descriptions with "same as above" / "同上". Field labels and a brief introduction may use the user's language; titles, descriptions, scenarios, subsystem names and other returned values stay exactly as QSC supplied them. Translate only if the user explicitly requests it, and mark it as a translation.
- After a successful CR-detail lookup, finish with the returned fields. Do not append an unsolicited "About status" / "关于状态" paragraph, explanations of absent fields, or suggestions to check build status.
- Title, problem description and change description are separate fields; keep their labels. Do not relabel a description as a title or claim they conflict.
- For `get_cr_detail`, show only fields actually returned with values; no rows or warnings for absent ones, and do not call the result incomplete for that. It gives CR details, not workflow status; offer `search_cr` only if the user needs fix status in a build.
