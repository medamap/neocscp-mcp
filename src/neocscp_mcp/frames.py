"""Small dependency-free PNG signatures for live mailbox observation."""
from __future__ import annotations

import hashlib
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path


class FrameError(RuntimeError):
    """Raised when a mailbox frame cannot be decoded safely."""


@dataclass(frozen=True)
class FrameSignature:
    width: int
    height: int
    sha256: str
    feature_hash: str

    def as_dict(self) -> dict[str, object]:
        return {
            "width": self.width,
            "height": self.height,
            "sha256": self.sha256,
            "feature_hash": self.feature_hash,
            "feature": "8x8 grayscale average hash",
        }


def _paeth(left: int, up: int, upper_left: int) -> int:
    estimate = left + up - upper_left
    left_distance = abs(estimate - left)
    up_distance = abs(estimate - up)
    diagonal_distance = abs(estimate - upper_left)
    if left_distance <= up_distance and left_distance <= diagonal_distance:
        return left
    if up_distance <= diagonal_distance:
        return up
    return upper_left


def signature_from_png(data: bytes) -> FrameSignature:
    """Return a stable pixel feature and file digest for a non-interlaced 8-bit PNG."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise FrameError("presented-frame artifact is not a PNG")

    pos = 8
    width = height = bit_depth = color_type = interlace = None
    palette: bytes | None = None
    compressed = bytearray()
    while pos + 12 <= len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4 : pos + 8]
        start = pos + 8
        end = start + length
        if end + 4 > len(data):
            raise FrameError("truncated PNG chunk")
        chunk = data[start:end]
        if kind == b"IHDR":
            if len(chunk) != 13:
                raise FrameError("invalid PNG IHDR")
            width, height, bit_depth, color_type, _compression, _filter, interlace = struct.unpack(
                ">IIBBBBB", chunk
            )
        elif kind == b"PLTE":
            palette = chunk
        elif kind == b"IDAT":
            compressed.extend(chunk)
        elif kind == b"IEND":
            break
        pos = end + 4

    if not width or not height or bit_depth != 8 or interlace != 0:
        raise FrameError("only non-interlaced 8-bit PNG frames are supported")
    if width * height > 16_000_000:
        raise FrameError("PNG frame exceeds the 16-megapixel safety limit")
    channels_by_type = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    channels = channels_by_type.get(color_type)
    if channels is None or (color_type == 3 and not palette):
        raise FrameError(f"unsupported PNG color type: {color_type}")

    row_bytes = width * channels
    try:
        raw = zlib.decompress(bytes(compressed))
    except zlib.error as exc:
        raise FrameError(f"invalid PNG image data: {exc}") from exc
    expected = height * (row_bytes + 1)
    if len(raw) != expected:
        raise FrameError("PNG scanline length does not match its dimensions")

    sums = [0] * 64
    counts = [0] * 64
    prior = bytearray(row_bytes)
    offset = 0
    for y in range(height):
        filter_type = raw[offset]
        offset += 1
        scan = bytearray(raw[offset : offset + row_bytes])
        offset += row_bytes
        if filter_type > 4:
            raise FrameError(f"unsupported PNG filter: {filter_type}")
        for i in range(row_bytes):
            left = scan[i - channels] if i >= channels else 0
            up = prior[i]
            upper_left = prior[i - channels] if i >= channels else 0
            if filter_type == 1:
                predictor = left
            elif filter_type == 2:
                predictor = up
            elif filter_type == 3:
                predictor = (left + up) // 2
            elif filter_type == 4:
                predictor = _paeth(left, up, upper_left)
            else:
                predictor = 0
            scan[i] = (scan[i] + predictor) & 0xFF

        cy = min(7, y * 8 // height)
        for x in range(width):
            base = x * channels
            if color_type == 0:
                gray = scan[base]
            elif color_type == 2:
                red, green, blue = scan[base : base + 3]
                gray = (299 * red + 587 * green + 114 * blue) // 1000
            elif color_type == 3:
                index = scan[base]
                palette_offset = index * 3
                if palette_offset + 2 >= len(palette or b""):
                    raise FrameError("PNG palette index is out of range")
                red, green, blue = palette[palette_offset : palette_offset + 3]
                gray = (299 * red + 587 * green + 114 * blue) // 1000
            elif color_type == 4:
                gray, alpha = scan[base : base + 2]
                gray = (gray * alpha + 255 * (255 - alpha)) // 255
            else:  # RGBA
                red, green, blue, alpha = scan[base : base + 4]
                gray = (299 * red + 587 * green + 114 * blue) // 1000
                gray = (gray * alpha + 255 * (255 - alpha)) // 255
            cx = min(7, x * 8 // width)
            cell = cy * 8 + cx
            sums[cell] += gray
            counts[cell] += 1
        prior = scan

    averages = [sums[i] / counts[i] if counts[i] else 0.0 for i in range(64)]
    mean = sum(averages) / 64
    bits = 0
    for value in averages:
        bits = (bits << 1) | int(value >= mean)
    return FrameSignature(
        width=width,
        height=height,
        sha256=hashlib.sha256(data).hexdigest(),
        feature_hash=f"{bits:016x}",
    )


def signature_from_path(path: str | Path) -> FrameSignature:
    try:
        return signature_from_png(Path(path).read_bytes())
    except OSError as exc:
        raise FrameError(f"unable to read presented-frame PNG: {exc}") from exc


def feature_distance(left: str, right: str) -> int:
    """Hamming distance between two 64-bit average-hash features."""
    try:
        a, b = int(left, 16), int(right, 16)
    except (TypeError, ValueError) as exc:
        raise FrameError("feature hashes must be hexadecimal strings") from exc
    if not (0 <= a < 1 << 64 and 0 <= b < 1 << 64):
        raise FrameError("feature hashes must fit in 64 bits")
    return (a ^ b).bit_count()
