"""OAuth for the YouTube Data API (installed-app flow).

1. In Google Cloud Console, create an OAuth client of type "Desktop app" and download it as client_secret.json
   into this folder.
2. The first `python quota_guard.py run` opens a browser to sign in to the channel; the token is saved to token.json.

Both files are in .gitignore. Never commit them.
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCOPES = ["https://www.googleapis.com/auth/youtube.force-ssl"]


def credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token = HERE / "token.json"
    creds = Credentials.from_authorized_user_file(str(token), SCOPES) if token.exists() else None
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        creds = InstalledAppFlow.from_client_secrets_file(str(HERE / "client_secret.json"), SCOPES).run_local_server(port=0)
    token.write_text(creds.to_json(), encoding="utf-8")
    return creds
