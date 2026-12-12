from datetime import date as CalendarDate, datetime, timedelta, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


MAX_TRIP_DAYS = 30
TransportPreference = Literal["auto", "walk", "transit", "bike", "taxi"]


def local_today() -> CalendarDate:
    return datetime.now(timezone(timedelta(hours=8))).date()


class Stopover(BaseModel):
    day: int | None = Field(default=None, ge=1, le=MAX_TRIP_DAYS)
    place: str = Field(min_length=1, max_length=80)
    time: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    minutes: int = Field(default=60, ge=5, le=240)


class Progress(BaseModel):
    day: int = Field(ge=1, le=MAX_TRIP_DAYS)
    time: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    at: str = Field(min_length=1, max_length=80)
    completed: list[str] = Field(default_factory=list, max_length=20)


class CustomHotel(BaseModel):
    id: Literal["custom"] = "custom"
    name: str = Field(min_length=1, max_length=100)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    coordSystem: Literal["WGS84", "GCJ02"] | None = None


class VenueReport(BaseModel):
    place: str = Field(min_length=1, max_length=80)
    date: CalendarDate
    kind: Literal["queue", "closed", "full"]
    minutes: int = Field(default=0, ge=0, le=240)


class DayRule(BaseModel):
    """Only the specified day inherits these preferences and shelter hours."""
    day: int = Field(ge=1, le=MAX_TRIP_DAYS)
    pace: Literal["easy", "normal", "full"] | None = None
    rainStart: int | None = Field(default=None, ge=0, le=23)
    rainEnd: int | None = Field(default=None, ge=0, le=23)
    avoid: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def shelter_window(self):
        if (self.rainStart is None) != (self.rainEnd is None):
            raise ValueError("请同时指定避雨的开始和结束时段。")
        if self.rainStart is not None and self.rainStart > self.rainEnd:
            raise ValueError("避雨开始时段不能晚于结束时段。")
        return self


class Trip(BaseModel):
    city: str = Field(default="yuncheng", min_length=1, max_length=40)
    hotel: str = Field(default="", max_length=80)
    date: CalendarDate = Field(default_factory=local_today)
    days: int = Field(default=1, ge=1, le=MAX_TRIP_DAYS)
    start: str = Field(default="09:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(default="19:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    people: int = Field(default=2, ge=1, le=12)
    budget: float = Field(default=500, gt=0, le=1_000_000, allow_inf_nan=False)
    pace: Literal["easy", "normal", "full"] = "normal"
    transportPreference: TransportPreference = "auto"
    maxWalk: int = Field(default=35, ge=1, le=240)
    interests: list[str] = Field(default_factory=list, max_length=15)
    must: list[str] = Field(default_factory=list, max_length=20)
    extraPlaceIds: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(default_factory=list, max_length=20)
    avoid: list[str] = Field(default_factory=list, max_length=20)
    scenario: Literal["normal", "rain", "crowded", "closure"] = "normal"
    arrival: str = Field(default="", max_length=80)
    departure: str = Field(default="", max_length=80)
    nightHotels: list[str] = Field(default_factory=list, max_length=MAX_TRIP_DAYS)
    customHotel: CustomHotel | None = None
    lunch: Stopover | None = None
    replan: Progress | None = None
    reports: list[VenueReport] = Field(default_factory=list, max_length=25)
    dayRules: list[DayRule] = Field(default_factory=list, max_length=MAX_TRIP_DAYS)

    @field_validator("arrival", "departure", mode="before")
    @classmethod
    def optional_anchor(cls, value):
        return value or ""

    @model_validator(mode="after")
    def time_window(self):
        if self.start >= self.end:
            raise ValueError("每日出发时间须早于最晚抵达时间。")
        if self.date > CalendarDate.max - timedelta(days=self.days - 1):
            raise ValueError("旅行日期超出可规划的范围。")
        if len(self.nightHotels) > self.days:
            raise ValueError("逐晚住处的数量超出这次旅行的天数。")
        if self.lunch and self.lunch.day and self.lunch.day > self.days:
            raise ValueError("固定午餐日期超出这次旅行的天数。")
        if self.replan and self.replan.day > self.days:
            raise ValueError("重排日期超出这次旅行的天数。")
        if any(rule.day > self.days for rule in self.dayRules):
            raise ValueError("单日设置超出这次旅行的天数。")
        if len({rule.day for rule in self.dayRules}) != len(self.dayRules):
            raise ValueError("同一天的设置请合并后提交。")
        return self

    def as_request(self) -> dict:
        return self.model_dump(mode="json", exclude_none=True)


class PlanInput(Trip):
    priorPlan: dict | None = None

    def as_request(self) -> dict:
        return self.model_dump(mode="json", exclude_none=True, exclude={"priorPlan"})


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4500)


class ChatInput(BaseModel):
    message: str = Field(min_length=1, max_length=1600)
    activeDay: int = Field(default=1, ge=1, le=MAX_TRIP_DAYS)
    request: dict = Field(default_factory=dict)
    priorPlan: dict | None = None
    history: list[Turn] = Field(default_factory=list, max_length=100)


class LodgingInput(BaseModel):
    city: str = Field(default="yuncheng", min_length=1, max_length=40)
    query: str = Field(min_length=2, max_length=90)
