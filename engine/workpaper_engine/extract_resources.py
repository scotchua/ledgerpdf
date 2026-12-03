"""Audit resources that remain after qpdf's page-resource pruning."""
from collections import defaultdict
from decimal import Decimal
import math

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream


# The operand naming a resource in the active page/form scope.
OPERANDS = {"Do": ("/XObject", 0), "Tf": ("/Font", 0), "gs": ("/ExtGState", 0),
            "sh": ("/Shading", 0), "cs": ("/ColorSpace", 0), "CS": ("/ColorSpace", 0),
            "scn": ("/Pattern", -1), "SCN": ("/Pattern", -1),
            "BDC": ("/Properties", 1), "DP": ("/Properties", 1)}
RESOURCE_TYPES = {kind for kind, _ in OPERANDS.values()} | {"/ProcSet"}
IMAGE_KEYS = {"/Type", "/Subtype", "/Width", "/Height", "/ColorSpace",
              "/BitsPerComponent", "/Filter", "/DecodeParms", "/Length",
              "/Decode", "/ImageMask", "/Interpolate", "/Intent", "/Mask", "/SMask"}
FORM_KEYS = {"/Type", "/Subtype", "/FormType", "/BBox", "/Matrix",
             "/Resources", "/Group", "/Filter", "/DecodeParms", "/Length"}
GROUP_KEYS = {"/Type", "/S", "/CS", "/I", "/K"}
PROPERTY_KEYS = {"/Type", "/MCID", "/Lang"}
GRAPHICS_KEYS = {"/Type", "/LW", "/LC", "/LJ", "/ML", "/D", "/RI",
                 "/OP", "/op", "/OPM", "/BM", "/SMask", "/CA", "/ca",
                 "/AIS", "/TK"}
PRIVATE_METADATA_KEYS = ("/Metadata", "/PieceInfo", "/LastModified")


def _xobject_shape(target, seen=None, depth=0):
    """Accept only self-contained rendering keys, never alternate/external payloads."""
    if not isinstance(target, Stream) or depth > 16:
        raise ValueError("Unsupported image or form XObject.")
    if seen is None:
        seen = set()
    ident = target.objgen if target.is_indirect else id(target)
    if ident in seen:
        raise ValueError("Cyclic image or form XObject.")
    seen.add(ident)
    subtype = target.get("/Subtype")
    if subtype == Name.Image:
        if set(target.keys()) - IMAGE_KEYS:
            raise ValueError("Image XObject has an alternate or private payload.")
        for key in ("/Mask", "/SMask"):
            mask = target.get(key)
            if isinstance(mask, Stream):
                if mask.get("/Subtype") != Name.Image:
                    raise ValueError("Unsupported image mask.")
                _xobject_shape(mask, seen, depth + 1)
            elif mask is not None:
                if (key != "/Mask" or not isinstance(mask, Array) or
                        not 0 < len(mask) <= 16 or len(mask) % 2 or
                        any(type(value) not in (int, float, Decimal) or
                            not math.isfinite(float(value)) for value in mask)):
                    raise ValueError("Unsupported image mask.")
    elif subtype == Name.Form:
        if set(target.keys()) - FORM_KEYS:
            raise ValueError("Form XObject has an alternate or private payload.")
        group = target.get("/Group")
        if group is not None and (not isinstance(group, Dictionary) or
                                  set(group.keys()) - GROUP_KEYS or
                                  group.get("/S") != Name.Transparency):
            raise ValueError("Unsupported form graphics group.")
        resources = target.get("/Resources")
        if resources is not None and not isinstance(resources, Dictionary):
            raise ValueError("Unsupported form resources.")
    else:
        raise ValueError("Unsupported XObject subtype.")
    seen.remove(ident)


