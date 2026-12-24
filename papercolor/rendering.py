from __future__ import annotations

import hashlib
from datetime import date, datetime

from PIL import Image, ImageDraw, ImageFont

from .light import LightWindow
from .models import AirQuality, DashboardData, TodoistTask, Weather
from .typography import BUNDLED, ellipsize, font, task_lines, width

WIDTH = 400
HEIGHT = 600

# E Ink Spectra 6 palette for the PaperColor panel (ED2208). The device
# quantizes every uploaded image to 6 inks and diffuses the error (the grainy
# "dirty color" look); a pixel already equal to an ink anchor has zero error, so
# flat fills stay solid. Black/white/yellow/red/green are the M5GFX
# Panel_ED2208.cpp epd_palette[] values. BLUE is the exception: the M5GFX value
# (100,64,255, a violet-blue) visibly dithered on the real EzData render path, so
# its quantizer's blue anchor differs from M5GFX's. An on-device swatch sweep
# showed pure blue (0,0,255) renders cleanest, so we use that. No gray/cream.
EPD_BLACK = "#000000"   # 0, 0, 0
EPD_WHITE = "#ffffff"   # 255, 255, 255
EPD_YELLOW = "#fff338"  # 255, 243, 56
EPD_RED = "#bf0000"     # 191, 0, 0
EPD_BLUE = "#0000ff"    # 0, 0, 255 — tuned on-device (M5GFX 100,64,255 dithered)
EPD_GREEN = "#438a1c"   # 67, 138, 28


def aqi_style(aqi: int | None) -> tuple[str, str, str]:
    """US AQI category, card fill and text color in the panel's palette."""
    if aqi is None:
        return "--", EPD_WHITE, EPD_BLACK
    if aqi <= 50:
        return "Good", EPD_GREEN, EPD_WHITE
    if aqi <= 100:
        return "Moderate", EPD_YELLOW, EPD_BLACK
    if aqi <= 150:
        return "U. sensitive groups", EPD_WHITE, EPD_RED
    if aqi <= 200:
        return "Unhealthy", EPD_RED, EPD_WHITE
    if aqi <= 300:
        return "Very unhealthy", EPD_RED, EPD_WHITE
    return "Hazardous", EPD_BLACK, EPD_WHITE


RAIN_CHIP_THRESHOLD = 50


def temp_chip_style(temp_c: int | None) -> tuple[str, str | None]:
    """Return (text_color, fill) for a temperature value, by band.

    A fill of None means the value sits plainly on the page (black on white),
    so mild days stay clean and only extremes light up. The four bands map to
    the panel's native inks, so fills stay solid instead of grainy:
    blue <10, none 10-19, yellow 20-29, red >=30.
    """
    if temp_c is None:
        return EPD_BLACK, None
    if temp_c < 10:
        return EPD_WHITE, EPD_BLUE
    if temp_c < 20:
        return EPD_BLACK, None
    if temp_c < 30:
        return EPD_BLACK, EPD_YELLOW
    return EPD_WHITE, EPD_RED


def temp_style(temp_c: int | None) -> tuple[str, str]:
    """(card_fill, text_color) for the big current-temperature card."""
    fg, bg = temp_chip_style(temp_c)
    return (bg if bg is not None else EPD_WHITE), fg


def pm_chip_style(value: float | None) -> tuple[str, str | None]:
    """Return (text_color, fill) for a PM2.5 value drawn as an inline chip.

    Highlight forecast concentrations independently of the current US AQI:
    no fill <=35.4, yellow <=55.4, red above.
    """
    if value is None or value <= 35.4:
        return EPD_BLACK, None
    if value <= 55.4:
        return EPD_BLACK, EPD_YELLOW
    return EPD_WHITE, EPD_RED


def draw_text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    size: int,
    color: str = EPD_BLACK,
    bold: bool = False,
) -> None:
    draw.text(xy, text, fill=color, font=font(size))
    if bold:
        draw.text((xy[0] + 1, xy[1]), text, fill=color, font=font(size))


def draw_text_at_visible_top(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    size: int,
    color: str,
    bold: bool = False,
) -> None:
    bbox = draw.textbbox((0, 0), text, font=font(size))
    draw_text(draw, (xy[0] - bbox[0], xy[1] - bbox[1]), text, size, color, bold)


def centered_text_at_y(
    draw: ImageDraw.ImageDraw,
    x0: int,
    x1: int,
    y: int,
    text: str,
    size: int,
    color: str,
    bold: bool = False,
) -> None:
    f = font(size)
    bbox = draw.textbbox((0, 0), text, font=f)
    x = x0 + (x1 - x0 - (bbox[2] - bbox[0])) // 2
    draw_text(draw, (x, y), text, size, color, bold)


