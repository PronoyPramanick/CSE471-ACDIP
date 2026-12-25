"""Disaster news feed and map dashboard route."""
from flask import Blueprint, render_template

from damage import Area
from disaster_alerts import DisasterAlert, expire_due_alerts
from disaster_intel import historical_dashboard_data, recent_disaster_news
from shelters import Shelter

bp = Blueprint("disaster_news", __name__)


@bp.route("/disaster-dashboard")
def disaster_dashboard():
    expire_due_alerts()
    news, available_news_sources = recent_disaster_news()

    areas = Area.query.filter(
        Area.latitude.is_not(None),
        Area.longitude.is_not(None)
    ).all()

    active_alerts = (
        DisasterAlert.query
        .filter_by(is_active=True)
        .order_by(DisasterAlert.created_at.desc())
        .limit(50)
        .all()
    )

    map_points = []
    for shelter in Shelter.query.filter(
        Shelter.latitude.is_not(None),
        Shelter.longitude.is_not(None)
    ).all():
        map_points.append({
            "kind": "shelter",
            "name": shelter.shelter_name,
            "area": shelter.area.area_name if shelter.area else "",
            "lat": float(shelter.latitude),
            "lng": float(shelter.longitude),
        })

    for alert in active_alerts:
        location = (alert.location or "").casefold()
        area = next((
            item for item in areas
            if item.area_name and (
                item.area_name.casefold() in location
                or location in item.area_name.casefold()
            )
        ), None)
        if area:
            map_points.append({
                "kind": "alert",
                "name": alert.title,
                "area": area.area_name,
                "category": alert.category,
                "severity": alert.severity,
                "lat": float(area.latitude),
                "lng": float(area.longitude),
            })

    return render_template(
        "disaster_dashboard.html",
        news=news,
        available_news_sources=available_news_sources,
        historical=historical_dashboard_data(),
        map_points=map_points,
    )
