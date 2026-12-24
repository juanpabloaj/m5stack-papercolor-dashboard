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


class TypographyTests(unittest.TestCase):
    def test_each_date_fits_beside_the_clock(self):
        first = NOW.replace(month=1, day=1)
        for offset in range(365):
            text, size = view.display_date(first + timedelta(days=offset))
            self.assertLessEqual(view.width(text, view.font(size)) + 1, 258, text)

    def test_task_lines_fit_their_columns(self):
        for title in ("COMPRAR MATERIALES DE ÓLEO", "W" * 300, "Reunión de mañana"):
            with self.subTest(title=title):
                lines = view.task_lines(title)
                self.assertLessEqual(len(lines), 2)
                self.assertLessEqual(view.width(lines[0], view.font(20)), 241)
                if len(lines) == 2:
                    self.assertLessEqual(view.width(lines[1], view.font(17)), 326)
        self.assertTrue(view.task_lines("W" * 300)[-1].endswith("…"))

    def test_accented_glyphs_and_units_are_present(self):
        face = view.font(20)
        missing = bytes(face.getmask("\uffff"))
        for char in "áéíóúñ¿¡µ³…":
            self.assertNotEqual(bytes(face.getmask(char)), missing, char)

    def test_clock_and_due_column_gutters_are_clear(self):
        image = view.render_dashboard(sample(), NOW)
        for box, color in [
            ((280, 0, 292, 82), view.EPD_BLACK),
            ((298, 342, 306, 368), view.EPD_WHITE),
        ]:
            self.assertEqual(image.crop(box).getcolors()[0][1], ImageColor.getrgb(color))
            self.assertEqual(len(image.crop(box).getcolors()), 1)


class SignatureTests(unittest.TestCase):
    def test_ignore_clock_but_keep_date_and_cache_status(self):
        from dataclasses import replace
        data = sample()
        digest = view.content_digest(view.render_dashboard(data, NOW))
        later = view.render_dashboard(data, NOW.replace(hour=20, minute=58))
        tomorrow = view.render_dashboard(data, NOW + timedelta(days=1))
        cached = view.render_dashboard(replace(data, cached=("air",)), NOW)
        self.assertEqual(digest, view.content_digest(later))
        self.assertNotEqual(digest, view.content_digest(tomorrow))
        self.assertNotEqual(digest, view.content_digest(cached))
