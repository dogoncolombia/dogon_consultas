from io import BytesIO

from PIL import Image


MAX_DOCUMENT_BYTES = 5 * 1024 * 1024


def read_document(upload):
    if not upload or not upload.filename:
        return None

    data = upload.stream.read(MAX_DOCUMENT_BYTES + 1)
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError("El adjunto debe pesar máximo 5 MB.")
    if data.startswith(b"%PDF-") and data.rstrip().endswith(b"%%EOF"):
        return data, "pdf"

    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG")) as image:
            if image.width * image.height > 30_000_000:
                raise ValueError
            extension = "jpg" if image.format == "JPEG" else "png"
            image.verify()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise ValueError("Adjunta un archivo PDF, JPG o PNG válido.") from None

    return data, extension
