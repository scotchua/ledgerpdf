"""Saved-file regressions from the LedgerPDF 1.0 engine bug hunt."""
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pikepdf
from pikepdf import Array, Dictionary, Name, String
from pypdf import PdfReader
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.binder import export_binder
from workpaper_engine.form_author import form_author_apply, form_author_preview
from workpaper_engine.form_calc import (
    acrobat_action_dependencies, parse_ledger_calc_metadata, serialize_ledger_calc_metadata,
)
from workpaper_engine.form_copy import form_batch_apply, form_batch_preview, form_fields
from workpaper_engine.production.assembly import assemble_documents
from workpaper_engine.production.marks_bates import apply_production_marks
from workpaper_engine.text_redaction import (
    TextRedactionRefusal, redact_sensitive_text, search_sensitive_text,
)


def _pages(path, texts):
    canvas = Canvas(str(path), invariant=1)
    for text in texts:
        canvas.drawString(72, 720, text)
        canvas.showPage()
    canvas.save()
    return path


def _author(tmp_path, stem, amount="4"):
    blank = _pages(tmp_path / f"{stem}-blank.pdf", ["Worksheet", "Inputs"])
    output = tmp_path / f"{stem}.pdf"
    number = {"kind": "number", "decimals": 2}
    rows = [
        {"name": "amount", "default_value": amount},
        {"name": "other", "default_value": "3", "page_number": 2},
        {"name": "total", "allow_override": False, "read_only": True,
         "calculation": {"op": "sum", "fields": ["amount", "other"], "blank_mode": "zero"}},
        {"name": "free", "default_value": "8"},
        {"name": "period", "kind": "date", "date_format": "MM/DD/YYYY",
         "format": {"kind": "none"}, "default_value": "2026-12-28"},
    ]
    fields = [
        {"kind": "text", "page_number": 1, "rect": [0.1, 0.2 + i * 0.1, 0.25, 0.05],
         "format": number, **row}
        for i, row in enumerate(rows)
    ]
    cmd = {"path": str(blank), "expected_sha256": sha256(blank.read_bytes()).hexdigest(),
           "preview_page_number": 1, "fields": fields, "tab_order_mode": "row"}
    form_author_apply({**cmd, "preview_id": form_author_preview(cmd)["preview_id"],
                       "output_path": str(output)})
    return output


def _binder(output, sources, order, flatten=False):
    return export_binder({
        "output": str(output), "sources": {key: str(path) for key, path in sources.items()},
        "pages": [{"id": f"p{i}", "source": key, "index": page}
                  for i, (key, page) in enumerate(order)],
        "flatten": flatten,
    })


def _assembly(output, *sources, **selection):
    return assemble_documents([{"sourcePath": str(path), **selection} for path in sources],
                              output, include_toc=False)


def _assert_live_calculations(output, tmp_path, first_pages):
    with pikepdf.open(output) as pdf:
        acro = pdf.Root.AcroForm
        meta = parse_ledger_calc_metadata(acro.get("/LedgerCalc"))
        assert meta and meta["tab_order_mode"] == "row"
        order = [field.objgen for field in acro.CO]
        assert len(order) == len(first_pages)
        names = []
        for page_number in first_pages:
            widgets = list(pdf.pages[page_number].obj.Annots)
            amount, total = (next(field for field in widgets if str(field.T).startswith(prefix))
                             for prefix in ("amount", "total"))
            other = next(field for field in pdf.pages[page_number + 1].obj.Annots
                         if str(field.T).startswith("other"))
            assert total.objgen in order
            assert acrobat_action_dependencies(str(total.AA.C.JS)) == {str(amount.T), str(other.T)}
            settings = meta["fields"][str(total.T)]
            assert settings["calculation"]["fields"] == [str(amount.T), str(other.T)]
            assert settings["allow_override"] is False and settings["overridden"] is False
            date = next(field for field in widgets if str(field.T).startswith("period"))
            assert meta["fields"][str(date.T)]["date_format"] == "MM/DD/YYYY"
            names.append((page_number, str(amount.T), str(total.T), str(total.V)))
        assert len({entry[1] for entry in names}) == len(first_pages)
    page_number, amount_name, total_name, _ = names[-1]
    listing = form_fields({"path": str(output), "page_index": page_number})["fields"]
    amount_id = next(field["id"] for field in listing if field["label"] == amount_name)
    command = {"path": str(output), "source_sha256": sha256(output.read_bytes()).hexdigest(),
               "include_images": False,
               "changes": [{"page_index": page_number, "field_id": amount_id, "value": "11"}]}
    preview = form_batch_preview(command)
    filled = tmp_path / "filled.pdf"
    form_batch_apply({**command, "preview_id": preview["preview_id"], "output_path": str(filled)})
    with pikepdf.open(filled) as pdf:
        values = {str(field.T): str(field.V) for field in pdf.Root.AcroForm.Fields}
        assert values[total_name] == "14"
        for _, _, untouched_total, saved_value in names[:-1]:
            assert values[untouched_total] == saved_value


