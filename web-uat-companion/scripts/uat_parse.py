#!/usr/bin/env python3
"""Read the UAT workbook and turn every test script into structured JSON.

Usage:
  python3 uat_parse.py [--ws WORKSPACE] [--workbook PATH]

Writes:
  <ws>/tests/tests.json          all scripts (+ source row numbers for write-back)
  <ws>/tests/<Test-Script-NNN>.json
  <ws>/tests/parse_report.md     warnings, inferred IDs, ambiguous expected results
"""
import argparse
import re
from pathlib import Path

try:
    import openpyxl
except ImportError:  # pragma: no cover
    raise SystemExit("openpyxl is required: pip3 install --user openpyxl")

from uat_common import (clean, die, find_workspace, load_config, now_iso, save_json,
                        script_key, script_num, sources, step_key, uat_round, workbook_path)
from uat_common import CASE_ID

ID_RE = re.compile(r"Test-Script-\d+", re.I)

# Words that make an expected result hard to verify objectively.
VAGUE_WORDS = ["applicable", "appropriate", "as expected", "correct", "correctly", "properly",
               "relevant", "accordingly", "if applicable", "as designed", "where applicable",
               "consistent", "acceptable"]
# Step hints that need a human or special handling.
HINTS = {
    "payment": r"\b(payment|pay now|card number|credit card|cvv|purchase|checkout and payment)\b",
    "otp_or_email_verification": r"\b(otp|one[- ]time|verification code|verify (your|the) email|email verification|inbox|activation (email|link))\b",
    "social_login": r"\b(google|apple id|sign in with apple|facebook|line account|wechat|social account)\b",
    "biometric": r"\b(biometric|face ?id|touch ?id|fingerprint)\b",
    "captcha": r"\b(h?captcha|recaptcha)\b",
    "mentions_login": r"\b(logged[- ]in|log in|login|sign in|member account|registered (test )?account|valid credentials)\b",
    "native_app": r"\b(ios|android|app store|play store|push notification|webview closes)\b",
}
TIERS = ["silver", "gold", "platinum", "titanium", "red"]

GROUPS = [("Desktop", "Expected Result (Desktop)"),
          ("Webview", "Expected Result (Webview)"),
          ("iOS", "Expected Result (App - iOS)"),
          ("Android", "Expected Result (App - Android)")]
GROUP_FIELDS = ["actual", "pass_fail", "defect_id", "tester", "test_date", "remarks"]


def norm_header(v):
    return re.sub(r"\s+", " ", str(v or "")).strip().lower()


def read_plan(ws):
    hdr_row, cols = None, {}
    for r in range(1, 10):
        vals = [norm_header(ws.cell(r, c).value) for c in range(1, ws.max_column + 1)]
        if "test script id" in vals:
            hdr_row = r
            for i, v in enumerate(vals, start=1):
                if v and v not in cols:
                    cols[v] = i
            break
    if not hdr_row:
        die("Plan sheet: could not find a 'Test Script ID' header row")
    # 'Applicable To' spans three sub-columns labelled on the next row (Web / Web Resp / App)
    sub = {}
    for c in range(1, ws.max_column + 1):
        v = norm_header(ws.cell(hdr_row + 1, c).value)
        if v in ("web", "web resp", "app"):
            sub[v] = c

    def col(name):
        return cols.get(name)

    plan = {}
    order = []
    for r in range(hdr_row + 1, ws.max_row + 1):
        sid = clean(ws.cell(r, col("test script id")).value)
        if not ID_RE.fullmatch(sid or ""):
            continue
        sid = "Test-Script-%03d" % script_num(sid)
        g = lambda name: clean(ws.cell(r, col(name)).value) if col(name) else ""
        plan[sid] = {
            "row": r,
            "journey": g("journey"),
            "sub_journey": g("sub-journey"),
            "section": g("section"),
            "test_case": g("test case"),
            "scenario": g("test scenario"),
            "applicable": {
                "Web": clean(ws.cell(r, sub["web"]).value).upper() == "Y" if "web" in sub else True,
                "Web Resp": clean(ws.cell(r, sub["web resp"]).value).upper() == "Y" if "web resp" in sub else True,
                "App": clean(ws.cell(r, sub["app"]).value).upper() == "Y" if "app" in sub else False,
            },
            "plan_columns": {k: cols.get(k) for k in ("actual start date", "actual end date", "actual tester", "status")},
            "status": g("status"),
        }
        order.append(sid)
    return plan, order


