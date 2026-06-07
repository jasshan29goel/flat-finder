from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import BrowserContext, Page, TimeoutError as PlaywrightTimeoutError, sync_playwright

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

SKIP_POST_PHRASES = [
    "People you may know",
    "Suggested for you",
    "Groups you might like",
]

LISTING_HINT_RE = re.compile(
    r"\b("
    r"flat|flatmate|room|bhk|rent|rental|whatsapp|available|furnished|"
    r"accommodation|sharing|bedroom|apartment|deposit|hyderabad|gachibowli"
    r")\b",
    re.I,
)

SHORT_COMMENT_RE = re.compile(
    r"^(is it (still )?available|interested|pls?\.? dm|please dm|location\??|"
    r"still available|bump|any update)\.?$",
    re.I,
)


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
) -> ScrapeResult:
    browser_data_dir.mkdir(parents=True, exist_ok=True)
    result = ScrapeResult()
    context = open_browser_context(browser_data_dir, headless=headless)
    try:
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(LOGIN_URL, wait_until="domcontentloaded")
        time.sleep(2)
        if not _is_logged_in(page):
            raise LoginRequiredError(
                "Not logged in. Run: flat-finder login"
            )

        for group_url in group_urls:
            group_result = _scrape_single_group(
                page, group_url, scrape_config, db, verbose=verbose, headless=headless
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
    verbose: bool = False,
    headless: bool = True,
) -> ScrapeResult:
    result = ScrapeResult()
    group_name = group_display_name(group_url)
    if verbose:
        log_step(f"Scraping group: {group_name}")
        log_info(f"URL: {group_url}")

    page.goto(group_url, wait_until="domcontentloaded", timeout=30000)
    _prepare_group_feed(page, verbose=verbose)

    if "login" in page.url.lower() or "checkpoint" in page.url.lower():
        raise LoginRequiredError("Session expired or Facebook checkpoint. Run: flat-finder login")

    seen_ids: Set[str] = set()
    posts: List[Post] = []
    scraped_at = datetime.now(timezone.utc).isoformat()

    for i in range(scrape_config.scrolls):
        _scroll_feed(page)
        time.sleep(scrape_config.delay_seconds)
        _expand_see_more_buttons(page)
        is_last = i == scrape_config.scrolls - 1
        batch = _extract_posts(
            page,
            group_url,
            verbose=verbose and is_last,
            scraped_at=scraped_at,
        )
        for post in batch:
            if post.id not in seen_ids:
                seen_ids.add(post.id)
                posts.append(post)
        if verbose:
            feed_stats = _feed_stats(page)
            log_info(
                f"Scroll {i + 1}/{scrape_config.scrolls} — "
                f"feed articles: {feed_stats[0]}, posts: {feed_stats[1]}, "
                f"collected: {len(posts)}"
            )

    result.total_extracted = len(posts)

    if verbose:
        log_info(f"Found {len(posts)} posts in feed")
        if len(posts) == 0:
            _log_zero_posts_diagnostics(page, headless=headless)

    for post in posts:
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
        total, posts = _feed_stats(page)
        log_info(f"Initial feed scan: {total} articles, {posts} likely posts")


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


def _collect_feed_articles(page: Page) -> List[Dict[str, Any]]:
    """Extract post candidates in-browser from multiple feed structures."""
    raw = page.evaluate(
        """
        () => {
            const feed = document.querySelector('[role="feed"]');
            if (!feed) return [];

            const postLinkRe =
                /\\/posts\\/|permalink|story_fbid|pfbid|multi_permalinks/;
            const items = [];
            const seen = new Set();

            const collectFrom = (el, source) => {
                const text = (el.innerText || '').trim();
                if (!text || text.length < 15) return;

                const links = [...el.querySelectorAll('a[href]')]
                    .map((a) => a.href)
                    .filter((href) => postLinkRe.test(href));
                const blocks = [...el.querySelectorAll('div[dir="auto"]')]
                    .map((d) => (d.innerText || '').trim())
                    .filter((t) => t.length >= 8);

                const key = (links[0] || blocks[0] || text).slice(0, 160);
                if (seen.has(key)) return;
                seen.add(key);

                items.push({
                    aria: (el.getAttribute('aria-label') || '').trim(),
                    describedBy: (el.getAttribute('aria-describedby') || '').trim(),
                    text,
                    links,
                    blocks,
                    source,
                });
            };

            // Each feed child is usually one post card (post + its comments).
            for (const child of feed.children) {
                collectFrom(child, 'feed-child');
            }

            // Individual article nodes (some are comments, some are posts).
            for (const el of feed.querySelectorAll('[role="article"]')) {
                const aria = (el.getAttribute('aria-label') || '').trim().toLowerCase();
                const text = (el.innerText || '').trim();
                const hasDescribed = !!el.getAttribute('aria-describedby');
                const hasPostLink = [...el.querySelectorAll('a[href]')].some((a) =>
                    postLinkRe.test(a.href)
                );

                if (aria.startsWith('comment by') || aria.startsWith('reply by')) {
                    if (!hasDescribed && !hasPostLink && text.length < 120) {
                        continue;
                    }
                }
                collectFrom(el, 'article');
            }

            return items;
        }
        """
    )
    return raw if isinstance(raw, list) else []


