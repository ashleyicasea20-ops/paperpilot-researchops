"""Explicit bounded operator entry; never imported by application startup."""
import argparse
import json

def main():
    parser = argparse.ArgumentParser(description="Reconcile unreferenced upload objects and durable cleanup tasks")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--after-key")
    args = parser.parse_args()
    try:
        from app.uploads.config import get_upload_settings
        from app.services.storage_maintenance import run_maintenance
        result = run_maintenance(get_upload_settings(), limit=args.limit, after_key=args.after_key)
        print(json.dumps(result))
        return 1 if any(result["counts"].get(k, 0) for k in ("deferred", "invalid_key", "referenced_missing")) else 0
    except Exception:
        print(json.dumps({"detail": "Storage maintenance unavailable"}))
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
