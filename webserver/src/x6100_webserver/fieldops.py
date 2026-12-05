"""The Field Operations app (views/fieldops.html), from OlivLoze's fork: the phone finds the places of Field Ops' lists
around it, on the radio's own map tiles, and goes there. It joins the app of apps.py, which imports it at its end.

The places are the GUI's (src/dialog_field.c): FIELD_DIR/refs.tsv, the programmes' lists x6100-field downloads
("P\tFR-0001\tName\t48.1\t2.3\t[alt]\t[...]"), and xota.tsv, our own (same lines, 'X'). refs.tsv holds the world, some
half a million lines: it is read once into a grid of half-degree cells, the byte offsets of the lines in each, and a
request reads only the lines of the cells it covers. A reference is activated when the GUI wrote its activation log,
FIELD_DIR/logs/YYYYMMDD-HHMM_<ref>.adi, '/' and ' ' as '_' (done_load there).
The map tiles are the ones Field Ops' map draws: FIELD_DIR/tiles/<z>/<x>/<y>.jpg, web mercator, levels 13, 15, 17.
SPDX-License-Identifier: LGPL-2.1-or-later"""

from array import array
import math
import os
import threading

import bottle

from . import settings
from .apps import api_error, app

CELL = 2                    # cells per degree
NEAR_KM_MAX = 100           # the farthest a "near" request looks
BOX_MAX = 3000              # places sent for one map view at most: the page groups them, a wider view asks again
TILE_LEVELS = (13, 15, 17)  # the levels tuiles_carte.py and the MAPS tile write

_lock = threading.Lock()
_index = {"stamp": None, "cells": {}, "building": False, "error": ""}


def _path(*names):
    return os.path.join(settings.FIELD_DIR, *names)


def _stamp(path):
    try:
        st = os.stat(path)
        return (st.st_mtime, st.st_size, st.st_ino)
    except OSError:
        return None


def _build(stamp):
    """The grid of refs.tsv: {(lat cell, lon cell): array of line offsets}; on a thread, it takes the radio seconds"""
    cells = {}
    err = ""
    try:
        with open(_path("refs.tsv"), "rb") as f:
            off = 0
            for line in f:
                p = line.split(b"\t", 5)
                if len(p) >= 5:
                    try:
                        key = (math.floor(float(p[3]) * CELL), math.floor(float(p[4]) * CELL))
                    except ValueError:
                        key = None
                    if key:
                        a = cells.get(key)
                        if a is None:
                            a = cells[key] = array("L")
                        a.append(off)
                off += len(line)
    except OSError as e:
        err = str(e)
    with _lock:
        _index.update(stamp=stamp, cells=cells, building=False, error=err)


def _ready():
    """True when the grid is that of the refs.tsv there now; else it is (re)built and False"""
    stamp = _stamp(_path("refs.tsv"))
    with _lock:
        if stamp is None:
            _index.update(stamp=None, cells={}, error="no refs.tsv")
            return True
        if _index["stamp"] == stamp:
            return True
        if not _index["building"]:
            _index["building"] = True
            threading.Thread(target=_build, args=(stamp,), daemon=True).start()
        return False


def _parse(raw):
    """A list line -> (prog, ref, name, lat, lon, alt), None when malformed"""
    p = raw.rstrip(b"\r\n").decode("utf-8", "replace").split("\t")
    if len(p) < 5 or len(p[0]) != 1:
        return None
    try:
        lat, lon = float(p[3]), float(p[4])
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    alt = p[5] if len(p) > 5 and p[5].strip().lstrip("-").isdigit() else ""
    return (p[0], p[1], p[2], lat, lon, alt)


_xota = {"stamp": None, "rows": []}


def _xota_rows():
    """xota.tsv, small: kept whole, read again when it changes"""
    stamp = _stamp(_path("xota.tsv"))
    if stamp != _xota["stamp"]:
        rows = []
        try:
            with open(_path("xota.tsv"), "rb") as f:
                rows = [r for r in (_parse(line) for line in f) if r]
        except OSError:
            pass
        _xota.update(stamp=stamp, rows=rows)
    return _xota["rows"]


def _done():
    """The references with an activation log, as their log names write them"""
    try:
        names = os.listdir(_path("logs"))
    except OSError:
        return set()
    out = set()
    for n in names:
        u, dot = n.find("_"), n.rfind(".")
        if u > 0 and dot > u + 1 and n.endswith(".adi"):
            out.add(n[u + 1:dot])
    return out


def _done_name(ref):
    return ref.replace("/", "_").replace(" ", "_")


