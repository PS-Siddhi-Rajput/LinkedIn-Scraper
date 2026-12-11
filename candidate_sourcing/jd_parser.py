"""Job description and role parser for LinkedIn candidate sourcing."""

# igures out the Role (using your input or reading the JD).

# Cuts the JD into Required and Preferred sections.

# Extracts the Required Skills (from the top section).

# Extracts the Preferred Skills (from the bottom section).

# Finds the Minimum Years of Experience.

# Finds the Location.

# Builds the Search Queries using all the info it just found.

# Returns a clean package: It bundles all this information into a neat object called JobRequirements and hands it over to the next part of your program (the scraper).

import re
from typing import Dict, Iterable, List, Optional, Tuple

from .models import JobRequirements

# Canonical skill names mapped to regex patterns that avoid false positives
# (e.g., "Java" vs "JavaScript", "Go" vs "Django"/"good").
SKILL_PATTERNS: Dict[str, str] = {
    "Python": r"(?<![a-z0-9])python(?![a-z0-9])",
    "Java": r"(?<![a-z0-9])java(?![a-z0-9])",
    "JavaScript": r"(?<![a-z0-9])(?:javascript|js)(?![a-z0-9])",
    "TypeScript": r"(?<![a-z0-9])(?:typescript|ts)(?![a-z0-9])",
    "Go": r"(?<![a-z0-9])(?:golang|go\s+lang|\bGo\b)(?![a-z0-9])",
    "Rust": r"(?<![a-z0-9])rust(?![a-z0-9])",
    "C++": r"(?<![a-z0-9])c\+\+(?![a-z0-9])",
    "C#": r"(?<![a-z0-9])c#(?![a-z0-9])",
    ".NET": r"(?<![a-z0-9])(?:\.net|dotnet)(?![a-z0-9])",
    "Ruby": r"(?<![a-z0-9])ruby(?![a-z0-9])",
    "PHP": r"(?<![a-z0-9])php(?![a-z0-9])",
    "Scala": r"(?<![a-z0-9])scala(?![a-z0-9])",
    "Kotlin": r"(?<![a-z0-9])kotlin(?![a-z0-9])",
    "Swift": r"(?<![a-z0-9])swift(?![a-z0-9])",
    "SQL": r"(?<![a-z0-9])sql(?![a-z0-9])",
    "PostgreSQL": r"(?<![a-z0-9])(?:postgresql|postgres)(?![a-z0-9])",
    "MySQL": r"(?<![a-z0-9])mysql(?![a-z0-9])",
    "MongoDB": r"(?<![a-z0-9])(?:mongodb|mongo)(?![a-z0-9])",
    "Redis": r"(?<![a-z0-9])redis(?![a-z0-9])",
    "Elasticsearch": r"(?<![a-z0-9])elasticsearch(?![a-z0-9])",
    "Django": r"(?<![a-z0-9])django(?![a-z0-9])",
    "FastAPI": r"(?<![a-z0-9])fastapi(?![a-z0-9])",
    "Flask": r"(?<![a-z0-9])flask(?![a-z0-9])",
    "Node.js": r"(?<![a-z0-9])node(?:\.js|js)?(?![a-z0-9])",
    "React": r"(?<![a-z0-9])react(?:\.js|js)?(?![a-z0-9])",
    "Next.js": r"(?<![a-z0-9])next(?:\.js|js)(?![a-z0-9])",
    "Angular": r"(?<![a-z0-9])angular(?![a-z0-9])",
    "Vue.js": r"(?<![a-z0-9])vue(?:\.js|js)?(?![a-z0-9])",
    "Spring Boot": r"(?<![a-z0-9])spring\s*boot(?![a-z0-9])",
    "GraphQL": r"(?<![a-z0-9])graphql(?![a-z0-9])",
    "REST API": r"(?<![a-z0-9])rest(?:ful)?\s*api(?:s)?(?![a-z0-9])",
    "Microservices": r"(?<![a-z0-9])microservices?(?![a-z0-9])",
    "Docker": r"(?<![a-z0-9])docker(?![a-z0-9])",
    "Kubernetes": r"(?<![a-z0-9])(?:kubernetes|k8s)(?![a-z0-9])",
    "Terraform": r"(?<![a-z0-9])terraform(?![a-z0-9])",
    "AWS": r"(?<![a-z0-9])(?:aws|amazon\s+web\s+services)(?![a-z0-9])",
    "GCP": r"(?<![a-z0-9])(?:gcp|google\s+cloud(?:\s+platform)?)(?![a-z0-9])",
    "Azure": r"(?<![a-z0-9])(?:microsoft\s+)?azure(?![a-z0-9])",
    "CI/CD": r"(?<![a-z0-9])ci\s*/\s*cd(?![a-z0-9])",
    "Git": r"(?<![a-z0-9])git(?![a-z0-9])",
    "Linux": r"(?<![a-z0-9])linux(?![a-z0-9])",
    "Kafka": r"(?<![a-z0-9])(?:apache\s+)?kafka(?![a-z0-9])",
    "RabbitMQ": r"(?<![a-z0-9])rabbitmq(?![a-z0-9])",
    "Celery": r"(?<![a-z0-9])celery(?![a-z0-9])",
    "Spark": r"(?<![a-z0-9])(?:apache\s+|py)?spark(?![a-z0-9])",
    "Airflow": r"(?<![a-z0-9])(?:apache\s+)?airflow(?![a-z0-9])",
    "Snowflake": r"(?<![a-z0-9])snowflake(?![a-z0-9])",
    "dbt": r"(?<![a-z0-9])dbt(?![a-z0-9])",
    "Machine Learning": r"(?<![a-z0-9])(?:machine\s+learning|\bML\b)(?![a-z0-9])",
    "Deep Learning": r"(?<![a-z0-9])deep\s+learning(?![a-z0-9])",
    "NLP": r"(?<![a-z0-9])(?:nlp|natural\s+language\s+processing)(?![a-z0-9])",
    "LLM": r"(?<![a-z0-9])(?:llm|llms|large\s+language\s+models?)(?![a-z0-9])",
    "RAG": r"(?<![a-z0-9])(?:\bRAG\b|retrieval[- ]augmented\s+generation)(?![a-z0-9])",
    "PyTorch": r"(?<![a-z0-9])pytorch(?![a-z0-9])",
    "TensorFlow": r"(?<![a-z0-9])tensorflow(?![a-z0-9])",
    "Scikit-learn": r"(?<![a-z0-9])(?:scikit-learn|sklearn)(?![a-z0-9])",
    "Pandas": r"(?<![a-z0-9])pandas(?![a-z0-9])",
    "NumPy": r"(?<![a-z0-9])numpy(?![a-z0-9])",
    "Playwright": r"(?<![a-z0-9])playwright(?![a-z0-9])",
    "Selenium": r"(?<![a-z0-9])selenium(?![a-z0-9])",
    "Pytest": r"(?<![a-z0-9])pytest(?![a-z0-9])",
    "Data Engineering": r"(?<![a-z0-9])data\s+engineering(?![a-z0-9])",
    "Product Management": r"(?<![a-z0-9])product\s+management(?![a-z0-9])",
    "Figma": r"(?<![a-z0-9])figma(?![a-z0-9])",
    "Tableau": r"(?<![a-z0-9])tableau(?![a-z0-9])",
    "Power BI": r"(?<![a-z0-9])power\s*bi(?![a-z0-9])",
}

