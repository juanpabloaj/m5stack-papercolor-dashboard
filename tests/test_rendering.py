"""Offline layout checks with a fixed synthetic dashboard."""

import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from PIL import ImageColor

from papercolor import rendering as view
from papercolor.models import (
    AirQuality, DashboardData, DayAir, DayWeather, TodoistTask, Weather,
)

NOW = datetime(2027, 9, 29, 13, 30, tzinfo=ZoneInfo("America/Santiago"))
DAYS = tuple(NOW.date() + timedelta(days=i) for i in range(3))
INKS = {
    ImageColor.getrgb(color) for color in (
        view.EPD_BLACK, view.EPD_WHITE, view.EPD_RED,
        view.EPD_BLUE, view.EPD_GREEN, view.EPD_YELLOW,
    )
}


def sample() -> DashboardData:
    weather = Weather(
        "Santiago", 24, "Partly cloudy",
        tuple(DayWeather(day, "Showers", 8, 27, 90, "19h") for day in DAYS),
        "19:33", "sunset",
    )
    air = AirQuality(160, 8, {day: DayAir(5, 39, "18:00") for day in DAYS})
    tasks = tuple(
        TodoistTask(text, "yesterday" if i == 0 else "15:00", NOW, i == 0, 4 if i == 0 else 1)
        for i, text in enumerate([
            "COMPRAR MATERIALES DE ÓLEO",
            "Preparar reunión de mañana",
            "Revisar fotografías",
            "W" * 80,
            "Café con José",
            "Enviar informe",
            "Revisar calendario",
            "Comprar entradas",
        ])
    )
    return DashboardData(weather.location, weather, air, tasks)


class RenderingTests(unittest.TestCase):
    def test_deterministic_native_pixels(self):
        data = sample()
        first = view.render_dashboard(data, NOW)
        second = view.render_dashboard(sample(), NOW)
        self.assertEqual(first.size, (400, 600))
        self.assertEqual(first.mode, "RGB")
        self.assertEqual(first.tobytes(), second.tobytes())
        self.assertLessEqual({color for _, color in first.getcolors()}, INKS)
        self.assertEqual(first.getpixel((25, 118)), ImageColor.getrgb(view.EPD_YELLOW))
        self.assertEqual(first.getpixel((220, 118)), ImageColor.getrgb(view.EPD_RED))

    def test_no_sources_and_empty_todoist_are_visually_distinct(self):
        air = AirQuality(None, None, {})
        missing = view.render_dashboard(DashboardData("", None, air, None), NOW)
        empty = view.render_dashboard(DashboardData("", None, air, ()), NOW)
        self.assertNotEqual(missing.tobytes(), empty.tobytes())
        self.assertIn(ImageColor.getrgb(view.EPD_GREEN), {color for _, color in empty.getcolors()})
