from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from playwright.sync_api import (
    BrowserContext,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from flat_finder.config import ScrapeConfig
from flat_finder.db import Database, Post
from flat_finder.log import log_fetch, log_info, log_step, log_warn

LOGIN_URL = "https://www.facebook.com/"
LOGIN_CHECK_SELECTORS = [
    '[aria-label="Your profile"]',
    '[aria-label="Account"]',
    'div[role="navigation"]',
    '[role="feed"]',
]

# Posts are read from Facebook's own GraphQL responses rather than the rendered
# DOM. The feed arrives via these queries (initial load + scroll pagination);
# we match on the query name Facebook puts in the x-fb-friendly-name header.
GRAPHQL_URL_HINT = "/api/graphql"
FEED_FRIENDLY_RE = re.compile(r"Feed|Stories|GroupDiscussionRoot", re.I)


class LoginRequiredError(Exception):
    pass


class ScrapeResult:
    def __init__(self) -> None:
        self.new_count = 0
        self.updated_count = 0
        self.total_extracted = 0


def open_browser_context(browser_data_dir: Path, headless: bool = False) -> BrowserContext:
    playwright = sync_playwright().start()
    context = playwright.chromium.launch_persistent_context(
        user_data_dir=str(browser_data_dir),
        headless=headless,
        viewport={"width": 1280, "height": 900},
        locale="en-US",
        args=["--disable-blink-features=AutomationControlled"],
    )
    context._playwright = playwright  # type: ignore[attr-defined]
    return context


def close_browser_context(context: BrowserContext) -> None:
    playwright = getattr(context, "_playwright", None)
    context.close()
    if playwright:
        playwright.stop()


def run_login_flow(browser_data_dir: Path) -> None:
    browser_data_dir.mkdir(parents=True, exist_ok=True)
    context = open_browser_context(browser_data_dir, headless=False)
    try:
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(LOGIN_URL, wait_until="domcontentloaded")
        print("Log into Facebook in the browser window, then press Enter here...")
        input()
        if not _is_logged_in(page):
            raise LoginRequiredError(
                "Login not detected. Complete Facebook login, then run flat-finder login again."
            )
        print("Session saved.")
    finally:
        close_browser_context(context)


def scrape_groups(
    group_urls: List[str],
    scrape_config: ScrapeConfig,
    db: Database,
    browser_data_dir: Path,
    headless: bool = True,
    verbose: bool = False,
    max_days: int = 1,
) -> ScrapeResult:
    browser_data_dir.mkdir(parents=True, exist_ok=True)
    result = ScrapeResult()
    context = open_browser_context(browser_data_dir, headless=headless)
    try:
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(LOGIN_URL, wait_until="domcontentloaded")
        time.sleep(2)
        if not _is_logged_in(page):
            raise LoginRequiredError("Not logged in. Run: flat-finder login")

        for group_url in group_urls:
            group_result = _scrape_single_group(
                page, group_url, scrape_config, db, max_days=max_days, verbose=verbose
            )
            result.new_count += group_result.new_count
            result.updated_count += group_result.updated_count
            result.total_extracted += group_result.total_extracted
    finally:
        close_browser_context(context)
    return result


def _scrape_single_group(
    page: Page,
    group_url: str,
    scrape_config: ScrapeConfig,
    db: Database,
    max_days: int = 1,
    verbose: bool = False,
) -> ScrapeResult:
    result = ScrapeResult()
    group_name = group_display_name(group_url)
    cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=max_days)).isoformat()
    scraped_at = datetime.now(timezone.utc).isoformat()
    if verbose:
        log_step(f"Scraping group: {group_name}")
        log_info(f"URL: {group_url}")
        log_info(f"Window: posts from the last {max_days} day(s)")

    # Capture the raw text of every feed GraphQL response as we scroll.
    feed_bodies: List[str] = []

    def on_response(response) -> None:
        try:
            if GRAPHQL_URL_HINT not in response.url:
                return
            if not FEED_FRIENDLY_RE.search(_friendly_name(response)):
                return
            try:
                feed_bodies.append(response.text())
            except Exception:
                return
        except Exception:
            # Capturing must never interrupt scrolling.
            pass

    posts: Dict[str, Post] = {}
    parsed = 0

    def drain_new_bodies() -> None:
        nonlocal parsed
        while parsed < len(feed_bodies):
            body = feed_bodies[parsed]
            parsed += 1
            for obj in _parse_graphql_objects(body):
                for node in _find_story_nodes(obj):
                    post = _node_to_post(node, group_url, scraped_at)
                    if post and post.id not in posts:
                        posts[post.id] = post

    page.on("response", on_response)
    try:
        page.goto(_chronological_url(group_url), wait_until="domcontentloaded", timeout=30000)
        _prepare_group_feed(page, verbose=verbose)

        if "login" in page.url.lower() or "checkpoint" in page.url.lower():
            raise LoginRequiredError("Session expired or Facebook checkpoint. Run: flat-finder login")

        # Days-based stopping: keep scrolling while new posts from inside the
        # window keep appearing. Stop once they dry up (we've scrolled past the
        # cutoff, or the feed stopped loading). scrolls acts only as a safety cap.
        max_scrolls = max(scrape_config.scrolls, 40)
        in_window = 0
        stale = 0
        for i in range(max_scrolls):
            _scroll_feed(page)
            page.wait_for_timeout(int(scrape_config.delay_seconds * 1000))
            drain_new_bodies()

            current_in_window = sum(
                1 for p in posts.values() if p.posted_at and p.posted_at >= cutoff_iso
            )
            stale = stale + 1 if current_in_window == in_window else 0
            in_window = current_in_window

            if verbose:
                log_info(
                    f"Scroll {i + 1}/{max_scrolls} — posts: {len(posts)}, "
                    f"within last {max_days}d: {in_window} (idle scrolls: {stale})"
                )
            # Stop after 3 scrolls with no new in-window posts (and a small floor
            # so we don't quit before the feed has had a chance to load).
            if stale >= 3 and i >= 2:
                break
    finally:
        page.remove_listener("response", on_response)

    drain_new_bodies()  # catch any responses that arrived after the last scroll

    result.total_extracted = len(posts)
    if verbose:
        oldest = min((p.posted_at for p in posts.values() if p.posted_at), default=None)
        log_info(
            f"Extracted {len(posts)} posts from {len(feed_bodies)} feed responses; "
            f"oldest post seen: {oldest or 'unknown'}"
        )
        if not posts:
            log_warn(
                "No posts parsed. Confirm you are a member of this group, that the "
                "chronological feed loaded, and try a larger --days value."
            )

    for post in posts.values():
        is_new = db.upsert_post(post)
        if is_new:
            result.new_count += 1
        else:
            result.updated_count += 1
        if verbose:
            log_fetch(group_name, post.post_url, post.text, is_new)

    return result


