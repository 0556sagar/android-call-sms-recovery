#!/usr/bin/env python3
"""
Android Call Log & SMS Recovery Tool (Non-Rooted Devices)
==========================================================
HONEST SCOPE: On a non-rooted Android phone, records deleted from the
device CANNOT be pulled back out of the device's databases — they are
not readable without root. What this tool does is work every REALISTIC
recovery path that does not need root:

  1. --adb      Export the call log / SMS that is still on the device
                (via ADB content providers) -> PDF/CSV/JSON
  2. --xml      Parse "SMS Backup & Restore" XML backups. Messages and
                calls that were LATER deleted from the phone survive
                here — this is the most common real "recovery".
  3. --notifs   Dump Android's notification history over ADB and extract
                SMS-like notifications. Recently deleted SMS often show
                up here (Android 11+, short retention window).
  4. --db       Read a copied calllog/mmssms SQLite database, if you
                obtained one from a backup or a rooted moment.
  5. --takeout  Parse Google Takeout "Calls" CSV exports (Google Fi/Voice).

Google Drive backup restore and carrier CDR requests are manual steps —
see README.md for exact steps.

This tool is for recovering YOUR OWN data (or data you are authorized
to access). It is not a monitoring tool.
"""

import argparse
import csv
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime

try:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, PageBreak
    )
except ImportError:
    print("reportlab not installed.  Run:  pip install reportlab")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Column definitions  (key, human-readable header)
# ---------------------------------------------------------------------------
CALL_LOG_COLUMNS = [
    ("number",       "Phone Number"),
    ("date",         "Date & Time"),
    ("duration",     "Duration"),
    ("type",         "Call Type"),
    ("name",         "Contact Name"),
    ("subscription", "SIM"),
]

SMS_COLUMNS = [
    ("address", "Sender / Receiver"),
    ("date",    "Date & Time"),
    ("body",    "Message Body"),
    ("type",    "Message Type"),
    ("read",    "Read?"),
    ("locked",  "Locked?"),
]

NOTIF_COLUMNS = [
    ("date", "Time"),
    ("text", "Notification Text (possible SMS)"),
]

CALL_TYPE_MAP = {
    1: "Incoming", 2: "Outgoing", 3: "Missed", 4: "Voicemail",
    5: "Rejected", 6: "Blocked", 7: "Answered Externally",
}

SMS_TYPE_MAP = {
    1: "Received", 2: "Sent", 3: "Draft", 4: "Outbox",
    5: "Failed", 6: "Queued",
}


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------
def ms_to_datetime(ms) -> str:
    """Epoch milliseconds -> readable date string."""
    try:
        return datetime.fromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return str(ms)


def format_duration(secs) -> str:
    try:
        s = int(secs)
        h, rem = divmod(s, 3600)
        m, sec = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"
    except (TypeError, ValueError):
        return str(secs)


def human_readable(rows: list[dict], columns, kind: str) -> list[list[str]]:
    """Convert raw dicts into formatted strings matching the column spec."""
    out = []
    for r in rows:
        row_out = []
        for key, _ in columns:
            v = r.get(key, "")
            if key == "date":
                v = ms_to_datetime(v)
            elif key == "duration" and kind == "calls":
                v = format_duration(v)
            elif key == "type" and kind == "calls":
                v = CALL_TYPE_MAP.get(int(v) if str(v).isdigit() else -1, v)
            elif key == "type" and kind == "sms":
                v = SMS_TYPE_MAP.get(int(v) if str(v).isdigit() else -1, v)
            elif key in ("read", "locked"):
                v = "Yes" if str(v) == "1" else "No"
            row_out.append("" if v is None else str(v))
        out.append(row_out)
    return out


# ---------------------------------------------------------------------------
# ADB helpers
# ---------------------------------------------------------------------------
def adb_available() -> bool:
    try:
        out = subprocess.run(
            ["adb", "devices"],
            capture_output=True, text=True, check=True, timeout=10,
        ).stdout
        for line in out.splitlines()[1:]:
            if line.strip() and not line.startswith("List of devices") \
               and "offline" not in line and "unauthorized" not in line:
                return True
        return False
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False