def header_map(ws, r):
    """Map the per-platform column groups from a block's 'Step' header row."""
    hdr = {c: norm_header(ws.cell(r, c).value) for c in range(1, ws.max_column + 1)}
    m = {"step": None, "description": None, "precondition": None, "groups": {}}
    for c, v in hdr.items():
        if v == "step":
            m["step"] = c
        elif v == "step description":
            m["description"] = c
        elif v.startswith("pre-test") or v.startswith("pre test") or v.startswith("precondition"):
            m["precondition"] = c
    for gname, label in GROUPS:
        exp = next((c for c, v in hdr.items() if v == label.lower()), None)
        if exp:
            m["groups"][gname] = {"expected": exp}
            for i, f in enumerate(GROUP_FIELDS, start=1):
                m["groups"][gname][f] = exp + i
    if not (m["step"] and m["description"] and "Desktop" in m["groups"]):
        return None
    return m


def flags_for(text):
    t = text.lower()
    found = [k for k, rx in HINTS.items() if re.search(rx, t)]
    tiers = [x for x in TIERS if re.search(r"\b%s\b" % x, t)]
    return found, tiers


def parse(wb_path, cfg):
    wb = openpyxl.load_workbook(wb_path, data_only=False)
    plan_ws = wb[cfg["sheets"]["plan"]]
    scr_ws = wb[cfg["sheets"]["scripts"]]
    plan, plan_order = read_plan(plan_ws)

    starts = [r for r in range(1, scr_ws.max_row + 1)
              if clean(scr_ws.cell(r, 1).value).lower().startswith("test script id")]
    warnings = []
    blocks = []
    for bi, r0 in enumerate(starts):
        r_end = (starts[bi + 1] - 1) if bi + 1 < len(starts) else scr_ws.max_row
        a1, b1 = clean(scr_ws.cell(r0, 1).value), clean(scr_ws.cell(r0, 2).value)
        explicit = None
        if ID_RE.search(b1):           # column B wins (column A sometimes holds a stale ID)
            explicit = ID_RE.search(b1).group(0)
        elif ID_RE.search(a1):
            explicit = ID_RE.search(a1).group(0)
        if explicit:
            explicit = "Test-Script-%03d" % script_num(explicit)

        def labelled(row, label):
            a = clean(scr_ws.cell(row, 1).value)
            b = clean(scr_ws.cell(row, 2).value)
            if not a.lower().startswith(label):
                return ""
            if b:
                return b
            return a.split(":", 1)[1].strip() if ":" in a else ""

        scenario = labelled(r0 + 1, "test scenario")
        component = labelled(r0 + 2, "test component")

        hdr_row = next((r for r in range(r0, min(r0 + 8, r_end + 1))
                        if norm_header(scr_ws.cell(r, 1).value) == "step"), None)
        hm = header_map(scr_ws, hdr_row) if hdr_row else None
        if not hm:
            warnings.append("Block at row %d: no usable 'Step' header row - skipped" % r0)
            continue
        steps = []
        for r in range(hdr_row + 1, r_end + 1):
            step_no = clean(scr_ws.cell(r, hm["step"]).value)
            desc = clean(scr_ws.cell(r, hm["description"]).value)
            if not step_no and not desc:
                continue
            if step_no.lower() == "step number":   # legend row
                continue
            if isinstance(scr_ws.cell(r, hm["step"]).value, float):
                step_no = str(int(scr_ws.cell(r, hm["step"]).value))
            pre = clean(scr_ws.cell(r, hm["precondition"]).value) if hm["precondition"] else ""
            expected = {g: clean(scr_ws.cell(r, cols["expected"]).value) for g, cols in hm["groups"].items()}
            text = " ".join([desc, pre, expected.get("Desktop", "")])
            hints, tiers = flags_for(text)
            vague = [w for w in VAGUE_WORDS if re.search(r"\b%s\b" % re.escape(w), expected.get("Desktop", "").lower())]
            steps.append({
                "step": step_no or "?",
                "row": r,
                "description": desc,
                "precondition": pre,
                "expected": expected,
                "hints": hints,
                "tiers_mentioned": tiers,
                "starred": step_no.endswith("*"),
                "ambiguous_expected": vague,
            })
        blocks.append({"block_start_row": r0, "explicit_id": explicit, "scenario": scenario,
                       "component": component, "columns": hm, "steps": steps})

    # Resolve IDs: explicit first, then fill broken (#REF!) ones in plan order.
    claimed = {b["explicit_id"] for b in blocks if b["explicit_id"]}
    unclaimed = [sid for sid in plan_order if sid not in claimed]
    scripts = []
    for b in blocks:
        if b["explicit_id"]:
            sid, src = b["explicit_id"], "explicit"
        elif unclaimed:
            sid, src = unclaimed.pop(0), "inferred_by_order"
        else:
            warnings.append("Block at row %d has no ID and no unclaimed plan ID left" % b["block_start_row"])
            continue
        p = plan.get(sid, {})
        if not p:
            warnings.append("%s (row %d) not found in the plan sheet" % (sid, b["block_start_row"]))
        scenario = b["scenario"] or p.get("scenario", "")
        scripts.append({
            "id": sid,
            "id_source": src,
            "journey": p.get("journey", ""),
            "sub_journey": p.get("sub_journey", ""),
            "section": p.get("section", ""),
            "test_case": p.get("test_case", ""),
            "scenario": scenario,
            "plan_scenario": p.get("scenario", ""),
            "component": b["component"],
            "applicable": p.get("applicable", {"Web": True, "Web Resp": True, "App": False}),
            "plan_row": p.get("row"),
            "plan_columns": p.get("plan_columns", {}),
            "block_start_row": b["block_start_row"],
            "columns": b["columns"],
            "steps": b["steps"],
        })
    missing = [sid for sid in plan_order if sid not in {s["id"] for s in scripts}]
    for sid in missing:
        warnings.append("%s is in the plan sheet but has no script block" % sid)
    scripts.sort(key=lambda s: script_key(s["id"]))
    return scripts, warnings


