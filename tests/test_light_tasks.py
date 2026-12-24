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
        data = DashboardData("", None, AirQuality(None, None, {}), None)
        image = view.render_dashboard(data, NOW)
        self.assertEqual(image.getpixel((20, 90)), ImageColor.getrgb(view.EPD_WHITE))

    def test_strict_highlight_threshold_and_end_for_both_events(self):
        sunrise = next_window(SOLAR, NOW, LAT)
        sunset = next_window(SOLAR, sunrise.end, LAT)
        white = ImageColor.getrgb(view.EPD_WHITE)
        for window in (sunrise, sunset):
            weather = Weather("Santiago", 20, "Clear", (), None, None, window)
            data = DashboardData("Santiago", weather, AirQuality(None, None, {}), ())
            cutoff = window.event - timedelta(hours=2)
            neutral = view.render_dashboard(data, cutoff)
            self.assertEqual(
                {rgb for _, rgb in neutral.crop((0, 69, 400, 100)).getcolors()},
                {white, ImageColor.getrgb(view.EPD_BLACK)},
            )
            highlighted = view.render_dashboard(data, cutoff + timedelta(seconds=1))
            self.assertNotEqual(view.content_digest(neutral), view.content_digest(highlighted))
            for moment in (cutoff + timedelta(seconds=1), window.event,
                           window.end - timedelta(seconds=1)):
                image = view.render_dashboard(data, moment)
                self.assertEqual(
                    {image.getpixel((x, 70)) for x in (2, 398)},
                    {ImageColor.getrgb(view.EPD_YELLOW), ImageColor.getrgb(view.EPD_BLUE)},
                )
            following = next_window(SOLAR, window.end, LAT)
            new_data = replace(data, weather=replace(weather, light=following))
            after = view.render_dashboard(new_data, window.end)
            for x in (2, 398):
                self.assertEqual(after.getpixel((x, 70)), white)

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
        headings = [c.args[2] for c in draw.call_args_list if c.args[2] == "TASKS" or "pending" in c.args[2]]
        self.assertEqual(headings, ["TASKS", "5 hidden · 12 pending"])

    def test_no_hidden_label_if_everything_fits(self):
        self.assertEqual(view.task_counts(8, 8), "8 pending")
        self.assertEqual(view.task_counts(0, 0), "0 pending")
        self.assertEqual(view.task_counts(None, 0), "")

    def test_task_counts_share_a_right_edge(self):
        white = ImageColor.getrgb(view.EPD_WHITE)
        for total in (0, 6, 12, 12345):
            data = DashboardData("", None, AirQuality(None, None, {}), (SHORT,) * total)
            image = view.render_dashboard(data, NOW)
            right = max(
                x for x in range(100, 381)
                if any(image.getpixel((x, y)) == white for y in range(305, 326))
            )
            self.assertLessEqual(abs(right - (view.WIDTH - 30)), 4)
            self.assertEqual(len(image.crop((95, 305, 104, 326)).getcolors()), 1)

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
