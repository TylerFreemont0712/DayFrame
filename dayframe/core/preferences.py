"""Device preferences: defaults and validation for the per-account settings record.

Preferences are local to a device (they are not synchronized). Store.settings() merges
these defaults with the saved record and validates every patch here before writing.
"""

from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .receipts import DEFAULT_COPY_ORDER, valid_copy_order
from .translation import LOCFORGE_ACTOR

from .palettes import (
    LEGACY_THEMES,
    THEME_IDS,
    valid_custom_colors,
    valid_theme_colors,
)

DENSITIES = (("compact", "Compact"), ("comfortable", "Comfortable"), ("spacious", "Spacious"))
# Corner radius in pixels; -1 keeps each theme's own shape.
CORNER_STYLES = (
    (-1, "Theme default"),
    (0, "Square"),
    (3, "Slight"),
    (6, "Rounded"),
    (10, "Soft"),
    (14, "Round"),
)
# 90% is the base text size; the scale multiplies an 8.5 pt design size.
TEXT_SCALE = (75, 140)
HEADING_SCALE = (80, 160)
MAX_WORLD_CLOCKS = 3
MAX_FONT_NAME = 80

DEFAULTS = {
    "theme": "graphite",
    "density": "compact",
    "textScale": 90,
    "headingScale": 100,
    "cornerRadius": -1,
    "fontFamily": "",
    "headingFamily": "",
    "monoFamily": "",
    "timezone": "Asia/Tokyo",
    "worldClocks": [],
    "sidebarWidth": 164,
    "inspectorWidth": 250,
    "layoutRevision": 0,
    "themeColors": {},
    "customColors": {},
    # Notifications (Settings > Integrations). Reminders still need to be turned on per item.
    "notifyReminders": True,
    "notifyDesktop": True,
    "quietStart": "",
    "quietEnd": "",
    "allDayReminderAt": "09:00",
    # Receipts for 楽楽精算 (Settings > Integrations). The page is off until turned on.
    "receiptsEnabled": False,
    "rakurakuUrl": "",
    "receiptCategories": [],
    "receiptCopyOrder": list(DEFAULT_COPY_ORDER),
    "receiptDateSeparator": "/",
    # Local AI (Settings > Integrations, D-095): LLMLauncher's llama-server on this computer.
    "aiUrl": "http://127.0.0.1:9931/v1",
    "aiModel": "",
    "aiLauncher": "",
    # How the Assistant thinks and shows its thinking (D-101): the default level for new
    # conversations, thinking open while live and folded after ("fold"), always "open" or
    # always "closed", whether full thinking is kept, for how many days (0: no limit), and the
    # opt-in Inspector.
    "aiThinking": "normal",
    "aiThinkingDisplay": "fold",
    "aiKeepThinking": True,
    "aiThinkingDays": 0,
    "aiInspector": False,
    # Web access for the assistant (D-114): whether it may search the web and read public pages,
    # the search engine ("auto" picks the best one set up) and a SearXNG server's address. A
    # Brave Search key lives in the OS keyring, not here.
    "aiWeb": True,
    "aiSearchEngine": "auto",
    "aiSearchUrl": "",
    # What the assistant may do without asking (D-128): save the changes Undo takes back (notes,
    # tickets, comments, events, work blocks) when its answer ends, and take screenshots of
    # this computer's screen. Deleting, time, the timesheet and commands always wait.
    "aiAutoApply": True,
    "aiScreenshots": True,
    # Skills (D-129): whether the assistant reads the skills DayFrame ships and those in the
    # profile's skills folder.
    "aiSkills": True,
    # Translation (Settings > Integrations, D-096): LocForge's folder and workspace on this
    # computer, and the name LocForge records for the owner ("" = human:<user name>).
    "locforgeFolder": "",
    "locforgeWorkspace": "",
    "locforgeActor": "",
    # Scans in Translate (D-133): next-ocr's folder ("" = E:\LLM\ocr) and whether Windows OCR
    # checks each page it reads.
    "ocrFolder": "",
    "ocrCheck": True,
    # Knowledge (Settings > Integrations, D-120, D-125): whether the local AI may search and
    # read notes, and the tags that make a note private, so Claude never sees it.
    "notesAssistant": True,
    "knowledgeSummaries": True,
    "knowledgePrivateTags": ["private"],
    # Work codes (D-098) that General work (the timer with no ticket) books on this device.
    "generalPjCode": "",
    "generalTaskCode": "",
    # With General work's codes set, its timesheet row fills each worked day to its hours (D-117).
    "timesheetFill": True,
    # Meetings from classic Outlook on this computer (D-119), and booking the ended ones whose
    # codes the rules decide.
    "outlookImport": False,
    "outlookAutoBook": True,
    # Map view per project on this device: collapsed and hidden section ids.
    "mapCollapsed": {},
    "mapHidden": {},
    # Projects whose tickets stay out of the "All projects" lists on this device (Tickets,
    # Home). Picking the project itself still shows them.
    "hiddenProjects": [],
}
# Saved alongside the defaults but without a default value.
OPTIONAL = {
    "syncUrl",
    "syncEnabled",
    "syncFingerprint",
    "windowGeometry",
    "windowState",
    # Code area: checkout folders and the applied changeset are per device, never synced.
    "repoPaths",
    "activeChangesets",
    "githubApiUrl",
    "githubUser",
    # When this device last looked for due reminders (milliseconds since the epoch).
    "remindersCheckedAt",
    # What the local AI server supports (llm.Client.capabilities), kept per server and model.
    "aiCapabilities",
}
AI_LEVELS = ("off", "quick", "normal", "deep")
AI_SEARCH_ENGINES = ("auto", "brave", "searxng", "wikipedia")
AI_DISPLAYS = (
    ("fold", "Open while answering, folded afterwards"),
    ("open", "Always open"),
    ("closed", "Always folded"),
)
AI_THINKING_DAYS = ((0, "Keep it"), (7, "1 week"), (30, "1 month"), (90, "3 months"), (365, "1 year"))
MAX_PATH = 1000
LAYOUT_REVISION = 5
NUMBER_RANGES = {
    "textScale": TEXT_SCALE,
    "headingScale": HEADING_SCALE,
    "sidebarWidth": (140, 280),
    "inspectorWidth": (240, 420),
}