# ---------------------------------------------------------------- UAT2 layout (External UAT Cycle 2 workbook)
# Scenario tab (e.g. "5.2 UAT2 R1 Test Scenarios"): header row with AMEA/AUNZ/EUAM applicability, Variation,
# Test Case ID, Sub-Test Case ID, Journey, Sub-Journey, Functionality, Test Case, User Story, Applicable to Web/App,
# then per-region "Test Status" + "Test Evidence" columns under WEB TEST STATUS and APP TEST STATUS.
# Scripts tab (e.g. "6.1 UAT2 R1 WEB Test Scripts"): one block per sub test case, labels in column B
# ("Test Case ID:", "Sub Test Case ID:", "Test Component:", "Test Case:", "User Story:", "Pre-Test Criteria:"),
# then "Step | Step Description | Expected Result". There are no per-step result columns, so results go to the
# scenario tab (region status/evidence) plus an added "Automated step results" sheet.
UAT2_ID = CASE_ID
REGIONS = ["AMEA", "AUNZ", "EUAM"]


def read_uat2_scenarios(ws, live_labels=()):
    hdr_row = next((r for r in range(1, 12) if any(norm_header(ws.cell(r, c).value) == "sub-test case id"
                                                   for c in range(1, ws.max_column + 1))), None)
    if not hdr_row:
        die("Scenario sheet %r: no 'Sub-Test Case ID' header row" % ws.title)
    hdr = {c: norm_header(ws.cell(hdr_row, c).value) for c in range(1, ws.max_column + 1)}
    band = {c: norm_header(ws.cell(hdr_row - 1, c).value) for c in range(1, ws.max_column + 1)}
    app_start = min([c for c, v in band.items() if v.startswith("app test status")] or [10 ** 6])
    first = lambda name: next((c for c, v in hdr.items() if v == name), None)
    # 'Released in this cycle' flag: a column labelled with 'release' above the header row (22 Nov 2026 workbook:
    # B2 'Test Release Date' with Yes/No per scenario row).
    rel_col = next((c for c in range(1, ws.max_column + 1) for r in range(1, hdr_row + 1)
                    if "release" in norm_header(ws.cell(r, c).value)), None)
    cols = {k: first(k) for k in ("variation", "test case id", "sub-test case id", "journey", "sub-journey",
                                  "functionality", "test case", "user story", "applicable to web", "applicable to app")}
    region_cols = {}
    for reg in REGIONS:
        appl = next((c for c, v in hdr.items() if v == reg.lower()), None)
        web = {"status": None, "evidence": None}
        app = {"status": None, "evidence": None}
        for c, v in hdr.items():
            tgt = app if c >= app_start else web
            if v.startswith(reg.lower()) and "test status" in v:
                tgt["status"] = c
            elif v.startswith(reg.lower()) and "test evidence" in v:
                tgt["evidence"] = c
        region_cols[reg] = {"applicable": appl, "web": web, "app": app}
    # UAT3 layout: the region sits in the merged row above ("AMEA", "AUNZ (OHIP)", "EUAM") and the header row repeats
    # "Web Test Status | Web Test Evidence | App Test Status | App Test Evidence" under each region.
    cur = None
    for c in sorted(hdr):
        cur = next((reg for reg in REGIONS if band[c].startswith(reg.lower())), cur) if band[c] else cur
        m = re.match(r"^(web|app) test (status|evidence)$", hdr[c])
        if cur and m:
            region_cols[cur][m.group(1)][m.group(2)] = c
    for alt, name in (("functionality", "sub-journey / functionality"), ("sub-journey", "personalisation type")):
        cols[alt] = cols.get(alt) or first(name)
    c_webstep, c_appstep = first("test step (web)"), first("test step (app)")

    def released(v):
        v = clean(v).lower()
        if v in ("yes", "y") or v.startswith("released"):
            return True
        if v in ("no", "n") or v.startswith("not released"):
            return False
        return any(x.lower() in v for x in live_labels) if v else None

    def on(r, col, stepcol):
        """Applicable to Web/App: the Y/N column, else whether a test-step reference is given."""
        if cols.get(col):
            return clean(ws.cell(r, cols[col]).value).upper().startswith("Y")
        return clean(ws.cell(r, stepcol).value).upper() not in ("", "N/A", "NA") if stepcol else False
    rows, order = {}, []
    for r in range(hdr_row + 1, ws.max_row + 1):
        g = lambda k: clean(ws.cell(r, cols[k]).value) if cols.get(k) else ""
        sid = (g("sub-test case id") or g("test case id")).upper()
        if not UAT2_ID.match(sid):
            continue
        regions = {}
        for reg, rc in region_cols.items():
            regions[reg] = {
                "applicable": clean(ws.cell(r, rc["applicable"]).value).lower() in ("yes", "y") if rc["applicable"] else True,
                "web_status": clean(ws.cell(r, rc["web"]["status"]).value) if rc["web"]["status"] else "",
                "web_evidence": clean(ws.cell(r, rc["web"]["evidence"]).value) if rc["web"]["evidence"] else "",
                "app_status": clean(ws.cell(r, rc["app"]["status"]).value) if rc["app"]["status"] else "",
            }
        rows[sid] = {"row": r, "test_case_id": g("test case id").upper(), "variation": g("variation"),
                     "journey": g("journey"), "sub_journey": g("sub-journey"), "functionality": g("functionality"),
                     "test_case": g("test case"), "user_story": g("user story"),
                     "web": on(r, "applicable to web", c_webstep), "app": on(r, "applicable to app", c_appstep),
                     "regions": regions, "sheet": ws.title,
                     "released": released(ws.cell(r, rel_col).value) if rel_col else None}
        order.append(sid)
    return rows, order, region_cols