def _parse_content_row(s: str) -> dict:
    """Parse one 'Row: 0 key=val, key=val' payload into a dict.

    Splits on ', <word>=' boundaries so values containing commas survive.
    """
    entry = {}
    for pair in re.split(r",\s*(?=\w+=)", s):
        if "=" in pair:
            k, _, v = pair.partition("=")
            entry[k.strip()] = v.strip()
    return entry


def adb_content_query(uri: str, projection: list[str], sort: str = "") -> list[dict]:
    cmd = ["adb", "shell", "content", "query", "--uri", uri,
           "--projection", ":".join(projection)]
    if sort:
        cmd += ["--sort", sort]
    raw = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    rows = []
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("Row:"):
            # drop the leading "Row: 0 " part
            payload = line.split(" ", 2)[2] if line.count(" ") >= 2 else ""
            rows.append(_parse_content_row(payload))
    return rows


def fetch_call_logs() -> list[dict]:
    if not adb_available():
        raise RuntimeError("No ADB device connected (run: adb devices).")
    return adb_content_query(
        "content://call_log/calls",
        [c[0] for c in CALL_LOG_COLUMNS],
        sort="date DESC",
    )


def fetch_sms() -> list[dict]:
    if not adb_available():
        raise RuntimeError("No ADB device connected (run: adb devices).")
    return adb_content_query(
        "content://sms",
        [c[0] for c in SMS_COLUMNS],
        sort="date DESC",
    )


