import hashlib
import ipaddress
import json
import logging
import math
import os
import re
import time
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

logger = logging.getLogger(__name__)

# Cache for JWT_SECRET_KEY_FILE keyed by (path, dev, ino, mtime_ns, ctime_ns, size).
# Entries are only cached once mtime is >=1s old to avoid coarse filesystem mtime races
# during rapid in-place overwrites; stat() still runs on every check so rotation or
# removal takes effect immediately (L06).
_SECRET_FILE_CACHE_GRACE_NS = 1_000_000_000
_secret_file_cache: tuple[str, int, int, int, int, int, str] | None = None

ALLOWED_JWT_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})
MIN_JWT_SECRET_BYTES = 32
MIN_JWT_SECRET_UNIQUE_CHARS = 10
MIN_JWT_SECRET_SHANNON_BITS = 128.0

_EXAMPLE_SECRET_MARKERS = (
    "change-me",
    "changeme",
    "put-a-long-random",
    "your-secret",
    "replace-with",
    "placeholder",
    "example-secret",
    "default-secret",
    "dev-secret",
    "test-secret",
)
_EXACT_EXAMPLE_SECRETS = frozenset(
    {
        "secret",
        "password",
        "wallo",
        "jwt-secret",
        "jwt_secret_key",
        "development",
        "production",
        "change-me-in-production",
    }
)


# SHA-256 of the defaults of docker-compose.demo.yml. They look random, but anyone can
# read them there, so they are only good for the isolated demo.
_PUBLIC_DEMO_JWT_SECRET = (
    "eaba1cd801d89f0bde573eacde65e3e9d9388daf2727715850443d62ab2f2a19"  # noqa: S105
)
_PUBLIC_DEMO_ENCRYPTION_KEY = (
    "2cf5e6ec387461b4bf954f587ad4d957753fcbc48bf892b5e49996b90cf3b476"
)
_PUBLIC_DEMO_DATABASE_PASSWORD = (
    "62980e7acfa0109d1e92779bc9cb32dcd701078ad4421557c6497651fef001b8"  # noqa: S105
)


def _is_public_example(value: str | None, digest: str) -> bool:
    return value is not None and hashlib.sha256(value.encode()).hexdigest() == digest


class SessionSecretError(RuntimeError):
    """Raised when the effective session signing configuration is unsafe."""

    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


def _shannon_entropy_bits(value: str) -> float:
    if not value:
        return 0.0
    counts = Counter(value)
    length = len(value)
    entropy_per_char = -sum(
        (count / length) * math.log2(count / length) for count in counts.values()
    )
    return entropy_per_char * length