# Steps the automated tester cannot do alone. "human" = only a person can do it; "assist" = a person does one action or
# gives an OK, then the runner continues. First match wins; 'prefix' limits a rule to some test case IDs.
LABEL = "Needs human to support"
HUMAN_RULES = [
    ("sms", "human", "SMS - a person with the phone has to check the text message", r".", "NTF-04"),
    ("sms", "human", "SMS - a person with the phone has to check the text message", r"check the phone of the mobile number", None),
    ("payment_records", "human", "The card charge has to be checked in the payment provider's records",
     r"collected from the credit card|payment transaction records", None),
    ("checkout", "human", "Hotel staff must check the booking out in the PMS before the D$ are credited",
     r"wait until the booking is checked out|complete the stay", None),
    ("vpn", "human", "Needs a connection from the right country (or a VPN)", r"\bvpn\b|ip location is in", None),
    ("social", "human", "Needs a real Google / Apple / Facebook account (Google and Facebook credentials not issued yet)",
     r"(valid|select an?|choose an?|using (a|the same)) ?.*\b(google|apple|facebook) account|approve the required (google|apple|facebook)"
     r"|log in to facebook", None),
    ("payment", "human", "Payment - a person enters the test card or wallet details and pays",
     r"complete (the|a) (required )?payment|complete payment|consent and payment\b|complete (a|the) (reservation )?booking\b|pay the rest"
     r"|make the booking described|payment flow\.?$|click confirm & pay|test card|test number|card input|card/expiry|submit the (card|payment)"
     r"|card authentication|click authorized|click pay in the google pay|klarna phone|verification code|complete a booking", None),
    ("gate", "assist", "A person signs in to the partner's staging site", r"\busername:", None),
    ("chat", "assist", "Sends a message to a live support queue - needs the tester's OK", r"^send the message", None),
    ("id_upload", "assist", "A person supplies an ID image, or approves using a dummy one", r"select an approved id image", None),
    ("password", "assist", "A person types the password", r"enter (a|the) valid password|password requirements|set a password", None),
    ("login", "assist", "A person signs in with this test account",
     r"log(ging)? in (using|with|as)\b|complete the login steps|^log in, |sign in again", None),
    ("captcha", "assist", "A person solves the hCaptcha", r"\bh?captcha\b", None),
    ("approval", "assist", "Changes or cancels a booking, or enrols the member - needs the tester's OK",
     r"cancel reservation button|accept the terms & conditions and click the cancel booking|^cancel (the|a) booking"
     r"|^cancel the optional add-on|apply change|^confirm the add-ons|register now|click confirm booking"
     r"|^change the (dates|booking)|^modify the booked|^select the check-in button$|and resulting in a higher booking"
     r"|^select new check-in and check-out dates to increase", None),
    ("inbox", "assist", "A person signs in to the mailbox; the runner then reads and checks the email",
     r"\b(inbox|e-?mail)\b", "NTF"),
]


