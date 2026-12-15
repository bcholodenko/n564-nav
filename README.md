If you found this project useful and want to support it and future projects: [<img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" width="150">](https://buymeacoffee.com/bcholodenko)

# n564-nav — Navigator

A handheld GPS app for the MiTAC N564 tablet, inspired by rugged outdoor GPS
handhelds. Everything works offline:

- vector topo maps (OpenStreetMap) with hillshade, contours, slope angle and a
  UTM/MGRS grid, in day, dark and red night themes
- GPX track recording, trackback, routes to follow, waypoints (with averaging)
- geotagged photo waypoints from the built-in camera
- find, trip computer, sun & moon, measure, area, waypoint projection,
  elevation profiles
- Wi-Fi transfer page for getting GPX files, photos and maps on and off
- touch-first UI: big targets, high contrast, works with gloves

Python 3 + pygame for the UI, Cairo for the map, gpsd for position. It runs on
any Linux with gpsd and Wayland or X11; screen rotation and touch calibration
use sway when it is there. The tablet itself (Debian 13, mainline kernel, GPS,
camera) is set up by the companion **n564-linux** repository.

![Screens](docs/screenshots.png)

*Screenshots: camera, photo waypoint, route following, off-route warning,
Wi-Fi transfer, setup. OpenStreetMap data of Florence (the Protomaps sample
archive), synthetic terrain, simulated GPS.*

## Install

On the tablet (Debian 13 from n564-linux):

    git clone <this repository> n564-nav     # or copy a release tarball over
    cd n564-nav && sudo ./install.sh

This installs python3-pygame, python3-cairo, python3-numpy, the IBM Plex fonts
and gpsd-clients, the app under `/usr/local`, and a **Navigator** entry in the
Apps menu. Run `n564-nav --sim` to try it with a simulated GPS.

## Maps

Built on a computer with internet by `n564-mapmaker.py` (Python 3, plus the
`pmtiles` tool for the vector step: `brew install pmtiles`):

    python3 n564-mapmaker.py --list
    python3 n564-mapmaker.py vector socal --dry-run     # size check
    python3 n564-mapmaker.py all socal                   # vector + terrain + names
    scp socal* debian@<tablet>:Maps/        # or upload them from MENU › TRANSFER

| File | What | Source |
|---|---|---|
| `socal.pmtiles` | roads, trails, water, land cover, places, POIs (vector, z0–15) | Protomaps daily build of OpenStreetMap (ODbL) |
| `socal-terrain.mbtiles` | elevation (Terrarium PNG, z6–12 ≈ 30 m) | AWS Terrain Tiles (Mapzen: USGS 3DEP, SRTM…) |
| `socal.names.sqlite` | search index for FIND | built from the vector file |

On the tablet the map is drawn from these in background worker processes:
hillshade and contours (40 ft / 10 m, labelled index lines) come from the
terrain file, which also gives the elevation shown for your position. Tiles are
cached in `~/.cache/n564-nav` (1.5 GB cap). Zoom goes to 18 (vectors past 15
are scaled, so stay sharp).

The tablet draws a new tile in roughly 0.2–1 s, so the first look at an area
fills in over a few seconds. To have an area ready before a trip (in the
current theme and layers):

    n564-nav --prepare 8                     # 8 km around the last map position
    n564-nav --prepare 10 --at 34.2264,-117.8631

`n564-nav --bench` times tile drawing, with a per-stage breakdown.

## Using it

- **Dock:** REC (stop needs two taps) · MARK · POINTS · TRACKS · MENU
- **Map:** drag, pinch or double-tap to zoom, follow button, hold a finger to
  drop a waypoint, tap a waypoint for GO TO / AVG / RENAME / DELETE
- **MENU:**
  - **Layers** — hillshade, contours, labels, POIs, buildings, UTM/MGRS grid,
    waypoints, tracks, slope angle (27° yellow · 30° orange · 35° red ·
    45°+ purple); map text size
  - **Find** — places, peaks, trails, water, POIs and your waypoints, nearest
    first; GO TO or SAVE
  - **Trip** — odometer, moving/stopped time, moving/overall average, max
    speed, total ascent/descent (terrain elevation when available); reset
  - **Sun & Moon** — sunrise/sunset, first/last light, day length, moonrise/
    moonset, phase; step through days
  - **Measure** — tap points on the map for a path length and leg bearings
  - **Area** — tap corners or walk the boundary; acres/hectares, perimeter;
    save as GPX
  - **Project** — waypoint from your position or the crosshair by true bearing
    and distance (keypad)
  - **Photo** — camera with live preview; each photo is saved to
    `~/Navigator/photos` with GPS EXIF (position, altitude, UTC time,
    direction of travel, accuracy) and becomes a waypoint (PHOTO001…) with a
    thumbnail. ROT turns the picture if the camera is mounted sideways. Needs
    the camera packages from n564-linux (`sudo n564-camera-setup`)
  - **Routes** — GPX files in `~/Navigator/routes` (routes, or tracks from
    CalTopo, Gaia, AllTrails…). GO or REVERSE follows one: distance and time
    left, arrival time, next named point, OFF ROUTE warning (wakes the
    screen); PROFILE shows its elevation
  - **Transfer** — while this screen is open the tablet serves a page on
    Wi-Fi (address with a random key shown on screen): download tracks,
    waypoints and photos (one by one or zipped), upload GPX routes and maps
  - **Satellites**, **Setup** (theme, brightness, units, coordinate format,
    orientation (AUTO follows the tablet when n564-linux's n564-autorotate runs;
    touch calibration for each orientation is worked out from one measured;
    Navigator only turns the screen while it is the focused window and hands
    rotation back to the desktop when you switch away),
    screen off after 30 s – 5 min or never, power, track points,
    touch calibration)
- **Track points:** AUTO (every 4 m, or 30 s when still), every 1 / 5 / 30 s,
  or every 10 / 50 m
- **Low power:** screen off after 30 s at most (a tap wakes it and is otherwise
  ignored; arrival and off-route alerts wake it too), brightness capped at
  40 %, slower redraw, one map tile drawn at a time. GPS and track recording
  carry on with the screen off
- **Tracks:** BACK (trackback), FOLLOW (same direction), PROFILE (elevation
  chart with ascent/descent, high/low), EXPORT (to a USB stick or SD card if
  one is mounted, otherwise opens Transfer), HIDE, DELETE. Tracks are fsynced as they record and recovered
  after a crash. `~/Navigator/tracks/*.gpx`
- **Waypoints:** `~/Navigator/waypoints.gpx`; AVG averages a waypoint over
  many fixes (weighted by accuracy) and shows the standard error
- Themes dark / night (red) / day restyle the map itself; units ft–mi or
  m–km; coordinates DDM, DD, DMS, UTM, MGRS

Desktop test: `python3 -m n564nav --sim --windowed 600x1024`

## Recent changes

- **0.3.8** — a plain window made fullscreen by sway, so landscape is drawn at
  the right size (SDL's own fullscreen stretched the panel's portrait mode)
- **0.3.7** — app icon
- **0.3.6** — the screen-off timer runs only while Navigator is in front, and
  switching away turns the screen back on
- **0.3.4 / 0.3.5** — touch calibrations with negative values are applied
  (`swaymsg --`), and the portrait touch frames are the right way round
- **0.3.3** — Navigator turns the screen only while it is focused and hands
  rotation back to the desktop when you switch away

## License

n564-nav is free software: you can redistribute it and/or modify it under the
terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. See [LICENSE](LICENSE).

Map data © OpenStreetMap contributors (ODbL), via Protomaps. Terrain from AWS
Terrain Tiles (Mapzen; USGS 3DEP, SRTM and others, see their attribution).
