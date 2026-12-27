#!/usr/bin/env python3
"""Like recent Threads and Instagram posts through an authenticated browser."""

import argparse
import json
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from langdetect import DetectorFactory, LangDetectException, detect_langs
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

DetectorFactory.seed = 0

PLATFORMS = ("threads", "instagram")
DEFAULT_KEYWORDS = (
    "duolingo",
    "anki",
    "waddly",
    "hellotalk",
    "tandem",
    "ligu",
    "lingwa",
    "app for vocabulary",
)
MAX_LIKES = 1000
MIN_ENGLISH_CONFIDENCE = 0.75
MAX_CANDIDATES_PER_PLATFORM = 50
THREADS_BASE = "https://www.threads.com"
INSTAGRAM_BASE = "https://www.instagram.com"
CHALLENGE_MARKERS = (
    "captcha",
    "challenge_required",
    "checkpoint",
    "confirm it's you",
    "suspicious login attempt",
    "too many requests",
    "unusual activity",
    "verify it's you",
)


class AutomationBlocked(RuntimeError):
    pass


class AuthenticationRequired(RuntimeError):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def normalize_post_url(platform, href):
    if not href:
        return None
    base = THREADS_BASE if platform == "threads" else INSTAGRAM_BASE
    parsed = urlsplit(urljoin(base, href))
    if parsed.scheme not in ("http", "https"):
        return None
    path = parsed.path
    if platform == "threads":
        match = re.match(r"^/@[^/]+/post/([A-Za-z0-9_-]+)", path)
        if not match or "threads." not in parsed.netloc:
            return None
        path = path[: match.end()]
    else:
        match = re.match(r"^/p/[A-Za-z0-9_-]+", path)
        if not match or "instagram.com" not in parsed.netloc:
            return None
        path = match.group(0) + "/"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def challenge_reason(url, body_text):
    url_lower = url.lower()
    if any(part in url_lower for part in ("/challenge/", "/checkpoint/", "captcha")):
        return f"challenge URL: {url}"
    text = (body_text or "").lower()
    for marker in CHALLENGE_MARKERS:
        if marker in text:
            return f"challenge text: {marker}"
    return None


def search_urls(platform, keyword):
    encoded = quote(keyword)
    if platform == "threads":
        return [f"{THREADS_BASE}/search?q={encoded}&serp_type=recent"]
    urls = [f"{INSTAGRAM_BASE}/explore/search/keyword/?q={encoded}"]
    if len(keyword.split()) == 1:
        urls.append(f"{INSTAGRAM_BASE}/explore/tags/{encoded}/")
    return urls


def parse_compact_count(value):
    """Parse an exact social count, returning None when it is not recognizable."""
    if value is None:
        return None
    cleaned = value.strip().replace(",", "")
    match = re.fullmatch(r"(?i)(\d+(?:\.\d+)?)\s*([KMB]?)", cleaned)
    if not match:
        return None
    number, suffix = match.groups()
    multiplier = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[
        suffix.upper()
    ]
    return int(float(number) * multiplier)


def classify_language(text):
    if not text or len(re.sub(r"\W", "", text)) < 3:
        return "language_unknown"
    try:
        languages = detect_langs(text)
    except LangDetectException:
        return "language_unknown"
    if not languages:
        return "language_unknown"
    detected = languages[0]
    if detected.lang == "en" and detected.prob >= MIN_ENGLISH_CONFIDENCE:
        return "english"
    return "non_english"


def clean_threads_caption(text):
    ignored = re.compile(
        r"^(?:Translate|Top|View activity|\d+\s*/\s*\d+|[\d.,]+[KMB]?|"
        r"\d{2}/\d{2}/\d{2,4}|Reply to .*)$",
        re.IGNORECASE,
    )
    lines = [line.strip() for line in (text or "").splitlines()]
    return "\n".join(line for line in lines if line and not ignored.fullmatch(line))