@pytest.mark.parametrize("flatten", [False, True], ids=["binder", "send-out"])
def test_bhb3_calculations_survive_binder_and_send_out(tmp_path, flatten):
    source = _author(tmp_path, "form")
    output = tmp_path / "binder.pdf"
    _binder(output, {"A": source}, [("A", 0), ("A", 1), ("A", 0), ("A", 1)], flatten)
    _assert_live_calculations(output, tmp_path, [0, 2])


def test_bht3_assembly_keeps_same_name_forms_independent(tmp_path):
    first = _author(tmp_path, "first")
    second = _author(tmp_path, "second", amount="5")
    # Individually readable records can exceed the old single-form limit when merged.
    for source in (first, second):
        with pikepdf.open(source, allow_overwriting_input=True) as pdf:
            acro = pdf.Root.AcroForm
            state = parse_ledger_calc_metadata(acro.LedgerCalc)
            state["fields"]["amount"]["description"] = "Synthetic text. " * 2_300
            acro.LedgerCalc = String(serialize_ledger_calc_metadata(state))
            pdf.save(source)
    output = tmp_path / "assembly.pdf"
    _assembly(output, first, second, first)
    _assert_live_calculations(output, tmp_path, [0, 2, 4])


def test_assembly_repeated_page_order_keeps_calculations_independent(tmp_path):
    source = _author(tmp_path, "form")
    output = tmp_path / "assembly.pdf"
    _assembly(output, source, pageOrder=[1, 2, 1, 2])
    _assert_live_calculations(output, tmp_path, [0, 2])


@pytest.mark.parametrize("binder", [True, False], ids=["binder", "assembly"])
def test_formula_operands_and_active_override_follow_field_renames(tmp_path, binder):
    source = _author(tmp_path, "form")
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        acro = pdf.Root.AcroForm
        state = parse_ledger_calc_metadata(acro.LedgerCalc)
        numeric_name = next(f for f in acro.Fields if str(f.T) == "free")
        numeric_name.T = String("10")
        state["fields"]["10"] = state["fields"].pop("free")
        state["fields"]["total"].update({
            "calculation": {"op": "formula", "expression": "[amount] + other + [10] + 10"},
            "allow_override": True, "overridden": True,
            "saved_c_action": 'AFSimple_Calculate("SUM", new Array("amount", "other", "10"));',
        })
        acro.LedgerCalc = String(serialize_ledger_calc_metadata(state))
        del acro.CO[0].AA["/C"]
        del acro["/CO"]
        pdf.save(source)
    output = tmp_path / "output.pdf"
    if binder:
        _binder(output, {"A": source}, [("A", 0), ("A", 1), ("A", 0), ("A", 1)])
    else:
        _assembly(output, source, source)
    with pikepdf.open(output) as pdf:
        state = parse_ledger_calc_metadata(pdf.Root.AcroForm.get("/LedgerCalc"))
        for start in (0, 2):
            amount = next(f for f in pdf.pages[start].Annots if str(f.T).startswith("amount"))
            total = next(f for f in pdf.pages[start].Annots if str(f.T).startswith("total"))
            numeric_name = next(f for f in pdf.pages[start].Annots if str(f.T).startswith("10"))
            other = pdf.pages[start + 1].Annots[0]
            assert str(total.V) == "7"
            settings = state["fields"][str(total.T)]
            assert settings["calculation"]["expression"] == f"[{amount.T}] + {other.T} + [{numeric_name.T}] + 10"
            assert settings["calculation"]["dependencies"] == [str(amount.T), str(other.T), str(numeric_name.T)]
            assert acrobat_action_dependencies(settings["saved_c_action"]) == {
                str(amount.T), str(other.T), str(numeric_name.T),
            }
            assert settings["allow_override"] and settings["overridden"]