def _is_comment_aria(aria_label: str) -> bool:
    lower = aria_label.lower()
    return lower.startswith("comment by") or lower.startswith("reply by")


def _looks_like_listing(text: str) -> bool:
    if _looks_like_short_comment(text):
        return False
    return bool(LISTING_HINT_RE.search(text)) or len(text) > 150


def _looks_like_short_comment(content: str) -> bool:
    lines = [line.strip() for line in content.split("\n") if line.strip()]
    if not lines:
        return False
    for line in lines:
        one_line = " ".join(line.split())
        if len(one_line) <= 90 and SHORT_COMMENT_RE.match(one_line):
            return True
    joined = " ".join(lines)
    if len(joined) <= 60 and SHORT_COMMENT_RE.match(joined):
        return True
    return False


def _article_skip_reason(item: Dict[str, Any]) -> Optional[str]:
    aria = item.get("aria") or ""
    text = item.get("text") or ""
    blocks = item.get("blocks") or []
    links = item.get("links") or []
    described = item.get("describedBy") or item.get("described_by") or ""
    source = item.get("source") or ""

    if any(phrase in text[:160] for phrase in SKIP_POST_PHRASES):
        return "suggested content"

    content = _clean_post_text(text, blocks)
    if len(content) < 15:
        return "no usable content after cleanup"

    if described or links or source == "feed-child":
        if _looks_like_short_comment(content) and not _looks_like_listing(content):
            return "short reply on post"
        return None

    if _is_comment_aria(aria):
        if _looks_like_listing(content) or len(content) >= 100:
            return None
        if _looks_like_short_comment(content) or len(content) < 80:
            return "short comment"
        return None

    if not links and len(content) < 25:
        return "likely composer or empty card"

    return None


def _feed_stats(page: Page) -> Tuple[int, int]:
    articles = _collect_feed_articles(page)
    posts = [a for a in articles if _article_skip_reason(a) is None]
    return len(articles), len(posts)


def _log_zero_posts_diagnostics(page: Page, headless: bool) -> None:
    articles = _collect_feed_articles(page)
    log_warn("No posts extracted. Diagnostics:")
    log_info(f"  [role=article] in feed: {len(articles)}")
    for i, item in enumerate(articles[:5]):
        reason = _article_skip_reason(item) or "would parse"
        preview = (item.get("text") or "")[:120]
        aria = item.get("aria") or "(none)"
        source = item.get("source") or "?"
        log_info(
            f"  article {i + 1}: skip={reason!r} source={source} "
            f"aria={aria!r} preview={preview!r}"
        )
    if headless:
        log_warn("  Try: flat-finder scrape --no-headless -v")
    log_warn("  Also check: are you a member of this group? Is the group URL correct?")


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


def _expand_see_more_buttons(page: Page) -> None:
    feed = page.query_selector('[role="feed"]')
    root = feed if feed else page
    for selector in [
        'div[role="button"]:has-text("See more")',
        'div[role="button"]:has-text("see more")',
    ]:
        buttons = root.query_selector_all(selector)
        for i in range(min(len(buttons), 30)):
            try:
                buttons[i].click(timeout=500)
            except Exception:
                pass


def _extract_posts(
    page: Page,
    group_url: str,
    verbose: bool = False,
    scraped_at: Optional[str] = None,
) -> List[Post]:
    scraped_at = scraped_at or datetime.now(timezone.utc).isoformat()
    articles = _collect_feed_articles(page)
    if not articles:
        if verbose:
            log_warn("No [role=article] elements found in feed")
        return []

    posts: List[Post] = []
    seen_ids: Set[str] = set()

    for i, item in enumerate(articles):
        reason = _article_skip_reason(item)
        if reason:
            if verbose and i < 8:
                preview = (item.get("text") or "")[:80]
                aria = (item.get("aria") or "")[:50]
                log_info(f"Skip article {i + 1}: {reason} — aria={aria!r} {preview!r}")
            continue

        parsed = _parse_article_item(item, group_url, scraped_at)
        if not parsed:
            if verbose and i < 8:
                log_info(f"Skip article {i + 1}: parse failed")
            continue
        if parsed.id in seen_ids:
            continue
        seen_ids.add(parsed.id)
        posts.append(parsed)

    return posts