def parse_threads_post_date(text):
    match = re.search(r"(?m)^(\d{2}/\d{2}/(?:\d{2}|\d{4}))$", text or "")
    if not match:
        return None
    raw = match.group(1)
    date_format = "%m/%d/%y" if len(raw.rsplit("/", 1)[-1]) == 2 else "%m/%d/%Y"
    try:
        return datetime.strptime(raw, date_format).date()
    except ValueError:
        return None


def parse_instagram_post_date(metadata):
    match = re.search(r"\bon ([A-Za-z]+ \d{1,2}, \d{4}):", metadata or "")
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%B %d, %Y").date()
    except ValueError:
        return None


def post_is_from_today(page, platform, today=None, now=None):
    now = now or datetime.now(ZoneInfo("Europe/Berlin"))
    today = today or now.date()
    if platform == "threads":
        container = page.locator("div[data-pressable-container='true']").first
        text = container.inner_text(timeout=5000) if container.count() else ""
        posted_date = parse_threads_post_date(text)
        if posted_date is None:
            relative = re.search(r"(?m)^(\d+)([smh])$", text or "")
            if relative:
                amount, unit = relative.groups()
                unit_name = {"s": "seconds", "m": "minutes", "h": "hours"}[unit]
                delta = timedelta(**{unit_name: int(amount)})
                posted_date = (now - delta).date()
    else:
        metadata = page.locator("meta[name='description']").first.get_attribute(
            "content", timeout=5000
        ) or ""
        posted_date = parse_instagram_post_date(metadata)
    if posted_date is None:
        return "date_unknown"
    return "today" if posted_date == today else "not_today"


def instagram_caption_from_metadata(page):
    content = page.locator("meta[property='og:title']").first.get_attribute("content") or ""
    match = re.match(r'^.*?\bon Instagram:\s*"(.*)"\s*$', content, re.DOTALL)
    if match:
        return match.group(1)
    content = page.locator("meta[name='description']").first.get_attribute("content") or ""
    match = re.match(r'^.*?:\s*"(.*)"\.\s*$', content, re.DOTALL)
    return match.group(1) if match else ""


def is_instagram_reel(page):
    title = page.locator("meta[name='twitter:title']").first.get_attribute("content") or ""
    return bool(re.search(r"\bInstagram\s+reels?\b", title, re.IGNORECASE))


def post_caption(page, platform):
    if platform == "threads":
        container = page.locator("div[data-pressable-container='true']").first
        return clean_threads_caption(container.inner_text(timeout=5000)) if container.count() else ""
    heading = page.locator("article h1").first
    if heading.count():
        return heading.inner_text(timeout=5000)
    article = page.locator("article").first
    if article.count():
        return article.inner_text(timeout=5000)
    return instagram_caption_from_metadata(page)


def extract_like_count(page, platform, button):
    if platform == "threads":
        text = (button.inner_text(timeout=5000) or "").strip()
        text = re.sub(r"(?i)^(?:un)?like\s*", "", text).strip()
        if not text:
            return 0
        return parse_compact_count(text)
    metadata = page.locator("meta[name='description']").first.get_attribute(
        "content", timeout=5000
    ) or ""
    match = re.match(r"(?i)([\d.,]+(?:\.\d+)?\s*[KMB]?)\s+likes?\b", metadata)
    if match:
        return parse_compact_count(match.group(1))
    article = page.locator("article").first
    if article.count():
        text = article.inner_text(timeout=5000)
        matches = re.findall(r"(?i)([\d.,]+(?:\.\d+)?\s*[KMB]?)\s+likes?\b", text)
        if matches:
            return parse_compact_count(matches[-1])
    else:
        text = page_text(page)
    match = re.search(
        r"(?i)([\d.,]+(?:\.\d+)?\s*[KMB]?)\s*\n\s*Liked by\b", text
    )
    return parse_compact_count(match.group(1)) if match else None


def load_seen(path):
    if not path.exists():
        return {platform: {} for platform in PLATFORMS}
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return {platform: {} for platform in PLATFORMS}
    return {
        platform: data.get(platform, {}) if isinstance(data.get(platform, {}), dict) else {}
        for platform in PLATFORMS
    }


