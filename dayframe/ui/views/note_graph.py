"""The Knowledge graph (KNW-10): notes as dots joined by their links, laid out by a small
force-directed layout. A click opens a note; the wheel zooms and dragging the background pans.

graph_layout is plain Python, so its placement can be tested without Qt.
"""

from __future__ import annotations

import hashlib
import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QGraphicsEllipseItem,
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
)

from ..theme import CURRENT as C
from ..theme import mix

# Room each note gets in the layout, in scene units.
SPACING = 90.0
ITERATIONS = 160
LABEL_CHARS = 28
# Dot sizes: the note in the middle, notes with many links, the rest.
CENTER_RADIUS = 11.0
BASE_RADIUS = 6.0
MAX_RADIUS = 10.0
# Colors by note type, as theme keys or fixed hues mixed into the theme.
TYPE_HUES = {
    "ticket": "#4aa3df",
    "meeting": "#c678dd",
    "person": "#e5a04b",
    "project": "#98c379",
    "daily": "#8a9bb0",
    "weekly": "#8a9bb0",
    "monthly": "#8a9bb0",
    "reference": "#56b6c2",
    "note": "#d7dae0",
}


def _seed(note_id):
    """A stable starting angle and radius for a note, so the same graph looks the same."""
    digest = hashlib.sha1(note_id.encode("utf-8")).digest()
    return digest[0] / 255.0 * 2 * math.pi, 0.35 + digest[1] / 255.0 * 0.65


def graph_layout(nodes, edges, center=None, iterations=ITERATIONS):
    """{id: (x, y)} for nodes (ids) joined by edges ([(a, b)]), centred on (0, 0).

    Fruchterman-Reingold with a cooling step: linked notes pull together and every pair
    pushes apart. The centre note, when given, stays at (0, 0). Deterministic for the same
    input.
    """
    ids = list(dict.fromkeys(nodes))
    if not ids:
        return {}
    count = len(ids)
    extent = SPACING * math.sqrt(count)
    pos = {}
    for note_id in ids:
        angle, radius = _seed(note_id)
        pos[note_id] = [math.cos(angle) * radius * extent / 2, math.sin(angle) * radius * extent / 2]
    if center in pos:
        pos[center] = [0.0, 0.0]
    links = [(a, b) for a, b in edges if a in pos and b in pos and a != b]
    k = SPACING
    heat = extent / 4
    cool = heat / (iterations + 1)
    for _ in range(iterations):
        moves = {note_id: [0.0, 0.0] for note_id in ids}
        for i, a in enumerate(ids):
            ax, ay = pos[a]
            for b in ids[i + 1 :]:
                dx, dy = ax - pos[b][0], ay - pos[b][1]
                distance = math.hypot(dx, dy) or 0.01
                push = k * k / distance
                moves[a][0] += dx / distance * push
                moves[a][1] += dy / distance * push
                moves[b][0] -= dx / distance * push
                moves[b][1] -= dy / distance * push
        for a, b in links:
            dx, dy = pos[a][0] - pos[b][0], pos[a][1] - pos[b][1]
            distance = math.hypot(dx, dy) or 0.01
            pull = distance * distance / k
            moves[a][0] -= dx / distance * pull
            moves[a][1] -= dy / distance * pull
            moves[b][0] += dx / distance * pull
            moves[b][1] += dy / distance * pull
        for note_id, (mx, my) in moves.items():
            if note_id == center:
                continue
            length = math.hypot(mx, my) or 0.01
            step = min(length, heat)
            pos[note_id][0] += mx / length * step
            pos[note_id][1] += my / length * step
        heat = max(heat - cool, 1.0)
    if center not in pos:
        cx = sum(p[0] for p in pos.values()) / count
        cy = sum(p[1] for p in pos.values()) / count
        for p in pos.values():
            p[0] -= cx
            p[1] -= cy
    return {note_id: (round(p[0], 2), round(p[1], 2)) for note_id, p in pos.items()}


def type_color(kind):
    return QColor(mix(TYPE_HUES.get(kind, TYPE_HUES["note"]), C["text"], 0.15))


def short(text):
    text = " ".join(str(text or "").split())
    return text if len(text) <= LABEL_CHARS else text[: LABEL_CHARS - 1] + "…"


