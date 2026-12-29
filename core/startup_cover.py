"""Paint the first frame immediately. Move only the fill until WebView2 takes over."""
import ctypes
import ctypes.wintypes as wt
from threading import Event
from time import perf_counter

from .startup_cards import CARD_OFFSETS, StartupProgress, startup_payload
from .window_chrome import user32


class StartupCover:
    def __init__(self, form, frame, palette, layers):
        from System import Action
        from System.Drawing import ColorTranslator, Bitmap, Pen, Rectangle
        from System.Drawing.Drawing2D import InterpolationMode, LineCap, SmoothingMode
        from System.IO import MemoryStream
        from System.Windows.Forms import DockStyle, PictureBox, Timer, FormWindowState

        view = PictureBox()
        view.Dock = DockStyle.Fill
        view.BackColor = form.BackColor
        view.AccessibleName = '正在启动 Moect'
        self.view = view
        self.layers = layers
        self.remove = Action(view.Dispose)
        animate = wt.BOOL(1)
        user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(animate), 0)  # SPI_GETCLIENTAREAANIMATION
        streams = [MemoryStream(data) for data in layers]
        cards = [Bitmap(stream) for stream in streams]
        track, fill = (Pen(ColorTranslator.FromHtml(palette[key]), 5.) for key in ('border', 'primary'))
        for pen in (track, fill):
            pen.StartCap = pen.EndCap = LineCap.Round
        timer = Timer()
        timer.Interval = 10 if animate.value else 8000
        progress = StartupProgress()
        self.removed = Event()
        full = False

        def complete():
            if not animate.value or not form.Visible or form.WindowState == FormWindowState.Minimized:
                view.Dispose()
            else:
                progress.finish()

        self.complete = Action(complete)
        deadline = perf_counter() + 8

        def paint(_, event):
            nonlocal full
            scale = frame.devicePixelRatioF()
            g = event.Graphics
            g.TranslateTransform(view.Width/2, view.Height/2)
            g.ScaleTransform(scale, scale)
            if g.IsVisible(-280, -166, 560, 306):
                g.InterpolationMode = InterpolationMode.Bilinear
                for card, (x,y) in zip(cards, CARD_OFFSETS):
                    g.DrawImage(card, x-192., y-152., 384., 304.)
            g.SmoothingMode = SmoothingMode.AntiAlias
            amount = progress.value() if animate.value else .06
            full = amount >= 1.
            g.DrawLine(track, -109.5, 151.5, 109.5, 151.5)
            g.DrawLine(fill, -109.5, 151.5, 224*amount-114.5, 151.5)

        def tick(*_):
            if full or perf_counter() >= deadline:
                view.Dispose()
                return
            scale = frame.devicePixelRatioF()
            view.Invalidate(Rectangle(round(view.Width/2 - 114*scale), round(view.Height/2 + 147*scale),
                                      round(228*scale), round(9*scale)))

        def dispose(*_):
            self.layers = None
            timer.Stop()
            timer.Dispose()
            for resource in (*cards, *streams, track, fill):
                resource.Dispose()
            self.removed.set()

        view.Paint += paint
        view.Disposed += dispose
        timer.Tick += tick
        form.Controls.Add(view)
        view.BringToFront()
        timer.Start()

    def payload(self):
        layers = self.layers
        return startup_payload(layers) if layers else None

    def finish(self):
        if self.view.IsDisposed:
            return
        # The bridge runs on a worker. Keep all painting on the WinForms thread.
        if not self.view.InvokeRequired:
            self.view.Dispose()
            return
        self.view.Invoke(self.complete)
        if not self.removed.wait(.6) and not self.view.IsDisposed:
            self.view.Invoke(self.remove)
