"""
toll_lib.py  —  Shared utilities for the toll-plaza pipeline.

Centralises the helpers that MUST behave identically across every step so the
pipeline is deterministic and merges are consistent:

  - normalize_plaza_code() : canonical 6-digit NPCI geocode (zero-padded)
  - normalise() / normalise_compact() : name matching keys
  - norm_state() : canonical state name
  - haversine_m() : distance in METRES (the 10 m merge rule works in metres)

These mirror the logic that previously lived inside toll_master_unified.py and
name_normalise.py; new/refactored scripts should import from here rather than
re-defining their own copies (this was discrepancy D1 in the rebuild plan).
"""

import re
import math

try:
    import pandas as pd
    def _isna(x):
        return pd.isna(x)
except Exception:                      # pandas-free contexts (e.g. light tests)
    def _isna(x):
        return x is None


# ──────────────────────────────────────────────────────────────────────────────
# Plaza code (NPCI geocode)
# ──────────────────────────────────────────────────────────────────────────────

def normalize_plaza_code(raw):
    """
    Canonicalise an NPCI plaza geocode to a zero-padded 6-digit string.

    Handles the quirks seen across sources:
      - FASTag Excel prefixes a non-breaking space  ('\\xa0350104')
      - IndusInd / KVB carry 4- or 5-digit codes    ('2001' -> '002001')
      - stray '.0' float artefacts from Excel        ('350104.0')

    Returns None when there is no usable numeric code.
    """
    if _isna(raw):
        return None
    s = re.sub(r'\.0+$', '', str(raw).strip())   # drop Excel float artefact '350104.0'
    digits = re.sub(r'\D', '', s)                 # drop \xa0, spaces, etc.
    if not digits:
        return None
    if len(digits) > 6:
        # 7+ digit codes are kept as-is (rare; whitelisted variants) but a
        # trailing Excel '0' from a '.0' float is stripped above already.
        return digits
    return digits.zfill(6)


# ──────────────────────────────────────────────────────────────────────────────
# Name normalisation  (matching keys, NOT display names)
# ──────────────────────────────────────────────────────────────────────────────

_STRIP_WORDS = re.compile(
    r'\b(toll|plaza|fee|tollplaza|feeplaza|check\s*post|checkpost|barrier|'
    r'naka|phata|junction|jn|bye\s*pass|bypass|expy|expressway|highway|'
    r'hwy|road|rd|national|nh|km|close\s*loop|closed\s*loop|open\s*loop|'
    r'entry|exit|main|ramp|lane|terminal|border|octroi|naaka|naala|'
    r'integrated|post|complex|interchange|tollgate|tax)(?![a-zA-Z])',
    re.IGNORECASE
)

_COMPACT_SUFFIX = re.compile(
    r'(tollplaza|feeplaza|tollgate|checkpost|toll|plaza|fee|naka|phata|'
    r'bypass|expressway|highway|hwy|road|rd|naala|naaka)+$',
    re.IGNORECASE
)


def _split_camel(s):
    s = re.sub(r'([a-z])([A-Z])', r'\1 \2', s)
    return re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1 \2', s)


