"""Compact native project canvas. Ticket cards share the board's persistent records."""

import math
from PySide6.QtCore import Qt, QEvent, QRectF, QPointF, QTimer, Signal, QElapsedTimer, QMimeData
from PySide6.QtGui import (
    QColor,
    QPen,
    QBrush,
    QPainter,
    QPainterPath,
    QFont,
    QFontMetricsF,
    QPolygonF,
    QTransform,
    QDrag,
    QIcon,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsView,
    QGraphicsScene,
    QGraphicsObject,
    QGraphicsItem,
    QDialog,
    QMessageBox,
    QMenu,
    QListWidget,
    QLineEdit,
)
from .. import scenery
from ..theme import CURRENT as C
from ...core import domain as D
from ...core import map_layout as ML
from ...core.map_layout import CARD_WIDTH, CARD_HEIGHT, CONTENT_X, CONTENT_Y, GROUP_WIDTH
from ..labels import paint_label_pills
from ..link_dialogs import LinkChoiceDialog
from ..status import paint_status
from ..dragdrop import TICKET_MIME
from .kanban import BADGE_HEIGHT, PressAnimation, code_badge_rect, paint_code_badge

__all__ = ["CARD_WIDTH", "CARD_HEIGHT", "CONTENT_X", "CONTENT_Y", "GROUP_WIDTH", "ProjectMap", "UnsortedList"]
# Link geometry. A link ends LINE_INSET short of the card, hidden inside its arrowhead.
ARROW_LENGTH = 9.0
ARROW_HALF = 4.0
LINE_INSET = ARROW_LENGTH * 0.6
NORMALS = {
    "right": QPointF(1, 0),
    "left": QPointF(-1, 0),
    "top": QPointF(0, -1),
    "bottom": QPointF(0, 1),
}
# Dash patterns in pen widths; round caps turn the short one into dots.
DASHES = {Qt.DashLine: [4.0, 3.6], Qt.DotLine: [0.2, 3.4]}


def text_font(scale=1.0, bold=False):
    font = QFont(QApplication.font())
    font.setPointSizeF(max(7.0, font.pointSizeF() * scale))
    font.setBold(bold)
    return font


# Shades for the section color names in core.domain.SECTION_COLORS.
SECTION_SHADES = {
    "red": "#e76d79",
    "orange": "#e8945f",
    "yellow": "#dfc06a",
    "green": "#86c99a",
    "teal": "#60cdb1",
    "blue": "#80ace8",
    "purple": "#b596e4",
    "pink": "#e58fc0",
    "grey": "#9badc3",
}


def mix(base, other, amount):
    """base moved toward other by amount (0 to 1)."""
    a, b = QColor(base), QColor(other)
    return QColor(
        round(a.red() + (b.red() - a.red()) * amount),
        round(a.green() + (b.green() - a.green()) * amount),
        round(a.blue() + (b.blue() - a.blue()) * amount),
    )


def swatch(color):
    pixmap = QPixmap(12, 12)
    pixmap.fill(QColor(color) if color else Qt.transparent)
    return QIcon(pixmap)


class SectionHeader(QGraphicsObject):
    """Section title and rule. Drag to move, double-click or F2 to rename, menu for the rest."""

    def __init__(self, view, section, width, count):
        super().__init__()
        self.view = view
        self.section = section
        self.width = width
        self.count = count
        if section["id"]:
            self.setCursor(Qt.PointingHandCursor)
            self.setToolTip(
                "Drag the header to move the section. Over another section, its center nests and its "
                "left or right edge makes a before/after link: hold 1.5 seconds, then release to "
                "confirm. Double-click or F2 to rename; right-click for more."
            )
        self.setZValue(8)
        self.setFlag(QGraphicsItem.ItemIsMovable, bool(section["id"]))
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        self.origin = QPointF()
        self.collapsed = view.boxes.get(section["id"], {}).get("collapsed", False)
        self.toggling = False

    def boundingRect(self):
        return QRectF(0, 0, self.width, ML.STRIP_HEIGHT if self.collapsed else ML.HEADER_HEIGHT)

    def chevron(self):
        return QRectF(self.width - 24, 6, 18, 18)

    def paint(self, p, option, widget=None):
        p.setClipRect(self.boundingRect())
        shade = SECTION_SHADES.get(self.section.get("color", ""))
        if shade:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(shade))
            p.drawRoundedRect(QRectF(4, 9, 3, 30), 1.5, 1.5)
        if self.view.current_section == self.section["id"] and self.section["id"]:
            pen = QPen(QColor(C["accent"]), 1)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRect(self.boundingRect().adjusted(1.5, 1.5, -1.5, -1.5))
        if self.section["id"]:
            self.paint_chevron(p)
        p.setPen(QColor(C["text"]))
        p.setFont(text_font(1.0, True))
        title = self.section["name"] + "  ·  " + str(self.count)
        p.drawText(
            QRectF(12, 7, self.width - 42, 19),
            Qt.AlignVCenter,
            QFontMetricsF(p.font()).elidedText(title, Qt.ElideRight, self.width - 42),
        )
        rule = (
            (self.section["rule_field"] + ": " + self.section["rule_value"])
            if self.section["rule_field"]
            else ("Awaiting classification" if not self.section["id"] else "Manual placement")
        )
        p.setPen(QColor(C["muted"]))
        p.setFont(text_font(0.9))
        p.drawText(
            QRectF(12, 27, self.width - 24, 16),
            Qt.AlignVCenter,
            QFontMetricsF(p.font()).elidedText(rule, Qt.ElideRight, self.width - 24),
        )
        if self.collapsed:
            self.paint_summary(p)

    def paint_chevron(self, p):
        box = self.chevron()
        c = box.center()
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(C["muted"]))
        if self.collapsed:
            points = [c + QPointF(-2.5, -4.5), c + QPointF(3.5, 0), c + QPointF(-2.5, 4.5)]
        else:
            points = [c + QPointF(-4.5, -2.5), c + QPointF(4.5, -2.5), c + QPointF(0, 3.5)]
        p.drawPolygon(QPolygonF(points))
        p.restore()

    def paint_summary(self, p):
        """Collapsed strip: how many cards are at each stage, and how many are blocked."""
        summary = self.view.summaries.get(self.section["id"], {})
        p.setFont(text_font(0.88))
        metrics = QFontMetricsF(p.font())
        x = 12.0
        for status in D.STATUSES:
            count = summary.get("stages", {}).get(status, 0)
            if not count:
                continue
            paint_status(p, QRectF(x, 49, 13, 13), status)
            p.setPen(QColor(C["muted"]))
            p.drawText(QRectF(x + 16, 47, 30, 17), Qt.AlignVCenter, str(count))
            x += 16 + metrics.horizontalAdvance(str(count)) + 9
        if summary.get("blocked"):
            p.setPen(QColor(C["danger"]))
            p.drawText(
                QRectF(x, 47, self.width - x - 8, 17), Qt.AlignVCenter, str(summary["blocked"]) + " blocked"
            )
        elif not summary.get("count"):
            p.setPen(QColor(C["muted"]))
            p.drawText(QRectF(x, 47, self.width - x - 8, 17), Qt.AlignVCenter, "No tickets")

    def mousePressEvent(self, event):
        self.toggling = False
        if self.section["id"] and event.button() == Qt.LeftButton and self.chevron().contains(event.pos()):
            self.toggling = True
            event.accept()
            return
        self.origin = QPointF(self.pos())
        self.view.set_current_section(self.section["id"])
        self.view.begin_hover("section", self.section["id"])
        if self.section["id"]:
            self.view.begin_carry(self)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.toggling:
            return
        super().mouseMoveEvent(event)
        self.view.carry_to(self.pos() - self.origin)
        self.view.consider_hover("section", self.section["id"], event.scenePos())

    def mouseReleaseEvent(self, event):
        if self.toggling:
            self.toggling = False
            if self.chevron().contains(event.pos()):
                sid = self.section["id"]
                QTimer.singleShot(0, lambda: self.view.toggle_collapse(sid))
            return
        super().mouseReleaseEvent(event)
        delta = self.pos() - self.origin
        self.setPos(self.origin)
        self.view.end_carry()
        self.view.drop_section(self.section, event.scenePos(), delta, event.modifiers())

    def contextMenuEvent(self, event):
        if not self.section["id"]:
            return
        menu = QMenu()
        view = self.view
        section = self.section
        box = view.boxes.get(section["id"], {})
        menu.addAction("Rename", lambda: view.rename_section(section))
        menu.addAction("Rules…", lambda: view.window.edit_section(section))
        menu.addAction("Add subsection", lambda: view.window.new_section(section["id"]))
        colors = menu.addMenu("Color")
        for name in D.SECTION_COLORS:
            action = colors.addAction(
                swatch(SECTION_SHADES.get(name)),
                name.title() if name else "No color",
                lambda name=name: view.save_section(section, {"color": name}),
            )
            action.setCheckable(True)
            action.setChecked(section.get("color", "") == name)
        menu.addSeparator()
        menu.addAction(
            "Expand" if box.get("collapsed") else "Collapse", lambda: view.toggle_collapse(section["id"])
        )
        menu.addAction("Focus on this section", lambda: view.focus_section(section["id"]))
        menu.addAction("Hide section", lambda: view.hide_section(section["id"]))
        menu.addSeparator()
        if box and not box["collapsed"]:
            menu.addAction("Tidy section", lambda: view.tidy(section["id"]))
            if section.get("width") or section.get("height"):
                menu.addAction("Fit to contents", lambda: view.fit_section(section))
        if section.get("parent_id"):
            menu.addAction(
                "Move to root",
                lambda: view.commit_section(section, {"parent_id": ""}, "Move section to project root?"),
            )
        if section.get("predecessor_ids"):
            menu.addAction(
                "Clear before/after links",
                lambda: view.commit_section(section, {"predecessor_ids": []}, "Remove sequence links?"),
            )
        menu.addSeparator()
        menu.addAction("Remove section…", lambda: view.remove_section(section))
        menu.exec(event.screenPos())

    def mouseDoubleClickEvent(self, event):
        if self.section["id"] and self.chevron().contains(event.pos()):
            event.accept()
            return
        if self.section["id"]:
            section = dict(self.section)
            QTimer.singleShot(0, lambda: self.view.rename_section(section))
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)


GRIP_SIZE = 14


class SectionGrip(QGraphicsObject):
    """Corner handle that resizes a section. A section never gets smaller than its contents."""

    def __init__(self, view, section):
        super().__init__()
        self.view = view
        self.section = section
        self.start = None
        self.setCursor(Qt.SizeFDiagCursor)
        self.setToolTip("Drag to resize · Alt turns off grid snapping")
        self.setZValue(9)

    def boundingRect(self):
        return QRectF(0, 0, GRIP_SIZE, GRIP_SIZE)

    def paint(self, p, option, widget=None):
        pen = QPen(QColor(C["muted"]), 1.2)
        pen.setCosmetic(True)
        p.setPen(pen)
        for offset in (5, 9):
            p.drawLine(QPointF(GRIP_SIZE - 3, offset), QPointF(offset, GRIP_SIZE - 3))

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        self.start = event.scenePos()
        event.accept()

    def mouseMoveEvent(self, event):
        if self.start is not None:
            self.view.preview_size(self.section["id"], event.scenePos() - self.start)

    def mouseReleaseEvent(self, event):
        if self.start is None:
            return
        delta = event.scenePos() - self.start
        self.start = None
        self.view.resize_section(self.section, delta, not event.modifiers() & Qt.AltModifier)


