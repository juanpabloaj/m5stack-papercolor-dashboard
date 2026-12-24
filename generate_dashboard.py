from __future__ import annotations

import argparse
import json
import logging
import math
import os
import random
import time as time_module
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from papercolor.cache import LocalState, fingerprint
from papercolor.light import next_window
from papercolor.models import (
    AirQuality, DashboardData, DayAir, DayWeather, TodoistTask, Weather,
)
from papercolor.rendering import content_digest, render_dashboard

OUT = Path("papercolor_dashboard_test.png")
FORECAST_DAYS = 3

logger = logging.getLogger("papercolor_dashboard")


class MissingConfig(Exception):
    """Raised when a required environment variable is absent."""


class NoDashboardData(Exception):
    """No provider returned anything that can be displayed."""


def load_dotenv(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise MissingConfig(f"Missing required environment variable: {name}")
    return value


def http_retries() -> int:
    return int(os.environ.get("HTTP_RETRIES", "3"))


def http_retry_delay_seconds() -> float:
    return float(os.environ.get("HTTP_RETRY_DELAY_SECONDS", "1"))


def http_timeout_seconds(default: int = 10) -> int:
    return int(os.environ.get("HTTP_TIMEOUT_SECONDS", str(default)))


def display_safe(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def weather_label(code: int) -> str:
    labels = {
        0: "Clear",
        1: "Mostly clear",
        2: "Partly cloudy",
        3: "Cloudy",
        45: "Fog",
        48: "Rime fog",
        51: "Drizzle",
        53: "Drizzle",
        55: "Drizzle",
        61: "Rain",
        63: "Rain",
        65: "Heavy rain",
        71: "Snow",
        73: "Snow",
        75: "Heavy snow",
        80: "Showers",
        81: "Showers",
        82: "Heavy showers",
        95: "Storm",
        96: "Storm",
        99: "Heavy storm",
    }
    return labels.get(code, "Variable")


def next_solar_event(
    daily: dict, now: datetime
) -> tuple[str | None, str | None]:
    events: list[tuple[datetime, str]] = []
    for raw_time in daily.get("sunrise") or []:
        if not raw_time:
            continue
        parsed = datetime.fromisoformat(raw_time)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=now.tzinfo)
        events.append((parsed, "sunrise"))
    for raw_time in daily.get("sunset") or []:
        if not raw_time:
            continue
        parsed = datetime.fromisoformat(raw_time)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=now.tzinfo)
        events.append((parsed, "sunset"))

    future_events = sorted(event for event in events if event[0] > now)
    if not future_events:
        return None, None
    event_time, label = future_events[0]
    return event_time.strftime("%H:%M"), label


def _bucket_hourly_by_day(
    hourly: dict, value_key: str, now: datetime, num_days: int = FORECAST_DAYS
) -> dict[date, list[tuple[datetime, float]]]:
    """Group Open-Meteo hourly samples into per-day buckets (today onward).

    Drops missing values and any of today's samples that are already in the
    past, normalizing every timestamp to ``now``'s timezone.
    """
    times = hourly.get("time") or []
    values = hourly.get(value_key) or []
    today = now.date()
    buckets: dict[date, list[tuple[datetime, float]]] = {
        date.fromordinal(today.toordinal() + offset): []
        for offset in range(num_days)
    }

    for raw_time, raw_value in zip(times, values):
        if raw_value is None:
            continue

        parsed = datetime.fromisoformat(raw_time)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=now.tzinfo)
        parsed = parsed.astimezone(now.tzinfo)
        if parsed.date() == today and parsed < now:
            continue
        if parsed.date() not in buckets:
            continue

        buckets[parsed.date()].append((parsed, raw_value))

    return buckets


def rain_probability_summary(
    hourly: dict, now: datetime
) -> dict[date, tuple[int, str | None]]:
    if not (hourly.get("time") and hourly.get("precipitation_probability")):
        return {}

    buckets = _bucket_hourly_by_day(hourly, "precipitation_probability", now)

    summary: dict[date, tuple[int, str | None]] = {}
    for day, points in buckets.items():
        if not points:
            continue
        peak_time, value = max(points, key=lambda point: point[1])
        probability = round(value)
        summary[day] = (
            probability,
            peak_time.strftime("%Hh") if probability else None,
        )

    return summary


def daily_rain_probability(daily: dict, index: int) -> int | None:
    values = daily.get("precipitation_probability_max")
    if not values or len(values) <= index or values[index] is None:
        return None
    return round(values[index])


