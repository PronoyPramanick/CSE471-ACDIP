"""End-to-end test for volunteer application using an isolated SQLite database."""

import os
import re
import tempfile

# Configure an isolated test database BEFORE importing the Flask app.
TEST_DB_DIR = tempfile.mkdtemp(prefix="volunteer_test_")

os.environ.update(
    DATABASE_URL=f"sqlite:///{TEST_DB_DIR}/test.db",
    GMAIL_CLIENT_ID="",
    GMAIL_CLIENT_SECRET="",
    GMAIL_REFRESH_TOKEN="",
)

from app import app, db
from damage import Area
from volunteer import Application


def test_volunteer_application_end_to_end():
    """Test volunteer application, admin approval and password setup."""

    # Create test database and initial admin.
    with app.app_context():
        db.create_all()

        seed_result = app.test_cli_runner().invoke(
            args=["damage", "seed-areas"]
        )

        admin_result = app.test_cli_runner().invoke(
            args=["create-admin"],
            input="A\na@x.com\npass12345\npass12345\n",
        )

        district = Area.query.first()
        assert district is not None, "No test area was created"

        district_id = str(district.id)

    client = app.test_client()

    # Extract CSRF token from a page.
    def get_csrf(url):
        response = client.get(url)
        assert response.status_code == 200, (
            f"Could not open {url}: {response.status_code}"
        )

        match = re.search(
            r'name="csrf"\s+value="([^"]+)"',
            response.get_data(as_text=True),
        )

        assert match is not None, f"CSRF token not found on {url}"
        return match.group(1)

    # Unauthenticated access must be blocked.
    assert client.get("/volunteer").status_code == 302
    assert client.get("/staff/volunteers").status_code == 302

    # Submit a volunteer application.
    response = client.post(
        "/volunteer/apply",
        data=dict(
            csrf=get_csrf("/volunteer/apply"),
            full_name="Test",
            email="v@x.com",
            phone="01700000000",
            address_text="Dhaka",
            area_id=district_id,
            relevant_skills="First aid",
            areas_of_interest="Relief",
        ),
    )

    assert response.status_code in (200, 302)

    with app.app_context():
        application = Application.query.one()
        application_id = application.id

    # Log in as admin.
    response = client.post(
        "/login",
        data=dict(
            email="a@x.com",
            password="pass12345",
            role="admin",
        ),
    )

    assert response.status_code == 302

    # Approve the volunteer application.
    response = client.post(
        f"/staff/volunteers/{application_id}",
        follow_redirects=True,
        data=dict(
            csrf=get_csrf("/staff/volunteers"),
            decision="APPROVED",
        ),
    )

    page = response.get_data(as_text=True)

    # Extract the one-time password setup link.
    link_match = re.search(
        r"/volunteer/password/[\w.\-]+",
        page,
    )

    assert link_match is not None, (
        "Volunteer password setup link was not generated"
    )

    password_link = link_match.group(0)

    # Set the volunteer password.
    response = client.post(
        password_link,
        data=dict(
            csrf=get_csrf(password_link),
            password="newpass123",
        ),
    )

    assert response.status_code == 302

    # The one-time link must not work again.
    assert client.get(password_link).status_code == 302

    # Log in as the approved volunteer.
    response = client.post(
        "/volunteer/login",
        data=dict(
            csrf=get_csrf("/volunteer/login"),
            email="v@x.com",
            password="newpass123",
        ),
    )

    assert response.status_code == 302

    # Verify volunteer dashboard access.
    dashboard = client.get("/volunteer")

    assert dashboard.status_code == 200
    assert "Welcome, Test" in dashboard.get_data(as_text=True)

    print("ALL CHECKS PASSED")