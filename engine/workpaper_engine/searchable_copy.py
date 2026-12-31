"""Add a clearly marked, invisible OCR layer to one scanned PDF page in a new copy.

OCR is an estimate.  The page marker lets downstream readers distinguish it
from the source's native text; the private on-ink extractor also excludes text
rendering mode 3.  This module never changes the source file.
"""
from __future__ import annotations

import base64
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import tempfile
import time

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
import pypdfium2 as pdfium
from PIL import ImageChops
from reportlab.pdfbase import pdfmetrics

from . import ocr
from .edit_copy_io import publish_new_pdf
from .extract_pages import _open, _preflight
from .geometry import page_geom, visual_to_user
from .pdf_snapshot import MAX_SOURCE_BYTES, read_pdf_snapshot


MAX_PAGES = 500
MAX_WORDS = 800
MAX_TOKEN_CHARS = 160
MAX_CONTENT_INSTRUCTIONS = 100_000
MARKER = Name('/WPT_SearchableCopy')
FONT_NAME = Name('/WPT_OCR_Helvetica')


class SearchableRefusal(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(f'SEARCHABLE_{code}: {detail}')


def _refuse(code: str, detail: str):
    raise SearchableRefusal(code, detail)


def _snapshot(path, expected=None):
    try:
        data, digest = read_pdf_snapshot(path, operation='Searchable copy')
    except (ValueError, OSError):
        _refuse('UNSUPPORTED_PDF', 'Choose a readable ordinary PDF up to 128 MiB.')
    if expected is not None and (not isinstance(expected, str) or digest != expected):
        _refuse('SOURCE_CHANGED', 'The source changed. Choose and preview it again.')
    return data, digest


def _labels(pdf):
    try:
        labels = _preflight(pdf)
    except (ValueError, pikepdf.PdfError):
        _refuse('UNSUPPORTED_PDF', 'Signed, interactive, tagged, layered or private PDFs are unsupported.')
    if not 1 <= len(labels) <= MAX_PAGES or any(len(label) > 1024 for label in labels):
        _refuse('UNSUPPORTED_PDF', 'Choose a PDF with 1 to 500 readable page labels.')
    return labels


def _open_document_labels(pdf):
    """Preflight for the open document itself, which is read whole and never sent out.

    A copy to send refuses forms, tags, attachments and private review data,
    because it could lose or leak them. Here nothing leaves the document, so
    only what adding text would break is refused: signatures, dynamic forms and
    pages that share one object.
    """
    from .native_editor.content_parser import validate_editable_pdf
    from .native_editor.models import NativeEditRefusal
    from .page_labels import explicit_page_labels
    try:
        tagged = validate_editable_pdf(pdf)
    except NativeEditRefusal as exc:
        if exc.code == 'UNSUPPORTED_SIGNED':
            _refuse('SIGNED', 'Adding text would break the digital signature.')
        _refuse('UNSUPPORTED_PDF', 'Choose an unencrypted PDF without a dynamic form.')
    except (pikepdf.PdfError, ValueError, TypeError, AttributeError, RuntimeError):
        _refuse('UNSUPPORTED_PDF', 'The PDF structure could not be read.')
    count = len(pdf.pages)
    if count > MAX_PAGES:
        _refuse('TOO_MANY_PAGES', f'Choose a PDF of {MAX_PAGES} pages or fewer.')
    if not count or len({page.obj.objgen for page in pdf.pages}) != count:
        _refuse('UNSUPPORTED_PDF', 'The PDF reuses a page object.')
    labels = explicit_page_labels(pdf, [])
    return [labels.get(index, str(index + 1)) for index in range(count)], tagged


def _open_pdf(data):
    try:
        return _open(data)
    except (ValueError, pikepdf.PdfError):
        _refuse('UNSUPPORTED_PDF', 'Choose a readable, unencrypted ordinary PDF.')


def _index(command, count):
    index = command.get('page_index')
    if type(index) is not int or not 0 <= index < count:
        _refuse('UNSUPPORTED_PDF', 'Choose an existing physical page.')
    return index


def _backends(command):
    requested = command.get('backend')
    if requested is not None and requested not in ('macos-vision', 'tesseract'):
        _refuse('NO_BACKEND', 'Choose an available local OCR backend.')
    candidates = [(name, read) for name, available, read in ocr._BACKENDS
                  if (requested is None or requested == name) and available()]
    if not candidates:
        _refuse('NO_BACKEND', 'No requested local OCR backend is available.')
    return candidates


def _geometry(pdf, index):
    page = pdf.pages[index].obj
    try:
        geom = page_geom(page)
        unit = float(page.get('/UserUnit', 1))
        if (not all(math.isfinite(v) for v in geom.crop) or
                geom.crop_w <= 0 or geom.crop_h <= 0 or
                not math.isfinite(unit) or unit != 1 or
                max(geom.display_size) > 20000 or min(geom.display_size) < 1):
            raise ValueError
        # PDFium's OCR bitmap and this module's coordinate mapping must use
        # the same displayed CropBox.  These cases are supported by the
        # rotation-specific text matrices below; other transforms decline.
        return geom
    except (ValueError, TypeError, OverflowError, KeyError, AttributeError):
        _refuse('UNSUPPORTED_PDF', 'The selected page has unsupported geometry.')


def _source_page(data, index, count):
    try:
        doc = pdfium.PdfDocument(data)
        if len(doc) != count:
            raise ValueError
        page = doc[index]
        text_page = page.get_textpage()
        try:
            if text_page.count_chars():
                _refuse('ALREADY_SEARCHABLE', 'This page already contains native text.')
        finally:
            text_page.close()
        return doc, page
    except SearchableRefusal:
        raise
    except (pdfium.PdfiumError, ValueError, IndexError):
        _refuse('UNSUPPORTED_PDF', 'The selected page cannot be read consistently.')


def _page_preflight(pdf, data, index, count):
    page = pdf.pages[index].obj
    if MARKER in page:
        _refuse('ALREADY_SEARCHABLE', 'This page already has a recognized text layer.')
    geom = _geometry(pdf, index)
    _original_streams(page)
    _effective_resources(page)
    doc, rendered_page = _source_page(data, index, count)
    if (abs(rendered_page.get_size()[0] - geom.display_size[0]) > 0.05 or
            abs(rendered_page.get_size()[1] - geom.display_size[1]) > 0.05):
        rendered_page.close()
        doc.close()
        _refuse('UNSUPPORTED_PDF', 'The PDF readers disagree about this page geometry.')
    return geom, doc, rendered_page


def _recognize(page, name, read):
    # Existing reviewer marks are preserved in the output, but OCR estimates
    # only the underlying scanned page.  Annotation appearance is not source
    # evidence and must never become machine-recognized page text.
    try:
        bitmap = page.render(scale=ocr._scale_for(page), draw_annots=False)
        try:
            image = bitmap.to_pil().convert('L')
        finally:
            bitmap.close()
    except Exception as exc:
        _refuse('PAGE_FAILED', f'This page could not be drawn for reading: {type(exc).__name__}.')
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            png = Path(tmp) / 'page.png'
            image.save(png)
            raw, problem = read(str(png))
    except OSError as exc:
        # A full drive costs this page, not the ones already read.
        _refuse('WRITE_FAILED', f'The picture of this page could not be stored for reading: {type(exc).__name__}.')
    if problem:
        _refuse('NO_BACKEND' if problem == ocr.NOT_INSTALLED else 'READ_FAILED',
                f'{name} could not read this page: {problem[:160]}')
    words = []
    for item in raw:
        conf = item.get('conf')
        box = item.get('box')
        value = item.get('t')
        if type(conf) not in (int, float) or not math.isfinite(conf):
            _refuse('VERIFY_FAILED', 'OCR returned an unbounded confidence value.')
        if conf < ocr.MIN_CONFIDENCE:
            continue  # Same disclosed 40/100 floor as ordinary local OCR.
        if (not isinstance(value, str) or not 1 <= len(value) <= MAX_TOKEN_CHARS or
                not value.isprintable() or not _win_ansi(value) or
                not isinstance(box, (list, tuple)) or len(box) != 4 or
                not all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 for v in box) or
                not (box[0] < box[2] and box[1] < box[3]) or not 0 <= conf <= 100):
            _refuse('VERIFY_FAILED', 'OCR returned unsupported text or geometry; no text was saved.')
        words.append({'text': value, 'confidence': round(float(conf), 1),
                      'rect': [round(float(v), 5) for v in box]})
        if len(words) > MAX_WORDS:
            _refuse('TOO_MANY_WORDS', 'The OCR result exceeds 800 words on one page.')
    if not words:
        _refuse('NO_TEXT', 'No words met the local OCR confidence floor of 40/100.')
    return words


