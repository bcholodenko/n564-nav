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
- weather forecast (saved for offline use), expedition mode for multi-day
  trips, map download and update on the tablet over Wi-Fi
- waypoint symbols, proximity alarms, pocket lock, hunt & fish times,
  a trip computer with fields you choose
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

**On the tablet:** MENU › MAPS downloads an area around you (or the map
centre) over Wi-Fi, and updates or deletes the areas already there (see
*Using it*).

**On a computer** with internet, `n564-mapmaker.py` (Python 3; it uses the
`pmtiles` tool for the vector step if installed, otherwise the same built-in
extractor as the tablet) builds larger regions:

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
  drop a waypoint, tap a waypoint for GO TO / AVG / RENAME / DELETE /
  SYMBOL / ALARM
- **Waypoint symbols:** after MARK (or a long press) a picker of 18 symbols
  opens (flag, camp, water, peak, trailhead, parking, view, danger, shelter,
  fishing, hunting, cache, vehicle, home, photo, info, food, pin); KEEP takes
  the last one used. SYMBOL on a waypoint changes it. Saved as the standard
  GPX `<sym>` (symbols from other apps are kept as they were). Setup can turn
  the picker off
- **Proximity alarms:** ALARM on a waypoint steps through off / 50 / 100 /
  250 / 500 / 1000 m; the map draws the circle. Coming within it turns the
  screen on, shows NEAR … and beeps; it goes off again once you are 20 %
  outside. Saved in the GPX as an extension. Setup turns all alarms, and the
  alert sound (also used for arrival and off route), on or off
- **Pocket lock:** the padlock above the zoom buttons locks the touchscreen
  with the map still showing and updating; hold the bar at the bottom for a
  second to unlock
- **MENU:**
  - **Layers** — hillshade, contours, labels, POIs, buildings, UTM/MGRS grid,
    waypoints, tracks, slope angle (27° yellow · 30° orange · 35° red ·
    45°+ purple); map text size
  - **Find** — places, peaks, trails, water, POIs and your waypoints, nearest
    first; GO TO or SAVE
  - **Trip** — ten fields; tap one to choose what it shows: odometer,
    moving/stopped time, moving/overall average, max speed, ascent, descent,
    elevation (now, max, min), speed, heading, GPS accuracy, time of day,
    battery, sunrise, sunset, distance to next/destination, arrival time,
    time to destination, track length and points, trip start. DEFAULT FIELDS
    puts the original ten back; RESET TRIP zeroes the counters
  - **Hunt & Fish** — solunar times for a day (step through days): major
    periods (2 h around the moon overhead and underfoot) and minor periods
    (1 h around moonrise and moonset) on a 24-hour bar with night shaded,
    and a day rating from the moon phase, raised when a period falls near
    sunrise or sunset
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
  - **Weather** — the forecast for your position, the map centre or the
    destination you are navigating to: now (temperature, feels like,
    humidity, wind and gusts, pressure), a 24-hour chart of temperature and
    chance of rain, 7 days, and a warning line for thunderstorms or strong
    gusts in the next 48 h. Fetched over Wi-Fi from Open-Meteo (no account);
    the last forecast for each place is kept in `~/Navigator/weather.json`
    and shown offline with its age (OLD after 3 h). The place name comes
    from the map's name index
  - **Expedition** — for trips of several days on one charge: one track
    point every 5 / 10 / 15 / 30 / 60 min, each the best fix of a short
    window; the screen stays off (a tap shows the expedition page for 15 s:
    points, next point countdown, battery and an estimate of the time left).
    With SLEEP BETWEEN POINTS the tablet also suspends until 45 s before the
    next point (needs n564-linux boot v24 or later and its settings helper);
    if two wakes in a row bring no fix, sleeping is turned off and the GPS
    stays on. It starts a track if none is recording, stopping the track in
    the dock ends it, and it resumes by itself after a restart
  - **Maps** — download an area of 10 / 25 / 50 / 100 km around your
    position or the map centre: vector map (newest Protomaps build of
    OpenStreetMap), terrain and the FIND index, as three files in `~/Maps`.
    CHECK SIZE gives the real size first; progress and STOP while it runs.
    Each area already on the tablet shows its size, files and date, with
    UPDATE (same area from the newest build; terrain only if missing) and
    DELETE (two taps). New maps are used at once, no restart
  - **Satellites** — fix type, satellites used/seen, accuracy (±, with
    EXCELLENT ≤ 5 m, GOOD ≤ 10 m, FAIR ≤ 25 m, POOR), vertical accuracy,
    HDOP/PDOP, fix age, GPS and map elevation, signal bars
  - **Setup** (theme, brightness, units, coordinate format,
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

- **0.5.4** — faster drawing: panels are solid (no new transparent surface
  per panel per frame), translucent overlays reuse cached surfaces, and
  letter-spaced labels are built from cached glyphs. The map screen draws in
  about half the time; more with n564-linux's NEON pygame (update 2026-12-17a)
- **0.5.3** — the drive map's street and place names use Inter when it is
  installed (Debian fonts-inter)
- **0.5.2** — secondary and tertiary roads are drawn at their proper width; a
  simplified "drive" map style for in-car apps (roads, water and parks only,
  about 3x faster to draw)
- **0.5.1** — the brightness slider sets the level once the finger settles
  (no more crawling through every step)

- **0.5.0** — waypoint symbols (picker after MARK), proximity alarms with a
  sound, pocket lock, Hunt & Fish, trip computer fields you choose

- **0.4.0** — Weather, Expedition and Maps (download and update on the
  tablet) in the menu; accuracy details on the Satellites page; terrain from
  every downloaded area (not only the first file); `n564-mapmaker.py` no
  longer needs the `pmtiles` tool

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
Weather data by Open-Meteo.com (CC BY 4.0).