def _prepare_group_feed(page: Page, verbose: bool = False) -> None:
    try:
        page.wait_for_selector('[role="feed"]', timeout=15000)
    except PlaywrightTimeoutError:
        if verbose:
            log_warn("Timed out waiting for [role=feed]. Page may not have loaded fully.")

    time.sleep(2)
    for _ in range(2):
        page.evaluate("window.scrollBy(0, 600)")
        time.sleep(0.8)
    page.evaluate("window.scrollTo(0, 0)")
    time.sleep(1)

    if verbose:
        log_info(f"Page title: {page.title()}")
        log_info(f"Current URL: {page.url}")


def _scroll_feed(page: Page) -> None:
    page.evaluate(
        """
        () => {
            const feed = document.querySelector('[role="feed"]');
            if (feed) {
                feed.lastElementChild?.scrollIntoView({ behavior: 'smooth' });
            } else {
                window.scrollTo(0, document.body.scrollHeight);
            }
        }
        """
    )


def _is_logged_in(page: Page) -> bool:
    for selector in LOGIN_CHECK_SELECTORS:
        if page.locator(selector).count() > 0:
            return True
    url = page.url
    if "login" in url or "checkpoint" in url:
        return False
    if page.locator('input[name="email"]').count() > 0:
        return False
    return "facebook.com" in url and page.locator("body").count() > 0


# --- GraphQL parsing -------------------------------------------------------

def _friendly_name(response) -> str:
    try:
        name = response.request.headers.get("x-fb-friendly-name")
        if name:
            return name
    except Exception:
        pass
    try:
        post_data = response.request.post_data or ""
        match = re.search(r"fb_api_req_friendly_name=([^&]+)", post_data)
        if match:
            return match.group(1)
    except Exception:
        pass
    return ""


def _parse_graphql_objects(text: str) -> List[Any]:
    """Facebook streams feed responses as one main JSON object followed by
    deferred chunks, concatenated (usually newline-delimited). Parse them all."""
    text = text.strip()
    if not text:
        return []
    try:
        return [json.loads(text)]
    except Exception:
        pass
    objects: List[Any] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            objects.append(json.loads(line))
        except Exception:
            pass
    if objects:
        return objects
    decoder = json.JSONDecoder()
    idx, length = 0, len(text)
    while idx < length:
        while idx < length and text[idx] in " \t\r\n":
            idx += 1
        if idx >= length:
            break
        try:
            obj, end = decoder.raw_decode(text, idx)
            objects.append(obj)
            idx = end
        except Exception:
            break
    return objects


