"""One set of artwork for the first native frame and the compositor transition."""
from io import BytesIO
from time import monotonic
from base64 import b64encode

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .themes import mix


CARD_OFFSETS = ((-66,-9), (66,-6), (0,0))


class StartupProgress:
    """An elapsed-time estimate until the first usable overview frame is ready."""
    def __init__(self):
        self.started = self.ready = None

    def finish(self):
        if self.ready is None:
            self.ready = monotonic()

    def value(self):
        now = monotonic()
        if self.started is None:
            self.started = now
        elapsed = now - self.started
        # Reserve the final stretch for an actual ready signal, even on a slow disk.
        progress = .06 + .88 * elapsed**2 / (.32 + elapsed**2)
        if self.ready is None:
            return progress
        # Shorten the finish when little remains. Blend out of the moving curve
        # with its current speed and reach zero velocity at the far end.
        duration = .12 + .28 / (1 + 2 * max(0., self.ready-self.started)**2)
        t = min(1., (now-self.ready) / duration)
        return progress + (1-progress) * t*t*(3-2*t)


def startup_payload(layers):
    """Reuse the native artwork in memory, including the current theme."""
    return {'cards': ['data:image/png;base64,'+b64encode(data).decode('ascii') for data in layers],
            'offsets': CARD_OFFSETS}


def card_images(ui, palette):
    """Draw once at 2x. No font layout, shadows or rotations during animation."""
    size = 768, 608
    def sheet(w, h, start, end, angle):
        mask = Image.new('L', size)
        bounds = (384-w, 304-h, 383+w, 303+h)
        ImageDraw.Draw(mask).rounded_rectangle(bounds, 56, 255)
        layer = Image.new('RGB',size,start)
        if angle:
            ramp = Image.linear_gradient('L').resize((768,768)).rotate(45 if angle > 0 else -45)
            layer.paste(end,(0,0,*size),ramp.crop((0,80,768,688)))
        layer.putalpha(mask)
        pen = ImageDraw.Draw(layer)
        if angle > 0:
            pen.rounded_rectangle((138,172,254,242),30,mix(start,'#ffffff',.32))
            for x in (174,196,218):
                pen.ellipse((x-6,201,x+6,213),'white')
        elif angle < 0:
            for x,y,a in ((534,188,.8),(506,214,.5)):
                pen.rounded_rectangle((x,y,x+96,y+12),6,mix(start,'#ffffff',a))
        else:
            pen.rounded_rectangle(bounds,56,outline=palette['border'],width=2)
            # Qt paints its SVG on top. The other hosts ship the matching ICO.
            if (ui/'icon.ico').is_file():
                with Image.open(ui/'icon.ico') as icon:
                    layer.alpha_composite(icon.convert('RGBA').resize((160,160),Image.Resampling.LANCZOS),(304,160))
            try:
                font = ImageFont.truetype(str(next((ui/'assets').glob('*Sans_SC_Medium*.ttf'))),66)
            except (StopIteration, OSError):
                font = ImageFont.load_default(66)
            pen.text((384,390),'Moect',fill=palette['foreground'],font=font,anchor='mm',
                     stroke_width=1,stroke_fill=palette['foreground'])
        if angle:
            layer = layer.rotate(angle, resample=Image.Resampling.BILINEAR)
        shadow = Image.new('RGBA', size, (23,17,48,0))
        mask = layer.getchannel('A').filter(ImageFilter.BoxBlur(18)).point(lambda x: x*.13)
        shadow.putalpha(mask.crop((0,-12,768,596)))
        shadow.alpha_composite(layer)
        stream = BytesIO()
        shadow.save(stream,format='PNG',compress_level=1)
        return stream.getvalue()

    primary = palette['primary']
    return (sheet(294,188,palette['ring'],primary,13),
            sheet(294,188,mix(primary,'#34d7af',.77),primary,-12),
            sheet(312,204,palette['card'],None,0))