def save_seen(path, seen, maximum=5000):
    path.parent.mkdir(parents=True, exist_ok=True)
    trimmed = {}
    for platform in PLATFORMS:
        entries = sorted(
            seen.get(platform, {}).items(), key=lambda item: item[1], reverse=True
        )[:maximum]
        trimmed[platform] = dict(entries)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(trimmed, indent=2, sort_keys=True))
    temporary.replace(path)


def page_text(page):
    try:
        return page.locator("body").inner_text(timeout=5000)[:40000]
    except PlaywrightTimeoutError:
        return ""


def assert_usable(page):
    reason = challenge_reason(page.url, page_text(page))
    if reason:
        raise AutomationBlocked(reason)
    if "/accounts/login" in page.url.lower() or "/login" in page.url.lower():
        raise AuthenticationRequired(f"login required: {page.url}")


def has_session(context, domain):
    return any(
        cookie.get("name") == "sessionid" and domain in cookie.get("domain", "")
        for cookie in context.cookies()
    )


def require_session(context, platform):
    domain = "threads." if platform == "threads" else "instagram.com"
    if not has_session(context, domain):
        raise AuthenticationRequired(
            f"No {platform} session cookie found. Refresh SOCIAL_AUTH_STATE."
        )


def collect_post_urls(page, platform, keyword, wanted):
    found = []
    seen = set()
    for search_url in search_urls(platform, keyword):
        page.goto(search_url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(3500)
        assert_usable(page)
        for _ in range(3):
            hrefs = page.locator("a[href]").evaluate_all(
                "elements => elements.map(element => element.getAttribute('href'))"
            )
            for href in hrefs:
                normalized = normalize_post_url(platform, href)
                if normalized and normalized not in seen:
                    seen.add(normalized)
                    found.append(normalized)
            if len(found) >= wanted:
                return found[:wanted]
            page.mouse.wheel(0, 1400)
            page.wait_for_timeout(1500)
        if found:
            break
    return found[:wanted]


def visible_locator(page, selectors):
    for selector in selectors:
        locator = page.locator(selector)
        for index in range(min(locator.count(), 8)):
            candidate = locator.nth(index)
            if candidate.is_visible():
                return candidate
    return None


def like_button(page, unlike=False):
    label = "Unlike" if unlike else "Like"
    direct = visible_locator(
        page,
        (
            f"button[aria-label='{label}']",
            f"[role='button'][aria-label='{label}']",
        ),
    )
    if direct:
        return direct
    svg = visible_locator(
        page,
        (f"svg[aria-label='{label}']", f"svg[title='{label}']"),
    )
    if not svg:
        return None
    ancestor = svg.locator(
        "xpath=ancestor::*[self::button or @role='button'][1]"
    )
    return ancestor if ancestor.count() else svg


def like_post(page, platform, url, dry_run=False):
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2500)
    assert_usable(page)
    if platform == "instagram" and is_instagram_reel(page):
        return "reel"
    if like_button(page, unlike=True):
        return "already_liked"
    button = like_button(page)
    if not button:
        raise RuntimeError("No visible Like button; the page layout may have changed")
    language = classify_language(post_caption(page, platform))
    if language != "english":
        return language
    date_status = post_is_from_today(page, platform)
    if date_status != "today":
        return date_status
    like_count = extract_like_count(page, platform, button)
    if like_count is None:
        return "like_count_unknown"
    if like_count > MAX_LIKES:
        return "too_popular"
    if dry_run:
        return "candidate"
    button.click(timeout=10000)
    page.wait_for_timeout(random.randint(1800, 3200))
    assert_usable(page)
    if like_button(page, unlike=True):
        return "liked"
    raise RuntimeError("Like could not be verified")


def write_summary(path, summary):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, indent=2, sort_keys=True))


