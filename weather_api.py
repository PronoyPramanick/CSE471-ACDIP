from flask import jsonify, request
from sqlalchemy import func, or_


def register_routes(app, Area, forecast_for_area):
    @app.route("/api/weather/location")
    def district_weather_api():
        location = request.args.get("location", "").strip()[:300].casefold()
        if not location:
            return jsonify({"error": "Add a district or location to request weather."}), 400
        area = next((candidate for candidate in Area.query.filter(
            or_(Area.area_type == "DISTRICT", Area.area_type.is_(None)),
            or_(Area.is_active.is_(True), Area.is_active.is_(None)),
        ).order_by(func.length(Area.area_name).desc()).all()
                     if candidate.area_name and candidate.area_name.casefold() in location), None)
        if area:
            weather = forecast_for_area(
                area.area_name,
                float(area.latitude) if area.latitude is not None else None,
                float(area.longitude) if area.longitude is not None else None,
            )
        else:
            weather = forecast_for_area(location)
        return jsonify(weather)
