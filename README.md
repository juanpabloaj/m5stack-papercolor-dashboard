# M5Stack PaperColor EzData Notes

<img width="600" height="867" alt="colorpaper" src="https://github.com/user-attachments/assets/927d1c29-6ee9-475f-82de-3cc41957a786" />


Unofficial project, not affiliated with M5Stack.

This repo contains notes and local test assets for pushing images to an M5Stack PaperColor device through M5Stack EzData2.

## Device Context

- Device: M5Stack PaperColor / M5Paper Color, SKU `C151`
- Display: 4-inch color e-paper
- Native image size: `400x600`
- The factory firmware supports remote image updates through EzData Mode.

## Display Palette (avoid dithering)

The panel is an **E Ink Spectra 6** (driver `ED2208`) with only six native
inks. The firmware quantizes every uploaded image to the nearest of these and
then diffuses the quantization error, so any other color renders grainy (the
"dirty color" look). Use only these exact values for flat fills and text and
they stay solid — a pixel that already equals a palette entry has zero error to
diffuse:

| Color  | RGB           | Hex       |
|--------|---------------|-----------|
| Black  | 0, 0, 0       | `#000000` |
| White  | 255, 255, 255 | `#ffffff` |
| Yellow | 255, 243, 56  | `#fff338` |
| Red    | 191, 0, 0     | `#bf0000` |
| Blue   | 0, 0, 255     | `#0000ff` |
| Green  | 67, 138, 28   | `#438a1c` |

Black/white/yellow/red/green match the M5GFX `Panel_ED2208.cpp` `epd_palette[]`
table, but **blue is the exception**: the M5GFX value `#6440ff` (100, 64, 255, a
violet-blue) visibly dithered on the real EzData render path. An on-device
swatch sweep showed pure blue `#0000ff` renders cleanest, so the EzData
image-display quantizer is not identical to M5GFX — verify inks on the actual
device. There is no native gray, cream, or orange — map those to black/white.

Two more rules keep flat fills solid: `papercolor/rendering.py` exposes these as
the `EPD_*` constants and uses them exclusively, and it sets `draw.fontmode =
"1"` so text is drawn without antialiasing (antialiased glyph edges are
off-palette tones the firmware would otherwise dither, the grain most visible as
white text on the blue fills).

## Rendering and fonts

`papercolor.rendering.render_dashboard(data, now)` returns a Pillow image from
a `DashboardData` snapshot and a timezone-aware local time. It does not load
configuration, contact services or save the PNG. The CLI handles those steps.

The bundled [Papercolor Sans](papercolor/fonts/OFL.txt) is a renamed subset
of Noto Sans Regular with Latin, Greek and Cyrillic glyphs. Task titles keep
their Unicode text. For other scripts set `DASHBOARD_TASK_FONT` to a local
TrueType/OpenType font with the needed glyphs, e.g. Noto Sans CJK for Japanese.
The renderer measures each line in pixels, uses up to two lines and abbreviates
long dates to leave room for the clock.

## EzData Image Upload

The EzData2 HTTP file upload endpoint is:

```sh
https://ezdata2.m5stack.com/api/v2/device/uploadDeviceFile
```

The request must be `multipart/form-data`.

Required fields:

- `deviceToken`: the PaperColor EzData token
- `name`: must be `image` for the PaperColor factory/user demo firmware
- `file`: the image file

The token is stored locally in `.env`:

```sh
TOKEN=...
DEVICE_ID=...
WEATHER_LAT=...
WEATHER_LON=...
WEATHER_LOCATION=...
WEATHER_TIMEZONE=...
TODOIST_API_TOKEN=...
TODOIST_QUERY="overdue | today"
TODOIST_TASK_LIMIT=50
PAPERCOLOR_BASE_URL=http://192.168.4.1
BATTERY_LOG=battery_log.csv
BATTERY_CONNECT_TIMEOUT_SECONDS=3
BATTERY_MAX_TIME_SECONDS=8
HTTP_RETRIES=3
HTTP_RETRY_DELAY_SECONDS=1
HTTP_TIMEOUT_SECONDS=10
DASHBOARD_TASK_FONT=
DASHBOARD_CACHE_DIR=.papercolor-cache
```

Do not commit `.env`.

## Upload Command

