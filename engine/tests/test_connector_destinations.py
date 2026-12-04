"""Paired connector destinations survive physical reorder and PDF reopen."""

from __future__ import annotations

import ctypes
from hashlib import sha256
import math

import pikepdf
import pypdfium2 as pdfium
import pytest
from pikepdf import Array, Name

from workpaper_engine import binder, session_store


CROP = (45.0, 65.0, 645.0, 845.0)


def _source(path, rotate):
    with pikepdf.new() as pdf:
        for _ in range(3):
            page = pdf.add_blank_page(page_size=(700, 900))
            page.obj.CropBox = Array(CROP)
            page.obj.Rotate = rotate
            page.obj.UserUnit = 2
        pdf.save(path)


def _spec(source, output, rotate, flatten):
    return {
        "sources": {"one": str(source)},
        # Stable ids deliberately differ from original physical source order.
        "pages": [
            {"id": "right", "source": "one", "index": 1, "rotate": 90},
            {"id": "control", "source": "one", "index": 2, "rotate": 180},
            {"id": "left", "source": "one", "index": 0, "rotate": 270},
        ],
        "annotations": [
            {"kind": "conn", "page": "right", "nx": .24, "ny": .72, "text": "A"},
            {"kind": "conn", "page": "left", "nx": .78, "ny": .12, "text": "A"},
        ],
        "links": [
            {"page": "right", "rect_n": [.21, .69, .27, .75],
             "target_page": "left", "target_point_n": [.78, .12]},
            {"page": "left", "rect_n": [.75, .09, .81, .15],
             "target_page": "right", "target_point_n": [.24, .72]},
            {"page": "control", "rect_n": [.37, .47, .43, .53],
             "target_page": "control", "target_point_n": [.40, .50]},
            {"page": "right", "rect_n": [.5, .5, .55, .55], "target_page": "control"},
        ],
        "flatten": flatten,
        "output": str(output),
        **({} if flatten else {"session": {"formatVersion": 12, "pages": [],
                                        "testPrivate": "synthetic connector secret"}}),
    }


def _expected_user(rotate, point):
    """Independent coordinate oracle from the PDF CropBox and /Rotate rules."""
    x0, y0, x1, y1 = CROP
    nx, ny = point
    if rotate == 0:
        return x0 + nx * (x1 - x0), y1 - ny * (y1 - y0)
    if rotate == 90:
        return x0 + ny * (x1 - x0), y0 + nx * (y1 - y0)
    if rotate == 180:
        return x1 - nx * (x1 - x0), y0 + ny * (y1 - y0)
    return x1 - ny * (x1 - x0), y1 - nx * (y1 - y0)


def _expected_fit_rect(rotate, point, crop=CROP):
    """Independent visual-window and four-corner PDF-coordinate oracle."""
    x0, y0, x1, y1 = crop
    width, height = (y1-y0, x1-x0) if rotate in (90, 270) else (x1-x0, y1-y0)
    def bounds(value, extent):
        span = min(extent, max(.55*extent, 96))
        start = min(max(value*extent-span/2, 0), extent-span)
        return start/extent, (start+span)/extent
    left, right = bounds(point[0], width)
    top, bottom = bounds(point[1], height)
    def user(nx, ny):
        if rotate == 0: return x0+nx*(x1-x0), y1-ny*(y1-y0)
        if rotate == 90: return x0+ny*(x1-x0), y0+nx*(y1-y0)
        if rotate == 180: return x1-nx*(x1-x0), y0+ny*(y1-y0)
        return x1-ny*(x1-x0), y1-nx*(y1-y0)
    corners = [user(nx, ny) for nx in (left, right) for ny in (top, bottom)]
    return (min(x for x, _ in corners), min(y for _, y in corners),
            max(x for x, _ in corners), max(y for _, y in corners))


def _pdfium_destinations(path):
    """Read navigation through independent PDFium C APIs, not pikepdf objects."""
    raw = pdfium.raw
    result = {}
    with pdfium.PdfDocument(str(path)) as doc:
        for page_index in range(len(doc)):
            page = doc[page_index]
            start = ctypes.c_int(0)
            link = raw.FPDF_LINK()
            found = []
            while raw.FPDFLink_Enumerate(page.raw, ctypes.byref(start), ctypes.byref(link)):
                dest = raw.FPDFLink_GetDest(doc.raw, link)
                assert dest, (page_index, 'unreadable PDFium destination')
                target = raw.FPDFDest_GetDestPageIndex(doc.raw, dest)
                count = ctypes.c_ulong()
                coords = (ctypes.c_float * 4)()
                mode = raw.FPDFDest_GetView(dest, ctypes.byref(count), coords)
                found.append((target, mode, count.value,
                              tuple(coords[index] for index in range(count.value))))
            result[page_index] = found
    return result


