"""Compatibility scoring and ranking engine for LinkedIn candidate profiles."""

import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from linkedin_scraper.models import Experience

from .jd_parser import SKILL_PATTERNS, extract_skills_from_text
from .models import CandidateProfile, JobRequirements, RankedCandidate, ScoreBreakdown

_MONTH_MAP = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_LOCATION_ALIASES: Dict[str, Tuple[str, ...]] = {
    "bengaluru": ("bengaluru", "bangalore"),
    "bangalore": ("bengaluru", "bangalore"),
    "mumbai": ("mumbai", "bombay"),
    "ncr": ("delhi", "new delhi", "gurugram", "gurgaon", "noida", "ncr"),
    "nyc": ("new york", "nyc", "manhattan", "brooklyn"),
    "sf": ("san francisco", "bay area", "sf"),
}


def _parse_duration_months(duration: Optional[str]) -> int:
    if not duration:
        return 0
    yrs = re.search(r"(\d+)\s*(?:yr|yrs|year|years)\b", duration, re.IGNORECASE)
    mos = re.search(r"(\d+)\s*(?:mo|mos|month|months)\b", duration, re.IGNORECASE)
    return (int(yrs.group(1)) * 12 if yrs else 0) + (int(mos.group(1)) if mos else 0)


def _parse_date_to_month_index(date_str: Optional[str]) -> Optional[int]:
    if not date_str:
        return None
    cleaned = date_str.strip().lower()
    if not cleaned:
        return None
    if "present" in cleaned or "current" in cleaned:
        now = datetime.now()
        return now.year * 12 + now.month

    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", cleaned)
    if not year_match:
        return None
    year = int(year_match.group(1))
    month = 6
    for abbr, num in _MONTH_MAP.items():
        if re.search(rf"\b{abbr}\b", cleaned):
            month = num
            break
    return year * 12 + month


def _is_company_summary_header(
    exp: Experience,
    all_experiences: List[Experience],
    index: int,
) -> bool:
    """
    Detect nested-experience company header entries (e.g. ``position_title="Innominds"``,
    ``institution_name="Full-time · 5 yrs 9 mos"``, ``duration=None``) followed by child roles
    under the same company URL so total tenure is not double-counted.
    """
    if exp.duration or exp.to_date:
        return False
    if not exp.linkedin_url:
        return False
    inst = exp.institution_name or ""
    # Child roles under a company have date ranges like "Jan 2024 - Present · 3 yrs",
    # whereas the company rollup header has only employment type / total duration.
    if _parse_date_to_month_index(inst) is not None or re.search(r"\s[-–—]\s", inst):
        return False
    if _parse_duration_months(inst) == 0:
        return False
    return any(
        other.linkedin_url == exp.linkedin_url
        for j, other in enumerate(all_experiences)
        if j != index
    )


def estimate_experience_years(experiences: List[Experience]) -> float:
    """Estimate total years of work experience from duration strings or date ranges."""
    if not experiences:
        return 0.0

    total_months = 0
    for idx, exp in enumerate(experiences):
        if _is_company_summary_header(exp, experiences, idx):
            continue

        months = _parse_duration_months(exp.duration)
        if months == 0:
            start = _parse_date_to_month_index(exp.from_date)
            end = _parse_date_to_month_index(exp.to_date)
            if start is not None and end is not None and end >= start:
                months = max(1, end - start + 1)
        if months == 0 and exp.institution_name:
            # LinkedIn's nested role parser sometimes places "Jan 2024 - Present · 3 yrs"
            # into institution_name with empty duration/from_date/to_date.
            months = _parse_duration_months(exp.institution_name)
        total_months += min(months, 240)

    return round(total_months / 12.0, 1)


