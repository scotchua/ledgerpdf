"""Synthetic, source-preserving acceptance for invisible local OCR copies."""
from __future__ import annotations

import base64
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import shutil
import subprocess

from PIL import Image, ImageChops, ImageDraw, ImageFont
import pikepdf
import pypdfium2 as pdfium
import pytest
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
import reportlab

from workpaper_engine import searchable_copy as target
from workpaper_engine.cli import handle
from workpaper_engine.page_labels import write_page_labels
from workpaper_engine.text import extract_text


def _image():
    image = Image.new('RGB', (1400, 1800), 'white')
    font = ImageFont.truetype(str(Path(reportlab.__file__).parent/'fonts'/'Vera.ttf'), 58)
    drawing = ImageDraw.Draw(image)
    drawing.text((120, 180), 'February receipt 8,175.00', font=font, fill='black')
    drawing.text((120, 360), 'January invoice 4,250.00', font=font, fill='black')
    return image


def _fixture(path, *, two_pages=True, rotate=0, crop=False):
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    canvas.drawImage(ImageReader(_image()), 0, 0, 612, 792)
    canvas.showPage()
    if two_pages:
        canvas.drawImage(ImageReader(Image.new('RGB', (1400, 1800), (235, 245, 251))),
                         0, 0, 612, 792)
        canvas.showPage()
    canvas.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        if crop:
            pdf.pages[0].CropBox = [40, 50, 580, 740]
        if rotate:
            pdf.pages[0].Rotate = rotate
        write_page_labels(pdf, ['SCAN-α', 'SCAN-α'] if two_pages else ['SCAN-α'])
        page = pdf.pages[0].obj
        page.Annots = pikepdf.Array([pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Square,
            Rect=pikepdf.Array([420, 400, 450, 430]),
            C=pikepdf.Array([1, 0, 0]), F=4))])
        pdf.save(path)


def _multi_fixture(path, count, *, rotate=0, crop=False):
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for _ in range(count):
        canvas.drawImage(ImageReader(_image()), 0, 0, 612, 792)
        canvas.showPage()
    canvas.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        if crop:
            pdf.pages[0].CropBox = [40, 50, 580, 740]
        if rotate:
            pdf.pages[0].Rotate = rotate
        write_page_labels(pdf, [f'SCAN-{i+1}' for i in range(count)])
        pdf.save(path)


def _command(path, index=0, backend='tesseract'):
    info = target.searchable_copy_info({'path': str(path)})
    return {'path': str(path), 'page_index': index, 'source_sha256': info['source_sha256'],
            'backend': backend}


@pytest.mark.skipif(not shutil.which('tesseract'), reason='local Tesseract unavailable')
def test_actual_ocr_native_layer_ink_evidence_and_immutable_source(tmp_path):
    source, output = tmp_path/'scan.pdf', tmp_path/'searchable.pdf'
    _fixture(source)
    original = source.read_bytes()
    cmd = _command(source)
    info = target.searchable_copy_info({'path': str(source)})
    assert info == {'source_sha256': sha256(original).hexdigest(), 'page_count': 2,
                    'labels': ['SCAN-α', 'SCAN-α']}
    preview = target.searchable_copy_preview({**cmd, 'include_images': True})
    assert preview['label'] == 'SCAN-α' and preview['confidence_floor'] == 40.0
    assert preview['word_count'] == len(preview['words']) and 6 <= preview['word_count'] <= 10
    assert {'February', '8,175.00', 'January', '4,250.00'} <= {w['text'] for w in preview['words']}
    assert all(0 <= w['confidence'] <= 100 and all(0 <= v <= 1 for v in w['rect'])
               for w in preview['words'])
    assert len(preview['preview_id']) == 64
    assert ImageChops.difference(Image.open(BytesIO(base64.b64decode(preview['before_png']))),
                                 Image.open(BytesIO(base64.b64decode(preview['after_png'])))).getbbox() is None
    result = target.searchable_copy_apply({**cmd, 'preview_id': preview['preview_id'],
                                            'output_path': str(output)})
    assert source.read_bytes() == original and result['output_sha256'] == sha256(output.read_bytes()).hexdigest()
    assert result['word_count'] == preview['word_count'] and 'before_png' not in result
    with pikepdf.open(source) as old, pikepdf.open(output) as new:
        marker = new.pages[0].obj[target.MARKER]
        assert str(marker['/SourceSha256']) == cmd['source_sha256']
        assert str(marker['/Backend']) == 'tesseract'
        assert int(marker['/WordCount']) == preview['word_count']
        assert target.MARKER not in new.pages[1].obj
        assert len(new.pages[0].Annots) == len(old.pages[0].Annots) == 1
        assert new.pages[0].Annots[0].Subtype == old.pages[0].Annots[0].Subtype
        assert new.pages[1].Contents.read_bytes() == old.pages[1].Contents.read_bytes()
    visible = extract_text({'path': str(output), 'pages': [0], 'validated_pdf_words': True,
                            'expected_sha256': result['output_sha256']})
    assert visible['pages'][0]['words'] == []  # Invisible OCR never certifies on-ink evidence.
    with pdfium.PdfDocument(str(output)) as pdf:
        assert '8,175.00' in pdf[0].get_textpage().get_text_range()
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_ALREADY_SEARCHABLE'):
        target.searchable_copy_preview(_command(output))


