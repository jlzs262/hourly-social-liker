#!/usr/bin/env python3
"""Open a visible browser and save an authenticated Playwright session."""

import argparse
import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright


def has_session(cookies, domain):
    return any(
        cookie.get("name") == "sessionid" and domain in cookie.get("domain", "")
        for cookie in cookies
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="auth-state.json")
    parser.add_argument("--timeout-minutes", type=int, default=15)
    args = parser.parse_args()

    output = Path(args.output)
    existing = {"storage_state": str(output)} if output.exists() else {}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context(viewport={"width": 1280, "height": 900}, **existing)
        threads = context.new_page()
        instagram = context.new_page()
        threads.goto("https://www.threads.com/", wait_until="domcontentloaded")
        instagram.goto("https://www.instagram.com/", wait_until="domcontentloaded")

        print("Log in to Threads and Instagram in the browser window.")
        print("The script detects the sessions automatically; do not type passwords here.")
        deadline = time.monotonic() + args.timeout_minutes * 60
        try:
            while time.monotonic() < deadline:
                cookies = context.cookies()
                threads_ok = has_session(cookies, "threads.")
                instagram_ok = has_session(cookies, "instagram.com")
                print(
                    f"Threads session: {'ready' if threads_ok else 'waiting'} | "
                    f"Instagram session: {'ready' if instagram_ok else 'waiting'}",
                    flush=True,
                )
                if threads_ok and instagram_ok:
                    state = context.storage_state()
                    state["origins"] = []
                    output.write_text(json.dumps(state))
                    print(f"Saved session state to {output}. Keep this file private.")
                    print("Upload its contents as the encrypted SOCIAL_AUTH_STATE GitHub secret.")
                    break
                time.sleep(5)
            else:
                raise TimeoutError(
                    "Login was not completed in time. Run setup_login.py again."
                )
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    main()
