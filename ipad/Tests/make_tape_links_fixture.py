"""Canonicalize only the synthetic recipient from verify-stated-total-mcp.mjs."""

import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re

import pikepdf
import pypdfium2 as pdfium


def require(value, message):
    if not value:
        raise ValueError(message)


def links(pdf):
    require(len(pdf.pages) == 2 and pdf.pages[0].Rotate == 90, "Expected rotated source")
    require("/WPT_Session" not in pdf.Root and "/Annots" not in pdf.pages[0], "Unexpected metadata")
    annotations = pdf.pages[1].Annots
    require(len(annotations) == 3, "Expected three links")
    result = []
    for a, (page, y) in zip(annotations, [(1, 650), (1, 596), (0, 650)]):
        require(a.Subtype == pikepdf.Name.Link and "/A" not in a and "/AA" not in a,
                "Expected direct link")
        dest = a.Dest
        require(dest[0].objgen == pdf.pages[page].objgen and dest[1] == pikepdf.Name.FitR,
                "Unexpected link target")
        x0, y0, x1, y1 = dest[2:]
        require(x0 < 470 < x1 and y0 < y < y1 and
                all(not y0 <= other <= y1 for other in (650, 596, 542) if y != other),
                "Link must isolate the intended amount")
        result.append((tuple(a.Rect), page, tuple(dest[2:])))
    return result


def renders(data):
    with pdfium.PdfDocument(data) as doc:
        return [sha256(doc[i].render(scale=2).to_pil().tobytes()).digest() for i in range(2)]


def canonical(raw):
    with pikepdf.open(BytesIO(raw)) as pdf:
        expected = links(pdf)
        page = pdf.pages[1]
        forms = page.Resources.XObject
        # Only the synthetic AI review stamp carries wall-clock time. Its
        # horizontal origin varies with the number of digits in the time.
        stamps = [form for form in forms.values() if b"(AI) Tj" in form.read_bytes()]
        require(len(stamps) == 1, "Expected one review stamp")
        stamp = stamps[0]
        fixed, count = re.subn(
            rb"/F2 8 Tf [0-9.]+ 6 Td \(\d{1,2}/\d{1,2}/\d{4} \d{1,2}:\d\d:\d\d [AP]M\) Tj",
            b"/F2 8 Tf 22 6 Td (12/01/2026 12:00:00 PM) Tj", stamp.read_bytes())
        require(count == 1, "Unexpected review stamp layout")
        stamp.write(fixed)
        reference = BytesIO()
        pdf.save(reference)

        # Preserve paint order. Only the last content stream invokes these forms.
        stream = page.Contents[-1]
        content = stream.read_bytes()
        names = re.findall(rb"/WptM[-_a-zA-Z0-9]+(?= Do\b)", content)
        require(len(names) == 6 and set(forms.keys()) == {n.decode() for n in names}
                and len(forms) == len(names), "Unexpected form resources")
        for i, name in enumerate(names):
            key = f"/Fixture{i}"
            forms[key] = forms[name.decode()]
            del forms[name.decode()]
            content = content.replace(name + b" Do", key.encode() + b" Do")
        stream.write(content)
        del pdf.trailer.ID
        output = BytesIO()
        pdf.save(output, deterministic_id=True, compress_streams=False)
    data = output.getvalue()
    with pikepdf.open(BytesIO(data)) as saved:
        require(links(saved) == expected, "Link geometry changed")
    require(renders(reference.getvalue()) == renders(data), "Form renaming changed pixels")
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recipient", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = canonical(args.recipient.read_bytes())
    with args.output.open("xb") as output:
        output.write(data)
    print(sha256(data).hexdigest(), args.output)
