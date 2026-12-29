"""Regression checks for the native loading screen, without a GUI runtime."""
import unittest
from base64 import b64decode
from io import BytesIO
from pathlib import Path

from PIL import Image
from core.startup_cards import card_images, startup_payload
from core.themes import palette


class StartupCardTests(unittest.TestCase):
    def test_all_three_cards_are_visible_on_first_frame(self):
        ui = Path(__file__).resolve().parents[1] / 'ui-qce'
        for mode in ('light','dark'):
            cards = card_images(ui, palette(mode, 'violet'))
            self.assertEqual(len(cards), 3)
            payload = startup_payload(cards)
            self.assertEqual(tuple(b64decode(uri.split(',',1)[1]) for uri in payload['cards']),cards)
            # Probe both sides outside the middle card and the centre.
            for data, (dx,dy), x in zip(cards,payload['offsets'],(-174,174,0)):
                with Image.open(BytesIO(data)) as layer:
                    self.assertEqual(layer.size, (768,608))
                    self.assertEqual(layer.getpixel((round(384+2*(x-dx)),round(304-2*dy)))[3],255)

    def test_progress_only_finishes_after_the_ready_signal(self):
        from unittest.mock import patch
        from core.startup_cards import StartupProgress
        with patch('core.startup_cards.monotonic') as clock:
            for ready_ms in (100,800,3500,7100):
                indicator = StartupProgress()
                samples = []
                for t in range(0,ready_ms+401,10):
                    clock.return_value = t/1000
                    if t == ready_ms:
                        indicator.finish()
                    samples.append(indicator.value())
                loading = samples[:ready_ms//10+1]
                self.assertTrue(all(a<b<1 for a,b in zip(loading,loading[1:])))
                self.assertEqual(samples, sorted(samples))
                self.assertEqual(samples[-1],1)
                self.assertLess(max(b-a for a,b in zip(samples,samples[1:])),.05)
