"""Clock skew between this server and the provider (signed requests fail beyond ~15 minutes)."""

from datetime import datetime

from openphotos.storage.checks.report import Outcome

WARN_SKEW_S = 300  # 5 minutes (03-architecture.md section 4.5)


def skew_outcome(local: datetime, server: datetime) -> Outcome:
    skew = (local - server).total_seconds()
    details = {"skew_seconds": round(skew, 1)}
    if abs(skew) > WARN_SKEW_S:
        return Outcome(
            "warn",
            f"This server's clock differs from the provider's by {abs(skew):.0f} seconds "
            f"({'ahead' if skew > 0 else 'behind'}). Signed requests start failing beyond "
            "about 15 minutes.",
            "Fix the server's time: enable NTP (systemd-timesyncd, chrony) or the host's time "
            "sync, then check again.",
            details,
        )
    return Outcome(
        "ok", f"The clocks agree to within {max(abs(skew), 1):.0f} seconds.", None, details
    )
