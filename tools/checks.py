"""Map-check rules shared by the batch runner (state_run.py).

Given one place (Census boundary) and the OSM + Census data around it, returns the list of
items the Waypoint app shows. Same rules as the original single-town scripts:
  - roads that end a few meters from another road without joining it
  - OSM street names that differ from the parallel Census (TIGER) road
  - streets with no name (Census-named or not)
  - Census roads with nothing in OSM nearby (possibly missing)
  - businesses with no name, and named roads a mapper flagged with fixme
Every item is a lead for a person to verify; nothing here posts anything.
"""
import collections
import difflib
import math
import re

DRIVE = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "living_street",
         "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link", "service", "road"}
NAMED = {"trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "living_street"}
BIZ_AMENITY = {"restaurant", "fast_food", "cafe", "bar", "pub", "pharmacy", "bank", "fuel", "ice_cream", "dentist",
               "doctors", "clinic", "car_wash", "post_office", "library"}
SKIP_MTFCC = {"S1500", "S1710", "S1720", "S1730", "S1740", "S1750", "S1780", "S1820", "S1830", "S1900", "S2000"}
CENSUS = "the 2024 US Census road list"
CENSUS_CAP = "The 2024 US Census road list"
CELL = 60.0  # meters, local grid


def dist_m(a, b):
    kx = 111320 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot((a[1] - b[1]) * kx, (a[0] - b[0]) * 111320)


# ── names ──
ABBR = {
    "N": "NORTH", "S": "SOUTH", "E": "EAST", "W": "WEST", "NE": "NORTHEAST", "NW": "NORTHWEST",
    "SE": "SOUTHEAST", "SW": "SOUTHWEST", "ST": "STREET", "AVE": "AVENUE", "AV": "AVENUE", "RD": "ROAD",
    "DR": "DRIVE", "BLVD": "BOULEVARD", "LN": "LANE", "CT": "COURT", "PL": "PLACE", "PKWY": "PARKWAY",
    "HWY": "HIGHWAY", "TER": "TERRACE", "TERR": "TERRACE", "CIR": "CIRCLE", "TRL": "TRAIL", "SQ": "SQUARE",
    "ALY": "ALLEY", "EXPY": "EXPRESSWAY", "FWY": "FREEWAY", "HTS": "HEIGHTS", "MT": "MOUNT", "FT": "FORT",
    "CV": "COVE", "PT": "POINT", "XING": "CROSSING", "RDG": "RIDGE",
}
DIRS = {"NORTH", "SOUTH", "EAST", "WEST", "NORTHEAST", "NORTHWEST", "SOUTHEAST", "SOUTHWEST"}
TYPES = {"STREET", "AVENUE", "ROAD", "DRIVE", "BOULEVARD", "LANE", "COURT", "PLACE", "PARKWAY", "HIGHWAY",
         "TERRACE", "CIRCLE", "TRAIL", "SQUARE", "ALLEY", "EXPRESSWAY", "FREEWAY", "WAY", "LOOP", "RIDGE",
         "CROSSING", "COVE", "POINT", "PIKE", "ROW", "RUN", "PATH", "WALK"}


def norm(s):
    toks = re.sub(r"[.,’\x27]", "", s.upper()).replace("-", " ").split()
    out = []
    for i, t in enumerate(toks):
        nxt = toks[i + 1] if i < len(toks) - 1 else None
        if t == "ST" and nxt and nxt not in ABBR and nxt not in DIRS and nxt not in TYPES:
            out.append("SAINT")  # "St Joseph Ave"
            continue
        out.append(ABBR.get(t, t))
    return " ".join(out)


def core(n):
    t = [w for w in n.split() if w not in DIRS and w not in TYPES]
    return " ".join(t) or n


# ── geometry in a local metric projection ──
class Local:
    def __init__(self, lat0):
        self.kx = 111320 * math.cos(math.radians(lat0))

    def xy(self, lat, lon):
        return (lon * self.kx, lat * 111320)


def seg_d(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = dx * dx + dy * dy
    t = 0 if L == 0 else max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L))
    return math.hypot(a[0] + t * dx - p[0], a[1] + t * dy - p[1])


def heading(a, b):
    return math.atan2(b[1] - a[1], b[0] - a[0])


def parallel(h1, h2):
    d = abs((h1 - h2 + math.pi) % (2 * math.pi) - math.pi)
    return d < math.radians(25) or d > math.radians(155)


