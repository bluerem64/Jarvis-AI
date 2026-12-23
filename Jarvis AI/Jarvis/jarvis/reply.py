"""Reply text that settles onto the glass word by word, led by a point of light."""

import re
import time
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAbstractTextDocumentLayout, QImage, QLinearGradient, QPainter, QPalette, QRadialGradient, QRegion, QTextBlockFormat,
    QTextCharFormat, QTextCursor, QTextDocument,
)
from PySide6.QtWidgets import QFrame, QTextBrowser

from .look import CODE, Look, Spring, ease_out, fade, font, smooth

SETTLE = 0.26  # seconds for one word to come into focus
SPREAD = 0.12  # words that arrive together start within this time of each other
FADE = 26  # height of the soft edge where a long reply runs on
HINTS = QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
DIALECT = QTextDocument.MarkdownFeature.MarkdownDialectGitHub | QTextDocument.MarkdownFeature.MarkdownNoHTML


def presentable(markdown: str) -> str:
    """Half-arrived Markdown, closed off, so no stray symbols flash up and nothing reflows a moment later."""
    head, gap, last = markdown.rpartition("\n")
    if markdown.count("```") % 2:
        return markdown if last.strip("`") or not last else head
    last = re.sub(r"!?\[([^\]]*)(\]\([^)\s]*)?$", r"\1", last)  # a link whose address is still coming
    last = re.sub(r"(?<=\s)[*_`~]+$|^\s*([*_`~#]+|[-+]|\d+\.?)\s*$", "", last)
    for mark in ("**", "`"):
        if last.count(mark) % 2:
            last = last[:-len(mark)] if last.endswith(mark) else last.rstrip() + mark
    if last.replace("**", "").count("*") % 2 and last.endswith("*"):
        last = last[:-1]
    return head + gap + last


@dataclass
class Word:
    start: int
    end: int
    born: float
    rect: QRect | None = None  # known once the text has been laid out
    sharp: QImage | None = None  # its picture, for as long as it keeps the size `drawn`
    drawn: QSize | None = None
    blurred: QImage | None = None