def human_support(sid, desc, done, links_test=False):
    """Why this step needs a person, or None. 'done' holds the one-time kinds already flagged in this script."""
    t = re.sub(r"\s+", " ", desc).strip().lower()
    if re.match(r"(review|compare|verify|in checkout|close the price)\b", t) and "collected from" not in t:
        t = re.sub(r"pay\w*|book\w*|card\w*", "", t)  # reviewing a price or booking summary is not paying
    for kind, mode, reason, rx, prefix in HUMAN_RULES:
        if prefix and not sid.startswith(prefix):
            continue
        # the mailbox sign-in is needed once per script; "Links and CTAs in the email" scripts start inside the email
        if kind == "inbox" and (kind in done or not (links_test or re.search(rx, t))):
            continue
        if kind != "inbox" and not re.search(rx, t):
            continue
        done.add(kind)
        return {"kind": kind, "mode": mode, "label": LABEL, "reason": reason}
    return None


def read_blocks(ws, aliases, warnings):
    """Script blocks of one steps tab -> {sid: block}. Labels may sit in column A, B or C."""
    def lab(r):
        for c in range(1, 4):
            v = clean(ws.cell(r, c).value)
            if v.endswith(":") or v.lower() in ("step",):
                return c, v.rstrip(":").strip().lower()
        return None, ""
    starts = [(r, c) for r in range(1, ws.max_row + 1) for c, l in [lab(r)] if l == "test case id"]
    out = {}
    for bi, (r0, lc) in enumerate(starts):
        r_end = (starts[bi + 1][0] - 1) if bi + 1 < len(starts) else ws.max_row
        meta, hdr_row = {}, None
        for r in range(r0, min(r0 + 12, r_end + 1)):
            l = clean(ws.cell(r, lc).value).rstrip(":").strip().lower()
            if l == "step":
                hdr_row = r
                break
            if l:
                meta[l] = (clean(ws.cell(r, lc + 1).value), clean(ws.cell(r, lc + 2).value))
        where = "%s row %d" % (ws.title, r0)
        if not hdr_row:
            warnings.append("%s: no 'Step' header row - block skipped" % where)
            continue
        tc_id, polarity = meta.get("test case id", ("", ""))
        sub_id, login_state = meta.get("sub test case id", ("", ""))
        sid = (sub_id or tc_id).upper()
        if sid in aliases:
            warnings.append("%s (%s) mapped to %s via id_aliases" % (sid, where, aliases[sid]))
            sid = aliases[sid]
        if not CASE_ID.match(sid):
            warnings.append("%s: no usable test case ID (%r / %r) - block skipped" % (where, tc_id, sub_id))
            continue
        if sid in out:
            warnings.append("%s appears twice on tab %r (row %d) - second block skipped" % (sid, ws.title, r0))
            continue
        pre = meta.get("pre-test criteria", ("", ""))[0]
        hc = {norm_header(ws.cell(hdr_row, c).value): c for c in range(1, ws.max_column + 1)}
        c_step, c_desc, c_exp = hc.get("step"), hc.get("step description"), hc.get("expected result")
        steps = []
        for r in range(hdr_row + 1, r_end + 1):
            raw = ws.cell(r, c_step).value
            step_no = str(int(raw)) if isinstance(raw, float) else clean(raw)
            desc = clean(ws.cell(r, c_desc).value)
            exp = clean(ws.cell(r, c_exp).value) if c_exp else ""
            if not desc:  # blank rows and stray notes typed into the Step column
                if step_no and not re.match(r"^\d+\*?$", step_no):
                    warnings.append("%s (row %d): note in the Step column ignored: %r" % (sid, r, step_no[:70]))
                continue
            if not step_no:  # unnumbered row: 2 -> 2a, 2b
                base = re.match(r"\d*", steps[-1]["step"]).group(0) if steps else "0"
                step_no = base + "abcdefghij"[sum(1 for x in steps if re.match(r"^%s[a-j]$" % base, x["step"]))]
                warnings.append("%s (row %d): unnumbered step read as %s" % (sid, r, step_no))
            text = " ".join([desc, exp, pre if not steps else ""])
            hints, tiers = flags_for(text)
            vague = [w for w in VAGUE_WORDS if re.search(r"\b%s\b" % re.escape(w), exp.lower())]
            steps.append({"step": step_no, "row": r, "description": desc,
                          "precondition": pre if not steps else "",
                          "expected": {"Desktop": exp, "Webview": exp},
                          "hints": hints, "tiers_mentioned": tiers, "starred": step_no.endswith("*"),
                          "ambiguous_expected": vague})
        nums = [x["step"] for x in steps]
        if len(set(nums)) != len(nums):  # results are stored per step number, so duplicates would overwrite each other
            for i, x in enumerate(steps, 1):
                x["workbook_step"], x["step"] = x["step"], str(i)
            warnings.append("%s: step numbers repeat (%s) - renumbered 1-%d" % (sid, " ".join(nums), len(steps)))
        out[sid] = {"sid": sid, "tc_id": tc_id.upper(), "polarity": polarity, "login_state": login_state, "meta": meta,
                    "pre": pre, "steps": steps, "row": r0, "sheet": ws.title}
    return out


