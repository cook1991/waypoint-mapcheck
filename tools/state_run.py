"""Build map-check lists for every incorporated place in one US state, from local files.

Usage:
  python -P state_run.py <state-abbr> <statefp> <osm.pbf> <tiger-place-shp-base> <tiger-roads-dir> <out-repo-dir> [--workers N] [--parts N]

  osm.pbf               Geofabrik state extract
  tiger-place-shp-base  tl_2024_<SS>_place (Census city/town boundaries, public domain)
  tiger-roads-dir       folder of tl_2024_<SSCCC>_roads.zip for the state's counties
  out-repo-dir          the waypoint-mapcheck checkout; writes states/<st>/... and updates index.json

Same checks as the single-town scripts (osm_gaps.py + census_compare.py + build_town.py),
run per place in parallel. Nothing here queries online services.
"""
import collections
import datetime
import gzip
import json
import math
import multiprocessing as mp
import pathlib
import re
import sys
import time
import zipfile

import osmium
import shapefile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # run with -P: add only this tools folder
import checks  # noqa: E402  the shared check logic

DRIVE = checks.DRIVE
BIZ_AMENITY = checks.BIZ_AMENITY
POI_KEYS = ("shop", "amenity")
CELL_DEG = 0.02


def slugify(name, st):
    s = re.sub(r"[^a-z0-9]+", "-", name.lower().replace("st.", "saint").replace("&", "and")).strip("-")
    return f"{s}-{st.lower()}"


def load_places(shp_base):
    out = []
    r = shapefile.Reader(shp_base)
    # incorporated places only, except where a state has none (DC, Hawaii): then all Census places
    keep = {"A"} if any(rec["FUNCSTAT"] == "A" for rec in r.iterRecords()) else {"A", "N", "S"}
    for sr in r.iterShapeRecords():
        rec = sr.record
        if rec["FUNCSTAT"] not in keep:
            continue
        pts = sr.shape.points
        parts = list(sr.shape.parts) + [len(pts)]
        rings = [[(p[1], p[0]) for p in pts[parts[i]:parts[i + 1]]] for i in range(len(parts) - 1)]
        lats = [p[1] for p in pts]
        lons = [p[0] for p in pts]
        out.append(dict(geoid=rec["GEOID"], name=rec["NAME"], rings=rings,
                        bbox=(min(lats), min(lons), max(lats), max(lons)),
                        center=(float(rec["INTPTLAT"]), float(rec["INTPTLON"]))))
    return out