class ReplyView(QTextBrowser):
    """Behaves like a label (`text`, `setText`), and can be selected, copied and scrolled."""

    grown = Signal()  # the text now needs another size

    def __init__(self) -> None:
        super().__init__(openLinks=False, frameShape=QFrame.Shape.NoFrame)
        self.setAccessibleName("Jarvis's reply")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        self.document().setDocumentMargin(0)
        self.document().setIndentWidth(20)
        self.setFont(font(18))
        self.look: Look | None = None
        self.moving = True
        self._raw = self._shown = ""
        self._words: list[Word] = []
        self._streaming = False
        self._drawn_at = 0.0
        self._late = QTimer(self, singleShot=True, interval=30, timeout=self._render)
        self._bead = Spring(rate=45, close=0.2), Spring(rate=45, close=0.2), Spring(rate=12)  # x, y, brightness
        self._bead_rect = QRect()
        self.verticalScrollBar().valueChanged.connect(lambda: self.viewport().update())

    # --- text ---------------------------------------------------------------------

    def text(self) -> str:
        return self._raw

    def setText(self, markdown: str) -> None:
        self._raw = markdown
        self._words, self._shown = [], ""
        self.verticalScrollBar().setValue(0)
        self._render()

    def restart(self) -> None:
        """The next `add` begins a new reply."""
        self._raw = self._shown = ""
        self._words = []
        self._drawn_at = 0.0  # so the first piece shows at once
        self.verticalScrollBar().setValue(0)
        self._late.stop()

    def add(self, piece: str, streaming: bool) -> None:
        self._raw += piece
        if streaming and not self._streaming:
            self._bead[2].jump(0.0)
        self._streaming = streaming
        if not streaming or time.monotonic() - self._drawn_at > 0.03:
            self._render()
        elif not self._late.isActive():
            self._late.start()

    def finish(self) -> None:
        if self._streaming:
            self._streaming = False
            self._render()

    def loadResource(self, _kind, _name):
        return None  # a reply never loads pictures, from the web or from this PC

    def restyle(self, look: Look) -> None:
        self.look = look
        palette = self.palette()
        for role, color in ((QPalette.ColorRole.Text, look.text), (QPalette.ColorRole.Base, fade(look.tint, 0)),
                            (QPalette.ColorRole.Link, look.text),
                            (QPalette.ColorRole.Highlight, fade(look.listen[1], 0.55)),
                            (QPalette.ColorRole.HighlightedText, look.text)):
            palette.setColor(role, color)
        self.setPalette(palette)
        if self._raw:
            self._render()

    def _render(self) -> None:
        self._late.stop()
        self._drawn_at = now = time.monotonic()
        document, chosen, scroll = self.document(), self.textCursor(), self.verticalScrollBar().value()
        chosen = (chosen.anchor(), chosen.position()) if chosen.hasSelection() else (0, 0)
        document.setMarkdown(presentable(self._raw) if self._streaming else self._raw, DIALECT)
        self._typeset()
        shown = document.toPlainText()
        if self.moving:
            start = len(self._shown)
            fresh = [(m.start(), m.end()) for m in re.finditer(r"\S+\s*", shown) if m.end() > start]
            gap = min(0.018, SPREAD / max(1, len(fresh)))
            self._words = [word for word in self._words if word.end <= len(shown)]
            self._words += [Word(max(a, start), b, now + i * gap) for i, (a, b) in enumerate(fresh)]
            for word in self._words:
                word.rect = None
        self._shown = shown
        cursor = self.textCursor()  # keeps what the person selected, and never leads the view to the end
        cursor.setPosition(min(chosen[0], len(shown)))
        cursor.setPosition(min(chosen[1], len(shown)), QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)
        self.grown.emit()
        self.verticalScrollBar().setValue(scroll)
        self.viewport().update()

    def _typeset(self) -> None:
        document = self.document()
        cursor = QTextCursor(document)
        cursor.beginEditBlock()
        cursor.select(QTextCursor.SelectionType.Document)
        lines = QTextBlockFormat()
        lines.setLineHeight(132, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        cursor.mergeBlockFormat(lines)
        block = document.begin()
        while block.isValid():
            style, cursor = block.blockFormat(), QTextCursor(block)
            first = block == document.begin()
            if level := style.headingLevel():
                cursor.select(QTextCursor.SelectionType.BlockUnderCursor if first else QTextCursor.SelectionType.LineUnderCursor)
                cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                big = QTextCharFormat()
                big.setFont(font({1: 23, 2: 21}.get(level, 18), 600))
                cursor.mergeCharFormat(big)
            space = QTextBlockFormat()
            space.setTopMargin(0 if first else 14 if level else 2 if block.textList() else 0)
            space.setBottomMargin(4 if level or block.textList() else 9 if block.next().isValid() else 0)
            cursor.mergeBlockFormat(space)
            pieces = block.begin()
            while not pieces.atEnd():
                piece = pieces.fragment()
                if piece.charFormat().fontFixedPitch():
                    code = QTextCharFormat()
                    code.setFontFamilies(CODE)
                    code.setProperty(QTextCharFormat.Property.FontPixelSize, 15)
                    code.setBackground(self.look.ink(0.1))
                    at = QTextCursor(document)
                    at.setPosition(piece.position())
                    at.setPosition(piece.position() + piece.length(), QTextCursor.MoveMode.KeepAnchor)
                    at.mergeCharFormat(code)
                pieces += 1
            block = block.next()
        cursor.endEditBlock()

    # --- size -----------------------------------------------------------------------

    def fit(self, width: int, tallest: int, measure: int) -> QSize:
        """Lays the text out in lines of `measure`, and returns the size it really takes up."""
        self.setFixedWidth(width)
        self.document().setTextWidth(measure)
        need = round(self.document().size().height() + 0.49)
        self.setFixedHeight(min(need, tallest))
        return QSize(round(self.document().idealWidth() + 0.49), self.height())

    def lines(self) -> list[QRectF]:
        """Where there are words, line by line; everywhere once the text scrolls."""
        if self.verticalScrollBar().maximum():
            return [QRectF(self.rect())]
        found, block = [], self.document().begin()
        while block.isValid():
            layout = block.layout()
            for i in range(layout.lineCount()):
                line = layout.lineAt(i).naturalTextRect().translated(layout.position())
                found.append(line.adjusted(-18 if block.textList() else 0, 0, 0, 0))  # with its bullet or number
            block = block.next()
        return found

    # --- motion -------------------------------------------------------------------------

    def step(self, dt: float) -> bool:
        """Moves the arriving words on. True while anything still moves."""
        now = time.monotonic()
        dirty = QRegion(self._bead_rect)
        for word in self._words:
            dirty += self._on_view(self._place(word)).adjusted(-6, -6, 6, 6)
        self._words = [word for word in self._words if now - word.born < SETTLE]
        x, y, light = self._bead
        light.target = 1.0 if self._streaming else 0.0
        if self._shown:
            end = self._caret(len(self._shown.rstrip()))
            if light.value == 0:
                x.jump(end.x()), y.jump(end.y())
            elif abs(y.target - end.y()) > 4:  # a new line: be there, don't fly across the text
                x.jump(end.x()), y.jump(end.y())
            x.target, y.target = end.x(), end.y()
        moving = [part.step(dt) for part in self._bead]
        self._bead_rect = self._on_view(QRectF(x.value - 2, y.value - 14, 30, 28).toAlignedRect())
        dirty += self._bead_rect
        if not dirty.isEmpty():
            self.viewport().update(dirty)
        return bool(self._words) or any(moving) or self._streaming

    def _on_view(self, rect: QRect) -> QRect:
        return rect.translated(0, -self.verticalScrollBar().value())

    def _caret(self, position: int) -> QPointF:
        """Where the text ends, at half the height of its line."""
        block = self.document().findBlock(position)
        corner = block.layout().position()
        line = block.layout().lineForTextPosition(position - block.position())
        if not line.isValid():
            return corner
        x = line.cursorToX(position - block.position())
        return corner + QPointF(x[0] if isinstance(x, tuple) else x, line.y() + line.ascent() * 0.66)

    def _place(self, word: Word) -> QRect:
        """The box around a word, or around everything it spans if it is broken over lines."""
        if word.rect:
            return word.rect
        block = self.document().findBlock(word.start)
        layout, box = block.layout(), QRectF()
        corner = layout.position()
        for i in range(layout.lineCount()):
            line = layout.lineAt(i)
            first, last = line.textStart() + block.position(), line.textStart() + line.textLength() + block.position()
            if last <= word.start or first >= word.end:
                continue
            a, b = (line.cursorToX(max(first, min(last, at)) - block.position()) for at in (word.start, word.end))
            a, b = (x[0] if isinstance(x, tuple) else x for x in (a, b))
            if word.start <= block.position():
                a -= 30  # the bullet or number arrives with its first word
            box |= QRectF(a, line.y(), max(1.0, b - a), line.height()).translated(corner)
        word.rect = box.toAlignedRect()
        return word.rect

    # --- painting ---------------------------------------------------------------------------

    def paintEvent(self, event) -> None:
        p = QPainter(self.viewport())
        p.setRenderHints(HINTS)
        scroll, now = self.verticalScrollBar().value(), time.monotonic()
        above, below = scroll > 0, scroll < self.verticalScrollBar().maximum()
        if above or below:
            layer = QImage(self.viewport().size() * self.devicePixelRatio(), QImage.Format.Format_ARGB32_Premultiplied)
            layer.setDevicePixelRatio(self.devicePixelRatio())
            layer.fill(0)
            q = QPainter(layer)
            q.setRenderHints(HINTS)
            self._draw(q, scroll, now, self.viewport().rect())
            q.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            height = self.viewport().height()
            for there, edge, inner in ((above, 0, FADE), (below, height, height - FADE)):
                if there:
                    veil = QLinearGradient(0, edge, 0, inner)
                    veil.setColorAt(0, Qt.GlobalColor.transparent)
                    veil.setColorAt(1, Qt.GlobalColor.black)
                    q.fillRect(QRectF(0, min(edge, inner), self.viewport().width(), FADE), veil)
            q.end()
            p.drawImage(0, 0, layer)
        else:
            self._draw(p, 0, now, event.rect())
        self._draw_bead(p)

    def _document(self, p: QPainter, clip: QRectF) -> None:
        context = QAbstractTextDocumentLayout.PaintContext()
        context.palette, context.clip = self.palette(), clip
        if self.textCursor().hasSelection():
            chosen = QAbstractTextDocumentLayout.Selection()
            chosen.cursor = self.textCursor()
            style = QTextCharFormat()
            style.setBackground(self.palette().highlight())
            chosen.format = style
            context.selections = [chosen]
        self.document().documentLayout().draw(p, context)

    def _draw(self, p: QPainter, scroll: int, now: float, area: QRect) -> None:
        p.save()
        p.translate(0, -scroll)
        seen = area.translated(0, scroll)
        settled = QRegion(seen)
        young = []
        for word in self._words:
            word_rect = self._place(word)
            settled -= word_rect
            if word_rect.intersects(seen):
                young.append((word, word_rect))
        p.setClipRegion(settled, Qt.ClipOperation.IntersectClip)
        self._document(p, QRectF(seen))
        p.restore()
        for word, rect in young:
            age = (now - word.born) / SETTLE
            if age <= 0:
                continue
            if word.drawn != rect.size():
                self._develop(word, rect)
            spot = QPointF(rect.topLeft()) + QPointF(-4, -4 - scroll + 4 * (1 - ease_out(age)))
            p.setOpacity(max(0.0, 1 - age) ** 1.4 * smooth(age * 4) * 0.85)
            p.drawImage(QRectF(spot, word.sharp.deviceIndependentSize()), word.blurred)
            p.setOpacity(smooth(age))
            p.drawImage(spot, word.sharp)
        p.setOpacity(1)

    def _develop(self, word: Word, rect: QRect) -> None:
        ratio = self.devicePixelRatio()
        size = rect.size() + QSize(8, 8)
        image = QImage(size * ratio, QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(ratio)
        image.fill(0)
        p = QPainter(image)
        p.translate(4 - rect.x(), 4 - rect.y())
        p.setClipRect(rect)
        self._document(p, QRectF(rect))
        p.end()
        word.sharp, word.drawn = image, rect.size()
        word.blurred = image.scaled(max(1, size.width() // 4), max(1, size.height() // 4),
                                    Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)

    def _draw_bead(self, p: QPainter) -> None:
        x, y, light = (part.value for part in self._bead)
        if light < 0.01:
            return
        at = QPointF(x + 13, y - self.verticalScrollBar().value())
        if not self.viewport().rect().contains(at.toPoint()):
            return
        p.setPen(Qt.PenStyle.NoPen)
        for radius, color, strength in ((12, self.look.listen[0], 0.45), (4, self.look.text, 1.0)):
            glow = QRadialGradient(at, radius)
            glow.setColorAt(0, fade(color, strength * light))
            glow.setColorAt(0.75 if radius < 5 else 0.3, fade(color, strength * light * (0.95 if radius < 5 else 0.4)))
            glow.setColorAt(1, fade(color, 0))
            p.setBrush(glow)
            p.drawEllipse(at, radius, radius)