def draw_centered_stack(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    lines: list[tuple[str, int, str, bool]],
    gap: int = 4,
) -> None:
    measured = []
    total_height = 0
    for text, size, color, bold in lines:
        f = font(size)
        bbox = draw.textbbox((0, 0), text, font=f)
        width = bbox[2] - bbox[0]
        height = bbox[3] - bbox[1]
        measured.append((text, size, color, bold, bbox, width, height))
        total_height += height

    total_height += gap * max(0, len(measured) - 1)
    y = box[1] + (box[3] - box[1] - total_height) // 2
    for text, size, color, bold, bbox, width, height in measured:
        x = box[0] + (box[2] - box[0] - width) // 2
        draw_text(draw, (x - bbox[0], y - bbox[1]), text, size, color, bold)
        y += height + gap


def card(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    fill: str = EPD_WHITE,
    outline: str = EPD_BLACK,
) -> None:
    draw.rounded_rectangle(box, radius=8, fill=fill, outline=outline, width=2)


# --- Forecast rows ----------------------------------------------------------
# Each day is one full-width row laid out as a column grid. Numeric data is
# drawn as "chips": a token sitting on a rounded native-color fill (white/black
# text for contrast), so temperature/rain/air severity reads at a glance.
# A token is (text, text_color, fill); a fill of None means plain text.

FORECAST_SIZE = 16
CHIP_PADX = 4      # chip horizontal padding
CHIP_H = 21        # uniform chip height
CHIP_R = 7         # chip corner radius (rounded, not a full pill)
CHIP_GAP = 0       # gap between tokens within one field

WEEKDAY_ABBR = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]

SHORT_COND = {
    "Mostly clear": "Clear",
    "Partly cloudy": "Cloudy",
    "Heavy showers": "Showers",
    "Heavy rain": "Rain",
    "Heavy snow": "Snow",
    "Heavy storm": "Storm",
    "Rime fog": "Fog",
}


def cond_tokens(condition: str) -> list[tuple[str, str, str | None]]:
    return [(SHORT_COND.get(condition, condition), EPD_BLACK, None)]


def temp_tokens(low: int, high: int) -> list[tuple[str, str, str | None]]:
    low_fg, low_bg = temp_chip_style(low)
    high_fg, high_bg = temp_chip_style(high)
    return [
        (f"{low}°", low_fg, low_bg),
        ("/", EPD_BLACK, None),
        (f"{high}°", high_fg, high_bg),
    ]


def rain_tokens(
    prob: int | None, hour: str | None
) -> list[tuple[str, str, str | None]]:
    if prob is None:
        return [("--", EPD_BLACK, None)]
    text = f"{prob}% {hour}" if hour else f"{prob}%"
    if prob >= RAIN_CHIP_THRESHOLD:
        return [(text, EPD_WHITE, EPD_BLUE)]
    return [(text, EPD_BLACK, None)]


def pm_tokens(
    low: int | None, high: int | None, peak_hour: str | None
) -> list[tuple[str, str, str | None]]:
    if low is None or high is None:
        return [("PM2.5 n/a", EPD_BLACK, None)]
    low_fg, low_bg = pm_chip_style(low)
    high_fg, high_bg = pm_chip_style(high)
    # The peak hour is *when* the max happens, so it shares the max's chip.
    high_text = f"{high} {peak_hour[:2]}h" if peak_hour else f"{high}"
    return [
        (f"{low}", low_fg, low_bg),
        ("-", EPD_BLACK, None),
        (high_text, high_fg, high_bg),
    ]


def token_width(
    draw: ImageDraw.ImageDraw, token: tuple[str, str, str | None]
) -> int:
    text, _, fill = token
    bbox = draw.textbbox((0, 0), text, font=font(FORECAST_SIZE))
    return (bbox[2] - bbox[0]) + (2 * CHIP_PADX if fill is not None else 0)


def field_width(
    draw: ImageDraw.ImageDraw, tokens: list[tuple[str, str, str | None]]
) -> int:
    return sum(token_width(draw, t) for t in tokens) + CHIP_GAP * (
        len(tokens) - 1
    )