def index_segments(grid, key, pts):
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        for p in {a, b, mid}:
            grid[(int(p[0] // CELL), int(p[1] // CELL))].append((key, a, b))


def near(grid, p, h, maxd, exclude=None):
    best = None
    k = (int(p[0] // CELL), int(p[1] // CELL))
    for di in (-1, 0, 1):
        for dj in (-1, 0, 1):
            for key, a, b in grid.get((k[0] + di, k[1] + dj), ()):
                if key == exclude or (h is not None and not parallel(h, heading(a, b))):
                    continue
                d = seg_d(p, a, b)
                if d <= maxd and (best is None or d < best[0]):
                    best = (d, key)
    return best


def samples(pts, step=20, trim=15):
    segs = [(pts[i], pts[i + 1], math.dist(pts[i], pts[i + 1])) for i in range(len(pts) - 1)]
    L = sum(s[2] for s in segs)
    out, pos = [], trim
    while pos < L - trim:
        acc = 0
        for a, b, l in segs:
            if acc + l >= pos and l > 0:
                t = (pos - acc) / l
                out.append(((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])), heading(a, b)))
                break
            acc += l
        pos += step
    return out, L


def inside(rings, lat, lon):
    c = False
    for ring in rings:
        for i in range(len(ring) - 1):
            (y1, x1), (y2, x2) = ring[i], ring[i + 1]
            if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
                c = not c
    return c


def osm_url(kind, oid):
    return f"https://www.openstreetmap.org/{kind}/{oid}"


# ── the checks ──
def place_items(place, ways, tiger, pois, fixmes):
    rings = place["rings"]
    loc = Local(place["center"][0])
    items = {}

    def add(item_id, **kw):
        if item_id not in items:
            kw["lat"], kw["lon"] = round(kw["lat"], 6), round(kw["lon"], 6)
            items[item_id] = {"id": item_id, **kw}

    for w in ways:
        w["xy"] = [loc.xy(*g) for g in w["geom"]]
        m = w["geom"][len(w["geom"]) // 2]
        w["mid"] = m
        w["in"] = inside(rings, *m)
    for r in tiger:
        r["xy"] = [loc.xy(*g) for g in r["geom"]]

    roads = [w for w in ways if w["tags"]["highway"] in DRIVE]
    ogrid = collections.defaultdict(list)
    for w in ways:
        index_segments(ogrid, w["id"], w["xy"])
    rgrid = collections.defaultdict(list)
    for w in roads:
        index_segments(rgrid, w["id"], w["xy"])
    tgrid = collections.defaultdict(list)
    for i, r in enumerate(tiger):
        index_segments(tgrid, i, r["xy"])

    # 1. roads that stop just short of another road
    node_use = collections.Counter(n for w in ways for n in set(w["nodes"]))
    done_nodes = set()
    for w in roads:
        if not w["in"] or w["tags"]["highway"] == "service" or w["tags"].get("noexit") == "yes":
            continue
        ns = w["nodes"]
        if len(ns) < 2 or ns[0] == ns[-1]:
            continue
        for end in (0, -1):
            nid = ns[end]
            if node_use[nid] > 1 or nid in done_nodes:
                continue
            b = near(rgrid, w["xy"][end], None, 8, exclude=w["id"])
            if b:
                done_nodes.add(nid)
                lat, lon = w["geom"][end]
                name = w["tags"].get("name")
                add(f"gap-{lat:.5f},{lon:.5f}", cat="connection", pri=1, lat=lat, lon=lon,
                    title=f"Road stops short: {name or 'unnamed road'}",
                    why=f"Road ends {b[0]:.0f} m from another road without joining it — possible missing "
                        f"connection (routing can't cross the gap)",
                    place=name, road=True, issue="Bad directions here",
                    details="On the map this road ends a few meters before the next road without joining it, "
                            "so directions can't use this junction. On the ground: ",
                    osm=osm_url("way", w["id"]))

    # 2. names vs Census
    for w in roads:
        t = w["tags"]
        if not w["in"] or t["highway"] not in NAMED:
            continue
        smp, L = samples(w["xy"])
        if len(smp) < 2:
            continue
        names, hit = collections.Counter(), 0
        for p, h in smp:
            b = near(tgrid, p, h, 15)
            if b:
                hit += 1
                r = tiger[b[1]]
                if r["name"] and r["rttyp"] not in ("I", "U", "S"):
                    names[r["name"]] += 1
        if hit < 0.6 * len(smp) or not names:
            continue
        cen, cnt = names.most_common(1)[0]
        if cnt < 0.6 * len(smp) or cen.upper().startswith("OFF "):
            continue
        lat, lon = w["mid"]
        key = f"w{w['id']}"
        osm_names = [t[k] for k in ("name", "alt_name", "old_name", "official_name", "short_name", "name_1") if t.get(k)]
        if not osm_names:
            if t.get("noname") != "yes" and not t.get("ref"):
                add(f"unnamed-{key}", cat="name", pri=2, lat=lat, lon=lon,
                    title=f"Street with no name (Census: “{cen}”)",
                    why=f"No name on the map, so search and spoken directions can't use it. "
                        f"{CENSUS_CAP} calls it “{cen}”.",
                    place=None, road=True, issue="Wrong street name",
                    details=f"This street has no name on the map; {CENSUS} calls it “{cen}”. The street sign says: ",
                    osm=osm_url("way", w["id"]))
            continue
        tn, on = norm(cen), [norm(x) for x in osm_names]
        if tn in on:
            continue
        name = t.get("name") or osm_names[0]
        typ = core(tn) in [core(x) for x in on]
        similar = difflib.SequenceMatcher(None, name.upper(), cen.upper()).ratio() > 0.75
        add(f"name-{key}", cat="name", pri=3 if typ else 2, lat=lat, lon=lon,
            title=f"Street name: “{name}” or “{cen}”?",
            why=("Spelling differs from " if similar else "Name differs from ") + CENSUS + ".",
            place=name, road=True, issue="Wrong street name",
            details=f"Map says “{name}”; {CENSUS} says “{cen}”. The street sign says: ",
            osm=osm_url("way", w["id"]))

    # 3. streets with no name at all (no Census name either)
    for w in roads:
        t = w["tags"]
        if (w["in"] and t["highway"] in NAMED and not t.get("name") and not t.get("ref")
                and t.get("noname") != "yes" and f"unnamed-w{w['id']}" not in items):
            lat, lon = w["mid"]
            add(f"unnamed-w{w['id']}", cat="name", pri=3, lat=lat, lon=lon,
                title="Street with no name",
                why="No name on the map, so search and spoken directions can't use it.",
                place=None, road=True, issue="Wrong street name",
                details="This street has no name on the map. The street sign says: ", osm=osm_url("way", w["id"]))

    # 4. Census roads with nothing in OSM nearby
    for r in tiger:
        if r["mtfcc"] not in ("S1200", "S1400") or not r["name"] or r["name"].upper().startswith("OFF "):
            continue
        smp, L = samples(r["xy"], step=15, trim=10)
        if L < 60 or not smp:
            continue
        miss = sum(1 for p, h in smp if not near(ogrid, p, None, 20))
        if miss >= 0.8 * len(smp):
            lat, lon = r["geom"][len(r["geom"]) // 2]
            if not inside(rings, lat, lon):
                continue
            add(f"missing-{lat:.5f},{lon:.5f}", cat="missing", pri=2, lat=lat, lon=lon,
                title=f"Missing road? “{r['name']}”",
                why=f"{CENSUS_CAP} has a {L:,.0f} m ({L / 1609.34:.1f} mi) road here; the map has nothing. It may be real, private, or long gone.",
                place=None, road=True, issue="Road is missing",
                details=f"{CENSUS_CAP} shows “{r['name']}” here but the map has no road. On the ground: ",
                osm=f"https://www.openstreetmap.org/#map=18/{lat:.5f}/{lon:.5f}")

    # 5. businesses with no name
    for p in pois:
        t = p["tags"]
        if t.get("shop") == "vacant" or t.get("name") or t.get("brand") or not inside(rings, p["lat"], p["lon"]):
            continue
        kind, oid = p["ref"].split("/")
        add(f"biz-{kind[0]}{oid}", cat="business", pri=3, lat=p["lat"], lon=p["lon"],
            title="Business with no name",
            why="A shop or restaurant is mapped here without a name, so search can't find it.",
            place=None, road=False, issue="Wrong name",
            details="This business has no name on the map. It is: ", osm=osm_url(kind, oid))

    # 6. fixme on named roads
    for w in roads:
        t = w["tags"]
        fx = t.get("fixme") or t.get("FIXME")
        if fx and w["in"] and t.get("name"):
            lat, lon = w["mid"]
            add(f"fixme-w{w['id']}", cat="fixme", pri=3, lat=lat, lon=lon,
                title=f"Mapper asked for a check: {t['name']}", why=f'Mapper left a note: "{fx[:120]}"',
                place=t["name"], road=True, issue="Other",
                details=f'An OpenStreetMap mapper flagged this ("{fx[:120]}"). On the ground: ',
                osm=osm_url("way", w["id"]))

    return sorted(items.values(), key=lambda i: (i["pri"], i["cat"], i["id"]))
