from sqlalchemy import text


def register_routes(app, db):
    # Database connection test
    @app.route("/db-test")
    def db_test():
        try:
            db.session.execute(text("SELECT 1"))
            return "<h1>PostgreSQL Connection Successful!</h1>"

        except Exception:
            db.session.rollback()
            app.logger.exception("Database connection failed")

            return (
                "Database connection failed. "
                "Check your PostgreSQL service and .env settings.",
                500
            )

        finally:
            db.session.remove()
