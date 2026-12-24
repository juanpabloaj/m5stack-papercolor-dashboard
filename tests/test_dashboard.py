import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PIL import Image

import generate_dashboard as dashboard
from papercolor import rendering


NOW = datetime(2026, 12, 24, 13, 30, tzinfo=ZoneInfo("America/Santiago"))
TODAY = NOW.date()
TOMORROW = TODAY + timedelta(days=1)


class RainTests(unittest.TestCase):
    def test_first_future_maximum_and_missing_samples(self):
        hourly = {
            "time": [
                "2026-12-24T12:00", "2026-12-24T14:00", "2026-12-24T19:00",
                "2026-12-24T20:00", "2026-12-25T08:00",
            ],
            "precipitation_probability": [100, 1, 90, 90, None],
        }
        self.assertEqual(
            dashboard.rain_probability_summary(hourly, NOW),
            {TODAY: (90, "19h")},
        )

    def test_zero_is_dry_without_an_hour(self):
        hourly = {"time": ["2026-12-24T15:00"], "precipitation_probability": [0]}
        self.assertEqual(
            dashboard.rain_probability_summary(hourly, NOW), {TODAY: (0, None)}
        )

    def test_daily_fallback_only_for_future_days(self):
        response = {
            "current": {"temperature_2m": 21, "weather_code": 1},
            "daily": {
                "time": [TODAY.isoformat(), TOMORROW.isoformat()],
                "weather_code": [1, 2],
                "temperature_2m_min": [10, 11],
                "temperature_2m_max": [23, 25],
                "precipitation_probability_max": [90, 60],
            },
        }
        today, tomorrow = dashboard.parse_weather(response, NOW, "test").days
        self.assertIsNone(today.rain_prob)
        self.assertEqual((tomorrow.rain_prob, tomorrow.rain_hour), (60, None))


class AirQualityTests(unittest.TestCase):
    def test_aqi_categories(self):
        for value, expected in [
            (None, "--"), (0, "Good"), (50, "Good"), (51, "Moderate"),
            (100, "Moderate"), (101, "U. sensitive groups"),
            (150, "U. sensitive groups"), (151, "Unhealthy"), (200, "Unhealthy"),
            (201, "Very unhealthy"), (300, "Very unhealthy"), (301, "Hazardous"),
        ]:
            with self.subTest(aqi=value):
                self.assertEqual(rendering.aqi_style(value)[0], expected)


class UploadTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.output = Path(tmp) / "dashboard.png"
        self.enterContext(patch.object(dashboard, "OUT", self.output))
        self.enterContext(patch.object(dashboard, "load_dotenv"))
        self.enterContext(patch.dict(os.environ, {
            "WEATHER_TIMEZONE": "America/Santiago",
            "WEATHER_LAT": "0", "WEATHER_LON": "0", "WEATHER_LOCATION": "test",
            "TODOIST_API_TOKEN": "test", "TOKEN": "fake",
            "DASHBOARD_CACHE_DIR": str(Path(tmp) / "cache"),
        }, clear=True))
        self.enterContext(patch.object(sys, "argv", ["dashboard", "--upload"]))
        self.enterContext(patch.object(dashboard, "logger"))
        self.enterContext(patch("papercolor.cache.logger"))
        self.request = self.enterContext(patch.object(dashboard, "request_json"))
        self.upload = self.enterContext(patch.object(
            dashboard, "upload_to_ezdata", return_value={"code": 200}
        ))

    def test_all_services_failed_preserves_previous_image(self):
        self.output.write_bytes(b"previous")
        self.request.side_effect = TimeoutError()
        with self.assertRaises(SystemExit) as error:
            dashboard.main()
        self.assertEqual(error.exception.code, 3)
        self.upload.assert_not_called()
        self.assertEqual(self.output.read_bytes(), b"previous")

    def test_empty_payloads_are_not_valid_updates(self):
        self.request.return_value = {}
        with self.assertRaises(SystemExit) as error:
            dashboard.main()
        self.assertEqual(error.exception.code, 3)
        self.upload.assert_not_called()

    def test_empty_task_list_is_a_valid_update(self):
        self.request.return_value = {"results": []}
        dashboard.main()
        self.upload.assert_called_once_with(self.output.resolve())

    def test_high_aqi_low_pm25_renders_unhealthy_card(self):
        air = {"current": {"us_aqi": 160, "pm2_5": 8}}
        self.request.return_value = air
        with patch.object(
            rendering, "draw_centered_stack", wraps=rendering.draw_centered_stack
        ) as draw:
            dashboard.main()
        lines = draw.call_args.args[2]
        self.assertEqual(
            [line[0] for line in lines], ["AQI 160", "Unhealthy", "PM2.5 8 µg/m³"]
        )
        with Image.open(self.output) as image:
            self.assertEqual(image.size, (400, 600))
            self.assertEqual(image.getpixel((220, 120)), (191, 0, 0))
        self.upload.assert_called_once()

    def test_rejection_and_invalid_response_exit_with_two(self):
        for response in [{"code": 400}, {}, None, TimeoutError()]:
            with self.subTest(response=response):
                self.request.return_value = {"results": []}
                self.upload.side_effect = [response]
                with self.assertRaises(SystemExit) as error:
                    dashboard.main()
                self.assertEqual(error.exception.code, 2)

    def test_skip_only_after_success_and_force_republish(self):
        self.request.return_value = {"results": []}
        self.upload.side_effect = [{"code": 500}, {"code": 200}, {"code": 200}]
        with self.assertRaises(SystemExit):
            dashboard.main()
        dashboard.main()
        dashboard.main()
        self.assertEqual(self.upload.call_count, 2)
        with patch.object(sys, "argv", ["dashboard", "--force-upload"]):
            dashboard.main()
        self.assertEqual(self.upload.call_count, 3)

    def test_cache_alone_cannot_replace_the_previous_upload(self):
        self.request.return_value = {"results": []}
        dashboard.main()
        previous = self.output.read_bytes()
        self.request.side_effect = TimeoutError()
        with self.assertRaises(SystemExit) as error:
            dashboard.main()
        self.assertEqual(error.exception.code, 3)
        self.assertEqual(self.output.read_bytes(), previous)
        self.upload.assert_called_once()

    def test_device_change_requires_a_new_upload(self):
        self.request.return_value = {"results": []}
        dashboard.main()
        os.environ["TOKEN"] = "other-device"
        dashboard.main()
        self.assertEqual(self.upload.call_count, 2)

    def test_preview_is_still_available_without_data(self):
        self.request.side_effect = TimeoutError()
        with patch.object(sys, "argv", ["dashboard"]):
            dashboard.main()
        self.assertTrue(self.output.is_file())
        self.upload.assert_not_called()


class TaskContentTests(unittest.TestCase):
    def test_unicode_is_normalized_without_transliteration(self):
        self.assertEqual(dashboard.display_safe("  Cafe\u0301\nmañana  薬局 "), "Café mañana 薬局")
