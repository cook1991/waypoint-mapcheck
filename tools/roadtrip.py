"""Extract road-trip places (campgrounds, dump stations, water, propane, ...) from a state extract.

Usage:
  python -P roadtrip.py <osm.pbf> <out.json.gz> <ST>

Writes {"state", "updated", "elements": [{"lat", "lon", "c": [category codes], "tags": {...}}]}.
Waypoint downloads one file per nearby state and searches it on the phone, so road-trip
search works offline and sends nobody your location. The category rules live only here;
the app just reads "c".
"""
import datetime
import gzip
import json
import re
import sys

import osmium

OK = {"yes", "public", "customers", "hot"}
TRUCK_BRANDS = re.compile(r"^(Love's|Pilot|Flying J|TA|Petro|TravelCenters of America|Sapp Bros)")
KEEP = {
    "name", "brand", "operator", "tourism", "amenity", "shop", "highway", "hgv", "fee", "charge",
    "caravans", "power_supply", "sanitary_dump_station", "water_point", "shower", "showers",
    "fuel:lpg", "access", "drinking_water", "addr:housenumber", "addr:street", "addr:city",
    "phone", "contact:phone", "website", "contact:website", "opening_hours",
}


def categories(t):
    """Category codes for one object's tags (Waypoint's Category.code)."""
    g = t.get
    c = []
    if g("tourism") in ("camp_site", "caravan_site"):
        c.append("camping")
    if g("amenity") == "sanitary_dump_station" or g("sanitary_dump_station") in OK:
        c.append("dump")
    if g("amenity") in ("water_point", "drinking_water") or g("water_point") in OK:
        c.append("water")
    if g("shop") == "gas" or g("fuel:lpg") == "yes":
        c.append("propane")
    if g("shop") == "laundry":
        c.append("laundry")
    if g("amenity") == "shower" or g("shower") in OK or g("showers") in OK:
        c.append("showers")
    if (g("amenity") == "fuel" and (g("hgv") == "yes" or TRUCK_BRANDS.match(g("brand") or ""))) or g("highway") == "services":
        c.append("truck")
    if g("highway") == "rest_area":
        c.append("rest")
    return c


class Reader(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.out = []

    def _add(self, tags, lat, lon):
        t = {k: v for k, v in tags if k in KEEP}
        c = categories(t)
        if c:
            self.out.append({"lat": round(lat, 6), "lon": round(lon, 6), "c": c, "tags": t})

    def node(self, n):
        if n.location.valid():
            self._add(n.tags, n.location.lat, n.location.lon)

    def way(self, w):
        try:
            pts = [(nd.lat, nd.lon) for nd in w.nodes]
        except osmium.InvalidLocationError:
            return
        if pts:
            self._add(w.tags, sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def main():
    pbf, out, st = sys.argv[1:4]
    r = Reader()
    keys = ("tourism", "amenity", "shop", "highway", "sanitary_dump_station", "water_point", "shower", "showers", "fuel:lpg")
    r.apply_file(pbf, locations=True, idx="flex_mem", filters=[osmium.filter.KeyFilter(*keys)])
    with gzip.open(out, "wt", encoding="utf-8", compresslevel=9) as f:
        json.dump({"state": st, "updated": datetime.date.today().isoformat(), "elements": r.out},
                  f, ensure_ascii=False, separators=(",", ":"))
    counts = {}
    for e in r.out:
        for c in e["c"]:
            counts[c] = counts.get(c, 0) + 1
    print(f"roadtrip {st}: {len(r.out)} places {counts}")


if __name__ == "__main__":
    main()