_STOP_ROLE_WORDS = {
    "a",
    "an",
    "the",
    "and",
    "or",
    "for",
    "of",
    "in",
    "at",
    "to",
    "with",
    "i",
    "ii",
    "iii",
    "iv",
}

_PREFERRED_HEADER_RE = re.compile(
    r"(?:^|\n)\s*(?:#+\s*)?(?:preferred|nice[- ]to[- ]have|good[- ]to[- ]have|bonus|optional|plus)\b[^\n]*:?",
    re.IGNORECASE,
)

_REQUIRED_HEADER_RE = re.compile(
    r"(?:^|\n)\s*(?:#+\s*)?(?:requirements?|required|must[- ]have|qualifications?|what\s+you(?:'ll|\s+will)\s+bring|skills)\b[^\n]*:?",
    re.IGNORECASE,
)

_YEARS_PATTERNS = [
    re.compile(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:to|-|–)\s*\d+(?:\.\d+)?\s+years?", re.IGNORECASE),
    re.compile(r"(?:at\s+least|minimum(?:\s+of)?|min\.?)\s*(\d+(?:\.\d+)?)\+?\s+years?", re.IGNORECASE),
    re.compile(r"(\d+(?:\.\d+)?)\s*\+\s*years?(?:\s+of)?\s+(?:experience|exp)", re.IGNORECASE),
    re.compile(r"(\d+(?:\.\d+)?)\s+years?(?:\s+of)?\s+(?:relevant\s+)?experience", re.IGNORECASE),
]

