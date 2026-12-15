"""Map geometry without Qt: where sections and cards sit, snapping and free space.

Rectangles are (x, y, width, height) tuples in scene units. A section's stored x and y are
relative to its parent section, or to the canvas for a root section, and count only once the
section has been moved (`placed`). Its stored width and height are a minimum: a section is
never drawn smaller than its contents. Card coordinates are relative to the section's
content area, as they always have been.
"""

CARD_WIDTH = 180
CARD_HEIGHT = 74
GROUP_WIDTH = 205
GROUP_GAP = 15
CONTENT_X = 12
CONTENT_Y = 54
CARD_GAP = 10
HEADER_HEIGHT = 48
MIN_HEIGHT = 154
# A collapsed section is a strip: header, then one row of stage counts.
STRIP_HEIGHT = 68
NEST_X = 12
GRID = 8


def snap(value, grid=GRID):
    return round(value / grid) * grid


def overlaps(a, b):
    """True when two rectangles share area; touching edges do not count."""
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def free_spot(rect, others, minimum=(0, 0), gap=GROUP_GAP):
    """The nearest position for rect that overlaps none of others, at or past minimum.

    The requested position wins when it is free. Otherwise the candidates are the spots
    beside, above and below each obstacle, a gap away, and the closest free one is used.
    """
    x, y, w, h = rect
    mx, my = minimum
    x, y = max(mx, x), max(my, y)

    def clear(cx, cy):
        return cx >= mx and cy >= my and not any(overlaps((cx, cy, w, h), o) for o in others)

    if clear(x, y):
        return x, y
    candidates = []
    for ox, oy, ow, oh in others:
        for cx in (ox + ow + gap, ox - w - gap, x, ox):
            for cy in (oy + oh + gap, oy - h - gap, y, oy):
                candidates.append((cx, cy))
    spots = [c for c in candidates if clear(*c)]
    if spots:
        return min(spots, key=lambda c: ((c[0] - x) ** 2 + (c[1] - y) ** 2, c))
    return max(o[0] + o[2] for o in others) + gap, y


def section_order(sections):
    return sorted(sections, key=lambda s: (s.get("sort_order", 0), s["name"], s["id"]))


def live_sections(sections, project_id):
    return section_order([s for s in sections if s["project_id"] == project_id and not s.get("archived")])


def subtree(sections, section_id):
    """The section and every section nested inside it, at any depth."""
    found = {section_id}
    changed = True
    while changed:
        changed = False
        for s in sections:
            if s.get("parent_id") in found and s["id"] not in found:
                found.add(s["id"])
                changed = True
    return found


def flow_cards(tickets, placements, keep_manual=True):
    """Card positions inside one section's content area.

    Manually placed cards keep their saved coordinates; the others go in a column that
    skips them, and a child card sits to the right of its parent when the parent is here.
    """
    coordinates = {}
    occupied = []
    if keep_manual:
        for t in tickets:
            placement = placements.get(t["id"])
            if placement and placement["manual"]:
                coordinates[t["id"]] = (placement["x"], placement["y"])
                occupied.append((placement["x"] - 4, placement["y"] - 4, CARD_WIDTH + 8, CARD_HEIGHT + 8))
    by_id = {t["id"]: t for t in tickets}

    def depth(t, seen=frozenset()):
        parent = by_id.get(t.get("parent_id"))
        return 0 if not parent or parent["id"] in seen else 1 + depth(parent, seen | {t["id"]})

    auto_y = 0
    for t in sorted(tickets, key=depth):
        if t["id"] in coordinates:
            continue
        anchor = coordinates.get(t.get("parent_id"))
        auto_x = anchor[0] + CARD_WIDTH + 30 if anchor else 0
        if anchor:
            auto_y = anchor[1]
        while any(overlaps((auto_x, auto_y, CARD_WIDTH, CARD_HEIGHT), rect) for rect in occupied):
            auto_y += CARD_HEIGHT + CARD_GAP
        coordinates[t["id"]] = (auto_x, auto_y)
        occupied.append((auto_x, auto_y, CARD_WIDTH, CARD_HEIGHT))
        auto_y += CARD_HEIGHT + CARD_GAP
    return coordinates