@pytest.mark.skipif(not shutil.which('pdftoppm') or not shutil.which('tesseract'),
                    reason='Poppler and local Tesseract required')
def test_poppler_raster_equality_on_both_pages(tmp_path):
    source, output = tmp_path/'scan.pdf', tmp_path/'out.pdf'
    _fixture(source)
    cmd = _command(source)
    preview = target.searchable_copy_preview(cmd)
    target.searchable_copy_apply({**cmd, 'preview_id': preview['preview_id'], 'output_path': str(output)})
    for path in (source, output):
        subprocess.run(['pdftoppm', '-cropbox', '-png', '-r', '120', str(path),
                        str(path.with_suffix(''))], capture_output=True, check=True)
    for number in (1, 2):
        with Image.open(tmp_path/f'scan-{number}.png') as before, Image.open(tmp_path/f'out-{number}.png') as after:
            assert before.size == after.size
            assert ImageChops.difference(before.convert('RGB'), after.convert('RGB')).getbbox() is None


@pytest.mark.parametrize('rotation', [0, 90, 180, 270])
def test_offset_crop_and_rotation_native_text_position_or_refusal(tmp_path, monkeypatch, rotation):
    source, output = tmp_path/'scan.pdf', tmp_path/'out.pdf'
    _fixture(source, two_pages=False, rotate=rotation, crop=True)
    words = [{'text': 'SCAN', 'confidence': 92.0, 'rect': [0.2, 0.2, 0.3, 0.23]}]
    monkeypatch.setattr(target, '_recognize', lambda *_: words)
    cmd = _command(source)
    preview = target.searchable_copy_preview(cmd)
    assert preview['words'] == words
    applied = target.searchable_copy_apply({**cmd, 'preview_id': preview['preview_id'],
                                             'output_path': str(output)})
    assert applied['output_path'] == str(output)
    with pdfium.PdfDocument(str(output)) as pdf:
        page = pdf[0]
        assert 'SCAN' in page.get_textpage().get_text_range()


@pytest.mark.parametrize('kind', ['native', 'form', 'private', 'signed', 'layered'])
def test_unsupported_source_rejected_before_ocr_or_image_disclosure(tmp_path, monkeypatch, kind):
    source = tmp_path/'scan.pdf'
    _fixture(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        if kind == 'native':
            page = pdf.pages[0].obj
            page.Contents = pikepdf.Array([page.Contents, pdf.make_stream(b'BT /F1 12 Tf 20 20 Td (native) Tj ET')])
            page.Resources.Font['/F1'] = pdf.make_indirect(pikepdf.Dictionary(
                Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
        elif kind == 'form':
            pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array())
        elif kind == 'private':
            pdf.pages[0].Annots[0]['/WPT_Data'] = pikepdf.String('private')
        elif kind == 'signed':
            pdf.Root.Perms = pikepdf.Dictionary()
        else:
            pdf.Root.OCProperties = pikepdf.Dictionary()
        pdf.save(source)
    def no_ocr(*_):
        raise AssertionError('OCR was called before source refusal')
    monkeypatch.setattr(target, '_recognize', no_ocr)
    cmd = _command(source) if kind == 'native' else {'path': str(source), 'page_index': 0,
                                                      'source_sha256': sha256(source.read_bytes()).hexdigest(),
                                                      'backend': 'tesseract'}
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_ALREADY_SEARCHABLE|SEARCHABLE_UNSUPPORTED_PDF'):
        target.searchable_copy_preview({**cmd, 'include_images': True})


def test_preview_exact_binding_overflow_and_output_collision(tmp_path, monkeypatch):
    source, output = tmp_path/'scan.pdf', tmp_path/'copy.pdf'
    _fixture(source)
    cmd = _command(source)
    word = {'text': 'SCAN', 'confidence': 90.0, 'rect': [0.2, 0.2, 0.3, 0.23]}
    real_recognize, real_backends = target._recognize, target._backends
    monkeypatch.setattr(target, '_recognize', lambda *_: [word])
    preview = target.searchable_copy_preview(cmd)
    without_backend = {key: value for key, value in cmd.items() if key != 'backend'}
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_NO_BACKEND'):
        target.searchable_copy_apply({**without_backend, 'preview_id': preview['preview_id'],
                                      'output_path': str(output)})
    assert not output.exists()
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_SOURCE_CHANGED'):
        target.searchable_copy_apply({**cmd, 'preview_id': '0'*64, 'output_path': str(output)})
    assert not output.exists()
    monkeypatch.setattr(target, '_recognize', lambda *_: [{**word, 'rect': [0.21, 0.2, 0.31, 0.23]}])
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_SOURCE_CHANGED'):
        target.searchable_copy_apply({**cmd, 'preview_id': preview['preview_id'], 'output_path': str(output)})
    assert not output.exists()
    # Exercise the real admission loop, not a mocked post-validation result:
    # all 801 have eligible confidence and must cause a refusal, never a
    # silently truncated 800-word preview or a partial published PDF.
    dense = [{'t': 'SCAN', 'conf': 90.0, 'box': [0.2, 0.2, 0.3, 0.23]}]*801
    monkeypatch.setattr(target, '_recognize', real_recognize)
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda *_: (dense, None))])
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_TOO_MANY_WORDS'):
        target.searchable_copy_preview(cmd)
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_TOO_MANY_WORDS'):
        target.searchable_copy_apply({**cmd, 'preview_id': preview['preview_id'],
                                      'output_path': str(output)})
    assert not output.exists()
    monkeypatch.setattr(target, '_backends', real_backends)
    monkeypatch.setattr(target, '_recognize', lambda *_: [word])
    output.write_bytes(b'keep me')
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_OUTPUT_EXISTS'):
        target.searchable_copy_apply({**cmd, 'preview_id': preview['preview_id'], 'output_path': str(output)})
    assert output.read_bytes() == b'keep me'
    source.write_bytes(source.read_bytes() + b'\n% changed\n')
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_SOURCE_CHANGED'):
        target.searchable_copy_preview(cmd)


