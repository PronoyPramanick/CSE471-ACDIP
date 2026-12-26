# SURAKSHA — Adaptive Community Disaster Intelligence Platform

SURAKSHA is a disaster management platform for sharing emergency information and coordinating rescue, shelter, volunteer, and relief activities in Bangladesh.

**Course:** CSE471 — System Analysis and Design  
**Institution:** BRAC University

## Current project status

The Flask app has login, registration, a disaster alert dashboard, logout, and a PostgreSQL connection check. Registration supports `citizen` and `volunteer` accounts. Administrators can publish and resolve alerts; signed-in users can view active alerts. Missing and found reports use the existing ERD tables. Active reports appear publicly as soon as they are submitted; authorized staff can update a missing report to found. Reporter contacts, photos, report notes, and possible matches remain restricted to authorized staff. The shared Neon database currently contains the 46 tables from the corrected ERD.

Several platform areas are still under development. The current login code uses the legacy `users` table; it does not yet authenticate against the ERD's `staff_users` and `staff_roles` tables. Public admin registration is disabled. Repository migrations create the app's legacy `users` table and its `app_disaster_alerts` dashboard table; they do not create the 46 ERD tables in a brand-new database.

## Technology

- Python 3.11 or later
- Flask and Flask-SQLAlchemy
- PostgreSQL on Neon (or a local PostgreSQL server)
- Flask-Migrate / Alembic
- psycopg2-binary
- HTML, CSS, Bootstrap, and JavaScript

## Set up the project on Windows

### 1. Clone the repository

```powershell
git clone https://github.com/PronoyPramanick/CSE471-ACDIP.git
cd CSE471-ACDIP
```

### 2. Create and activate a virtual environment

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks activation, run this once in the current terminal, then activate again:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

### 3. Install dependencies

```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

`psycopg2-binary` is a Python package. Install it with `pip`; do not enter its name as a PowerShell command.

### 4. Configure the database connection

Copy the example environment file and edit `.env`:

```powershell
Copy-Item .env.example .env
notepad .env
```

Set `DATABASE_URL` to the PostgreSQL connection string for the project’s Neon database. Ask the project owner for an authorized connection string; the README and GitHub repository must not contain database passwords. Set `SECRET_KEY` to a long, random value as well.

To generate a random `SECRET_KEY` in PowerShell, run:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Copy the output into `.env` as the value of `SECRET_KEY`.

Example format (replace the placeholders with your own values):

```env
DATABASE_URL=postgresql://USER:PASSWORD@HOST/DBNAME?sslmode=require&channel_binding=require
SECRET_KEY=replace-with-a-long-random-value
```

The project loads `.env` automatically. `.env` is ignored by Git, so each developer keeps their own local copy. When using Neon, a separate local PostgreSQL installation is not required.

Volunteer approval emails use the Gmail API. Add the OAuth client ID and secret, sender Gmail address, and `BASE_URL` (the public app URL if applicants access it remotely) to `.env`. To authorize Gmail, pass Google's downloaded OAuth client JSON to the setup helper:

```powershell
python gmail_setup.py C:\path\to\client_secret.json
```

The helper uses a localhost redirect URI already registered in that client JSON and saves the refresh token to `.env`. Stop the local Flask server first if it is already using the registered callback port.

### 5. Create or update the database tables

With `.venv` active and `.env` configured, run:

```powershell
python -m flask --app app db upgrade
```

This applies the repository’s Alembic migrations, including the legacy `users` table needed by the current login and registration code. The 46 ERD tables are already in the shared Neon database. If you connect to a different, empty database, these migrations will not create that full schema yet. Run this command after pulling changes that add a migration.

### 6. Start and open the app

```powershell
python app.py
```

Open these pages in a browser:

- Login: <http://127.0.0.1:5000/>
- Register: <http://127.0.0.1:5000/register>
- PostgreSQL connection check: <http://127.0.0.1:5000/db-test>

The connection check only verifies that the app can reach PostgreSQL. To stop the development server, press `Ctrl+C` in the terminal.

To try account creation, open `/register`, create a citizen or volunteer account, then sign in at `/` using the matching account type. The app stores a password hash in the database, not the raw password. Admin registration is intentionally not public. Create an administrator from a trusted terminal with:

```powershell
python -m flask --app app create-admin
```

The command prompts for the administrator name, email, and password.

### Disaster alert dashboard

After pulling changes that add migrations, update the shared database before starting the app:

```powershell
python -m flask --app app db upgrade
```

Signed-in citizens, volunteers, and administrators can view active alerts at `/dashboard`. Administrators can publish alerts with a type, severity, location, and safety details, then mark them resolved. Alerts are stored in `app_disaster_alerts`; this app-owned table is separate from the corrected ERD tables.

### Missing & Found person reporting

Public reporting starts at `/person-reports/`; submit a missing-person report at `/person-reports/new/missing` or a found-person report at `/person-reports/new/found`. Reports, contact methods, and uploaded photos are private and are not listed publicly. Authorized administrators review reports at `/person-reports/staff` and can generate possible matches based on age, report time, location, and physical-description terms. Suggestions stay unverified until staff review. The staff workflow requires an identity check before recording reunification and a separate safe-recipient/guardian check. Private photos are stored under the ignored `instance/person_report_photos` directory and served only through the staff-only route.

## Deploy on Render

The repository includes a Render Blueprint in `render.yaml`. To deploy it:

1. Sign in to Render and choose **New > Blueprint**.
2. Connect `PronoyPramanick/CSE471-ACDIP` and select the `main` branch.
3. Review the Blueprint. Render creates the `suraksha` Python web service.
4. Set `DATABASE_URL` to a PostgreSQL connection string for a database that already has the project schema. The app supports the shared Neon database or another PostgreSQL database whose schema has been initialized.
5. Let Render generate `SECRET_KEY`, then create the service and wait for the deploy to finish.

The Blueprint installs `requirements.txt`, starts the Flask app with Gunicorn, and checks `/login`. Optional integrations need their own environment variables in Render: `GEMINI_API_KEY`, `OPENWEATHER_API_KEY`, and the `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN`, and `GMAIL_SENDER_EMAIL` values for Gmail notifications. Set `BASE_URL` to the public `https://<service>.onrender.com` URL if notification emails should contain working links.

