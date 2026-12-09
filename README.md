# SURAKSHA — Adaptive Community Disaster Intelligence Platform

SURAKSHA is a disaster management platform for sharing emergency information and coordinating rescue, shelter, volunteer, and relief activities in Bangladesh.

**Course:** CSE471 — System Analysis and Design  
**Institution:** BRAC University

## Current project status

The Flask app currently has login, registration, a basic dashboard, logout, and a PostgreSQL connection check. Registration supports `citizen` and `volunteer` accounts. The shared Neon database currently contains the 46 tables from the corrected ERD.

Several platform areas are still under development. The current login code uses the legacy `users` table; it does not yet authenticate against the ERD's `staff_users` and `staff_roles` tables. Admin registration and admin-only features are not implemented yet. The migrations currently checked into this repository manage the legacy `users` table; they do not create the 46 ERD tables in a brand-new database.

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

To try account creation, open `/register`, create a citizen or volunteer account, then sign in at `/`. The app stores a password hash in the database, not the raw password. Admin registration is not available yet.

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
migrations/             Alembic configuration and database migrations
templates/              Jinja HTML pages
static/                 CSS, images, and other static assets
requirements.txt        Python dependencies
.env.example            Safe template for local environment settings
```

## Database notes

- PostgreSQL is the project's database. The connection string is read from `DATABASE_URL`.
- The shared Neon database contains the SURAKSHA tables described in the corrected database schema. They are not yet represented by migrations in this repository.
- Existing MySQL records are not copied automatically. Data migration from MySQL must be handled separately.
- The current registration form creates citizen and volunteer accounts in `users`; it does not create staff or admin accounts.

## Project status

Under development.