_LOCATION_LINE_RE = re.compile(
    r"(?:^|\n)\s*(?:[-*•]\s*)?(?:job\s+|work\s+|office\s+)?(?:location|based\s+in)\s*[:\-]\s*([^\n]+)",
    re.IGNORECASE,
)

_LOCATION_INLINE_RE = re.compile(
    r"\b(?:based\s+in|located\s+in|on-?site\s+in|hybrid\s+in)\s+"
    r"([A-Z][a-zA-Z.\-]+(?:\s+[A-Z][a-zA-Z.\-]+){0,2}(?:,\s*[A-Z][a-zA-Z.\-]+(?:\s+[A-Z][a-zA-Z.\-]+){0,2})?)",
)

_WORK_MODE_ONLY = {"remote", "anywhere", "wfh", "work from home", "flexible", "hybrid", "onsite", "on-site"}

_ROLE_LINE_RE = re.compile(
    r"(?:^|\n)\s*(?:[-*•]\s*)?(?:#+\s*)?(?:role|job\s*title|title|position)\s*[:\-]\s*([^\n]+)",
    re.IGNORECASE,
)

_ROLE_INLINE_RE = re.compile(
    r"\b(?:looking\s+for|hiring|seeking)\s+(?:a|an)\s+"
    r"([A-Z][A-Za-z0-9\+\.#/\- ]{2,60}?)(?=\s+(?:with|who|to|in|for|at)\b|[.,\n])"
)


def extract_skills_from_text(text: str, extra_skills: Optional[Iterable[str]] = None) -> List[str]:
    """Extract canonical skill names present in text."""
    if not text:
        return []

    found: List[str] = []
    for skill, pattern in SKILL_PATTERNS.items():
        if skill == "Go":
            if re.search(r"(?<![a-z0-9])golang(?![a-z0-9])", text, re.IGNORECASE) or re.search(
                r"(?<![a-zA-Z0-9])Go(?![a-zA-Z0-9])", text
            ):
                found.append(skill)
            continue
        if re.search(pattern, text, re.IGNORECASE):
            found.append(skill)

    if extra_skills:
        lower_found = {s.lower() for s in found}
        for raw in extra_skills:
            cleaned = raw.strip()
            if not cleaned or cleaned.lower() in lower_found:
                continue
            escaped = re.escape(cleaned)
            if re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", text, re.IGNORECASE):
                found.append(cleaned)
                lower_found.add(cleaned.lower())

    return found


def _split_required_preferred_sections(jd_text: str) -> Tuple[str, str]:
    """Split a JD into (required_text, preferred_text) sections."""
    pref_match = _PREFERRED_HEADER_RE.search(jd_text)
    if not pref_match:
        return jd_text, ""

    before = jd_text[: pref_match.start()]
    after = jd_text[pref_match.start() :]

    next_req = _REQUIRED_HEADER_RE.search(after[len(pref_match.group(0)) :])
    if next_req:
        split_idx = len(pref_match.group(0)) + next_req.start()
        preferred_text = after[:split_idx]
        required_text = before + "\n" + after[split_idx:]
        return required_text, preferred_text

    return before, after


def extract_min_years_experience(text: str) -> Optional[float]:
    """Extract minimum years of experience mentioned in a JD."""
    candidates: List[float] = []
    for pattern in _YEARS_PATTERNS:
        for match in pattern.finditer(text):
            try:
                val = float(match.group(1))
                if 0 < val <= 30:
                    candidates.append(val)
            except (ValueError, IndexError):
                continue
    return min(candidates) if candidates else None


