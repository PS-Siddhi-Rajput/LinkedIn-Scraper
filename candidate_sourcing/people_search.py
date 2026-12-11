"""LinkedIn People Search scraper with persistent pagination and free-account safeguards."""

import asyncio
import logging
import random
from typing import List, Optional, Tuple
from urllib.parse import urlencode
from playwright.async_api import Page

from linkedin_scraper.callbacks import ProgressCallback, SilentCallback
from linkedin_scraper.core.exceptions import RateLimitError
from linkedin_scraper.scrapers.base import BaseScraper

from .models import SearchCandidate
from .state_store import StateStore, normalize_profile_url

logger = logging.getLogger(__name__)

_COMMERCIAL_LIMIT_MARKERS = (
    "commercial use limit",
    "reached the monthly limit",
    "free limit for searching",
    "monthly limit for people searches",
)


def build_people_search_url(keywords: str, page: int = 1) -> str:
    """Build a LinkedIn People Search URL for a keyword query and 1-based page."""
    params = {
        "keywords": keywords.strip(),
        "origin": "SWITCH_SEARCH_VERTICAL",
        "page": max(1, int(page)),
    }
    return f"https://www.linkedin.com/search/results/people/?{urlencode(params)}"


def is_commercial_limit_text(page_text: str) -> bool:
    """Detect LinkedIn's free-account Commercial Use Limit notice in page text."""
    lower = (page_text or "").lower()
    return any(marker in lower for marker in _COMMERCIAL_LIMIT_MARKERS)


async def extract_search_candidates_from_page(
    page: Page,
    search_query: str,
    page_num: int,
) -> List[SearchCandidate]:
    """
    Extract valid ``/in/...`` candidate stubs from a loaded People Search page.

    Automatically ignores out-of-network "LinkedIn Member" placeholders that
    lack a public profile slug.
    """
    raw_items = await page.evaluate(
        """() => {
            const main = document.querySelector('main');
            if (!main) return [];

            const resultsByKey = new Map();
            const links = main.querySelectorAll('a[href*="/in/"]');

            for (const link of links) {
                const href = link.getAttribute('href') || '';
                if (!href.includes('/in/')) continue;

                const cleanKey = href.split('?')[0].replace(/\\/+$/, '').toLowerCase();
                if (!cleanKey) continue;

                const card =
                    link.closest('li') ||
                    link.closest('[data-chameleon-result-urn]') ||
                    link.closest('div[class*="entity-result"]') ||
                    link.parentElement?.parentElement?.parentElement;

                const cardText = card ? card.innerText : (link.innerText || '');
                const lines = cardText
                    .split('\\n')
                    .map(s => s.trim())
                    .filter(Boolean);

                let name = '';
                const hiddenSpan = link.querySelector('span[aria-hidden="true"]');
                if (hiddenSpan && hiddenSpan.innerText.trim()) {
                    name = hiddenSpan.innerText.trim();
                } else {
                    name = (link.innerText || '').split('\\n')[0].trim();
                }

                if (name.toLowerCase() === 'linkedin member') {
                    resultsByKey.set(cleanKey, { skip: true });
                    continue;
                }

                const existing = resultsByKey.get(cleanKey);
                if (existing && existing.skip) {
                    continue;
                }
                // Prefer a link that actually carries the candidate's name over an empty avatar link.
                if (existing && existing.name && !name) {
                    continue;
                }

                const noise = new Set([
                    'Connect', 'Follow', 'Message', 'Pending', 'View full profile',
                    '1st', '2nd', '3rd', '3rd+', '• 1st', '• 2nd', '• 3rd', '• 3rd+'
                ]);
                const cleanedLines = lines.filter(l => !noise.has(l) && !/^•\\s*\\d/.test(l));

                let headline = null;
                let location = null;
                if (cleanedLines.length >= 2) {
                    const nameIdx = name
                        ? cleanedLines.findIndex(l => l.toLowerCase().includes(name.toLowerCase()))
                        : 0;
                    const baseIdx = nameIdx >= 0 ? nameIdx : 0;
                    if (!name && cleanedLines[baseIdx]) {
                        name = cleanedLines[baseIdx];
                    }
                    if (cleanedLines[baseIdx + 1]) {
                        headline = cleanedLines[baseIdx + 1];
                    }
                    if (cleanedLines[baseIdx + 2] && !cleanedLines[baseIdx + 2].startsWith('Current:')) {
                        location = cleanedLines[baseIdx + 2];
                    }
                }

                resultsByKey.set(cleanKey, {
                    skip: false,
                    href,
                    name: name || null,
                    headline,
                    location,
                });
            }
            return Array.from(resultsByKey.values()).filter(item => !item.skip);
        }"""
    )

    candidates: List[SearchCandidate] = []
    seen_urls = set()
    for item in raw_items or []:
        canonical = normalize_profile_url(item.get("href", ""))
        if not canonical or "/in/" not in canonical or canonical in seen_urls:
            continue
        seen_urls.add(canonical)
        candidates.append(
            SearchCandidate(
                linkedin_url=canonical,
                name=item.get("name"),
                headline=item.get("headline"),
                location=item.get("location"),
                search_query=search_query,
                search_page=page_num,
            )
        )
    return candidates


