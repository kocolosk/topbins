import json
import struct
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from conftest import BASIC_MANIFEST, StubServer, exiftool_json, make_jpeg, tool

from topbins.cli import main
from topbins.provenance import classify, has_jumbf_segment

IPTC = "http://cv.iptc.org/newscodes/digitalsourcetype/"


def jumbf(source_type: str) -> bytes:
    """A minimal synthetic C2PA manifest: one c2pa.actions assertion declaring
    a digital source type. Not signed; the importer only reads the declaration.
    """

    def box(kind: str, *parts: bytes) -> bytes:
        body = b"".join(parts)
        return struct.pack(">I", 8 + len(body)) + kind.encode() + body

    def jumd(kind: str, label: str) -> bytes:
        uuid_tail = bytes.fromhex("00110010800000aa00389b71")
        return box("jumd", kind.encode() + uuid_tail, b"\x03", f"{label}\0".encode())

    def text(value: str) -> bytes:
        data = value.encode()
        head = bytes([0x60 + len(data)]) if len(data) < 24 else bytes([0x78, len(data)])
        return head + data

    cbor = (
        b"\xa1" + text("actions") + b"\x81\xa2" + text("action")
        + text("c2pa.edited") + text("digitalSourceType") + text(source_type)
    )  # fmt: skip
    actions = box("jumb", jumd("cbor", "c2pa.actions.v2"), box("cbor", cbor))
    assertions = box("jumb", jumd("c2as", "c2pa.assertions"), actions)
    manifest = box("jumb", jumd("c2ma", "urn:c2pa:synthetic"), assertions)
    payload = b"JP\x02\x11" + struct.pack(">I", 1)
    payload += box("jumb", jumd("c2pa", "c2pa"), manifest)
    return b"\xff\xeb" + struct.pack(">H", len(payload) + 2) + payload


def test_maps_only_known_iptc_source_types() -> None:
    assert classify(f"{IPTC}compositeWithTrainedAlgorithmicMedia") == "ai-edited"
    assert classify([f"{IPTC}trainedAlgorithmicMedia", "x"]) == "ai-generated"
    assert (
        classify(
            f"{IPTC}compositeWithTrainedAlgorithmicMedia, {IPTC}trainedAlgorithmicMedia"
        )
        == "ai-generated"
    )
    assert classify(f"{IPTC}digitalCapture") is None
    assert classify("<script>alert(1)</script>", None, 3, []) is None


def test_finds_jumbf_structurally_not_by_text() -> None:
    plain = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xda"
    assert not has_jumbf_segment(plain)
    assert has_jumbf_segment(plain[:2] + jumbf("x") + plain[2:])
    assert not has_jumbf_segment(b"\xff\xd8\xff\xfe\x00\x0ajumb c2pa\xff\xda")


@dataclass
class Imported:
    stderr: str
    bytes: bytes
    payload: dict
    metadata: str


@pytest.fixture
def import_photo(
    tmp_path: Path,
    server: StubServer,
    token: str,
    capsys: pytest.CaptureFixture[str],
) -> Callable[..., Imported]:
    count = [0]

    def run(prepare: Callable[[Path], None], defaults: str = "") -> Imported:
        count[0] += 1
        folder = tmp_path / f"import-{count[0]}"
        folder.mkdir()
        source = folder / "photo.jpg"
        make_jpeg(source)
        prepare(source)
        (folder / "match.toml").write_text(
            BASIC_MANIFEST + defaults + '\n[[files]]\nfile = "photo.jpg"\n'
        )
        server.requests.clear()
        capsys.readouterr()
        assert main(["import", str(folder), "--endpoint", server.url]) == 0
        [asset] = server.find("PUT", "/assets/")
        [album] = server.find("PUT", "/albums/")
        uploaded = tmp_path / f"uploaded-{count[0]}.jpg"
        uploaded.write_bytes(asset.body)
        return Imported(
            capsys.readouterr().err, asset.body, album.json(), exiftool_json(uploaded)
        )

    return run


def test_strips_content_credentials_but_records_the_ai_disclosure(
    import_photo: Callable[..., Imported],
) -> None:
    def splice(source: Path) -> None:
        jpeg = source.read_bytes()
        marker = jumbf(f"{IPTC}compositeWithTrainedAlgorithmicMedia")
        source.write_bytes(jpeg[:2] + marker + jpeg[2:])

    result = import_photo(splice)
    assert "Content Credentials removed" in result.stderr
    assert result.payload["media"][0]["aiDisclosure"] == "ai-edited"
    assert b"c2pa" not in result.bytes
    assert b"jumb" not in result.bytes
    assert f"{IPTC}compositeWithTrainedAlgorithmicMedia" in result.metadata


def test_records_a_plain_xmp_declaration_and_nothing_for_ordinary_photos(
    import_photo: Callable[..., Imported],
) -> None:
    declared = import_photo(
        lambda source: tool(
            "exiftool",
            "-overwrite_original",
            f"-XMP-iptcExt:DigitalSourceType={IPTC}trainedAlgorithmicMedia",
            str(source),
        )
    )
    assert declared.payload["media"][0]["aiDisclosure"] == "ai-generated"
    assert f"{IPTC}trainedAlgorithmicMedia" in declared.metadata
    plain = import_photo(lambda _: None)
    assert plain.payload["media"][0]["aiDisclosure"] is None
    assert "DigitalSourceType" not in plain.metadata


def test_does_not_mistake_approved_rights_text_for_leftover_credentials(
    import_photo: Callable[..., Imported],
) -> None:
    result = import_photo(
        lambda _: None,
        '\n[defaults]\ncredit = "jumbo c2pa studio"\n'
        'rights_url = "https://example.test/c2pa-license"\n',
    )
    item = result.payload["media"][0]
    assert item["credit"] == "jumbo c2pa studio"
    assert item["rightsUrl"] == "https://example.test/c2pa-license"
    assert item["aiDisclosure"] is None


def test_passes_camera_and_exposure_details_through_but_never_serial_numbers(
    import_photo: Callable[..., Imported],
) -> None:
    result = import_photo(
        lambda source: tool(
            "exiftool",
            "-overwrite_original",
            "-Make=SyntheticCam",
            "-Model=Synthetic X1",
            "-LensModel=Synthetic 100mm f/2",
            "-FNumber=2.8",
            "-ExposureTime=0.001",
            "-ISO=800",
            "-FocalLength=100",
            "-SerialNumber=SYNTH-BODY-123",
            "-LensSerialNumber=SYNTH-LENS-456",
            "-OwnerName=Synthetic Owner",
            "-GPSLatitude=10",
            "-GPSLatitudeRef=N",
            str(source),
        )
    )
    assert "SyntheticCam" in result.metadata
    assert "Synthetic 100mm f/2" in result.metadata
    assert '"ExifIFD:ISO": 800' in result.metadata
    for secret in ("SYNTH-BODY", "SYNTH-LENS", "Synthetic Owner", "GPS"):
        assert secret not in result.metadata
    camera = result.payload["media"][0]["privateMetadata"]["camera"]
    assert (camera["Make"], camera["Model"], camera["ISO"]) == (
        "SyntheticCam",
        "Synthetic X1",
        800,
    )
    assert "SYNTH-" not in json.dumps(result.payload)