class OsmReader(osmium.SimpleHandler):
    """Keeps highways, businesses and fixme'd objects that touch any place's bbox."""

    def __init__(self, cells):
        super().__init__()
        self.cells = cells
        self.ways, self.pois, self.fixmes = [], [], []

    def _hit(self, lat, lon):
        return (int(lat // CELL_DEG), int(lon // CELL_DEG)) in self.cells

    def node(self, n):
        t = n.tags
        if not (("shop" in t or t.get("amenity") in BIZ_AMENITY or "fixme" in t or "FIXME" in t)):
            return
        if not n.location.valid() or not self._hit(n.location.lat, n.location.lon):
            return
        self._poi(f"node/{n.id}", dict(t), n.location.lat, n.location.lon)

    def way(self, w):
        t = w.tags
        hw = t.get("highway")
        poi = "shop" in t or t.get("amenity") in BIZ_AMENITY or "fixme" in t or "FIXME" in t
        if hw is None and not poi:
            return
        try:
            geom = [(nd.lat, nd.lon) for nd in w.nodes]
            nodes = [nd.ref for nd in w.nodes]
        except osmium.InvalidLocationError:
            return
        if not geom or not any(self._hit(*g) for g in geom[:: max(1, len(geom) // 8)] + [geom[-1]]):
            return
        tags = dict(t)
        if hw is not None:
            self.ways.append(dict(id=w.id, tags=tags, nodes=nodes, geom=geom))
        elif poi:
            lat = sum(g[0] for g in geom) / len(geom)
            lon = sum(g[1] for g in geom) / len(geom)
            self._poi(f"way/{w.id}", tags, lat, lon)

    def _poi(self, ref, tags, lat, lon):
        rec = dict(ref=ref, tags=tags, lat=lat, lon=lon)
        if "shop" in tags or tags.get("amenity") in BIZ_AMENITY:
            self.pois.append(rec)
        if tags.get("fixme") or tags.get("FIXME"):
            self.fixmes.append(rec)


def load_tiger(roads_dir, cells):
    recs = []
    for zpath in sorted(pathlib.Path(roads_dir).glob("tl_2024_*_roads.zip")):
        with zipfile.ZipFile(zpath) as z:
            # the .shp inside (a 2023 file stands in where the 2024 download is blocked)
            base = next(n for n in z.namelist() if n.endswith(".shp"))[:-4]
            r = shapefile.Reader(shp=z.open(base + ".shp"), dbf=z.open(base + ".dbf"), shx=z.open(base + ".shx"))
            for sr in r.iterShapeRecords():
                rec = sr.record
                if rec["MTFCC"] in checks.SKIP_MTFCC:
                    continue
                pts = [(p[1], p[0]) for p in sr.shape.points]
                if not any((int(a // CELL_DEG), int(b // CELL_DEG)) in cells for a, b in pts[:: max(1, len(pts) // 6)] + [pts[-1]]):
                    continue
                recs.append(dict(name=rec["FULLNAME"], rttyp=rec["RTTYP"], mtfcc=rec["MTFCC"], geom=pts))
    return recs


def cells_of_bbox(b, margin=0.02):
    return {(i, j) for i in range(int((b[0] - margin) // CELL_DEG), int((b[2] + margin) // CELL_DEG) + 1)
            for j in range(int((b[1] - margin) // CELL_DEG), int((b[3] + margin) // CELL_DEG) + 1)}


def bucket(items, key):
    idx = collections.defaultdict(list)
    for i, it in enumerate(items):
        for c in {(int(a // CELL_DEG), int(b // CELL_DEG)) for a, b in key(it)}:
            idx[c].append(i)
    return idx


def gather(idx, items, cells):
    seen = set()
    for c in cells:
        seen.update(idx.get(c, ()))
    return [items[i] for i in sorted(seen)]


def split_places(places, parts):
    """West-to-east slices with roughly equal total area."""
    if parts <= 1 or len(places) <= parts:
        return [places]
    ps = sorted(places, key=lambda p: p["center"][1])
    area = [(p["bbox"][2] - p["bbox"][0]) * (p["bbox"][3] - p["bbox"][1]) + 1e-4 for p in ps]
    per = sum(area) / parts
    groups, cur, acc = [], [], 0.0
    for p, a in zip(ps, area):
        cur.append(p)
        acc += a
        if acc >= per and len(groups) < parts - 1:
            groups.append(cur)
            cur, acc = [], 0.0
    if cur:
        groups.append(cur)
    return groups


def run_place(job):
    place, ways, tiger, pois, fixmes, st = job
    try:
        items = checks.place_items(place, ways, tiger, pois, fixmes)
    except Exception as e:  # one bad place shouldn't stop a state
        return place, None, repr(e)
    return place, items, None


def main():
    args = sys.argv[1:]
    workers, parts = 20, 0
    if "--workers" in args:
        i = args.index("--workers")
        workers = int(args[i + 1])
        del args[i:i + 2]
    if "--parts" in args:
        i = args.index("--parts")
        parts = int(args[i + 1])
        del args[i:i + 2]
    st, statefp, pbf, place_shp, roads_dir, out_dir = args
    out_dir = pathlib.Path(out_dir)
    t0 = time.time()

    places = load_places(place_shp)
    # Big states are done in slices (west to east) so only one slice's roads are in memory:
    # a 16 GB cloud runner can't hold all of California at once.
    parts = parts or max(1, math.ceil(pathlib.Path(pbf).stat().st_size / 200e6))
    groups = split_places(places, parts)
    print(f"{len(places)} places in {len(groups)} slice(s)", flush=True)
    osm_filter = osmium.filter.KeyFilter("highway", "shop", "amenity", "fixme", "FIXME")

    def slices():
        for gi, group in enumerate(groups, 1):
            cells = set()
            for p in group:
                cells |= cells_of_bbox(p["bbox"])
            print(f"slice {gi}/{len(groups)}: {len(group)} places; reading OSM…", flush=True)
            h = OsmReader(cells)
            h.apply_file(pbf, locations=True, idx="flex_mem", filters=[osm_filter])
            print(f"  {len(h.ways)} highways, {len(h.pois)} businesses, {len(h.fixmes)} fixmes ({time.time() - t0:.0f}s); reading Census roads…", flush=True)
            tiger = load_tiger(roads_dir, cells)
            print(f"  {len(tiger)} Census road segments ({time.time() - t0:.0f}s)", flush=True)
            w_idx = bucket(h.ways, lambda w: w["geom"])
            t_idx = bucket(tiger, lambda r: r["geom"])
            p_idx = bucket(h.pois, lambda p: [(p["lat"], p["lon"])])
            f_idx = bucket(h.fixmes, lambda p: [(p["lat"], p["lon"])])
            jobs = []
            for p in group:
                c = cells_of_bbox(p["bbox"], margin=0.005)
                jobs.append((p, gather(w_idx, h.ways, c), gather(t_idx, tiger, c), gather(p_idx, h.pois, c), gather(f_idx, h.fixmes, c), st))
            del h, tiger, w_idx, t_idx, p_idx, f_idx
            yield jobs
            del jobs

    today = datetime.date.today().isoformat()
    sdir = out_dir / "states" / st.lower()
    sdir.mkdir(parents=True, exist_ok=True)
    towns, errors, total = [], [], 0
    slugs = collections.Counter()
    n = 0
    # spawn, not fork: forked workers would slowly copy the parent's big road lists
    with mp.get_context("spawn").Pool(workers) as pool:
        for jobs in slices():
            for place, items, err in pool.imap_unordered(run_place, jobs, chunksize=2):
                n += 1
                if err:
                    errors.append((place["name"], err))
                    continue
                if not items:
                    continue
                slug = slugify(place["name"], st)
                slugs[slug] += 1
                if slugs[slug] > 1:
                    slug = f"{slug}-{place['geoid']}"
                with gzip.open(sdir / f"{slug}.json.gz", "wt", encoding="utf-8", compresslevel=9) as f:
                    json.dump({"slug": slug, "name": f"{place['name']}, {st}", "updated": today, "items": items},
                              f, ensure_ascii=False, separators=(",", ":"))
                b = place["bbox"]
                # radius: center to farthest bbox corner, plus 1 km
                r = max(checks.dist_m(place["center"], (la, lo)) for la in (b[0], b[2]) for lo in (b[1], b[3])) + 1000
                towns.append(dict(slug=slug, name=f"{place['name']}, {st}", lat=round(place["center"][0], 5),
                                  lon=round(place["center"][1], 5), radius_km=round(r / 1000, 1), count=len(items),
                                  path=f"states/{st.lower()}/{slug}.json.gz"))
                total += len(items)
                if n % 100 == 0:
                    print(f"  {n}/{len(places)} places ({time.time() - t0:.0f}s)", flush=True)

    towns.sort(key=lambda t: t["name"])
    json.dump({"state": st, "updated": today, "towns": towns},
              open(sdir / "index.json", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    if not towns:
        print(f"done: 0 towns with items, 0 items, {len(errors)} errors, {time.time() - t0:.0f}s")
        return
    lats = [t["lat"] for t in towns]
    lons = [t["lon"] for t in towns]
    idx_path = out_dir / "index.json"
    idx = json.load(open(idx_path, encoding="utf-8"))
    idx["version"] = max(idx.get("version", 1), 2)
    states = [s for s in idx.get("states", []) if s["code"] != st]
    states.append(dict(code=st, bbox=[round(min(lats) - 0.2, 3), round(min(lons) - 0.2, 3), round(max(lats) + 0.2, 3), round(max(lons) + 0.2, 3)],
                       towns=len(towns), count=total, updated=today, path=f"states/{st.lower()}/index.json"))
    idx["states"] = sorted(states, key=lambda s: s["code"])
    json.dump(idx, open(idx_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"done: {len(towns)} towns with items, {total} items, {len(errors)} errors, {time.time() - t0:.0f}s")
    for e in errors[:10]:
        print("  error:", e)


if __name__ == "__main__":
    main()
