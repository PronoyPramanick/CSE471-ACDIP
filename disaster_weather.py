"""Small server-side OpenWeather forecast adapter for affected-area views."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


_CACHE = {}
_CACHE_TTL_SECONDS = 15 * 60
BD_TIMEZONE = timezone(timedelta(hours=6))


def _get_json(url):
    request = Request(url, headers={"User-Agent": "SURAKSHA-disaster-dashboard/1.0"})
    with urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def forecast_for_area(area_name, latitude=None, longitude=None):
    """Return a five-day summary from OpenWeather; never infer alert severity."""
    api_key = os.getenv("OPENWEATHER_API_KEY", "").strip()
    if not api_key:
        return {"error": "Weather forecast is unavailable. Add OPENWEATHER_API_KEY to your .env."}

    cache_key = (area_name.casefold(), str(latitude), str(longitude))
    cached = _CACHE.get(cache_key)
    if cached and cached[0] > time.monotonic():
        return cached[1]

    try:
        if latitude is None or longitude is None:
            query = urlencode({"q": f"{area_name},BD", "limit": 1, "appid": api_key})
            places = _get_json(f"https://api.openweathermap.org/geo/1.0/direct?{query}")
            if not places:
                return {"error": f"OpenWeather could not locate {area_name}, Bangladesh."}
            latitude, longitude = places[0]["lat"], places[0]["lon"]

        query = urlencode({"lat": latitude, "lon": longitude,
                           "units": "metric", "appid": api_key})
        payload = _get_json(f"https://api.openweathermap.org/data/2.5/forecast?{query}")
        current_payload = _get_json(f"https://api.openweathermap.org/data/2.5/weather?{query}")
        days = defaultdict(list)
        for item in payload.get("list", []):
            local_time = datetime.fromtimestamp(item["dt"], BD_TIMEZONE)
            days[local_time.date()].append(item)

        summaries = []
        for day, entries in sorted(days.items())[:5]:
            temps = [entry.get("main", {}).get("temp") for entry in entries]
            temps = [value for value in temps if isinstance(value, (int, float))]
            descriptions = [
                entry.get("weather", [{}])[0].get("description", "")
                for entry in entries if entry.get("weather")
            ]
            summaries.append({
                "date": day.strftime("%a, %d %b"),
                "description": max(set(descriptions), key=descriptions.count) if descriptions else "Forecast available",
                "min_temp": round(min(temps)) if temps else None,
                "max_temp": round(max(temps)) if temps else None,
                "rain_chance": round(max((entry.get("pop", 0) for entry in entries), default=0) * 100),
                "rain_mm": round(sum(entry.get("rain", {}).get("3h", 0) for entry in entries), 1),
                "wind_kmh": round(max((entry.get("wind", {}).get("speed", 0) for entry in entries), default=0) * 3.6),
            })

        result = {
            "area": area_name,
            "latitude": float(latitude),
            "longitude": float(longitude),
            "days": summaries,
            "current": {
                "description": current_payload.get("weather", [{}])[0].get("description", "Current conditions unavailable"),
                "temperature": round(current_payload.get("main", {}).get("temp")) if isinstance(current_payload.get("main", {}).get("temp"), (int, float)) else None,
                "wind_kmh": round(current_payload.get("wind", {}).get("speed", 0) * 3.6),
            },
            "updated_at": datetime.now(BD_TIMEZONE).strftime("%d %b %Y, %I:%M %p"),
            "source": "OpenWeather 5-day / 3-hour forecast",
        }
        _CACHE[cache_key] = (time.monotonic() + _CACHE_TTL_SECONDS, result)
        return result
    except HTTPError as error:
        if error.code == 401:
            message = "OpenWeather rejected the API key. Check OPENWEATHER_API_KEY in .env."
        elif error.code == 429:
            message = "OpenWeather request limit reached. Try again later."
        else:
            message = "OpenWeather forecast is temporarily unavailable."
        return {"error": message}
    except (URLError, TimeoutError, OSError, ValueError, KeyError, TypeError):
        return {"error": "OpenWeather forecast is temporarily unavailable."}