def normalise(name):
    """Canonical name matching key: upper-cased, parentheticals & stop-words
    stripped, non-alphanumerics collapsed to single spaces."""
    if _isna(name):
        return ""
    s = _split_camel(str(name)).upper()
    s = re.sub(r'\(.*?\)', ' ', s)
    s = _STRIP_WORDS.sub(' ', s)
    s = re.sub(r'[^A-Z0-9\s]', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


def normalise_compact(name):
    """Space-free fallback key; strips trailing concatenated stop-word suffixes
    (e.g. 'ARJUNALLITOLLPLAZA' -> 'ARJUNALLI'). Useful for Internal names that
    omit spaces."""
    n = normalise(name).replace(' ', '')
    return _COMPACT_SUFFIX.sub('', n).strip()


# ──────────────────────────────────────────────────────────────────────────────
# State normalisation
# ──────────────────────────────────────────────────────────────────────────────

_STATE_ALIAS = {
    'J&K': 'JAMMU AND KASHMIR', 'J & K': 'JAMMU AND KASHMIR', 'JK': 'JAMMU AND KASHMIR',
    'JAMMU & KASHMIR': 'JAMMU AND KASHMIR', 'JAMMU': 'JAMMU AND KASHMIR',
    'UP': 'UTTAR PRADESH', 'HP': 'HIMACHAL PRADESH', 'MP': 'MADHYA PRADESH',
    'AP': 'ANDHRA PRADESH', 'TS': 'TELANGANA', 'KA': 'KARNATAKA', 'KN': 'KARNATAKA',
    'TN': 'TAMIL NADU', 'MH': 'MAHARASHTRA', 'GJ': 'GUJARAT', 'RJ': 'RAJASTHAN',
    'HR': 'HARYANA', 'PB': 'PUNJAB', 'WB': 'WEST BENGAL', 'OR': 'ODISHA', 'OD': 'ODISHA',
    'ORISSA': 'ODISHA', 'BR': 'BIHAR', 'JH': 'JHARKHAND', 'CG': 'CHHATTISGARH',
    'AS': 'ASSAM', 'NL': 'NAGALAND', 'MN': 'MANIPUR', 'ML': 'MEGHALAYA', 'TR': 'TRIPURA',
    'MZ': 'MIZORAM', 'SK': 'SIKKIM', 'AR': 'ARUNACHAL PRADESH', 'GA': 'GOA', 'KL': 'KERALA',
    'DL': 'DELHI', 'CH': 'CHANDIGARH', 'PY': 'PUDUCHERRY', 'PONDICHERRY': 'PUDUCHERRY',
    'UTTARANCHAL': 'UTTARAKHAND', 'UK': 'UTTARAKHAND',
    'AN': 'ANDAMAN AND NICOBAR ISLANDS', 'DD': 'DAMAN AND DIU',
    'DN': 'DADRA AND NAGAR HAVELI', 'LD': 'LAKSHADWEEP',
}


def norm_state(s):
    if _isna(s) or not str(s).strip():
        return None
    v = str(s).upper().strip()
    return _STATE_ALIAS.get(v, v)


# ──────────────────────────────────────────────────────────────────────────────
# Geo
# ──────────────────────────────────────────────────────────────────────────────

def haversine_m(lat1, lon1, lat2, lon2):
    """Great-circle distance in METRES (the 10 m merge ceiling works in metres)."""
    R = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


# India bounding box (for coordinate-quality validation, test G4)
INDIA_BBOX = {"lat_min": 6.0, "lat_max": 38.0, "lng_min": 68.0, "lng_max": 98.0}


def in_india(lat, lng):
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return False
    b = INDIA_BBOX
    return b["lat_min"] <= lat <= b["lat_max"] and b["lng_min"] <= lng <= b["lng_max"]


# ── Stable dlv_id identity key ────────────────────────────────────────────────
# Tiered, so a plaza keeps the same id across runs / data additions:
#   1. code:<plaza_code>            — 6-digit NPCI geocode (most stable)
#   2. xy:<lat>,<lng>               — FULL-precision coordinate (no rounding, so any
#                                     difference → distinct id; same unchanged row →
#                                     identical string → stable)
#   3. name:<norm name>|<state>     — coordinate-less rows
# Per-run collision suffixing (#2, #3…) for byte-identical keys is applied by the
# caller so every row still gets a UNIQUE id.
def dlv_identity_key(plaza_code, toll_lat, toll_lng, final_name, state):
    code = str(plaza_code or '').strip().split('.')[0]
    if re.fullmatch(r'\d{6}', code):
        return f"code:{code}"
    lat, lng = str(toll_lat or '').strip(), str(toll_lng or '').strip()
    if lat and lng:
        return f"xy:{lat},{lng}"
    return f"name:{normalise(final_name or '')}|{norm_state(state or '')}"


# ── Precise India-boundary point-in-polygon (excludes Dhaka/Kathmandu/etc. that
#    fall inside the rectangular bbox) ──────────────────────────────────────────
# Uses the DataMeet India composite boundary (data/india_boundary.geojson).
# Exterior rings only (Bangladesh/Nepal/Bhutan lie OUTSIDE India's polygon, so a
# point there is simply outside every ring). Ray-casting, no external deps.
import json as _json
from pathlib import Path as _Path

_INDIA_RINGS = None   # list of (ring_coords, (lng_min,lng_max,lat_min,lat_max))
_GEOJSON_PATH = _Path(__file__).resolve().parent.parent / "data" / "india_boundary.geojson"


def _load_india_rings():
    global _INDIA_RINGS
    if _INDIA_RINGS is not None:
        return _INDIA_RINGS
    rings = []
    try:
        gj = _json.load(open(_GEOJSON_PATH))
    except (OSError, ValueError):
        _INDIA_RINGS = []
        return _INDIA_RINGS

    def _add(ring):
        xs = [p[0] for p in ring]; ys = [p[1] for p in ring]
        rings.append((ring, (min(xs), max(xs), min(ys), max(ys))))

    for feat in gj.get("features", []):
        geom = feat.get("geometry") or {}
        t, coords = geom.get("type"), geom.get("coordinates")
        if t == "Polygon":
            _add(coords[0])                      # exterior ring only
        elif t == "MultiPolygon":
            for poly in coords:
                _add(poly[0])
    _INDIA_RINGS = rings
    return rings


def _pip(lng, lat, ring):
    """Ray-casting point-in-polygon ([lng,lat] vertices)."""
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and \
           (lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _inside_any_ring(lng, lat, rings):
    for ring, (xmin, xmax, ymin, ymax) in rings:
        if xmin <= lng <= xmax and ymin <= lat <= ymax and _pip(lng, lat, ring):
            return True
    return False


# Coastal/bridge tolls (Mumbai Sea Link, ports, reclaimed land) sit a little
# offshore of the land boundary. A ~13 km buffer keeps them "in India" without
# reaching genuinely-foreign interior points (Dhaka/Kathmandu are 50 km+ inland).
_BUFFER_DEG = 0.12


def in_india_polygon(lat, lng, buffer_deg=_BUFFER_DEG):
    """True iff (lat,lng) is inside the India boundary (or within `buffer_deg` of
    it, to keep coastal/bridge tolls). Falls back to the bbox if the boundary
    file is unavailable."""
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return False
    rings = _load_india_rings()
    if not rings:
        return in_india(lat, lng)              # graceful fallback
    if _inside_any_ring(lng, lat, rings):
        return True
    # buffer test: if any point within buffer_deg (8 compass offsets) is inside,
    # the point hugs the coastline → treat as India.
    if buffer_deg > 0:
        b = buffer_deg
        for dlat, dlng in ((b, 0), (-b, 0), (0, b), (0, -b),
                           (b, b), (b, -b), (-b, b), (-b, -b)):
            if _inside_any_ring(lng + dlng, lat + dlat, rings):
                return True
    return False


# ──────────────────────────────────────────────────────────────────────────────
# State polygons (inter-state border proximity)  —  state_polygons.csv (state, wkt)
# Used to reclassify flat tolls that sit at a state boundary as `state_border`.
# Reuses the ray-casting _pip(); distances computed in metres via local projection.
# ──────────────────────────────────────────────────────────────────────────────
_STATE_POLYS = None   # list of (state, [rings], (xmin,xmax,ymin,ymax))
_STATE_CSV = _Path(__file__).resolve().parent.parent / "state_polygons.csv"


def _parse_wkt_polygon(wkt):
    """Return list of rings [(lng,lat),...] from a WKT POLYGON/MULTIPOLYGON string."""
    rings = []
    for grp in re.findall(r'\(([^()]+)\)', str(wkt)):
        pts = []
        for pair in grp.split(','):
            xy = pair.split()
            if len(xy) >= 2:
                try:
                    pts.append((float(xy[0]), float(xy[1])))
                except ValueError:
                    pass
        if len(pts) >= 3:
            rings.append(pts)
    return rings


def _load_state_polys():
    global _STATE_POLYS
    if _STATE_POLYS is not None:
        return _STATE_POLYS
    out = []
    try:
        import csv
        csv.field_size_limit(100_000_000)   # WKT polygons are large
        with open(_STATE_CSV, newline='') as fh:
            for row in csv.DictReader(fh):
                rings = _parse_wkt_polygon(row.get("wkt", ""))
                if not rings:
                    continue
                xs = [p[0] for r in rings for p in r]
                ys = [p[1] for r in rings for p in r]
                out.append((row.get("state", ""), rings,
                            (min(xs), max(xs), min(ys), max(ys))))
    except (OSError, ValueError):
        out = []
    _STATE_POLYS = out
    return out


def _point_to_segment_m(px, py, ax, ay, bx, by):
    """Distance (metres) from projected point to projected segment a→b."""
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _dist_to_state_m(lat, lng, rings):
    """Min distance (metres) from (lat,lng) to any edge of the state's rings."""
    mx = 111_320.0 * math.cos(math.radians(lat))
    my = 110_540.0
    px, py = lng * mx, lat * my
    best = float("inf")
    for ring in rings:
        n = len(ring)
        for i in range(n):
            ax, ay = ring[i]
            bx, by = ring[(i + 1) % n]
            d = _point_to_segment_m(px, py, ax * mx, ay * my, bx * mx, by * my)
            if d < best:
                best = d
    return best


def near_inter_state_border(lat, lng, max_m=300.0):
    """True iff (lat,lng) is within `max_m` of ≥2 distinct state polygons (distance 0
    if inside a state). That means it sits in an INTER-state border zone — coastline
    and international borders (only one Indian state nearby) are excluded.
    Returns (True, [stateA, stateB]) or (False, [])."""
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return False, []
    polys = _load_state_polys()
    if not polys:
        return False, []
    near = []
    for state, rings, (xmin, xmax, ymin, ymax) in polys:
        if not (xmin - 0.02 <= lng <= xmax + 0.02 and ymin - 0.02 <= lat <= ymax + 0.02):
            continue
        if any(_pip(lng, lat, ring) for ring in rings):
            near.append((state, 0.0))
            continue
        d = _dist_to_state_m(lat, lng, rings)
        if d <= max_m:
            near.append((state, d))
    near.sort(key=lambda x: x[1])
    distinct = [s for s, _ in near]
    if len(set(distinct)) >= 2:
        return True, distinct[:2]
    return False, []


# ──────────────────────────────────────────────────────────────────────────────
# Expressway name normalisation → canonical PRD pricing key
# ──────────────────────────────────────────────────────────────────────────────
# The PRD pricing JSON has some inconsistent / duplicate keys (e.g. three spellings
# of Delhi-Meerut). Expressway names supplied by the user / sources also vary
# ("Delhi–Meerut Expressway", "Delhi meerut expy", ...). canonical_expressway()
# maps any variant to the ONE priced PRD key so close-loop pricing resolves.

# variant (already lower/dash/space-normalised) -> canonical PRD pricing key
EXPRESSWAY_ALIAS = {
    "delhi meerut expy": "delhi - meerut expy",
    "delhi-meerut expy": "delhi - meerut expy",
    "delhi-meerut expressway": "delhi - meerut expy",
    "delhi - meerut expressway": "delhi - meerut expy",
    "delhi meerut expressway": "delhi - meerut expy",
    "dme": "delhi - meerut expy",
    "mumbai-pune expressway": "mumbai-pune expy",
    "mumbai pune expressway": "mumbai-pune expy",
    "mumbai pune expy": "mumbai-pune expy",
    "allahabad bypass expressway": "allahabad bypass expy",
    "delhi amritsar katra expy": "delhi-amritsar-katra expy",
    "delhi-amritsar-katra expressway": "delhi-amritsar-katra expy",
    "delhi mumbai expressway": "delhi-mumbai expy",
    "delhi mumbai expy": "delhi-mumbai expy",
    "orr hyderabad": "orr",
}


def _expy_norm(name):
    s = str(name).lower().strip()
    s = re.sub(r'[‐-―]', '-', s)      # any unicode dash -> '-'
    s = re.sub(r'\(not operational\)', ' ', s)  # status note, not part of the name
    s = re.sub(r'\bexpressway\b', 'expy', s)    # PRD keys use the short form 'expy'
    s = re.sub(r'\s*-\s*', '-', s)              # tidy spaces around hyphens... then
    s = re.sub(r'\s+', ' ', s)
    return s.strip()


def canonical_expressway(name, prd_keys=None):
    """Resolve any expressway-name spelling to its canonical PRD pricing key.
    Returns (canonical_key, in_prd: bool). If `prd_keys` (set of real JSON keys)
    is given, in_prd reflects membership; otherwise it is None."""
    if _isna(name) or not str(name).strip():
        return (None, False if prd_keys is not None else None)
    s = _expy_norm(name)
    # direct PRD hit (with the canonical hyphen-spacing the JSON actually uses)
    candidates = [s, s.replace('-', ' - ')]
    canon = EXPRESSWAY_ALIAS.get(s, EXPRESSWAY_ALIAS.get(s.replace('-', ' - '), None))
    if canon is None:
        if prd_keys is not None:
            for c in candidates:
                if c in prd_keys:
                    canon = c
                    break
        canon = canon or s
    in_prd = (canon in prd_keys) if prd_keys is not None else None
    return (canon, in_prd)


# Canonical 8 vehicle categories, in required output order (test G5)
VEHICLE_CATEGORIES = [
    "Motorcycle",
    "Car/Jeep/Van",
    "LCV",
    "Bus/Truck",
    "Upto 3 Axle Vehicle",
    "4 to 6 Axle",
    "HCM/EME",
    "7 or more Axle",
]

# Canonical source-name vocabulary (test G1)
# Includes the two Phase-3 integration sources (Expressway CSV, NICE Road) and
# the Phase-6 override source (manual val) in addition to the 9 merge sources.
SOURCE_VOCAB = {
    "NHAI", "Internal", "TollGuru", "IndusInd", "KVB", "KVB 2.0",
    "IDFC", "OSM", "DLV Direct", "Expressway CSV", "NICE Road", "manual val",
}