def fetch_weather(now: datetime, state: LocalState) -> tuple[Weather, bool]:
    lat = required_env("WEATHER_LAT")
    lon = required_env("WEATHER_LON")
    location = required_env("WEATHER_LOCATION")
    timezone = required_env("WEATHER_TIMEZONE")

    params = {
        "latitude": lat,
        "longitude": lon,
        "current": ",".join(
            [
                "temperature_2m",
                "weather_code",
            ]
        ),
        "daily": ",".join(
            [
                "weather_code",
                "temperature_2m_max",
                "temperature_2m_min",
                "precipitation_probability_max",
                "sunrise",
                "sunset",
            ]
        ),
        "hourly": "precipitation_probability",
        "timezone": timezone,
        "forecast_days": str(FORECAST_DAYS),
    }
    return state.resolve(
        "weather", now, 60, fingerprint(params, now.date().isoformat()),
        lambda: request_json("https://api.open-meteo.com/v1/forecast", params=params),
        lambda data: parse_weather(data, now, location, float(lat)),
    )


def parse_weather(
    data: dict, now: datetime, location: str, latitude: float | None = None
) -> Weather:
    current = data["current"]
    daily = data["daily"]
    rain_summary = rain_probability_summary(data.get("hourly", {}), now)
    daily_dates = daily.get("time") or []
    days: list[DayWeather] = []
    for index in range(min(FORECAST_DAYS, len(daily_dates))):
        day = date.fromisoformat(daily_dates[index])
        rain_prob, rain_hour = rain_summary.get(day, (None, None))
        # Today's full-day maximum may refer to rain that already passed.
        if rain_prob is None and day > now.date():
            rain_prob = daily_rain_probability(daily, index)
        days.append(
            DayWeather(
                day=day,
                condition=weather_label(int(daily["weather_code"][index])),
                low=round(daily["temperature_2m_min"][index]),
                high=round(daily["temperature_2m_max"][index]),
                rain_prob=rain_prob,
                rain_hour=rain_hour,
            )
        )
    next_solar_time, next_solar_label = next_solar_event(daily, now)
    return Weather(
        location=location,
        current_c=round(current["temperature_2m"]),
        condition=weather_label(int(current["weather_code"])),
        days=tuple(days),
        next_solar_time=next_solar_time,
        next_solar_label=next_solar_label,
        light=next_window(daily, now, latitude) if latitude is not None else None,
    )


def urlopen_with_retries(
    req: urllib.request.Request, *, timeout: int
) -> bytes:
    retryable_statuses = {429, 500, 502, 503, 504}
    attempts = max(1, http_retries())
    delay = max(0.0, http_retry_delay_seconds())
    for attempt in range(1, attempts + 1):
        retry_after = 0
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code not in retryable_statuses or attempt == attempts:
                raise
            reason = str(exc.code)
            header = exc.headers.get("Retry-After") if exc.headers else None
            if header:
                # Avoid retrying early or blocking a scheduled run for minutes.
                if not header.isdecimal() or int(header) > 30:
                    raise
                retry_after = int(header)
            exc.close()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt == attempts:
                raise
            reason = type(exc).__name__

        wait = max(retry_after, random.uniform(0, min(delay, 30)))
        logger.warning(
            "HTTP retry %d/%d for %s in %.2fs (%s)",
            attempt, attempts, req.host, wait, reason,
        )
        time_module.sleep(wait)
        delay = min(30, delay * 2)
    raise AssertionError("unreachable")


