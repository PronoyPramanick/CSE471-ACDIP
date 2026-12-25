from datetime import datetime, timedelta

from flask import redirect, render_template, request, session, url_for
from sqlalchemy import case


def register_routes(app, DisasterAlert, AffectedAreaRecord, Shelter, expire_due_alerts):
    # Dashboard
    @app.route("/dashboard")
    def dashboard():
        if "user_id" not in session:
            return redirect(url_for("login"))

        expire_due_alerts()
        active_alerts = DisasterAlert.query.filter_by(status="published", is_active=True)
        dashboard_alerts = DisasterAlert.query.filter(
            DisasterAlert.status.in_(["published", "expired", "cancelled"])
        )
        alert_category_filter = request.args.get("category", "").strip().lower()
        if alert_category_filter not in {"flood", "cyclone"}:
            alert_category_filter = ""
        if alert_category_filter:
            active_alerts = active_alerts.filter(DisasterAlert.category == alert_category_filter)
            dashboard_alerts = dashboard_alerts.filter(
                DisasterAlert.category == alert_category_filter
            )

        recent_alerts = (
            dashboard_alerts.order_by(
                case(
                    (DisasterAlert.status == "published", 0),
                    (DisasterAlert.status == "expired", 1),
                    else_=2,
                ),
                case(
                    (DisasterAlert.severity == "critical", 0),
                    (DisasterAlert.severity == "high", 1),
                    else_=2
                ),
                DisasterAlert.created_at.desc(),
            )
            .limit(5)
            .all()
        )

        recent_disaster_count = DisasterAlert.query.filter(
            DisasterAlert.status == "published",
            DisasterAlert.published_at >= datetime.utcnow() - timedelta(days=30)
        ).count()

        # This dashboard metric represents maintained district situation reports,
        # independently of whether an official alert is currently published.
        affected_locations = AffectedAreaRecord.query.count()

        situation_map_points = []
        for record in AffectedAreaRecord.query.order_by(AffectedAreaRecord.updated_at.desc()).limit(100).all():
            latitude = record.latitude if record.latitude is not None else (float(record.area.latitude) if record.area and record.area.latitude is not None else None)
            longitude = record.longitude if record.longitude is not None else (float(record.area.longitude) if record.area and record.area.longitude is not None else None)
            if latitude is not None and longitude is not None:
                situation_map_points.append({
                    "name": record.area_name or (record.area.area_name if record.area else "Affected area"),
                    "district": record.area.area_name if record.area else "",
                    "type": record.disaster_type, "severity": record.severity,
                    "description": record.description, "upazilas": record.upazilas or "",
                    "population": record.affected_population, "disruptions": record.disruptions or "",
                    "updated": record.updated_at.strftime("%d %b %Y, %I:%M %p UTC"),
                    "is_demo": bool(record.area_name and record.area_name.startswith("[DEMO]")),
                    "lat": latitude, "lng": longitude,
                })

        return render_template(
            "dashboard.html",
            active_alert_count=active_alerts.count(),
            recent_disaster_count=recent_disaster_count,
            affected_locations=affected_locations,
            available_shelters=Shelter.query.count(),
            recent_alerts=recent_alerts,
            situation_map_points=situation_map_points,
            alert_category_filter=alert_category_filter,
        )
