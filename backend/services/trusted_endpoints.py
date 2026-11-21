"""Operator trust seam for private-origin forging (Phase 3 §3.1.2).

A private deployment designates exact origins it trusts as forge targets
via AGENTOS_FORGE_TRUSTED_ENDPOINTS (e.g. its own controlled test
service). The default is EMPTY: public deployments keep the strict
https-only/public-address policy everywhere, and no user input can ever
populate the list — it is compose/infra configuration only.

Every gate that would otherwise reject non-public targets routes through
this one predicate:
- OpenAPIParser._validate_ssrf  (spec fetch, server URLs, execution)
- browser_connector_validation  (website-adapter start-page validation)
- WebAgent.run / WebAgent._check_domain  (browser execution navigation)
"""
import os
from urllib.parse import urlparse, urlsplit


def trusted_origins() -> set:
    raw = os.environ.get("AGENTOS_FORGE_TRUSTED_ENDPOINTS", "")
    return {u.strip().rstrip("/").lower() for u in raw.split(",") if u.strip()}


def origin_of(parsed) -> str:
    """Canonical scheme://host:port for a urlsplit/urlparse result."""
    scheme = (getattr(parsed, "scheme", "") or "").lower()
    host = (getattr(parsed, "hostname", "") or "").lower()
    port = getattr(parsed, "port", None)
    if port is None:
        port = 80 if scheme == "http" else 443
    return f"{scheme}://{host}:{port}"


def is_operator_trusted(url_or_parsed) -> bool:
    parsed = url_or_parsed if hasattr(url_or_parsed, "scheme") \
        else urlparse(str(url_or_parsed))
    if not (getattr(parsed, "hostname", "") or ""):
        return False
    return origin_of(parsed).rstrip("/") in trusted_origins()