def _skill_present_in_profile(skill: str, explicit_skills_lower: set[str], corpus: str) -> bool:
    """Check whether a skill appears in explicit profile skills or text corpus."""
    skill_lower = skill.lower()
    if skill_lower in explicit_skills_lower:
        return True

    if skill in SKILL_PATTERNS:
        extracted = extract_skills_from_text(corpus)
        return any(s.lower() == skill_lower for s in extracted)

    escaped = re.escape(skill)
    return bool(re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", corpus, re.IGNORECASE))


def _location_matches(target_location: str, candidate_location: Optional[str]) -> bool:
    if not candidate_location:
        return False
    target = target_location.strip().lower()
    cand = candidate_location.strip().lower()
    if target in cand or cand in target:
        return True

    parts = [p.strip() for p in re.split(r"[,/|]+", target) if p.strip() and len(p.strip()) >= 2]
    if not parts:
        return False
    # Check the primary city/region token first so "Bengaluru, India" does not
    # falsely match "Delhi, India" via the trailing country token.
    primary = parts[0]
    aliases = _LOCATION_ALIASES.get(primary, (primary,))
    return any(alias in cand for alias in aliases)


def score_candidate(
    profile: CandidateProfile,
    requirements: JobRequirements,
) -> ScoreBreakdown:
    """Score a CandidateProfile against JobRequirements on a 0-100 scale."""
    exp_texts = []
    title_texts = []
    for exp in profile.experiences:
        if exp.position_title:
            title_texts.append(exp.position_title)
            exp_texts.append(exp.position_title)
        if exp.institution_name:
            exp_texts.append(exp.institution_name)
        if exp.description:
            exp_texts.append(exp.description)

    edu_texts = [
        " ".join(filter(None, [e.institution_name, e.degree, e.description]))
        for e in profile.educations
    ]

    full_corpus = "\n".join(
        filter(
            None,
            [
                profile.headline,
                profile.about,
                " ".join(profile.skills),
                "\n".join(exp_texts),
                "\n".join(edu_texts),
            ],
        )
    )
    explicit_skills_lower = {s.strip().lower() for s in profile.skills if s.strip()}

    w_title = 25.0
    w_req = 35.0
    w_pref = 15.0 if requirements.preferred_skills else 0.0
    w_exp = 15.0
    w_loc = 10.0 if requirements.location else 0.0

    active_total = w_title + w_req + w_pref + w_exp + w_loc
    scale = 100.0 / active_total if active_total > 0 else 1.0

    title_corpus = " ".join(filter(None, [profile.headline] + title_texts[:3])).lower()
    if requirements.title_keywords:
        matched_title_kw = [
            kw
            for kw in requirements.title_keywords
            if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", title_corpus)
        ]
        title_ratio = len(matched_title_kw) / len(requirements.title_keywords)
        if requirements.role.lower() in title_corpus:
            title_ratio = 1.0
    else:
        title_ratio = 0.5
    title_score = round(w_title * scale * title_ratio, 1)

    matched_req: List[str] = []
    missing_req: List[str] = []
    for skill in requirements.required_skills:
        if _skill_present_in_profile(skill, explicit_skills_lower, full_corpus):
            matched_req.append(skill)
        else:
            missing_req.append(skill)

    req_ratio = len(matched_req) / len(requirements.required_skills) if requirements.required_skills else title_ratio
    required_skills_score = round(w_req * scale * req_ratio, 1)

    matched_pref: List[str] = []
    for skill in requirements.preferred_skills:
        if _skill_present_in_profile(skill, explicit_skills_lower, full_corpus):
            matched_pref.append(skill)

    pref_ratio = (
        len(matched_pref) / len(requirements.preferred_skills)
        if requirements.preferred_skills
        else 0.0
    )
    preferred_skills_score = round(w_pref * scale * pref_ratio, 1)

    est_years = estimate_experience_years(profile.experiences)
    if requirements.min_years_experience and requirements.min_years_experience > 0:
        exp_ratio = min(1.0, est_years / requirements.min_years_experience)
    else:
        exp_ratio = min(1.0, est_years / 3.0) if est_years > 0 else (0.3 if profile.experiences else 0.0)
    experience_score = round(w_exp * scale * exp_ratio, 1)

    if requirements.location:
        loc_ratio = 1.0 if _location_matches(requirements.location, profile.location) else 0.0
    else:
        loc_ratio = 0.0
    location_score = round(w_loc * scale * loc_ratio, 1)

    total_score = round(
        min(
            100.0,
            title_score
            + required_skills_score
            + preferred_skills_score
            + experience_score
            + location_score,
        ),
        1,
    )

    reasons: List[str] = []
    if requirements.required_skills:
        reasons.append(
            f"Required skills: {len(matched_req)}/{len(requirements.required_skills)}"
            + (f" ({', '.join(matched_req)})" if matched_req else "")
        )
        if missing_req:
            reasons.append(f"Missing required: {', '.join(missing_req)}")
    if matched_pref:
        reasons.append(f"Preferred skills matched: {', '.join(matched_pref)}")
    if requirements.min_years_experience:
        reasons.append(
            f"Experience: ~{est_years:.1f} yrs (target: {requirements.min_years_experience:.1f}+ yrs)"
        )
    elif est_years > 0:
        reasons.append(f"Experience: ~{est_years:.1f} yrs")
    if requirements.location:
        loc_status = "matches" if loc_ratio > 0 else "differs"
        reasons.append(f"Location ({profile.location or 'N/A'}) {loc_status} target '{requirements.location}'")

    return ScoreBreakdown(
        total_score=total_score,
        title_score=title_score,
        required_skills_score=required_skills_score,
        preferred_skills_score=preferred_skills_score,
        experience_score=experience_score,
        location_score=location_score,
        matched_required_skills=matched_req,
        missing_required_skills=missing_req,
        matched_preferred_skills=matched_pref,
        estimated_years_experience=est_years,
        reasons=reasons,
    )


def rank_candidates(
    profiles: List[CandidateProfile],
    requirements: JobRequirements,
) -> List[RankedCandidate]:
    """Score and rank candidate profiles in descending order of JD compatibility."""
    scored = [(profile, score_candidate(profile, requirements)) for profile in profiles]
    scored.sort(
        key=lambda item: (
            item[1].total_score,
            len(item[1].matched_required_skills),
            item[1].estimated_years_experience,
        ),
        reverse=True,
    )
    return [
        RankedCandidate(rank=idx, profile=profile, score=breakdown)
        for idx, (profile, breakdown) in enumerate(scored, start=1)
    ]