@pytest.mark.skipif(not shutil.which('pdftotext'), reason='Poppler text extraction unavailable')
def test_winansi_currencies_and_accents_extract_in_two_readers(tmp_path, monkeypatch):
    source, output = tmp_path/'scan.pdf', tmp_path/'copy.pdf'
    _fixture(source, two_pages=False)
    words = [{'text': value, 'confidence': 93.0, 'rect': rect} for value, rect in (
        ('€', [0.1, 0.1, 0.13, 0.13]), ('£', [0.2, 0.1, 0.23, 0.13]),
        ('Peña', [0.3, 0.1, 0.39, 0.13]), ('Café', [0.5, 0.1, 0.59, 0.13]))]
    monkeypatch.setattr(target, '_recognize', lambda *_: words)
    cmd = _command(source)
    preview = target.searchable_copy_preview(cmd)
    target.searchable_copy_apply({**cmd, 'preview_id': preview['preview_id'],
                                  'output_path': str(output)})
    with pdfium.PdfDocument(str(output)) as pdf:
        native = pdf[0].get_textpage().get_text_range()
        assert all(word['text'] in native for word in words)
    poppler = subprocess.run(['pdftotext', '-enc', 'UTF-8', str(output), '-'],
                             capture_output=True, check=True).stdout.decode('utf-8')
    assert all(word['text'] in poppler for word in words)
    # PDFium still sees these chars as native; the private evidence path must
    # decline them because their text rendering mode is invisible.
    validated = extract_text({'path': str(output), 'pages': [0], 'validated_pdf_words': True})
    assert validated['pages'][0]['words'] == []


def test_non_winansi_text_refuses_without_file(tmp_path, monkeypatch):
    source, output = tmp_path/'scan.pdf', tmp_path/'copy.pdf'
    _fixture(source, two_pages=False)
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda *_: ([
        {'t': '漢字', 'conf': 99.0, 'box': [0.1, 0.1, 0.2, 0.13]}], None))])
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_VERIFY_FAILED'):
        target.searchable_copy_apply({**_command(source), 'preview_id': '0'*64,
                                      'output_path': str(output)})
    assert not output.exists()


def test_inherited_image_resources_and_trailing_graphics_state(tmp_path, monkeypatch):
    source, output = tmp_path/'scan.pdf', tmp_path/'copy.pdf'
    _fixture(source)
    with pikepdf.open(source, allow_overwriting_input=True, inherit_page_attributes=False) as pdf:
        first = pdf.pages[0].obj
        resources = first.Resources
        pdf.Root.Pages.Resources = resources
        del first['/Resources']
        first.Contents = pikepdf.Array([first.Contents, pdf.make_stream(
            b'2 0 0 2 5 7 cm 50 Tc 20 Tw 5 Ts\n')])
        pdf.save(source)
    original = source.read_bytes()
    word = {'text': 'SCAN', 'confidence': 90.0, 'rect': [0.2, 0.2, 0.3, 0.23]}
    monkeypatch.setattr(target, '_recognize', lambda *_: [word])
    cmd = _command(source)
    preview = target.searchable_copy_preview(cmd)
    target.searchable_copy_apply({**cmd, 'preview_id': preview['preview_id'],
                                  'output_path': str(output)})
    assert source.read_bytes() == original
    with pikepdf.open(source, inherit_page_attributes=False) as before, \
            pikepdf.open(output, inherit_page_attributes=False) as after:
        assert '/Resources' not in before.pages[0].obj
        previous_images = [obj.read_bytes() for obj in before.Root.Pages.Resources.XObject.values()]
        saved_images = [obj.read_bytes() for obj in after.pages[0].Resources.XObject.values()]
        assert saved_images == previous_images and len(saved_images) == 1
        assert [obj.read_bytes() for obj in after.pages[1].Resources.XObject.values()] == [
            obj.read_bytes() for obj in before.pages[1].Resources.XObject.values()]
    with pdfium.PdfDocument(str(output)) as pdf:
        assert 'SCAN' in pdf[0].get_textpage().get_text_range()


