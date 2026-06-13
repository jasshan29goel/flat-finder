from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

from flat_finder.config import MatchConfig
from flat_finder.db import Post


@dataclass
class ScoredPost:
    post: Post
    score: int
    matched_location: Optional[str]
    matched_flatmate: Optional[str]


@dataclass
class EvaluatedPost:
    post: Post
    scored: Optional[ScoredPost]
    reason: str


def normalize_text(text: str) -> str:
    text = text.lower()
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _find_match(text: str, keywords: List[str]) -> Optional[str]:
    for keyword in keywords:
        if keyword in text:
            return keyword
    return None


def _no_match_reason(
    text: str,
    match_config: MatchConfig,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Return (location, flatmate, exclude_hit). exclude_hit set if post is excluded."""
    for excluded in match_config.exclude_any:
        if excluded in text:
            return None, None, excluded

    location = _find_match(text, match_config.location_any)
    flatmate = _find_match(text, match_config.flatmate_any)
    return location, flatmate, None


def evaluate_post(post: Post, match_config: MatchConfig) -> EvaluatedPost:
    text = normalize_text(post.text)
    location, flatmate, excluded = _no_match_reason(text, match_config)

    if excluded:
        return EvaluatedPost(post, None, f"excluded: '{excluded}'")
    if not location and not flatmate:
        return EvaluatedPost(post, None, "missing location and flatmate keywords")
    # if not location:
    #     return EvaluatedPost(post, None, "missing location keyword")
    if not flatmate:
        return EvaluatedPost(post, None, "missing flatmate keyword")

    score = 2
    if location:
        score += 1
    if flatmate:
        score += 1

    for city in match_config.city_any:
        if city in text:
            score += 2
            break

    for keyword in match_config.location_any + match_config.flatmate_any:
        if keyword in text and keyword not in (location, flatmate):
            score += 1

    scored = ScoredPost(
        post=post,
        score=score,
        matched_location=location,
        matched_flatmate=flatmate,
    )
    return EvaluatedPost(
        post,
        scored,
        f"match (location='{location}', flatmate='{flatmate}', score={score})",
    )


def score_post(post: Post, match_config: MatchConfig) -> Optional[ScoredPost]:
    return evaluate_post(post, match_config).scored


def filter_posts(posts: List[Post], match_config: MatchConfig) -> List[ScoredPost]:
    results: List[ScoredPost] = []
    for post in posts:
        evaluated = evaluate_post(post, match_config)
        if evaluated.scored:
            results.append(evaluated.scored)
    results.sort(key=lambda s: (s.score, s.post.posted_at or s.post.scraped_at), reverse=True)
    return results


def evaluate_posts(posts: List[Post], match_config: MatchConfig) -> List[EvaluatedPost]:
    return [evaluate_post(post, match_config) for post in posts]