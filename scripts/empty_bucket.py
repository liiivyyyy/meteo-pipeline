#!/usr/bin/env python3
"""Vacía un bucket S3, incluidas todas las versiones y delete markers."""

from __future__ import annotations

import argparse
import sys

import boto3


def empty_bucket(bucket: str, region: str | None = None) -> int:
    client = boto3.client("s3", region_name=region)
    paginator = client.get_paginator("list_object_versions")
    deleted = 0
    for page in paginator.paginate(Bucket=bucket):
        objects = [
            {"Key": item["Key"], "VersionId": item["VersionId"]}
            for item in page.get("Versions", [])
        ] + [
            {"Key": item["Key"], "VersionId": item["VersionId"]}
            for item in page.get("DeleteMarkers", [])
        ]
        for start in range(0, len(objects), 1000):
            chunk = objects[start : start + 1000]
            if not chunk:
                continue
            client.delete_objects(Bucket=bucket, Delete={"Objects": chunk, "Quiet": True})
            deleted += len(chunk)
    return deleted


def main() -> int:
    parser = argparse.ArgumentParser(description="Vacía un bucket S3 versionado")
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--region", default=None)
    args = parser.parse_args()
    deleted = empty_bucket(args.bucket, args.region)
    print(f"Objetos/versiones eliminados: {deleted}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR vaciando el bucket: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
