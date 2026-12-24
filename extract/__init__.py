"""Supplier sheet (messy text) -> draft product files that `python -m ingest` can read.

The model only drafts. Drafts are always internal, never carry a price or stock, and a person
reviews them before they are ingested. See `python -m extract --help`.
"""
