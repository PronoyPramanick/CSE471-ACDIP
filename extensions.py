"""Shared Flask extensions.

`db` lives here (not in app.py) so feature modules such as shelters.py can
import it without importing app.py, which would create a circular import.
"""
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()