def audit_resources(pdf):
    """Re-parse output scopes; reject retained resources with no known use.

    An external reference to a Form or a tiling pattern can reach its private
    resource table even when the unused objects are invisible to rendering.
    The audit therefore visits their content streams as well as page content.
    """
    scopes = {}
    seen = set()
    checked = 0

    def scope_for(resources, owner):
        key = resources.objgen if resources.is_indirect else ("owner", owner.objgen)
        if key not in scopes:
            scopes[key] = (resources, defaultdict(set))
        return key, scopes[key][1]

    def visit(program, resources, owner, depth=0):
        nonlocal checked
        if depth > 32 or len(seen) > 16000:
            raise ValueError("Resource nesting exceeds the extraction limit.")
        ident = program.obj.objgen if isinstance(program, pikepdf.Page) else program.objgen
        scope, used = scope_for(resources, owner)
        if (ident, scope) in seen:
            return
        seen.add((ident, scope))
        for operands, operator in pikepdf.parse_content_stream(program):
            checked += 1
            if checked > 2_000_000:
                raise ValueError("The selected page content exceeds the extraction limit.")
            reference = OPERANDS.get(str(operator))
            if reference:
                kind, position = reference
                operand = operands[position]
                if not isinstance(operand, Name):
                    continue  # e.g. direct BDC property dictionary or an scn tint value
                name = str(operand)
                used[kind].add(name)
                table = resources.get(kind, {})
                target = table.get(name)
                if kind == "/XObject" and target is not None:
                    _xobject_shape(target)
                    if target.get("/Subtype") == Name.Form:
                        nested = target.get("/Resources")
                        visit(target, resources if nested is None else nested,
                              owner if nested is None else target, depth + 1)
                    elif target.get("/Subtype") == Name.Image:
                        color = target.get("/ColorSpace")
                        if isinstance(color, Name):
                            used["/ColorSpace"].add(str(color))
                    else:
                        raise ValueError("Unsupported page resource.")
                elif kind == "/Pattern" and target is not None and target.get("/PatternType") == 1:
                    visit(target, target.Resources, target, depth + 1)
                elif kind == "/ExtGState" and target is not None:
                    if not isinstance(target, Dictionary) or set(target.keys()) - GRAPHICS_KEYS:
                        raise ValueError("Unsupported graphics state resource.")
                    mask = target.get("/SMask")
                    if isinstance(mask, Dictionary) and "/G" in mask:
                        if set(mask.keys()) - {"/S", "/G", "/BC", "/TR"}:
                            raise ValueError("Unsupported graphics soft mask.")
                        group = mask.G
                        _xobject_shape(group)
                        nested = group.get("/Resources")
                        visit(group, resources if nested is None else nested,
                              owner if nested is None else group, depth + 1)
                elif kind == "/Font" and target is not None and target.get("/Subtype") == Name.Type3:
                    # Fonts may contain many character programs that belong to
                    # pages outside the selection. Ordinary embedded fonts are supported.
                    raise ValueError("Type 3 font resources require a different extraction workflow.")
                elif kind == "/Properties" and target is not None:
                    if not isinstance(target, Dictionary) or set(target.keys()) - PROPERTY_KEYS:
                        raise ValueError("Unsupported marked-content property resource.")
            elif str(operator) == "INLINE IMAGE":
                # Inline images with a named color space implicitly reference
                # the enclosing resources. Only accept spaces we can verify.
                inline = operands[0]
                if resources.get("/ColorSpace") and inline.colorspace:
                    used["/ColorSpace"].add(str(inline.colorspace))

    for page in pdf.pages:
        visit(page, page.obj.get("/Resources", Dictionary()), page.obj)

    for resources, used in scopes.values():
        if set(resources.keys()) - RESOURCE_TYPES:
            raise ValueError("Unknown resource dictionary.")
        for kind, table in resources.items():
            if kind == "/ProcSet":
                continue
            if not isinstance(table, Dictionary):
                raise ValueError("Invalid resource dictionary.")
            if set(table.keys()) - used[kind]:
                raise ValueError("The extracted pages still reference an unused resource.")


def remove_private_resource_metadata(pdf):
    # Remove only non-rendering application payloads. Reachable objects get
    # renumbered on persistence, so the detached streams drop out of the file.
    # Direct nested dictionaries are not in pdf.objects, and must be walked.
    visited = 0
    for obj in pdf.objects:
        stack = [(obj, 0)]
        while stack:
            current, depth = stack.pop()
            visited += 1
            if visited > 100_000 or depth > 32:
                raise ValueError("Resource metadata nesting exceeds the extraction limit.")
            if isinstance(current, (Dictionary, Stream)):
                if current.get("/Type") not in (Name.Catalog, Name.Pages):
                    for key in PRIVATE_METADATA_KEYS:
                        if key in current:
                            del current[key]
                children = list(current.values())
            elif isinstance(current, Array):
                children = list(current)
            else:
                continue
            for child in children:
                if isinstance(child, (Dictionary, Stream, Array)) and not child.is_indirect:
                    stack.append((child, depth + 1))
