"""Pydantic models for JD parsing, candidate discovery, scraping, and ranking."""

from typing import List, Optional
from pydantic import BaseModel, Field

from linkedin_scraper.models import Contact, Education, Experience


class JobRequirements(BaseModel):
    """Structured requirements extracted from a role title and job description."""

    role: str
    raw_jd: str
    location: Optional[str] = None
    required_skills: List[str] = Field(default_factory=list)
    preferred_skills: List[str] = Field(default_factory=list)
    title_keywords: List[str] = Field(default_factory=list)
    min_years_experience: Optional[float] = None
    search_queries: List[str] = Field(default_factory=list)


class SearchCandidate(BaseModel):
    """Candidate stub discovered from LinkedIn People Search results."""

    linkedin_url: str
    name: Optional[str] = None
    headline: Optional[str] = None
    location: Optional[str] = None
    search_query: Optional[str] = None
    search_page: int = 1


class CandidateProfile(BaseModel):
    """Normalized candidate profile combining PersonScraper output and skills."""

    linkedin_url: str
    name: Optional[str] = None
    headline: Optional[str] = None
    location: Optional[str] = None
    about: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    open_to_work: bool = False
    skills: List[str] = Field(default_factory=list)
    contacts: List[Contact] = Field(default_factory=list)
    experiences: List[Experience] = Field(default_factory=list)
    educations: List[Education] = Field(default_factory=list)


class ScoreBreakdown(BaseModel):
    """Detailed compatibility score breakdown for a candidate against a JD."""

    total_score: float = 0.0
    title_score: float = 0.0
    required_skills_score: float = 0.0
    preferred_skills_score: float = 0.0
    experience_score: float = 0.0
    location_score: float = 0.0
    matched_required_skills: List[str] = Field(default_factory=list)
    missing_required_skills: List[str] = Field(default_factory=list)
    matched_preferred_skills: List[str] = Field(default_factory=list)
    estimated_years_experience: float = 0.0
    reasons: List[str] = Field(default_factory=list)


class RankedCandidate(BaseModel):
    """A scraped candidate paired with their compatibility score and rank."""

    rank: int
    profile: CandidateProfile
    score: ScoreBreakdown

