#!/usr/bin/env python3
"""Jira Cloud access for the UAT tester: test-lead authentication, ticket preview, and confirmed filing.

The TEST LEAD authenticates with their own Jira account. The API token is typed by the test lead in their own
terminal (hidden prompt) and stored in the macOS Keychain - never in the plugin, the workspace, chat or tickets.

Commands (run from the workspace or pass --ws):
  login                       [TEST LEAD, own terminal] asks site URL, email and API token, verifies them against
                              Jira, checks PROJ create/assign permission, stores the token in the Keychain
  whoami                      shows which Jira account is authenticated and its project permissions
  logout                      removes the stored token and session
  preview DEF-0001 [...] [--assignee EMAIL|NAME|me]
                              renders each ticket exactly as it would be filed + the assignee - no changes in Jira
  simulate DEF-0001 [...] [--assignee ...]
                              smoke test without Jira access: renders the ticket and the exact REST calls that
                              would be sent (no network, works for drafts too)
  file DEF-0001 [...] --assignee EMAIL|NAME|me --confirm
                              creates the approved tickets, uploads screenshots, assigns them and marks them filed.
                              Refuses without --confirm, without login, or for defects that are not approved.

Credential fallback (CI / no Keychain): JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN environment variables set by the
test lead themselves.
"""
import argparse
import base64
import getpass
import json
import mimetypes
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uat_common import die, find_workspace, load_config, load_json, now_iso, save_json, script_label  # noqa: E402
import uat_defects as D  # noqa: E402

KEYCHAIN_SERVICE = "web-uat-companion-jira"


# ---------------------------------------------------------------- credentials
def session_path(ws):
    return ws / "config" / "jira.local.json"   # *.local.json is gitignored; holds NO token


def keychain_get(email):
    try:
        out = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", email, "-w"],
                             capture_output=True, text=True)
        return out.stdout.strip() if out.returncode == 0 else None
    except FileNotFoundError:
        return None


def keychain_set(email, token):
    r = subprocess.run(["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", email, "-w", token],
                       capture_output=True, text=True)
    return r.returncode == 0


def keychain_delete(email):
    subprocess.run(["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", email],
                   capture_output=True, text=True)


def credentials(ws):
    """(base_url, email, token, source) or None. Never printed."""
    if os.environ.get("JIRA_BASE_URL") and os.environ.get("JIRA_EMAIL") and os.environ.get("JIRA_API_TOKEN"):
        return os.environ["JIRA_BASE_URL"].rstrip("/"), os.environ["JIRA_EMAIL"], os.environ["JIRA_API_TOKEN"], "env"
    sess = load_json(session_path(ws), default={})
    if sess.get("email") and sess.get("base_url"):
        tok = keychain_get(sess["email"])
        if tok:
            return sess["base_url"].rstrip("/"), sess["email"], tok, "keychain"
    return None


