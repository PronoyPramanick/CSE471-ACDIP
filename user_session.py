from flask import redirect, session, url_for


def register_routes(app):
    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        return redirect(url_for("login"))
