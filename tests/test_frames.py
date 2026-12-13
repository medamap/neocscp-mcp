import struct
import zlib

from neocscp_mcp.frames import feature_distance, signature_from_png


def make_rgb_png(width: int, height: int, pixels: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    rows = b"".join(b"\x00" + pixels[y * width * 3 : (y + 1) * width * 3] for y in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def test_png_signature_is_deterministic_and_reports_dimensions() -> None:
    pixels = bytes([0, 0, 0] * 32 + [255, 255, 255] * 32)
    png = make_rgb_png(8, 8, pixels)

    first = signature_from_png(png)
    second = signature_from_png(png)

    assert first == second
    assert first.width == 8
    assert first.height == 8
    assert len(first.sha256) == 64
    assert len(first.feature_hash) == 16
    assert first.as_dict()["feature"] == "8x8 grayscale average hash"


def test_feature_distance_counts_changed_bits() -> None:
    assert feature_distance("0000000000000000", "0000000000000000") == 0
    assert feature_distance("0000000000000000", "ffffffffffffffff") == 64