def fetch_notifications() -> list[dict]:
    """
    Dump notification history via `adb shell dumpsys notification --noredact`
    and extract SMS-like texts. HEURISTIC: notification history only keeps a
    short, device-dependent window, and format varies across OEMs. Anything
    found here should be verified manually.
    """
    if not adb_available():
        raise RuntimeError("No ADB device connected (run: adb devices).")
    out = subprocess.run(
        ["adb", "shell", "dumpsys", "notification", "--noredact"],
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout

    notifs, when = [], None
    for line in out.splitlines():
        ls = line.strip()
        m = re.search(r"\b(?:mWhen|mPostTime)=(-?\d+)", ls)
        if m:
            when = m.group(1)
            continue
        m = re.search(r"(?:android\.text|tickerText)=(.*)$", ls)
        if m:
            text = m.group(1).strip().rstrip("}")
            if text.startswith("String(") and text.endswith(")"):
                text = text[len("String("):-1]
            text = text.strip()
            if text and text not in ("null", "NULL", "{NULL}") and len(text) > 2:
                notifs.append({"date": when or "", "text": text})
    return notifs


# ---------------------------------------------------------------------------
# SMS Backup & Restore XML
# ---------------------------------------------------------------------------
def parse_sms_backup_xml(path: str) -> list[dict]:
    import xml.etree.ElementTree as ET
    root = ET.parse(path).getroot()
    return [{k: elem.attrib.get(k, "") for k, _ in SMS_COLUMNS}
            for elem in root.findall("sms")]


def parse_call_backup_xml(path: str) -> list[dict]:
    import xml.etree.ElementTree as ET
    root = ET.parse(path).getroot()
    return [{k: elem.attrib.get(k, "") for k, _ in CALL_LOG_COLUMNS}
            for elem in root.iter("call")]


# ---------------------------------------------------------------------------
# SQLite (a copied calllog.db / mmssms.db, if you have one)
# ---------------------------------------------------------------------------
def read_sqlite(db_path: str, table: str, columns: list[str]) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.execute(
            f"SELECT {', '.join(columns)} FROM {table} ORDER BY date DESC"
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Google Takeout (Calls folder: CSV exports from Fi / Voice)
# ---------------------------------------------------------------------------
def parse_takeout_calls(takeout_dir: str) -> list[dict]:
    call_dir = os.path.join(takeout_dir, "Takeout", "Calls")
    if not os.path.isdir(call_dir):
        raise RuntimeError(f"No Calls folder under {takeout_dir}")
    rows = []
    for fname in sorted(os.listdir(call_dir)):
        if fname.lower().endswith(".csv"):
            with open(os.path.join(call_dir, fname), newline="", encoding="utf-8") as f:
                rows.extend(dict(r) for r in csv.DictReader(f))
    return rows


# ---------------------------------------------------------------------------
# PDF generation
# ---------------------------------------------------------------------------
def make_pdf(sections: list[dict], output: str, title: str) -> None:
    doc = SimpleDocTemplate(
        output, pagesize=landscape(A4),
        leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=15 * mm, bottomMargin=15 * mm,
        title=title,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("T", parent=styles["Title"], fontSize=18, spaceAfter=4)
    subtitle_style = ParagraphStyle("S", parent=styles["Normal"], fontSize=10,
                                    textColor=colors.grey, spaceAfter=12)
    body_style = ParagraphStyle("B", parent=styles["Normal"], fontSize=7, leading=8.5)

    def styled_table(data: list[list[str]], widths_mm: list[float]) -> Table:
        wrapped = [[Paragraph(str(c), body_style) if c else "" for c in row]
                   for row in data]
        t = Table(wrapped, colWidths=[w * mm for w in widths_mm], repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND",     (0, 0), (-1, 0), colors.HexColor("#2c3e50")),
            ("TEXTCOLOR",      (0, 0), (-1, 0), colors.white),
            ("FONTNAME",       (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE",       (0, 0), (-1, 0), 8),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f6f7")]),
            ("GRID",           (0, 0), (-1, -1), 0.4, colors.HexColor("#bdc3c7")),
            ("VALIGN",         (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING",     (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING",  (0, 0), (-1, -1), 3),
        ]))
        return t

    story = [Paragraph(title, title_style),
             Paragraph("Generated: " +
                       datetime.now().strftime("%Y-%m-%d %H:%M:%S") +
                       " &nbsp;|&nbsp; " +
                       " &nbsp;|&nbsp; ".join(s["summary"] for s in sections),
                       subtitle_style),
             Spacer(1, 8)]

    for i, sec in enumerate(sections):
        story.append(Paragraph(sec["title"], styles["Heading2"]))
        data = [sec["headers"]] + sec["rows"]
        story.append(styled_table(data, sec["widths"]))
        if i < len(sections) - 1:
            story.append(PageBreak())

    doc.build(story)


# ---------------------------------------------------------------------------
# CSV / JSON export
# ---------------------------------------------------------------------------
def export_csv(rows: list[list[str]], headers: list[str], path: str):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(headers)
        w.writerows(rows)


def export_json(data: dict, path: str):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(
        description="Recover/export Android call logs & SMS (non-root paths) to PDF/CSV/JSON"
    )
    p.add_argument("--adb", action="store_true",
                   help="Fetch live call log + SMS from connected device")
    p.add_argument("--notifs", action="store_true",
                   help="Dump notification history, extract possible deleted SMS")
    p.add_argument("--xml", metavar="BACKUP.xml",
                   help="Parse SMS Backup & Restore XML (may contain deleted items)")
    p.add_argument("--db", metavar="FILE.db",
                   help="Read a copied calllog/mmssms SQLite database")
    p.add_argument("--takeout", metavar="DIR",
                   help="Parse Google Takeout Calls CSVs")
    p.add_argument("--calls-only", action="store_true")
    p.add_argument("--sms-only", action="store_true")
    p.add_argument("--output", "-o", default="report.pdf", help="Output PDF path")
    p.add_argument("--csv", metavar="BASE", help="Also export CSVs (BASE_calls.csv etc.)")
    p.add_argument("--json", metavar="FILE", help="Also export combined JSON")
    args = p.parse_args()

    if not any([args.adb, args.notifs, args.xml, args.db, args.takeout]):
        p.error("pick at least one source: --adb / --notifs / --xml / --db / --takeout")

    calls, sms, notifs, takeout = [], [], [], []
    errors = []

    try:
        if args.adb:
            if not args.sms_only:
                calls = fetch_call_logs()
            if not args.calls_only:
                sms = fetch_sms()
    except Exception as e:
        errors.append(f"adb: {e}")

    try:
        if args.notifs:
            notifs = fetch_notifications()
    except Exception as e:
        errors.append(f"notifs: {e}")

    try:
        if args.xml:
            if not args.sms_only:
                calls += parse_call_backup_xml(args.xml)
            if not args.calls_only:
                sms += parse_sms_backup_xml(args.xml)
    except Exception as e:
        errors.append(f"xml: {e}")

    try:
        if args.db:
            if not args.sms_only:
                calls += read_sqlite(args.db, "calls", [c[0] for c in CALL_LOG_COLUMNS])
            if not args.calls_only:
                sms += read_sqlite(args.db, "sms", [c[0] for c in SMS_COLUMNS])
    except Exception as e:
        errors.append(f"db: {e}")

    try:
        if args.takeout:
            takeout = parse_takeout_calls(args.takeout)
    except Exception as e:
        errors.append(f"takeout: {e}")

    for e in errors:
        print(f"[!] {e}", file=sys.stderr)

    # ---- build PDF sections ------------------------------------------------
    sections = []

    if calls:
        sections.append({
            "title": "Call History",
            "headers": [h for _, h in CALL_LOG_COLUMNS],
            "rows": human_readable(calls, CALL_LOG_COLUMNS, "calls"),
            "widths": [55, 48, 30, 35, 62, 35],
            "summary": f"Calls: {len(calls)}",
        })
    if sms:
        sections.append({
            "title": "SMS History",
            "headers": [h for _, h in SMS_COLUMNS],
            "rows": human_readable(sms, SMS_COLUMNS, "sms"),
            "widths": [42, 36, 135, 26, 14, 14],
            "summary": f"SMS: {len(sms)}",
        })
    if notifs:
        rows = [[ms_to_datetime(n["date"]) if n["date"] else "?", n["text"]]
                for n in notifs]
        sections.append({
            "title": "Notification History (possible deleted SMS — verify manually)",
            "headers": [h for _, h in NOTIF_COLUMNS],
            "rows": rows,
            "widths": [60, 205],
            "summary": f"Notifs: {len(notifs)}",
        })
    if takeout:
        headers = list({k for r in takeout for k in r})[:8] or ["(empty)"]
        rows = [[r.get(h, "") for h in headers] for r in takeout]
        sections.append({
            "title": "Google Takeout Calls",
            "headers": headers,
            "rows": rows,
            "widths": [267 / max(len(headers), 1)] * len(headers),
            "summary": f"Takeout rows: {len(takeout)}",
        })

    if not sections:
        print("No data found from the selected sources.", file=sys.stderr)
        sys.exit(1)

    # ---- side exports -------------------------------------------------------
    if args.csv:
        if calls:
            export_csv(human_readable(calls, CALL_LOG_COLUMNS, "calls"),
                       [h for _, h in CALL_LOG_COLUMNS],
                       args.csv.replace(".csv", "") + "_calls.csv")
        if sms:
            export_csv(human_readable(sms, SMS_COLUMNS, "sms"),
                       [h for _, h in SMS_COLUMNS],
                       args.csv.replace(".csv", "") + "_sms.csv")
        if notifs:
            export_csv([[ms_to_datetime(n["date"]) if n["date"] else "?", n["text"]]
                        for n in notifs],
                       [h for _, h in NOTIF_COLUMNS],
                       args.csv.replace(".csv", "") + "_notifs.csv")

    if args.json:
        payload = {}
        if calls:
            payload["calls"] = calls
        if sms:
            payload["sms"] = sms
        if notifs:
            payload["notifications"] = notifs
        if takeout:
            payload["takeout_calls"] = takeout
        export_json(payload, args.json)

    make_pdf(sections, args.output,
             f"Android Call & SMS Report — {datetime.now():%Y-%m-%d %H:%M}")

    print(f"[+] PDF written to {args.output}")
    for s in sections:
        print(f"    {s['summary']}")


if __name__ == "__main__":
    main()
