"""SSL context helpers for PostgreSQL connections.

Provides utilities for building SSL contexts based on sslmode
and optional CA certificate paths.
"""

import logging
import os
import ssl
from pathlib import Path

logger = logging.getLogger(__name__)

# Environment variable for CA certificate path
ENV_PG_SSL_CA_CERT = "PG_GUARD_SSL_CA_CERT"


def get_ca_cert_path() -> Path | None:
    """Get CA certificate path from environment variable.

    Returns:
        Path to CA certificate file if set and exists, None otherwise.
    """
    ca_cert_env = os.environ.get(ENV_PG_SSL_CA_CERT)
    if not ca_cert_env:
        return None

    ca_path = Path(ca_cert_env)
    if not ca_path.exists():
        logger.warning(
            "CA certificate path from environment does not exist: %s",
            ca_path,
        )
        return None

    return ca_path


def build_ssl_context(
    sslmode: str,
    ca_cert_path: str | Path | None = None,
) -> ssl.SSLContext | None:
    """Build SSL context based on sslmode and optional CA certificate.

    Args:
        sslmode: PostgreSQL SSL mode - one of:
            - "disable": No SSL
            - "require": SSL required, no certificate verification
            - "verify-ca": Verify server certificate against CA
            - "verify-full": Verify server certificate and hostname

        ca_cert_path: Path to CA certificate file. If None, attempts to
            read from PG_GUARD_SSL_CA_CERT environment variable.

    Returns:
        - None for "disable" and "allow" modes
        - ssl.SSLContext with verification disabled for "require" and "prefer" modes
        - ssl.SSLContext with CA verification for "verify-ca" and "verify-full" modes

    Raises:
        ValueError: If sslmode is invalid or CA cert is required but not available.
    """
    sslmode = sslmode.lower()

    if sslmode in ("disable", "allow"):
        # "disable": No SSL at all
        # "allow": Try non-SSL first (asyncpg doesn't support fallback, so treat as no SSL)
        return None

    if sslmode in ("require", "prefer"):
        # SSL required/preferred but no certificate verification
        # Note: ssl=True in asyncpg DOES verify certificates, which fails
        # for many cloud providers (AWS RDS, etc.) that use their own CAs.
        # We must create an explicit SSLContext with verification disabled.
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        logger.debug("Built SSL context (no verification), sslmode=%s", sslmode)
        return ctx

    if sslmode in ("verify-ca", "verify-full"):
        # Resolve CA certificate path
        if ca_cert_path is None:
            ca_cert_path = get_ca_cert_path()

        if ca_cert_path is None:
            raise ValueError(
                f"CA certificate path required for sslmode={sslmode}. "
                f"Set {ENV_PG_SSL_CA_CERT} environment variable or provide ca_cert_path."
            )

        ca_path = Path(ca_cert_path)
        if not ca_path.exists():
            raise ValueError(f"CA certificate file not found: {ca_path}")

        # Create SSL context
        ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
        ctx.load_verify_locations(cafile=str(ca_path))

        if sslmode == "verify-ca":
            # Verify certificate but not hostname
            ctx.check_hostname = False
        else:
            # verify-full: verify both certificate and hostname
            ctx.check_hostname = True

        logger.debug(
            "Built SSL context, sslmode=%s, check_hostname=%s",
            sslmode,
            ctx.check_hostname,
        )
        return ctx

    raise ValueError(
        f"Invalid sslmode: {sslmode}. "
        "Must be one of: disable, allow, prefer, require, verify-ca, verify-full"
    )
