---
name: uat-defects
description: Turn failed steps from an automated UAT run into Jira bug drafts in the UAT ticket template ([Web]/[Web Res]/[App] + test case ID + description; Test case, Steps to Replicate, Actual result with screenshots, Expected result, Environment details), let a human approve them, have the test lead authenticate their Jira account, preview and confirm, then create and assign the tickets in Jira (project PROJ; parent epic by test case: UAT2 -> PROJ-100, UAT3 and NTF -> PROJ-200) with screenshots. Use after /uat-run, or when the user says "draft/approve/file the defects", "raise Jira tickets for the failures".
---

# UAT defect drafting, review and Jira filing

Scripts: `<plugin>/scripts/uat_defects.py` (`<plugin>` = two levels up from this skill's base directory).
Template and severity rubric: `<plugin>/templates/jira_defect_template.md`.

## 1. Draft
`python3 uat_defects.py --ws WS draft --run RUN_ID`
- One draft per failing script+step; desktop and mobile failures of the same issue are merged (`[Web/Web Resp]`).
- Duplicates of earlier defects are matched by fingerprint and not drafted again; if the earlier one is already
  filed it is flagged "recurring" (suggest a Jira comment instead of a new ticket).
- Then `python3 uat_results.py --ws WS export-xlsx --run RUN_ID` so draft IDs appear in the workbook's Defect ID column.
- Read each draft (`show DEF-xxxx`). Improve weak ones before review with `edit`:
  title must describe the user-visible problem in under 90 characters; repro steps must be followable from the home page.
  Check the type tag on every draft: `[FE]` front-end, likely code change; `[CMS]` Sitecore, likely code change;
  `[Content]` editable text/image, no code change. Fix with `edit DEF-xxxx --category CMS --category-reason "..."`.

## 2. Human review (required)
Tell the user the review page path `defects/RUN_ID/review.html` (offer to open it). They tick genuine defects and
paste back the approval command, or tell you in chat. Then:
`python3 uat_defects.py --ws WS approve DEF-0001 DEF-0003`
`python3 uat_defects.py --ws WS reject DEF-0002 --reason "intended behaviour"`
Do not file anything that is not `approved`. Approval is per defect; never assume.

## Ticket template (22 Nov 2026)
Title: `[Web]` (website, desktop view) / `[Web Res]` (website, responsive mode) / `[App]` (mobile app) - several
tags when the bug is seen on several platforms - then the UAT test case ID, then the main description:
`[Web] [Web Res] UAT2-001-03 - My Profile reset-password consent text has no link to the Privacy Policy`.
Description, in this order:
1. **Test case (as per the Excel file)** - ID, test case title, journey/functionality, failing step, user story, pre-test criteria.
2. **Steps to Replicate** - numbered.
3. **Actual result** - description, then the screenshots (attached and embedded).
4. **Expected result** - the expected-result text from the test script.
5. **Environment details** - platform and viewport; test environment URL and page URL; UAT round: UAT1 (R1) / UAT2 (R2) /
   UAT3 (R3) (`init --round`, else from the test case ID; fix with `edit DEF-x --round R2`); region; credentials = the
   logged-in test account's EMAIL (never a password) or "Not logged in"; browser / app version (`init --browser`);
   for `[App]`: app version and the cURL of the failing request.
6. Technical details: defect type [FE]/[CMS]/[Content] (also a `type-FE` label), severity, other occurrences, console/network errors.

## 3. Authenticate the test lead's Jira account (required before filing)
Scripts: `<plugin>/scripts/jira_client.py`.
1. `python3 jira_client.py --ws WS whoami` - if it says NOT AUTHENTICATED, ask the TEST LEAD to log in with their
   own Jira account. They run, in their own terminal (offer to open a Terminal tab for them):
   `python3 <plugin>/scripts/jira_client.py --ws WS login`
   It asks the site URL, their Atlassian email and an API token (hidden prompt; created at
   id.atlassian.com > Security > API tokens), verifies them, checks PROJ create/assign permission and stores the
   token in the macOS Keychain. Never ask for, type, read or echo the token yourself.
2. Run `whoami` again and tell the user which account is authenticated and whether it can create and assign in PROJ.
   Alternative: the Atlassian (Rovo) connector, if the user authorises it via /mcp - same confirmation rules apply.

## 4. Preview, confirm, then create and assign
1. Ask who to assign the tickets to (email, name, or `me`), unless already said.
2. `python3 jira_client.py --ws WS preview DEF-0001 DEF-0002 --assignee <who>` - shows every ticket exactly as it
   will be filed (title, description, labels, region field, attachments) and the resolved assignee.
3. Show the user the titles + assignee and ASK for explicit confirmation to create and assign them. Approval in the
   review step is not confirmation to file.
4. Only after a clear yes: `python3 jira_client.py --ws WS file DEF-0001 DEF-0002 --assignee <who> --confirm`
   - creates each approved ticket, uploads the screenshots, assigns it and marks the draft filed (Jira key saved).
5. `python3 uat_results.py --ws WS export-xlsx --run RUN_ID` so the Jira keys land in the workbook; report the keys with links.
Smoke test without touching Jira: `python3 jira_client.py --ws WS simulate DEF-0001 --assignee <who>`.

## Fallback: CSV import
`python3 uat_defects.py --ws WS csv --run RUN_ID` -> `defects/RUN_ID/jira_import.csv` for Jira's external system
import (screenshots then attached manually or with jira_attach.py).

## Rules
- Ticket content never contains passwords (they are scrubbed to placeholders; double-check before filing).
- Low-confidence drafts carry a warning on the review page; recommend the reviewer reproduces them first.
- Keep the template order above. Credentials in tickets = test-account email only; never passwords or tokens.
- Never create or assign a Jira ticket without (a) the defect approved, (b) the test lead authenticated, and (c) the
  user's explicit confirmation of the previewed tickets in this conversation.

## Rejected as expected behaviour
When the test lead says a draft is expected behaviour: `reject DEF-xxxx --reason "Not a bug - expected behaviour: ..."` and add an
entry to `accepted_behaviours` in `config/uat.config.json` (id, viewports, behaviour, decision, related_defect). Later `draft` runs
log matching failures against the rejected defect instead of creating a new draft.
- Parent epic, cycle label and heading come from `jira.by_prefix` in uat.config.json.
- Mandatory Jira select fields come from `jira.user_journey_field` `{name, id, map}` (filled from the test case's journey) and
  `jira.platform_field` `{name, id, map: {desktop, mobile, app}}`. Set `id` (customfield_...) because field names are not always
  unique in Jira. `preview` shows the values: include them in what the user confirms.
