# SPDX-License-Identifier: GPL-3.0-or-later
"""Small Mapbox Vector Tile (protobuf) decoder: layers -> features.

Each feature: (geom_type, props, parts). geom_type 1=point 2=line 3=polygon;
parts is a list of coordinate lists [(x, y), ...] in tile extent units.
Property names are normalised: an older Protomaps schema's "pmap:kind" and
"pmap:kind_detail" become "kind" and "kind_detail".
"""
import struct

try:
    import numpy as np
except ImportError:          # pure-Python fallback
    np = None

POINT, LINE, POLYGON = 1, 2, 3


def _varint(b, p):
    r = s = 0
    while True:
        c = b[p]
        p += 1
        r |= (c & 0x7F) << s
        if c < 0x80:
            return r, p
        s += 7


def _fields(b, start=0, end=None):
    """Yield (field_number, wire_type, value_or_slice) for a message."""
    p = start
    end = len(b) if end is None else end
    while p < end:
        key, p = _varint(b, p)
        f, wt = key >> 3, key & 7
        if wt == 0:
            v, p = _varint(b, p)
            yield f, 0, v
        elif wt == 2:
            n, p = _varint(b, p)
            yield f, 2, (p, p + n)
            p += n
        elif wt == 1:
            yield f, 1, b[p:p + 8]
            p += 8
        elif wt == 5:
            yield f, 5, b[p:p + 4]
            p += 4
        else:
            raise ValueError("bad wire type %d" % wt)


class _Varints:
    """Every varint in the buffer decoded at once with numpy.

    Packed fields (tags, geometry) always start right after a length varint
    whose last byte is < 0x80, so splitting the whole buffer at bytes < 0x80
    gives exactly their varints; a packed range [s, e) is then a slice of
    groups gid[s] .. gid[e-1]."""

    def __init__(self, data):
        a = np.frombuffer(data, np.uint8)
        term = a < 0x80
        ends = np.flatnonzero(term)
        starts = np.empty_like(ends)
        starts[0:1] = 0
        starts[1:] = ends[:-1] + 1
        gid = np.empty(len(a), np.int64)
        gid[:] = np.cumsum(term) - term          # group index of each byte
        pos = np.arange(len(a)) - starts[np.minimum(gid, len(starts) - 1)] if len(starts) else 0
        shift = (np.minimum(pos, 9) * 7).astype(np.uint64)
        contrib = (a & 0x7F).astype(np.uint64) << shift
        self.values = np.add.reduceat(contrib, starts) if len(starts) else np.zeros(0, np.uint64)
        self.values = self.values.astype(np.int64).tolist()
        self.gid = gid.tolist()
        self.ends = ends.tolist()

    def packed(self, s, e):
        if e <= s:
            return []
        gid = self.gid
        return self.values[gid[s]:gid[e - 1] + 1]

    def feature(self, s, e):
        """(tags, type, geometry range) of a Feature message. Its payloads are
        packed varints, so every field starts on a varint boundary."""
        gid, vals, ends = self.gid, self.values, self.ends
        tags, gtype, geom = (), 0, None
        p = s
        while p < e:
            g = gid[p]
            key = vals[g]
            p = ends[g] + 1
            f, wt = key >> 3, key & 7
            g = gid[p]
            v = vals[g]
            p = ends[g] + 1
            if wt == 2:
                if f == 2:
                    tags = vals[g + 1:gid[p + v - 1] + 1] if v else []
                elif f == 4:
                    geom = (p, p + v)
                p += v
            elif wt == 0:
                if f == 3:
                    gtype = v
            else:
                raise ValueError("unexpected wire type in feature")
        return tags, gtype, geom


def _packed(b, s, e):
    out = []
    p = s
    while p < e:
        v, p = _varint(b, p)
        out.append(v)
    return out


def _value(b, s, e):
    for f, wt, v in _fields(b, s, e):
        if f == 1:
            return bytes(b[v[0]:v[1]]).decode("utf-8", "replace")
        if f == 2:
            return struct.unpack("<f", v)[0]
        if f == 3:
            return struct.unpack("<d", v)[0]
        if f in (4, 5):
            return v
        if f == 6:
            return (v >> 1) ^ -(v & 1)
        if f == 7:
            return bool(v)
    return None


def _geometry(cmds, gtype):
    parts = []
    cur = None
    x = y = 0
    i, n = 0, len(cmds)
    while i < n:
        ci = cmds[i]
        i += 1
        cid, cnt = ci & 7, ci >> 3
        if cid == 1:                     # MoveTo
            for _ in range(cnt):
                dx, dy = cmds[i], cmds[i + 1]
                i += 2
                x += (dx >> 1) ^ -(dx & 1)
                y += (dy >> 1) ^ -(dy & 1)
                if gtype == POINT:
                    parts.append([(x, y)])
                else:
                    cur = [(x, y)]
                    parts.append(cur)
        elif cid == 2:                   # LineTo
            app = cur.append
            for _ in range(cnt):
                dx, dy = cmds[i], cmds[i + 1]
                i += 2
                x += (dx >> 1) ^ -(dx & 1)
                y += (dy >> 1) ^ -(dy & 1)
                app((x, y))
        elif cid == 7:                   # ClosePath
            if cur:
                cur.append(cur[0])
    return parts


_RENAME = {"pmap:kind": "kind", "pmap:kind_detail": "kind_detail",
           "pmap:min_zoom": "min_zoom", "pmap:min_admin_level": "min_admin_level"}


def decode(data, want=None, want_geometry=True):
    """-> {layer_name: (extent, [(type, props, parts), ...])}"""
    b = memoryview(data)
    vi = _Varints(data) if np is not None and len(data) else None
    packed = vi.packed if vi is not None else (lambda s, e: _packed(b, s, e))
    out = {}
    for f, wt, v in _fields(b):
        if f != 3 or wt != 2:
            continue
        ls, le = v
        name = None
        extent = 4096
        keys, vals, feats = [], [], []
        for lf, lwt, lv in _fields(b, ls, le):
            if lf == 1:
                name = bytes(b[lv[0]:lv[1]]).decode()
                if want is not None and name not in want:
                    break
            elif lf == 2:
                feats.append(lv)
            elif lf == 3:
                k = bytes(b[lv[0]:lv[1]]).decode()
                keys.append(_RENAME.get(k, k))
            elif lf == 4:
                vals.append(_value(b, *lv))
            elif lf == 5:
                extent = lv
        else:
            if name is None:
                continue
            features = []
            for fs, fe in feats:
                if vi is not None:
                    tags, gtype, geom = vi.feature(fs, fe)
                else:
                    tags, gtype, geom = (), 0, None
                    for ff, fwt, fv in _fields(b, fs, fe):
                        if ff == 2:
                            tags = packed(*fv)
                        elif ff == 3:
                            gtype = fv
                        elif ff == 4:
                            geom = fv
                props = {keys[tags[j]]: vals[tags[j + 1]] for j in range(0, len(tags) - 1, 2)}
                parts = _geometry(packed(*geom), gtype) if (geom and want_geometry) else []
                features.append((gtype, props, parts))
            out[name] = (extent, features)
    return out