OPEN_FIRST = ["defect raised", "failed", "ready for retest", "business to retest", "unable to test", "test in progress", "passed"]


def merge_regions(refs):
    """Region applicability + human status over every tab that lists the scenario (refs newest first)."""
    out = {}
    for reg in REGIONS:
        newest = [x for x in refs if x["source"] == refs[0]["source"]]
        cell = {"applicable": any(x["regions"][reg]["applicable"] for x in newest), "web_status": "", "web_evidence": "", "app_status": ""}
        for src in dict.fromkeys(x["source"] for x in refs):
            have = [x["regions"][reg] for x in refs if x["source"] == src and x["regions"][reg]["web_status"]]
            if have:
                have.sort(key=lambda h: OPEN_FIRST.index(h["web_status"].lower()) if h["web_status"].lower() in OPEN_FIRST else 99)
                cell.update(web_status=have[0]["web_status"], web_evidence=have[0]["web_evidence"])
                break
        cell["app_status"] = next((x["regions"][reg]["app_status"] for x in refs if x["regions"][reg]["app_status"]), "")
        out[reg] = cell
    return out


def build_script(sid, blk, refs, platform, cfg):
    p = refs[0] if refs else {}
    over = (cfg.get("step_overrides") or {}).get(sid, {})
    meta, done = blk["meta"], set()
    for x in blk["steps"]:
        o = over.get(x["step"], {})
        if o.get("skip"):
            x["skip"] = o["skip"]
        if o.get("note"):
            x["note"] = o["note"]
        x["human"] = ({"kind": "app", "mode": "human", "label": LABEL,
                       "reason": "App only - the automated tester drives the website, not the iOS/Android app"}
                      if platform == "app" else None if o.get("skip") else human_support(sid, x["description"], done, meta.get("test case", ("",))[0].lower().startswith("links and ctas")))
    g = lambda k: meta.get(k, ("", ""))[0]
    app = platform == "app"
    rel = [x["released"] for x in refs if x["released"] is not None and x["source"] == refs[0]["source"]]
    return {
        "id": sid, "id_source": "explicit", "test_case_id": blk["tc_id"], "platform": platform, "round": uat_round(sid),
        "polarity": blk["polarity"], "login_state": blk["login_state"],
        "journey": p.get("journey", ""), "sub_journey": p.get("sub_journey", ""),
        "section": p.get("functionality", g("test component")), "test_case": g("test case") or p.get("test_case", ""),
        "scenario": g("test case") or p.get("test_case", ""), "plan_scenario": p.get("test_case", ""),
        "user_story": g("user story") or p.get("user_story", ""),
        "component": g("test component"), "precondition": blk["pre"],
        "applicable": {"Web": not app and p.get("web", True), "Web Resp": not app and p.get("web", True), "App": app or p.get("app", False)},
        "regions": merge_regions(refs) if refs else {}, "variation": p.get("variation", ""),
        "plan_row": p.get("row"), "plan_sheet": p.get("sheet"), "released": any(rel) if rel else None,
        "plan_refs": [{"source": x["source"], "sheet": x["sheet"], "row": x["row"], "region_columns": x["region_columns"]} for x in refs],
        "plan_columns": {}, "region_columns": p.get("region_columns", {}),
        "source": blk["source"], "script_sheet": blk["sheet"], "block_start_row": blk["row"], "columns": {"groups": {}},
        "steps": blk["steps"],
    }


