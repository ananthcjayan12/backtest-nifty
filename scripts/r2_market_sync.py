#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from hashlib import sha256
from pathlib import Path
from typing import Iterable

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE_ROOT = Path(os.environ.get("MARKET_CACHE_DIR", str(ROOT / "data" / "market_cache")))
DEFAULT_BUCKET = os.environ.get("R2_BUCKET", "")
DEFAULT_ENDPOINT = os.environ.get("R2_ENDPOINT", "")
DEFAULT_PREFIX = os.environ.get("R2_PREFIX", "nifty-market-data")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Upload/download/verify local market cache against Cloudflare R2.")
    parser.add_argument("command", choices=["upload", "download", "sync", "verify", "list-missing"])
    parser.add_argument("--cache-root", default=str(DEFAULT_CACHE_ROOT))
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--prefix", default=DEFAULT_PREFIX)
    parser.add_argument("--date-from")
    parser.add_argument("--date-to")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def get_client(endpoint: str):
    account_id = os.environ.get("R2_ACCOUNT_ID", "").strip()
    access_key = os.environ.get("R2_ACCESS_KEY_ID", "").strip()
    secret_key = os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()
    if not endpoint:
        if not account_id:
            raise SystemExit("Provide R2_ENDPOINT or R2_ACCOUNT_ID.")
        endpoint = f"https://{account_id}.r2.cloudflarestorage.com"
    if not access_key or not secret_key:
        raise SystemExit("R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY are required.")
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
        config=Config(signature_version="s3v4"),
    )


def load_manifest(cache_root: Path) -> dict:
    path = cache_root / "catalog" / "cache_manifest.json"
    if not path.exists():
        raise SystemExit(f"Missing cache manifest: {path}")
    return json.loads(path.read_text())


def load_or_restore_manifest(client, bucket: str, prefix: str, cache_root: Path, dry_run: bool) -> dict:
    path = cache_root / "catalog" / "cache_manifest.json"
    if path.exists():
        return json.loads(path.read_text())
    key = f"{prefix.rstrip('/')}/manifests/cache_manifest.json"
    remote = head_remote(client, bucket, key)
    if not remote:
        raise SystemExit(f"Missing both local and remote manifest: {path}")
    if dry_run:
        return {}
    path.parent.mkdir(parents=True, exist_ok=True)
    client.download_file(bucket, key, str(path))
    return json.loads(path.read_text())


def parse_date_filter(date_from: str | None, date_to: str | None) -> tuple[dt.date | None, dt.date | None]:
    return (
        dt.date.fromisoformat(date_from) if date_from else None,
        dt.date.fromisoformat(date_to) if date_to else None,
    )


def file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def include_trade_date(trade_date: str, date_from: dt.date | None, date_to: dt.date | None) -> bool:
    day = dt.date.fromisoformat(trade_date)
    if date_from and day < date_from:
        return False
    if date_to and day > date_to:
        return False
    return True


def iter_local_objects(cache_root: Path, manifest: dict, date_from: dt.date | None, date_to: dt.date | None) -> Iterable[tuple[Path, str, str]]:
    spot = cache_root / "spot" / "nifty_spot_1min.parquet"
    if spot.exists():
        yield spot, "curated/spot/nifty_spot_1min.parquet", file_sha256(spot)

    manifest_path = cache_root / "catalog" / "cache_manifest.json"
    if manifest_path.exists():
        yield manifest_path, "manifests/cache_manifest.json", file_sha256(manifest_path)

    report_path = cache_root / "quality_reports" / "compaction_report.json"
    if report_path.exists():
        yield report_path, "reports/compaction_report.json", file_sha256(report_path)

    for trade_date, info in sorted((manifest.get("trade_dates") or {}).items()):
        if not include_trade_date(trade_date, date_from, date_to):
            continue
        for option_type in ["ce", "pe"]:
            relative = Path("options_full") / f"trade_date={trade_date}" / f"option_type={option_type.upper()}" / "data.parquet"
            file_path = cache_root / relative
            sha_value = info.get("sha256", {}).get(f"options_full_{option_type}")
            if file_path.exists():
                yield file_path, f"curated/{relative.as_posix()}", sha_value or file_sha256(file_path)


def head_remote(client, bucket: str, key: str) -> dict | None:
    try:
        return client.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in {"404", "NoSuchKey", "NotFound"}:
            return None
        raise