def sanitize(saved):
    """Repair a saved record from an older version or a damaged file; returns a new dict."""
    current = dict(saved)
    if current.get("theme") in LEGACY_THEMES:
        current["theme"] = LEGACY_THEMES[current["theme"]]
    for key, valid in (("themeColors", valid_theme_colors), ("customColors", valid_custom_colors)):
        if key in current and not valid(current[key]):
            current.pop(key)
    return current


def _number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float))


def _font_name(value):
    return isinstance(value, str) and len(value) <= MAX_FONT_NAME and value.isprintable()


def valid_zone(value):
    if not isinstance(value, str) or not value:
        return False
    try:
        ZoneInfo(value)
    except (ValueError, KeyError, OSError):
        return False
    return True


def validate(patch):
    """Raise ValueError when a settings patch has an unknown key or an invalid value."""
    if set(patch) - set(DEFAULTS) - OPTIONAL:
        raise ValueError("Unknown preference.")
    if "theme" in patch and patch["theme"] not in THEME_IDS:
        raise ValueError("Invalid theme.")
    if "themeColors" in patch and not valid_theme_colors(patch["themeColors"]):
        raise ValueError("Invalid theme colors.")
    if "customColors" in patch and not valid_custom_colors(patch["customColors"]):
        raise ValueError("Invalid custom colors.")
    if "density" in patch and patch["density"] not in dict(DENSITIES):
        raise ValueError("Invalid density.")
    if "cornerRadius" in patch and patch["cornerRadius"] not in dict(CORNER_STYLES):
        raise ValueError("Invalid corner style.")
    for key, (low, high) in NUMBER_RANGES.items():
        if key in patch and (not _number(patch[key]) or not low <= patch[key] <= high):
            raise ValueError("Invalid " + key + ".")
    for key in ("fontFamily", "headingFamily", "monoFamily"):
        if key in patch and not _font_name(patch[key]):
            raise ValueError("Invalid font name.")
    if "layoutRevision" in patch and (
        type(patch["layoutRevision"]) is not int or not 0 <= patch["layoutRevision"] <= LAYOUT_REVISION
    ):
        raise ValueError("Invalid layout revision.")
    if "timezone" in patch and not valid_zone(patch["timezone"]):
        raise ValueError("Unknown time zone: " + str(patch["timezone"]))
    if "worldClocks" in patch:
        clocks = patch["worldClocks"]
        if (
            not isinstance(clocks, list)
            or len(clocks) > MAX_WORLD_CLOCKS
            or not all(valid_zone(zone) for zone in clocks)
        ):
            raise ValueError("Invalid world clocks.")
    if "syncEnabled" in patch and not isinstance(patch["syncEnabled"], bool):
        raise ValueError("Invalid sync switch.")
    for key in ("notifyReminders", "notifyDesktop"):
        if key in patch and not isinstance(patch[key], bool):
            raise ValueError("Invalid notification switch.")
    for key in ("quietStart", "quietEnd"):
        if key in patch and not (patch[key] == "" or _clock(patch[key])):
            raise ValueError("Quiet hours must be times such as 22:00.")
    if "allDayReminderAt" in patch and not _clock(patch["allDayReminderAt"]):
        raise ValueError("The reminder time for all-day items must be a time such as 09:00.")
    for key in ("generalPjCode", "generalTaskCode"):
        if key in patch and (not isinstance(patch[key], str) or len(patch[key]) > 120):
            raise ValueError("Invalid work code.")
    if "timesheetFill" in patch and not isinstance(patch["timesheetFill"], bool):
        raise ValueError("Invalid timesheet switch.")
    for key in ("outlookImport", "outlookAutoBook"):
        if key in patch and not isinstance(patch[key], bool):
            raise ValueError("Invalid Outlook switch.")
    if "receiptsEnabled" in patch and not isinstance(patch["receiptsEnabled"], bool):
        raise ValueError("Invalid receipts switch.")
    if "rakurakuUrl" in patch and not _web_address(patch["rakurakuUrl"]):
        raise ValueError("The 楽楽精算 address must start with https://.")
    if "receiptCategories" in patch:
        categories = patch["receiptCategories"]
        if (
            not isinstance(categories, list)
            or len(categories) > 100
            or len(set(categories)) != len(categories)
            or not all(isinstance(c, str) and c.strip() == c and 0 < len(c) <= 100 for c in categories)
        ):
            raise ValueError("Categories must be different names of up to 100 characters.")
    if "receiptCopyOrder" in patch and not valid_copy_order(patch["receiptCopyOrder"]):
        raise ValueError("Choose at least one field to copy.")
    if "receiptDateSeparator" in patch and patch["receiptDateSeparator"] not in ("/", "-"):
        raise ValueError("Invalid date format.")
    if "remindersCheckedAt" in patch and (
        type(patch["remindersCheckedAt"]) is not int or patch["remindersCheckedAt"] < 0
    ):
        raise ValueError("Invalid reminder check time.")
    if "aiUrl" in patch and not _local_address(patch["aiUrl"]):
        raise ValueError(
            "The local AI address must be on this computer, such as http://127.0.0.1:9931/v1, "
            "so work data never leaves it."
        )
    if "aiModel" in patch and not (
        isinstance(patch["aiModel"], str) and len(patch["aiModel"]) <= 200 and patch["aiModel"].isprintable()
    ):
        raise ValueError("Invalid model name.")
    if "aiLauncher" in patch and not (
        isinstance(patch["aiLauncher"], str) and len(patch["aiLauncher"]) <= MAX_PATH
    ):
        raise ValueError("Invalid LLMLauncher folder.")
    if "aiThinking" in patch and patch["aiThinking"] not in AI_LEVELS:
        raise ValueError("Invalid thinking level.")
    if "aiThinkingDisplay" in patch and patch["aiThinkingDisplay"] not in dict(AI_DISPLAYS):
        raise ValueError("Invalid thinking display.")
    for key in ("aiKeepThinking", "aiInspector", "aiWeb", "aiAutoApply", "aiScreenshots", "aiSkills"):
        if key in patch and not isinstance(patch[key], bool):
            raise ValueError("Invalid local AI switch.")
    if "aiSearchEngine" in patch and patch["aiSearchEngine"] not in AI_SEARCH_ENGINES:
        raise ValueError("Invalid search engine.")
    if "aiSearchUrl" in patch and patch["aiSearchUrl"] != "" and not _search_address(patch["aiSearchUrl"]):
        raise ValueError("The SearXNG address is a web address such as http://192.168.1.5:8888.")
    if "aiThinkingDays" in patch and patch["aiThinkingDays"] not in dict(AI_THINKING_DAYS):
        raise ValueError("Invalid thinking retention.")
    if "aiCapabilities" in patch and not _capabilities(patch["aiCapabilities"]):
        raise ValueError("Invalid local AI capabilities.")
    for key in ("locforgeFolder", "locforgeWorkspace", "ocrFolder"):
        if key in patch and not (
            isinstance(patch[key], str) and len(patch[key]) <= MAX_PATH and patch[key].isprintable()
        ):
            raise ValueError("Invalid folder.")
    if "ocrCheck" in patch and not isinstance(patch["ocrCheck"], bool):
        raise ValueError("Invalid OCR check.")
    if "locforgeActor" in patch and not (
        patch["locforgeActor"] == ""
        or (isinstance(patch["locforgeActor"], str) and LOCFORGE_ACTOR.match(patch["locforgeActor"]))
    ):
        raise ValueError("Your LocForge name looks like human:yourname (letters, digits, _ . @ -).")
    for key in ("mapCollapsed", "mapHidden"):
        if key in patch and not _id_lists(patch[key]):
            raise ValueError("Invalid map view.")
    if "hiddenProjects" in patch and not _ids(patch["hiddenProjects"]):
        raise ValueError("Invalid hidden projects.")
    for key in ("repoPaths", "activeChangesets"):
        if key in patch and not _string_map(patch[key]):
            raise ValueError("Invalid " + key + ".")
    if "githubApiUrl" in patch:
        url = patch["githubApiUrl"]
        # Plain HTTP is accepted only on this machine (a local test server or proxy).
        local = url.startswith(("http://127.0.0.1", "http://localhost")) if isinstance(url, str) else False
        if (
            not isinstance(url, str)
            or len(url) > 200
            or (url and not url.startswith("https://") and not local)
        ):
            raise ValueError("The GitHub API address must start with https://.")
    if "knowledgePrivateTags" in patch and not (
        isinstance(patch["knowledgePrivateTags"], list)
        and len(patch["knowledgePrivateTags"]) <= 20
        and all(
            isinstance(x, str) and 0 < len(x) <= 50 and x.isprintable() and not set(x) & set(" #,")
            for x in patch["knowledgePrivateTags"]
        )
    ):
        raise ValueError("Private tags are single words such as private, without #.")
    for key in ("notesAssistant", "knowledgeSummaries"):
        if key in patch and not isinstance(patch[key], bool):
            raise ValueError("Invalid notes switch.")
    if "githubUser" in patch and not (
        isinstance(patch["githubUser"], str) and len(patch["githubUser"]) <= 100
    ):
        raise ValueError("Invalid GitHub user.")