def process_platform(context, platform, keywords, limit, seen, seen_path, dry_run):
    require_session(context, platform)
    page = context.new_page()
    page.set_default_timeout(15000)
    result = {
        "liked": [],
        "already_liked": [],
        "candidates": [],
        "skipped": {},
        "errors": [],
    }
    attempted = set()
    examined = 0
    try:
        for keyword in keywords:
            urls = collect_post_urls(page, platform, keyword, wanted=15)
            for url in urls:
                if url in seen[platform] or url in attempted:
                    continue
                if examined >= MAX_CANDIDATES_PER_PLATFORM:
                    return result
                attempted.add(url)
                examined += 1
                try:
                    outcome = like_post(page, platform, url, dry_run=dry_run)
                except (AutomationBlocked, AuthenticationRequired):
                    raise
                except Exception as error:
                    result["errors"].append(f"Could not process a candidate: {error}")
                    continue
                if outcome == "candidate":
                    result["candidates"].append(url)
                elif outcome == "already_liked":
                    result["already_liked"].append(url)
                    seen[platform][url] = utc_now()
                    save_seen(seen_path, seen)
                elif outcome in {
                    "non_english",
                    "language_unknown",
                    "not_today",
                    "date_unknown",
                    "reel",
                    "too_popular",
                    "like_count_unknown",
                }:
                    result["skipped"][outcome] = result["skipped"].get(outcome, 0) + 1
                    if outcome in {"non_english", "not_today", "reel", "too_popular"}:
                        seen[platform][url] = utc_now()
                        save_seen(seen_path, seen)
                else:
                    result["liked"].append(url)
                    seen[platform][url] = utc_now()
                    save_seen(seen_path, seen)
                    page.wait_for_timeout(random.randint(1800, 3500))
                if len(result["liked"]) >= limit or (
                    dry_run and len(result["candidates"]) >= limit
                ):
                    return result
        return result
    finally:
        page.close()


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--auth-state", default="auth-state.json")
    parser.add_argument("--seen-file", type=Path, default=Path("state/seen.json"))
    parser.add_argument("--summary-file", type=Path, default=Path("state/last-run.json"))
    parser.add_argument("--keywords", nargs="+", default=list(DEFAULT_KEYWORDS))
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--platforms", nargs="+", choices=PLATFORMS, default=PLATFORMS)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--headful", action="store_true")
    return parser.parse_args()


def main():
    args = parse_args()
    if not 1 <= args.limit <= 20:
        raise ValueError("--limit must be between 1 and 20")
    auth_path = Path(args.auth_state)
    if not auth_path.exists():
        raise FileNotFoundError(
            f"{auth_path} is missing. Run setup_login.py or add SOCIAL_AUTH_STATE."
        )
    seen = load_seen(args.seen_file)
    save_seen(args.seen_file, seen)
    summary = {
        "started_at": utc_now(),
        "dry_run": args.dry_run,
        "limit_per_platform": args.limit,
        "keywords": args.keywords,
        "platforms": {},
    }
    exit_code = 0
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not args.headful)
        context = browser.new_context(
            storage_state=str(auth_path),
            viewport={"width": 1280, "height": 900},
            locale="en-US",
        )
        try:
            for platform in args.platforms:
                try:
                    result = process_platform(
                        context,
                        platform,
                        args.keywords,
                        args.limit,
                        seen,
                        args.seen_file,
                        args.dry_run,
                    )
                except Exception as error:
                    result = {
                        "liked": [],
                        "already_liked": [],
                        "candidates": [],
                        "skipped": {},
                        "errors": [str(error)],
                    }
                    exit_code = 1
                if result["errors"]:
                    exit_code = 1
                summary["platforms"][platform] = result
                print(
                    platform,
                    json.dumps(
                        {
                            "new_likes": len(result["liked"]),
                            "already_liked": len(result["already_liked"]),
                            "dry_run_candidates": len(result["candidates"]),
                            "skipped": result["skipped"],
                            "warnings": len(result["errors"]),
                        }
                    ),
                    flush=True,
                )
        finally:
            context.close()
            browser.close()
    summary["finished_at"] = utc_now()
    write_summary(args.summary_file, summary)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