def _parse_article_item(item: Dict[str, Any], group_url: str, scraped_at: str) -> Optional[Post]:
    text = item.get("text") or ""
    blocks = item.get("blocks") or []
    content = _clean_post_text(text, blocks)
    if len(content) < 15:
        return None

    post_url = _pick_post_url(item.get("links") or [])

    # if not post_url:
    #     print("\n=== NO POST URL ===")
    #     print("Links:", item.get("links"))
    #     print("Text:", content[:300])
    #     print("HTML:")
    #     print(item.get("html", "")[:5000])

    post_id = _make_post_id(post_url, content, group_url)
    posted_label = _extract_time_label(text)

    return Post(
        id=post_id,
        group_url=group_url,
        text=content,
        post_url=post_url,
        scraped_at=scraped_at,
        posted_label=posted_label,
    )


def _clean_post_text(raw: str, blocks: List[str]) -> str:
    ui_tokens = {
        "Like", "Comment", "Share", "Reply", "Send", "·", "See more", "See More",
        "Write something...", "Create a public post...",
    }
    parts: List[str] = []

    for block in blocks:
        cleaned = re.sub(r"\s*…?\s*See more\s*$", "", block, flags=re.I).strip()
        if len(cleaned) < 8 or cleaned in ui_tokens:
            continue
        if _looks_like_short_comment(cleaned) and not _looks_like_listing(cleaned):
            continue
        if cleaned not in parts:
            parts.append(cleaned)

    if parts:
        listing_parts = [p for p in parts if _looks_like_listing(p)]
        if listing_parts:
            return max(listing_parts, key=len)
        return max(parts, key=len)

    lines = [line.strip() for line in raw.split("\n") if line.strip()]
    filtered: List[str] = []
    for line in lines:
        if line in ui_tokens:
            continue
        if re.match(r"^[\d.,]+[kKmM]?$", line):
            continue
        if re.match(r"^\d+\s*(comments?|shares?|reactions?)$", line, re.I):
            continue
        if re.match(r"^\d+\s*(h|hr|hrs|m|min|d|day|w|week)", line, re.I):
            continue
        if len(line) >= 8:
            filtered.append(line)

    return "\n".join(filtered[:6])


def _pick_post_url(links: List[str]) -> Optional[str]:
    for href in links:
        if any(token in href for token in ("/posts/", "/permalink/", "story_fbid", "pfbid", "multi_permalinks")):
            return _normalize_facebook_url(href)
    return None


def _normalize_facebook_url(href: str) -> str:
    if href.startswith("http"):
        return href.split("?")[0]
    return f"https://www.facebook.com{href.split('?')[0]}"


def _make_post_id(post_url: Optional[str], text: str, group_url: str) -> str:
    if post_url:
        parsed = urlparse(post_url)
        if "story_fbid" in post_url:
            params = parse_qs(parsed.query)
            story_fbid = params.get("story_fbid", [None])[0]
            if story_fbid:
                return f"story:{story_fbid}"
        match = re.search(r"/posts/(\d+)", post_url)
        if match:
            return f"post:{match.group(1)}"
        match = re.search(r"pfbid[a-zA-Z0-9]+", post_url)
        if match:
            return match.group(0)
        return post_url
    digest = hashlib.sha256(f"{group_url}:{text[:500]}".encode()).hexdigest()[:32]
    return f"hash:{digest}"


def _extract_time_label(text: str) -> Optional[str]:
    lines = text.split("\n")
    for line in lines[:8]:
        line = line.strip()
        if re.match(r"^\d+\s*(h|hr|hrs|hour|hours|m|min|mins|d|day|days|w|week|weeks)\b", line, re.I):
            return line
        if re.match(r"^(Just now|Yesterday)$", line, re.I):
            return line
    return None


def group_display_name(group_url: str) -> str:
    path = urlparse(group_url).path.rstrip("/")
    name = path.split("/")[-1] if path else group_url
    if len(name) > 40:
        return name[:37] + "..."
    return name