def request_json(
    url: str,
    *,
    token: str | None = None,
    method: str = "GET",
    params: dict[str, str] | None = None,
    form: dict[str, str] | None = None,
) -> dict:
    if params:
        url += "?" + urllib.parse.urlencode(params)

    headers = {"User-Agent": "papercolor-dashboard/0.1"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"

    req = urllib.request.Request(
        url, data=data, headers=headers, method=method
    )
    return json.loads(
        urlopen_with_retries(req, timeout=http_timeout_seconds()).decode(
            "utf-8"
        )
    )


def fetch_air_quality(now: datetime, state: LocalState) -> tuple[AirQuality, bool]:
    params = {
        "latitude": required_env("WEATHER_LAT"),
        "longitude": required_env("WEATHER_LON"),
        "current": "us_aqi,pm2_5",
        "hourly": "pm2_5",
        "forecast_days": str(FORECAST_DAYS),
        "timezone": required_env("WEATHER_TIMEZONE"),
    }
    url = "https://air-quality-api.open-meteo.com/v1/air-quality"
    return state.resolve(
        "air", now, 30, fingerprint(params, now.date().isoformat()),
        lambda: request_json(url, params=params),
        lambda data: parse_air_quality(data, now),
    )


def parse_air_quality(data: dict, now: datetime) -> AirQuality:
    current = data.get("current", {})
    aqi = current.get("us_aqi")
    rounded_aqi = round(aqi) if aqi is not None else None
    pm25 = current.get("pm2_5")
    if pm25 is not None and not math.isfinite(pm25):
        raise ValueError("Invalid PM2.5 reading")
    hourly = data.get("hourly", {})
    days = {
        day: DayAir(
            pm25_min=summary["min"],
            pm25_max=summary["max"],
            pm25_peak_hour=summary["peak_hour"],
        )
        for day, summary in daily_pm25_summary(hourly, now).items()
    }
    if rounded_aqi is None and pm25 is None and not days:
        raise ValueError("No air quality readings")
    return AirQuality(
        aqi=rounded_aqi,
        pm25=pm25,
        days=days,
    )


def summarize_pm25_points(
    points: list[tuple[datetime, float]],
) -> dict[str, int | str] | None:
    if not points:
        return None
    min_value = round(min(value for _, value in points))
    peak_time, max_value = max(points, key=lambda item: item[1])
    return {
        "min": min_value,
        "max": round(max_value),
        "peak_hour": peak_time.strftime("%H:%M"),
    }


def daily_pm25_summary(
    hourly: dict, now: datetime
) -> dict[date, dict[str, int | str]]:
    buckets = _bucket_hourly_by_day(hourly, "pm2_5", now)
    summary: dict[date, dict[str, int | str]] = {}
    for day, raw_points in buckets.items():
        day_points = [(dt, float(value)) for dt, value in raw_points]
        day_summary = summarize_pm25_points(day_points)
        if day_summary is not None:
            summary[day] = day_summary
    return summary


def parse_todoist_due(
    due: dict, now: datetime
) -> tuple[datetime, str, bool] | None:
    yesterday = date.fromordinal(now.date().toordinal() - 1)

    due_datetime = due.get("datetime")
    due_date = due.get("date")
    if due_datetime:
        parsed = datetime.fromisoformat(due_datetime.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=now.tzinfo)
        parsed = parsed.astimezone(now.tzinfo)
        label = "yesterday" if parsed.date() == yesterday else "overdue"
        if parsed.date() == now.date():
            label = parsed.strftime("%H:%M")
        return parsed, label, parsed < now

    if due_date:
        if "T" in due_date:
            parsed = datetime.fromisoformat(due_date)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=now.tzinfo)
            parsed = parsed.astimezone(now.tzinfo)
            label = "yesterday" if parsed.date() == yesterday else "overdue"
            if parsed.date() == now.date():
                label = parsed.strftime("%H:%M")
            return parsed, label, parsed < now

        parsed_date = date.fromisoformat(due_date)
        parsed = datetime.combine(parsed_date, time.min, tzinfo=now.tzinfo)
        if parsed_date < now.date():
            label = (
                "yesterday"
                if parsed_date == yesterday
                else parsed_date.strftime("%d/%m")
            )
            return parsed, label, True
        if parsed_date == now.date():
            return parsed, "today", False
        return parsed, parsed_date.strftime("%d/%m"), False

    return None


def fetch_todoist_tasks(
    now: datetime, state: LocalState
) -> tuple[list[TodoistTask], bool]:
    token = required_env("TODOIST_API_TOKEN")
    params = {
        "query": os.environ.get("TODOIST_QUERY", "overdue | today"),
        "lang": "en",
        "limit": os.environ.get("TODOIST_TASK_LIMIT", "50"),
    }

    def request_tasks() -> dict:
        # The title needs the full filtered count, not just the first page.
        results = []
        seen = set()
        page = params
        while True:
            data = request_json(
                "https://api.todoist.com/api/v1/tasks/filter", token=token, params=page
            )
            if not isinstance(data.get("results"), list):
                raise ValueError("Missing or invalid Todoist results")
            results.extend(
                {k: task[k] for k in ("content", "due", "priority") if k in task}
                for task in data["results"]
            )
            cursor = data.get("next_cursor")
            if not cursor:
                return {"results": results}
            if cursor in seen:
                raise ValueError("Repeated Todoist cursor")
            seen.add(cursor)
            page = {**params, "cursor": cursor}

    return state.resolve(
        "tasks", now, 10,
        fingerprint("all-pages", token, params, str(now.tzinfo), now.date().isoformat()),
        request_tasks, lambda data: parse_todoist_tasks(data, now),
    )


def parse_todoist_tasks(data: dict, now: datetime) -> list[TodoistTask]:
    tasks: list[TodoistTask] = []
    if not isinstance(data.get("results"), list):
        raise ValueError("Missing or invalid Todoist results")
    for item in data["results"]:
        due = item.get("due") or {}
        parsed_due = parse_todoist_due(due, now)
        if parsed_due is None:
            continue
        sort_at, due_label, overdue = parsed_due
        if sort_at.date() > now.date():
            continue
        tasks.append(
            TodoistTask(
                content=display_safe(item.get("content", "").strip()),
                due_label=due_label,
                sort_at=sort_at,
                overdue=overdue,
                priority=int(item.get("priority", 1)),
            )
        )
    return sorted(tasks, key=lambda task: task.sort_at)