# With no reader chosen, these let the next one try.
TRY_NEXT = ('SEARCHABLE_NO_BACKEND:', 'SEARCHABLE_READ_FAILED:', 'SEARCHABLE_NO_TEXT:')


def _why_unread(problems):
    """One code for a page no reader could read. Only a missing program is NO_BACKEND."""
    codes = {problem.split(':')[0].replace('SEARCHABLE_', '', 1) for problem in problems}
    if codes <= {'NO_BACKEND'}:
        return 'NO_BACKEND'
    return next((code for code in ('READ_FAILED', 'WRITE_FAILED', 'PAGE_FAILED') if code in codes), 'NO_TEXT')


def _preview_id(digest, index, backend, words):
    encoded = json.dumps([1, digest, index, backend, words], separators=(',', ':'), ensure_ascii=True)
    return sha256(encoded.encode('ascii')).hexdigest()


def _win_ansi(value):
    try:
        value.encode('cp1252')
    except UnicodeEncodeError:
        return False
    return True


def _pdf_text(value):
    # Hex avoids PDF string escaping ambiguity and emits the exact WinAnsi
    # bytes named by the page's Helvetica encoding, including Euro and accents.
    return '<' + value.encode('cp1252').hex().upper() + '>'


def _original_streams(page):
    original = page.get('/Contents')
    if original is None:
        streams = []
    elif isinstance(original, Stream):
        streams = [original]
    elif isinstance(original, Array) and all(isinstance(item, Stream) for item in original):
        streams = list(original)
    else:
        _refuse('UNSUPPORTED_PDF', 'The selected page content cannot be preserved.')
    # Q cannot restore a known default state if the original stream leaks a
    # nested graphics, text, or marked-content scope.  Parse the source page
    # before writing and refuse any mismatch, including a Q underflow.
    graphics = text = marked = 0
    try:
        for index, instruction in enumerate(pikepdf.parse_content_stream(page)):
            if index >= MAX_CONTENT_INSTRUCTIONS:
                _refuse('UNSUPPORTED_PDF', 'The scanned page has too many drawing operations.')
            op = str(instruction.operator)
            if op == 'q':
                graphics += 1
            elif op == 'Q':
                graphics -= 1
            elif op == 'BT':
                text += 1
            elif op == 'ET':
                text -= 1
            elif op in ('BMC', 'BDC'):
                marked += 1
            elif op == 'EMC':
                marked -= 1
            if min(graphics, text, marked) < 0 or graphics > 64 or text > 1 or marked > 64:
                _refuse('UNSUPPORTED_PDF', 'The scanned page has unbalanced drawing state.')
    except (pikepdf.PdfError, ValueError, TypeError, OverflowError):
        _refuse('UNSUPPORTED_PDF', 'The scanned page drawing stream could not be parsed.')
    if graphics or text or marked:
        _refuse('UNSUPPORTED_PDF', 'The scanned page has unbalanced drawing state.')
    return streams