@pytest.mark.parametrize('bad_stream', [b'q\n', b'Q\n', b'BT\n', b'BMC\n'])
def test_unbalanced_source_state_refused_before_ocr(tmp_path, monkeypatch, bad_stream):
    source = tmp_path/'scan.pdf'
    _fixture(source, two_pages=False)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0].obj
        page.Contents = pikepdf.Array([page.Contents, pdf.make_stream(bad_stream)])
        pdf.save(source)
    monkeypatch.setattr(target, '_recognize', lambda *_: (_ for _ in ()).throw(
        AssertionError('OCR ran before unsafe content refusal')))
    cmd = _command(source)
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_UNSUPPORTED_PDF'):
        target.searchable_copy_preview(cmd)


def test_ocr_bitmap_excludes_existing_annotation_appearance(tmp_path, monkeypatch):
    source = tmp_path/'scan.pdf'
    _fixture(source, two_pages=False)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0].obj
        appearance = pdf.make_stream(b'0 0 0 rg 0 0 100 100 re f\n')
        appearance.Type = pikepdf.Name.XObject
        appearance.Subtype = pikepdf.Name.Form
        appearance.BBox = pikepdf.Array([0, 0, 100, 100])
        appearance.Resources = pikepdf.Dictionary()
        stamp = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Stamp,
            Rect=pikepdf.Array([100, 100, 200, 200]), F=4,
            AP=pikepdf.Dictionary(N=appearance)))
        page.Annots = pikepdf.Array([stamp])
        pdf.save(source)
    checked = []
    def inspect_backend(png):
        with Image.open(png) as image:
            # Annotation rect centre in PDF user space, converted to rendered
            # top-left pixel coordinates. OCR input must show the white scan.
            scale = image.width / 612
            pixel = image.getpixel((round(150*scale), round((792-150)*scale)))
            checked.append(pixel)
            assert pixel > 245
        return [{'t': 'SCAN', 'conf': 90.0, 'box': [.2, .2, .3, .23]}], None
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', inspect_backend)])
    preview = target.searchable_copy_preview(_command(source))
    assert preview['word_count'] == 1 and checked


def test_full_bounds_verification_rejects_same_center_wrong_width():
    assert target._bounds_match([.10, .10, .30, .15], [.10, .10, .30, .15])
    assert not target._bounds_match([.15, .10, .25, .15], [.10, .10, .30, .15])
    assert not target._bounds_match([.10, .10, .30, .12], [.10, .10, .30, .15])


def test_cli_envelope_and_source_publish_recheck(tmp_path, monkeypatch):
    source, output = tmp_path/'scan.pdf', tmp_path/'copy.pdf'
    _fixture(source)
    info = handle({'cmd': 'searchable_copy_info', 'path': str(source)})
    assert info['ok'] and info['result']['page_count'] == 2
    word = {'text': 'SCAN', 'confidence': 90.0, 'rect': [0.2, 0.2, 0.3, 0.23]}
    monkeypatch.setattr(target, '_recognize', lambda *_: [word])
    cmd = _command(source)
    preview = handle({'cmd': 'searchable_copy_preview', **cmd})
    assert preview['ok'] and preview['result']['word_count'] == 1
    real_publisher = target.publish_new_pdf
    def raced(path, data, *, before_publish):
        def mutate():
            source.write_bytes(source.read_bytes()+b'\n% changed\n')
            before_publish()
        return real_publisher(path, data, before_publish=mutate)
    monkeypatch.setattr(target, 'publish_new_pdf', raced)
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_SOURCE_CHANGED'):
        target.searchable_copy_apply({**cmd, 'preview_id': preview['result']['preview_id'],
                                      'output_path': str(output)})
    assert not output.exists()


def test_batch_two_scanned_pages_both_get_layers(tmp_path, monkeypatch):
    source, output = tmp_path/'scan.pdf', tmp_path/'out.pdf'
    _fixture(source, two_pages=True)
    original = source.read_bytes()
    word = {'text': 'SCAN', 'confidence': 90.0, 'rect': [0.2, 0.2, 0.3, 0.23]}
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda png: ([], None))])
    monkeypatch.setattr(target, '_recognize', lambda *_: [word])
    result = target.searchable_copy_batch({'path': str(source), 'output_path': str(output)})
    assert source.read_bytes() == original
    assert result['source_sha256'] == sha256(original).hexdigest()
    assert result['page_count'] == 2
    assert result['backend'] == 'tesseract'
    assert len(result['pages']) == 2
    assert result['pages'][0]['page_index'] == 0
    assert result['pages'][0]['label'] == 'SCAN-α'
    assert result['pages'][0]['word_count'] == 1
    assert result['pages'][1]['page_index'] == 1
    assert result['skipped'] == []
    assert output.exists()
    with pikepdf.open(output) as new:
        assert target.MARKER in new.pages[0].obj
        assert target.MARKER in new.pages[1].obj


