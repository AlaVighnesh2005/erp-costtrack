"""Run the offline/API regression suite in disposable PostgreSQL schemas.

Requires TEST_DATABASE_URL for a disposable database. Each xdist worker owns a
separate schema via conftest.py.
"""
import base64
import os
from pathlib import Path
import secrets
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    env = os.environ.copy()
    test_url = env.get("TEST_DATABASE_URL")
    if not test_url:
        raise SystemExit("Set TEST_DATABASE_URL to a disposable PostgreSQL database.")
    env.update(DATABASE_URL=test_url, PYTHON_DOTENV_DISABLED="1",
               ORACLE_FUSION_BASE="https://oracle.example.test", CLERK_SECRET_KEY="qa-only", CLERK_PUBLISHABLE_KEY="",
               ORACLE_USER="", ORACLE_PASSWORD="", ORACLE_SERVICE_USER="", ORACLE_SERVICE_PASSWORD="",
               AUTH_MASTER_KEY=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
    env.pop("RUN_LIVE_API_TESTS", None)
    destination = ROOT / ".local" / "qa"
    destination.mkdir(parents=True, exist_ok=True)
    label = env.get("QA_REPORT_LABEL", "backend-tests")
    if not label.replace("-", "").isalnum():
        raise ValueError("QA_REPORT_LABEL must contain only letters, digits and hyphens")
    args = sys.argv[1:] or ["backend/tests"]
    with (destination / (label + ".log")).open("w", encoding="utf-8") as log:
        result = subprocess.run([sys.executable, "-m", "pytest", *args,
            "-p", "no:cacheprovider", "--junitxml=" + str(destination / (label + ".xml")), "-q"],
            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    print("Backend suite exit:", result.returncode, "log:", destination / (label + ".log"))
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