def _in_box(s, w, n, e):
    """The places of refs.tsv and xota.tsv in the box, unsorted"""
    out = []
    with _lock:
        cells = _index["cells"]
        offs = []
        for cy in range(math.floor(s * CELL), math.floor(n * CELL) + 1):
            for cx in range(math.floor(w * CELL), math.floor(e * CELL) + 1):
                a = cells.get((cy, cx))
                if a:
                    offs.extend(a)
    if offs:
        offs.sort()
        with open(_path("refs.tsv"), "rb") as f:
            for off in offs:
                f.seek(off)
                r = _parse(f.readline())
                if r and s <= r[3] <= n and w <= r[4] <= e:
                    out.append(r)
    out.extend(r for r in _xota_rows() if s <= r[3] <= n and w <= r[4] <= e)
    return out


def _km(a, b, c, d):
    r = math.radians
    h = math.sin(r(c - a) / 2) ** 2 + math.cos(r(a)) * math.cos(r(c)) * math.sin(r(d - b) / 2) ** 2
    return 6371 * 2 * math.asin(min(1, math.sqrt(h)))


def _num(name, lo, hi, default=None):
    try:
        v = float(bottle.request.query.get(name, ""))
    except ValueError:
        if default is None:
            raise
        return default
    if not (lo <= v <= hi):
        raise ValueError(name)
    return v


def _row(r, done):
    return [r[0], r[1], r[2], round(r[3], 5), round(r[4], 5), r[5], 1 if _done_name(r[1]) in done else 0]


@app.route('/fieldops')
def fieldops():
    return bottle.template('fieldops')


@app.get('/api/fieldops/box')
def fieldops_box():
    """The places in a map view: ?s=&w=&n=&e= (degrees). {state: "ready"|"building", refs: [[prog, ref, name, lat,
    lon, alt, done]], more: true when there were more than BOX_MAX (the nearest to the middle are sent)}"""
    try:
        s, n = _num("s", -90, 90), _num("n", -90, 90)
        w, e = _num("w", -180, 180), _num("e", -180, 180)
    except ValueError:
        return api_error(400, "s, w, n, e: the view in degrees")
    if n < s or e < w or n - s > 4 or e - w > 6:
        return api_error(400, "The view is too wide: zoom in")
    if not _ready():
        return {"state": "building", "refs": [], "more": False}
    rows = _in_box(s, w, n, e)
    more = len(rows) > BOX_MAX
    if more:
        mlat, mlon = (s + n) / 2, (w + e) / 2
        rows.sort(key=lambda r: (r[3] - mlat) ** 2 + ((r[4] - mlon) * math.cos(math.radians(mlat))) ** 2)
        rows = rows[:BOX_MAX]
    done = _done()
    return {"state": "ready", "refs": [_row(r, done) for r in rows], "more": more, "error": _index["error"]}


@app.get('/api/fieldops/near')
def fieldops_near():
    """The places nearest a position: ?lat=&lon=[&km=20][&n=60][&prog=SP...]. {state, refs: [[..., km]] nearest
    first}"""
    try:
        lat, lon = _num("lat", -90, 90), _num("lon", -180, 180)
        km = _num("km", 0.1, NEAR_KM_MAX, 20)
        n = int(_num("n", 1, 500, 60))
    except ValueError:
        return api_error(400, "lat, lon: the position in degrees")
    progs = set(bottle.request.query.get("prog", ""))
    if not _ready():
        return {"state": "building", "refs": []}
    dlat = km / 110.574
    dlon = km / (111.320 * max(0.01, math.cos(math.radians(lat))))
    rows = []
    for r in _in_box(max(-90, lat - dlat), max(-180, lon - dlon), min(90, lat + dlat), min(180, lon + dlon)):
        if progs and r[0] not in progs:
            continue
        d = _km(lat, lon, r[3], r[4])
        if d <= km:
            rows.append((d, r))
    rows.sort(key=lambda x: x[0])
    done = _done()
    return {"state": "ready", "refs": [_row(r, done) + [round(d, 3)] for d, r in rows[:n]]}


@app.get('/api/fieldops/tiles')
def fieldops_tiles():
    """The levels of map tiles on the card: {levels: [13, 15, 17]}"""
    return {"levels": [z for z in TILE_LEVELS if os.path.isdir(_path("tiles", str(z)))]}


@app.get('/fieldops/tiles/<z:int>/<x:int>/<y:int>.jpg')
def fieldops_tile(z, x, y):
    if z not in TILE_LEVELS:
        return bottle.HTTPError(404, "No such level")
    r = bottle.static_file(f"{y}.jpg", root=_path("tiles", str(z), str(x)), mimetype="image/jpeg")
    if isinstance(r, bottle.HTTPResponse) and r.status_code == 200:
        r.set_header("Cache-Control", "max-age=604800")
    return r
