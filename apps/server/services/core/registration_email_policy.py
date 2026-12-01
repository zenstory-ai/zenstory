"""Email domains that cannot be used for a new account.

Two sources: the operator's REGISTRATION_BLOCKED_EMAIL_DOMAINS, and the vendored public list of
disposable email domains (config/disposable_email_domains.txt). REGISTRATION_ALLOWED_EMAIL_DOMAINS
exempts a domain from the public list only, for a false positive that cannot wait for a refresh.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path

from email_validator import EmailNotValidError, validate_email

from core.error_codes import ErrorCode
from core.error_handler import APIException
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

DISPOSABLE_DOMAINS_FILE = Path(__file__).resolve().parents[2] / "config" / "disposable_email_domains.txt"


def _ascii_domain(domain: str) -> str | None:
    """A lower-case ASCII domain, or None when the text cannot be one."""
    try:
        return validate_email(f"x@{domain}", check_deliverability=False, test_environment=True).ascii_domain.lower()
    except EmailNotValidError:
        return None


@lru_cache(maxsize=8)
def _configured_domains(raw: str) -> frozenset[str]:
    """Parse a comma-separated domain setting. Empty means none; a bad entry is skipped."""
    domains = set()
    for item in raw.split(","):
        entry = item.strip().removeprefix("*").strip(".@").strip()
        if not entry:
            continue
        domain = _ascii_domain(entry)
        if domain:
            domains.add(domain)
        else:
            log_with_context(logger, logging.WARNING, "registration_email_domain_entry_ignored")
    return frozenset(domains)


@lru_cache(maxsize=1)
def _disposable_domains() -> frozenset[str]:
    """The vendored list: one lower-case ASCII domain per line, `#` lines are provenance.

    A missing file is a broken build, not a reason to accept every address, so it raises.
    """
    lines = DISPOSABLE_DOMAINS_FILE.read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip() for line in lines if line.strip() and not line.startswith("#"))


def _domain_and_parents(email: str) -> list[str] | None:
    """The address's ASCII domain followed by each parent domain, or None when it has none."""
    local, separator, domain_text = str(email).strip().rpartition("@")
    if not separator or not local:
        return None
    domain = _ascii_domain(domain_text.rstrip("."))
    if domain is None:
        return None
    labels = domain.split(".")
    return [".".join(labels[index:]) for index in range(len(labels))]


def _block_reason(email: str) -> str | None:
    candidates = _domain_and_parents(email)
    if not candidates:
        return None
    if _configured_domains(os.getenv("REGISTRATION_BLOCKED_EMAIL_DOMAINS", "")).intersection(candidates):
        return "configured"
    if _disposable_domains().intersection(candidates) and not _configured_domains(
        os.getenv("REGISTRATION_ALLOWED_EMAIL_DOMAINS", "")
    ).intersection(candidates):
        return "disposable"
    return None


def is_registration_email_blocked(email: str) -> bool:
    """Whether the address's domain, or a parent of it, is configured or a known disposable domain.

    Only the parsed domain is compared, label by label, so a lookalike or the same text
    elsewhere in the address never matches.
    """
    return _block_reason(email) is not None


def ensure_registration_email_allowed(email: str, *, entry: str) -> None:
    """Refuse a blocked address with the neutral signup error."""
    reason = _block_reason(email)
    if reason is not None:
        log_with_context(logger, logging.INFO, "registration_email_domain_blocked", entry=entry, reason=reason)
        raise APIException(error_code=ErrorCode.AUTH_EMAIL_DOMAIN_NOT_ALLOWED, status_code=400)