class LinkHandle(QGraphicsObject):
    """The round handle on a card's right edge: drag it onto another card and hold to link."""

    RADIUS = 7.0

    def __init__(self, node):
        super().__init__(node)
        self.node = node
        self.hot = False
        self.setPos(CARD_WIDTH, CARD_HEIGHT / 2)
        self.setCursor(Qt.CrossCursor)
        self.setAcceptHoverEvents(True)
        self.setToolTip("Drag onto another card and hold to link: blocks, related, child or parent")
        self.setVisible(False)

    def boundingRect(self):
        r = self.RADIUS + 2
        return QRectF(-r, -r, 2 * r, 2 * r)

    def paint(self, p, option, widget=None):
        p.setRenderHint(QPainter.Antialiasing)
        ring = QPen(QColor(C["accent"]), 1.5)
        ring.setCosmetic(True)
        p.setPen(ring)
        p.setBrush(QColor(C["accent"] if self.hot else C["bg"]))
        p.drawEllipse(QPointF(0, 0), self.RADIUS, self.RADIUS)
        arrow = QPen(QColor(C["bg"] if self.hot else C["accent"]), 1.4)
        arrow.setCosmetic(True)
        arrow.setCapStyle(Qt.RoundCap)
        p.setPen(arrow)
        p.drawLine(QPointF(-3, 0), QPointF(3, 0))
        p.drawLine(QPointF(0.5, -2.5), QPointF(3, 0))
        p.drawLine(QPointF(0.5, 2.5), QPointF(3, 0))

    def hoverEnterEvent(self, event):
        self.hot = True
        self.update()

    def hoverLeaveEvent(self, event):
        self.hot = False
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            event.ignore()
            return
        self.node.view.begin_link(self.node)
        event.accept()

    def mouseMoveEvent(self, event):
        self.node.view.drag_link(event.scenePos())

    def mouseReleaseEvent(self, event):
        self.node.view.finish_link(event.scenePos())


class TicketNode(QGraphicsObject):
    def __init__(self, view, ticket, placement):
        super().__init__()
        self.view = view
        self.ticket = ticket
        self.placement = placement
        self.setFlags(
            QGraphicsItem.ItemIsMovable
            | QGraphicsItem.ItemIsSelectable
            | QGraphicsItem.ItemIsFocusable
            | QGraphicsItem.ItemSendsGeometryChanges
        )
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip(
            ticket["title"]
            + "\n"
            + D.STATUS_NAMES[ticket["status"]]
            + " · "
            + ticket["priority"]
            + ("\n" + ticket["description"] if ticket["description"] else "")
            + ("\nLabels: " + ", ".join(ticket["labels"]) if ticket["labels"] else "")
            + ("\nManual placement" if placement and placement["manual"] else "")
            + (
                "\n\n" + D.blockers_text(view.blockers(ticket), view.window.ticket_key)
                if ticket["dependencies"]
                else ""
            )
        )
        self.blocking = D.blocking_summary(view.blockers(ticket))
        self.setZValue(10)
        self.origin = QPointF()
        self.code = bool(view.window.code_repo(ticket["project_id"]))
        count = view.window.changeset_count(ticket["id"]) if self.code else 0
        self.code_rect = code_badge_rect(QRectF(0, 1, CARD_WIDTH - 2, BADGE_HEIGHT + 4), count)
        self.badge_hover = False
        self.badge_pressed = False
        self.badge_press = PressAnimation(self.update)
        self.setAcceptHoverEvents(True)
        self.hovered = False
        self.handle = LinkHandle(self)

    def boundingRect(self):
        return QRectF(0, 0, CARD_WIDTH, CARD_HEIGHT)

    def paint(self, p, option, widget=None):
        p.setRenderHint(QPainter.Antialiasing)
        p.setClipRect(self.boundingRect().adjusted(-1, -1, 1, 1))
        selected = self.isSelected() or getattr(self.view.window, "selected", None) == self.ticket["id"]
        pen = QPen(QColor(C["accent"] if selected else C["line"]), 1.6 if selected else 1)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.setBrush(QColor(C["raised"]))
        p.drawRoundedRect(self.boundingRect().adjusted(1, 1, -1, -1), C.get("radius", 5), C.get("radius", 5))
        if self.ticket["id"] in self.view.focus_ids and self.ticket["id"] != self.view.focus_id:
            # A soft halo on cards linked to the hovered one.
            glow = QColor(C["accent"])
            glow.setAlpha(70)
            halo = QPen(glow, 3)
            halo.setCosmetic(True)
            p.setPen(halo)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(
                self.boundingRect().adjusted(2, 2, -2, -2), C.get("radius", 5), C.get("radius", 5)
            )
        p.setPen(QColor(C["muted"]))
        p.setFont(text_font(0.88))
        key = self.view.window.ticket_key(self.ticket)
        if self.placement and self.placement["manual"]:
            key += " · pin"
        key_width = (self.code_rect.left() - 16) if self.code else CARD_WIDTH - 34
        p.drawText(
            QRectF(10, 5, key_width, 15),
            Qt.AlignVCenter,
            QFontMetricsF(p.font()).elidedText(key, Qt.ElideRight, key_width),
        )
        if self.code:
            paint_code_badge(
                p,
                self.code_rect,
                self.view.window.changeset_count(self.ticket["id"]),
                1.0 if self.badge_hover else 0.0,
                self.badge_press.level,
            )
        colors = {"urgent": C["danger"], "high": "#edba71", "medium": "#86c99a", "low": C["muted"]}
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(colors.get(self.ticket["priority"], C["muted"])))
        p.drawEllipse(QRectF(CARD_WIDTH - 16, 9, 6, 6))
        p.setFont(text_font(1.0, True))
        p.setPen(QColor(C["text"]))
        p.drawText(QRectF(10, 22, CARD_WIDTH - 20, 30), Qt.AlignLeft | Qt.TextWordWrap, self.ticket["title"])
        p.setFont(text_font(0.88))
        p.setPen(QColor("#e1b65d" if self.blocking else C["accent"] if selected else C["muted"]))
        several = self.blocking not in ("", "Blocked")
        # Several blockers need the room of the estimate: "Blocked · 2 of 5 open".
        footer = (
            self.blocking
            if several
            else (self.blocking or D.STATUS_NAMES[self.ticket["status"]])
            + " · "
            + str(int(self.ticket["estimate_min"]))
            + "m"
        )
        footer_width = min(
            CARD_WIDTH - 40 if several else 92, QFontMetricsF(p.font()).horizontalAdvance(footer)
        )
        p.drawText(
            QRectF(27, 55, footer_width, 15),
            Qt.AlignVCenter,
            QFontMetricsF(p.font()).elidedText(footer, Qt.ElideRight, footer_width),
        )
        paint_status(p, QRectF(10, 56, 13, 13), self.ticket["status"])
        if self.ticket["labels"]:
            paint_label_pills(
                p, QRectF(34 + footer_width, 54, CARD_WIDTH - 44 - footer_width, 16), self.ticket["labels"], 1
            )

    def on_badge(self, pos):
        return self.code and self.code_rect.adjusted(-2, -2, 2, 2).contains(pos)

    def sync_handle(self):
        """The link handle shows on hovered and selected cards, and while it is being dragged."""
        if hasattr(self, "handle"):
            self.handle.setVisible(
                self.hovered or self.isSelected() or self.view.link_from == self.ticket["id"]
            )

    def hoverEnterEvent(self, event):
        self.view.focus_links(self.ticket["id"])
        self.hovered = True
        self.sync_handle()
        super().hoverEnterEvent(event)

    def hoverMoveEvent(self, event):
        hover = self.on_badge(event.pos())
        if hover != self.badge_hover:
            self.badge_hover = hover
            self.setCursor(Qt.PointingHandCursor if hover else Qt.OpenHandCursor)
            self.update()
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        self.view.focus_links(None)
        self.hovered = False
        self.sync_handle()
        if self.badge_hover:
            self.badge_hover = False
            self.setCursor(Qt.OpenHandCursor)
            self.update()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.on_badge(event.pos()):
            self.badge_pressed = True
            self.badge_hover = True
            self.badge_press.press()
            event.accept()
            return
        self.origin = QPointF(self.pos())
        self.view.begin_hover("ticket", self.ticket["id"])
        super().mousePressEvent(event)
        self.view.begin_drag(self)
        self.view.set_current_section(None)
        self.view.window.select_ticket(self.ticket["id"], rebuild=False)
        self.update()

    def mouseMoveEvent(self, event):
        if self.badge_pressed:
            self.badge_hover = self.on_badge(event.pos())
            self.update()
            return
        super().mouseMoveEvent(event)
        self.view.consider_hover("ticket", self.ticket["id"], event.scenePos())

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemSelectedHasChanged:
            self.sync_handle()
        if (
            change == QGraphicsItem.ItemPositionHasChanged
            and not self.view.building
            and not self.view.carrying
        ):
            self.view.redraw_soon()
        return super().itemChange(change, value)

    def mouseReleaseEvent(self, event):
        if self.badge_pressed:
            self.badge_pressed = False
            ticket_id = self.ticket["id"]
            window = self.view.window
            inside = self.on_badge(event.pos())
            self.badge_press.release(
                (lambda: QTimer.singleShot(0, lambda: window.open_code(ticket_id))) if inside else None
            )
            return
        super().mouseReleaseEvent(event)
        if (self.pos() - self.origin).manhattanLength() < 4:
            self.view.clear_hover()
            self.view.reset_drag()
            return
        self.view.finish_hover("ticket", self.ticket["id"], event.scenePos(), self)

    def mouseDoubleClickEvent(self, event):
        """Double-click opens the ticket's page; the press it began is not a drag or a hold."""
        if event.button() != Qt.LeftButton or self.on_badge(event.pos()):
            super().mouseDoubleClickEvent(event)
            return
        event.accept()
        self.view.clear_hover()
        self.view.reset_drag()
        window, ticket_id = self.view.window, self.ticket["id"]
        if hasattr(window, "open_ticket_details"):
            # Deferred: opening the page rebuilds the window, which deletes this card.
            QTimer.singleShot(0, lambda: window.open_ticket_details(ticket_id))

    def contextMenuEvent(self, event):
        menu = QMenu()
        w = self.view.window
        t = self.ticket
        menu.addAction(
            "Open ticket page", lambda: QTimer.singleShot(0, lambda: w.open_ticket_details(t["id"]))
        )
        menu.addAction("Show in inspector", lambda: w.select_ticket(t["id"]))
        if self.code:
            menu.addAction("Open in Code", lambda: QTimer.singleShot(0, lambda: w.open_code(t["id"])))
        menu.addAction(
            "Start timer", lambda: w.execute("timer.action", {"action": "start", "ticket_id": t["id"]})
        )
        menu.addAction("Schedule work", lambda: w.schedule_ticket(t))
        menu.addAction("Create child ticket", lambda: w.new_child_ticket(t))
        chosen = self.view.selected_ids() if self.isSelected() else [t["id"]]
        menu.addAction(
            "Group into new section" + (" (" + str(len(chosen)) + " tickets)" if len(chosen) > 1 else ""),
            lambda: self.view.group_tickets(chosen),
        )
        menu.addAction("Complete ticket", lambda: w.complete_ticket(t))
        menu.addSeparator()
        for text, kind in (
            ("Add blockers…", "blocked_by"),
            ("Blocks…", "blocks"),
            ("Add related…", "related"),
        ):
            # Deferred: the picker saves and redraws the map, which deletes this card.
            menu.addAction(
                text, lambda checked=False, k=kind: QTimer.singleShot(0, lambda: w.edit_links(t, k))
            )
        if t.get("parent_id"):
            menu.addAction(
                "Remove parent link",
                lambda: self.view.commit_ticket(t, {"parent_id": ""}, "Remove this parent/child link?"),
            )
        menu.exec(event.screenPos())


