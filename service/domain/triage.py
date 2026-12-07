"""Alias entry point for the hotline triage rules.

The canonical implementation lives in :mod:`service.domain.hotline`; this
module re-exports its public surface so callers using the "triage" naming
reach the same durable session workflow and policy.
"""
from .hotline import *  # noqa: F401,F403
from . import hotline as _hotline

configure = _hotline.configure
start = _hotline.start
plan = _hotline.plan
answer = _hotline.answer
resume = _hotline.resume
record_weights = _hotline.record_weights
search_candidates = _hotline.search_candidates
choose_dimension = _hotline.choose_dimension
build_question = _hotline.build_question
choose_question = _hotline.build_question
evaluate_dimension = _hotline.evaluate_dimension
resolve_option = _hotline.resolve_option
name_matches = _hotline.name_matches
classify = _hotline.classify