def _find_story_nodes(root: Any) -> List[Dict[str, Any]]:
    """A post lives in any dict where comet_sections.content.story.wwwURL exists.
    There is one such node per post, whether it arrives inline (edges[i].node)
    or as a streamed chunk (data.node)."""
    found: List[Dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            sections = node.get("comet_sections")
            if isinstance(sections, dict):
                content = sections.get("content")
                if isinstance(content, dict):
                    story = content.get("story")
                    if isinstance(story, dict) and isinstance(story.get("wwwURL"), str):
                        found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(root)
    return found


def _node_text(story: Dict[str, Any]) -> str:
    """Longest message text under the story (robust to the message /
    message_container / match-renderer mirrors), falling back to attachment
    titles for image-only listing posts."""
    messages: List[str] = []

    def collect_messages(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "message" and isinstance(value, dict):
                    text = value.get("text")
                    if isinstance(text, str) and text.strip():
                        messages.append(text)
                collect_messages(value)
        elif isinstance(node, list):
            for item in node:
                collect_messages(item)

    collect_messages(story)
    if messages:
        return max(messages, key=len).strip()

    titles: List[str] = []

    def collect_titles(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "title_with_entities" and isinstance(value, dict):
                    text = value.get("text")
                    if isinstance(text, str) and text.strip():
                        titles.append(text)
                collect_titles(value)
        elif isinstance(node, list):
            for item in node:
                collect_titles(item)

    collect_titles(story)
    return max(titles, key=len).strip() if titles else ""


def _node_creation_time(node: Any) -> Optional[int]:
    """First creation_time found (a bare unix int in the feed; a {timestamp}
    object elsewhere)."""
    box: List[Optional[int]] = [None]

    def walk(n: Any) -> None:
        if box[0] is not None:
            return
        if isinstance(n, dict):
            for key, value in n.items():
                if key == "creation_time":
                    if isinstance(value, int):
                        box[0] = value
                        return
                    if isinstance(value, dict) and isinstance(value.get("timestamp"), int):
                        box[0] = value["timestamp"]
                        return
                walk(value)
                if box[0] is not None:
                    return
        elif isinstance(n, list):
            for item in n:
                walk(item)
                if box[0] is not None:
                    return

    walk(node)
    return box[0]


def _clean_permalink(www_url: str) -> str:
    return www_url.split("?")[0]


def _post_id_from_url(url: str) -> Optional[str]:
    match = re.search(r"/(?:permalink|posts)/(\d+)", url)
    return match.group(1) if match else None


def _group_url_from_permalink(permalink: str, fallback: str) -> str:
    """Attribute a post to the group in its own permalink, not the scrape window.

    Trailing pagination responses from the previous group can arrive after we
    navigate to the next one, so the capturing window is not a reliable source
    of group identity. The permalink is. Also normalizes vanity vs numeric
    handles (e.g. /groups/flatandflatmateshyderabad vs /groups/794541394068212).
    """
    match = re.search(r"(https://www\.facebook\.com/groups/[^/?#]+)", permalink)
    return match.group(1) if match else fallback


def _node_to_post(
    node: Dict[str, Any], group_url: str, scraped_at: str
) -> Optional[Post]:
    story = node.get("comet_sections", {}).get("content", {}).get("story", {})
    www_url = story.get("wwwURL")
    if not isinstance(www_url, str):
        return None

    permalink = _clean_permalink(www_url)
    text = _node_text(story)
    if not text:
        return None

    post_id = (
        _post_id_from_url(permalink)
        or (story.get("post_id") if isinstance(story.get("post_id"), str) else None)
        or (node.get("post_id") if isinstance(node.get("post_id"), str) else None)
    )
    if not post_id:
        post_id = hashlib.sha256(permalink.encode()).hexdigest()[:16]

    timestamp = _node_creation_time(node)
    posted_at = (
        datetime.fromtimestamp(timestamp, timezone.utc).isoformat() if timestamp else None
    )

    return Post(
        id=f"post:{post_id}",
        group_url=_group_url_from_permalink(permalink, group_url),
        text=text,
        post_url=permalink,
        scraped_at=scraped_at,
        posted_label=None,
        posted_at=posted_at,
    )


def _chronological_url(group_url: str) -> str:
    """Force the group feed into chronological (newest-first) order so that
    scrolling becomes a backward walk through time. Without this the feed is
    engagement-ranked and 'scroll until older than N days' has no meaning."""
    if "sorting_setting=" in group_url:
        return group_url
    separator = "&" if "?" in group_url else "?"
    return f"{group_url}{separator}sorting_setting=CHRONOLOGICAL"


def group_display_name(group_url: str) -> str:
    path = urlparse(group_url).path.rstrip("/")
    name = path.split("/")[-1] if path else group_url
    if len(name) > 40:
        return name[:37] + "..."
    return name