@pytest.mark.parametrize("binder", [True, False], ids=["binder", "assembly"])
def test_missing_input_page_locks_only_affected_values(tmp_path, binder):
    source = _author(tmp_path, "form")
    output = tmp_path / "partial.pdf"
    if binder:
        warnings = _binder(output, {"A": source}, [("A", 0)])["link_warnings"]
    else:
        warnings = _assembly(output, source, pageRange="1")["warnings"]
    with pikepdf.open(source) as original, pikepdf.open(output) as saved:
        before = {str(f.T): f for f in original.Root.AcroForm.Fields}
        acro = saved.Root.AcroForm
        after = {str(f.T): f for f in acro.Fields}
        assert "other" not in after
        assert after["amount"].Ff & 1
        assert after["total"].Ff & 1
        assert not after["free"].get("/Ff", 0) & 1
        for name in after:
            assert str(after[name].V) == str(before[name].V)
            assert after[name].AP.N.read_bytes() == before[name].AP.N.read_bytes()
        assert not acro.get("/CO")
        assert "/C" not in after["total"].AA
        assert "calculation" not in parse_ledger_calc_metadata(acro.LedgerCalc)["fields"]["total"]
    assert any("total" in warning and "other" in warning for warning in warnings)


@pytest.mark.parametrize("binder", [True, False], ids=["binder", "assembly"])
def test_third_party_calculation_preserves_script_and_order(tmp_path, binder):
    authored = _author(tmp_path, "form")
    source = tmp_path / "external.pdf"
    with pikepdf.open(authored) as pdf:
        del pdf.Root.AcroForm["/LedgerCalc"]
        pdf.save(source)
    output = tmp_path / "output.pdf"
    if binder:
        _binder(output, {"A": source}, [("A", 0), ("A", 1), ("A", 0), ("A", 1)])
    else:
        _assembly(output, source, source)
    with pikepdf.open(output) as saved:
        acro = saved.Root.AcroForm
        assert "/LedgerCalc" not in acro
        assert len(acro.CO) == 2
        for start, total in zip((0, 2), acro.CO, strict=True):
            visible_widgets = list(saved.pages[start].obj.Annots) + list(saved.pages[start + 1].obj.Annots)
            assert total.objgen in {f.objgen for f in visible_widgets}
            assert acrobat_action_dependencies(str(total.AA.C.JS)) == {
                str(f.T) for f in visible_widgets if str(f.T).startswith(("amount", "other"))
            }


def test_bht4_redaction_finds_nested_pdf_attachment(tmp_path):
    secret = "SYNTHETIC REDACTION TARGET"
    inner = _pages(tmp_path / "inner.pdf", [secret])
    middle = _pages(tmp_path / "middle.pdf", ["Nested PDF"])
    with pikepdf.open(middle, allow_overwriting_input=True) as pdf:
        pdf.attachments["inner.pdf"] = inner.read_bytes()
        pdf.save(middle)
    outer = _pages(tmp_path / "outer.pdf", [secret])
    with pikepdf.open(outer, allow_overwriting_input=True) as pdf:
        pdf.attachments["middle.pdf"] = middle.read_bytes()
        pdf.save(outer)
    output = tmp_path / "redacted.pdf"
    cmd = {"path": str(outer), "output_path": str(output), "terms": [secret]}
    assert search_sensitive_text(cmd)["nonStreamHits"]["attachments"] == ["middle.pdf/inner.pdf"]
    with pytest.raises(TextRedactionRefusal, match="ATTACHMENT_CONTAINS_MATCH.*middle.pdf/inner.pdf"):
        redact_sensitive_text(cmd)
    assert not output.exists()


