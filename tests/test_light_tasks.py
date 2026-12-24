from dataclasses import replace
from datetime import datetime, timedelta
import os
from unittest import TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PIL import ImageColor

import generate_dashboard as dashboard
from papercolor.cache import LocalState
from papercolor.light import next_window
from papercolor.models import AirQuality, DashboardData, TodoistTask, Weather
from papercolor import rendering as view
from papercolor.typography import BUNDLED


NOW = datetime(2027, 4, 14, 6, 20, tzinfo=ZoneInfo("America/Santiago"))
LAT = -33.44889
SOLAR = {
    "sunrise": ["2027-04-14T07:06", "2027-04-15T07:07"],
    "sunset": ["2027-04-14T18:21", "2027-04-15T18:20"],
}
SHORT = TodoistTask("Leer", "today", NOW, False, 1)


class LightTests(TestCase):
    def test_keep_each_event_until_last_minute(self):
        am = next_window(SOLAR, NOW, LAT)
        self.assertTrue(am.rising)
        self.assertLess(am.start, am.change)
        self.assertLess(am.change, am.event)
        self.assertLess(am.event, am.end)
        self.assertEqual(next_window(SOLAR, am.end - timedelta(seconds=1), LAT), am)
        pm = next_window(SOLAR, am.end, LAT)
        self.assertFalse(pm.rising)
        self.assertLess(pm.start, pm.event)
        self.assertLess(pm.event, pm.change)
        self.assertLess(pm.change, pm.end)
        self.assertEqual(next_window(SOLAR, pm.end - timedelta(seconds=1), LAT), pm)
        tomorrow = next_window(SOLAR, pm.end, LAT)
        self.assertTrue(tomorrow.rising)
        self.assertEqual(tomorrow.event.date(), NOW.date() + timedelta(days=1))

    def test_no_complete_window(self):
        self.assertIsNone(next_window({"sunrise": [None]}, NOW, LAT))
        self.assertIsNone(next_window(SOLAR, NOW, 89))

    def test_render_order_and_active_marker_trigger_refresh(self):
        am = next_window(SOLAR, NOW, LAT)
        pm = next_window(SOLAR, am.end, LAT)
        for window, left, right in [
            (am, view.EPD_BLUE, view.EPD_YELLOW),
            (pm, view.EPD_YELLOW, view.EPD_BLUE),
        ]:
            weather = Weather("Santiago", 20, "Clear", (), None, None, window)
            data = DashboardData("Santiago", weather, AirQuality(None, None, {}), ())
            before = view.render_dashboard(data, window.start - timedelta(minutes=1))
            first = view.render_dashboard(data, window.start)
            second = view.render_dashboard(data, window.change)
            self.assertEqual(first.getpixel((2, 70)), ImageColor.getrgb(left))
            self.assertEqual(first.getpixel((398, 70)), ImageColor.getrgb(right))
            self.assertEqual(len({view.content_digest(img) for img in (before, first, second)}), 3)
            self.assertEqual(view.content_digest(first), view.content_digest(
                view.render_dashboard(data, window.start + timedelta(minutes=1))
            ))


class TaskCountTests(TestCase):
    def test_visible_count_includes_last_usable_row(self):
        self.assertEqual(len(view.task_layout((SHORT,) * 12, BUNDLED, 342)), 8)
        long = replace(SHORT, content="Comprar materiales para pintar")
        self.assertEqual(len(view.task_layout((long,) + (SHORT,) * 11, BUNDLED, 342)), 7)

    def test_hidden_precedes_total_after_wrapping(self):
        long = replace(SHORT, content="Comprar materiales para pintar")
        tasks = (long,) + (SHORT,) * 11
        data = DashboardData("", None, AirQuality(None, None, {}), tasks)
        with patch.object(
            view, "draw_text_at_visible_top", wraps=view.draw_text_at_visible_top
        ) as draw:
            view.render_dashboard(data, NOW)
        headings = [c.args[2] for c in draw.call_args_list if c.args[2].startswith("TASKS")]
        self.assertEqual(headings, ["TASKS — 5 hidden · 12 pending"])

    def test_no_hidden_label_if_everything_fits(self):
        self.assertEqual(view.task_heading(8, 8), "TASKS — 8 pending")
        self.assertEqual(view.task_heading(0, 0), "TASKS — 0 pending")
        self.assertEqual(view.task_heading(None, 0), "TASKS")

    @patch.dict(os.environ, {"TODOIST_API_TOKEN": "fake", "TODOIST_TASK_LIMIT": "1"})
    def test_count_all_pages_after_filtering(self):
        one = {"content": "A", "due": {"date": "2027-04-14"}}
        later = {"content": "B", "due": {"date": "2027-04-15"}}
        with patch.object(dashboard, "request_json", side_effect=[
            {"results": [one], "next_cursor": "two"},
            {"results": [later], "next_cursor": "three"},
            {"results": [dict(one, content="C")]},
        ]) as get:
            tasks, _ = dashboard.fetch_todoist_tasks(NOW, LocalState(None))
        self.assertEqual([t.content for t in tasks], ["A", "C"])
        self.assertEqual(get.call_args.kwargs["params"]["cursor"], "three")

    @patch.dict(os.environ, {"TODOIST_API_TOKEN": "fake"})
    def test_repeated_cursor_is_not_a_valid_total(self):
        with patch.object(dashboard, "request_json", return_value={"results": [], "next_cursor": "same"}):
            with self.assertRaisesRegex(ValueError, "Repeated"):
                dashboard.fetch_todoist_tasks(NOW, LocalState(None))