def parse_uat2(srcs, cfg):
    """Merge every source workbook. A test case listed on several tabs or in several workbooks becomes ONE script: the
    newest workbook supplies the steps, and plan_refs keeps every scenario row so results go back to all of them."""
    warnings, refs, web, app, order = [], {}, {}, {}, []
    live = cfg.get("live_release_labels") or []
    retired = cfg.get("retired_scripts") or {}
    sig = lambda b: [(re.sub(r"\W+", "", x["description"].lower()), re.sub(r"\W+", "", x["expected"]["Desktop"].lower())) for x in b["steps"]]
    for src in srcs:
        key = src.get("key", "main")
        wb = openpyxl.load_workbook(src["path"], data_only=True)
        for n in src["scenarios"] + src["scripts"] + src["app_scripts"]:
            if n not in wb.sheetnames:
                die("Sheet %r not in %s (sheets: %s)" % (n, src["path"].name, ", ".join(wb.sheetnames)))
        aliases = {k.upper(): v.upper() for k, v in (src.get("id_aliases") or {}).items()}
        for n in src["scenarios"]:
            rows, p_order, rcols = read_uat2_scenarios(wb[n], live)
            if not rows:
                warnings.append("Scenario tab %r (%s) has no scenario rows" % (n, key))
            for k in p_order:
                sid = aliases.get(k, k)
                refs.setdefault(sid, []).append(dict(rows[k], source=key, region_columns=rcols))
                order.append(sid)
        mine = {}
        for n in src["scripts"]:
            for sid, b in read_blocks(wb[n], aliases, warnings).items():
                if sid in mine:
                    if sig(b) != sig(mine[sid]):
                        warnings.append("%s differs between tabs %r and %r - the first is used" % (sid, mine[sid]["sheet"], n))
                    continue
                mine[sid] = dict(b, source=key)
        for sid, b in mine.items():
            if sid in web and sig(b) != sig(web[sid]):
                warnings.append("%s was rewritten: steps now come from %s" % (sid, src["path"].name))
            web[sid] = b
        for n in src["app_scripts"]:
            for sid, b in read_blocks(wb[n], aliases, []).items():
                app[sid] = dict(b, source=key)
    rank = {s.get("key", "main"): i for i, s in enumerate(srcs)}
    scripts = []
    for sid in sorted(set(web) | set(refs), key=script_key):
        if sid in retired:
            warnings.append("%s retired: %s" % (sid, retired[sid]))
            continue
        rs = sorted(refs.get(sid, []), key=lambda x: -rank[x["source"]])  # newest workbook first, tab order kept
        newest = [x for x in rs if x["source"] == rs[0]["source"]] if rs else []
        app_only = sid in (cfg.get("app_only_scripts") or []) or (bool(newest) and not any(x["web"] for x in newest)
                                                                  and any(x["app"] for x in newest))
        if app_only:
            if rs[0]["source"] not in (cfg.get("app_only_from") or []):
                warnings.append("%s is app-only and has no web script" % sid)
                continue
            blk = web.get(sid) or app.get(sid)
        else:
            blk = web.get(sid)
        if not blk:
            warnings.append("%s is on a scenario tab but has no script block" % sid)
            continue
        if not rs:
            warnings.append("%s (%s row %d) is not on a scenario tab" % (sid, blk["sheet"], blk["row"]))
        scripts.append(build_script(sid, blk, rs, "app" if app_only else "web", cfg))
    return scripts, warnings


def mask(text):
    """One-line step text without the passwords and card numbers some workbook steps contain."""
    t = re.sub(r"\s+", " ", text)
    t = re.sub(r"(?i)(password\s*[:=]\s*)\S+", r"\1(see workbook)", t)
    return re.sub(r"\b(?:\d{4}[ -]?){3}\d{3,4}\b", "(test card - see workbook)", t)


def write_needs_human(path, scripts):
    """Checklist of everything a person has to do, grouped by reason."""
    L = ["# %s" % LABEL, "", "Generated %s. Steps not listed here can be run by the automated tester." % now_iso()[:10], ""]
    app = [s for s in scripts if s["platform"] == "app"]
    webs = [s for s in scripts if s["platform"] != "app"]
    L += ["## Summary", "", "| Group | Scripts | Steps |", "|---|---|---|",
          "| App only - every step is manual | %d | %d |" % (len(app), sum(len(s["steps"]) for s in app))]
    kinds = {}
    for s in webs:
        for x in s["steps"]:
            if x.get("human"):
                kinds.setdefault((x["human"]["mode"], x["human"]["kind"], x["human"]["reason"]), []).append((s, x))
    for (mode, kind, reason), it in sorted(kinds.items(), key=lambda k: (k[0][0] != "human", k[0][1])):
        L.append("| %s (%s) | %d | %d |" % (reason, "person does it" if mode == "human" else "person helps, tester continues",
                                             len({s["id"] for s, _ in it}), len(it)))
    for (mode, kind, reason), it in sorted(kinds.items(), key=lambda k: (k[0][0] != "human", k[0][1])):
        L += ["", "## %s" % reason, "", "| Script | Step | What to do |", "|---|---|---|"]
        L += ["| %s | %s | %s |" % (s["id"], x["step"], mask(x["description"])[:170].replace("|", "/")) for s, x in it]
    L += ["", "## App only", "", "| Script | Steps | Test case |", "|---|---|---|"]
    L += ["| %s | %d | %s |" % (s["id"], len(s["steps"]), s["scenario"].replace("|", "/").replace("\n", " ")) for s in app]
    sk = [(s, x) for s in scripts for x in s["steps"] if x.get("skip")]
    if sk:
        L += ["", "## Steps skipped because the workbook is wrong", ""] + ["- **%s step %s**: %s" % (s["id"], x["step"], x["skip"]) for s, x in sk]
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")