def _effective_resources(page):
    current = page
    for _ in range(64):
        resources = current.get('/Resources')
        if resources is not None:
            if not isinstance(resources, Dictionary):
                _refuse('UNSUPPORTED_PDF', 'The selected page has unsupported resources.')
            return resources
        current = current.get('/Parent')
        if current is None:
            return Dictionary()
        if not isinstance(current, Dictionary):
            break
    _refuse('UNSUPPORTED_PDF', 'The selected page resources could not be resolved.')


def _content(geom, words):
    # Text render mode 3 adds search text without painting; each word is its
    # own text object so its native location is independently testable.
    vectors = {0: (1, 0, 0, 1), 90: (0, 1, -1, 0),
               180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}
    a, b, c, d = vectors[geom.rotate]
    lines = ['q']
    display_w, display_h = geom.display_size
    for word in words:
        left, top, right, bottom = word['rect']
        x, y = visual_to_user(geom, left, bottom)
        height = (bottom - top) * display_h
        width = (right - left) * display_w
        # Helvetica cap height is ~0.718em.  The baseline sits just above the
        # bottom of the OCR rectangle; PDFium's glyph boxes verify location.
        font_size = min(max(height / 0.75, 0.5), 1000.0)
        advance = pdfmetrics.stringWidth(word['text'], 'Helvetica', font_size)
        if advance <= 0 or not math.isfinite(advance):
            _refuse('VERIFY_FAILED', 'A recognized word has no native font advance.')
        hscale = 100.0 * width / advance
        # U11: Clamp ultra-thin single-glyph punctuation (such as a lone '-') instead of refusing the whole file.
        if not math.isfinite(hscale):
            continue
        hscale = max(1.0, min(10000.0, hscale))
        # Explicit trailing space keeps adjacent Vision word boxes distinct
        # in PDFium and Poppler extraction. The next word has its own Tm, so
        # this separator does not move the next recognized rectangle.
        lines.append(f'BT {FONT_NAME} {font_size:.5f} Tf 3 Tr 0 Tc 0 Tw 0 Ts {hscale:.5f} Tz '
                     f'{a} {b} {c} {d} {x:.5f} {y:.5f} Tm {_pdf_text(word["text"] + " ")} Tj ET')
    lines.append('Q')
    return ('\n'.join(lines) + '\n').encode('ascii')