def layout(sections, tickets, placements, collapsed=(), hidden=(), tidy=()):
    """Where everything on one project's map goes.

    sections are the project's live sections, tickets its live tickets and placements a
    mapping of ticket id to placement. collapsed and hidden are section ids; a hidden section
    takes its nested sections and cards with it, and a collapsed one shows as a strip that
    stands in for everything inside it. Cards of sections in tidy ignore saved coordinates.

    Returns a dict with
      boxes: section id -> {x, y, width, height, own_height, natural, rel, parent, depth,
             collapsed}, in drawing order (outer sections first);
      cards: ticket id -> scene position of each drawn card;
      relative: ticket id -> position inside its section's content area;
      section_of: ticket id -> section id for every sorted ticket;
      proxy: ticket id -> the collapsed section drawn in place of the card;
      hidden: ids of tickets inside hidden sections;
      unsorted: tickets in no live section.
    """
    sections = section_order(sections)
    ids = {s["id"] for s in sections}
    collapsed, hidden = set(collapsed), set(hidden)

    def section_of(t):
        value = placements.get(t["id"], {}).get("section_id", "")
        return value if value in ids else ""

    groups = {s["id"]: [] for s in sections}
    for t in tickets:
        if section_of(t):
            groups[section_of(t)].append(t)
    children = {s["id"]: [c for c in sections if c.get("parent_id") == s["id"]] for s in sections}
    roots = [s for s in sections if s.get("parent_id") not in ids]
    sizes, rel, relative = {}, {}, {}

    def measure(section, seen):
        sid = section["id"]
        if sid in seen:
            return
        if sid in collapsed:
            sizes[sid] = {
                "width": GROUP_WIDTH,
                "height": STRIP_HEIGHT,
                "own_height": STRIP_HEIGHT,
                "natural": (GROUP_WIDTH, STRIP_HEIGHT),
                "collapsed": True,
            }
            return
        coordinates = flow_cards(groups[sid], placements, sid not in tidy)
        relative.update(coordinates)
        own_width = max([GROUP_WIDTH] + [CONTENT_X + x + CARD_WIDTH + 12 for x, _ in coordinates.values()])
        own_height = max(
            [CONTENT_Y + 12] + [CONTENT_Y + y + CARD_HEIGHT + 12 for _, y in coordinates.values()]
        )
        kids = [c for c in children[sid] if c["id"] not in hidden and c["id"] not in seen]
        for c in kids:
            measure(c, seen | {sid})
        kids = [c for c in kids if c["id"] in sizes]
        taken = []
        for c in kids:
            if c.get("placed"):
                w, h = sizes[c["id"]]["width"], sizes[c["id"]]["height"]
                spot = (max(NEST_X, c.get("x", 0)), max(HEADER_HEIGHT, c.get("y", 0)))
                rel[c["id"]] = spot
                taken.append((*spot, w, h))
        child_x = NEST_X
        for c in kids:
            if c.get("placed"):
                continue
            w, h = sizes[c["id"]]["width"], sizes[c["id"]]["height"]
            while True:
                blocking = [t for t in taken if overlaps((child_x, own_height, w, h), t)]
                if not blocking:
                    break
                child_x = max(t[0] + t[2] for t in blocking) + GROUP_GAP
            rel[c["id"]] = (child_x, own_height)
            taken.append((child_x, own_height, w, h))
            child_x += w + GROUP_GAP
        natural = (
            max([own_width] + [x + w + 12 for x, _, w, _ in taken]),
            max([MIN_HEIGHT, own_height] + [y + h + 12 for _, y, _, h in taken]),
        )
        sizes[sid] = {
            "width": max(natural[0], section.get("width") or 0),
            "height": max(natural[1], section.get("height") or 0),
            "own_height": own_height,
            "natural": natural,
            "collapsed": False,
        }

    roots = [s for s in roots if s["id"] not in hidden]
    for s in roots:
        measure(s, frozenset())
    taken = []
    for s in roots:
        if s.get("placed"):
            rel[s["id"]] = (max(0, s.get("x", 0)), max(0, s.get("y", 0)))
            taken.append((*rel[s["id"]], sizes[s["id"]]["width"], sizes[s["id"]]["height"]))
    next_x = 0
    for s in roots:
        if s.get("placed"):
            continue
        w, h = sizes[s["id"]]["width"], sizes[s["id"]]["height"]
        while True:
            blocking = [t for t in taken if overlaps((next_x, 0, w, h), t)]
            if not blocking:
                break
            next_x = max(t[0] + t[2] for t in blocking) + GROUP_GAP
        rel[s["id"]] = (next_x, 0)
        taken.append((next_x, 0, w, h))
        next_x += w + GROUP_GAP

    boxes, cards = {}, {}

    def place(section, origin, parent, depth):
        sid = section["id"]
        if sid not in sizes or sid in boxes:
            return
        x, y = origin[0] + rel[sid][0], origin[1] + rel[sid][1]
        boxes[sid] = {**sizes[sid], "x": x, "y": y, "rel": rel[sid], "parent": parent, "depth": depth}
        if sizes[sid]["collapsed"]:
            return
        for t in groups[sid]:
            cx, cy = relative[t["id"]]
            cards[t["id"]] = (x + CONTENT_X + cx, y + CONTENT_Y + cy)
        for c in children[sid]:
            if c["id"] in rel:
                place(c, (x, y), sid, depth + 1)

    for s in roots:
        place(s, (0, 0), "", 0)

    proxy, concealed = {}, set()
    for sid in collapsed:
        if sid in boxes:
            inside = subtree(sections, sid)
            for t in tickets:
                if section_of(t) in inside:
                    proxy[t["id"]] = sid
    for t in tickets:
        if section_of(t) and t["id"] not in cards and t["id"] not in proxy:
            concealed.add(t["id"])
    return {
        "boxes": boxes,
        "cards": cards,
        "relative": relative,
        "section_of": {t["id"]: section_of(t) for t in tickets if section_of(t)},
        "proxy": proxy,
        "hidden": concealed,
        "unsorted": [t for t in tickets if not section_of(t)],
    }
