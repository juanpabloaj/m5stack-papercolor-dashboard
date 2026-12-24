from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class DayWeather:
    day: date
    condition: str
    low: int
    high: int
    rain_prob: int | None
    rain_hour: str | None


@dataclass(frozen=True)
class Weather:
    location: str
    current_c: int
    condition: str
    days: tuple[DayWeather, ...]
    next_solar_time: str | None
    next_solar_label: str | None


@dataclass(frozen=True)
class DayAir:
    pm25_min: int | None
    pm25_max: int | None
    pm25_peak_hour: str | None


@dataclass(frozen=True)
class AirQuality:
    aqi: int | None
    pm25: float | None
    days: dict[date, DayAir]


@dataclass(frozen=True)
class TodoistTask:
    content: str
    due_label: str
    sort_at: datetime
    overdue: bool
    priority: int


@dataclass(frozen=True)
class DashboardData:
    location: str
    weather: Weather | None
    air: AirQuality
    tasks: tuple[TodoistTask, ...] | None