def test_unchecked_attachments_are_reported_without_blocking_save(tmp_path):
    src = _pages(tmp_path / "source.pdf", ["SYNTHETIC REDACTION TARGET"])
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        archive = BytesIO()
        with ZipFile(archive, "w") as zip_file:
            zip_file.writestr("note.txt", "Archive note")
        pdf.attachments["archive.zip"] = archive.getvalue()
        pdf.attachments["damaged.pdf"] = b"%PDF-1.7\nInvalid"
        encrypted = BytesIO()
        with pikepdf.new() as nested:
            nested.add_blank_page()
            nested.save(encrypted, encryption=pikepdf.Encryption(owner="test", user=""))
        pdf.attachments["encrypted.pdf"] = encrypted.getvalue()
        pdf.save(src)
    output = tmp_path / "redacted.pdf"
    cmd = {"path": str(src), "output_path": str(output), "terms": ["SYNTHETIC REDACTION TARGET"]}
    result = redact_sensitive_text(cmd)
    unchecked = {"archive.zip", "damaged.pdf", "encrypted.pdf"}
    assert set(result["verification"]["attachmentsNotChecked"]) == unchecked
    assert not result["verification"]["verified"]
    assert "SYNTHETIC REDACTION TARGET" not in PdfReader(output).pages[0].extract_text()
    with pikepdf.open(output) as pdf:
        assert set(pdf.attachments) == unchecked


@pytest.mark.parametrize("location", ["stream", "metadata"])
def test_redaction_finds_nonpage_content_inside_pdf_attachment(tmp_path, location):
    secret = "SYNTHETIC NONPAGE TARGET"
    attached = BytesIO()
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        if location == "stream":
            pdf.Root["/SyntheticData"] = pdf.make_stream(secret.encode())
        else:
            pdf.docinfo["/Subject"] = String(secret)
        pdf.save(attached, object_stream_mode=pikepdf.ObjectStreamMode.generate)
    src = _pages(tmp_path / "source.pdf", ["Synthetic worksheet"])
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.attachments["details.pdf"] = attached.getvalue()
        pdf.save(src)
    output = tmp_path / "redacted.pdf"
    cmd = {"path": str(src), "output_path": str(output), "terms": [secret]}
    assert search_sensitive_text(cmd)["nonStreamHits"]["attachments"] == ["details.pdf"]
    with pytest.raises(TextRedactionRefusal, match="ATTACHMENT_CONTAINS_MATCH"):
        redact_sensitive_text(cmd)
    assert not output.exists()


def test_redaction_reports_attachment_limits(tmp_path, monkeypatch):
    from workpaper_engine import text_redaction

    inner = BytesIO()
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        pdf.attachments["too-deep.txt"] = b"Nested note"
        pdf.save(inner)
    src = _pages(tmp_path / "source.pdf", ["SYNTHETIC REDACTION TARGET"])
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.attachments["inner.pdf"] = inner.getvalue()
        pdf.attachments["too-large.txt"] = b"a" * 10_000
        pdf.save(src)
    monkeypatch.setattr(text_redaction, "MAX_ATTACHMENT_BYTES", 4_096, raising=False)
    monkeypatch.setattr(text_redaction, "MAX_ATTACHMENT_DEPTH", 1, raising=False)
    output = tmp_path / "redacted.pdf"
    result = redact_sensitive_text({"path": str(src), "output_path": str(output),
                                    "terms": ["SYNTHETIC REDACTION TARGET"]})
    assert set(result["verification"]["attachmentsNotChecked"]) == {"inner.pdf/too-deep.txt", "too-large.txt"}
    with pikepdf.open(output) as pdf:
        assert set(pdf.attachments) == {"inner.pdf", "too-large.txt"}


def test_bht5_assembly_keeps_basestate_and_overrides_per_source(tmp_path):
    sources = []
    for state, field in [(Name.OFF, "ON"), (Name.ON, "OFF")]:
        source = tmp_path / f"{field}.pdf"
        with pikepdf.new() as pdf:
            page = pdf.add_blank_page()
            layers = [pdf.make_indirect(Dictionary(Type=Name.OCG, Name=String(label)))
                      for label in ("Default", "Exception")]
            page.Resources = Dictionary(Properties=Dictionary(Default=layers[0], Exception=layers[1]))
            page.Contents = pdf.make_stream(b"/OC /Default BDC EMC /OC /Exception BDC EMC")
            config = Dictionary(BaseState=state)
            config[f"/{field}"] = Array([layers[1]])
            pdf.Root.OCProperties = Dictionary(OCGs=Array(layers), D=config)
            pdf.save(source)
        sources.append(source)
    output = tmp_path / "assembled.pdf"
    _assembly(output, *sources)
    with pikepdf.open(output) as pdf:
        config = pdf.Root.OCProperties.D
        on = {layer.objgen for layer in config.get("/ON", [])}
        off = {layer.objgen for layer in config.get("/OFF", [])}
        visible = [[(layer.objgen in on or config.get("/BaseState", Name.ON) != Name.OFF)
                    and layer.objgen not in off
                    for layer in (p.Resources.Properties.Default, p.Resources.Properties.Exception)]
                   for p in pdf.pages]
        assert visible == [[False, True], [True, False]]


