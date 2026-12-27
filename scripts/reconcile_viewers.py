"""After user/session sync, reconcile one bound server. Dry run unless --apply."""
import argparse
from collections import Counter

from api.services.tracearr_client import Settings
from api.services.viewer_identity import PREVIOUS, match, previous_links
from api.services.viewer_sync import collect, run_refresh


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    from api.services.watch_analytics import read_local

    settings = Settings.load()
    if args.apply:
        result = run_refresh(settings, manual=True)
        if result["status"] == "busy":
            print("Refresh already running")
            raise SystemExit(75)
        print("Applied", result["counts"])
        return
    evidence = collect(settings, read_local)
    # Even a rolled-back INSERT would advance the audit identity sequence.
    old = previous_links(read_local(PREVIOUS, (str(settings.server_id),)))
    rows = match(*evidence, old)
    print("Preview", dict(Counter(v.status for v in rows.values())))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Viewer sync failed. Check the private configuration, server and migration.") from None