def test_batch_mix_one_native_text_skipped(tmp_path, monkeypatch):
    source, output = tmp_path/'scan.pdf', tmp_path/'out.pdf'
    _fixture(source, two_pages=True)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0].obj
        page.Contents = pikepdf.Array([page.Contents, pdf.make_stream(b'BT /F1 12 Tf 20 20 Td (native) Tj ET')])
        page.Resources.Font['/F1'] = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
        pdf.save(source)
    original = source.read_bytes()
    word = {'text': 'SCAN', 'confidence': 90.0, 'rect': [0.2, 0.2, 0.3, 0.23]}
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda png: ([], None))])
    monkeypatch.setattr(target, '_recognize', lambda *_: [word])
    result = target.searchable_copy_batch({'path': str(source), 'output_path': str(output)})
    assert source.read_bytes() == original
    assert len(result['pages']) == 1
    assert result['pages'][0]['page_index'] == 1
    assert len(result['skipped']) == 1
    assert result['skipped'][0]['page_index'] == 0
    assert result['skipped'][0]['code'] == 'ALREADY_SEARCHABLE'
    assert output.exists()
    with pikepdf.open(output) as new:
        assert target.MARKER not in new.pages[0].obj
        assert target.MARKER in new.pages[1].obj


def test_batch_page_indices_limits(tmp_path, monkeypatch):
    source, output = tmp_path/'scan.pdf', tmp_path/'out.pdf'
    _multi_fixture(source, 3)
    original = source.read_bytes()
    word = {'text': 'SCAN', 'confidence': 90.0, 'rect': [0.2, 0.2, 0.3, 0.23]}
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda png: ([], None))])
    monkeypatch.setattr(target, '_recognize', lambda *_: [word])
    result = target.searchable_copy_batch({'path': str(source), 'output_path': str(output),
                                           'page_indices': [0, 2]})
    assert len(result['pages']) == 2
    assert [p['page_index'] for p in result['pages']] == [0, 2]
    assert result['skipped'] == []
    with pikepdf.open(output) as new:
        assert target.MARKER in new.pages[0].obj
        assert target.MARKER not in new.pages[1].obj
        assert target.MARKER in new.pages[2].obj


@pytest.mark.parametrize('bad_indices', [
    [0, 0],
    [0, 2],
    [0, 'a'],
])
def test_batch_bad_page_indices_refuse(tmp_path, monkeypatch, bad_indices):
    source = tmp_path/'scan.pdf'
    _fixture(source, two_pages=True)
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda png: ([], None))])
    monkeypatch.setattr(target, '_recognize', lambda *_: [{'text': 'SCAN', 'confidence': 90.0, 'rect': [0.2, 0.2, 0.3, 0.23]}])
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_UNSUPPORTED_PDF'):
        target.searchable_copy_batch({'path': str(source), 'output_path': str(tmp_path/'out.pdf'),
                                      'page_indices': bad_indices})


def test_batch_all_already_searchable_says_so(tmp_path, monkeypatch):
    source, output = tmp_path/'scan.pdf', tmp_path/'out.pdf'
    _fixture(source, two_pages=True)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        for page_obj in pdf.pages:
            page = page_obj.obj
            page.Contents = pikepdf.Array([page.Contents, pdf.make_stream(b'BT /F1 12 Tf 20 20 Td (native) Tj ET')])
            page.Resources.Font['/F1'] = pdf.make_indirect(pikepdf.Dictionary(
                Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
        pdf.save(source)
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda png: ([], None))])
    monkeypatch.setattr(target, '_recognize', lambda *_: [{'text': 'SCAN', 'confidence': 90.0, 'rect': [0.2, 0.2, 0.3, 0.23]}])
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_ALREADY_SEARCHABLE'):
        target.searchable_copy_batch({'path': str(source), 'output_path': str(output)})
    assert not output.exists()


@pytest.mark.parametrize('code', ['NO_BACKEND', 'NO_TEXT'])
def test_batch_reports_why_nothing_was_read(tmp_path, monkeypatch, code):
    source, output = tmp_path/'scan.pdf', tmp_path/'out.pdf'
    _fixture(source, two_pages=True)

    def refuse(*_):
        target._refuse(code, 'synthetic')
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda png: ([], None))])
    monkeypatch.setattr(target, '_recognize', refuse)
    with pytest.raises(target.SearchableRefusal, match=f'SEARCHABLE_{code}:'):
        target.searchable_copy_batch({'path': str(source), 'output_path': str(output)})
    assert not output.exists()


def test_batch_existing_output_refuses(tmp_path, monkeypatch):
    source, output = tmp_path/'scan.pdf', tmp_path/'out.pdf'
    _fixture(source, two_pages=True)
    output.write_bytes(b'keep')
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda png: ([], None))])
    monkeypatch.setattr(target, '_recognize', lambda *_: [{'text': 'SCAN', 'confidence': 90.0, 'rect': [0.2, 0.2, 0.3, 0.23]}])
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_OUTPUT_EXISTS'):
        target.searchable_copy_batch({'path': str(source), 'output_path': str(output)})
    assert output.read_bytes() == b'keep'


