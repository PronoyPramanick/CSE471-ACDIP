"""Authorize the configured Gmail API client and save its refresh token locally.

Pass Google's downloaded OAuth client JSON. The callback URI comes from that
file so it always matches the redirect registered in Google Cloud.
"""
import argparse
import json
import os
import secrets
from pathlib import Path
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import urlopen

from dotenv import load_dotenv, set_key


load_dotenv()
parser = argparse.ArgumentParser()
parser.add_argument(
    "client_json",
    nargs="?",
    default=os.getenv("GMAIL_CLIENT_JSON"),
    help="Google OAuth client JSON downloaded from Google Cloud",
)
args = parser.parse_args()

if args.client_json:
    client_json_path = Path(args.client_json.rstrip("\\/"))
    if not client_json_path.is_file() and client_json_path.name.lower() == "credentials.json":
        downloads = Path.home() / "Downloads"
        candidates = sorted(downloads.glob("client_secret*.json"))
        if len(candidates) == 1:
            client_json_path = candidates[0]
        elif len(candidates) > 1:
            raise SystemExit(
                "Found multiple client_secret JSON files in Downloads. "
                "Pass the exact file path to gmail_setup.py."
            )
    if not client_json_path.is_file():
        raise SystemExit(
            f"OAuth client JSON not found: {args.client_json}. "
            "Pass its full path, for example: "
            'python gmail_setup.py "C:\\Users\\hp\\Downloads\\client_secret_....json"'
        )
    with client_json_path.open(encoding="utf-8") as client_file:
        document = json.load(client_file)
    client = document.get("web") or document.get("installed") or {}
    client_id = client.get("client_id")
    client_secret = client.get("client_secret")
    redirect_uris = client.get("redirect_uris", [])
    redirect = next((uri for uri in redirect_uris if urlparse(uri).hostname in {"127.0.0.1", "localhost"}), None)
    if os.getenv("GMAIL_CLIENT_ID") and os.getenv("GMAIL_CLIENT_ID") != client_id:
        raise SystemExit("The OAuth JSON client ID does not match GMAIL_CLIENT_ID in .env.")
    if os.getenv("GMAIL_CLIENT_SECRET") and os.getenv("GMAIL_CLIENT_SECRET") != client_secret:
        raise SystemExit("The OAuth JSON client secret does not match GMAIL_CLIENT_SECRET in .env.")
else:
    client_id = os.getenv("GMAIL_CLIENT_ID")
    client_secret = os.getenv("GMAIL_CLIENT_SECRET")
    redirect = os.getenv("GMAIL_OAUTH_REDIRECT_URI")
    if not redirect:
        raise SystemExit("Pass the downloaded OAuth client JSON so the exact registered redirect URI is used.")

if not client_id or not client_secret or not redirect:
    raise SystemExit("OAuth client ID, client secret, and a registered localhost redirect URI are required.")

redirect_parts = urlparse(redirect)
if redirect_parts.scheme != "http" or redirect_parts.hostname not in {"127.0.0.1", "localhost"}:
    raise SystemExit("This local helper supports only an HTTP localhost redirect URI.")
state = secrets.token_urlsafe(20)
result = {}
authorization_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
    "client_id": client_id,
    "redirect_uri": redirect,
    "response_type": "code",
    "state": state,
    "scope": "https://www.googleapis.com/auth/gmail.send",
    "access_type": "offline",
    "prompt": "consent",
})


class CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        callback = urlparse(self.path)
        if callback.path != (redirect_parts.path or "/"):
            self.send_error(404)
            return
        result.update({key: values[0] for key, values in parse_qs(callback.query).items()})
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            b"<h2>SURAKSHA Gmail authorization received.</h2>"
            b"<p>You can close this tab and return to the terminal.</p>"
        )

    def log_message(self, *_):
        pass


host = redirect_parts.hostname
port = redirect_parts.port or (443 if redirect_parts.scheme == "https" else 80)
try:
    server = HTTPServer((host, port), CallbackHandler)
except OSError as error:
    raise SystemExit(
        f"Could not bind OAuth callback at {host}:{port}. Stop the local SURAKSHA server, then retry."
    ) from error

print("Opening Google's consent page using the redirect URI registered for this client.", flush=True)
opened = webbrowser.open(authorization_url)
if not opened:
    print("Open this authorization URL in your browser:\n" + authorization_url, flush=True)

try:
    while "code" not in result and "error" not in result:
        server.handle_request()
finally:
    server.server_close()

if result.get("state") != state or "code" not in result:
    raise SystemExit(f"Google authorization failed: {result.get('error', 'state mismatch')}.")

token_request = urlencode({
    "code": result["code"],
    "client_id": client_id,
    "client_secret": client_secret,
    "redirect_uri": redirect,
    "grant_type": "authorization_code",
}).encode()
with urlopen("https://oauth2.googleapis.com/token", token_request, timeout=15) as response:
    token_data = json.load(response)
refresh_token = token_data.get("refresh_token")
if not refresh_token:
    raise SystemExit(
        "Google returned no refresh token. Revoke SURAKSHA's prior access in Google Account permissions, then retry."
    )

env_path = os.path.abspath(".env")
set_key(env_path, "GMAIL_CLIENT_ID", client_id)
set_key(env_path, "GMAIL_CLIENT_SECRET", client_secret)
set_key(env_path, "GMAIL_REFRESH_TOKEN", refresh_token)
print("Gmail authorization succeeded. OAuth credentials were saved to .env.")
