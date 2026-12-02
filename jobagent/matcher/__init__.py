"""Matcher: question scoring, V7 guards/opposite pairs, value→option mapping, resolver."""

from jobagent.matcher.mapping import forbidden_options_for, map_value_to_option
from jobagent.matcher.matcher import MatchResult, QuestionMatcher, load_canonical
from jobagent.matcher.normalize import normalize, similarity
from jobagent.matcher.resolver import QuestionResolver

__all__ = [
    "MatchResult",
    "QuestionMatcher",
    "QuestionResolver",
    "forbidden_options_for",
    "load_canonical",
    "map_value_to_option",
    "normalize",
    "similarity",
]