# ---------------------------------------------------- the open document, read in place

def _words(*_):
    return [{'text': 'SCAN', 'confidence': 90.0, 'rect': [0.2, 0.2, 0.3, 0.23]}]


def _in_place(monkeypatch, source, output, recognize=_words, **extra):
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda png: ([], None))])
    monkeypatch.setattr(target, '_recognize', recognize)
    return target.searchable_copy_batch({'path': str(source), 'output_path': str(output), 'in_place': True, **extra})


def _open_document(path):
    """What a separate copy refuses but a person may well have open: a form, tags and private data."""
    _multi_fixture(path, 3)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        field = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Widget, FT=pikepdf.Name.Tx, T='Preparer', V='Synthetic',
            Rect=pikepdf.Array([72, 72, 200, 92]), F=4))
        pdf.pages[0].obj.Annots = pikepdf.Array([field])
        pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array([field]))
        pdf.Root.MarkInfo = pikepdf.Dictionary(Marked=True)
        pdf.Root.StructTreeRoot = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot))
        pdf.Root[pikepdf.Name('/WPT_EditCopy')] = pikepdf.Dictionary(Actor='user')
        pdf.attachments['note.txt'] = b'synthetic'
        pdf.save(path)


def test_in_place_reads_a_document_a_separate_copy_refuses(tmp_path, monkeypatch):
    source, output = tmp_path/'open.pdf', tmp_path/'.open.wpt-working.pdf'
    _open_document(source)
    before = source.read_bytes()
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda png: ([], None))])
    monkeypatch.setattr(target, '_recognize', _words)
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_UNSUPPORTED_PDF'):
        target.searchable_copy_batch({'path': str(source), 'output_path': str(output)})
    result = _in_place(monkeypatch, source, output)
    assert source.read_bytes() == before
    assert [page['page_index'] for page in result['pages']] == [0, 1, 2]
    with pikepdf.open(output) as pdf:
        assert str(pdf.Root.AcroForm.Fields[0].V) == 'Synthetic'
        assert '/StructTreeRoot' in pdf.Root and '/WPT_EditCopy' in pdf.Root
        assert pdf.attachments['note.txt'].get_file().read_bytes() == b'synthetic'
        added = pdf.pages[0].obj.Contents[-1].read_bytes()
        assert added.startswith(b'/Artifact BMC') and added.rstrip().endswith(b'EMC')
    # Running it again finds nothing left to do.
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_ALREADY_SEARCHABLE'):
        _in_place(monkeypatch, output, tmp_path/'again.pdf')


def test_in_place_never_breaks_a_signature(tmp_path, monkeypatch):
    source, output = tmp_path/'signed.pdf', tmp_path/'out.pdf'
    _multi_fixture(source, 1)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.Root.Synthetic = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Sig, ByteRange=pikepdf.Array([0, 1, 2, 3])))
        pdf.save(source)
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_SIGNED'):
        _in_place(monkeypatch, source, output)
    assert not output.exists()


@pytest.mark.parametrize('bad', [0, 1, 2])
@pytest.mark.parametrize('how', ['refused', 'misplaced'])
def test_in_place_one_unreadable_page_does_not_end_the_run(tmp_path, monkeypatch, bad, how):
    source, output = tmp_path/'open.pdf', tmp_path/'out.pdf'
    _multi_fixture(source, 3)
    calls = []

    def recognize(*_):
        calls.append(1)
        if len(calls) - 1 == bad:
            if how == 'refused':
                target._refuse('TOO_MANY_WORDS', 'synthetic')
            return [{'text': 'SCAN SCAN', 'confidence': 90.0, 'rect': [0.2, 0.2, 0.3, 0.23]}]
        return _words()
    result = _in_place(monkeypatch, source, output, recognize)
    assert [page['page_index'] for page in result['pages']] == [i for i in range(3) if i != bad]
    assert [entry['page_index'] for entry in result['skipped']] == [bad]
    with pikepdf.open(output) as pdf:
        assert [target.MARKER in page.obj for page in pdf.pages] == [i != bad for i in range(3)]


@pytest.mark.parametrize('bad', [0, 1])
def test_in_place_a_page_that_cannot_take_text_does_not_end_the_run(tmp_path, monkeypatch, bad):
    source, output = tmp_path/'open.pdf', tmp_path/'out.pdf'
    _multi_fixture(source, 2)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        page = pdf.pages[bad].obj
        page.Resources = pikepdf.Dictionary(page.Resources)
        page.Resources.Font = pikepdf.Dictionary({str(target.FONT_NAME): pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Courier)})
        before = page.Contents.read_bytes()
        pdf.save(source)
    result = _in_place(monkeypatch, source, output)
    assert [page['page_index'] for page in result['pages']] == [1 - bad]
    assert [(entry['page_index'], entry['code']) for entry in result['skipped']] == [(bad, 'UNSUPPORTED_PDF')]
    with pikepdf.open(output) as pdf:
        assert target.MARKER not in pdf.pages[bad].obj
        assert pdf.pages[bad].obj.Contents.read_bytes() == before
        assert str(pdf.pages[bad].obj.Resources.Font[target.FONT_NAME].BaseFont) == '/Courier'


