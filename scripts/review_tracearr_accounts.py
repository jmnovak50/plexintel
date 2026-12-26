"""Generate a private operator review file. Never install or approve mappings."""

import argparse
import json
import os
from collections import Counter
from pathlib import Path

import anyio

from api.services.tracearr_client import Settings, Tracearr
from api.services.watch_analytics import read_local


def normalize(value):
    return (value or "").strip().casefold()


def reconcile(server_id, people, users):
    """Keep evidence and suggestions separate from reviewed settings."""
    directory = []
    suggested = set()
    for identity in people:
        for account in identity.accounts:
            if account.server_id != server_id or account.server_type != "plex":
                continue
            candidates = []
            for local_id, name, email in users:
                reasons = []
                if normalize(email) and normalize(email) == normalize(identity.email):
                    reasons.append("email")
                if normalize(name) and normalize(name) == normalize(account.username):
                    reasons.append("name_only_hint")
                if reasons:
                    candidates.append({"local_id": local_id, "name": name, "hints": reasons})
                    suggested.add(local_id)
            directory.append(
                {
                    "identity_id": str(identity.id),
                    "account_id": str(account.server_user_id),
                    "external_id": account.external_user_id,
                    "account_name": account.username,
                    "removed": bool(account.removed_at),
                    "candidates": candidates,
                }
            )
    links = Counter(c["local_id"] for row in directory for c in row["candidates"])
    external = Counter(row["external_id"] for row in directory)
    identities = Counter(row["identity_id"] for row in directory)
    for row in directory:
        candidates = row["candidates"]
        if row["removed"] or not row["external_id"]:
            state = "unavailable"
        elif (
            external[row["external_id"]] > 1
            or identities[row["identity_id"]] > 1
            or len(candidates) > 1
            or any(links[c["local_id"]] > 1 for c in candidates)
        ):
            state = "ambiguous"
        elif not candidates:
            state = "unmatched"
        elif "email" in candidates[0]["hints"]:
            state = "email_candidate"
        else:
            state = "name_only"
        row["review_status"] = state
    return {
        "server_id": str(server_id),
        "instruction": "Verify Plex external IDs independently. No mapping is approved by this report.",
        "status_counts": dict(Counter(r["review_status"] for r in directory)),
        "accounts": directory,
        "unmatched_local": [{"local_id": i, "name": n} for i, n, _ in users if i not in suggested],
    }


async def review():
    settings = Settings.load()
    with anyio.fail_after(12):
        async with Tracearr(settings) as client:
            await client.verify()
            people = await client.directory()
    users = read_local("SELECT user_id, username, plex_email FROM public.users ORDER BY user_id")
    return reconcile(settings.server_id, people, users)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    path = parser.parse_args().output
    try:
        report = anyio.run(review)
        with open(path, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
            json.dump(report, out, indent=2)
            out.write("\n")
    except Exception:  # noqa: BLE001 - operator output must exclude credentials and identity fields
        raise SystemExit(
            "Review failed. Check permissions, bindings, connectivity and output location."
        ) from None
    print("Pending manual review", report["status_counts"], "unmatched local", len(report["unmatched_local"]))
