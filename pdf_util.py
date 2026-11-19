from __future__ import annotations

_SOF_MARKERS = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_POINTS_PER_PIXEL = 0.6


def _jpeg_size(data: bytes) -> tuple[int, int, int]:
    """Return (width, height, components) from a baseline/progressive JPEG header."""
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG")
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            pos += 1
            continue
        marker = data[pos + 1]
        if marker in _SOF_MARKERS:
            height = int.from_bytes(data[pos + 5:pos + 7], "big")
            width = int.from_bytes(data[pos + 7:pos + 9], "big")
            return width, height, data[pos + 9]
        pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    raise ValueError("JPEG size not found")


def _text_page(lines: list[str]) -> tuple[str, str]:
    """Return (mediabox, content stream) for a letter-size page of plain text lines."""
    ops = ["BT", "/F1 14 Tf", "18 TL", "54 720 Td"]
    for line in lines:
        escaped = line.encode("latin-1", "replace").decode("latin-1").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"({escaped}) '")
    ops.append("ET")
    return "[0 0 612 792]", "\n".join(ops)


def pages_to_pdf(pages: list[bytes | list[str]]) -> bytes:
    """One PDF page per entry: JPEG bytes (page sized to the image) or a list of text lines (letter page)."""
    font_id = 3
    objects: list[bytes] = [b""] * (3 + 3 * len(pages))
    objects[font_id - 1] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    page_refs = []
    for i, page in enumerate(pages):
        page_id, content_id, image_id = 4 + 3 * i, 5 + 3 * i, 6 + 3 * i
        page_refs.append(f"{page_id} 0 R")
        if isinstance(page, bytes):
            width, height, components = _jpeg_size(page)
            page_w, page_h = width * _POINTS_PER_PIXEL, height * _POINTS_PER_PIXEL
            colorspace = "/DeviceGray" if components == 1 else "/DeviceRGB"
            content = f"q {page_w:.2f} 0 0 {page_h:.2f} 0 0 cm /Im0 Do Q".encode()
            resources = f"/XObject << /Im0 {image_id} 0 R >>"
            mediabox = f"[0 0 {page_w:.2f} {page_h:.2f}]"
            objects[image_id - 1] = (
                f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} /ColorSpace {colorspace} "
                f"/BitsPerComponent 8 /Filter /DCTDecode /Length {len(page)} >>\nstream\n"
            ).encode() + page + b"\nendstream"
        else:
            mediabox, text = _text_page(page)
            content = text.encode("latin-1")
            resources = f"/Font << /F1 {font_id} 0 R >>"
            objects[image_id - 1] = b"null"
        objects[page_id - 1] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox {mediabox} /Resources << {resources} >> /Contents {content_id} 0 R >>"
        ).encode()
        objects[content_id - 1] = b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(page_refs)}] /Count {len(pages)} >>".encode()

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def jpegs_to_pdf(images: list[bytes]) -> bytes:
    return pages_to_pdf(list(images))