def draw_chip_token(
    draw: ImageDraw.ImageDraw,
    x: float,
    ym: float,
    token: tuple[str, str, str | None],
) -> float:
    """Draw one token, left ink edge at x, vertically centered on mid-line ym.

    Vertical centering uses anchor="?m" (font metrics), so a descender such as
    the 'y' in Cloudy never shifts a token relative to an all-digit one.
    Returns the advance width.
    """
    text, fg, fill = token
    bbox = draw.textbbox((0, 0), text, font=font(FORECAST_SIZE))
    width = bbox[2] - bbox[0]
    if fill is not None:
        draw.rounded_rectangle(
            (x, ym - CHIP_H / 2, x + width + 2 * CHIP_PADX, ym + CHIP_H / 2),
            radius=CHIP_R,
            fill=fill,
        )
        draw.text(
            (x + CHIP_PADX, ym),
            text,
            fill=fg,
            font=font(FORECAST_SIZE),
            anchor="lm",
        )
        return width + 2 * CHIP_PADX
    draw.text((x, ym), text, fill=fg, font=font(FORECAST_SIZE), anchor="lm")
    return width


def draw_field(
    draw: ImageDraw.ImageDraw,
    column: tuple[float, float],
    ym: float,
    tokens: list[tuple[str, str, str | None]],
    align: str = "center",
) -> None:
    x0, x1 = column
    width = field_width(draw, tokens)
    x = x0 if align == "left" else x0 + (x1 - x0 - width) / 2
    for token in tokens:
        x += draw_chip_token(draw, x, ym, token) + CHIP_GAP


def draw_day_label(
    draw: ImageDraw.ImageDraw, x: int, ym: float, day: str
) -> None:
    for dx in (0, 1):  # faux-bold; day label anchors the row
        draw.text(
            (x + dx, ym),
            day,
            fill=EPD_BLACK,
            font=font(FORECAST_SIZE),
            anchor="lm",
        )


def day_label(day: date) -> str:
    """Compact forecast label: weekday then day-of-month, e.g. "THU 18"."""
    return f"{WEEKDAY_ABBR[day.weekday()]} {day.day}"


def draw_forecast_rows(
    draw: ImageDraw.ImageDraw,
    top: int,
    weather: Weather | None,
    air: AirQuality,
    row_height: int = 30,
) -> int:
    """Render the multi-day forecast as a chip grid, one row per day.

    Columns are sized to the widest content across all rows so the rows line
    up. Day labels and the condition column are left-aligned; numeric data
    columns are centered. Returns the bottom y.
    """
    if weather is None or not weather.days:
        draw_text(draw, (20, top + 8), "Forecast n/a", 18, EPD_BLACK, True)
        return top + row_height

    fields = []
    for day_weather in weather.days:
        day_air = air.days.get(day_weather.day)
        fields.append(
            {
                "cond": cond_tokens(day_weather.condition),
                "temp": temp_tokens(day_weather.low, day_weather.high),
                "rain": rain_tokens(
                    day_weather.rain_prob, day_weather.rain_hour
                ),
                "pm": pm_tokens(
                    day_air.pm25_min if day_air else None,
                    day_air.pm25_max if day_air else None,
                    day_air.pm25_peak_hour if day_air else None,
                ),
            }
        )

    data_x0, data_x1 = 80, WIDTH - 18
    order = ["cond", "temp", "rain", "pm"]
    maxw = {key: max(field_width(draw, f[key]) for f in fields)
            for key in order}
    # Graceful degradation: on an extreme day (all chips, signed temps, 3-digit
    # air) drop the least essential column — the condition — before overflowing.
    if sum(maxw.values()) > data_x1 - data_x0:
        order = ["temp", "rain", "pm"]
        maxw = {key: maxw[key] for key in order}

    pad = max(0.0, (data_x1 - data_x0 - sum(maxw.values())) / len(order))
    columns: dict[str, tuple[float, float]] = {}
    cursor = float(data_x0)
    for key in order:
        columns[key] = (cursor, cursor + maxw[key] + pad)
        cursor += maxw[key] + pad

    for index, (day_weather, field) in enumerate(zip(weather.days, fields)):
        ym = top + row_height / 2 + index * row_height
        label = "TODAY" if index == 0 else day_label(day_weather.day)
        draw_day_label(draw, 20, ym, label)
        for key in order:
            draw_field(
                draw,
                columns[key],
                ym,
                field[key],
                align="left" if key == "cond" else "center",
            )
    return top + row_height * len(weather.days)


