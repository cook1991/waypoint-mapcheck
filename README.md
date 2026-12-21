# Waypoint map-check lists

Lists of places where OpenStreetMap might be wrong or incomplete, one file per town.
The [Waypoint](https://github.com/cook1991) maps app downloads them for its
"Things to check near you" screen.

Every item is a **lead for a person to check on the ground**, never a conclusion. The app
won't post anything until the user has written down what they actually saw, and each
report is sent by hand, one at a time. Nothing here is copied from Google Maps or other
proprietary maps.

- `index.json` lists the states (bounding box, town and item counts).
- `states/<st>/index.json` lists a state's towns: center, radius, item count, file path.
- `states/<st>/<slug>.json.gz` holds a town's items (gzipped JSON): `id`, `cat`, `pri`
  (1 = most important), `lat`/`lon`, `title`, `why`, and the OSM element link.
- `towns/` holds two towns in the older format, still read by Waypoint 1.3.
- `roadtrip/<st>.json.gz` lists road-trip places in a state: campgrounds and RV parks, dump
  stations, water, propane, laundromats, showers, truck stops and rest areas. Each element
  has `lat`/`lon`, category codes `c`, and a few OSM `tags`. Waypoint searches these on the
  phone, so road-trip search works offline. Built by `tools/roadtrip.py`.

## How the lists are made

`tools/` has the scripts. For every incorporated place in a state (all Census places in
DC and Hawaii, which have none), `state_run.py` compares the Geofabrik OSM extract with the
Census TIGER/Line roads and boundaries: road gaps, names that differ from the Census,
unnamed roads, named roads missing from OSM, unnamed businesses, and `fixme` tags.
`us_run.py` downloads the inputs and runs one or more states; `build_index.py` rebuilds
`index.json`.

The **Monthly refresh** workflow (`.github/workflows/refresh.yml`) rebuilds every state (and its
road-trip file) on
the 2nd of each month, one job per state, and replaces this repo's history with a single
commit so it stays small. A state that fails keeps the previous month's lists. To rebuild
some states by hand: Actions → Monthly refresh → Run workflow, with e.g. `MO KS`.

## Sources and license

- Map data © OpenStreetMap contributors, available under the
  [Open Database License](https://opendatacommons.org/licenses/odbl/). These lists are
  derived from OSM, so they're released under ODbL 1.0 as well.
- Road names for comparison: US Census Bureau TIGER/Line 2024 (public domain).