def _append(pdf, index, geom, words, digest, backend, preview_id, *, tagged=False):
    page = pdf.pages[index].obj
    original_streams = _original_streams(page)
    resources = _effective_resources(page)
    local = Dictionary(resources)
    existing_fonts = local.get('/Font', Dictionary())
    if not isinstance(existing_fonts, Dictionary):
        _refuse('UNSUPPORTED_PDF', 'The selected page has unsupported font resources.')
    fonts = Dictionary(existing_fonts)
    if FONT_NAME in fonts:
        _refuse('UNSUPPORTED_PDF', 'The selected page already uses the reserved OCR font name.')
    # Every refusal comes before the page changes, so a caller may skip this page and go on.
    content = _content(geom, words)
    fonts[FONT_NAME] = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1,
                                                    BaseFont=Name.Helvetica, Encoding=Name.WinAnsiEncoding))
    local[Name.Font] = pdf.make_indirect(fonts)
    page[Name.Resources] = pdf.make_indirect(local)
    if tagged:
        # An estimate is not part of the author's reading order.
        content = b'/Artifact BMC\n' + content + b'EMC\n'
    added = pdf.make_stream(content)
    page[Name.Contents] = Array([pdf.make_stream(b'q\n'), *original_streams,
                                  pdf.make_stream(b'Q\n'), added])
    page[MARKER] = Dictionary(Version=1, SourceSha256=String(digest),
                              Backend=String(backend), WordCount=len(words),
                              PreviewId=String(preview_id))


def _png(page):
    scale = min(1.5, 1200 / max(page.get_size()))
    bitmap = page.render(scale=scale, draw_annots=True)
    try:
        stream = BytesIO()
        bitmap.to_pil().convert('RGB').save(stream, format='PNG')
        return stream.getvalue()
    finally:
        bitmap.close()


def _bounds_match(actual, expected, text=''):
    """Require each native word to occupy the corresponding OCR rectangle.

    A center-only check could accept a word whose font or transformed text
    span covers unrelated ink.  Font glyph boxes need some room for ascenders,
    descenders and OCR's pixel edge, but width, height, and overlap must agree.
    X8: Skip the vertical height ratio check for punctuation-only words (e.g. a lone '-').
    """
    is_punct_only = bool(text) and all(not ch.isalnum() for ch in text)
    axes = ((0, 2),) if is_punct_only else ((0, 2), (1, 3))
    for left, right in axes:
        a0, a1 = actual[left], actual[right]
        e0, e1 = expected[left], expected[right]
        actual_span, expected_span = a1 - a0, e1 - e0
        if actual_span <= 0 or expected_span <= 0:
            return False
        ratio = actual_span / expected_span
        overlap = max(0, min(a1, e1) - max(a0, e0))
        if not .6 <= ratio <= 1.6 or overlap / max(actual_span, expected_span) < .5:
            return False
        if abs((a0 + a1 - e0 - e1) / 2) > .01:
            return False
    return True


