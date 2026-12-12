"""One-time setup: lets the Gmail account that will send SURAKSHA emails approve access,
then saves GMAIL_REFRESH_TOKEN into .env."""
import json, os, re, secrets, webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import urlopen

from dotenv import load_dotenv

load_dotenv()
client_id, client_secret = os.getenv("GMAIL_CLIENT_ID"), os.getenv("GMAIL_CLIENT_SECRET")
if not client_id or not client_secret:
    raise SystemExit("Put GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET in .env first.")

redirect, state, got = "http://127.0.0.1:8765", secrets.token_urlsafe(16), {}
link = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(dict(
    client_id=client_id, redirect_uri=redirect, response_type="code", state=state,
    scope="https://www.googleapis.com/auth/gmail.send", access_type="offline", prompt="consent"))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        got.update({k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()})
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Done. You can close this tab and go back to VS Code.")

    def log_message(self, *args):
        pass


print("Opening your browser. If nothing opens, paste this link into Chrome:\n" + link)
webbrowser.open(link)
server = HTTPServer(("127.0.0.1", 8765), Handler)
while "code" not in got and "error" not in got:
    server.handle_request()
if got.get("state") != state or "code" not in got:
    raise SystemExit(f"Google did not approve: {got.get('error', 'wrong state')}")

form = urlencode(dict(code=got["code"], client_id=client_id, client_secret=client_secret,
                      redirect_uri=redirect, grant_type="authorization_code")).encode()
with urlopen("https://oauth2.googleapis.com/token", form, timeout=15) as res:
    token = json.load(res).get("refresh_token")
if not token:
    raise SystemExit("No refresh token returned. Remove SURAKSHA at myaccount.google.com/permissions and run again.")

text = open(".env", encoding="utf-8").read()
line = f"GMAIL_REFRESH_TOKEN={token}"
text = re.sub(r"^GMAIL_REFRESH_TOKEN=.*$", line, text, flags=re.M) if "GMAIL_REFRESH_TOKEN=" in text \
    else text.rstrip("\n") + "\n" + line + "\n"
open(".env", "w", encoding="utf-8").write(text)
print("Saved. Now run: python -m flask --app app volunteer gmail-test your-email@gmail.com")
