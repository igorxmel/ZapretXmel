"""Предпросмотр медиа из одобренного снимка каталога."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from functools import partial

from PyQt6.QtCore import QBuffer, QElapsedTimer, QIODevice, QSize, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QImageReader, QMovie, QPainter, QPixmap
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtMultimediaWidgets import QVideoWidget
from PyQt6.QtWidgets import (
    QDialog,
    QGraphicsBlurEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.core import community_ui, ui_catalog_media, ui_packages
from app.ui.theme.tokens import BRAND, COLORS, SPACE
from app.ui.widgets import icon_pixmap

_DOWNLOADS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="shell-preview")
ALIGN_CENTER = Qt.AlignmentFlag.AlignCenter
ASPECT = Qt.AspectRatioMode.KeepAspectRatio
COVER = Qt.AspectRatioMode.KeepAspectRatioByExpanding
SMOOTH = Qt.TransformationMode.SmoothTransformation


def read_pixmap(data: bytes, limit: int = 3840, *, scaled: bool = True) -> QPixmap:
    with_buffer = QBuffer()
    with_buffer.setData(data)
    if not with_buffer.open(QIODevice.OpenModeFlag.ReadOnly):
        return QPixmap()
    reader = QImageReader(with_buffer)
    size = reader.size()
    if not size.isValid() or max(size.width(), size.height()) > limit:
        return QPixmap()
    if scaled and (size.width() > 1600 or size.height() > 900):
        reader.setScaledSize(size.scaled(1600, 900, ASPECT))
    return QPixmap.fromImage(reader.read())


def _load_frames(
    entry: community_ui.Entry, read_asset: Callable[[ui_catalog_media.Media], bytes],
) -> list[tuple[str, bytes]]:
    preview = entry.preview
    if preview is None:
        return []

    files = [("screen", image) for image in preview.screenshots]
    if preview.gif:
        files.insert(0, ("gif", preview.gif))
    if preview.poster:
        files.insert(0, ("video", preview.poster))
    return [(kind, read_asset(image)) for kind, image in files]


class _Picture(QLabel):
    clicked = pyqtSignal()

    def __init__(self, *, backdrop: bool = False, foreground: bool = True):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._backdrop = backdrop
        self._foreground = foreground
        self._original = QPixmap()
        self._blurred = QPixmap()

    def present(self, image: QPixmap) -> None:
        self._original = image
        if self._backdrop:
            self._blurred = image.scaled(16, 16, ASPECT, SMOOTH)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._original.isNull():
            super().paintEvent(event)
            return
        painter = QPainter(self)
        if not self._blurred.isNull():
            background = self._blurred.scaled(self.size(), COVER, SMOOTH)
            painter.drawPixmap(
                (self.width() - background.width()) // 2,
                (self.height() - background.height()) // 2, background,
            )
            painter.fillRect(self.rect(), QColor(15, 16, 20, 140))
        if self._foreground:
            image = self._original.scaled(self.size(), ASPECT, SMOOTH)
            painter.drawPixmap(
                (self.width() - image.width()) // 2,
                (self.height() - image.height()) // 2, image,
            )
        painter.end()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _VideoPage(_Picture):
    """Плеер рисует кадр без полей, а свободное место заполняет размытая копия."""

    def __init__(self):
        super().__init__(backdrop=True, foreground=False)
        self.output = QVideoWidget(self)
        self._backdrop_timer = QElapsedTimer()
        sink = self.output.videoSink()
        sink.videoSizeChanged.connect(self._fit_video)
        sink.videoFrameChanged.connect(self._refresh_backdrop)
        self.output.hide()

    def _refresh_backdrop(self, frame) -> None:
        if not self.isVisible() or not frame.isValid():
            return
        if self._backdrop_timer.isValid() and self._backdrop_timer.elapsed() < 250:
            return
        self._backdrop_timer.start()
        image = frame.toImage().scaled(16, 16, ASPECT, SMOOTH)
        if not image.isNull():
            self.present(QPixmap.fromImage(image))


    def _fit_video(self) -> None:
        size = self.output.videoSink().videoSize()
        if size.isEmpty():
            self._backdrop_timer.invalidate()
            self.output.hide()
            return
        size.scale(self.size(), ASPECT)
        self.output.setGeometry(
            (self.width() - size.width()) // 2,
            (self.height() - size.height()) // 2, size.width(), size.height(),
        )
        self.output.show()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_video()


class ShellGallery(QWidget):
    """Скриншоты, GIF и видео, без загрузки пакета оболочки."""

    _completed = pyqtSignal(object, object)

    def __init__(self):
        super().__init__()
        self._entry: community_ui.Entry | None = None
        self._local_reader: Callable[[ui_catalog_media.Media], bytes] | None = None
        self._pending: Future | None = None
        self._frames: list[tuple[str, bytes, QPixmap]] = []
        self._index = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(SPACE["sm"])

        stage = QWidget()
        stage.setObjectName("ShellGalleryStage")
        stage.setMinimumHeight(140)
        grid = QGridLayout(stage)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(0)
        self._pages = QStackedWidget()
        self._picture = _Picture(backdrop=True)
        self._picture.clicked.connect(self._zoom)
        self._message = QLabel(alignment=ALIGN_CENTER, wordWrap=True)
        self._message.setObjectName("Muted")
        self._video = _VideoPage()
        self._player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._player.setAudioOutput(self._audio)
        self._player.setVideoOutput(self._video.output)
        self._player.errorOccurred.connect(self._video_error)
        self._player.mediaStatusChanged.connect(self._video_status)
        self._source = QBuffer(self)
        self._movie_source = QBuffer(self)
        self._movie = QMovie(self._movie_source, b"gif", self)
        self._movie.frameChanged.connect(self._gif_frame)
        for page in (self._picture, self._message, self._video):
            self._pages.addWidget(page)
        grid.addWidget(self._pages, 0, 0)

        self._previous = self._arrow("Предыдущий кадр", -1)
        self._next = self._arrow("Следующий кадр", 1)
        centre = Qt.AlignmentFlag.AlignVCenter
        grid.addWidget(self._previous, 0, 0, Qt.AlignmentFlag.AlignLeft | centre)
        grid.addWidget(self._next, 0, 0, Qt.AlignmentFlag.AlignRight | centre)
        self._play = QPushButton()
        self._play.setIcon(icon_pixmap("gallery-play", "#ffffff", 24))
        self._play.setIconSize(QSize(24, 24))
        self._play.setObjectName("ShellGalleryPlay")
        self._play.setFixedSize(44, 44)
        self._play.setAccessibleName("Воспроизвести")
        self._play.clicked.connect(self._play_current)
        grid.addWidget(self._play, 0, 0, ALIGN_CENTER)
        root.addWidget(stage, 1)

        strip = QScrollArea()
        strip.setFrameShape(QScrollArea.Shape.NoFrame)
        strip.setWidgetResizable(True)
        strip.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        strip.setFixedHeight(67)
        thumbnails = QWidget()
        self._thumbs = QHBoxLayout(thumbnails)
        self._thumbs.setContentsMargins(0, 0, 0, 0)
        self._thumbs.setSpacing(SPACE["sm"])
        self._thumbs.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        strip.setWidget(thumbnails)
        self._strip = strip
        root.addWidget(strip)
        self._completed.connect(self._finish)
        self._placeholder("Предпросмотр недоступен.")

    def _arrow(self, label: str, step: int) -> QToolButton:
        button = QToolButton()
        button.setObjectName("ShellGalleryArrow")
        button.setAccessibleName(label)
        button.setToolTip(label)
        side = "left" if step < 0 else "right"
        button.setIcon(icon_pixmap(f"gallery-{side}", "#ffffff", 24))
        button.setIconSize(QSize(24, 24))
        button.setFixedSize(36, 44)
        button.clicked.connect(partial(self._step, step))
        return button

    def _step(self, step: int) -> None:
        if self._frames:
            self._select((self._index + step) % len(self._frames))

    def _submit(self, function, done) -> None:
        self._cancel_download()
        future = self._pending = _DOWNLOADS.submit(function)
        future.add_done_callback(lambda completed: self._deliver(completed, done))

    def _deliver(self, future, done) -> None:
        with suppress(RuntimeError):
            self._completed.emit(future, done)

    def _finish(self, future: Future, done) -> None:
        if future is not self._pending:
            return
        self._pending = None
        try:
            result = future.result()
        except ui_packages.PackageError as error:
            self._placeholder(str(error))
        else:
            done(result)

    def set_entry(
        self, entry: community_ui.Entry | None, *,
        local_reader: Callable[[ui_catalog_media.Media], bytes] | None = None,
    ) -> None:
        if entry == self._entry and local_reader == self._local_reader:
            return
        self._entry = entry
        self._local_reader = local_reader
        self._cancel_download()
        self._stop()
        self._frames = []
        while self._thumbs.count():
            self._thumbs.takeAt(0).widget().deleteLater()
        if entry is None or entry.preview is None:
            self._placeholder("У этой оболочки пока нет материалов для просмотра.")
            return
        self._placeholder("Загружаю материалы…")
        read_asset = local_reader or partial(community_ui.media, entry.name)
        self._submit(partial(_load_frames, entry, read_asset), self._show_frames)

    def _cancel_download(self) -> None:
        if self._pending is not None:
            pending, self._pending = self._pending, None
            pending.cancel()

    def _placeholder(self, text: str) -> None:
        self._message.setText(text)
        self._pages.setCurrentWidget(self._message)
        self._play.hide()
        self._previous.hide()
        self._next.hide()
        self._strip.setVisible(bool(self._frames))
        if self._frames:
            self._previous.show()
            self._next.show()

    def _show_frames(self, frames: list[tuple[str, bytes]]) -> None:
        self._frames = [
            (kind, data, pixmap)
            for kind, data in frames if not (pixmap := read_pixmap(data)).isNull()
        ]
        if not self._frames:
            self._placeholder("Не удалось открыть изображения предпросмотра.")
            return
        for index, (kind, _data, pixmap) in enumerate(self._frames):
            button = QPushButton()
            button.setObjectName("ShellGalleryThumb")
            button.setFixedSize(96, 54)
            button.setAccessibleName({"video": "Видео", "gif": "GIF"}.get(
                kind, f"Скриншот {sum(frame[0] == 'screen' for frame in self._frames[:index+1])}",
            ))
            button.clicked.connect(partial(self._select, index))
            layer = QGridLayout(button)
            layer.setContentsMargins(3, 3, 3, 3)
            picture = QLabel(alignment=ALIGN_CENTER)
            picture.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            thumb = pixmap.scaled(88, 46, COVER, SMOOTH)
            picture.setPixmap(thumb.copy(
                (thumb.width() - 88) // 2, (thumb.height() - 46) // 2, 88, 46,
            ))
            layer.addWidget(picture, 0, 0)
            if kind in {"video", "gif"}:
                blur = QGraphicsBlurEffect(picture)
                blur.setBlurRadius(7)
                picture.setGraphicsEffect(blur)
                icon = QLabel(alignment=ALIGN_CENTER)
                icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                icon.setPixmap(icon_pixmap("gallery-play", "#ffffff", 18).pixmap(18))
                layer.addWidget(icon, 0, 0)
            self._thumbs.addWidget(button)
        self._strip.show()
        self._select(0)

    def _select(self, index: int) -> None:
        self._cancel_download()
        self._stop()
        self._index = index
        kind, _data, image = self._frames[index]
        self._pages.setCurrentWidget(self._picture)
        self._picture.present(image)
        self._play.setVisible(kind in {"video", "gif"})
        self._play.setAccessibleName("Воспроизвести видео" if kind == "video" else "Запустить GIF")
        self._previous.setVisible(len(self._frames) > 1)
        self._next.setVisible(len(self._frames) > 1)
        accent = self._entry.preview.accent if self._entry and self._entry.preview else ""
        for position in range(self._thumbs.count()):
            thumb = self._thumbs.itemAt(position).widget()
            border = (accent or BRAND["orange"]) if position == index else COLORS["border"]
            thumb.setStyleSheet(f"QPushButton#ShellGalleryThumb {{ border: 1px solid {border}; }}")

    def _zoom(self) -> None:
        if not self._frames or self._frames[self._index][0] != "screen":
            return
        with_dialog = QDialog(self)
        with_dialog.setWindowTitle("Скриншот оболочки")
        layout = QVBoxLayout(with_dialog)
        picture = _Picture()
        layout.addWidget(picture, 1)
        close = QPushButton("Закрыть")
        close.clicked.connect(with_dialog.accept)
        layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
        room = self.screen().availableGeometry()
        with_dialog.resize(int(room.width() * .82), int(room.height() * .82))
        picture.present(read_pixmap(self._frames[self._index][1], scaled=False))
        with_dialog.exec()

    def _play_current(self) -> None:
        if self._entry is None or self._entry.preview is None or not self._frames:
            return
        kind, data, _image = self._frames[self._index]
        if kind == "video" and (video := self._entry.preview.video):
            self._placeholder("Загружаю видео…")
            read_asset = self._local_reader or partial(community_ui.media, self._entry.name)
            self._submit(partial(read_asset, video), partial(self._play_video, video.file))
        elif kind == "gif":
            self._movie_source.setData(data)
            self._movie_source.open(QIODevice.OpenModeFlag.ReadOnly)
            self._movie.setDevice(self._movie_source)
            self._movie.start()
            self._play.hide()

    def _gif_frame(self, _frame: int) -> None:
        self._picture.present(self._movie.currentPixmap())

    def _play_video(self, file: str, data: bytes) -> None:
        self._source.setData(data)
        self._source.open(QIODevice.OpenModeFlag.ReadOnly)
        self._video.present(self._frames[self._index][2])
        self._pages.setCurrentWidget(self._video)
        self._player.setSourceDevice(self._source, QUrl(file))
        self._player.play()

    def _video_status(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self._frames:
            self._select(self._index)

    def _video_error(self, *_args) -> None:
        if self._pages.currentWidget() is self._video:
            self._placeholder("Не удалось воспроизвести видео.")

    def _stop(self) -> None:
        self._movie.stop()
        self._movie_source.close()
        self._movie_source.setData(b"")
        self._player.stop()
        self._player.setSource(QUrl())
        self._source.close()
        self._source.setData(b"")

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        if self._frames:
            self._select(self._index)

