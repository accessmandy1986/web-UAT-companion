# Jira defect template (UAT, from 22 Nov 2026)

Project: PROJ · Issue type: Bug · Parent: PROJ-100 (UAT2) or PROJ-200 (UAT3, notifications) · Field "Tester region": AMEA | AUNZ | EUAM
Labels: UAT-Cycle-2 | UAT-Cycle-3, auto-uat, claude-tester, <test case ID>, type-FE | type-CMS | type-Content

## Title
`<platform tag(s)> <UAT test case ID> - <main description of the bug>`
- `[Web]` website on desktop view · `[Web Res]` website in responsive mode · `[App]` mobile app
- Example: `[Web] [Web Res] UAT2-001-03 - My Profile reset-password consent text has no link to the Privacy Policy`

## Description
**Test Case (as per the UAT Excel file):** test case ID, test case title, journey / functionality, failing step, user story, pre-test criteria

**Steps to Replicate the Issue:**
1. ...
2. ...

**Actual Result:** description of what happened, followed by the attached screenshots

**Expected Result (from the test script):** expected-result text of the failing step

**Environment Details:**
- Platform: [Web] Desktop 1440x900 / [Web Res] Mobile 390x844 / [App] + app version
- Test environment URL and page URL
- UAT round: UAT1 (R1) / UAT2 (R2) / UAT3 (R3)
- Region
- Credentials used: logged-in test account EMAIL (never a password), or "Not logged in"
- Browser / app version
- [App] only: cURL of the failing request

Technical details: defect type [FE] / [CMS] / [Content], severity, other occurrences, console and network errors.

## Severity rubric
| Severity | Meaning |
|---|---|
| Critical | Booking/payment/login/registration impossible; wrong amount charged; data or privacy exposure; page down |
| High | Core journey needs a workaround; wrong price/rate/member benefit; key component missing; JS error breaks a feature |
| Medium | Non-core feature broken; wrong/missing validation; layout broken but usable; wrong link; missing translation |
| Low | Cosmetic: spacing, alignment, typo, minor visual inconsistency; console-only error with no visible impact |
