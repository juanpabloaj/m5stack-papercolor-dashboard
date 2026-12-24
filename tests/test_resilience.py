import os
import unittest
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import call, patch
from urllib.error import HTTPError
from urllib.request import Request
from zoneinfo import ZoneInfo

import generate_dashboard as dashboard
from papercolor.cache import LocalState

NOW = datetime(2026, 12, 24, 13, 30, tzinfo=ZoneInfo("America/Santiago"))
AIR = {"current": {"us_aqi": 95, "pm2_5": 7}}
WEATHER = {
    "current": {"temperature_2m": 25, "weather_code": 1},
    "daily": {"time": ["2026-12-24"], "weather_code": [1],
              "temperature_2m_min": [11], "temperature_2m_max": [28]},
    "hourly": {"time": ["2026-12-24T14:00", "2026-12-24T15:00"],
               "precipitation_probability": [95, 10]},
}
TASKS = {"results": [{
    "content": "Reunión", "description": "unused description",
    "due": {"date": "2026-12-24T13:35:00"},
}]}


def responses(url, **kwargs):
    if "todoist" in url:
        return TASKS
    if "air-quality" in url:
        return AIR
    return WEATHER


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.state = LocalState(self.root)
        self.enterContext(patch.dict(os.environ, {
            "WEATHER_TIMEZONE": "America/Santiago", "WEATHER_LOCATION": "Santiago",
            "WEATHER_LAT": "1", "WEATHER_LON": "2", "TODOIST_API_TOKEN": "test-secret",
        }, clear=True))
        self.request = self.enterContext(patch.object(
            dashboard, "request_json", side_effect=responses
        ))
        self.enterContext(patch.object(dashboard, "logger"))
        self.enterContext(patch("papercolor.cache.logger"))

    def collect(self, minutes=0):
        return dashboard.collect_data(NOW + timedelta(minutes=minutes), self.state)

    def test_all_requests_can_start_before_any_finishes(self):
        barrier = Barrier(3, timeout=3)

        def synchronize(url, **kwargs):
            barrier.wait()
            return responses(url)

        self.request.side_effect = synchronize
        data = self.collect()
        self.assertEqual(data.weather.current_c, 25)
        self.assertEqual(data.air.aqi, 95)
        self.assertEqual(data.tasks[0].content, "Reunión")
        self.assertFalse(data.cached)

    def test_reparse_at_current_time_and_expire_each_source(self):
        self.assertFalse(self.collect().tasks[0].overdue)
        self.request.side_effect = TimeoutError()
        data = self.collect(6)
        self.assertEqual(data.cached, ("weather", "air", "tasks"))
        self.assertTrue(data.tasks[0].overdue)
        self.assertFalse(data.has_live_data())
        self.assertEqual(self.collect(10).cached, ("weather", "air"))
        self.assertEqual(self.collect(30).cached, ("weather",))
        self.assertEqual(self.collect(31).weather.days[0].rain_hour, "15h")
        self.assertEqual(self.collect(60).cached, ())

    def test_partial_outage_and_recovery(self):
        self.collect()
        self.request.side_effect = lambda url, **kw: {} if "air-quality" in url else responses(url)
        data = self.collect(1)
        self.assertEqual(data.cached, ("air",))
        self.assertTrue(data.has_live_data())
        self.assertEqual(data.air.aqi, 95)
        self.request.side_effect = responses
        self.assertFalse(self.collect(2).cached)

    def test_scope_and_minimal_task_storage(self):
        self.collect()
        stored = (self.root / "tasks.json").read_text()
        self.assertNotIn("test-secret", stored)
        self.assertNotIn("unused description", stored)
        self.request.side_effect = TimeoutError()
        with patch.dict(os.environ, {"TODOIST_QUERY": "tomorrow", "WEATHER_LAT": "42"}):
            self.assertFalse(self.collect(1).cached)
        with patch.dict(os.environ, {"TODOIST_API_TOKEN": "another"}):
            self.assertIsNone(self.collect(1).tasks)

    def test_do_not_reuse_yesterdays_data(self):
        self.collect(625)  # 23:55
        self.request.side_effect = TimeoutError()
        self.assertFalse(self.collect(631).cached)

    def test_corrupt_state_and_disabled_state(self):
        self.collect()
        (self.root / "tasks.json").write_text("broken")
        self.request.side_effect = TimeoutError()
        self.assertIsNone(self.collect(2).tasks)
        self.assertFalse(dashboard.collect_data(NOW, LocalState(None)).cached)

    def test_unwritable_cache_does_not_block_a_live_dashboard(self):
        path = self.root / "regular-file"
        path.touch()
        data = dashboard.collect_data(NOW, LocalState(path))
        self.assertEqual(data.air.aqi, 95)
        self.assertTrue(data.has_live_data())
        self.assertFalse(data.cached)

    def test_invalid_reading_does_not_replace_valid_air_cache(self):
        self.collect()
        self.request.return_value = {"current": {"pm2_5": "broken"}}
        self.request.side_effect = None
        self.assertEqual(self.collect(1).air.pm25, 7)
        self.request.side_effect = TimeoutError()
        self.assertEqual(self.collect(2).air.pm25, 7)

    def test_authentication_failure_does_not_reuse_cached_tasks(self):
        self.collect()
        self.request.side_effect = HTTPError("url", 401, "Unauthorized", {}, None)
        self.assertIsNone(self.collect(1).tasks)


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "HTTP_RETRIES": "3", "HTTP_RETRY_DELAY_SECONDS": "1",
        }))
        self.enterContext(patch.object(dashboard, "logger"))
        self.open = self.enterContext(patch("urllib.request.urlopen"))
        self.sleep = self.enterContext(patch.object(dashboard.time_module, "sleep"))
        self.jitter = self.enterContext(patch.object(
            dashboard.random, "uniform", side_effect=lambda low, high: high / 2
        ))
        self.req = Request("https://example.org/data")

    def test_bounded_backoff_and_retry_after(self):
        rate_limit = HTTPError(self.req.full_url, 429, "Busy", {"Retry-After": "4"}, None)
        self.open.side_effect = [TimeoutError(), rate_limit, BytesIO(b"ok")]
        self.assertEqual(dashboard.urlopen_with_retries(self.req, timeout=10), b"ok")
        self.assertEqual(self.jitter.call_args_list, [call(0, 1), call(0, 2)])
        self.assertEqual(self.sleep.call_args_list, [call(0.5), call(4)])

    def test_long_retry_after_does_not_block_or_retry_early(self):
        self.open.side_effect = HTTPError(
            self.req.full_url, 503, "Busy", {"Retry-After": "120"}, None
        )
        with self.assertRaises(HTTPError):
            dashboard.urlopen_with_retries(self.req, timeout=10)
        self.open.assert_called_once()
        self.sleep.assert_not_called()

    def test_permanent_failure_is_not_retried(self):
        self.open.side_effect = HTTPError(self.req.full_url, 400, "Bad request", {}, None)
        with self.assertRaises(HTTPError):
            dashboard.urlopen_with_retries(self.req, timeout=10)
        self.open.assert_called_once()
        self.sleep.assert_not_called()