class ProjectMap(QGraphicsView):
    scaleChanged = Signal(int)

    def __init__(self, window, project_id):
        super().__init__()
        self.window = window
        self.project_id = project_id
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setFrameShape(QGraphicsView.NoFrame)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAcceptDrops(True)
        self.nodes = {}
        self.headers = {}
        self.edges = []
        self.edge_records = []
        self.lanes = {}
        self.port_use = {}
        self.regions = []
        self.region_items = {}
        self.node_sections = {}
        self.carried = []
        self.carrying = False
        self.focus_id = None
        self.focus_ids = set()
        self.ant_offset = 0.0
        self.ant_timer = QTimer(self)
        self.ant_timer.setInterval(45)
        self.ant_timer.timeout.connect(self.march)
        self.building = True
        self._first_show = True
        self.hover_source = None
        self.hover_target = None
        self.hover_elapsed = QElapsedTimer()
        self.hover_armed = False
        self.ghost_items = []
        self.hover_timer = QTimer(self)
        self.hover_timer.setInterval(50)
        self.hover_timer.timeout.connect(self.advance_hover)
        # While something is dragged, links are redrawn at most once a frame, not on every move.
        self.redraw_timer = QTimer(self)
        self.redraw_timer.setSingleShot(True)
        self.redraw_timer.setInterval(16)
        self.redraw_timer.timeout.connect(self.redraw_edges)
        self.current_section = None
        self.name_editor = None
        # Cards dragged together (the selection when a selected card is dragged).
        self.drag_set = []
        self.drag_origins = {}
        # A link drag from a card's handle: the card it started on, the cards it links, its line.
        self.link_from = None
        self.link_set = []
        self.link_line = None
        self.scene().selectionChanged.connect(self.selection_hint)
        self.tickets = [
            t for t in window.data["ticket"] if t["project_id"] == project_id and not t["archived"]
        ]
        self.sections = ML.live_sections(window.data["section"], project_id)
        ids = {t["id"] for t in self.tickets}
        self.ticket_index = {t["id"]: t for t in window.data["ticket"]}
        self.relations = [
            r
            for r in window.data.get("relation", [])
            if not r["archived"] and r["ticket_id"] in ids and r["other_id"] in ids
        ]
        self.placements = {p["ticket_id"]: p for p in window.data["placement"]}
        self.section_ids = {s["id"] for s in self.sections}
        self.grips = {}
        collapsed, hidden = self.view_state()
        self.collapsed = set(collapsed.get(project_id, [])) & self.section_ids
        self.hidden = set(hidden.get(project_id, [])) & self.section_ids
        self.plan = ML.layout(self.sections, self.tickets, self.placements, self.collapsed, self.hidden)
        self.boxes = self.plan["boxes"]
        self.unsorted = self.plan["unsorted"]
        by_id = {s["id"]: s for s in self.sections}
        self.summaries = {s["id"]: self.summary(s["id"]) for s in self.sections}
        counts = {}
        for sid in self.plan["section_of"].values():
            counts[sid] = counts.get(sid, 0) + 1
        for sid, box in self.boxes.items():
            if box["collapsed"]:
                counts[sid] = self.summaries[sid]["count"]
        for sid, box in self.boxes.items():
            section = by_id[sid]
            rect = QRectF(box["x"], box["y"], box["width"], box["height"])
            self.regions.append((section, rect))
            fill = QColor(C["panel"] if box["depth"] % 2 == 0 else C["bg"])
            border = QColor(C["line"])
            shade = SECTION_SHADES.get(section.get("color", ""))
            if shade:
                fill, border = mix(fill, shade, 0.1), mix(border, shade, 0.55)
            region = self.scene().addRect(rect, QPen(border), QBrush(fill))
            region.setZValue(-8 + box["depth"] * 0.1)
            self.region_items[sid] = region
            header = SectionHeader(self, section, box["width"], counts.get(sid, 0))
            self.scene().addItem(header)
            header.setPos(box["x"], box["y"])
            self.headers[sid] = header
            if not box["collapsed"]:
                grip = SectionGrip(self, section)
                self.scene().addItem(grip)
                grip.setPos(rect.right() - GRIP_SIZE, rect.bottom() - GRIP_SIZE)
                self.grips[sid] = grip
        for t in self.tickets:
            if t["id"] not in self.plan["cards"]:
                continue
            node = TicketNode(self, t, self.placements.get(t["id"]))
            self.scene().addItem(node)
            node.setPos(*self.plan["cards"][t["id"]])
            self.nodes[t["id"]] = node
            self.node_sections[t["id"]] = self.plan["section_of"][t["id"]]
            if getattr(window, "selected", None) == t["id"]:
                node.setSelected(True)
        if not self.sections:
            hint = self.scene().addText(
                "Add a section to organize this project.\nUnsorted tickets are in the side tray."
            )
            hint.setDefaultTextColor(QColor(C["muted"]))
            hint.setFont(text_font())
            hint.setPos(20, 25)
        self.building = False
        self.redraw_edges()
        self.update_scene_bounds()

    def update_scene_bounds(self):
        self.scene().setSceneRect(self.scene().itemsBoundingRect().adjusted(-12, -12, 12, 12))

    def drawBackground(self, p, rect):
        # Under Ukiyo-e the map is laid out on washi paper.
        p.fillRect(rect, scenery.paper_brush("bg") if scenery.active() else QColor(C["bg"]))
        spacing = 20 if self.transform().m11() >= 0.6 else 40
        pen = QPen(QColor(C["line"]))
        pen.setCosmetic(True)
        pen.setWidthF(1)
        p.setPen(pen)
        points = []
        left = math.floor(rect.left() / spacing) * spacing
        top = math.floor(rect.top() / spacing) * spacing
        for x in range(int(left), int(rect.right()) + spacing, spacing):
            for y in range(int(top), int(rect.bottom()) + spacing, spacing):
                points.append(QPointF(x, y))
        if points:
            p.drawPoints(QPolygonF(points))

    def obstacles(self, ends):
        """Card rectangles a connection should not cross: every card except its own two."""
        return [
            node.sceneBoundingRect().adjusted(-3, -3, 3, 3)
            for tid, node in self.nodes.items()
            if tid not in ends
        ]

    @staticmethod
    def anchor(rect, side, shift=0.0):
        """A point on one side of a card, moved along that side by shift (kept off the corners)."""
        if side in ("left", "right"):
            limit = max(0.0, rect.height() / 2 - 10)
            y = rect.center().y() + max(-limit, min(limit, shift))
            return QPointF(rect.right() if side == "right" else rect.left(), y)
        limit = max(0.0, rect.width() / 2 - 14)
        x = rect.center().x() + max(-limit, min(limit, shift))
        return QPointF(x, rect.bottom() if side == "bottom" else rect.top())

    @staticmethod
    def connector(start, out, end, into, bow=0.0):
        """A smooth curve that leaves start along out and arrives at end against into.

        out and into are the outward normals of the two card sides, so the line always meets
        a card at a right angle. bow pushes the middle of the curve sideways to dodge cards
        without tilting either end.
        """
        delta = end - start
        distance = math.hypot(delta.x(), delta.y())
        reach = max(22.0, min(110.0, distance * 0.45))
        path = QPainterPath(start)
        if not bow or distance < 1:
            path.cubicTo(start + out * reach, end + into * reach, end)
            return path
        along = delta / distance
        middle = (start + end) / 2 + QPointF(-along.y(), along.x()) * bow
        half = max(18.0, distance * 0.22)
        path.cubicTo(start + out * (reach * 0.7), middle - along * half, middle)
        path.cubicTo(middle + along * half, end + into * (reach * 0.7), end)
        return path

    @staticmethod
    def rounded(points, radius=13.0):
        """Straight runs through the given points, joined by quarter-circle corners."""
        path = QPainterPath(points[0])
        k = 1 - 0.5523  # control distance that makes a cubic follow a quarter circle
        last = len(points) - 2
        for index in range(1, len(points) - 1):
            before = points[index] - points[index - 1]
            after = points[index + 1] - points[index]
            run_in = math.hypot(before.x(), before.y())
            run_out = math.hypot(after.x(), after.y())
            # Neighbouring corners share a run, so each may use half of it; the first and
            # last runs belong to one corner only.
            r = min(radius, run_in if index == 1 else run_in / 2, run_out if index == last else run_out / 2)
            if r < 0.5:
                path.lineTo(points[index])
                continue
            before, after = before / run_in, after / run_out
            path.lineTo(points[index] - before * r)
            path.cubicTo(
                points[index] - before * (r * k), points[index] + after * (r * k), points[index] + after * r
            )
        path.lineTo(points[-1])
        return path

    @staticmethod
    def near(path, rects):
        """The rects that touch the box around a path's control points; the path stays inside
        that box. Edges count, since a straight route's box has no width or height."""
        box = path.controlPointRect()
        left, top, right, bottom = box.left(), box.top(), box.right(), box.bottom()
        return [
            r
            for r in rects
            if r.left() <= right and r.right() >= left and r.top() <= bottom and r.bottom() >= top
        ]

    @staticmethod
    def crossings(path, rects, steps=60):
        """How many path samples land inside an obstacle (fewer is better)."""
        # Plain numbers instead of QRectF.contains: this runs for every candidate route.
        boxes = [(r.left(), r.top(), r.right(), r.bottom()) for r in ProjectMap.near(path, rects)]
        if not boxes:
            return 0
        hits = 0
        for i in range(1, steps):
            point = path.pointAtPercent(i / steps)
            x, y = point.x(), point.y()
            for left, top, right, bottom in boxes:
                if left <= x <= right and top <= y <= bottom:
                    hits += 1
                    break
        return hits

    def port(self, rect, side):
        """Where the next link on this side of a card attaches.

        Links sharing a side are spread along it (centre first, then alternating either
        way) so two connections never leave a card on top of each other.
        """
        used = self.port_use.get((round(rect.x()), round(rect.y()), side), 0)
        step = 12 if side in ("left", "right") else 18
        return self.anchor(rect, side, ((used + 1) // 2) * step * (1 if used % 2 else -1))

    def lane(self, key, base, away, nested=False):
        """Coordinate of the next free lane in a channel, so parallel links never overlap.

        Lanes step away from the card. The second link of a pair instead takes the lane
        nearer the card when that lets it run inside the first without crossing it.
        """
        used = self.lanes.get(key, 0)
        if used == 1 and nested:
            return base - away * 7
        return base + away * 7 * used

    def join_side(self, target, towards):
        """The side of target where several links meet: one with room for the arrowhead and
        junction outside it (a card stacked right above leaves none), facing towards if it can."""
        depth = ARROW_LENGTH + 20
        strips = {
            "left": QRectF(target.left() - depth, target.top(), depth, target.height()),
            "right": QRectF(target.right(), target.top(), depth, target.height()),
            "top": QRectF(target.left(), target.top() - depth, target.width(), depth),
            "bottom": QRectF(target.left(), target.bottom(), target.width(), depth),
        }
        others = [
            node.sceneBoundingRect() for node in self.nodes.values() if node.sceneBoundingRect() != target
        ]
        d = towards - target.center()
        length = max(1.0, math.hypot(d.x(), d.y()))

        def score(side):
            clear = not any(rect.intersects(strips[side]) for rect in others)
            normal = NORMALS[side]
            return (clear, (normal.x() * d.x() + normal.y() * d.y()) / length)

        return max(strips, key=score)

    def best_route(self, source, target, rects, join=None):
        """The clearest route from one card (or header) to another.

        Candidates: side-to-side and top-to-bottom curves with their middle bowed either way,
        elbows between adjacent sides, a C-curve on one side, and stepped routes that run
        along the channels between columns and rows or down a gutter beside the column.
        Fewest cards crossed wins, then the shortest. Returns the line (ending inside the
        arrowhead), the arrow tip, both outward normals and how many samples still pass
        under other cards. join fixes the target side and tip that several links share.
        """
        candidates = []

        def tip_on(target_side):
            if join:
                return join["tip"] if target_side == join["side"] else None
            return self.port(target, target_side)

        def curve(source_side, target_side, bows=(0,)):
            start = self.port(source, source_side)
            tip = tip_on(target_side)
            if tip is None:
                return
            into = NORMALS[target_side]
            end = tip + into * LINE_INSET
            for bow in bows:
                path = self.connector(start, NORMALS[source_side], end, into, bow)
                candidates.append((path, source_side, target_side, tip, None))

        def step(source_side, target_side, bases):
            """Out of one side, along a channel at each base coordinate, and into the target."""
            start = self.port(source, source_side)
            tip = tip_on(target_side)
            if tip is None:
                return
            end = tip + NORMALS[target_side] * LINE_INSET
            sideways = source_side in ("left", "right")
            away = 1 if source_side in ("right", "bottom") else -1
            same = source_side == target_side
            for number, base in enumerate(bases):
                key = ("x" if sideways else "y", round(base))
                if sideways:
                    # A link on a lower port heading down (or a higher one heading up) fits inside.
                    shift = start.y() - source.center().y()
                    at = self.lane(key, base, away, number == 0 and shift * (end.y() - start.y()) > 0)
                    leave, arrive = (
                        (at - start.x()) * away,
                        ((at - end.x()) if same else (end.x() - at)) * away,
                    )
                    points = [start, QPointF(at, start.y()), QPointF(at, end.y()), end]
                else:
                    at = self.lane(key, base, away)
                    leave, arrive = (at - start.y()) * away, (end.y() - at) * away
                    points = [start, QPointF(start.x(), at), QPointF(end.x(), at), end]
                if leave >= 5 and arrive >= 5:
                    candidates.append((self.rounded(points), source_side, target_side, tip, key))

        wide = (0, -60, 60, -120, 120, -200, 200)
        right = target.left() >= source.right()
        left = target.right() <= source.left()
        below = target.top() >= source.bottom()
        above = target.bottom() <= source.top()
        if target.left() >= source.left() + 40:
            curve("right", "left", wide)
        if target.right() <= source.right() - 40:
            curve("left", "right", wide)
        if right:
            middle = (source.right() + target.left()) / 2
            step("right", "left", (source.right() + 15, middle, target.left() - 15 - LINE_INSET))
        if left:
            middle = (source.left() + target.right()) / 2
            step("left", "right", (source.left() - 15, middle, target.right() + 15 + LINE_INSET))
        if below:
            curve("bottom", "top", (0, -50, 50))
            gap = target.top() - source.bottom()
            step("bottom", "top", (source.bottom() + min(15, gap / 3), source.bottom() + gap / 2))
        if above:
            curve("top", "bottom", (0, -50, 50))
            gap = source.top() - target.bottom()
            step("top", "bottom", (source.top() - min(15, gap / 3), source.top() - gap / 2))
        for across, side, opposite in ((right, "right", "left"), (left, "left", "right")):
            if across and below:
                curve(side, "top")
                curve("bottom", opposite)
            if across and above:
                curve(side, "bottom")
                curve("top", opposite)
        band_top = min(source.top(), target.top())
        band_bottom = max(source.bottom(), target.bottom())
        band = [r for r in rects if r.bottom() >= band_top and r.top() <= band_bottom]
        curve("right", "right")
        step("right", "right", (max([source.right(), target.right()] + [r.right() for r in band]) + 16,))
        curve("left", "left")
        step("left", "left", (min([source.left(), target.left()] + [r.left() for r in band]) - 16,))
        if join:
            # Whatever the cards' places, some route reaches the shared side.
            for side in ("right", "left", "bottom", "top"):
                curve(side, join["side"], (0, -60, 60))
        # A route may not cut back through the two cards it joins either.
        own = [rect.adjusted(6, 6, -6, -6) for rect in (source, target)]
        index = min(
            range(len(candidates)),
            key=lambda i: (self.crossings(candidates[i][0], rects + own), candidates[i][0].length(), i),
        )
        path, source_side, target_side, tip, lane_key = candidates[index]
        # A shared tip already holds its place on the target side.
        for rect, side in ((source, source_side),) + (() if join else ((target, target_side),)):
            key = (round(rect.x()), round(rect.y()), side)
            self.port_use[key] = self.port_use.get(key, 0) + 1
        if lane_key:
            self.lanes[lane_key] = self.lanes.get(lane_key, 0) + 1
        return path, tip, NORMALS[source_side], NORMALS[target_side], self.crossings(path, rects)

    def portals(self, path, rects, color):
        """Rings where a connection dives under a card and where it comes back out."""
        rects = self.near(path, rects)
        items = []
        steps = 160
        previous = [False] * len(rects)
        for i in range(steps + 1):
            point = path.pointAtPercent(i / steps)
            for index, rect in enumerate(rects):
                inside = rect.contains(point)
                if inside != previous[index] and 0 < i < steps:
                    glow = QColor(color)
                    glow.setAlpha(60)
                    halo = self.scene().addEllipse(
                        QRectF(point.x() - 7, point.y() - 7, 14, 14), QPen(Qt.NoPen), QBrush(glow)
                    )
                    ring = self.scene().addEllipse(
                        QRectF(point.x() - 4, point.y() - 4, 8, 8),
                        QPen(QColor(color), 1.6),
                        QBrush(QColor(C["bg"])),
                    )
                    for item in (halo, ring):
                        item.setZValue(11)
                        item.setToolTip("This link passes under a card it is not connected to")
                    items += [halo, ring]
                previous[index] = inside
        return items

    def link_end(self, ticket_id):
        """Where a link to this ticket is drawn: its card, the collapsed strip it is in, or nowhere."""
        if ticket_id in self.nodes:
            return self.nodes[ticket_id].sceneBoundingRect(), ticket_id
        strip = self.plan["proxy"].get(ticket_id)
        if strip in self.headers:
            return self.headers[strip].sceneBoundingRect(), "section:" + strip
        return None, None

    def add_edge(self, source, target, color, style, tooltip, ends=(), count=1, arrow=True, join=None):
        rects = self.obstacles(ends)
        route, tip, out, into, crossing = self.best_route(source, target, rects, join)
        pen = QPen(QColor(color), 1.3 if arrow else 1.0)
        pen.setCosmetic(True)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        if style in DASHES:
            pen.setDashPattern(DASHES[style])
        # The line is drawn from the arrow back to its source, so the dash pattern starts at
        # the arrowhead and a dashed link never leaves a gap in front of it.
        edge = self.scene().addPath(route.toReversed(), pen)
        edge.setZValue(3)
        edge.setToolTip(tooltip)
        if not arrow:
            # A related link has no direction; the line simply runs into both cards.
            extra = self.portals(route, rects, color) if crossing else []
            self.edges.extend([edge, *extra])
            self.edge_records.append(
                {"ends": set(ends), "path": edge, "items": [edge, *extra], "pen": QPen(pen)}
            )
            return
        # Arrowhead and source dot share one item. The head points straight into the card
        # side it touches; the line ends inside it, so nothing pokes past the tip.
        # Joined links share one arrowhead, drawn by add_join.
        marks = QPainterPath() if join else self.arrowhead(tip, into)
        if route.length() > 3 * ARROW_LENGTH:
            # Short hops between neighbouring cards are all arrowhead; a dot would crowd it.
            marks.addEllipse(route.pointAtPercent(0) + out * 2.6, 2.3, 2.3)
        arrow = self.scene().addPath(marks, QPen(Qt.NoPen), QBrush(QColor(color)))
        arrow.setZValue(3)
        arrow.setToolTip(tooltip)
        extra = self.portals(route, rects, color) if crossing else []
        if count > 1:
            badge = self.scene().addSimpleText(str(count) + " links", text_font(0.8, True))
            badge.setBrush(QColor(color))
            middle = route.pointAtPercent(0.5)
            box = badge.boundingRect()
            badge.setPos(middle - QPointF(box.width() / 2, box.height() / 2))
            back = self.scene().addRect(
                badge.sceneBoundingRect().adjusted(-4, -1, 4, 1), QPen(QColor(color)), QBrush(QColor(C["bg"]))
            )
            for item in (back, badge):
                item.setZValue(4 + (item is badge))
                item.setToolTip(tooltip)
            extra += [back, badge]
        self.edges.extend([edge, arrow, *extra])
        self.edge_records.append(
            {"ends": set(ends), "path": edge, "items": [edge, arrow, *extra], "pen": QPen(pen)}
        )

    @staticmethod
    def arrowhead(tip, into):
        side = QPointF(-into.y(), into.x())
        back = tip + into * ARROW_LENGTH
        marks = QPainterPath(tip)
        marks.lineTo(back + side * ARROW_HALF)
        marks.lineTo(tip + into * (ARROW_LENGTH * 0.72))
        marks.lineTo(back - side * ARROW_HALF)
        marks.closeSubpath()
        return marks

    def add_join(self, end_key, join, color):
        """The arrowhead and junction dot where several blockers' links meet one card."""
        into = NORMALS[join["side"]]
        ends = set().union(*(entry["ends"] for entry in join["entries"]))
        ticket = self.ticket_index.get(end_key)
        tooltip = (
            D.blockers_text(self.blockers(ticket), self.window.ticket_key)
            if ticket
            else str(len(join["entries"])) + " dependency links"
        )
        arrow = self.scene().addPath(self.arrowhead(join["tip"], into), QPen(Qt.NoPen), QBrush(QColor(color)))
        centre = join["tip"] + into * (ARROW_LENGTH + 9)
        dot = self.scene().addEllipse(
            QRectF(centre.x() - 4, centre.y() - 4, 8, 8), QPen(QColor(color), 1.4), QBrush(QColor(C["bg"]))
        )
        for item in (arrow, dot):
            item.setZValue(4)
            item.setToolTip(tooltip)
        self.edges += [arrow, dot]
        # Static: highlighting fades or shows it but never restyles its outline.
        self.edge_records.append(
            {"ends": ends, "path": dot, "items": [arrow, dot], "pen": dot.pen(), "static": True}
        )

    def focus_links(self, ticket_id):
        """Highlight one card's connections with marching dashes and fade the others."""
        self.focus_id = ticket_id
        self.focus_ids = set()
        for record in self.edge_records:
            related = ticket_id is not None and ticket_id in record["ends"]
            if related:
                self.focus_ids |= record["ends"]
            for item in record["items"]:
                item.setOpacity(1.0 if ticket_id is None or related else 0.18)
                item.setZValue(12 if related else 3 if item is record["path"] else item.zValue())
            if record.get("static"):
                continue
            pen = QPen(record["pen"])
            if related:
                pen.setWidthF(2.2)
                pen.setDashPattern([5, 3])
            record["path"].setPen(pen)
        for node in self.nodes.values():
            node.update()
        if ticket_id and self.focus_ids:
            self.ant_timer.start()
        else:
            self.ant_timer.stop()

    def march(self):
        """Move the dashes of highlighted links along, from prerequisite/parent to dependent/child."""
        # Paths run from the arrow back to the source, so a growing offset walks toward the arrow.
        self.ant_offset = (self.ant_offset + 1) % 8
        for record in self.edge_records:
            if self.focus_id in record["ends"] and not record.get("static"):
                pen = record["path"].pen()
                pen.setDashOffset(self.ant_offset)
                record["path"].setPen(pen)

    def begin_carry(self, header):
        """Collect a section's region, nested sections and cards so they move with its header."""
        sid = header.section["id"]
        inside = {
            s["id"] for s in self.sections if sid in [x["id"] for x in D.section_path(self.sections, s["id"])]
        }
        items = [self.region_items[s] for s in inside if s in self.region_items]
        items += [self.headers[s] for s in inside if s in self.headers and s != sid]
        items += [self.grips[s] for s in inside if s in self.grips]
        items += [node for tid, node in self.nodes.items() if self.node_sections.get(tid) in inside]
        self.carried = [(item, QPointF(item.pos()), item.zValue(), item.opacity()) for item in items]
        for item, _, z, _ in self.carried:
            item.setZValue(z + 60)
            item.setOpacity(0.72)
        header.setZValue(8 + 60)

    def carry_to(self, delta):
        if not self.carried:
            return
        self.carrying = True
        for item, origin, _, _ in self.carried:
            item.setPos(origin + delta)
        self.carrying = False
        self.redraw_soon()

    def end_carry(self):
        self.carrying = True
        for item, origin, z, opacity in self.carried:
            item.setPos(origin)
            item.setZValue(z)
            item.setOpacity(opacity)
        for header in self.headers.values():
            header.setZValue(8)
        self.carried = []
        self.carrying = False
        self.redraw_edges()

    def redraw_soon(self):
        if not self.redraw_timer.isActive():
            self.redraw_timer.start()

    def redraw_edges(self):
        if self.building:
            return
        self.redraw_timer.stop()
        for item in self.edges:
            self.scene().removeItem(item)
        self.edges = []
        self.edge_records = []
        self.lanes = {}
        self.port_use = {}
        # A link to a card inside a collapsed section ends on its strip; links that share
        # both ends and a kind are drawn once with a count.
        grouped = {}
        for ticket in self.tickets:
            links = [(x, Qt.DashLine, "#dfae65", "Dependency") for x in ticket["dependencies"]]
            if ticket.get("parent_id"):
                links.append((ticket["parent_id"], Qt.SolidLine, C["accent"], "Parent → child"))
            links += [
                (r["other_id"], Qt.DotLine, C["muted"], "Related")
                for r in self.relations
                if r["ticket_id"] == ticket["id"]
            ]
            for target, style, color, name in links:
                start, start_key = self.link_end(target)
                end, end_key = self.link_end(ticket["id"])
                if start is None or end is None or start_key == end_key:
                    continue
                entry = grouped.setdefault(
                    (start_key, end_key, name),
                    {"rects": (start, end), "style": style, "color": color, "ends": set(), "count": 0},
                )
                entry["ends"] |= {target, ticket["id"]}
                entry["count"] += 1
        # Several blockers of one card share a single arrowhead on one side of it (join_side).
        fans = {}
        for (_, end_key, name), entry in grouped.items():
            if name == "Dependency":
                fans.setdefault(end_key, []).append(entry)
        joins = {}
        for end_key, entries in fans.items():
            if len(entries) < 2:
                continue
            target = entries[0]["rects"][1]
            centre = sum((e["rects"][0].center() for e in entries), QPointF()) / len(entries)
            side = self.join_side(target, centre)
            joins[end_key] = {"side": side, "tip": self.port(target, side), "entries": entries}
            key = (round(target.x()), round(target.y()), side)
            self.port_use[key] = self.port_use.get(key, 0) + 1
        for (_, end_key, name), entry in grouped.items():
            count = entry["count"]
            self.add_edge(
                *entry["rects"],
                entry["color"],
                entry["style"],
                name if count == 1 else str(count) + " links · " + name,
                tuple(entry["ends"]),
                count,
                name != "Related",
                joins.get(end_key) if name == "Dependency" else None,
            )
        for end_key, join in joins.items():
            self.add_join(end_key, join, "#dfae65")
        for section in self.sections:
            node = self.headers.get(section["id"])
            if not node:
                continue
            for target in section.get("predecessor_ids", []):
                other = self.headers.get(target)
                if other:
                    self.add_edge(
                        other.sceneBoundingRect(),
                        node.sceneBoundingRect(),
                        "#ba94e5",
                        Qt.DotLine,
                        "Section sequence: before → after",
                    )

    def begin_hover(self, kind, source):
        self.clear_hover()
        self.hover_source = (kind, source)
        self.hover_timer.start()

    def target_at(self, kind, source, pos):
        if kind == "link":
            for tid, node in self.nodes.items():
                if tid not in self.link_set and node.sceneBoundingRect().contains(pos):
                    return ("ticket", tid, "center", node.sceneBoundingRect())
            return None
        if kind == "ticket":
            for tid, node in self.nodes.items():
                if tid == source or tid in self.dragged(source):
                    continue
                rect = node.sceneBoundingRect().adjusted(-14, 0, 14, 0)
                if rect.contains(pos):
                    if pos.x() <= rect.left() + 38:
                        return ("ticket", tid, "left", rect)
                    if pos.x() >= rect.right() - 38:
                        return ("ticket", tid, "right", rect)
        candidates = []
        for section, rect in self.regions:
            if kind == "section" and source in [
                s["id"] for s in D.section_path(self.sections, section["id"])
            ]:
                continue
            if rect.contains(pos):
                candidates.append((section, rect))
        if not candidates:
            return None
        section, rect = min(candidates, key=lambda pair: pair[1].width() * pair[1].height())
        if kind == "section" and section["id"] == self.boxes.get(source, {}).get("parent"):
            # Inside its own parent a section header simply moves.
            return None
        zone = "center"
        if kind == "section":
            if pos.x() < rect.left() + 24:
                zone = "left"
            elif pos.x() > rect.right() - 24:
                zone = "right"
        return ("section", section["id"], zone, rect)

    def consider_hover(self, kind, source, pos):
        if self.hover_source != (kind, source):
            self.begin_hover(kind, source)
        target = self.target_at(kind, source, pos)
        if (target[:3] if target else None) != (self.hover_target[:3] if self.hover_target else None):
            self.hover_target = target
            self.hover_elapsed.start()
            self.hover_armed = False
        self.draw_ghost()

    def advance_hover(self):
        if self.hover_target:
            self.hover_armed = self.hover_elapsed.elapsed() >= 1500
            self.draw_ghost()

    def ghost_text(self):
        kind, source = self.hover_source
        target_kind, target, zone, rect = self.hover_target
        if kind == "link":
            key = self.window.ticket_key
            tickets = {t["id"]: t for t in self.tickets}
            many = len(self.link_set) > 1
            subject = (
                str(len(self.link_set)) + " tickets block " if many else key(tickets[source]) + " blocks "
            )
            return subject + key(tickets[target])
        many = len(self.dragged(source)) if kind == "ticket" else 1
        if target_kind == "ticket" and many > 1:
            return (
                "Make " + str(many) + " dragged tickets CHILDREN"
                if zone == "right"
                else "A ticket has one parent: use the right edge"
            )
        if target_kind == "ticket":
            return "Make dragged ticket a CHILD" if zone == "right" else "Make dragged ticket the PARENT"
        if kind == "ticket" and many > 1:
            return "Place " + str(many) + " tickets INSIDE section · apply rules"
        if kind == "ticket":
            return "Place ticket INSIDE section · apply rules"
        return (
            "Nest section INSIDE"
            if zone == "center"
            else "Section comes BEFORE target"
            if zone == "left"
            else "Section comes AFTER target"
        )

    def draw_ghost(self):
        for item in self.ghost_items:
            self.scene().removeItem(item)
        self.ghost_items = []
        if not self.hover_target:
            return
        target_kind, target, zone, rect = self.hover_target
        rect = QRectF(rect)
        if zone == "left":
            rect.setWidth(24)
        elif zone == "right":
            rect.setLeft(rect.right() - 24)
        color = QColor(C["accent"] if self.hover_armed else "#dfae65")
        fill = QColor(color)
        fill.setAlpha(35)
        ghost = self.scene().addRect(rect, QPen(color, 2, Qt.DashLine), QBrush(fill))
        ghost.setZValue(10000)
        percent = min(100, int(self.hover_elapsed.elapsed() / 15)) if self.hover_elapsed.isValid() else 0
        armed = " · RELEASE TO CHOOSE THE LINK" if self.hover_source[0] == "link" else " · RELEASE TO CONFIRM"
        text = self.ghost_text() + (armed if self.hover_armed else " · hold " + str(percent) + "%")
        caption = self.scene().addSimpleText(text, text_font(0.95, True))
        caption.setBrush(color)
        visible = self.mapToScene(self.viewport().rect()).boundingRect()
        caption.setPos(
            max(visible.left() + 8, min(rect.left(), visible.right() - caption.boundingRect().width() - 8)),
            max(visible.top() + 8, rect.top() - 23),
        )
        caption.setZValue(10002)
        bg = self.scene().addRect(
            caption.sceneBoundingRect().adjusted(-4, -2, 4, 2), QPen(color), QBrush(QColor(C["bg"]))
        )
        bg.setZValue(10001)
        self.ghost_items = [ghost, bg, caption]

    def clear_hover(self):
        self.hover_timer.stop()
        for item in self.ghost_items:
            self.scene().removeItem(item)
        self.ghost_items = []
        self.hover_source = None
        self.hover_target = None
        self.hover_armed = False

    def blockers(self, ticket):
        """The ticket's blockers that still exist, finished or not."""
        return [self.ticket_index[d] for d in ticket["dependencies"] if d in self.ticket_index]

    def view_state(self):
        """This device's collapsed and hidden sections, per project (copies)."""
        settings = getattr(self.window, "data", {}).get("settings", {})
        return (
            {k: list(v) for k, v in settings.get("mapCollapsed", {}).items()},
            {k: list(v) for k, v in settings.get("mapHidden", {}).items()},
        )

    def summary(self, section_id):
        """Ticket count, cards per stage and blocked cards in a section and everything inside it."""
        inside = ML.subtree(self.sections, section_id)
        tickets = [t for t in self.tickets if self.plan["section_of"].get(t["id"]) in inside]
        stages = {}
        for t in tickets:
            stages[t["status"]] = stages.get(t["status"], 0) + 1
        blocked = getattr(self.window, "blocked", lambda t: False)
        return {
            "count": len(tickets),
            "stages": stages,
            "blocked": sum(1 for t in tickets if t["status"] != "done" and blocked(t)),
            "done": bool(tickets) and all(t["status"] == "done" for t in tickets),
        }

    def save_view(self, collapsed=None, hidden=None):
        """Store this project's collapsed or hidden sections on this device and redraw."""
        all_collapsed, all_hidden = self.view_state()
        patch = {}
        for key, values, store in (
            ("mapCollapsed", collapsed, all_collapsed),
            ("mapHidden", hidden, all_hidden),
        ):
            if values is None:
                continue
            values = sorted(set(values) & self.section_ids)
            if values:
                store[self.project_id] = values
            else:
                store.pop(self.project_id, None)
            patch[key] = store
        window = self.window
        QTimer.singleShot(0, lambda: window.execute("settings.save", patch))

    def toggle_collapse(self, section_id):
        self.save_view(collapsed=self.collapsed ^ {section_id})

    def collapse_all(self):
        self.save_view(collapsed=self.section_ids)

    def expand_all(self):
        self.save_view(collapsed=set())

    def focus_section(self, section_id):
        """Collapse everything except this section, what it contains and the sections around it."""
        keep = ML.subtree(self.sections, section_id) | {
            s["id"] for s in D.section_path(self.sections, section_id)
        }
        self.save_view(collapsed=self.section_ids - keep, hidden=self.hidden - keep)

    def collapse_finished(self):
        finished = {sid for sid, summary in self.summaries.items() if summary["done"]}
        if not finished:
            self.say("No section has only completed tickets.")
            return
        self.save_view(collapsed=self.collapsed | finished)

    def hide_section(self, section_id):
        self.say("Hidden sections are listed in the Unsorted tray.")
        self.save_view(hidden=self.hidden | {section_id})

    def show_section(self, section_id):
        self.save_view(hidden=self.hidden - {section_id})

    def show_all_sections(self):
        self.save_view(hidden=set())

    def hidden_sections(self):
        """Hidden sections for the tray, outermost first, with their ticket counts."""
        return [(s, self.summaries[s["id"]]["count"]) for s in self.sections if s["id"] in self.hidden]

    def set_current_section(self, section_id):
        """The section F2 renames: the one whose header was clicked last."""
        if section_id != self.current_section:
            self.current_section = section_id
            for header in self.headers.values():
                header.update()

    def selected_ids(self):
        return [tid for tid, node in self.nodes.items() if node.isSelected()]

    def sibling_obstacles(self, parent, exclude=""):
        """Rectangles, relative to parent, that a section placed in parent must not cover."""
        others = [
            (*box["rel"], box["width"], box["height"])
            for key, box in self.boxes.items()
            if key != exclude and box["parent"] == parent
        ]
        if parent in self.boxes:
            origin = self.boxes[parent]
            others += [
                (
                    node.pos().x() - origin["x"] - 4,
                    node.pos().y() - origin["y"] - 4,
                    CARD_WIDTH + 8,
                    CARD_HEIGHT + 8,
                )
                for tid, node in self.nodes.items()
                if self.node_sections.get(tid) == parent
            ]
        return others

    def spot_for(self, parent, x, y, width=GROUP_WIDTH, height=ML.MIN_HEIGHT, exclude=""):
        """A snapped free position for a section of this size inside parent ("" for the canvas)."""
        minimum = (ML.NEST_X, ML.HEADER_HEIGHT) if parent else (0, 0)
        return ML.free_spot(
            (ML.snap(x), ML.snap(y), width, height), self.sibling_obstacles(parent, exclude), minimum
        )

    def ask_name(self, scene_pos, text, save):
        """A name field over the canvas: Enter saves, Escape or clicking elsewhere cancels."""
        self.close_name_editor()
        editor = QLineEdit(text, self.viewport())
        editor.setObjectName("mapNameEditor")
        editor.setPlaceholderText("Section name")
        editor.setAccessibleName("Section name")
        editor.setMaxLength(200)
        editor.setFixedWidth(200)
        at = self.mapFromScene(scene_pos)
        editor.move(
            max(0, min(at.x(), self.viewport().width() - 204)),
            max(0, min(at.y(), self.viewport().height() - 30)),
        )
        editor.show()
        editor.setFocus(Qt.OtherFocusReason)
        editor.selectAll()
        editor.installEventFilter(self)
        self.name_editor = (editor, save)
        editor.returnPressed.connect(self.accept_name)
        return editor

    def accept_name(self):
        if not self.name_editor:
            return
        editor, save = self.name_editor
        name = editor.text().strip()
        self.close_name_editor()
        if name:
            QTimer.singleShot(0, lambda: save(name))

    def close_name_editor(self):
        if self.name_editor:
            editor, _ = self.name_editor
            self.name_editor = None
            editor.removeEventFilter(self)
            editor.hide()
            editor.deleteLater()

    def eventFilter(self, watched, event):
        if self.name_editor and watched is self.name_editor[0]:
            if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Escape:
                self.close_name_editor()
                return True
            if event.type() == QEvent.FocusOut:
                editor = watched

                def close_if_same():
                    if self.name_editor and self.name_editor[0] is editor:
                        self.close_name_editor()

                QTimer.singleShot(0, close_if_same)
        return super().eventFilter(watched, event)

    def remember_then(self, method, payload, originals):
        """Run a command and make Undo put the given records back."""
        undo = [self.remember(kind, record) for kind, record in originals]
        window = self.window
        result = window.execute(method, payload, refresh=False)
        if result:
            window.undo_action = lambda: window.execute("map.restore", {"records": undo})
        window.refresh()
        return result

    def save_section(self, section, patch):
        QTimer.singleShot(
            0,
            lambda: self.remember_then(
                "section.save", {"id": section["id"], **patch}, [("section", section)]
            ),
        )

    def rename_section(self, section):
        if section["id"] not in self.headers:
            return
        header = self.headers[section["id"]]
        self.set_current_section(section["id"])
        self.ask_name(
            header.scenePos() + QPointF(8, 4),
            section["name"],
            lambda name: name != section["name"] and self.save_section(section, {"name": name}),
        )

    def create_section_at(self, scene_pos, parent=""):
        """Name a new section in place; it is created where it was asked for, in free space."""
        origin = self.boxes[parent] if parent in self.boxes else {"x": 0, "y": 0}
        x, y = self.spot_for(parent, scene_pos.x() - origin["x"], scene_pos.y() - origin["y"])
        window = self.window

        def save(name):
            created = window.execute(
                "section.save",
                {
                    "project_id": self.project_id,
                    "name": name,
                    "parent_id": parent,
                    "placed": 1,
                    "x": x,
                    "y": y,
                    "sort_order": len(self.sections),
                },
                refresh=False,
            )
            if isinstance(created, dict):
                window.undo_action = lambda: window.execute("section.remove", {"id": created["id"]})
            window.refresh()

        return self.ask_name(QPointF(origin["x"] + x + 8, origin["y"] + y + 4), "", save)

    def add_section_in_view(self):
        """+ Section: a new root section near the top left of what is on screen."""
        corner = self.mapToScene(self.viewport().rect().topLeft()) + QPointF(24, 24)
        return self.create_section_at(QPointF(max(0, corner.x()), max(0, corner.y())))

    def remove_section(self, section):
        tickets = [t for t, sid in self.plan["section_of"].items() if sid == section["id"]]
        nested = [s for s in self.sections if s.get("parent_id") == section["id"]]
        message = "Remove the section " + section["name"] + "?\n\n"
        message += (
            str(len(tickets)) + " ticket(s) go back to automatic placement (Unsorted unless a rule matches)."
            if tickets
            else "It holds no tickets."
        )
        if nested:
            message += "\n" + str(len(nested)) + " nested section(s) move up one level."
        message += "\nTickets keep their labels and fields; nothing is deleted."
        if (
            QMessageBox.question(
                self.window,
                "Remove section",
                message + "\n\nCtrl+Z can undo it.",
                QMessageBox.Yes | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            != QMessageBox.Yes
        ):
            return
        originals = [("section", section)]
        originals += [
            ("section", s)
            for s in self.sections
            if s["id"] != section["id"]
            and (s.get("parent_id") == section["id"] or section["id"] in s.get("predecessor_ids", []))
        ]
        originals += [("placement", self.placements[t]) for t in tickets if t in self.placements]
        QTimer.singleShot(0, lambda: self.remember_then("section.remove", {"id": section["id"]}, originals))

    def group_tickets(self, ticket_ids):
        """Make a new section holding these tickets, inside their section when they share one."""
        ticket_ids = [t for t in ticket_ids if t in self.nodes or t in self.plan["section_of"]]
        if not ticket_ids:
            return
        homes = {self.plan["section_of"].get(t, "") for t in ticket_ids}
        parent = homes.pop() if len(homes) == 1 else ""
        parent = parent if parent in self.boxes else ""
        origin = self.boxes[parent] if parent else {"x": 0, "y": 0}
        corner = min(
            (self.nodes[t].pos() for t in ticket_ids if t in self.nodes),
            key=lambda p: (p.y(), p.x()),
            default=QPointF(),
        )
        height = ML.CONTENT_Y + len(ticket_ids) * (CARD_HEIGHT + ML.CARD_GAP) + 12
        x, y = self.spot_for(parent, corner.x() - origin["x"], corner.y() - origin["y"], GROUP_WIDTH, height)
        by_id = {t["id"]: t for t in self.tickets}
        originals = [("placement", self.placements[t]) for t in ticket_ids if t in self.placements]
        originals += [("ticket", by_id[t]) for t in ticket_ids if t in by_id]
        undo = [self.remember(kind, record) for kind, record in originals]
        window = self.window

        def commit():
            created = window.execute(
                "section.group",
                {
                    "section": {
                        "name": "New section",
                        "parent_id": parent,
                        "placed": 1,
                        "x": x,
                        "y": y,
                        "sort_order": len(self.sections),
                    },
                    "ticket_ids": ticket_ids,
                },
                refresh=False,
            )
            if isinstance(created, dict):

                def undo_group():
                    window.execute("map.restore", {"records": undo}, refresh=False)
                    window.execute("section.remove", {"id": created["id"]})

                window.undo_action = undo_group
            window.refresh()
            current = getattr(window, "map", None)
            if (
                isinstance(created, dict)
                and isinstance(current, ProjectMap)
                and created["id"] in current.headers
            ):
                current.rename_section(created)

        QTimer.singleShot(0, commit)

    def mouseDoubleClickEvent(self, event):
        at = event.position().toPoint()
        item = self.itemAt(at)
        if event.button() == Qt.LeftButton and (item is None or item in self.region_items.values()):
            pos = self.mapToScene(at)
            inside = [
                (rect.width() * rect.height(), section["id"])
                for section, rect in self.regions
                if rect.contains(pos) and not self.boxes[section["id"]]["collapsed"]
            ]
            self.create_section_at(pos, min(inside)[1] if inside else "")
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def say(self, text):
        if hasattr(self.window, "toast"):
            self.window.toast.setText(text)

    def region_rect(self, section_id):
        return next((rect for section, rect in self.regions if section["id"] == section_id), QRectF())

    def save_layout(self, changes, originals):
        """Save layout-only changes at once (they need no hold) and make them one Undo step."""
        undo = [self.remember(kind, record) for kind, record in originals]
        window = self.window

        def commit():
            if window.execute("map.save", {"records": changes}, refresh=False):
                window.undo_action = lambda: window.execute("map.restore", {"records": undo})
            window.refresh()

        QTimer.singleShot(0, commit)

    def drop_section(self, section, pos, delta, modifiers=Qt.NoModifier):
        """A section header was released: confirm an armed gesture, or move the section."""
        sid = section["id"]
        if self.hover_target and self.hover_armed:
            self.finish_hover("section", sid, pos)
            return
        over = self.hover_target
        self.clear_hover()
        if not sid or sid not in self.boxes or delta.manhattanLength() < 4:
            return
        if over:
            self.say("Hold over the target for 1.5 seconds, then release to confirm.")
            return
        parent = self.boxes[sid]["parent"]
        if parent and not self.region_rect(parent).contains(pos):
            self.say("To take a section out of its parent, use Move to root in its menu.")
            return
        self.move_section(section, delta, not modifiers & Qt.AltModifier)

    def move_section(self, section, delta, snap=True):
        sid = section["id"]
        box = self.boxes[sid]
        x, y = box["rel"][0] + delta.x(), box["rel"][1] + delta.y()
        if snap:
            x, y = ML.snap(x), ML.snap(y)
        parent = box["parent"]
        others = self.sibling_obstacles(parent, sid)
        minimum = (ML.NEST_X, ML.HEADER_HEIGHT) if parent else (0, 0)
        x, y = ML.free_spot((x, y, box["width"], box["height"]), others, minimum)
        if section.get("placed") and (x, y) == (section.get("x"), section.get("y")):
            return
        self.save_layout(
            [{"kind": "section", "data": {"id": sid, "placed": 1, "x": x, "y": y}}], [("section", section)]
        )

    def section_size(self, sid, delta, snap=False):
        box = self.boxes[sid]
        size = []
        for natural, current, change in zip(
            box["natural"], (box["width"], box["height"]), (delta.x(), delta.y())
        ):
            value = max(natural, current + change)
            if snap and value > natural:
                value = max(ML.snap(value), natural)
            size.append(value)
        return size

    def preview_size(self, sid, delta):
        width, height = self.section_size(sid, delta)
        box = self.boxes[sid]
        self.region_items[sid].setRect(QRectF(box["x"], box["y"], width, height))
        self.grips[sid].setPos(box["x"] + width - GRIP_SIZE, box["y"] + height - GRIP_SIZE)

    def resize_section(self, section, delta, snap=True):
        sid = section["id"]
        width, height = self.section_size(sid, delta, snap)
        box = self.boxes[sid]
        if (width, height) == (box["width"], box["height"]):
            self.preview_size(sid, QPointF())
            return
        self.save_layout(
            [{"kind": "section", "data": {"id": sid, "width": width, "height": height}}],
            [("section", section)],
        )

    def fit_section(self, section):
        self.save_layout(
            [{"kind": "section", "data": {"id": section["id"], "width": 0, "height": 0}}],
            [("section", section)],
        )

    def tidy(self, section_id=None):
        """Return a section's contents, or the whole map, to the automatic layout.

        Cards keep their sections; manually placed ones get the automatic coordinates.
        """
        inside = ML.subtree(self.sections, section_id) if section_id else set(self.section_ids)
        plan = ML.layout(self.sections, self.tickets, self.placements, tidy=inside)
        changes, originals = [], []
        for s in self.sections:
            if s["id"] not in inside:
                continue
            patch = {"width": 0, "height": 0}
            if s["id"] != section_id:
                patch.update(placed=0, x=0, y=0)
            if any(s.get(key, 0) != value for key, value in patch.items()):
                changes.append({"kind": "section", "data": {"id": s["id"], **patch}})
                originals.append(("section", s))
        for t in self.tickets:
            placement = self.placements.get(t["id"])
            if (
                placement
                and placement["manual"]
                and placement["section_id"] in inside
                and t["id"] in plan["relative"]
            ):
                x, y = plan["relative"][t["id"]]
                if (placement["x"], placement["y"]) != (x, y):
                    changes.append({"kind": "placement", "data": {"id": placement["id"], "x": x, "y": y}})
                    originals.append(("placement", placement))
        if not changes:
            self.say("The layout is already tidy.")
            return
        self.save_layout(changes, originals)

    def remember(self, kind, record):
        return {
            "kind": kind,
            "data": {key: record[key] for key in ("id", *D.DEFINITIONS[kind]["fields"]) if key in record},
        }

    def apply_confirmed(self, method, payload, records, message):
        if (
            QMessageBox.question(
                self.window,
                "Confirm map change",
                message + "\n\nApply this change? Ctrl+Z can undo it.",
                QMessageBox.Yes | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            != QMessageBox.Yes
        ):
            return
        self.apply_records(method, payload, records)

    def apply_records(self, method, payload, records):
        """Run a confirmed map change after this event; Undo restores the saved records."""

        def commit():
            if self.window.execute(method, payload, refresh=False):
                self.window.undo_action = lambda: self.window.execute("map.restore", {"records": records})
                self.window.refresh()

        QTimer.singleShot(0, commit)

    def commit_ticket(self, ticket, patch, message):
        self.apply_confirmed(
            "ticket.save", {"id": ticket["id"], **patch}, [self.remember("ticket", ticket)], message
        )

    def commit_section(self, section, patch, message):
        records = [self.remember("section", section)]
        if "parent_id" in patch:
            records.extend(self.remember("ticket", t) for t in self.tickets)
            proposed = [{**s, **patch} if s["id"] == section["id"] else s for s in self.sections]
            affected = []
            for placement in self.placements.values():
                if section["id"] in [s["id"] for s in D.section_path(proposed, placement["section_id"])]:
                    ticket = next((t for t in self.tickets if t["id"] == placement["ticket_id"]), None)
                    if ticket:
                        changes = D.section_classification(proposed, placement["section_id"], ticket)
                        if changes:
                            affected.append(ticket["title"] + ": " + str(changes))
            if affected:
                message += (
                    "\nInherited rule changes:\n"
                    + "\n".join(affected[:8])
                    + ("\n…" if len(affected) > 8 else "")
                )
        records.extend(self.remember("placement", p) for p in self.placements.values())
        self.apply_confirmed("section.save", {"id": section["id"], **patch}, records, message)

    def begin_link(self, node):
        """Start a link drag from a card's handle; a selected card brings the whole selection."""
        selected = self.selected_ids()
        tid = node.ticket["id"]
        self.link_set = selected if node.isSelected() and len(selected) > 1 else [tid]
        self.link_from = tid
        self.begin_hover("link", tid)
        pen = QPen(QColor(C["accent"]), 1.6, Qt.DashLine)
        pen.setCosmetic(True)
        self.link_line = self.scene().addPath(QPainterPath(), pen)
        self.link_line.setZValue(9999)
        self.set_current_section(None)

    def drag_link(self, pos):
        if not self.link_from:
            return
        path = QPainterPath(self.nodes[self.link_from].handle.scenePos())
        path.lineTo(pos)
        self.link_line.setPath(path)
        self.consider_hover("link", self.link_from, pos)

    def end_link(self):
        if self.link_line:
            self.scene().removeItem(self.link_line)
            self.link_line = None
        source = self.nodes.get(self.link_from)
        self.link_from = None
        if source:
            source.sync_handle()
        self.clear_hover()

    def finish_link(self, pos):
        if not self.link_from:
            return
        ids = list(self.link_set)
        target, armed = self.hover_target, self.hover_armed
        self.end_link()
        if not target:
            return
        if not armed:
            self.say("Hold over the card for 1.5 seconds, then release to choose the link.")
            return
        self.link_tickets(ids, target[1])

    def ancestors(self, ticket_id):
        by_id = {t["id"]: t for t in self.tickets}
        found = set()
        parent = by_id.get(ticket_id, {}).get("parent_id")
        while parent and parent not in found:
            found.add(parent)
            parent = by_id.get(parent, {}).get("parent_id")
        return found

    def ask_link(self, sources, target):
        """The link chosen between dragged tickets and a target card, or None when cancelled."""
        key = self.window.ticket_key
        ids = {t["id"] for t in sources}
        cycle = "would create a dependency cycle"
        unavailable = {}
        if ids & D.dependents(self.tickets, target["id"]):
            unavailable["blocks"] = cycle
        if ids & D.prerequisites(self.tickets, target["id"]):
            unavailable["blocked_by"] = cycle
        if ids & (self.ancestors(target["id"]) | {target["id"]}):
            unavailable["child"] = "would make a ticket its own parent"
        if len(sources) > 1:
            unavailable["parent"] = "a ticket has one parent"
        elif target["id"] in self.ancestors(sources[0]["id"]):
            unavailable["parent"] = "would make a ticket its own parent"
        details = ""
        if len(sources) > 1:
            lines = ["• " + key(t) + "  " + t["title"] for t in sources]
            details = "\n".join(lines[:10]) + ("\n…" if len(lines) > 10 else "")
        dialog = LinkChoiceDialog(self.window, [key(t) for t in sources], key(target), unavailable, details)
        return dialog.choice() if dialog.exec() == QDialog.Accepted else None

    def link_tickets(self, ids, target_id):
        """Link the dragged tickets to the target as chosen in one step, with one Undo."""
        tickets = {t["id"]: t for t in self.tickets}
        sources = [tickets[i] for i in ids if i in tickets and i != target_id]
        target = tickets.get(target_id)
        if not sources or not target:
            return
        choice = self.ask_link(sources, target)
        if not choice:
            return
        if choice in ("blocks", "blocked_by", "related"):
            # Saved as the target's whole list of that kind, so Undo saves the old list back.
            kind = {"blocks": "blocked_by", "blocked_by": "blocks", "related": "related"}[choice]
            current = [
                i for i in D.ticket_links(self.tickets, self.relations, target_id, kind) if i in tickets
            ]
            chosen = list(dict.fromkeys(current + [t["id"] for t in sources]))
            payload = {"ticket_id": target_id, "kind": kind}
            window = self.window

            def commit():
                if window.execute("ticket.set_links", {**payload, "other_ids": chosen}, refresh=False):
                    window.undo_action = lambda: window.execute(
                        "ticket.set_links", {**payload, "other_ids": current}
                    )
                    window.refresh()

            QTimer.singleShot(0, commit)
            return
        children = sources if choice == "child" else [target]
        records = [self.remember("ticket", t) for t in children]
        records += [
            self.remember("placement", self.placements[t["id"]])
            for t in children
            if t["id"] in self.placements
        ]
        if choice == "child":
            payload = {"parent_id": target_id, "child_ids": [t["id"] for t in sources]}
            self.apply_records("ticket.relate_many", payload, records)
        else:
            self.apply_records(
                "ticket.relate", {"parent_id": sources[0]["id"], "child_id": target_id}, records
            )

    def dragged(self, source):
        """The cards moving with source: the selection when source is part of it."""
        return self.drag_set if source in self.drag_set else [source]

    def begin_drag(self, node):
        selected = self.selected_ids()
        tid = node.ticket["id"]
        self.drag_set = selected if node.isSelected() and len(selected) > 1 else [tid]
        self.drag_origins = {t: QPointF(self.nodes[t].pos()) for t in self.drag_set if t in self.nodes}

    def reset_drag(self):
        """Put every dragged card back; a confirmed change redraws the map anyway."""
        self.carrying = True
        for tid, origin in self.drag_origins.items():
            if tid in self.nodes:
                self.nodes[tid].setPos(origin)
        self.carrying = False
        self.redraw_edges()

    def selection_hint(self):
        count = len(self.selected_ids())
        if count > 1:
            self.say(
                str(count) + " tickets selected · drag one onto a ticket's right edge to make them its "
                "children, or into a section"
            )

    def finish_group(self, source, ids, target, armed, pos):
        """A dragged selection was released over a section or a ticket."""
        target_kind, target_id, zone, rect = target
        tickets = {t["id"]: t for t in self.tickets}
        chosen = [tickets[i] for i in ids if i in tickets]
        if target_kind == "section":
            same = all(self.placements.get(t["id"], {}).get("section_id") == target_id for t in chosen)
            if not same and not armed:
                self.say("Hold over the target for 1.5 seconds, then release to confirm.")
                return
            lead = pos - QPointF(
                rect.x() + CONTENT_X + CARD_WIDTH / 2, rect.y() + CONTENT_Y + CARD_HEIGHT / 2
            )
            start = self.drag_origins.get(source, QPointF())
            items = []
            for t in chosen:
                offset = self.drag_origins.get(t["id"], start) - start
                items.append(
                    {
                        "ticket_id": t["id"],
                        "x": max(0, lead.x() + offset.x()),
                        "y": max(0, lead.y() + offset.y()),
                    }
                )
            originals = [
                ("placement", self.placements[t["id"]]) for t in chosen if t["id"] in self.placements
            ]
            payload = {"section_id": target_id, "items": items}
            if same:
                QTimer.singleShot(0, lambda: self.remember_then("placement.move_many", payload, originals))
                return
            changes = []
            for t in chosen:
                patch = D.section_classification(self.sections, target_id, t)
                if patch:
                    changes.append(t["title"] + ": " + ", ".join(k + " " + str(v) for k, v in patch.items()))
            name = next(s["name"] for s in self.sections if s["id"] == target_id)
            message = "Move " + str(len(chosen)) + " tickets into " + name + "\n"
            message += (
                "\n".join(changes[:8]) + ("\n…" if len(changes) > 8 else "")
                if changes
                else "No tag or field changes."
            )
            records = [self.remember(kind, record) for kind, record in originals]
            records += [self.remember("ticket", t) for t in chosen]
            self.apply_confirmed("placement.move_many", payload, records, message)
            return
        if not armed:
            self.say("Hold over the target for 1.5 seconds, then release to confirm.")
            return
        if zone != "right":
            self.say(
                "A ticket has one parent. Drop on a ticket's right edge to make the selection its children."
            )
            return
        parent = tickets[target_id]
        lines = [
            "• "
            + t["title"]
            + (" (replaces its current parent)" if t.get("parent_id") not in ("", None, parent["id"]) else "")
            for t in chosen
        ]
        message = (
            parent["title"]
            + " becomes the parent of "
            + str(len(chosen))
            + " tickets:\n"
            + "\n".join(lines[:12])
            + ("\n…" if len(lines) > 12 else "")
            + "\nEach child inherits the parent's tags and empty component/milestone fields."
        )
        records = [self.remember("ticket", t) for t in chosen]
        records += [
            self.remember("placement", self.placements[t["id"]]) for t in chosen if t["id"] in self.placements
        ]
        self.apply_confirmed(
            "ticket.relate_many",
            {"parent_id": parent["id"], "child_ids": [t["id"] for t in chosen]},
            records,
            message,
        )

    def finish_hover(self, kind, source, pos, node=None):
        target = self.hover_target
        armed = self.hover_armed
        group = self.dragged(source) if kind == "ticket" else [source]
        if node:
            self.reset_drag()
        self.clear_hover()
        if not target:
            return
        if len(group) > 1:
            self.finish_group(source, group, target, armed, pos)
            return
        target_kind, target_id, zone, rect = target
        if kind == "ticket":
            ticket = next(t for t in self.tickets if t["id"] == source)
            old = self.placements.get(source, {})
            # Position changes within the same section do not classify or link.
            if target_kind == "section" and old.get("section_id") == target_id:
                if node:
                    payload = {
                        "ticket_id": source,
                        "section_id": target_id,
                        "manual": 1,
                        "x": max(0, pos.x() - rect.x() - CONTENT_X - CARD_WIDTH / 2),
                        "y": max(0, pos.y() - rect.y() - CONTENT_Y - CARD_HEIGHT / 2),
                    }
                    records = [self.remember("placement", old)] if old else []

                    def move():
                        if self.window.execute("placement.save", payload, refresh=False):
                            self.window.undo_action = lambda: self.window.execute(
                                "map.restore", {"records": records}
                            )
                            self.window.refresh()

                    QTimer.singleShot(0, move)
                return
        if not armed:
            if hasattr(self.window, "toast"):
                self.window.toast.setText("Hold over the target for 1.5 seconds, then release to confirm.")
            return
        if kind == "ticket" and target_kind == "ticket":
            other = next(t for t in self.tickets if t["id"] == target_id)
            parent, child = (other, ticket) if zone == "right" else (ticket, other)
            records = [self.remember("ticket", child)]
            if child["id"] in self.placements:
                records.append(self.remember("placement", self.placements[child["id"]]))
            inherited = list(dict.fromkeys(child["labels"] + parent["labels"]))
            message = (
                parent["title"]
                + " → "
                + child["title"]
                + "\nCreate parent/child link. Child inherits parent tags and empty component/milestone fields.\nTags: "
                + (", ".join(inherited) or "none")
            )
            if child.get("parent_id"):
                message += "\nThis replaces the child's current parent link."
            self.apply_confirmed(
                "ticket.relate", {"parent_id": parent["id"], "child_id": child["id"]}, records, message
            )
        elif kind == "ticket":
            patch = D.section_classification(self.sections, target_id, ticket)
            records = [self.remember("ticket", ticket)]
            if old:
                records.append(self.remember("placement", old))
            changes = "\n".join(k + ": " + str(v) for k, v in patch.items()) or "No tag or field changes."
            self.apply_confirmed(
                "placement.save",
                {
                    "ticket_id": source,
                    "section_id": target_id,
                    "manual": 1,
                    "x": max(0, pos.x() - rect.x() - CONTENT_X - CARD_WIDTH / 2),
                    "y": max(0, pos.y() - rect.y() - CONTENT_Y - CARD_HEIGHT / 2),
                },
                records,
                "Move into "
                + next(s["name"] for s in self.sections if s["id"] == target_id)
                + "\n"
                + changes,
            )
        else:
            section = next(s for s in self.sections if s["id"] == source)
            other = next(s for s in self.sections if s["id"] == target_id)
            if zone == "center":
                self.commit_section(
                    section,
                    {"parent_id": target_id},
                    "Nest " + section["name"] + " inside " + other["name"] + "?",
                )
            elif zone == "right":
                self.commit_section(
                    section,
                    {
                        "predecessor_ids": list(
                            dict.fromkeys(section.get("predecessor_ids", []) + [target_id])
                        )
                    },
                    section["name"] + " comes AFTER " + other["name"],
                )
            else:
                self.commit_section(
                    other,
                    {"predecessor_ids": list(dict.fromkeys(other.get("predecessor_ids", []) + [source]))},
                    section["name"] + " comes BEFORE " + other["name"],
                )

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(TICKET_MIME):
            # A card from the Unsorted tray moves on its own.
            self.drag_set, self.drag_origins = [], {}
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(TICKET_MIME):
            source = bytes(event.mimeData().data(TICKET_MIME)).decode()
            if any(t["id"] == source for t in self.tickets):
                self.consider_hover("ticket", source, self.mapToScene(event.position().toPoint()))
                event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dragLeaveEvent(self, event):
        self.clear_hover()
        event.accept()

    def dropEvent(self, event):
        if event.mimeData().hasFormat(TICKET_MIME):
            source = bytes(event.mimeData().data(TICKET_MIME)).decode()
            if any(t["id"] == source for t in self.tickets):
                self.finish_hover("ticket", source, self.mapToScene(event.position().toPoint()))
                event.acceptProposedAction()
        else:
            super().dropEvent(event)

    def zoom_percent(self):
        return round(self.transform().m11() * 100)

    def zoom_by(self, factor):
        if not math.isfinite(factor) or factor <= 0:
            return self.zoom_percent()
        current = self.transform().m11()
        target = min(2.5, max(0.3, current * factor))
        self.scale(target / current, target / current)
        self.scaleChanged.emit(self.zoom_percent())
        return self.zoom_percent()

    def fit(self):
        self.update_scene_bounds()
        bounds = self.sceneRect()
        factor = min(
            1.0,
            max(
                0.3,
                min(
                    max(1, self.viewport().width() - 12) / max(1, bounds.width()),
                    max(1, self.viewport().height() - 12) / max(1, bounds.height()),
                ),
            ),
        )
        self.setTransform(QTransform.fromScale(factor, factor))
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().minimum())
        self.verticalScrollBar().setValue(self.verticalScrollBar().minimum())
        self.scaleChanged.emit(self.zoom_percent())

    def showEvent(self, event):
        super().showEvent(event)
        if self._first_show:
            self._first_show = False
            QTimer.singleShot(0, self.fit)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            self.zoom_by(1.15 if event.angleDelta().y() > 0 else 1 / 1.15)
            event.accept()
        else:
            super().wheelEvent(event)

    def mousePressEvent(self, event):
        """Shift- or Ctrl-drag on empty canvas draws a selection band; a plain drag pans."""
        if event.button() == Qt.LeftButton and event.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier):
            item = self.itemAt(event.position().toPoint())
            if item is None or item in self.region_items.values():
                self.setDragMode(QGraphicsView.RubberBandDrag)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self.dragMode() == QGraphicsView.RubberBandDrag:
            self.setDragMode(QGraphicsView.ScrollHandDrag)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.link_from:
            self.end_link()
            self.say("Link cancelled.")
            event.accept()
            return
        if event.key() == Qt.Key_Escape and self.selected_ids():
            self.scene().clearSelection()
            event.accept()
            return
        if event.key() == Qt.Key_A and event.modifiers() & Qt.ControlModifier:
            for node in self.nodes.values():
                node.setSelected(True)
            event.accept()
            return
        if event.key() == Qt.Key_F2 and self.current_section:
            section = next((s for s in self.sections if s["id"] == self.current_section), None)
            if section:
                self.rename_section(section)
                event.accept()
                return
        if event.modifiers() & Qt.ControlModifier and event.key() in (
            Qt.Key_Plus,
            Qt.Key_Equal,
            Qt.Key_Minus,
            Qt.Key_0,
        ):
            if event.key() == Qt.Key_0:
                self.fit()
            else:
                self.zoom_by(1 / 1.15 if event.key() == Qt.Key_Minus else 1.15)
            event.accept()
        else:
            super().keyPressEvent(event)


class UnsortedList(QListWidget):
    """The Map's Unsorted tray; drags tickets onto the canvas with the shared ticket MIME type."""

    def startDrag(self, actions):
        item = self.currentItem()
        if not item:
            return
        mime = QMimeData()
        mime.setData(TICKET_MIME, item.data(Qt.UserRole).encode())
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.MoveAction)
