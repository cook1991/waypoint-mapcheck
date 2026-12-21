"""Run the map-check batch for many US states: download, process, commit + push each state.

Usage:
  python -P us_run.py <work-dir> <mapcheck-repo-dir> [ST ST ...] [--workers N] [--no-push]

With no states given, runs all 50 + DC. Downloads (kept in <work-dir>/dl for reruns):
  Geofabrik state extracts   https://download.geofabrik.de/north-america/us/<slug>/<slug>-latest.osm.pbf
  Census TIGER 2024 places   tl_2024_<SS>_place.zip
  Census TIGER 2024 roads    tl_2024_<SSCCC>_roads.zip for every county in the state
Each state's results are committed and pushed separately so no single push is huge.
"""
import concurrent.futures
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.request
import zipfile

STATES = [
    ("AL", "01", "alabama"), ("AK", "02", "alaska"), ("AZ", "04", "arizona"), ("AR", "05", "arkansas"),
    ("CA", "06", "california"), ("CO", "08", "colorado"), ("CT", "09", "connecticut"), ("DE", "10", "delaware"),
    ("DC", "11", "district-of-columbia"), ("FL", "12", "florida"), ("GA", "13", "georgia"), ("HI", "15", "hawaii"),
    ("ID", "16", "idaho"), ("IL", "17", "illinois"), ("IN", "18", "indiana"), ("IA", "19", "iowa"),
    ("KS", "20", "kansas"), ("KY", "21", "kentucky"), ("LA", "22", "louisiana"), ("ME", "23", "maine"),
    ("MD", "24", "maryland"), ("MA", "25", "massachusetts"), ("MI", "26", "michigan"), ("MN", "27", "minnesota"),
    ("MS", "28", "mississippi"), ("MO", "29", "missouri"), ("MT", "30", "montana"), ("NE", "31", "nebraska"),
    ("NV", "32", "nevada"), ("NH", "33", "new-hampshire"), ("NJ", "34", "new-jersey"), ("NM", "35", "new-mexico"),
    ("NY", "36", "new-york"), ("NC", "37", "north-carolina"), ("ND", "38", "north-dakota"), ("OH", "39", "ohio"),
    ("OK", "40", "oklahoma"), ("OR", "41", "oregon"), ("PA", "42", "pennsylvania"), ("RI", "44", "rhode-island"),
    ("SC", "45", "south-carolina"), ("SD", "46", "south-dakota"), ("TN", "47", "tennessee"), ("TX", "48", "texas"),
    ("UT", "49", "utah"), ("VT", "50", "vermont"), ("VA", "51", "virginia"), ("WA", "53", "washington"),
    ("WV", "54", "west-virginia"), ("WI", "55", "wisconsin"), ("WY", "56", "wyoming"),
]
TIGER = "https://www2.census.gov/geo/tiger/TIGER2024"
UA = {"User-Agent": "Waypoint-mapcheck/0.2 (com.spritzlive.maps; batch, one download per file)"}
HERE = pathlib.Path(__file__).resolve().parent


def fetch(url, dest, min_bytes=1000):
    dest = pathlib.Path(dest)
    def ok(f):
        return f.exists() and f.stat().st_size >= min_bytes and (f.suffix != ".zip" or zipfile.is_zipfile(f))
    if ok(dest):
        return dest
    tmp = dest.with_suffix(dest.suffix + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(8):  # cloud runners sometimes lose the network for a minute or two
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300) as r, open(tmp, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
            if not ok(tmp):
                raise RuntimeError(f"bad download ({tmp.stat().st_size} bytes)")
            tmp.replace(dest)
            return dest
        except Exception as e:
            print(f"    retry {attempt + 1} {url}: {e}", flush=True)
            time.sleep(min(15 * (attempt + 1), 90))
    raise RuntimeError(f"download failed: {url}")


def county_road_files(fips):
    with urllib.request.urlopen(urllib.request.Request(f"{TIGER}/ROADS/", headers=UA), timeout=120) as r:
        listing = r.read().decode()
    return sorted(set(re.findall(rf"tl_2024_{fips}\d{{3}}_roads\.zip", listing)))


def run_state(st, fips, slug, work, repo, workers, push):
    t0 = time.time()
    dl = work / "dl"
    pbf = fetch(f"https://download.geofabrik.de/north-america/us/{slug}/{slug}-latest.osm.pbf",
                dl / "osm" / f"{slug}-latest.osm.pbf", min_bytes=100_000)
    pz = fetch(f"{TIGER}/PLACE/tl_2024_{fips}_place.zip", dl / "tiger" / "place" / f"tl_2024_{fips}_place.zip")
    pdir = dl / "tiger" / "place" / fips
    if not (pdir / f"tl_2024_{fips}_place.shp").exists():
        zipfile.ZipFile(pz).extractall(pdir)
    rdir = dl / "tiger" / "roads" / fips
    rdir.mkdir(parents=True, exist_ok=True)
    files = county_road_files(fips)
    def road(f):
        try:
            return fetch(f"{TIGER}/ROADS/{f}", rdir / f)
        except RuntimeError:  # the Census firewall rejects a few files; last year's edition stands in
            return fetch(f"{TIGER.replace('2024', '2023')}/ROADS/{f.replace('2024', '2023')}", rdir / f)
    with concurrent.futures.ThreadPoolExecutor(6) as ex:
        list(ex.map(road, files))
    print(f"[{st}] downloads ready: {len(files)} counties ({time.time() - t0:.0f}s)", flush=True)

    sdir = repo / "states" / st.lower()
    if sdir.exists():  # rebuild from scratch so removed towns/items disappear
        for p in sdir.iterdir():
            p.unlink()
    with open(work / f"{st}.log", "w", encoding="utf-8") as log:
        subprocess.run([sys.executable, "-P", str(HERE / "state_run.py"), st, fips, str(pbf),
                        str(pdir / f"tl_2024_{fips}_place"), str(rdir), str(repo), "--workers", str(workers)],
                       check=True, stdout=log, stderr=subprocess.STDOUT,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    (repo / "roadtrip").mkdir(exist_ok=True)
    subprocess.run([sys.executable, "-P", str(HERE / "roadtrip.py"), str(pbf), str(repo / "roadtrip" / f"{st.lower()}.json.gz"), st],
                   check=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    summary = (work / f"{st}.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1]
    print(f"[{st}] {summary} ({time.time() - t0:.0f}s total)", flush=True)
    if push:
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        msg = f"{st}: {summary}\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
        if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=repo).returncode != 0:
            subprocess.run(["git", "commit", "-q", "-m", msg], cwd=repo, check=True)
            subprocess.run(["git", "push", "-q"], cwd=repo, check=True)


def main():
    args = sys.argv[1:]
    workers, push = 20, True
    if "--workers" in args:
        i = args.index("--workers")
        workers = int(args[i + 1])
        del args[i:i + 2]
    if "--no-push" in args:
        args.remove("--no-push")
        push = False
    work, repo = pathlib.Path(args[0]), pathlib.Path(args[1])
    wanted = {s.upper() for s in args[2:]}
    todo = [s for s in STATES if not wanted or s[0] in wanted]
    failed = []
    for st, fips, slug in todo:
        try:
            run_state(st, fips, slug, work, repo, workers, push)
        except Exception as e:
            print(f"[{st}] FAILED: {e}", flush=True)
            failed.append(st)
    print(f"finished {len(todo) - len(failed)}/{len(todo)} states; failed: {failed or 'none'}", flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