def test_in_place_a_full_drive_costs_only_the_pages_it_stopped(tmp_path, monkeypatch):
    source, output = tmp_path/'source.pdf', tmp_path/'out.pdf'
    _multi_fixture(source, 3)
    recognize, save, calls = target._recognize, Image.Image.save, []

    def full(self, fp, *args, **kwargs):
        if Path(str(fp)).name != 'page.png':
            return save(self, fp, *args, **kwargs)
        calls.append(fp)
        if len(calls) > 1:
            raise OSError(28, 'No space left on device')
        return save(self, fp, *args, **kwargs)
    monkeypatch.setattr(Image.Image, 'save', full)

    def read(*args):
        recognize(args[0], 'test', lambda png: ([{'t': 'Total', 'conf': 90, 'box': (.1, .1, .2, .2)}], None))
        return _words(*args)
    result = _in_place(monkeypatch, source, output, read)
    assert len(result['pages']) == 1 and output.exists()
    assert {entry['code'] for entry in result['skipped']} == {'WRITE_FAILED'}
    calls[:] = ['already full']
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_WRITE_FAILED'):
        _in_place(monkeypatch, source, tmp_path/'none.pdf', read)


def test_in_place_keeps_what_it_read_when_time_runs_out(tmp_path, monkeypatch):
    source, output = tmp_path/'open.pdf', tmp_path/'out.pdf'
    _multi_fixture(source, 4)
    clock = [0.0]
    monkeypatch.setattr(target.time, 'monotonic', lambda: clock[0])

    def slow(*_):
        clock[0] += 40
        return _words()
    result = _in_place(monkeypatch, source, output, slow, time_limit_seconds=60)
    assert [page['page_index'] for page in result['pages']] == [0, 1]
    assert [(entry['page_index'], entry['code']) for entry in result['skipped']] == [(2, 'OUT_OF_TIME'), (3, 'OUT_OF_TIME')]
    with pikepdf.open(output) as pdf:
        assert [target.MARKER in page.obj for page in pdf.pages] == [True, True, False, False]
    # The next run goes on from there, and always gets at least one page further.
    again = _in_place(monkeypatch, output, tmp_path/'again.pdf', slow, time_limit_seconds=0)
    assert [page['page_index'] for page in again['pages']] == [2]

    def nothing(*_):
        clock[0] += 40
        target._refuse('READ_FAILED', 'synthetic')
    none = _in_place(monkeypatch, source, tmp_path/'none.pdf', nothing, time_limit_seconds=0)
    assert none['output_path'] is None and none['pages'] == [] and not (tmp_path/'none.pdf').exists()
    assert [entry['code'] for entry in none['skipped']] == ['READ_FAILED'] + ['OUT_OF_TIME'] * 3
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_READ_FAILED'):
        _in_place(monkeypatch, source, tmp_path/'none.pdf', nothing)


def test_in_place_pages_that_failed_before_wait_for_the_others(tmp_path, monkeypatch):
    source = tmp_path/'open.pdf'
    _multi_fixture(source, 5)
    clock, turn = [0.0], []
    monkeypatch.setattr(target.time, 'monotonic', lambda: clock[0])

    def one_page_each(*_):
        clock[0] += 40
        return _words()
    preflight = target._page_preflight
    monkeypatch.setattr(target, '_page_preflight', lambda pdf, data, idx, count: turn.append(idx) or preflight(pdf, data, idx, count))
    result = _in_place(monkeypatch, source, tmp_path/'out.pdf', one_page_each,
                       time_limit_seconds=130, last_page_indices=[2, 0, 2, 9, 'x'])
    assert turn == [1, 3, 4, 2], 'the untried pages first, then the one tried longest ago'
    assert [page['page_index'] for page in result['pages']] == [1, 2, 3, 4]
    assert [(entry['page_index'], entry['code']) for entry in result['skipped']] == [(0, 'OUT_OF_TIME')]
    with pikepdf.open(tmp_path/'out.pdf') as pdf:
        assert [target.MARKER in page.obj for page in pdf.pages] == [False, True, True, True, True]


def test_in_place_keeps_the_page_limit(tmp_path, monkeypatch):
    source, output = tmp_path/'long.pdf', tmp_path/'out.pdf'
    with pikepdf.new() as pdf:
        for _ in range(target.MAX_PAGES + 1):
            pdf.add_blank_page()
        pdf.save(source)
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_TOO_MANY_PAGES'):
        _in_place(monkeypatch, source, output, page_indices=[0])
    assert not output.exists()


def _reader(text='SCAN'):
    return lambda png: ([{'t': text, 'conf': 90.0, 'box': [0.2, 0.2, 0.3, 0.23]}], None)