def draw_light_bar(draw: ImageDraw.ImageDraw, window: LightWindow, now: datetime) -> None:
    """Equal-width labels in chronological order, with the current phase marked."""
    # Compare elapsed seconds across timezone offset changes. Keep both colors
    # through the final phase, even after sunrise or sunset itself.
    stamp = now.timestamp()
    highlighted = window.event.timestamp() - 2 * 3600 < stamp < window.end.timestamp()
    phases = [("Blue", EPD_BLUE, EPD_WHITE), ("Golden", EPD_YELLOW, EPD_BLACK)]
    if not window.rising:
        phases.reverse()
    bounds = (window.start, window.change, window.end)
    for i, (label, background, ink) in enumerate(phases):
        left = i * (WIDTH // 2)
        start, end = bounds[i:i + 2]
        if not highlighted:
            background, ink = EPD_WHITE, EPD_BLACK
        draw.rectangle((left, 69, left + WIDTH // 2 - 1, 99), fill=background)
        active = start.timestamp() <= stamp < end.timestamp()
        text = f"{label}  {start:%H:%M}–{end:%H:%M}"
        size = 17
        while width(text, font(size)) > 175:
            size -= 1
        x = left + (WIDTH // 2 - width(text, font(size))) // 2
        draw_text_at_visible_top(draw, (x, 78), text, size, ink, True)
        if active:
            draw.polygon([(x - 11, 79), (x - 11, 90), (x - 4, 84)], fill=ink)
    if not highlighted:
        draw.line((WIDTH // 2, 75, WIDTH // 2, 94), fill=EPD_BLACK)


def task_layout(
    tasks: tuple[TodoistTask, ...], face: bytes, top: int
) -> list[tuple[int, TodoistTask, list[str]]]:
    """Measure once, using the same rows for the header count and the body."""
    rows = []
    for task in tasks:
        lines = task_lines(task.content, face)
        height = 50 if len(lines) > 1 else 29
        if top + height > 584:
            break
        rows.append((top, task, lines))
        top += height
    return rows


def task_counts(total: int | None, visible: int) -> str:
    if total is None:
        return ""
    hidden = total - visible
    prefix = f"{hidden} hidden · " if hidden > 0 else ""
    return f"{prefix}{total} pending"


def draw_task_header(
    draw: ImageDraw.ImageDraw, y: int, total: int | None, visible: int
) -> None:
    color = EPD_RED if total else EPD_BLUE
    draw.rounded_rectangle((18, y, WIDTH - 18, y + 30), radius=6, fill=color)
    inset = 30
    draw_text_at_visible_top(draw, (inset, y + 6), "TASKS", 19, EPD_WHITE, True)
    counts = task_counts(total, visible)
    if not counts:
        return
    available = WIDTH - 2 * inset - width("TASKS", font(19)) - 16
    size = 19
    while width(counts, font(size)) + 1 > available:
        size -= 1
    x = WIDTH - inset - width(counts, font(size)) - 1  # faux bold adds one pixel
    draw_text_at_visible_top(draw, (x, y + 6 + (19 - size) // 2), counts, size, EPD_WHITE, True)


def display_date(now: datetime) -> tuple[str, int]:
    weekdays = [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ]
    months = [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ]
    weekday, month = weekdays[now.weekday()], months[now.month - 1]
    for day, name in ((weekday, month), (weekday[:3], month), (weekday[:3], month[:3])):
        text = f"{day} {now.day} {name}"
        for size in range(32, 24, -1):
            if width(text, font(size)) + 1 <= 258:
                return text, size
    return ellipsize(text, font(25), 257), 25


def draw_task_line(
    draw: ImageDraw.ImageDraw, x: int, y: int, text: str,
    f: ImageFont.FreeTypeFont, color: str, bold: bool = False,
) -> None:
    # Align the ink bounds, including fonts with negative side bearings.
    left, top, _, _ = f.getbbox(text, mode="1")
    draw.text((x - left, y - top), text, font=f, fill=color)
    if bold:
        draw.text((x - left + 1, y - top), text, font=f, fill=color)


def render_dashboard(
    data: DashboardData, now: datetime, *, task_face: bytes | None = None
) -> Image.Image:
    """Render a snapshot with an explicit local timestamp, without fetching or saving."""
    weather, air, tasks = data.weather, data.air, data.tasks
    task_face = task_face or BUNDLED
    img = Image.new("RGB", (WIDTH, HEIGHT), EPD_WHITE)
    draw = ImageDraw.Draw(img)
    # Render text without antialiasing so glyph pixels are exact palette inks.
    # Antialiased edges produce off-palette tones the panel firmware dithers
    # (the grain seen on the blue fills); "1" mode keeps every glyph pixel solid.
    draw.fontmode = "1"

    ink = EPD_BLACK
    muted = EPD_BLACK  # no native gray; hierarchy comes from size/weight
    red = EPD_RED
    green = EPD_GREEN
    line = EPD_BLACK   # thin black card borders read crisp on the panel
    air_label, air_fill, air_text = aqi_style(air.aqi)

    draw.rectangle((0, 0, WIDTH, HEIGHT), fill=EPD_WHITE)
    window = weather.light if weather else None
    draw.rectangle((0, 0, WIDTH, 82), fill=ink)
    solar = ""
    if window:
        draw_light_bar(draw, window, now)
        day = ""
        if window.event.date() > now.date():
            day = WEEKDAY_ABBR[window.event.weekday()] + " "
        event = "sunrise" if window.rising else "sunset"
        solar = f"  |  {day}{event} {window.event:%H:%M}"
    elif weather and weather.next_solar_time and weather.next_solar_label:
        solar = f"  |  {weather.next_solar_label} {weather.next_solar_time}"
    place = data.location
    if data.cached:
        place = "Cached: " + ", ".join(data.cached)
    subtitle_size = 16
    while subtitle_size > 13 and width(place + solar, font(subtitle_size)) > 258:
        subtitle_size -= 1
    face = font(subtitle_size)
    subtitle = ellipsize(place, face, 258 - width(solar, face)) + solar
    date_text, date_size = display_date(now)
    header_text_top = 10 if window else 17
    draw_text_at_visible_top(
        draw, (22, header_text_top), date_text, date_size, EPD_WHITE, True
    )
    draw_text_at_visible_top(
        draw, (24, 46 if window else 57), subtitle, subtitle_size, EPD_WHITE
    )
    time_text = f"{now:%H:%M}"
    time_font = font(32)
    time_bbox = draw.textbbox((0, 0), time_text, font=time_font)
    time_width = time_bbox[2] - time_bbox[0]
    time_x = 292 + (382 - 292 - time_width) // 2
    draw_text_at_visible_top(
        draw,
        (time_x, header_text_top),
        time_text,
        32,
        EPD_WHITE,
        True,
    )
    centered_text_at_y(draw, 294, 382, 39 if window else 50, "updated", 16, EPD_WHITE)

    current_card = (18, 108, 191, 198)
    air_card = (209, 108, 382, 198)

    temp_fill, temp_ink = temp_style(
        weather.current_c if weather is not None else None
    )
    card(draw, current_card, temp_fill, line)
    if weather is not None:
        current_lines = [
            (f"{weather.current_c}°", 42, temp_ink, True),
            (weather.condition, 18, temp_ink, False),
        ]
    else:
        current_lines = [
            ("--°", 42, temp_ink, True),
            ("weather n/a", 18, temp_ink, False),
        ]
    draw_centered_stack(draw, current_card, current_lines, gap=4)

    card(draw, air_card, air_fill, line)
    draw_centered_stack(
        draw,
        (air_card[0] + 8, air_card[1] + 8, air_card[2] - 8, air_card[3] - 8),
        [
            (
                f"AQI {air.aqi}" if air.aqi is not None else "AQI --",
                24,
                air_text,
                True,
            ),
            (air_label, 14, air_text, False),
            (
                (
                    f"PM2.5 {round(air.pm25)} µg/m³"
                    if air.pm25 is not None
                    else "PM2.5 --"
                ),
                14,
                air_text,
                False,
            ),
        ],
        gap=7,
    )

    draw_forecast_rows(draw, 202, weather, air)

    y = 300
    rows = task_layout(tasks or (), task_face, y + 42)
    draw_task_header(draw, y, len(tasks) if tasks is not None else None, len(rows))
    if tasks is None:
        draw_text(draw, (28, y + 44), "Tasks n/a", 20, muted, True)
    elif not tasks:
        draw_text(draw, (28, y + 44), "No pending tasks", 20, green, True)
    else:
        for task_y, task, lines in rows:
            priority_color = red if task.overdue or task.priority >= 4 else ink
            marker = "!" if task.overdue else "-"
            marker_color = red if task.overdue else muted
            draw_text(draw, (28, task_y), marker, 20, marker_color, True)
            draw_task_line(
                draw, 56, task_y + 4, lines[0], font(20, task_face),
                priority_color, task.priority >= 4,
            )
            label_color = red if task.overdue else muted
            draw_text(
                draw,
                (306, task_y + 2),
                task.due_label,
                15,
                label_color,
                task.overdue,
            )
            if len(lines) > 1:
                draw_task_line(draw, 56, task_y + 28, lines[1], font(17, task_face), muted)

    return img


def content_digest(image: Image.Image) -> str:
    """Compare all visible pixels except the update time in the top right."""
    copy = image.copy()
    copy.paste(EPD_BLACK, (292, 0, 382, 50))
    return hashlib.sha256(copy.tobytes()).hexdigest()