def _clean_location_value(raw: str) -> Optional[str]:
    """Strip trailing work-mode annotations like '(Hybrid)' and ignore pure 'Remote'."""
    cleaned = re.sub(r"\([^)]*\)", "", raw or "")
    cleaned = re.sub(r"\s*[|\-–—]\s*(?:hybrid|remote|on-?site|wfh).*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = " ".join(cleaned.strip(" .;,:-").split())
    if not cleaned or cleaned.lower() in _WORK_MODE_ONLY:
        return None
    return cleaned


def extract_location_from_jd(jd_text: str) -> Optional[str]:
    """
    Extract target location from JD text (e.g. ``Location: Bengaluru`` or
    ``based in San Francisco, CA``). Returns None if only 'Remote' or absent.
    """
    if not jd_text:
        return None

    line_match = _LOCATION_LINE_RE.search(jd_text)
    if line_match:
        cleaned = _clean_location_value(line_match.group(1))
        if cleaned:
            return cleaned

    inline_match = _LOCATION_INLINE_RE.search(jd_text)
    if inline_match:
        cleaned = _clean_location_value(inline_match.group(1))
        if cleaned:
            return cleaned

    return None


def extract_role_from_jd(jd_text: str) -> Optional[str]:
    """
    Extract the target role title from JD text (e.g. ``Role: AI Engineer`` or
    ``looking for an AI Engineer with ...``).
    """
    if not jd_text:
        return None

    line_match = _ROLE_LINE_RE.search(jd_text)
    if line_match:
        candidate = " ".join(line_match.group(1).strip(" .:-").split())
        if candidate and not (candidate.startswith("<") and candidate.endswith(">")):
            return candidate

    inline_match = _ROLE_INLINE_RE.search(jd_text)
    if inline_match:
        candidate = " ".join(inline_match.group(1).strip(" .:-").split())
        if candidate:
            return candidate

    return None


def extract_title_keywords(role: str) -> List[str]:
    """Extract meaningful normalized title tokens from a role name."""
    tokens = re.findall(r"[a-zA-Z0-9\+\.#]+", role.lower())
    return [t for t in tokens if t not in _STOP_ROLE_WORDS and len(t) > 1]


def build_search_queries(
    role: str,
    required_skills: List[str],
    location: Optional[str] = None,
) -> List[str]:
    """
    Generate ordered LinkedIn People Search queries from a role and top skills.

    Multiple queries allow automatic rotation when a single query stops
    yielding unseen profiles or approaches LinkedIn's result cap.
    """
    clean_role = " ".join(role.strip().split())
    loc_suffix = f" {location.strip()}" if location and location.strip() else ""
    queries: List[str] = []

    top_skills = required_skills[:3]
    if top_skills:
        queries.append(f"{clean_role} {' '.join(top_skills[:2])}{loc_suffix}".strip())

    queries.append(f"{clean_role}{loc_suffix}".strip())

    if len(top_skills) >= 2:
        role_no_seniority = re.sub(
            r"\b(?:senior|sr\.?|lead|staff|principal|junior|jr\.?)\b",
            "",
            clean_role,
            flags=re.IGNORECASE,
        )
        role_no_seniority = " ".join(role_no_seniority.split())
        if role_no_seniority and role_no_seniority.lower() != clean_role.lower():
            queries.append(f"{role_no_seniority} {top_skills[0]} {top_skills[1]}{loc_suffix}".strip())

    if len(top_skills) >= 3:
        queries.append(f"{clean_role} {top_skills[2]}{loc_suffix}".strip())

    seen = set()
    unique_queries = []
    for q in queries:
        key = q.lower()
        if q and key not in seen:
            seen.add(key)
            unique_queries.append(q)
    return unique_queries


def parse_job_description(
    role: Optional[str],
    jd_text: str,
    location: Optional[str] = None,
    explicit_required_skills: Optional[List[str]] = None,
    explicit_preferred_skills: Optional[List[str]] = None,
    min_years_override: Optional[float] = None,
) -> JobRequirements:
    """Parse a role title (or extract from JD) and JD text into JobRequirements."""
    resolved_role = role.strip() if role and role.strip() else extract_role_from_jd(jd_text)
    if not resolved_role:
        raise ValueError(
            "Could not determine role from JD text. Add a 'Role: ...' line to the JD or pass --role."
        )

    req_section, pref_section = _split_required_preferred_sections(jd_text)

    if explicit_required_skills is not None:
        required_skills = [s.strip() for s in explicit_required_skills if s.strip()]
    else:
        required_skills = extract_skills_from_text(f"{resolved_role}\n{req_section}")

    if explicit_preferred_skills is not None:
        preferred_skills = [s.strip() for s in explicit_preferred_skills if s.strip()]
    else:
        req_lower = {s.lower() for s in required_skills}
        preferred_skills = [
            s for s in extract_skills_from_text(pref_section) if s.lower() not in req_lower
        ]

    min_years = (
        min_years_override
        if min_years_override is not None
        else extract_min_years_experience(jd_text)
    )
    resolved_location = (
        location.strip()
        if location and location.strip()
        else extract_location_from_jd(jd_text)
    )
    title_keywords = extract_title_keywords(resolved_role)
    search_queries = build_search_queries(resolved_role, required_skills, location=resolved_location)

    return JobRequirements(
        role=resolved_role,
        raw_jd=jd_text.strip(),
        location=resolved_location,
        required_skills=required_skills,
        preferred_skills=preferred_skills,
        title_keywords=title_keywords,
        min_years_experience=min_years,
        search_queries=search_queries,
    )