def _web_address(value):
    """Empty, or an https address with no spaces."""
    if not isinstance(value, str) or len(value) > 500:
        return False
    return not value or (
        value.startswith("https://") and len(value) > 8 and value.isprintable() and " " not in value
    )


def _search_address(value):
    """An http(s) address without a user name or password."""
    if not isinstance(value, str) or len(value) > 300 or not value.isprintable():
        return False
    parsed = urlsplit(value)
    try:
        parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme in ("http", "https")
        and bool(parsed.hostname)
        and not parsed.username
        and not parsed.password
    )


def _local_address(value):
    """An http(s) address on this computer: loopback only (D-090)."""
    if not isinstance(value, str) or len(value) > 300 or not value.isprintable():
        return False
    parsed = urlsplit(value)
    try:
        parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme in ("http", "https")
        and parsed.hostname in ("127.0.0.1", "localhost", "::1")
        and not parsed.username
        and not parsed.password
    )


def _clock(value):
    """True for a 24-hour time written HH:MM."""
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        return False
    hours, minutes = value[:2], value[3:]
    digits = (hours + minutes).isascii() and (hours + minutes).isdigit()
    return digits and int(hours) < 24 and int(minutes) < 60


def _ids(value):
    """A list of different record ids."""
    return (
        isinstance(value, list)
        and len(value) <= 500
        and len(set(value)) == len(value)
        and all(isinstance(x, str) and 0 < len(x) <= 120 for x in value)
    )


def _id_lists(value):
    """Project id -> list of record ids, as kept for the Map view."""
    return (
        isinstance(value, dict)
        and len(value) <= 500
        and all(
            isinstance(k, str)
            and 0 < len(k) <= 120
            and isinstance(v, list)
            and len(v) <= 500
            and all(isinstance(x, str) and 0 < len(x) <= 120 for x in v)
            for k, v in value.items()
        )
    )


def _string_map(value):
    return (
        isinstance(value, dict)
        and len(value) <= 500
        and all(
            isinstance(k, str) and isinstance(v, str) and len(k) <= 120 and len(v) <= MAX_PATH
            for k, v in value.items()
        )
    )


def _capabilities(value):
    """A small map of plain values per server and model (llm.Client.capabilities)."""
    if not isinstance(value, dict) or len(value) > 20:
        return False
    for key, caps in value.items():
        if not isinstance(key, str) or len(key) > 400 or not isinstance(caps, dict) or len(caps) > 40:
            return False
        for name, item in caps.items():
            if not isinstance(name, str) or not (
                item is None
                or isinstance(item, (bool, int, float))
                or (isinstance(item, str) and len(item) <= 400)
            ):
                return False
    return True