def _verify(source, output, index, words, geom, *, images):
    try:
        with pdfium.PdfDocument(source) as old, pdfium.PdfDocument(output) as new:
            if len(old) != len(new):
                raise ValueError
            original, changed = old[index], new[index]
            text_page = changed.get_textpage()
            try:
                from .text import _page_words
                extracted, clipped = _page_words(text_page, geom, MAX_WORDS + 1)
                if clipped or len(extracted) != len(words):
                    raise ValueError
                available = extracted.copy()
                for word in words:
                    match = next((item for item in available if item['t'] == word['text'] and
                                  _bounds_match(item['box'], word['rect'], word['text'])), None)
                    if match is None:
                        raise ValueError
                    available.remove(match)
            finally:
                text_page.close()
            before_png = _png(original)
            after_png = _png(changed)
            from PIL import Image
            with Image.open(BytesIO(before_png)) as before, Image.open(BytesIO(after_png)) as after:
                if before.size != after.size or ImageChops.difference(before, after).getbbox() is not None:
                    raise ValueError
            if images:
                return base64.b64encode(before_png).decode('ascii'), base64.b64encode(after_png).decode('ascii')
    except (ValueError, pdfium.PdfiumError, IndexError):
        _refuse('VERIFY_FAILED', 'The saved native words or page appearance did not verify.')
    return None, None


def searchable_copy_info(command):
    data, digest = _snapshot(command.get('path'))
    with _open_pdf(data) as pdf:
        labels = _labels(pdf)
    return {'source_sha256': digest, 'page_count': len(labels), 'labels': labels}


def _copy(command, *, apply):
    if apply and command.get('backend') not in ('macos-vision', 'tesseract'):
        _refuse('NO_BACKEND', 'Saving requires the OCR backend from the preview.')
    data, digest = _snapshot(command.get('path'), command.get('source_sha256'))
    if not isinstance(command.get('source_sha256'), str):
        _refuse('SOURCE_CHANGED', 'Open this exact source revision before previewing.')
    with _open_pdf(data) as pdf:
        labels = _labels(pdf)
        index = _index(command, len(labels))
        geom, document, page = _page_preflight(pdf, data, index, len(labels))
        try:
            problems = []
            for backend, reader in _backends(command):
                try:
                    words = _recognize(page, backend, reader)
                    break
                except SearchableRefusal as exc:
                    # Match ordinary OCR's local fallback when no backend was
                    # selected. A pinned backend never silently changes.
                    if command.get('backend') is not None or not str(exc).startswith(TRY_NEXT):
                        raise
                    problems.append(str(exc))
            else:
                _refuse(_why_unread(problems), '; '.join(problems)[:300])
        finally:
            page.close()
            document.close()
        token = _preview_id(digest, index, backend, words)
        if apply and command.get('preview_id') != token:
            _refuse('SOURCE_CHANGED', 'The OCR preview changed. Preview this page again.')
        _append(pdf, index, geom, words, digest, backend, token)
        stream = BytesIO()
        pdf.save(stream, object_stream_mode=pikepdf.ObjectStreamMode.disable)
        output = stream.getvalue()
    if len(output) > MAX_SOURCE_BYTES:
        _refuse('UNSUPPORTED_PDF', 'The completed copy exceeds 128 MiB.')
    before, after = _verify(data, output, index, words, geom,
                            images=command.get('include_images') is True and not apply)
    result = {'source_sha256': digest, 'page_count': len(labels), 'page_index': index,
              'label': labels[index], 'backend': backend, 'word_count': len(words),
              'confidence_floor': ocr.MIN_CONFIDENCE,
              'preview_id': token}
    if not apply:
        result['words'] = words
        if before is not None:
            result['before_png'], result['after_png'] = before, after
        return result
    target = command.get('output_path')
    if not isinstance(target, str):
        _refuse('WRITE_FAILED', 'Choose a new output PDF path.')
    try:
        def recheck():
            if _snapshot(command['path'])[1] != digest:
                _refuse('SOURCE_CHANGED', 'The source changed before the new copy was saved.')
        published = publish_new_pdf(target, output, before_publish=recheck)
    except FileExistsError:
        _refuse('OUTPUT_EXISTS', 'Choose a new filename; the destination exists.')
    except SearchableRefusal:
        raise
    except (OSError, ValueError):
        _refuse('WRITE_FAILED', 'The new PDF could not be published safely.')
    result['output_path'] = published
    result['output_sha256'] = sha256(output).hexdigest()
    return result


