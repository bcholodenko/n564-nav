# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal EXIF writer: camera info, capture time and a GPS block.

build(...) returns the bytes for Pillow's `exif=` save option
("Exif\\0\\0" + a little-endian TIFF structure with IFD0, Exif and GPS IFDs).
"""
import struct
import time

BYTE, ASCII, SHORT, LONG, RATIONAL = 1, 2, 3, 4, 5
_SIZE = {BYTE: 1, ASCII: 1, SHORT: 2, LONG: 4, RATIONAL: 8, 7: 1}


def _ascii(s):
    return (ASCII, s.encode("ascii", "replace") + b"\0")


def _rat(vals, den=10000):
    out = b""
    for v in vals:
        out += struct.pack("<II", int(round(abs(v) * den)), den)
    return out


def _entry(tag, typ, data, count=None):
    if count is None:
        count = len(data) // _SIZE[typ]
    return (tag, typ, count, data)


def _ifd(entries, offset, next_ifd=0):
    """Serialise one IFD placed at `offset`; long values follow it."""
    entries = sorted(entries)
    n = len(entries)
    data_off = offset + 2 + 12 * n + 4
    head = struct.pack("<H", n)
    blob = b""
    for tag, typ, count, data in entries:
        if len(data) <= 4:
            head += struct.pack("<HHI", tag, typ, count) + data.ljust(4, b"\0")
        else:
            head += struct.pack("<HHII", tag, typ, count, data_off + len(blob))
            blob += data
            if len(blob) % 2:
                blob += b"\0"
    head += struct.pack("<I", next_ifd)
    return head + blob


def _size(entries):
    return len(_ifd(entries, 0))


def _dms(v):
    v = abs(v)
    d = int(v)
    m = int((v - d) * 60)
    s = (v - d - m / 60.0) * 3600
    return d, m, s


def build(lat=None, lon=None, alt=None, t=None, track=None, hacc=None,
          make="MiTAC", model="N564", software="n564-nav"):
    t = time.time() if t is None else t
    lt = time.localtime(t)
    local = time.strftime("%Y:%m:%d %H:%M:%S", lt)
    off = lt.tm_gmtoff
    tz = "%s%02d:%02d" % ("+" if off >= 0 else "-", abs(off) // 3600, abs(off) // 60 % 60)

    exif_ifd = [
        _entry(0x9000, 7, b"0232"),                         # ExifVersion (UNDEFINED)
        _entry(0x9003, ASCII, _ascii(local)[1]),            # DateTimeOriginal
        _entry(0x9004, ASCII, _ascii(local)[1]),            # DateTimeDigitized
        _entry(0x9010, ASCII, _ascii(tz)[1]),               # OffsetTime
        _entry(0x9011, ASCII, _ascii(tz)[1]),               # OffsetTimeOriginal
    ]
    gps = None
    if lat is not None and lon is not None:
        ut = time.gmtime(t)
        gps = [
            _entry(0x0000, BYTE, bytes([2, 3, 0, 0])),
            _entry(0x0001, ASCII, b"N\0" if lat >= 0 else b"S\0"),
            _entry(0x0002, RATIONAL, _rat(_dms(lat))),
            _entry(0x0003, ASCII, b"E\0" if lon >= 0 else b"W\0"),
            _entry(0x0004, RATIONAL, _rat(_dms(lon))),
            _entry(0x0007, RATIONAL, _rat((ut.tm_hour, ut.tm_min, ut.tm_sec), 1)),
            _entry(0x0012, ASCII, b"WGS-84\0"),
            _entry(0x001D, ASCII, time.strftime("%Y:%m:%d", ut).encode() + b"\0"),
        ]
        if alt is not None:
            gps += [_entry(0x0005, BYTE, bytes([0 if alt >= 0 else 1])),
                    _entry(0x0006, RATIONAL, _rat([alt], 100))]
        if track is not None:
            gps += [_entry(0x000E, ASCII, b"T\0"),
                    _entry(0x000F, RATIONAL, _rat([track % 360], 100))]
        if hacc is not None:
            gps.append(_entry(0x001F, RATIONAL, _rat([hacc], 100)))

    def ifd0(exif_ptr, gps_ptr):
        e = [_entry(0x010F, ASCII, _ascii(make)[1]),
             _entry(0x0110, ASCII, _ascii(model)[1]),
             _entry(0x0112, SHORT, struct.pack("<H", 1)),
             _entry(0x0131, ASCII, _ascii(software)[1]),
             _entry(0x0132, ASCII, _ascii(local)[1]),
             _entry(0x8769, LONG, struct.pack("<I", exif_ptr))]
        if gps is not None:
            e.append(_entry(0x8825, LONG, struct.pack("<I", gps_ptr)))
        return e

    o0 = 8
    oe = o0 + _size(ifd0(0, 0))
    og = oe + _size(exif_ifd)
    tiff = b"II*\0" + struct.pack("<I", o0)
    tiff += _ifd(ifd0(oe, og), o0)
    tiff += _ifd(exif_ifd, oe)
    if gps is not None:
        tiff += _ifd(gps, og)
    return b"Exif\0\0" + tiff