def upload_objects(client, bucket: str, prefix: str, objects: list[tuple[Path, str, str]], dry_run: bool) -> dict:
    uploaded = skipped = bytes_sent = 0
    actions = []
    for local_path, rel_key, sha_value in objects:
        key = f"{prefix.rstrip('/')}/{rel_key}"
        remote = head_remote(client, bucket, key)
        if remote and remote.get("Metadata", {}).get("sha256") == sha_value:
            skipped += 1
            actions.append({"action": "skip", "key": key})
            continue
        if dry_run:
            actions.append({"action": "upload", "key": key, "bytes": local_path.stat().st_size})
            continue
        client.upload_file(
            str(local_path),
            bucket,
            key,
            ExtraArgs={"Metadata": {"sha256": sha_value}},
        )
        uploaded += 1
        bytes_sent += local_path.stat().st_size
        actions.append({"action": "upload", "key": key, "bytes": local_path.stat().st_size})
    return {"uploaded": uploaded, "skipped": skipped, "bytes_sent": bytes_sent, "actions": actions}


def list_remote_objects(client, bucket: str, prefix: str) -> list[dict]:
    paginator = client.get_paginator("list_objects_v2")
    items: list[dict] = []
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix.rstrip("/") + "/"):
        items.extend(page.get("Contents", []))
    return items


def download_selected_objects(client, bucket: str, prefix: str, cache_root: Path, manifest: dict, date_from: dt.date | None, date_to: dt.date | None, dry_run: bool) -> dict:
    downloaded = skipped = bytes_received = 0
    actions = []
    selected = list(iter_local_objects(cache_root, manifest, date_from, date_to))
    for local_path, rel_key, sha_value in selected:
        key = f"{prefix.rstrip('/')}/{rel_key}"
        remote = head_remote(client, bucket, key)
        if not remote:
            actions.append({"action": "missing_remote", "key": key})
            continue
        local_exists = local_path.exists()
        if local_exists and file_sha256(local_path) == remote.get("Metadata", {}).get("sha256", sha_value):
            skipped += 1
            actions.append({"action": "skip", "key": key})
            continue
        if dry_run:
            actions.append({"action": "download", "key": key, "bytes": remote.get("ContentLength", 0)})
            continue
        local_path.parent.mkdir(parents=True, exist_ok=True)
        client.download_file(bucket, key, str(local_path))
        downloaded += 1
        bytes_received += remote.get("ContentLength", 0)
        actions.append({"action": "download", "key": key, "bytes": remote.get("ContentLength", 0)})
    return {"downloaded": downloaded, "skipped": skipped, "bytes_received": bytes_received, "actions": actions}


def verify_objects(client, bucket: str, prefix: str, objects: list[tuple[Path, str, str]]) -> dict:
    missing = []
    mismatched = []
    ok = 0
    for local_path, rel_key, sha_value in objects:
        key = f"{prefix.rstrip('/')}/{rel_key}"
        remote = head_remote(client, bucket, key)
        if not remote:
            missing.append(key)
            continue
        remote_sha = remote.get("Metadata", {}).get("sha256")
        if remote_sha and remote_sha != sha_value:
            mismatched.append({"key": key, "local_sha256": sha_value, "remote_sha256": remote_sha})
            continue
        ok += 1
    return {"ok": len(missing) == 0 and len(mismatched) == 0, "verified": ok, "missing": missing, "mismatched": mismatched}


def main() -> None:
    args = parse_args()
    cache_root = Path(args.cache_root)
    client = get_client(args.endpoint)

    if not args.bucket:
        raise SystemExit("R2_BUCKET is required.")
    date_from, date_to = parse_date_filter(args.date_from, args.date_to)
    manifest = load_or_restore_manifest(client, args.bucket, args.prefix, cache_root, args.dry_run) if args.command == "download" else load_manifest(cache_root)
    objects = list(iter_local_objects(cache_root, manifest, date_from, date_to))

    if args.command == "upload":
        result = upload_objects(client, args.bucket, args.prefix, objects, args.dry_run)
    elif args.command == "download":
        result = download_selected_objects(client, args.bucket, args.prefix, cache_root, manifest, date_from, date_to, args.dry_run)
    elif args.command == "sync":
        upload_result = upload_objects(client, args.bucket, args.prefix, objects, args.dry_run)
        verify_result = verify_objects(client, args.bucket, args.prefix, objects)
        result = {"upload": upload_result, "verify": verify_result}
    elif args.command == "verify":
        result = verify_objects(client, args.bucket, args.prefix, objects)
    else:
        remote_keys = {item["Key"] for item in list_remote_objects(client, args.bucket, args.prefix)}
        local_keys = {f"{args.prefix.rstrip('/')}/{rel_key}" for _, rel_key, _ in objects}
        result = {
            "missing_remote": sorted(local_keys - remote_keys),
            "extra_remote": sorted(remote_keys - local_keys),
        }

    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
