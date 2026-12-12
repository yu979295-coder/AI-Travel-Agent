"""Local entry point for the destination travel workbench."""
import os
from pathlib import Path

from dotenv import dotenv_values, load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parent
config_file = ROOT / ".env"
model_fields = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL")
project_config = dotenv_values(config_file)
# A complete project profile binds its credential to its own provider and model.
if all(project_config.get(field) for field in model_fields):
    os.environ.update({field: project_config[field] for field in model_fields})
load_dotenv(config_file, override=False)

import providers
import storage
from destination_cache import remember_sights
from places import catalog, city_cover, destinations, search_destinations
from city_search import CitySearchUnavailable
from sight_search import SightSearchUnavailable, search_sights
from schemas import MAX_TRIP_DAYS, ChatInput, LodgingInput, PlanInput
from workflow import agent


app = FastAPI(title="山河行笺 · 城市旅行助手", version="1.1")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
PHOTO_DIR = ROOT / "data" / "city-photos"
PHOTO_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/city-photos", StaticFiles(directory=PHOTO_DIR), name="city-photos")


@app.exception_handler(RequestValidationError)
async def invalid_form(_: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": validation_message(exc)})


@app.exception_handler(CitySearchUnavailable)
async def destination_unavailable(_: Request, exc):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


def validation_message(exc):
    error = exc.errors()[0]
    field = str(error.get("loc", ("参数",))[-1]) if error.get("loc") else "参数"
    labels = {"days": f"天数（1～{MAX_TRIP_DAYS}）", "day": f"行程日序（1～{MAX_TRIP_DAYS}）",
              "nightHotels": "逐晚住处", "transportPreference": "交通偏好", "people": "人数（1～12）", "date": "日期", "budget": "预算",
              "maxWalk": "连续步行上限", "time": "时间", "start": "出发时间", "end": "返程时间",
              "message": "消息", "lat": "纬度", "lon": "经度", "query": "酒店地址"}
    if error.get("type") == "value_error":
        return error.get("msg", "").removeprefix("Value error, ")
    return f"请检查{labels.get(field, field)}的填写值。"


def run(req, reference=None, **extra):
    try:
        prior = storage.load(reference) if reference else None
        return agent.invoke({"request": req, "prior": prior, **extra})
    except ValidationError as exc:
        raise HTTPException(422, validation_message(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/catalog")
def get_catalog(city: str = "yuncheng"):
    try:
        return {**catalog(city), "destinations": destinations(), "capabilities": providers.capabilities()}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@app.get("/api/destinations/search")
def search(q: str = Query(min_length=1, max_length=100)):
    try:
        return {"results": search_destinations(q)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@app.get("/api/destinations/{city}/sights/search")
def get_sights(city: str, q: str = Query(min_length=1, max_length=80)):
    try:
        directory = catalog(city)
        results = search_sights(directory, q.strip())
        existing = {p["id"] for p in directory["places"]}
        remember_sights(directory["cityId"], [p for p in results if p["id"] not in existing])
        return {"results": results}
    except SightSearchUnavailable as exc:
        raise HTTPException(503, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@app.get("/api/destinations/{city}/cover")
def cover(city: str):
    try:
        return city_cover(city)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@app.post("/api/plan")
def plan(body: PlanInput):
    return run(body.as_request(), body.priorPlan)["plan"]


@app.post("/api/chat")
def chat(body: ChatInput):
    result = run(body.request, body.priorPlan, message=body.message, history=[t.model_dump() for t in body.history[-6:]])
    return {"reply": result["reply"], "request": result["request"], "plan": result.get("plan"),
            "engine": result["engine"], "readOnly": result.get("readOnly", False)}


@app.post("/api/lodging")
def lodging(body: LodgingInput):
    try:
        return {"hotel": providers.geocode_hotel(body.query, city=body.city)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8787)