Generate or prepare a `400x600` PNG/JPG/BMP, then upload it like this:

```sh
set -a
source .env
set +a

curl -sS -X POST 'https://ezdata2.m5stack.com/api/v2/device/uploadDeviceFile' \
  -F "deviceToken=${TOKEN}" \
  -F "name=image" \
  -F "file=@papercolor_ezdata_image_field.png;type=image/png" \
  -w '\nHTTP_STATUS:%{http_code}\n'
```

The included `generate_dashboard.py` script creates a `400x600` dashboard PNG.
It reads location settings from `.env` and shows a three-day Open-Meteo forecast.
Rain percentages are paired with the first hour of peak probability. Today
includes only remaining hourly samples and shows `--` if none are available.
Future days can fall back to a daily maximum without an hour.

The air card uses the consolidated Open-Meteo US AQI for its
[category](https://www.airnow.gov/aqi/aqi-basics/) and panel color. PM2.5
concentration is shown separately in µg/m³. Forecast
rows still show hourly PM2.5 ranges and peak times.

The script queries Todoist with `TODOIST_QUERY` for tasks due today or overdue.
Tasks are sorted by due time/date, overdue tasks are marked in red with `!`, and
the header keeps `TASKS` on the left and the counts on the right. When seven
of twelve tasks fit after wrapping, the counts read `5 hidden · 12 pending`.
The total includes visible tasks. When every task fits, only the total
appears, e.g. `6 pending`.
`TODOIST_TASK_LIMIT` now controls page size. All pages are fetched before
filtering, sorting and measuring. An unavailable list does not report zero.

The strip under the date shows the first sunrise or sunset session that
has not fully ended. The segments are labels in chronological order, not
proportional lengths. A triangle marks the active segment at image generation
time. The morning sequence is blue then golden, reversed in the evening.
Both intervals use black text on white until **less than two hours** remain
before the displayed sunrise or sunset. Exactly two hours before the event
the strip is still neutral. Both backgrounds stay colored through the last
phase, then the next event takes over.

Boundaries are approximate, anchored to Open-Meteo sunrise/sunset using
[NOAA solar geometry](https://gml.noaa.gov/grad/solcalc/solareqns.PDF)
and the [photographic altitude bands](https://astral.readthedocs.io/en/latest/package.html#astral.sun.blue_hour)
of −6° to −4° and −4° to +6°. Terrain and cloud cover can change observed light.
Without a complete window the colored strip is omitted. A short phase can pass
between refreshes. Both the generator and device need to refresh to see it.

```sh
uv run python generate_dashboard.py
```

To generate and upload the image to EzData in one step:

```sh
uv run python generate_dashboard.py --upload
```

Partial data is enough to publish, including a successful Todoist response
with no pending tasks. If no source supplies fresh displayable data, `--upload`
exits with status `3` before replacing the local PNG or contacting EzData.
Without `--upload`, a local preview is still generated. Upload failures,
including an EzData JSON response whose `code` is not `200`, exit with status `2`.

### Scheduled refreshes

Weather, air quality and Todoist run concurrently. `HTTP_RETRIES` is the total
number of attempts per request. Transient failures use exponential backoff
with random jitter starting at `HTTP_RETRY_DELAY_SECONDS` (default 1 second)
and capped at 30 seconds. A numeric `Retry-After` up to 30 seconds is honored.
A longer or date-based delay ends the attempt sequence for this run.
`HTTP_TIMEOUT_SECONDS` overrides the socket timeout for each request.
Without an override, downloads use 10 seconds and uploads use 20 seconds.
Existing `.env` values take precedence over these defaults.

Each run requests fresh data first. A failed section can use a validated
response from the same local day and the same provider settings. Cached
sections are named in the header. Maximum ages are 60 minutes for weather,
30 minutes for air quality and 10 minutes for Todoist. Future rain peaks
and overdue labels are recalculated at render time. If every source fails,
even a warm cache cannot trigger a publication.

`--upload` skips an unchanged image for the same device. It compares the
rendered pixels except for the update clock, so the displayed time records
the last published change. Only a successful EzData response updates this
record. Use `--force-upload` to republish after a reset or a manual image
change. It still requires live data.

The default `.papercolor-cache/` is ignored by Git. It contains local JSON
files with weather data, task titles, due information and priority. Keep it
private. Expiration limits reuse, not retention. Delete the directory to
clear state, or set `DASHBOARD_CACHE_DIR=` to disable storage, fallback and
deduplication. Keep any custom directory outside source control.

### Offline checks

After installing dependencies, run the regression tests without credentials or network access:

```sh
uv run python -m unittest discover -s tests -v
```

Render the synthetic layout fixture locally without using `.env` or the device:

```sh
PYTHONPATH=tests uv run python -c 'from test_rendering import sample, NOW
from papercolor.rendering import render_dashboard
render_dashboard(sample(), NOW).save("preview.png")'
```

### EzData response

A successful response looks like:

```json
{
  "code": 200,
  "msg": "OK",
  "data": {
    "deviceToken": "...",
    "value": "https://ezdata2-oss-dev.m5stack.com/.../image/image_....png",
    "name": "image"
  }
}
```

## Important Finding

The public EzData API docs show the file upload API and examples using
`deviceFile`, but the PaperColor firmware in `m5stack/M5PaperColor-UserDemo`
tracks the active image field as `image`.

Using `name=deviceFile` uploads successfully, but the PaperColor firmware may
not treat it as the current display image. Use:

```sh
-F "name=image"
```

## Polling Behavior

From `m5stack/M5PaperColor-UserDemo`:

- While the device is awake and connected, the EzData daemon queries EzData
  every `5` seconds.
- The UI setting named `Interval` is stored as minutes. The default is `60`.
- In low-power mode, the device can sleep between refreshes and wake according
  to the configured interval.

In normal EzData Mode, a newly uploaded `image` field should appear after the
device's next polling/update cycle.

## Battery Logging

The factory firmware exposes battery voltage on the local API:

```sh
/api/battery
```

Use `log_battery.sh` to append one battery sample to a CSV file:

```sh
./log_battery.sh
```

Default output:

```sh
battery_log.csv
```

Each row contains:

```csv
timestamp,status,voltage_mv,percent,error
```

`status=ok` means a battery sample was captured. `status=unreachable` usually
means the device is asleep, powered off, or unavailable on the local network.
This is expected when Low Power Mode is working.

To sample every 5 minutes for a few hours, leave this running:

```sh
while true; do ./log_battery.sh; sleep 300; done
```

The percentage is an approximation derived from the voltage curve used by the
factory web UI. For the local API to work, this machine must be able to reach
the PaperColor local web server, usually `http://192.168.4.1` when connected to
the device AP.

## Extending Battery Life

With the official/factory firmware, battery life depends mostly on whether the
ESP32-S3 stays awake with Wi-Fi active or sleeps between refreshes.

Use the web UI settings:

- Enable `Low Power Mode`.
- Enable `Auto Slideshow`.
- Set `Interval` to the desired wake cadence, for example `60` minutes.
- Disconnect clients from the PaperColor AP or close the local web UI. The
  firmware keeps the device awake while AP clients are connected.

In this mode the firmware should wake on schedule, refresh the image, then power
off/sleep again. Avoid manual double-press shutdown because the UI notes that it
disables auto wake.

Observed active-mode discharge can be on the order of hours because the device
keeps Wi-Fi, EzData/MQTT, and the web server active. Low Power Mode should reduce
the average current by making the device unavailable between wake windows; in the
battery log this appears as `status=unreachable` rows while the device sleeps.

## Future Improvements

- Include battery status in generated images. The factory firmware exposes
  battery voltage through its local web API at `/api/battery`, and the web UI
  converts that voltage to an approximate percentage. Without firmware changes,
  battery status would need to be fetched externally, rendered into the image,
  and uploaded again through EzData.

## Useful Sources

- PaperColor docs: https://docs.m5stack.com/en/core/PaperColor
- Factory firmware guide: https://docs.m5stack.com/en/guide/display_device/papercolor/usage
- EzData2 API docs: https://docs.m5stack.com/en/guide/ezdata/ezdata_v2_protocol
- Firmware/demo repo: https://github.com/m5stack/M5PaperColor-UserDemo
- Open-Meteo forecast API: https://open-meteo.com/en/docs
- Open-Meteo air quality API: https://open-meteo.com/en/docs/air-quality-api
- Todoist API docs: https://developer.todoist.com/api/v1/