def api(creds, method, path, body=None, raw=None, headers=None):
    base, email, token, _ = creds
    h = {"Authorization": "Basic " + base64.b64encode(("%s:%s" % (email, token)).encode()).decode(),
         "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    if raw is not None:
        data = raw
    h.update(headers or {})
    req = urllib.request.Request(base + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            txt = r.read().decode() or "{}"
            return r.status, json.loads(txt) if txt.strip().startswith(("{", "[")) else txt
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(txt)
        except ValueError:
            return e.code, txt[:500]


def require_login(ws, cfg):
    creds = credentials(ws)
    if not creds:
        die("No Jira account is authenticated. The TEST LEAD must run, in their own terminal:\n"
            "  python3 %s --ws %s login\n(the API token is typed there, hidden, and kept in the macOS Keychain)"
            % (Path(__file__).resolve(), ws))
    st, me = api(creds, "GET", "/rest/api/2/myself")
    if st != 200:
        die("Stored Jira credentials were rejected (HTTP %s). The test lead should run 'login' again." % st)
    return creds, me


def permissions(creds, project):
    st, p = api(creds, "GET", "/rest/api/2/mypermissions?projectKey=%s&permissions=CREATE_ISSUES,ASSIGN_ISSUES,CREATE_ATTACHMENTS"
                % urllib.parse.quote(project))
    if st != 200:
        return {}
    return {k: v.get("havePermission") for k, v in p.get("permissions", {}).items()}


# ---------------------------------------------------------------- commands
def cmd_login(ws, cfg, a):
    if not sys.stdin.isatty():
        die("login must be run by the test lead in their own terminal (it asks for the API token with a hidden prompt).")
    j = cfg["jira"]
    default = j.get("base_url", "https://your-company.atlassian.net")
    print("Jira login for the UAT test lead. Your API token is stored only in the macOS Keychain (%s)." % KEYCHAIN_SERVICE)
    print("Create a token at https://id.atlassian.com/manage-profile/security/api-tokens\n")
    base = (input("Jira site URL [%s]: " % default).strip() or default).rstrip("/")
    email = input("Your Atlassian account email: ").strip()
    token = getpass.getpass("API token (hidden): ").strip()
    if not (email and token):
        die("Email and token are required.")
    creds = (base, email, token, "prompt")
    st, me = api(creds, "GET", "/rest/api/2/myself")
    if st != 200:
        die("Jira rejected these credentials (HTTP %s). Nothing was stored." % st)
    perms = permissions(creds, j["project_key"])
    if not keychain_set(email, token):
        die("Could not store the token in the Keychain. Use the JIRA_* environment variables instead.")
    save_json(session_path(ws), {"base_url": base, "email": email, "display_name": me.get("displayName"),
                                 "account_id": me.get("accountId"), "verified_at": now_iso(),
                                 "project": j["project_key"], "permissions": perms})
    print("\nAuthenticated as %s <%s> on %s" % (me.get("displayName"), me.get("emailAddress") or email, base))
    print("Project %s permissions: %s" % (j["project_key"], ", ".join("%s=%s" % kv for kv in perms.items()) or "unknown"))


def cmd_whoami(ws, cfg, a):
    creds = credentials(ws)
    if not creds:
        print("NOT AUTHENTICATED - no Jira account is logged in for this workspace.")
        print("The test lead runs in their own terminal:  python3 %s --ws %s login" % (Path(__file__).resolve(), ws))
        sys.exit(2)
    creds, me = require_login(ws, cfg)
    perms = permissions(creds, cfg["jira"]["project_key"])
    print("Authenticated (%s) as %s <%s> on %s" % (creds[3], me.get("displayName"), me.get("emailAddress") or creds[1], creds[0]))
    print("Project %s: %s" % (cfg["jira"]["project_key"], ", ".join("%s=%s" % kv for kv in perms.items()) or "no permission data"))


def cmd_logout(ws, cfg, a):
    sess = load_json(session_path(ws), default={})
    if sess.get("email"):
        keychain_delete(sess["email"])
    if session_path(ws).exists():
        session_path(ws).unlink()
    print("Logged out (Keychain item and session removed).")


JOURNEYS = ["Login", "Loyalty", "Discovery", "Search", "Booking", "Payment", "Explore", "Pre-Arrival", "In Stay",
            "Post Stay", "Notifications", "Others"]


def required_fields(cfg, d):
    """Select fields the Jira project makes mandatory: [(name, value or [values])]. Override in config with
    jira.user_journey_field {name, map, options} and jira.platform_field {name, map}."""
    j = cfg["jira"]
    uj, pf = j.get("user_journey_field"), j.get("platform_field")
    out = []
    if uj:
        key = lambda x: "".join(c for c in (x or "").lower() if c.isalnum())
        raw = (uj.get("map") or {}).get(d.get("journey"), d.get("journey"))
        out.append((uj["name"], next((o for o in uj.get("options") or JOURNEYS if key(o) == key(raw)), "Others")))
    if pf:
        vals = []
        for v in d.get("viewports", []):
            m = (pf.get("map") or {}).get(v)
            vals += m if isinstance(m, list) else [m] if m else []
        out.append((pf["name"], list(dict.fromkeys(vals))))
    return out


def select_value(v):
    return [{"value": x} for x in v] if isinstance(v, list) else {"value": v}


def ticket(ws, cfg, d):
    j = cfg["jira"]
    md = D.build_markdown(d, cfg, ws)
    return {
        "summary": D.full_title(d, cfg),
        "project": j["project_key"], "issue_type": j.get("issue_type", "Bug"), "parent": D.jira_for(d["script"], cfg)["parent_epic"],
        "priority": d["priority"],
        "labels": list(dict.fromkeys(D.jira_for(d["script"], cfg)["labels"] + [script_label(d["script"]), "type-%s" % (d.get("category") or "FE")])),
        "region_field": {"name": j["tester_region_field"]["name"], "value": d.get("region") or j["tester_region_field"]["value"]}
        if j.get("tester_region_field") else None,
        "required_fields": required_fields(cfg, d),
        "description_markdown": md, "description_wiki": D.md_to_jira(md),
        "attachments": [str((ws / p).resolve()) for p in d["evidence"]],
    }


def resolve_assignee(creds, me, q):
    if not q:
        return None
    if q.lower() == "me":
        return {"accountId": me.get("accountId"), "displayName": me.get("displayName")}
    st, users = api(creds, "GET", "/rest/api/2/user/search?query=%s" % urllib.parse.quote(q))
    users = users if st == 200 and isinstance(users, list) else []
    if len(users) != 1:
        die("Assignee %r matched %d Jira users - use the exact email. %s" % (
            q, len(users), "; ".join(u.get("displayName", "?") for u in users[:5])))
    return {"accountId": users[0]["accountId"], "displayName": users[0].get("displayName")}


def print_ticket(t, assignee_label):
    print("=" * 100)
    print("TITLE:     %s" % t["summary"])
    print("PROJECT:   %s · %s · parent %s · priority %s" % (t["project"], t["issue_type"], t["parent"], t["priority"]))
    print("ASSIGNEE:  %s" % assignee_label)
    print("LABELS:    %s" % ", ".join(t["labels"]))
    if t["region_field"]:
        print("FIELD:     %s = %s" % (t["region_field"]["name"], t["region_field"]["value"]))
    for name, v in t["required_fields"]:
        print("FIELD:     %s = %s" % (name, ", ".join(v) if isinstance(v, list) else v))
    print("ATTACH:    %d file(s): %s" % (len(t["attachments"]), ", ".join(Path(p).name for p in t["attachments"]) or "-"))
    print("-" * 100)
    print(t["description_markdown"])


def load_defects(ws, ids):
    reg = D.load_reg(ws)
    return reg, [D.get(reg, i) for i in ids]


def cmd_preview(ws, cfg, a):
    creds = credentials(ws)
    me, assignee = {}, None
    if creds:
        creds, me = require_login(ws, cfg)
        assignee = resolve_assignee(creds, me, a.assignee)
    reg, ds = load_defects(ws, a.ids)
    for d in ds:
        if d["status"] != "approved":
            print("NOTE: %s is '%s' - it must be approved before it can be filed." % (d["id"], d["status"]))
        lab = ("%s (%s)" % (assignee["displayName"], assignee["accountId"]) if assignee else
               (a.assignee + " (resolved after login)" if a.assignee else "unassigned"))
        print_ticket(ticket(ws, cfg, d), lab)
    print("=" * 100)
    print("Preview only - nothing was created. To file: file %s --assignee <who> --confirm (after the user confirms)."
          % " ".join(a.ids))


def cmd_simulate(ws, cfg, a):
    """No network. Shows the authentication gate, the rendered ticket and the REST calls 'file' would make."""
    creds = credentials(ws)
    print("STEP 1 - Jira authentication check")
    if creds:
        sess = load_json(session_path(ws), default={})
        print("  credentials present (%s) for %s - 'file' would verify them with GET /rest/api/2/myself" % (
            creds[3], sess.get("display_name") or creds[1]))
    else:
        print("  NOT AUTHENTICATED - 'file' would stop here and ask the test lead to run 'login' in their own terminal.")
        print("  (simulation continues without Jira access)")
    reg, ds = load_defects(ws, a.ids)
    for d in ds:
        t = ticket(ws, cfg, d)
        print("\nSTEP 2 - Ticket preview shown to the user for confirmation (%s)" % d["id"])
        print_ticket(t, (a.assignee or "unassigned") + " (looked up with GET /rest/api/2/user/search)")
        print("\nSTEP 3 - Requests 'file --confirm' would send (only after the user confirms in chat)")
        fields = {"project": {"key": t["project"]}, "issuetype": {"name": t["issue_type"]}, "summary": t["summary"],
                  "description": t["description_wiki"][:400] + ("... [%d chars total]" % len(t["description_wiki"])),
                  "priority": {"name": t["priority"]}, "labels": t["labels"]}
        if t["parent"]:
            fields["parent"] = {"key": t["parent"]}
        if t["region_field"]:
            fields["customfield_<id of '%s'>" % t["region_field"]["name"]] = {"value": t["region_field"]["value"]}
        for name, v in t["required_fields"]:
            fields["customfield_<id of '%s'>" % name] = select_value(v)
        print("  POST /rest/api/2/issue")
        print("  " + json.dumps({"fields": fields}, ensure_ascii=False, indent=2).replace("\n", "\n  "))
        print("  POST /rest/api/2/issue/<NEW-KEY>/attachments  (%d file(s))" % len(t["attachments"]))
        print("  PUT  /rest/api/2/issue/<NEW-KEY>/assignee  {\"accountId\": \"<%s>\"}" % (a.assignee or "assignee"))
        print("  then: uat_defects.py mark-filed %s <NEW-KEY>" % d["id"])
        if d["status"] != "approved":
            print("  NOTE: %s is '%s' - 'file' refuses until it is approved." % (d["id"], d["status"]))
    print("\nSimulation finished - no request was sent and the defect registry was not changed.")


def field_id(creds, name):
    st, fields = api(creds, "GET", "/rest/api/2/field")
    if st == 200:
        for f in fields:
            if f.get("name", "").strip().lower() == name.strip().lower():
                return f["id"]
    return None


def attach(creds, key, paths):
    boundary, body, n = uuid.uuid4().hex, b"", 0
    for p in map(Path, paths):
        if not p.exists():
            continue
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        body += ("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n"
                 % (boundary, p.name, ctype)).encode() + p.read_bytes() + b"\r\n"
        n += 1
    if not n:
        return 0, 200
    body += ("--%s--\r\n" % boundary).encode()
    st, _ = api(creds, "POST", "/rest/api/2/issue/%s/attachments" % key, raw=body,
                headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary, "X-Atlassian-Token": "no-check"})
    return n, st


def cmd_file(ws, cfg, a):
    if not a.confirm:
        die("Refusing to create tickets without --confirm. Run 'preview' first and get the user's go-ahead.")
    creds, me = require_login(ws, cfg)
    j = cfg["jira"]
    perms = permissions(creds, j["project_key"])
    if perms and not perms.get("CREATE_ISSUES"):
        die("%s cannot create issues in %s." % (me.get("displayName"), j["project_key"]))
    assignee = resolve_assignee(creds, me, a.assignee)
    if assignee and perms and not perms.get("ASSIGN_ISSUES"):
        die("%s cannot assign issues in %s." % (me.get("displayName"), j["project_key"]))
    reg, ds = load_defects(ws, a.ids)
    bad = [d["id"] for d in ds if d["status"] != "approved"]
    if bad:
        die("Not approved (approve first): %s" % ", ".join(bad))
    rid = field_id(creds, j["tester_region_field"]["name"]) if j.get("tester_region_field") else None
    for d in ds:
        t = ticket(ws, cfg, d)
        fields = {"project": {"key": t["project"]}, "issuetype": {"name": t["issue_type"]}, "summary": t["summary"],
                  "description": t["description_wiki"], "priority": {"name": t["priority"]}, "labels": t["labels"]}
        if t["parent"]:
            fields["parent"] = {"key": t["parent"]}
        if rid and t["region_field"]:
            fields[rid] = {"value": t["region_field"]["value"]}
        for name, v in t["required_fields"]:
            # names are not unique in Jira (PROJ has two "Platform" fields), so a configured id wins
            fid = next((c["id"] for c in (j.get("user_journey_field"), j.get("platform_field"))
                        if c and c["name"] == name and c.get("id")), None) or field_id(creds, name)
            if fid and v:
                fields[fid] = select_value(v)
        st, res = api(creds, "POST", "/rest/api/2/issue", body={"fields": fields})
        if st not in (200, 201):
            print("FAILED %s: HTTP %s %s" % (d["id"], st, json.dumps(res)[:400]))
            continue
        key = res["key"]
        n, ast = attach(creds, key, t["attachments"])
        asg = "unassigned"
        if assignee:
            s2, _ = api(creds, "PUT", "/rest/api/2/issue/%s/assignee" % key, body={"accountId": assignee["accountId"]})
            asg = assignee["displayName"] if s2 in (200, 204) else "assign FAILED (HTTP %s)" % s2
        d.update(status="filed", jira_key=key, filed_at=now_iso(), filed_by=me.get("displayName"),
                 assignee=assignee["displayName"] if assignee else None)
        D.save_json(D.reg_path(ws), reg)
        D.refresh_outputs(ws, cfg, reg, [d])
        print("%s -> %s/browse/%s · %d attachment(s)%s · assignee: %s" % (
            d["id"], creds[0], key, n, "" if ast in (200, 201) else " (upload HTTP %s)" % ast, asg))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ws")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login"); sub.add_parser("whoami"); sub.add_parser("logout")
    for c in ("preview", "simulate", "file"):
        p = sub.add_parser(c); p.add_argument("ids", nargs="+"); p.add_argument("--assignee")
        if c == "file":
            p.add_argument("--confirm", action="store_true", help="required: the user has confirmed these tickets")
    a = ap.parse_args()
    ws = find_workspace(a.ws)
    cfg = load_config(ws)
    {"login": cmd_login, "whoami": cmd_whoami, "logout": cmd_logout, "preview": cmd_preview,
     "simulate": cmd_simulate, "file": cmd_file}[a.cmd](ws, cfg, a)


if __name__ == "__main__":
    main()