def upload_to_ezdata(image_path: Path) -> dict:
    token = required_env("TOKEN")
    boundary = "----papercolor-dashboard-boundary"
    chunks: list[bytes] = []

    def add_field(name: str, value: str) -> None:
        chunks.extend(
            [
                f"--{boundary}\r\n".encode("utf-8"),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(
                    "utf-8"
                ),
                value.encode("utf-8"),
                b"\r\n",
            ]
        )

    add_field("deviceToken", token)
    add_field("name", "image")
    chunks.extend(
        [
            f"--{boundary}\r\n".encode("utf-8"),
            (
                'Content-Disposition: form-data; name="file"; '
                f'filename="{image_path.name}"\r\n'
                "Content-Type: image/png\r\n\r\n"
            ).encode("utf-8"),
            image_path.read_bytes(),
            b"\r\n",
            f"--{boundary}--\r\n".encode("utf-8"),
        ]
    )

    req = urllib.request.Request(
        "https://ezdata2.m5stack.com/api/v2/device/uploadDeviceFile",
        data=b"".join(chunks),
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "papercolor-dashboard/0.1",
        },
        method="POST",
    )
    return json.loads(
        urlopen_with_retries(
            req, timeout=http_timeout_seconds(default=20)
        ).decode("utf-8")
    )


def collect_data(now: datetime, state: LocalState) -> DashboardData:
    sources = {
        "weather": fetch_weather,
        "air": fetch_air_quality,
        "tasks": fetch_todoist_tasks,
    }
    values = {}
    cached = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {
            name: pool.submit(fetch, now, state) for name, fetch in sources.items()
        }
        for name, future in futures.items():
            try:
                values[name], from_cache = future.result()
                if from_cache:
                    cached.append(name)
            except Exception as exc:
                logger.warning("Could not fetch %s: %s", name, exc)

    tasks = values.get("tasks")
    return DashboardData(
        location=os.environ.get("WEATHER_LOCATION", ""),
        weather=values.get("weather"),
        air=values.get("air", AirQuality(None, None, {})),
        tasks=tuple(tasks) if tasks is not None else None,
        cached=tuple(cached),
    )


def generate_dashboard(state: LocalState, *, require_data: bool = False) -> tuple[Path, str]:
    now = datetime.now(ZoneInfo(required_env("WEATHER_TIMEZONE")))
    data = collect_data(now, state)
    if require_data and not data.has_live_data():
        raise NoDashboardData("No live data available, skipping EzData upload")

    task_font = os.environ.get("DASHBOARD_TASK_FONT")
    face = Path(task_font).expanduser().read_bytes() if task_font else None
    img = render_dashboard(data, now, task_face=face)
    img.save(OUT)
    return OUT.resolve(), content_digest(img)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate a PaperColor dashboard image."
    )
    parser.add_argument(
        "--upload",
        action="store_true",
        help="Upload the generated image to EzData.",
    )
    parser.add_argument(
        "--force-upload", action="store_true",
        help="Publish even if the visible content is unchanged (implies --upload).",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    try:
        load_dotenv()
        directory = os.environ.get("DASHBOARD_CACHE_DIR", ".papercolor-cache")
        state = LocalState(Path(directory).expanduser() if directory else None)
        upload = args.upload or args.force_upload
        image_path, digest = generate_dashboard(state, require_data=upload)
        logger.info("Dashboard generated: %s", image_path)
        if upload:
            signature = fingerprint(required_env("TOKEN"), digest)
            previous = state.read("upload").get("signature")
            if not args.force_upload and previous == signature:
                logger.info("Dashboard unchanged, skipping EzData upload")
                return
            try:
                result = upload_to_ezdata(image_path)
            except (
                TimeoutError,
                urllib.error.URLError,
                OSError,
                json.JSONDecodeError,
            ) as exc:
                logger.error("Could not upload image to EzData: %s", exc)
                raise SystemExit(2) from exc
            if not isinstance(result, dict):
                logger.error("Invalid EzData upload response")
                raise SystemExit(2)
            code = result.get("code")
            msg = result.get("msg")
            if code == 200:
                state.write("upload", {"signature": signature})
                logger.info(
                    "Image uploaded to EzData (code=%s msg=%s)", code, msg
                )
            else:
                logger.error(
                    "EzData rejected the upload (code=%s msg=%s)", code, msg
                )
                raise SystemExit(2)
    except NoDashboardData as exc:
        logger.error("%s", exc)
        raise SystemExit(3) from exc
    except MissingConfig as exc:
        raise SystemExit(str(exc))


if __name__ == "__main__":
    main()