@pytest.mark.parametrize("replace_by", ["*", "original"])
def test_bht6_replacing_bates_does_not_remove_excluded_or_outside_marks(tmp_path, replace_by):
    src = _pages(tmp_path / "source.pdf", [f"Synthetic page {i}" for i in range(4)])
    original = tmp_path / "marked.pdf"
    apply_production_marks(src, original, mark_id="original", bates={"prefix": "OLD-", "digits": 4})
    output = tmp_path / "replaced.pdf"
    apply_production_marks(original, output, mark_id="replacement", bates={"prefix": "NEW-", "digits": 4},
                           page_range="2-3", exclude_pages="3", replace_existing_mark_id=replace_by)
    pages = [page.extract_text() for page in PdfReader(output).pages]
    assert "OLD-0001" in pages[0]
    assert "NEW-0001" in pages[1] and "OLD-" not in pages[1]
    assert "OLD-0003" in pages[2]
    assert "OLD-0004" in pages[3]


def test_bht7_assembly_named_links_keep_target_position_and_zoom(tmp_path):
    source = tmp_path / "source.pdf"
    with pikepdf.new() as pdf:
        pages = [pdf.add_blank_page() for _ in range(3)]
        pdf.Root.Names = Dictionary(Dests=Dictionary(Names=Array([
            String("first"), Dictionary(D=Array([pages[0].obj, Name.XYZ, 25, None, 1.5])),
            String("excluded"), Array([pages[2].obj, Name.FitH, 40]),
        ])))
        pdf.Root.Dests = Dictionary(legacy=Array([pages[1].obj, Name.FitR, 5, 10, 40, 90]))
        pages[1].Annots = Array([
            Dictionary(Subtype=Name.Link, Rect=Array([10, 10, 35, 25]), **props)
            for props in (
                {"Dest": String("first")}, {"A": Dictionary(S=Name.GoTo, D=Name.legacy)},
                {"Dest": String("excluded")},
            )
        ])
        pdf.save(source)
    output = tmp_path / "assembled.pdf"
    result = _assembly(output, source, pageRange="1-2")
    with pikepdf.open(output) as pdf:
        links = pdf.pages[1].Annots
        assert list(links[0].A.D)[1:] == [Name.XYZ, 25, None, 1.5]
        assert links[0].A.D[0].objgen == pdf.pages[0].obj.objgen
        assert list(links[1].A.D)[1:] == [Name.FitR, 5, 10, 40, 90]
        assert links[1].A.D[0].objgen == pdf.pages[1].obj.objgen
    assert [item["title"] for item in result["brokenDestinations"]] == ["Link 'excluded'"]


def test_bht8_assembly_preserves_page_labels_in_two_level_kids_tree(tmp_path):
    source = tmp_path / "source.pdf"
    with pikepdf.new() as pdf:
        for _ in range(4):
            pdf.add_blank_page()
        leaves = [pdf.make_indirect(Dictionary(Limits=Array([idx, idx]), Nums=Array([idx, definition])))
                  for idx, definition in [(0, Dictionary(S=Name.r, St=2)),
                                          (2, Dictionary(S=Name.D, P=String("Appendix-"), St=9))]]
        branch = pdf.make_indirect(Dictionary(Limits=Array([0, 2]), Kids=Array(leaves)))
        branch.Kids.append(branch)
        pdf.Root.PageLabels = Dictionary(Kids=Array([branch]))
        pdf.save(source)
    output = tmp_path / "assembled.pdf"
    _assembly(output, source, pageOrder=[4, 2, 3])
    assert PdfReader(output).page_labels == ["Appendix-10", "iii", "Appendix-9"]