def _pdfium_hit_target(path, physical_page, name):
    """Exercise a real native page hit, including a link back to that page."""
    with pikepdf.open(path) as pdf:
        annot, = [a for a in pdf.pages[physical_page].obj.Annots
                  if str(a.get(Name.NM, '')) == name]
        left, bottom, right, top = (float(value) for value in annot.Rect)
    with pdfium.PdfDocument(str(path)) as document:
        page = document[physical_page]
        link = pdfium.raw.FPDFLink_GetLinkAtPoint(page.raw, (left + right) / 2,
                                                  (bottom + top) / 2)
        assert link, ('PDFium did not hit connector', physical_page, name)
        dest = pdfium.raw.FPDFLink_GetDest(document.raw, link)
        assert dest
        return pdfium.raw.FPDFDest_GetDestPageIndex(document.raw, dest)


def _check(path, base_rotate, flattened):
    expected = [
        (0, 2, (base_rotate + 270) % 360, (.78, .12)),
        (2, 0, (base_rotate + 90) % 360, (.24, .72)),
        (1, 1, (base_rotate + 180) % 360, (.40, .50)),
    ]
    with pikepdf.open(path) as pdf:
        assert len(pdf.pages) == 3
        assert [int(page.obj.Rotate) for page in pdf.pages] == [
            (base_rotate + 90) % 360, (base_rotate + 180) % 360,
            (base_rotate + 270) % 360]
        assert all(float(page.obj.UserUnit) == 2 for page in pdf.pages)
        for serial, (source_index, target_index, rotation, point) in enumerate(expected):
            source = pdf.pages[source_index]
            link, = [a for a in source.obj.Annots if str(a.get(Name.NM, '')) == f'wpt-link-{serial:04d}']
            dest = link.Dest
            assert dest[0].objgen == pdf.pages[target_index].obj.objgen
            assert dest[1] == Name.FitR and len(dest) == 6
            x, y = _expected_user(rotation, point)
            rect = tuple(float(value) for value in dest[2:])
            assert rect == pytest.approx(_expected_fit_rect(rotation, point), abs=1e-5)
            assert rect[0] < x < rect[2] and rect[1] < y < rect[3]
            assert abs(x) < 1000 and abs(y) < 1000, 'UserUnit was multiplied twice'
        legacy, = [a for a in pdf.pages[0].obj.Annots if str(a.get(Name.NM, '')) == 'wpt-link-0003']
        assert legacy.Dest[0].objgen == pdf.pages[1].obj.objgen
        assert list(legacy.Dest[1:]) == [Name.Fit]
        recovered = session_store.read_session(pdf)
        if flattened:
            assert recovered['found'] is False and recovered['flattened'] is True
            assert b'synthetic connector secret' not in path.read_bytes()
        else:
            assert recovered['found'] is True and recovered['payload_intact'] is True
            assert recovered['session']['testPrivate'] == 'synthetic connector secret'
    observed = _pdfium_destinations(path)
    # PDFium enumerates annotations in /Annots order on each physical page.
    for source_index, target_index, rotation, point in expected:
        entry = observed[source_index][0]
        assert entry[:3] == (target_index, pdfium.raw.PDFDEST_VIEW_FITR, 4), entry
        assert entry[3] == pytest.approx(_expected_fit_rect(rotation, point), abs=1e-3)
    assert observed[0][1][:3] == (1, pdfium.raw.PDFDEST_VIEW_FIT, 0)
    assert _pdfium_hit_target(path, 0, 'wpt-link-0000') == 2
    assert _pdfium_hit_target(path, 2, 'wpt-link-0001') == 0
    assert _pdfium_hit_target(path, 1, 'wpt-link-0002') == 1
    # Offline PDFium draws the selected target ink at its visual center. The
    # destination rectangle frames this same ink rather than a page corner.
    with pdfium.PdfDocument(str(path)) as document:
        image = document[2].render(scale=1, draw_annots=True).to_pil().convert('RGB')
        cx, cy = round(.78 * image.width), round(.12 * image.height)
        sample = image.crop((max(0, cx-20), max(0, cy-20),
                             min(image.width, cx+20), min(image.height, cy+20)))
        assert sample.convert('L').getextrema()[0] < 255


