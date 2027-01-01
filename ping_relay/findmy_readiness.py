from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version


KNOWN_AFFECTED_RELEASE = "0.10.2"


def get_findmy_readiness() -> dict[str, object]:
    """Report local FindMy.py package readiness without authenticating or networking.

    This reads only Python distribution metadata. It does not import the optional
    library or inspect Apple account sessions, credentials, or accessory key files.
    """
    try:
        installed_version = version("FindMy")
    except PackageNotFoundError:
        return {
            "state": "dependency_missing",
            "package_name": "FindMy.py",
            "package_version": "Not installed",
            "authentication_attempted": False,
            "network_checked": False,
            "account_session_state": "Not inspected",
            "accessory_key_state": "Not inspected",
            "adapter_enabled": False,
            "message": (
                "The optional FindMy.py package is not installed. This is safe to leave "
                "that way: PingRelay's live Apple Find My adapter is not implemented yet."
            ),
        }

    if installed_version == KNOWN_AFFECTED_RELEASE:
        state = "known_compatibility_risk"
        message = (
            "FindMy.py 0.10.2 has a reported Apple token/report-fetch compatibility issue. "
            "Do not rely on it for live location retrieval until a fixed release is verified."
        )
    else:
        state = "unverified"
        message = (
            f"FindMy.py {installed_version} is installed, but PingRelay has not verified "
            "this release against Apple's live report service. Live retrieval remains disabled."
        )

    return {
        "state": state,
        "package_name": "FindMy.py",
        "package_version": installed_version,
        "authentication_attempted": False,
        "network_checked": False,
        "account_session_state": "Not inspected",
        "accessory_key_state": "Not inspected",
        "adapter_enabled": False,
        "message": message,
    }