class PeopleSearchScraper(BaseScraper):
    """Searches LinkedIn People results and collects unseen candidate URLs."""

    MAX_LINKEDIN_SEARCH_PAGES = 100

    def __init__(self, page: Page, callback: Optional[ProgressCallback] = None) -> None:
        super().__init__(page, callback or SilentCallback())

    async def _check_commercial_limit(self) -> None:
        """Raise RateLimitError if LinkedIn displays a free-account search limit."""
        try:
            body_text = await self.page.evaluate("() => document.body ? document.body.innerText : ''")
        except Exception:
            body_text = ""
        if is_commercial_limit_text(body_text):
            raise RateLimitError(
                "LinkedIn Commercial Use Search Limit reached on this account. "
                "Wait until the monthly reset or switch to a LinkedIn Premium Business session."
            )

    async def scrape_search_page(
        self,
        keywords: str,
        page_num: int = 1,
    ) -> List[SearchCandidate]:
        """Navigate to a single People Search page and extract candidate stubs."""
        url = build_people_search_url(keywords, page=page_num)
        await self.navigate_and_wait(url)
        await self.ensure_logged_in()
        await self._check_commercial_limit()

        try:
            await self.page.wait_for_selector("main", timeout=15000)
            await self.page.wait_for_function(
                """() => {
                    const main = document.querySelector('main');
                    if (!main) return false;
                    if (main.querySelector('a[href*="/in/"]')) return true;
                    const txt = main.innerText || '';
                    return txt.includes('No results found') || txt.includes('Try shortening');
                }""",
                timeout=12000,
            )
        except Exception:
            logger.debug("Timed out waiting for People Search cards on page %s", page_num)

        await self.scroll_page_to_half()
        await self.scroll_page_to_bottom(pause_time=0.6, max_scrolls=3)
        return await extract_search_candidates_from_page(self.page, keywords, page_num)

    async def discover_unseen_candidates(
        self,
        queries: List[str],
        state_store: StateStore,
        limit: int = 10,
        max_pages_per_run: int = 5,
        delay_range: Tuple[float, float] = (2.5, 5.0),
    ) -> List[SearchCandidate]:
        """
        Collect up to ``limit`` new, unseen candidate stubs across queries.

        Resumes each query from its persisted cursor in ``state_store`` so
        subsequent runs pull fresh profiles rather than repeating page 1.
        Defaults (limit=10, max_pages_per_run=5) are conservative for free accounts.
        """
        collected: List[SearchCandidate] = []
        collected_urls = set()
        pages_fetched = 0

        for query in queries:
            if len(collected) >= limit or pages_fetched >= max_pages_per_run:
                break

            next_page, exhausted = state_store.get_cursor(query)
            if exhausted:
                logger.info("Skipping exhausted query: %s", query)
                continue

            await self.callback.on_start("PeopleSearch", query)
            page_num = max(1, next_page)

            while (
                len(collected) < limit
                and pages_fetched < max_pages_per_run
                and page_num <= self.MAX_LINKEDIN_SEARCH_PAGES
            ):
                logger.info("Searching LinkedIn people: query=%r page=%d", query, page_num)
                page_candidates = await self.scrape_search_page(query, page_num=page_num)
                pages_fetched += 1

                if not page_candidates:
                    state_store.update_cursor(query, next_page=page_num, exhausted=True)
                    logger.info("No candidates on page %d for %r; marking exhausted", page_num, query)
                    break

                unseen_urls = set(
                    state_store.filter_unseen(c.linkedin_url for c in page_candidates)
                )
                added_on_page = 0
                for cand in page_candidates:
                    if cand.linkedin_url in unseen_urls and cand.linkedin_url not in collected_urls:
                        collected.append(cand)
                        collected_urls.add(cand.linkedin_url)
                        added_on_page += 1
                        if len(collected) >= limit:
                            break

                skipped_seen = len(page_candidates) - added_on_page
                logger.info(
                    "Search page %d for %r: %d extracted, +%d unseen, %d skipped/seen (total %d/%d)",
                    page_num,
                    query,
                    len(page_candidates),
                    added_on_page,
                    skipped_seen,
                    len(collected),
                    limit,
                )

                next_cursor = page_num + 1
                is_exhausted = next_cursor > self.MAX_LINKEDIN_SEARCH_PAGES
                state_store.update_cursor(query, next_page=next_cursor, exhausted=is_exhausted)

                await self.callback.on_progress(
                    f"Query '{query}' p.{page_num}: collected {len(collected)}/{limit} unseen",
                    min(95, int((len(collected) / max(1, limit)) * 100)),
                )

                page_num = next_cursor
                if len(collected) < limit and pages_fetched < max_pages_per_run:
                    await asyncio.sleep(random.uniform(*delay_range))

            await self.callback.on_complete("PeopleSearch", collected)

        return collected[:limit]

