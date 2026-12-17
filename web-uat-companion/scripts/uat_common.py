"""Shared helpers for the web-uat-companion scripts (Python 3.9+, stdlib + openpyxl)."""
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

CONFIG_REL = Path("config") / "uat.config.json"


def die(msg, code=1):
    print("ERROR: " + msg, file=sys.stderr)
    sys.exit(code)


def find_workspace(explicit=None):
    """Workspace = folder containing config/uat.config.json.
    Order: --ws arg, $UAT_WORKSPACE, cwd and its parents, ./uat-workspace, ./UAT-Automation/uat-workspace."""
    cands = []
    if explicit:
        cands.append(Path(explicit))
    if os.environ.get("UAT_WORKSPACE"):
        cands.append(Path(os.environ["UAT_WORKSPACE"]))
    cwd = Path.cwd()
    cands += [cwd, *cwd.parents]
    cands += [cwd / "uat-workspace", cwd / "UAT-Automation" / "uat-workspace"]
    for c in cands:
        if (c / CONFIG_REL).is_file():
            return c.resolve()
    die("Could not find a UAT workspace (a folder with config/uat.config.json). "
        "Pass --ws <path> or set UAT_WORKSPACE.")


def load_json(path, default=None):
    p = Path(path)
    if not p.exists():
        if default is not None:
            return default
        die("Missing file: %s" % p)
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, default=str)
    tmp.replace(p)


def load_config(ws):
    return load_json(Path(ws) / CONFIG_REL)


def workbook_path(ws, cfg):
    p = Path(cfg["source_workbook"])
    if not p.is_absolute():
        p = (Path(ws) / p).resolve()
    if not p.exists():
        die("Source workbook not found: %s (set source_workbook in config/uat.config.json)" % p)
    return p


def now_iso():
    return datetime.now().replace(microsecond=0).isoformat()


def clean(v):
    """Normalise a cell value to a stripped string ('' for empty / broken formulas)."""
    if v is None:
        return ""
    s = str(v).strip()
    if s.startswith("=") or "#REF!" in s:
        return ""
    return re.sub(r"[ \t]+", " ", s)


# Test case IDs: UAT1-006-01, UAT2-024, UAT3-012-02, NTF-03-06 (notifications), and the pilot's Test-Script-009.
CASE_ID = re.compile(r"^(?:UAT\d+|NTF)-\d+(?:-\d+){0,2}$", re.I)
_PREFIX = re.compile(r"^(UAT\d+|NTF)-", re.I)


def id_prefix(script_id):
    """'UAT3-012-02' -> 'UAT3', 'NTF-01-01' -> 'NTF', pilot scripts -> ''."""
    m = _PREFIX.match(script_id or "")
    return m.group(1).upper() if m else ""


def script_num(script_id):
    """Test case number after the prefix: Test-Script-009 -> 9, UAT2-001-02 -> 1, NTF-03-06 -> 3."""
    m = re.search(r"(\d+)", _PREFIX.sub("", script_id or ""))
    return int(m.group(1)) if m else -1


def script_key(script_id):
    """Sort key: pilot, UAT1, UAT2, UAT3, then NTF; inside a prefix by number and sub-number."""
    pre = id_prefix(script_id)
    rank = 99 if pre == "NTF" else int(pre[3:]) if pre else 0
    return (rank,) + (tuple(int(x) for x in re.findall(r"\d+", _PREFIX.sub("", script_id or ""))) or (-1,))


def step_key(step):
    """Sort key for step numbers, including '2a'."""
    m = re.match(r"\D*(\d+)(.*)", str(step or ""))
    return (int(m.group(1)), m.group(2)) if m else (9999, str(step))


def uat_round(script_id):
    """UAT round as the test lead defines it: UAT1 = R1, UAT2 = R2, UAT3 and its notifications (NTF) = R3.
    The pilot scripts (Test-Script-nnn) were part of UAT Cycle 2."""
    pre = id_prefix(script_id)
    return "R3" if pre == "NTF" else ("R" + pre[3:]) if pre else "R2"


def sources(ws, cfg):
    """Workbooks the scripts come from, oldest first. Config 'sources' = [{key, workbook, scenarios, scripts,
    app_scripts, id_aliases, from}]; without it, the single source_workbook/sheets setting is used."""
    out = []
    for src in cfg.get("sources") or [{"key": "main", "workbook": cfg["source_workbook"],
                                       "scenarios": cfg["sheets"].get("scenarios"), "scripts": cfg["sheets"]["scripts"],
                                       "id_aliases": cfg.get("id_aliases")}]:
        src = dict(src)
        for k in ("scenarios", "scripts", "app_scripts"):
            v = src.get(k) or []
            src[k] = [v] if isinstance(v, str) else list(v)
        src["path"] = workbook_path(ws, {"source_workbook": src["workbook"]})
        out.append(src)
    return out


def script_label(script_id):
    """Jira label for a script ID."""
    if re.match(r"^Test-Script-", script_id or "", re.I):
        return "Test-Script-%03d" % script_num(script_id)
    return re.sub(r"[^A-Za-z0-9_-]", "-", script_id or "")


def expand_selection(sel, all_ids):
    """Select IDs present in all_ids (order preserved).
    '001-016,020'      -> by test-case number (Test-Script-001..016, or UAT2-001-* .. UAT2-016-*)
                          (plain numbers never select UAT1/UAT3/NTF - name those with their prefix)
    'UAT2-001-02'      -> that exact sub test case;  'UAT2-024' -> every sub ID of UAT2-024
    'UAT3' or 'NTF'    -> every script with that prefix
    'all'              -> everything"""
    if not sel or sel.strip().lower() == "all":
        return list(all_ids)
    wanted, exact = set(), set()
    for part in re.split(r"[,\s]+", sel.strip()):
        if not part:
            continue
        if CASE_ID.match(part) or re.match(r"^(UAT\d+|NTF)$", part, re.I):
            exact.add(part.upper())
            continue
        m = re.match(r"^(?:Test-Script-)?(\d+)\s*(?:-|\.\.)\s*(?:Test-Script-)?(\d+)$", part, re.I)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            wanted.update(range(min(a, b), max(a, b) + 1))
        else:
            n = script_num(part)
            if n < 0:
                die("Cannot understand script selection: %r" % part)
            wanted.add(n)

    def hit(i):
        u = i.upper()
        return ((id_prefix(i) in ("", "UAT2") and script_num(i) in wanted) or u in exact or any(u.startswith(e + "-") for e in exact))
    return [i for i in all_ids if hit(i)]
