"""Slimmed-down LinkedIn profile scraper with skills extraction and batch pacing."""

import asyncio
import logging
import random
import re
from typing import List, Optional, Tuple
from urllib.parse import urljoin
from playwright.async_api import Page

from linkedin_scraper.callbacks import ProgressCallback, SilentCallback
from linkedin_scraper.core.exceptions import AuthenticationError, RateLimitError
from linkedin_scraper.models import Contact
from linkedin_scraper.scrapers.person import PersonScraper

from .models import CandidateProfile, SearchCandidate
from .state_store import StateStore, normalize_profile_url

logger = logging.getLogger(__name__)

_SKILL_NOISE_PREFIXES = (
    "endorsed by",
    "endorsement",
    "show all",
    "passed linkedin skill",
)

_SKILL_NOISE_SUBSTRINGS = (
    "experiences across",
    "experience across",
    "endorsements",
    "skills assessment",
)

_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
# Match realistic phone numbers (at least 10 digits total, optional +country code)
# while avoiding dates/years or version strings.
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[\s\-.]?)?(?:\(?\d{2,5}\)?[\s\-.]?)?\d{3,5}[\s\-.]?\d{4,5}(?!\d)"
)


def extract_email_and_phone(
    contacts: List[Contact],
    fallback_text: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Extract primary email and phone from Contact entries, with text fallback."""
    email: Optional[str] = None
    phone: Optional[str] = None

    for c in contacts:
        ctype = (c.type or "").lower()
        val = (c.value or "").strip()
        if not val:
            continue
        if ctype == "email" and not email:
            match = _EMAIL_RE.search(val)
            email = match.group(0) if match else val
        elif ctype == "phone" and not phone:
            phone = val

    if fallback_text:
        if not email:
            m_email = _EMAIL_RE.search(fallback_text)
            if m_email:
                email = m_email.group(0)
        if not phone:
            for m_phone in _PHONE_RE.finditer(fallback_text):
                raw = m_phone.group(0).strip()
                digits = re.sub(r"\D", "", raw)
                # Require 10-15 digits and skip plain date ranges
                if 10 <= len(digits) <= 15:
                    phone = raw
                    break

    return email, phone


def clean_extracted_skills(raw_texts: List[str]) -> List[str]:
    """Filter UI noise and deduplicate raw skill strings extracted from the DOM."""
    skills: List[str] = []
    seen = set()
    for raw in raw_texts:
        text = " ".join((raw or "").split()).strip()
        if not text or len(text) > 80:
            continue
        lower = text.lower()
        if any(lower.startswith(prefix) for prefix in _SKILL_NOISE_PREFIXES):
            continue
        if any(sub in lower for sub in _SKILL_NOISE_SUBSTRINGS):
            continue
        if lower in {"skills", "all", "industry knowledge", "tools & technologies", "other skills"}:
            continue
        if lower.isdigit() or lower.endswith(" endorsements") or lower.endswith(" endorsement"):
            continue
        if lower not in seen:
            seen.add(lower)
            skills.append(text)
    return skills


class FastPersonScraper(PersonScraper):
    """
    Extends PersonScraper to extract skills and skip unnecessary subpages
    (interests/contacts), reducing navigations per profile from ~12 to ~4.
    """

    def __init__(self, page: Page, callback: Optional[ProgressCallback] = None) -> None:
        super().__init__(page, callback or SilentCallback())

    async def scrape_candidate(
        self,
        linkedin_url: str,
        fallback_headline: Optional[str] = None,
        fallback_location: Optional[str] = None,
    ) -> CandidateProfile:
        """Scrape a candidate's core profile, experiences, educations, and skills."""
        canonical_url = normalize_profile_url(linkedin_url) or linkedin_url
        await self.callback.on_start("candidate", canonical_url)

        await self.navigate_and_wait(canonical_url)
        await self.ensure_logged_in()
        await self.page.wait_for_selector("main", timeout=10000)
        await self.wait_and_focus(1.0)

        name, location = await self._get_name_and_location()
        headline = await self._get_headline()
        open_to_work = await self._check_open_to_work()
        about = await self._get_about()
        contacts = await self._get_contacts_on_current_page()

        await self.scroll_page_to_half()
        await self.scroll_page_to_bottom(pause_time=0.4, max_scrolls=2)

        # PersonScraper uses urljoin(base_url, "details/..."); ensure trailing slash
        # so the profile slug is not stripped.
        profile_base_url = canonical_url.rstrip("/") + "/"
        experiences = await self._get_experiences(profile_base_url)
        educations = await self._get_educations(profile_base_url)
        skills = await self._get_skills(profile_base_url)

        email, phone = extract_email_and_phone(
            contacts,
            fallback_text="\n".join(filter(None, [headline, about])),
        )

        profile = CandidateProfile(
            linkedin_url=canonical_url,
            name=name,
            headline=headline or fallback_headline,
            location=location or fallback_location,
            about=about,
            email=email,
            phone=phone,
            open_to_work=open_to_work,
            skills=skills,
            contacts=contacts,
            experiences=experiences,
            educations=educations,
        )
        logger.info(
            "Scraped %s: name=%r experiences=%d educations=%d skills=%d email=%s phone=%s",
            canonical_url,
            profile.name,
            len(experiences),
            len(educations),
            len(skills),
            bool(email),
            bool(phone),
        )
        await self.callback.on_complete("candidate", profile)
        return profile

    async def _get_contacts_on_current_page(self) -> List[Contact]:
        """Open and parse the Contact Info modal while already on the profile page."""
        contacts: List[Contact] = []
        try:
            contact_link = self.page.locator(
                'main a[href*="/overlay/contact-info"], main a#top-card-text-details-contact-info'
            ).first
            if await contact_link.count() == 0:
                return contacts

            await contact_link.click(timeout=5000)
            await self.wait_and_focus(1.2)

            try:
                await self.page.wait_for_selector(
                    'dialog[open], [role="dialog"], .pv-contact-info', timeout=6000
                )
            except Exception:
                logger.debug("Contact info dialog did not open")
                return contacts

            items = await self.page.evaluate(
                """() => {
                    const dialog = document.querySelector('dialog[open], [role="dialog"], .artdeco-modal');
                    if (!dialog) return [];
                    const out = [];

                    // Modern React SDUI dialog (LazyColumn)
                    const content = dialog.querySelector('[data-testid="dialog-content"]') || dialog;
                    const lc = content.querySelector('[data-component-type="LazyColumn"]');
                    const roots = lc ? [...lc.children] : [content];

                    for (const mount of roots) {
                        const candidates = [mount, ...mount.querySelectorAll('div, section')];
                        for (const item of candidates) {
                            // Prefer leaf/direct contact row containers so outer wrappers
                            // don't merge Email + Phone into a single item.
                            const nestedWithPs = [...item.querySelectorAll('div, section')].some(
                                sub => sub.querySelectorAll('p, h3').length >= 2
                            );
                            if (nestedWithPs) continue;
                            const ps = [...item.querySelectorAll('p, h3, span')]
                                .map(p => (p.innerText || '').trim())
                                .filter(Boolean);
                            if (ps.length >= 2) {
                                const label = ps[0];
                                const valueText = ps.slice(1).join(' ');
                                const link = item.querySelector('a[href]');
                                out.push({
                                    label,
                                    value: valueText,
                                    href: link ? link.getAttribute('href') : null,
                                });
                            }
                        }
                    }

                    // Classic LinkedIn contact-info sections
                    for (const sec of dialog.querySelectorAll('section.pv-contact-info__contact-type')) {
                        const hdr = sec.querySelector('h3, header');
                        const valEl = sec.querySelector('a, span.t-14, li');
                        if (hdr && valEl) {
                            out.push({
                                label: hdr.innerText.trim(),
                                value: valEl.innerText.trim(),
                                href: valEl.tagName === 'A' ? valEl.getAttribute('href') : null,
                            });
                        }
                    }

                    // Direct mailto / tel links inside dialog as extra safety net
                    for (const a of dialog.querySelectorAll('a[href^="mailto:"], a[href^="tel:"]')) {
                        const href = a.getAttribute('href') || '';
                        out.push({
                            label: href.startsWith('mailto:') ? 'Email' : 'Phone',
                            value: (a.innerText || '').trim() || href.replace(/^(mailto:|tel:)/, ''),
                            href,
                        });
                    }

                    const seen = new Set();
                    return out.filter(x => {
                        const key = (x.label || '') + '|' + (x.value || '') + '|' + (x.href || '');
                        if (seen.has(key)) return false;
                        seen.add(key);
                        return true;
                    });
                }"""
            )

            seen_contacts = set()
            for item in items or []:
                contact_type = self._map_contact_heading_to_type(item.get("label") or "")
                if not contact_type:
                    continue

                value = (item.get("value") or "").strip()
                href = (item.get("href") or "").strip()
                label = None
                if "(" in value and value.rstrip().endswith(")"):
                    label = value[value.index("(") + 1 : value.rstrip().rindex(")")].strip()
                    value = value[: value.index("(")].strip()

                if contact_type == "linkedin" and href:
                    value = href
                elif contact_type == "email" and href.startswith("mailto:"):
                    value = href.replace("mailto:", "").strip()
                elif contact_type == "phone" and href.startswith("tel:"):
                    value = href.replace("tel:", "").strip()

                dedup_key = (contact_type, value.lower())
                if value and dedup_key not in seen_contacts:
                    seen_contacts.add(dedup_key)
                    contacts.append(Contact(type=contact_type, value=value, label=label))

            await self.close_modals()
            try:
                if await self.page.locator('dialog[open], [role="dialog"]').count() > 0:
                    await self.page.keyboard.press("Escape")
            except Exception:
                pass
        except (AuthenticationError, RateLimitError):
            raise
        except Exception as e:
            logger.debug("Error extracting contacts on current page: %s", e)

        return contacts

    async def _get_headline(self) -> Optional[str]:
        """Extract the profile headline from the top profile card."""
        try:
            headline = await self.page.evaluate(
                """() => {
                    const main = document.querySelector('main');
                    if (!main) return null;
                    const isNoise = (t) => {
                        if (!t) return true;
                        const low = t.toLowerCase().trim();
                        if (low.startsWith('\\u00b7')) return true;
                        if (/^(he\\/him|she\\/her|they\\/them|he\\/they|she\\/they)$/i.test(low)) return true;
                        if (/^(1st|2nd|3rd|3rd\\+|contact info)$/i.test(low)) return true;
                        if (/^\\d+\\+?\\s*(connections|followers)$/i.test(low)) return true;
                        if (/contact info/i.test(low)) return true;
                        return false;
                    };
                    const selectors = [
                        '.text-body-medium.break-words',
                        'div[data-generated-suggestion-target] .text-body-medium',
                        'section.artdeco-card h1 + div',
                    ];
                    for (const sel of selectors) {
                        const el = main.querySelector(sel);
                        const txt = el && el.innerText ? el.innerText.trim() : '';
                        if (!isNoise(txt)) {
                            return txt;
                        }
                    }
                    const h1 = main.querySelector('h1, h2');
                    if (h1) {
                        const section = h1.closest('section') || main.querySelector('section');
                        if (section) {
                            for (const p of section.querySelectorAll('p')) {
                                const t = (p.innerText || '').trim();
                                if (isNoise(t)) continue;
                                if (h1.compareDocumentPosition(p) & Node.DOCUMENT_POSITION_FOLLOWING) {
                                    return t;
                                }
                            }
                        }
                        if (h1.parentElement && h1.parentElement.nextElementSibling) {
                            const txt = (h1.parentElement.nextElementSibling.innerText || '').trim().split('\\n')[0].trim();
                            if (!isNoise(txt)) return txt;
                        }
                    }
                    return null;
                }"""
            )
            return headline or None
        except Exception as e:
            logger.debug("Error getting headline: %s", e)
            return None

    async def _get_skills(self, base_url: str) -> List[str]:
        """Extract skills from the profile's ``/details/skills/`` subpage."""
        try:
            skills_url = urljoin(base_url.rstrip("/") + "/", "details/skills/")
            await self.navigate_and_wait(skills_url)
            await self.page.wait_for_selector("main", timeout=10000)
            await self.wait_and_focus(1.0)
            await self.scroll_page_to_bottom(pause_time=0.4, max_scrolls=4)

            raw_texts = await self.page.evaluate(
                """() => {
                    const main = document.querySelector('main');
                    if (!main) return [];
                    const out = [];
                    const selectors = [
                        'li.pvs-list__paged-list-item a[href*="/search/results/all/"] span[aria-hidden="true"]',
                        'li.pvs-list__paged-list-item .t-bold span[aria-hidden="true"]',
                        'div[data-view-name="profile-component-entity"] .t-bold span[aria-hidden="true"]',
                        'main li a[data-field="skill_card_skill_topic"] span[aria-hidden="true"]',
                        'main li span.mr1.t-bold span[aria-hidden="true"]',
                        'a[href*="/search/results/all/"] p',
                        'div[data-view-name*="skill"] p',
                        'main ul > li p:first-of-type',
                    ];
                    for (const sel of selectors) {
                        for (const el of main.querySelectorAll(sel)) {
                            const txt = (el.innerText || '').trim();
                            if (txt) out.push(txt);
                        }
                        if (out.length > 0) break;
                    }
                    return out;
                }"""
            )
            return clean_extracted_skills(raw_texts or [])
        except (AuthenticationError, RateLimitError):
            raise
        except Exception as e:
            logger.warning("Could not scrape skills for %s: %s", base_url, e)
            return []

    async def scrape_batch(
        self,
        candidates: List[SearchCandidate],
        state_store: StateStore,
        role_tag: Optional[str] = None,
        delay_range: Tuple[float, float] = (10.0, 25.0),
    ) -> List[CandidateProfile]:
        """Scrape a batch of unseen candidates with human-like pacing (10-25s default) and persistence."""
        profiles: List[CandidateProfile] = []
        total = len(candidates)
        low_delay = max(0.0, min(delay_range))
        high_delay = max(low_delay, max(delay_range))

        for idx, cand in enumerate(candidates, start=1):
            try:
                await self.callback.on_progress(
                    f"Scraping profile {idx}/{total}: {cand.name or cand.linkedin_url}",
                    min(95, int((idx / max(1, total)) * 100)),
                )
                profile = await self.scrape_candidate(
                    cand.linkedin_url,
                    fallback_headline=cand.headline,
                    fallback_location=cand.location,
                )
                state_store.mark_scraped(profile, role_tag=role_tag)
                profiles.append(profile)
            except (AuthenticationError, RateLimitError):
                raise
            except Exception as e:
                logger.warning("Failed to scrape %s: %s", cand.linkedin_url, e)
                state_store.mark_failed(cand.linkedin_url, role_tag=role_tag)

            if idx < total and high_delay > 0:
                wait_seconds = random.uniform(low_delay, high_delay)
                logger.info(
                    "Waiting %.1fs before scraping next profile (%d/%d)...",
                    wait_seconds,
                    idx + 1,
                    total,
                )
                await asyncio.sleep(wait_seconds)

        return profiles

