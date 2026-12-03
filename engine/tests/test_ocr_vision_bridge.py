"""Vision bridge contracts without a GUI or live macOS framework invocation."""
from __future__ import annotations

import sys
from types import SimpleNamespace

from workpaper_engine import ocr_vision


def test_vision_bottom_left_rect_confidence_and_utf16_ranges(monkeypatch):
    requested_ranges = []
    line = '😀 € 8,175.00'
    boxes = {
        (0, 2): (.05, .10, .10, .05),  # astral glyph is two UTF-16 units
        (3, 1): (.20, .60, .05, .10),  # Euro follows a two-unit glyph
        (5, 8): (.40, .20, .20, .10),
    }

    class Candidate:
        def string(self):
            return line

        def confidence(self):
            return .875

        def boundingBoxForRange_error_(self, span, _error):
            requested_ranges.append(span)
            x, y, width, height = boxes[span]
            return SimpleNamespace(boundingBox=lambda: SimpleNamespace(
                origin=SimpleNamespace(x=x, y=y),
                size=SimpleNamespace(width=width, height=height))), None

    observation = SimpleNamespace(topCandidates_=lambda count: [Candidate()])
    recognized = SimpleNamespace(results=lambda: [observation])

    class Request:
        @classmethod
        def alloc(cls):
            return cls()

        def initWithCompletionHandler_(self, callback):
            self.callback = callback
            return self

        def setRecognitionLevel_(self, _level):
            pass

        def setUsesLanguageCorrection_(self, enabled):
            assert enabled is False

    class Handler:
        @classmethod
        def alloc(cls):
            return cls()

        def initWithCGImage_options_(self, _image, _options):
            return self

        def performRequests_error_(self, requests, _error):
            requests[0].callback(recognized, None)
            return True, None

    monkeypatch.setitem(sys.modules, 'Quartz', SimpleNamespace(
        CGImageSourceCreateWithURL=lambda *_: object(),
        CGImageSourceCreateImageAtIndex=lambda *_: object()))
    monkeypatch.setitem(sys.modules, 'Vision', SimpleNamespace(
        VNRecognizeTextRequest=Request,
        VNImageRequestHandler=Handler,
        VNRequestTextRecognitionLevelAccurate=1))
    monkeypatch.setitem(sys.modules, 'Foundation', SimpleNamespace(
        NSURL=SimpleNamespace(fileURLWithPath_=lambda path: path),
        NSRange=lambda location, length: (location, length)))

    words, error = ocr_vision.read('/synthetic/no-file.png')
    assert error is None
    assert requested_ranges == [(0, 2), (3, 1), (5, 8)]
    assert [word['t'] for word in words] == ['😀', '€', '8,175.00']
    assert all(word['conf'] == 87.5 for word in words)
    assert words[1]['box'] == [.2, .3, .25, .4]  # Vision y=.60..70 -> top .30..40
    assert words[2]['box'] == [.4, .7, .6, .8]  # Vision y=.20..30 -> top .70..80


def test_utf16_ranges_after_multiple_astral_characters():
    text = '🧮🔍 total'
    assert ocr_vision._utf16_range(text, 3, 8) == (5, 5)
