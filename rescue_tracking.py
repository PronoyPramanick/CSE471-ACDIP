from flask import render_template, request

from rescue_requests import RescueRequest


def register_routes(app):
    @app.route("/rescue-track", methods=["GET", "POST"])
    def rescue_track():
        rescue_request = None
        error = None

        if request.method == "POST":
            reference_code = request.form.get("reference_code", "").strip()

            if reference_code:
                rescue_request = RescueRequest.query.filter_by(
                    reference_code=reference_code
                ).first()

                if not rescue_request:
                    error = "No rescue request found. Please check your reference code."
            else:
                error = "Please enter your reference code."

        return render_template(
            "rescue_track.html",
            rescue_request=rescue_request,
            error=error,
        )