def write_report(path, scripts, warnings, wb_path):
    lines = ["# Parse report", "", "- Workbook: `%s`" % wb_path, "- Parsed: %s" % now_iso(),
             "- Scripts: %d, steps: %d" % (len(scripts), sum(len(s["steps"]) for s in scripts)), ""]
    lines += ["## Warnings", ""] + (["- " + w for w in warnings] or ["- none"]) + [""]
    inferred = [s for s in scripts if s["id_source"] != "explicit"]
    lines += ["## Script IDs recovered from broken `#REF!` cells (please spot-check)", "",
              "| ID | Component in script sheet | Scenario in plan sheet |", "|---|---|---|"]
    lines += ["| %s | %s | %s |" % (s["id"], s["component"], s["plan_scenario"]) for s in inferred]
    lines += ["", "## Scripts", "", "| ID | Journey | Steps | Web | Web Resp | Ambiguous expected | Human-only hints |",
              "|---|---|---|---|---|---|---|"]
    for s in scripts:
        amb = sum(1 for st in s["steps"] if st["ambiguous_expected"])
        hum = sorted({h for st in s["steps"] for h in st["hints"]
                      if h in ("payment", "otp_or_email_verification", "social_login", "biometric", "captcha", "native_app")})
        lines.append("| %s | %s | %d | %s | %s | %d | %s |" % (
            s["id"], s["journey"], len(s["steps"]), "Y" if s["applicable"].get("Web") else "N",
            "Y" if s["applicable"].get("Web Resp") else "N", amb, ", ".join(hum)))
    if any(s.get("regions") for s in scripts):
        lines += ["", "## Region applicability and current web status (from the scenario sheet)", "",
                  "| ID | Test case | AMEA | AUNZ | EUAM |", "|---|---|---|---|---|"]
        for s in scripts:
            cell = lambda r: ("-" if not s["regions"].get(r, {}).get("applicable", True)
                              else (s["regions"].get(r, {}).get("web_status") or "(blank)"))
            lines.append("| %s | %s | %s | %s | %s |" % (s["id"], s["scenario"][:70], cell("AMEA"), cell("AUNZ"), cell("EUAM")))
    lines += ["", "## Ambiguous expected results (tester should agree a concrete pass rule)", ""]
    for s in scripts:
        for st in s["steps"]:
            if st["ambiguous_expected"]:
                lines.append("- **%s step %s** - \"%s\" (words: %s)" % (
                    s["id"], st["step"], st["expected"].get("Desktop", "")[:160], ", ".join(st["ambiguous_expected"])))
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ws")
    ap.add_argument("--workbook")
    a = ap.parse_args()
    ws = find_workspace(a.ws)
    cfg = load_config(ws)
    if cfg.get("layout") == "uat2":
        srcs = sources(ws, cfg)
        if a.workbook:
            srcs[-1]["path"] = Path(a.workbook).resolve()
        wb_path = ", ".join(str(x["path"]) for x in srcs)
        scripts, warnings = parse_uat2(srcs, cfg)
        names = " + ".join(x["path"].name for x in srcs)
    else:
        wb_path = Path(a.workbook).resolve() if a.workbook else workbook_path(ws, cfg)
        scripts, warnings = parse(wb_path, cfg)
        names = wb_path.name
    out = ws / "tests"
    out.mkdir(exist_ok=True)
    for pat in ("Test-Script-*.json", "UAT*-*.json", "NTF-*.json"):
        for old in out.glob(pat):
            old.unlink()
    save_json(out / "tests.json", {"workbook": str(wb_path), "parsed_at": now_iso(),
                                   "scripts": scripts, "warnings": warnings})
    for s in scripts:
        save_json(out / ("%s.json" % s["id"]), s)
    write_report(out / "parse_report.md", scripts, warnings, wb_path)
    if cfg.get("layout") == "uat2":
        write_needs_human(out / "needs_human.md", scripts)
    print("Parsed %d scripts / %d steps from %s" % (len(scripts), sum(len(s["steps"]) for s in scripts), names))
    print("IDs recovered from #REF! cells: %d" % sum(1 for s in scripts if s["id_source"] != "explicit"))
    print("Steps with ambiguous expected results: %d" % sum(1 for s in scripts for st in s["steps"] if st["ambiguous_expected"]))
    print("Warnings: %d  -> see %s" % (len(warnings), out / "parse_report.md"))


if __name__ == "__main__":
    main()
