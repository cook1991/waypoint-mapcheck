"""Rebuild the root index.json from states/<st>/index.json, and refresh the legacy town files.

Usage:
  python -P build_index.py <mapcheck-repo-dir>

Run after one or more states have been rebuilt (the monthly refresh builds states in
parallel, so no single run sees every state). Keeps the legacy "towns" list that
Waypoint 1.3 reads, and copies those towns' items over from the matching state file.
"""
import gzip
import json
import pathlib
import sys

# legacy town slug -> current state file (Waypoint 1.3 only reads towns/<slug>.json)
LEGACY = {"stjoseph-mo": "states/mo/saint-joseph-mo.json.gz", "nevada-mo": "states/mo/nevada-mo.json.gz"}


def main():
    repo = pathlib.Path(sys.argv[1])
    idx_path = repo / "index.json"
    idx = json.loads(idx_path.read_text(encoding="utf-8"))

    states = []
    for sidx in sorted((repo / "states").glob("*/index.json")):
        s = json.loads(sidx.read_text(encoding="utf-8"))
        towns = s["towns"]
        if not towns:
            continue
        lats = [t["lat"] for t in towns]
        lons = [t["lon"] for t in towns]
        states.append(dict(
            code=s["state"],
            bbox=[round(min(lats) - 0.2, 3), round(min(lons) - 0.2, 3), round(max(lats) + 0.2, 3), round(max(lons) + 0.2, 3)],
            towns=len(towns), count=sum(t["count"] for t in towns), updated=s["updated"],
            path=f"states/{sidx.parent.name}/index.json",
        ))
    idx["version"] = max(idx.get("version", 1), 2)
    idx["states"] = sorted(states, key=lambda s: s["code"])

    for t in idx.get("towns", []):
        src = repo / LEGACY.get(t["slug"], "-")
        if not src.is_file():
            continue
        data = json.loads(gzip.open(src, "rt", encoding="utf-8").read())
        data["slug"] = t["slug"]
        (repo / t["path"]).write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        t["count"], t["updated"] = len(data["items"]), data["updated"]

    idx_path.write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(states)} states, {sum(s['towns'] for s in states)} towns, {sum(s['count'] for s in states)} items")


if __name__ == "__main__":
    main()