class NoteDot(QGraphicsEllipseItem):
    def __init__(self, graph, node, radius):
        super().__init__(-radius, -radius, radius * 2, radius * 2)
        self.graph = graph
        self.node = node
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(node["title"] + "\n" + node.get("detail", ""))
        self.setFlag(QGraphicsItem.ItemIsSelectable, False)
        self.setZValue(2)

    def hoverEnterEvent(self, event):
        self.graph.highlight(self.node["id"])
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        self.graph.highlight(None)
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            event.accept()
            self.graph.note_clicked.emit(self.node["id"])
            return
        super().mousePressEvent(event)


class NoteGraph(QGraphicsView):
    """graph is {"nodes": [{"id", "title", "type", "detail"}], "edges": [(a, b)], "center"}."""

    note_clicked = Signal(str)

    def __init__(self, graph, parent=None):
        super().__init__(parent)
        self.setObjectName("noteGraph")
        self.setAccessibleName("Graph of linked notes")
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setBackgroundBrush(QColor(C["bg"]))
        self.setFrameShape(QGraphicsView.NoFrame)
        self.dots = {}
        self.labels = {}
        self.lines = []
        self.build(graph)

    def build(self, graph):
        scene = self.scene()
        scene.clear()
        self.dots, self.labels, self.lines = {}, {}, []
        nodes = {n["id"]: n for n in graph["nodes"]}
        edges = [(a, b) for a, b in graph["edges"] if a in nodes and b in nodes]
        center = graph.get("center")
        places = graph_layout(list(nodes), edges, center)
        degree = {}
        for a, b in edges:
            degree[a] = degree.get(a, 0) + 1
            degree[b] = degree.get(b, 0) + 1
        line_color = QColor(C["line"])
        for a, b in edges:
            (ax, ay), (bx, by) = places[a], places[b]
            line = QGraphicsLineItem(ax, ay, bx, by)
            line.setPen(QPen(line_color, 1.2))
            line.setZValue(0)
            line.ends = (a, b)
            scene.addItem(line)
            self.lines.append(line)
        font = QFont(self.font())
        font.setPointSizeF(max(7.0, font.pointSizeF() * 0.85))
        for note_id, node in nodes.items():
            x, y = places[note_id]
            radius = (
                CENTER_RADIUS
                if note_id == center
                else min(MAX_RADIUS, BASE_RADIUS + degree.get(note_id, 0) * 0.6)
            )
            dot = NoteDot(self, node, radius)
            dot.setPos(x, y)
            color = type_color(node["type"])
            dot.setBrush(QBrush(color))
            dot.setPen(
                QPen(
                    QColor(C["accent"]) if note_id == center else color.darker(140),
                    2 if note_id == center else 1,
                )
            )
            scene.addItem(dot)
            self.dots[note_id] = dot
            label = QGraphicsSimpleTextItem(short(node["title"]))
            label.setFont(font)
            label.setBrush(QBrush(QColor(C["text"] if note_id == center else C["muted"])))
            width = label.boundingRect().width()
            label.setPos(x - width / 2, y + radius + 2)
            label.setZValue(1)
            scene.addItem(label)
            self.labels[note_id] = label
        bounds = scene.itemsBoundingRect().adjusted(-40, -40, 40, 40)
        scene.setSceneRect(bounds if not bounds.isEmpty() else QRectF(-100, -100, 200, 200))

    def highlight(self, note_id):
        """Brighten a note's links and neighbours; None puts everything back."""
        neighbours = set()
        for line in self.lines:
            on = note_id is not None and note_id in line.ends
            if on:
                neighbours.update(line.ends)
            line.setPen(QPen(QColor(C["accent"] if on else C["line"]), 2 if on else 1.2))
        for other, label in self.labels.items():
            lit = note_id is None or other in neighbours or other == note_id
            label.setOpacity(1.0 if lit else 0.35)
            self.dots[other].setOpacity(1.0 if lit else 0.4)

    def fit(self):
        rect = self.scene().sceneRect()
        if rect.isEmpty():
            return
        self.fitInView(rect, Qt.KeepAspectRatio)
        # Never blow a small graph up beyond its natural size.
        if self.transform().m11() > 1.4:
            self.resetTransform()
            self.scale(1.4, 1.4)
            self.centerOn(QPointF(0, 0))

    def showEvent(self, event):
        super().showEvent(event)
        self.fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        scale = self.transform().m11() * factor
        if 0.15 <= scale <= 4:
            self.scale(factor, factor)
        event.accept()
