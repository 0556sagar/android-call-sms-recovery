# Android Call & SMS Recovery (Non-Rooted)

Python tool to export Android **call history** and **SMS** to a formatted **PDF / CSV / JSON**, including the realistic non-root paths where **deleted** records can still be found.

## ⚠️ Honest scope first

On a **non-rooted** Android phone, a record deleted from the device's databases **cannot be read back out of the device** — `/data/data/com.android.providers.contacts/databases/calllog.db` and `mmssms.db` are not accessible without root.

What this tool covers are the paths that *actually work* without root:

| Source | Can contain DELETED records? | How |
|---|---|---|
| SMS Backup & Restore XML (`--xml`) | ✅ Yes — messages/calls deleted *after* the backup survive here | App must have been installed before deletion |
| Notification history (`--notifs`) | ✅ Sometimes — recently deleted SMS appear as notifications (Android 11+, short window) | ADB |
| Google Drive backup restore | ✅ Yes | Manual step — see below |
| Live device export (`--adb`) | ❌ No — only what's still on the phone | ADB |
| Copied SQLite db (`--db`) | ✅ If the db is from an older backup | File from backup/rooted moment |
| Google Takeout (`--takeout`) | ❌ Current records only (Fi/Voice) | Takeout zip |

**Google Drive restore (manual, works for deleted SMS + calls):**
1. Uninstall the Messages/Phone app data or factory-reset is NOT required if your Google backup includes SMS & call history.
2. During setup (or after clearing app data), when asked, choose **Restore from Google Drive backup** — pick a backup dated **before** the deletion.

**Carrier CDR:** your operator keeps call metadata (number, time, duration — never SMS content) for a limited period; a formal request may get you a statement. This is outside the tool's scope.

## Installation

```bash
pip install reportlab
# For --adb / --notifs you also need adb (android platform-tools) on PATH
```

## Usage

```bash
# Everything still on the phone (call log + SMS) -> PDF
python recover.py --adb -o report.pdf

# Look for deleted SMS in notification history
python recover.py --notifs -o notifs.pdf

# Parse an SMS Backup & Restore XML backup (best chance for deleted SMS/calls)
python recover.py --xml sms-2024.xml -o backup_report.pdf

# Read a copied sqlite database
python recover.py --db calllog.db -o db_report.pdf

# Google Takeout
python recover.py --takeout ./extracted-takeout -o takeout.pdf

# Side exports
python recover.py --adb -o report.pdf --csv out --json out.json
```

Every column shown in the PDF has the call/message details: number, date-time, duration, call type, contact name, SIM, message body, read/locked status, etc.

## Legal & ethical

Use this only on your own device or with explicit authorization. Recovering someone else's deleted messages without consent may be illegal in your jurisdiction.

## Files

- `recover.py` — the tool
- `requirements.txt` — Python dependencies