Apply any pending Alembic migrations to the configured database with `python -m flask --app app db upgrade` before relying on the deployed app. Do not point this at a shared database without checking with its owner first.

The free Render service uses an ephemeral filesystem. This app stores damage photos, missing/found report photos, and private volunteer uploads under `instance/`, so those files can be lost when the service restarts, spins down, or redeploys. For durable uploads, use external object storage or upgrade to a paid service with a persistent disk mounted at `/opt/render/project/src/instance`.

## Working with the shared Neon database

All developers using the same Neon database see the same database records. Coordinate before changing or deleting shared data. Do not run `flask db downgrade` against the shared database unless the project owner has reviewed the change.

Never commit `.env`, passwords, or other credentials. Do not paste a Neon connection string into source code, README files, screenshots, or public chat. If a database password has been exposed, rotate it in Neon and update each authorized developer's `.env`.

## Git workflow

Use a separate branch for each task and commit only project files:

```powershell
git switch -c feature/your-task
git status
git add app.py migrations README.md requirements.txt
git commit -m "Describe your change"
```

Before pushing, check `git status` and make sure `.env` is not listed.

## Project structure

```text
app.py                  Flask app, routes, and current user model
missing_found.py        Private missing/found report and staff match workflow
migrations/             Alembic configuration and database migrations
templates/              Jinja HTML pages
static/                 CSS, images, and other static assets
requirements.txt        Python dependencies
.env.example            Safe template for local environment settings
```

## Database notes

- PostgreSQL is the project's database. The connection string is read from `DATABASE_URL`.
- The shared Neon database contains the SURAKSHA tables described in the corrected database schema. Repository migrations currently cover the app's legacy `users` table and its `app_disaster_alerts` dashboard table, not the full ERD.
- Existing MySQL records are not copied automatically. Data migration from MySQL must be handled separately.
- The current registration form creates citizen and volunteer accounts in `users`; it does not create staff or admin accounts. Administrators are created with the `create-admin` Flask command and also use the legacy `users` table.

## Project status

Under development.

## Module 1: Damage reporting

Public: `/damage/report`, `/damage`. Staff: `/staff/damage` (sign in as Administrator).
Photos are saved in `instance/damage_photos` (or `UPLOAD_DIR`). Test: `python test_damage.py`.
<!-- GitHub contribution verification test -->
