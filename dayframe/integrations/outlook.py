"""Meetings from classic Outlook on this computer (D-119).

Outlook's calendar holds the owner's Teams meetings. It is read through Outlook's own object
model with a PowerShell script, so nothing signs in anywhere and no app needs registering:
only the title, times, location, categories and the meeting and response states are read,
never bodies, attendees or join links (the properties Outlook guards). When Outlook was not
running it is started in the background, given a moment to catch up with Exchange, and closed
again. The new Outlook has no object model, so it cannot be read this way. Windows only; no Qt.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

# Days read before today (a week, so this week's Sunday is always inside) and after it.
DAYS_BACK = 7
DAYS_AHEAD = 28
TIMEOUT = 150
MAX_ITEMS = 600
MAX_TITLE = 200
MAX_LOCATION = 200
# Outlook's enumerations (OlBusyStatus, OlMeetingStatus, OlResponseStatus).
FREE = 0
CANCELED = (5, 7)
DECLINED = 4
NON_MEETING = 0

SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
function Send($value) { Write-Output (ConvertTo-Json -InputObject $value -Depth 4 -Compress) }
try {
  $running = [bool](Get-Process -Name OUTLOOK -ErrorAction SilentlyContinue)
  try { $ol = New-Object -ComObject Outlook.Application }
  catch { Send @{ error = 'Classic Outlook is not installed, or it could not start.' }; exit }
  $ns = $ol.GetNamespace('MAPI')
  if (-not $running) {
    # Outlook started just now: let it connect and catch up before its calendar is read.
    for ($n = 0; $n -lt 30 -and $ns.ExchangeConnectionMode -lt 500; $n++) { Start-Sleep -Seconds 1 }
    Start-Sleep -Seconds 8
  }
  $items = $ns.GetDefaultFolder(9).Items
  $items.Sort('[Start]')
  $items.IncludeRecurrences = $true
  $from = (Get-Date).Date.AddDays(-$back)
  $to = (Get-Date).Date.AddDays($ahead)
  # Occurrences of recurring meetings need a [Start]/[End] filter, in local time.
  $filter = "[Start] < '" + $to.ToString('yyyy/MM/dd HH:mm') + "' AND [End] > '" + $from.ToString('yyyy/MM/dd HH:mm') + "'"
  $out = New-Object System.Collections.ArrayList
  foreach ($i in $items.Restrict($filter)) {
    if ($out.Count -ge $limit) { break }
    [void]$out.Add([ordered]@{
      gid = [string]$i.GlobalAppointmentID
      recurring = [bool]$i.IsRecurring
      start = $i.StartUTC.ToString('yyyy-MM-ddTHH:mm:ss')
      end = $i.EndUTC.ToString('yyyy-MM-ddTHH:mm:ss')
      all_day = [bool]$i.AllDayEvent
      busy = [int]$i.BusyStatus
      meeting = [int]$i.MeetingStatus
      response = [int]$i.ResponseStatus
      subject = [string]$i.Subject
      location = [string]$i.Location
      categories = [string]$i.Categories
    })
  }
  $mode = [int]$ns.ExchangeConnectionMode
  if (-not $running -and $ol.Explorers.Count -eq 0) { $ol.Quit() }
  Send @{ items = $out.ToArray(); mode = $mode; started = (-not $running) }
} catch { Send @{ error = $_.Exception.Message } }
"""


class OutlookError(ValueError):
    """Outlook could not be read, in words for the owner."""


def available():
    return sys.platform == "win32" and bool(shutil.which("powershell"))


def window(zone, today=None):
    """(first, last) ISO dates the import covers, last exclusive: from this week's Sunday, so
    weeks already sent to the company sheet never change, to DAYS_AHEAD after today."""
    today = today or datetime.now(ZoneInfo(zone)).date()
    sunday = today - timedelta(days=(today.weekday() + 1) % 7)
    return sunday.isoformat(), (today + timedelta(days=DAYS_AHEAD)).isoformat()


def read_raw():
    """Outlook's calendar items around today, as the script reports them. A day more is read at
    each end, so a difference between Windows' time zone and the workspace's loses nothing."""
    if not available():
        raise OutlookError("Reading Outlook needs Windows with classic Outlook.")
    script = "$back = %d\n$ahead = %d\n$limit = %d\n%s" % (DAYS_BACK + 1, DAYS_AHEAD + 2, MAX_ITEMS, SCRIPT)
    command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=TIMEOUT,
            **flags,
        )
    except subprocess.TimeoutExpired:
        raise OutlookError("Outlook did not answer within %d seconds." % TIMEOUT) from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise OutlookError("Outlook could not be read: " + str(exc)) from None
    return parse(done.stdout)


def parse(output):
    text = (output or b"").decode("utf-8-sig", "replace").strip()
    line = next((x for x in reversed(text.splitlines()) if x.startswith("{")), "")
    try:
        result = json.loads(line)
    except ValueError:
        raise OutlookError("Outlook gave an answer DayFrame could not read.") from None
    if result.get("error"):
        raise OutlookError("Outlook could not be read: " + str(result["error"]))
    items = result.get("items") or []
    return [items] if isinstance(items, dict) else list(items)


def meetings(raw, zone):
    """The calendar items worth importing, as source-neutral meetings for core.meeting_import:
    timed, on one day, busy or tentative, not cancelled and not declined."""
    tz = ZoneInfo(zone)
    found = []
    for item in raw:
        try:
            start = _local(item["start"], tz)
            end = _local(item["end"], tz)
            gid = str(item["gid"])
        except (KeyError, TypeError, ValueError):
            continue
        if (
            not gid
            or item.get("all_day")
            or item.get("busy") == FREE
            or item.get("meeting") in CANCELED
            or item.get("response") == DECLINED
            or end <= start
            # One day only; a meeting may end at midnight.
            or (
                end.date() != start.date()
                and end != datetime.combine(start.date() + timedelta(days=1), time())
            )
            or (end - start) > timedelta(hours=24)
        ):
            continue
        day = start.date()
        # Occurrences of a recurring meeting share its id; the day tells them apart.
        key = hashlib.sha256(
            (gid + "|" + (day.isoformat() if item.get("recurring") else "")).encode()
        ).hexdigest()
        found.append(
            {
                "key": key[:32],
                "title": " ".join(str(item.get("subject") or "").split())[:MAX_TITLE] or "(no title)",
                "date": day.isoformat(),
                "start": start.strftime("%H:%M"),
                "end": "23:59" if end.date() != day else end.strftime("%H:%M"),
                "location": " ".join(str(item.get("location") or "").split())[:MAX_LOCATION],
                "type": "appointment" if item.get("meeting") == NON_MEETING else "meeting",
                "categories": [c.strip() for c in str(item.get("categories") or "").split(",") if c.strip()],
            }
        )
    return found


def _local(text, tz):
    return datetime.fromisoformat(str(text)).replace(tzinfo=timezone.utc).astimezone(tz).replace(tzinfo=None)


def read(zone):
    """Meetings around today from classic Outlook, in the workspace zone."""
    return meetings(read_raw(), zone)