def _is_repetitive(value: str) -> bool:
    """Detect simple repeated blocks like 'abcd' * 16 or ascending sequences."""
    length = len(value)
    for period in range(1, min(17, length // 2 + 1)):
        chunk = value[:period]
        if (chunk * (length // period + 1))[:length] == value:
            return True
    # Reject simple monotonic ASCII progressions (e.g. abcdef..., 012345...)
    diffs = [ord(value[i + 1]) - ord(value[i]) for i in range(length - 1)]
    if diffs and sum(1 for d in diffs if d in (-1, 0, 1)) >= int(len(diffs) * 0.8):
        return True
    return False


def _validate_secret_material(raw: str | None) -> tuple[bool, str]:
    """Validate raw secret material without ever echoing its value."""
    if raw is None or raw == "":
        return False, "missing"
    stripped = raw.strip()
    if not stripped:
        return False, "empty"
    if raw != stripped:
        return False, "whitespace_padding"

    normalized = re.sub(r"[\s_]+", "-", stripped.casefold())
    if normalized in _EXACT_EXAMPLE_SECRETS or any(
        marker in normalized for marker in _EXAMPLE_SECRET_MARKERS
    ):
        return False, "example_value"

    if len(stripped.encode("utf-8")) < MIN_JWT_SECRET_BYTES:
        return False, "too_short"

    if (
        len(set(stripped)) < MIN_JWT_SECRET_UNIQUE_CHARS
        or _is_repetitive(stripped)
        or _shannon_entropy_bits(stripped) < MIN_JWT_SECRET_SHANNON_BITS
    ):
        return False, "low_entropy"

    return True, "valid"


def _default_env_files() -> tuple[str, ...] | None:
    if os.environ.get("WALLO_DISABLE_DOTENV", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }:
        return None
    custom = os.environ.get("WALLO_ENV_FILE", "").strip()
    if custom:
        return (custom,)
    return (".env", "../.env")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Try backend/.env first, then repo-root .env (unless disabled for isolation)
        env_file=_default_env_files(),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Database ──────────────────────────────────────────────────────────────
    database_url: str = "postgresql+asyncpg://wallo:wallo@localhost:5432/wallo"

    # ── Auth ──────────────────────────────────────────────────────────────────
    # No hardcoded default: validated at server startup and before signing/verifying.
    jwt_secret_key: str = ""
    jwt_secret_key_file: str = ""
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "wallo"
    jwt_audience: str = "wallo-api"
    access_token_expire_minutes: int = 30
    # T2.7: public registration is closed by default; use atomic owner bootstrap.
    allow_registration: bool = False
    # T3.6: password policy, rate limiting, and verified email change channel.
    enforce_password_policy: bool = True
    auth_rate_limit_enabled: bool = True
    auth_rate_limit_max_attempts: int = 10
    auth_rate_limit_window_seconds: int = 300
    # Kept closed until a real email verification delivery channel is configured.
    email_verification_enabled: bool = False

    # ── Network & isolation ───────────────────────────────────────────────────
    # Only trust forwarded headers from these IPs/CIDRs (loopback + configured proxy).
    trusted_proxy_ips: str = "127.0.0.1,::1"
    # T2.2: when True, refuse any non-simulated external provider before connecting.
    wallo_isolated_demo: bool = False
    # "ecb" downloads reference rates from ecb.europa.eu; "demo" uses synthetic rates.
    exchange_rates_mode: Literal["ecb", "demo"] = "ecb"

    # ── Enable Banking ────────────────────────────────────────────────────────
    enable_banking_app_id: str = ""
    enable_banking_private_key_path: str = "keys/private.pem"
    enable_banking_environment: str = "sandbox"
    enable_banking_redirect_url: str = "https://localhost:3000/banking/callback"
    # Sync every day and when the app is opened. Turn it off in copies of a database
    # in use: both would spend the same 4 downloads a day that the banks allow.
    banking_auto_sync: bool = True

    # ── Frontend ──────────────────────────────────────────────────────────────
    next_public_api_url: str = "http://localhost:8000/api/v1"
    # Comma-separated list of allowed CORS origins.
    # Both http and https localhost are included so the app works with or without nginx.
    cors_origins: str = "http://localhost:3000,https://localhost:3000"

    # ── Redis (optional for MVP) ──────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379/0"

    # ── Categories ────────────────────────────────────────────────────────────
    # Anthropic API key to ask what a shop sells. Optional: without it, nothing is
    # sent and the shops that Wallo does not know stay without a category.
    merchant_model_api_key: str = ""
    # Show "Vivienda" as "Alquiler e hipoteca". Only once no furniture is left in it:
    # app.categories.lot says how much there is.
    category_housing_split: bool = False

    # ── Investments (Interactive Brokers) ─────────────────────────────────────
    # Fernet key that encrypts the users' Flex tokens. Connecting needs it.
    investments_encryption_key: str = ""
    # "sandbox" serves a synthetic portfolio and never contacts IBKR.
    ibkr_flex_environment: Literal["production", "sandbox"] = "production"
    ibkr_backfill_max_years: int = 5
    # Optional: without it, the comparison with the benchmark is hidden.
    tiingo_api_token: str = ""
    investments_benchmark_symbol: str = "URTH"
    # Annual rate, as a fraction, for the Sharpe and Sortino ratios.
    investments_risk_free_rate: float = 0.02

    def resolve_session_secret(self) -> tuple[str | None, str, str]:
        """Resolve effective session signing key across allowed sources.

        Precedence:
        1. ``jwt_secret_key_file`` when configured (fails closed if unreadable).
        2. ``jwt_secret_key`` (env var overrides dotenv via pydantic-settings).

        Returns ``(secret_or_none, source_label, error_reason_or_empty)``.
        """
        global _secret_file_cache
        file_setting = self.jwt_secret_key_file
        if file_setting:
            path = Path(file_setting)
            try:
                st = path.stat()
            except OSError:
                if _secret_file_cache and _secret_file_cache[0] == file_setting:
                    _secret_file_cache = None
                return None, "file", "unreadable_file"

            cache_key = (
                file_setting,
                st.st_dev,
                st.st_ino,
                st.st_mtime_ns,
                st.st_ctime_ns,
                st.st_size,
            )
            cached = _secret_file_cache
            if cached is not None and cached[:6] == cache_key:
                return cached[6], "file", ""

            try:
                raw = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                if _secret_file_cache and _secret_file_cache[0] == file_setting:
                    _secret_file_cache = None
                return None, "file", "unreadable_file"
            # Allow a single trailing newline produced by secret files, but not spaces.
            if raw.endswith("\r\n"):
                raw = raw[:-2]
            elif raw.endswith("\n"):
                raw = raw[:-1]
            if time.time_ns() - st.st_mtime_ns >= _SECRET_FILE_CACHE_GRACE_NS:
                _secret_file_cache = (*cache_key, raw)
            else:
                _secret_file_cache = None
            return raw, "file", ""

        source = (
            "env"
            if any(k.upper() == "JWT_SECRET_KEY" for k in os.environ)
            else "settings"
        )
        return self.jwt_secret_key, source, ""

    def _check_session_secret(self, raw: str | None) -> tuple[bool, str]:
        if not self.wallo_isolated_demo and _is_public_example(
            raw, _PUBLIC_DEMO_JWT_SECRET
        ):
            return False, "example_value"
        return _validate_secret_material(raw)

    def session_secret_status(self) -> dict[str, str]:
        """Owner diagnostic: generic status and reason without revealing any value."""
        if self.jwt_algorithm not in ALLOWED_JWT_ALGORITHMS:
            return {
                "status": "invalid",
                "reason": "invalid_algorithm",
                "source": "settings",
            }
        raw, source, read_err = self.resolve_session_secret()
        if read_err:
            return {"status": "invalid", "reason": read_err, "source": source}
        ok, reason = self._check_session_secret(raw)
        return {
            "status": "ok" if ok else "invalid",
            "reason": reason,
            "source": source,
        }

    def require_valid_session_secret(self) -> str:
        """Return the effective validated signing secret or fail closed safely."""
        if self.jwt_algorithm not in ALLOWED_JWT_ALGORITHMS:
            raise SessionSecretError(
                "invalid_algorithm",
                "Unsupported JWT signing algorithm configured.",
            )
        raw, _source, read_err = self.resolve_session_secret()
        if read_err:
            raise SessionSecretError(
                read_err,
                "Session signing secret could not be loaded from configured source.",
            )
        ok, reason = self._check_session_secret(raw)
        if not ok or raw is None:
            raise SessionSecretError(
                reason,
                f"Session signing secret rejected ({reason}). "
                "Configure a randomly generated secret of at least 32 bytes.",
            )
        return raw

    def _reject_public_demo_values(self) -> None:
        """Outside the demo, its published values protect nothing."""
        rejected = []
        if _is_public_example(
            self.investments_encryption_key, _PUBLIC_DEMO_ENCRYPTION_KEY
        ):
            rejected.append("INVESTMENTS_ENCRYPTION_KEY")
        if _is_public_example(
            make_url(self.database_url).password, _PUBLIC_DEMO_DATABASE_PASSWORD
        ):
            rejected.append("DATABASE_URL")
        if rejected:
            raise RuntimeError(
                "Public demo values are not allowed outside the isolated demo: "
                + ", ".join(rejected)
            )

    def validate_demo_isolation(self) -> None:
        """Fail closed before connecting if the demo and real use are mixed.

        Neither external providers in the isolated demo nor its public values outside.
        """
        if not self.wallo_isolated_demo:
            self._reject_public_demo_values()
            return
        violations: list[str] = []
        if self.enable_banking_environment.lower() != "demo":
            violations.append("ENABLE_BANKING_ENVIRONMENT must be 'demo'")
        if self.ibkr_flex_environment != "sandbox":
            violations.append("IBKR_FLEX_ENVIRONMENT must be 'sandbox'")
        if self.exchange_rates_mode != "demo":
            violations.append("EXCHANGE_RATES_MODE must be 'demo'")
        if self.tiingo_api_token:
            violations.append("TIINGO_API_TOKEN must be empty in isolated demo")
        if self.merchant_model_api_key:
            violations.append("MERCHANT_MODEL_API_KEY must be empty in isolated demo")
        if self.banking_auto_sync:
            violations.append("BANKING_AUTO_SYNC must be false in isolated demo")
        if violations:
            raise RuntimeError(
                "Isolated demo rejected external configuration: "
                + "; ".join(violations)
            )

    def is_trusted_proxy(self, remote_host: str | None) -> bool:
        """Return True only when remote_host matches an explicitly trusted proxy."""
        if not remote_host:
            return False
        try:
            addr = ipaddress.ip_address(remote_host.strip())
        except ValueError:
            return False
        for entry in self.trusted_proxy_ips.split(","):
            token = entry.strip()
            if not token:
                continue
            try:
                if "/" in token:
                    if addr in ipaddress.ip_network(token, strict=False):
                        return True
                elif addr == ipaddress.ip_address(token):
                    return True
            except ValueError:
                continue
        return False

    def check_enable_banking(self) -> None:
        """Log warnings if Enable Banking credentials look misconfigured."""
        if not self.enable_banking_app_id:
            logger.warning(
                "ENABLE_BANKING_APP_ID is not set. "
                "Add it to your .env file "
                "(find it in the Enable Banking control panel)."
            )
        key_path = Path(self.enable_banking_private_key_path)
        if not key_path.is_absolute():
            # Resolve relative to the backend root (two levels above app/)
            key_path = Path(__file__).resolve().parents[1] / key_path
        if not key_path.exists():
            logger.warning(
                "Enable Banking private key not found at '%s'. "
                "Download the .pem file from the Enable Banking control panel and "
                "set ENABLE_BANKING_PRIVATE_KEY_PATH in your .env to its path "
                "(relative to the backend directory, e.g. keys/your-app-id.pem).",
                key_path,
            )


settings = Settings()


def _cli() -> int:
    """Safe owner diagnostic CLI: prints status/reason only, never secret material."""
    status = Settings().session_secret_status()
    print(json.dumps(status, ensure_ascii=True))
    return 0 if status["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(_cli())