@pytest.mark.parametrize('bad', [0, 1, 2])
def test_in_place_one_page_that_cannot_be_drawn_does_not_end_the_run(tmp_path, monkeypatch, bad):
    source, output = tmp_path/'open.pdf', tmp_path/'out.pdf'
    _multi_fixture(source, 3)
    drawn, render = [], target.pdfium.PdfPage.render

    def broken(self, *args, **options):
        if options.get('draw_annots') is False:
            drawn.append(1)
            if len(drawn) - 1 == bad:
                raise target.pdfium.PdfiumError('synthetic')
        return render(self, *args, **options)
    monkeypatch.setattr(target.pdfium.PdfPage, 'render', broken)
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', _reader())])
    command = {'path': str(source), 'output_path': str(output)}
    result = target.searchable_copy_batch({**command, 'in_place': True})
    assert [page['page_index'] for page in result['pages']] == [index for index in range(3) if index != bad]
    assert [(page['page_index'], page['code']) for page in result['skipped']] == [(bad, 'PAGE_FAILED')]
    with target.pdfium.PdfDocument(str(output)) as made:
        for index in range(3):
            assert ('SCAN' in made[index].get_textpage().get_text_range()) is (index != bad)


@pytest.mark.parametrize('problem, code', [
    ('OCR timed out', 'READ_FAILED'), ('OCR failed: synthetic', 'READ_FAILED'), ('tesseract not found', 'NO_BACKEND')])
def test_only_a_missing_program_is_reported_as_missing(tmp_path, monkeypatch, problem, code):
    source, output = tmp_path/'open.pdf', tmp_path/'out.pdf'
    _multi_fixture(source, 2)
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda png: ([], problem))])
    for in_place in (True, False):
        with pytest.raises(target.SearchableRefusal, match=f'SEARCHABLE_{code}:'):
            target.searchable_copy_batch({'path': str(source), 'output_path': str(output), 'in_place': in_place})
    assert not output.exists()


def test_a_reader_that_is_not_there_is_missing_not_failing(tmp_path, monkeypatch):
    from PIL import Image
    png = tmp_path/'page.png'
    Image.new('L', (10, 10), 255).save(png)
    monkeypatch.setenv('WPT_TESSERACT', str(tmp_path/'no-such-program'))
    assert target.ocr._tesseract_pass(str(png)) == ([], target.ocr.NOT_INSTALLED)


def test_in_place_checks_size_after_dropping_unverified_pages(tmp_path, monkeypatch):
    source = tmp_path/'open.pdf'
    _multi_fixture(source, 2)
    baseline = tmp_path/'baseline.pdf'
    _in_place(monkeypatch, source, baseline, page_indices=[0])
    good_size = baseline.stat().st_size
    limit = good_size + 128

    bloated_bad = [
        {'text': f'{h[:12]} {h[12:24]}', 'confidence': 90.0, 'rect': [0.2, 0.2, 0.3, 0.23]}
        for h in (sha256(f'bad-{i}'.encode()).hexdigest() for i in range(500))
    ]
    calls = []

    def recognize(*_):
        calls.append(1)
        return _words() if len(calls) == 1 else bloated_bad

    draft_sizes = []
    real_verify = target._verify

    def spy_verify(src, out, *args, **kwargs):
        draft_sizes.append(len(out))
        return real_verify(src, out, *args, **kwargs)

    monkeypatch.setattr(target, '_verify', spy_verify)
    monkeypatch.setattr(target, 'MAX_SOURCE_BYTES', limit)

    # In place: the draft exceeds the limit because of page 1, _verify reads it
    # and drops page 1, and the rebuilt file fits within the limit.
    in_place_out = tmp_path/'in_place.pdf'
    result = _in_place(monkeypatch, source, in_place_out, recognize)
    assert max(draft_sizes) > limit
    assert [page['page_index'] for page in result['pages']] == [0]
    assert [(entry['page_index'], entry['code']) for entry in result['skipped']] == [(1, 'VERIFY_FAILED')]
    assert in_place_out.exists() and in_place_out.stat().st_size <= limit

    # Not in place: oversized draft is still refused before _verify runs.
    calls.clear()
    before_verify = len(draft_sizes)
    copy_out = tmp_path/'copy.pdf'
    monkeypatch.setattr(target, '_backends', lambda *_: [('tesseract', lambda png: ([], None))])
    monkeypatch.setattr(target, '_recognize', recognize)
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_UNSUPPORTED_PDF:.*128 MiB'):
        target.searchable_copy_batch({'path': str(source), 'output_path': str(copy_out)})
    assert len(draft_sizes) == before_verify
    assert not copy_out.exists()

    # In place: the final file still never exceeds the limit, whether rebuilt or not.
    monkeypatch.setattr(target, 'MAX_SOURCE_BYTES', good_size - 1)
    calls.clear()
    too_big_rebuilt = tmp_path/'too_big_rebuilt.pdf'
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_UNSUPPORTED_PDF:.*128 MiB'):
        _in_place(monkeypatch, source, too_big_rebuilt, recognize)
    assert not too_big_rebuilt.exists()

    too_big_clean = tmp_path/'too_big_clean.pdf'
    with pytest.raises(target.SearchableRefusal, match='SEARCHABLE_UNSUPPORTED_PDF:.*128 MiB'):
        _in_place(monkeypatch, source, too_big_clean, _words, page_indices=[0])
    assert not too_big_clean.exists()
