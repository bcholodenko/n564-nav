# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal reader for local PMTiles v3 archives (https://github.com/protomaps/PMTiles)."""
import gzip
import json
import mmap
import struct
import zlib
from bisect import bisect_right
from collections import OrderedDict

COMP_NONE, COMP_GZIP = 1, 2
TYPE_MVT, TYPE_PNG, TYPE_JPEG, TYPE_WEBP = 1, 2, 3, 4


def zxy_to_tileid(z, x, y):
    if z > 31:
        raise ValueError("zoom too large")
    acc = ((1 << (2 * z)) - 1) // 3
    n = 1 << z
    d = 0
    s = n >> 1
    while s > 0:
        rx = 1 if x & s else 0
        ry = 1 if y & s else 0
        d += s * s * ((3 * rx) ^ ry)
        if ry == 0:
            if rx == 1:
                x = n - 1 - x
                y = n - 1 - y
            x, y = y, x
        s >>= 1
    return acc + d


def _varint(buf, pos):
    result = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if b < 0x80:
            return result, pos
        shift += 7


def _decompress(data, comp):
    if comp == COMP_GZIP:
        return zlib.decompress(data, 16 + zlib.MAX_WBITS)
    if comp in (0, COMP_NONE):
        return data
    raise ValueError("unsupported compression %d" % comp)


def decode_directory(data):
    n, p = _varint(data, 0)
    ids, runs, lens, offs = [], [], [], []
    last = 0
    for _ in range(n):
        v, p = _varint(data, p)
        last += v
        ids.append(last)
    for _ in range(n):
        v, p = _varint(data, p)
        runs.append(v)
    for _ in range(n):
        v, p = _varint(data, p)
        lens.append(v)
    for i in range(n):
        v, p = _varint(data, p)
        if v == 0 and i > 0:
            offs.append(offs[i - 1] + lens[i - 1])
        else:
            offs.append(v - 1)
    return ids, runs, lens, offs


class PMTiles:
    def __init__(self, path):
        self.path = path
        self.f = open(path, "rb")
        self.mm = mmap.mmap(self.f.fileno(), 0, access=mmap.ACCESS_READ)
        h = self.mm[:127]
        if h[:7] != b"PMTiles" or h[7] != 3:
            raise ValueError("%s is not a PMTiles v3 archive" % path)
        (self.root_off, self.root_len, self.meta_off, self.meta_len,
         self.leaf_off, self.leaf_len, self.data_off, self.data_len) = struct.unpack_from("<8Q", h, 8)
        self.int_comp, self.tile_comp, self.tile_type = h[97], h[98], h[99]
        self.minzoom, self.maxzoom = h[100], h[101]
        mnlon, mnlat, mxlon, mxlat = struct.unpack_from("<4i", h, 102)
        self.bounds = (mnlon / 1e7, mnlat / 1e7, mxlon / 1e7, mxlat / 1e7)
        self._dirs = OrderedDict()
        self.root = self._dir(self.root_off, self.root_len)
        try:
            self.metadata = json.loads(_decompress(
                self.mm[self.meta_off:self.meta_off + self.meta_len], self.int_comp) or b"{}")
        except ValueError:
            self.metadata = {}

    def _dir(self, off, length):
        key = (off, length)
        d = self._dirs.get(key)
        if d is None:
            d = decode_directory(_decompress(self.mm[off:off + length], self.int_comp))
            self._dirs[key] = d
            if len(self._dirs) > 64:
                self._dirs.popitem(last=False)
        return d

    def get(self, z, x, y):
        """Decompressed tile bytes, or None."""
        tid = zxy_to_tileid(z, x, y)
        ids, runs, lens, offs = self.root
        for _ in range(4):           # root + up to 3 leaf levels
            i = bisect_right(ids, tid) - 1
            if i < 0:
                return None
            if runs[i] == 0:         # leaf directory
                ids, runs, lens, offs = self._dir(self.leaf_off + offs[i], lens[i])
                continue
            if tid - ids[i] >= runs[i]:
                return None
            start = self.data_off + offs[i]
            return _decompress(self.mm[start:start + lens[i]], self.tile_comp)
        return None

    def close(self):
        self.mm.close()
        self.f.close()