def searchable_copy_preview(command):
    return _copy(command, apply=False)


def searchable_copy_apply(command):
    return _copy(command, apply=True)


def searchable_copy_batch(command):
    """Add an invisible OCR layer to multiple pages of a scanned PDF in one new copy.

    `in_place` is the desktop app reading the document it has open. It accepts
    any document the editor accepts, up to the usual page limit, and one page that
    cannot be read is reported instead of ending the run. After
    `time_limit_seconds` it starts no further page and keeps what it has read.
    `last_page_indices` are pages an earlier run tried and could not read. They
    wait, in that order, until every other page has had its turn.
    """
    in_place = command.get('in_place') is True
    limit = command.get('time_limit_seconds') if in_place else None
    started, tried = time.monotonic(), False
    target = command.get('output_path')
    if not isinstance(target, str):
        _refuse('WRITE_FAILED', 'Choose a new output PDF path.')
    data, digest = _snapshot(command.get('path'), command.get('expected_sha256'))
    with _open_pdf(data) as pdf:
        labels, tagged = _open_document_labels(pdf) if in_place else (_labels(pdf), False)
        page_count = len(labels)
        raw_indices = command.get('page_indices')
        if raw_indices is None:
            indices = list(range(page_count))
        else:
            if not isinstance(raw_indices, list) or len(raw_indices) > MAX_PAGES:
                _refuse('UNSUPPORTED_PDF', 'Choose existing physical pages.')
            seen = set()
            for i in raw_indices:
                if type(i) is not int or i < 0 or i >= page_count:
                    _refuse('UNSUPPORTED_PDF', 'Choose existing physical pages.')
                if i in seen:
                    _refuse('UNSUPPORTED_PDF', 'Choose existing physical pages.')
                seen.add(i)
            indices = sorted(raw_indices)
        later = command.get('last_page_indices') if in_place else None
        if isinstance(later, list):
            later = [i for i in dict.fromkeys(i for i in later if type(i) is int) if i in set(indices)]
            indices = [i for i in indices if i not in set(later)] + later
        recognized = []
        skipped = []
        pinned_backend = None
        pinned_reader = None
        for idx in indices:
            label = labels[idx]
            if limit is not None and tried and time.monotonic() - started > limit:
                skipped.append({'page_index': idx, 'label': label, 'code': 'OUT_OF_TIME'})
                continue
            try:
                geom, doc, rendered_page = _page_preflight(pdf, data, idx, page_count)
            except SearchableRefusal as exc:
                code = str(exc).split(':')[0].replace('SEARCHABLE_', '', 1)
                if in_place or code in ('ALREADY_SEARCHABLE', 'UNSUPPORTED_PDF'):
                    skipped.append({'page_index': idx, 'label': label, 'code': code})
                    continue
                raise
            except Exception:
                if not in_place:
                    raise
                skipped.append({'page_index': idx, 'label': label, 'code': 'PAGE_FAILED'})
                continue
            tried = True
            try:
                if pinned_backend is None:
                    problems = []
                    words = None
                    for backend, reader in _backends(command):
                        try:
                            words = _recognize(rendered_page, backend, reader)
                            pinned_backend = backend
                            pinned_reader = reader
                            break
                        except SearchableRefusal as exc2:
                            if not in_place and (command.get('backend') is not None or
                                                 not str(exc2).startswith(TRY_NEXT)):
                                raise
                            problems.append(str(exc2))
                    if words is None:
                        skipped.append({'page_index': idx, 'label': label, 'code': _why_unread(problems)})
                        continue
                else:
                    try:
                        words = _recognize(rendered_page, pinned_backend, pinned_reader)
                    except SearchableRefusal as exc2:
                        code = str(exc2).split(':')[0].replace('SEARCHABLE_', '', 1)
                        skipped.append({'page_index': idx, 'label': label, 'code': code})
                        continue
                token = _preview_id(digest, idx, pinned_backend, words)
                try:
                    _append(pdf, idx, geom, words, digest, pinned_backend, token, tagged=tagged)
                except SearchableRefusal as exc2:
                    # Refused before the page was touched, so the others can go on.
                    if not in_place:
                        raise
                    code = str(exc2).split(':')[0].replace('SEARCHABLE_', '', 1)
                    skipped.append({'page_index': idx, 'label': label, 'code': code})
                    continue
                recognized.append((idx, words, geom))
            finally:
                rendered_page.close()
                doc.close()
        recognized.sort(key=lambda entry: entry[0])
        skipped.sort(key=lambda entry: entry['page_index'])

        def nothing_yet():
            # Not a refusal: the caller has to learn which pages were tried, so the next run can start with the others.
            return {'source_sha256': digest, 'page_count': page_count, 'backend': pinned_backend,
                    'pages': [], 'skipped': skipped, 'output_path': None}
        if not recognized:
            codes = {entry['code'] for entry in skipped}
            if 'NO_BACKEND' in codes:
                _refuse('NO_BACKEND', 'No local OCR backend is available.')
            if 'OUT_OF_TIME' in codes:
                return nothing_yet()
            if 'READ_FAILED' in codes:
                _refuse('READ_FAILED', 'The local OCR program failed or took too long on the scanned pages.')
            if 'WRITE_FAILED' in codes:
                _refuse('WRITE_FAILED', 'The pictures of the scanned pages could not be stored for reading.')
            if codes == {'ALREADY_SEARCHABLE'}:
                _refuse('ALREADY_SEARCHABLE', 'Every page already has searchable text.')
            _refuse('NO_TEXT', 'No text could be read on the scanned pages.')
        stream = BytesIO()
        pdf.save(stream, object_stream_mode=pikepdf.ObjectStreamMode.disable)
        output = stream.getvalue()
    if not in_place and len(output) > MAX_SOURCE_BYTES:
        _refuse('UNSUPPORTED_PDF', 'The completed copy exceeds 128 MiB.')
    failed = set()
    for idx, words, geom in recognized:
        try:
            _verify(data, output, idx, words, geom, images=False)
        except Exception:
            if not in_place:
                raise
            failed.add(idx)
    if failed:
        # Leave out the pages whose text did not land where it was read, and check the rest again.
        skipped.extend({'page_index': idx, 'label': labels[idx], 'code': 'VERIFY_FAILED'} for idx in sorted(failed))
        skipped.sort(key=lambda entry: entry['page_index'])
        recognized = [entry for entry in recognized if entry[0] not in failed]
        if not recognized:
            if any(entry['code'] == 'OUT_OF_TIME' for entry in skipped):
                return nothing_yet()
            _refuse('NO_TEXT', 'No text could be placed on the scanned pages.')
        with _open_pdf(data) as pdf:
            for idx, words, geom in recognized:
                _append(pdf, idx, geom, words, digest, pinned_backend,
                        _preview_id(digest, idx, pinned_backend, words), tagged=tagged)
            stream = BytesIO()
            pdf.save(stream, object_stream_mode=pikepdf.ObjectStreamMode.disable)
            output = stream.getvalue()
        if len(output) > MAX_SOURCE_BYTES:
            _refuse('UNSUPPORTED_PDF', 'The completed copy exceeds 128 MiB.')
        for idx, words, geom in recognized:
            _verify(data, output, idx, words, geom, images=False)
    if len(output) > MAX_SOURCE_BYTES:
        _refuse('UNSUPPORTED_PDF', 'The completed copy exceeds 128 MiB.')
    try:
        def recheck():
            if _snapshot(command['path'])[1] != digest:
                _refuse('SOURCE_CHANGED', 'The source changed before the new copy was saved.')
        published = publish_new_pdf(target, output, before_publish=recheck)
    except FileExistsError:
        _refuse('OUTPUT_EXISTS', 'Choose a new filename; the destination exists.')
    except SearchableRefusal:
        raise
    except (OSError, ValueError):
        _refuse('WRITE_FAILED', 'The new PDF could not be published safely.')
    pages_result = [{'page_index': idx, 'label': labels[idx], 'word_count': len(words)}
                    for idx, words, _ in recognized]
    return {
        'source_sha256': digest,
        'page_count': page_count,
        'backend': pinned_backend,
        'confidence_floor': ocr.MIN_CONFIDENCE,
        'pages': pages_result,
        'skipped': skipped,
        'output_path': published,
        'output_sha256': sha256(output).hexdigest(),
    }
