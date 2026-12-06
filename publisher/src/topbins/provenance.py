"""AI-disclosure extraction and camera tag policy.

Content Credentials (C2PA) cannot survive sanitization: their hard binding
covers every byte except the manifest, and we must remove GPS, serial numbers
and keywords. We therefore read the declared IPTC digital source type, keep
only a closed vocabulary of it, and republish it as first-party metadata. The
manifest signature is NOT verified; this is a disclosure aid, not proof.
"""

import re
from typing import Literal

type AiDisclosure = Literal["ai-edited", "ai-generated"]

VOCABULARY = "http://cv.iptc.org/newscodes/digitalsourcetype/"
_KNOWN: dict[str, AiDisclosure] = {
    f"{VOCABULARY}trainedAlgorithmicMedia": "ai-generated",
    f"{VOCABULARY}compositeWithTrainedAlgorithmicMedia": "ai-edited",
}
DIGITAL_SOURCE_TYPE: dict[AiDisclosure, str] = {
    "ai-generated": f"{VOCABULARY}trainedAlgorithmicMedia",
    "ai-edited": f"{VOCABULARY}compositeWithTrainedAlgorithmicMedia",
}


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return re.split(r",\s*", value)
    if isinstance(value, list):
        return [item for entry in value for item in _strings(entry)]
    return []


def classify(*values: object) -> AiDisclosure | None:
    """Map raw DigitalSourceType declarations (C2PA actions and XMP)."""
    found = {_KNOWN.get(v.strip()) for value in values for v in _strings(value)}
    if "ai-generated" in found:
        return "ai-generated"
    return "ai-edited" if "ai-edited" in found else None


def has_jumbf_segment(jpeg: bytes) -> bool:
    """True if the JPEG has an APP11 "JP" (JUMBF/C2PA) segment.

    Structural on purpose: approved rights text may legitimately contain
    "c2pa" or "jumb".
    """
    offset = 2
    while offset + 4 <= len(jpeg) and jpeg[offset] == 0xFF:
        marker = jpeg[offset + 1]
        if marker in (0xDA, 0xD9):
            return False
        length = (jpeg[offset + 2] << 8) | jpeg[offset + 3]
        if marker == 0xEB and jpeg[offset + 4 : offset + 6] == b"JP":
            return True
        offset += 2 + length
    return False


# Camera/exposure fields that pass through to downloads and are shown in the
# viewer's camera details (src/camera.ts). Serial numbers (body, lens,
# internal), owner names, GPS, thumbnails and maker notes are deliberately absent.
CAMERA_TAGS: tuple[str, ...] = (
    "IFD0:Make",
    "IFD0:Model",
    "ExifIFD:LensMake",
    "ExifIFD:LensModel",
    "ExifIFD:LensInfo",
    "ExifIFD:FocalLength",
    "ExifIFD:FocalLengthIn35mmFormat",
    "ExifIFD:FNumber",
    "ExifIFD:ExposureTime",
    "ExifIFD:ISO",
    "ExifIFD:ExposureProgram",
    "ExifIFD:ExposureCompensation",
    "ExifIFD:ExposureMode",
    "ExifIFD:MeteringMode",
    "ExifIFD:Flash",
    "ExifIFD:WhiteBalance",
)