@pytest.mark.parametrize('base_rotate', [0, 90, 180, 270])
@pytest.mark.parametrize('flattened', [False, True])
def test_exact_paired_destinations_on_final_reordered_pages(tmp_path, base_rotate, flattened):
    source = tmp_path / 'original.pdf'
    output = tmp_path / 'binder.pdf'
    _source(source, base_rotate)
    source_digest = sha256(source.read_bytes()).hexdigest()
    binder.export_binder(_spec(source, output, base_rotate, flattened))
    assert sha256(source.read_bytes()).hexdigest() == source_digest
    _check(output, base_rotate, flattened)


@pytest.mark.parametrize('point', [None, [], [0.5], [0.5, 1.1], [False, .4], [math.nan, .5], '0.5,0.5'])
def test_present_invalid_point_refuses_export_instead_of_falling_back(tmp_path, point):
    source, output = tmp_path / 'original.pdf', tmp_path / 'invalid.pdf'
    _source(source, 0)
    before = source.read_bytes()
    spec = _spec(source, output, 0, False)
    spec['links'][0]['target_point_n'] = point
    with pytest.raises(ValueError, match='invalid connector target point'):
        binder.export_binder(spec)
    assert not output.exists() and source.read_bytes() == before


def test_editable_clean_rebind_regenerates_exact_destinations(tmp_path):
    source, first, clean, rebound = [tmp_path / name for name in
                                    ('source.pdf', 'first.pdf', 'clean.pdf', 'rebound.pdf')]
    _source(source, 90)
    binder.export_binder(_spec(source, first, 90, False))
    session_store.clean_copy(str(first), str(clean))
    with pikepdf.open(clean) as pdf:
        assert all(str(a.get(Name.NM, '')).startswith('wpt-link-') is False
                   for page in pdf.pages for a in page.obj.get(Name.Annots, []))
    spec = _spec(clean, rebound, 90, False)
    spec['pages'] = [{"id": name, "source": "one", "index": index}
                     for index, name in enumerate(('right', 'control', 'left'))]
    binder.export_binder(spec)
    _check(rebound, 90, False)


@pytest.mark.parametrize('rotation', [0, 90, 180, 270])
@pytest.mark.parametrize('point', [(0.5, 0.5), (0.98, 0.02)])
@pytest.mark.parametrize('crop', [(40., 50., 122., 138.), (40., 50., 150., 180.)])
def test_small_crop_frames_full_mark_or_entire_page(tmp_path, rotation, point, crop):
    source, output = tmp_path / 'small.pdf', tmp_path / 'small-binder.pdf'
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(180, 190))
        page.obj.CropBox = Array(crop)
        page.obj.Rotate = rotation
        page.obj.UserUnit = 2
        pdf.save(source)
    binder.export_binder({
        'sources': {'one': str(source)},
        'pages': [{'id': 'small', 'source': 'one', 'index': 0}],
        'annotations': [{'kind': 'conn', 'page': 'small', 'nx': point[0],
                         'ny': point[1], 'size': 72, 'text': 'A'}],
        'links': [{'page': 'small', 'rect_n': [.35, .35, .65, .65],
                   'target_page': 'small', 'target_point_n': list(point)}],
        'flatten': False, 'output': str(output),
    })
    with pikepdf.open(output) as pdf:
        link, = [a for a in pdf.pages[0].obj.Annots if str(a.get(Name.NM, '')) == 'wpt-link-0000']
        rect = tuple(float(value) for value in link.Dest[2:])
        assert link.Dest[1] == Name.FitR
        x0, y0, x1, y1 = _expected_fit_rect(rotation, point, crop)
        assert rect == pytest.approx((x0, y0, x1, y1))
        x, y = _expected_user_small(rotation, point, crop)
        assert rect[0] < x < rect[2] and rect[1] < y < rect[3]
        if crop[2] - crop[0] < 96:
            assert rect == pytest.approx(crop), 'tiny page should show the full CropBox'
        elif point == (0.5, 0.5):
            assert min(x - rect[0], rect[2] - x, y - rect[1], rect[3] - y) >= 46
    assert _pdfium_destinations(output)[0][0][:3] == (0, pdfium.raw.PDFDEST_VIEW_FITR, 4)


def _expected_user_small(rotation, point, crop):
    x0, y0, x1, y1 = crop
    nx, ny = point
    if rotation == 0: return x0+nx*(x1-x0), y1-ny*(y1-y0)
    if rotation == 90: return x0+ny*(x1-x0), y0+nx*(y1-y0)
    if rotation == 180: return x1-nx*(x1-x0), y0+ny*(y1-y0)
    return x1-ny*(x1-x0), y1-nx*(y1-y0)
