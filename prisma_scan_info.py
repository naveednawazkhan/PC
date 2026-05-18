#!/usr/bin/env python3
"""
Paginate through Prisma Cloud /v2/resource/scan_info API and save results.

Usage:
    export PRISMA_AUTH_TOKEN="<x-redlock-auth JWT>"
    python3 prisma_scan_info.py [--output results.json] [--filters-file: filters.json]

    Example:
    python3 prisma_scan_info.py --output results.json --filters-file prisma_filters.json

The /v2/resource/scan_info endpoint returns a full breakdown of passed/failed
statistics and associated policies for resources. This script:
  * follows data.nextPageToken to the end,
  * collects all resource scan info rows,
  * supports custom filters via JSON file or CLI args,
  * handles rate limits and transient errors with exponential backoff.

Note: The V2 endpoint does NOT support offset, sortBy, fields, or detailed params.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any

import requests

DEFAULT_URL = "https://api4.prismacloud.io/v2/resource/scan_info"
DEFAULT_LIMIT = 10000  # Max supported by the API


def build_headers(auth_token: str) -> dict[str, str]:
    return {
        "accept": "application/json",
        "accept-language": "en-US,en;q=0.9",
        "content-type": "application/json",
        "origin": "https://app4.prismacloud.io",
        "referer": "https://app4.prismacloud.io/",
        "user-agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36"
        ),
        "x-redlock-auth": auth_token,
    }


def build_payload(
    limit: int,
    page_token: str,
    filters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Build request payload for /v2/resource/scan_info.

    Note: offset, sortBy, fields, and detailed are NOT supported by V2.
    """
    payload: dict[str, Any] = {
        "limit": limit,
    }

    if filters:
        payload["filters"] = filters

    if page_token:
        payload["pageToken"] = page_token

    return payload


def _extract_rows(data: Any) -> list[dict[str, Any]]:
    """
    Extract resource scan info rows from response.
    V2 endpoint typically nests data under 'data' or 'items' key.
    """
    if not isinstance(data, dict):
        return []

    # Check nested data key first (common in V2 endpoints)
    nested = data.get("data")
    if isinstance(nested, dict):
        # Data might be under items/resources within nested data
        for key in ("items", "resources", "results"):
            v = nested.get(key)
            if isinstance(v, list):
                return v
        # Or the nested data itself might be the list container
        if "items" not in nested and "resources" not in nested:
            # Look for list values in nested dict
            for v in nested.values():
                if isinstance(v, list) and v:
                    return v

    # Fallback to top-level keys
    for key in ("items", "resources", "data", "results"):
        v = data.get(key)
        if isinstance(v, list):
            return v

    return []


def _extract_next_token(data: Any) -> str:
    """
    Extract nextPageToken from response.
    V2 endpoint returns it as data.nextPageToken.
    """
    if not isinstance(data, dict):
        return ""

    # Check nested data.nextPageToken first (V2 pattern)
    nested = data.get("data")
    if isinstance(nested, dict):
        token = nested.get("nextPageToken")
        if token:
            return str(token)

    # Fallback to top-level nextPageToken
    token = data.get("nextPageToken")
    if token:
        return str(token)

    return ""


def _extract_metadata(data: Any) -> dict[str, Any]:
    """Extract any top-level metadata/summary information."""
    if not isinstance(data, dict):
        return {}

    metadata = {}

    # Common metadata fields
    for key in ("totalRows", "totalItems", "totalResources", "total"):
        if key in data:
            metadata[key] = data[key]

    # Check nested data for metadata
    nested = data.get("data")
    if isinstance(nested, dict):
        for key in ("totalRows", "totalItems", "totalResources", "total"):
            if key in nested and key not in metadata:
                metadata[key] = nested[key]

    return metadata


def paginate(
    url: str,
    auth_token: str,
    limit: int,
    filters: list[dict[str, Any]] | None,
    timeout: int,
    max_retries: int,
    sleep_between: float,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Paginate through all results using pageToken.

    Returns:
        (all_rows, metadata): Combined results and any metadata from first page
    """
    headers = build_headers(auth_token)
    session = requests.Session()
    all_rows: list[dict[str, Any]] = []
    metadata: dict[str, Any] = {}
    page_token = ""
    page_idx = 0

    while True:
        page_idx += 1
        payload = build_payload(limit, page_token, filters)

        attempt = 0
        while True:
            attempt += 1
            try:
                resp = session.post(url, headers=headers, json=payload, timeout=timeout)
            except requests.RequestException as exc:
                if attempt > max_retries:
                    raise
                wait = 2 ** attempt
                print(
                    f"[page {page_idx}] request error: {exc} "
                    f"(retry {attempt}/{max_retries} in {wait}s)",
                    file=sys.stderr,
                )
                time.sleep(wait)
                continue

            # Retry on transient errors
            if resp.status_code in (429, 502, 503, 504) and attempt <= max_retries:
                wait = 2 ** attempt
                print(
                    f"[page {page_idx}] HTTP {resp.status_code}, "
                    f"retry {attempt}/{max_retries} in {wait}s",
                    file=sys.stderr,
                )
                time.sleep(wait)
                continue

            if resp.status_code != 200:
                print(
                    f"[page {page_idx}] HTTP {resp.status_code}: {resp.text[:500]}",
                    file=sys.stderr,
                )
                resp.raise_for_status()
            break

        try:
            data = resp.json()
        except json.JSONDecodeError:
            print(f"[page {page_idx}] invalid JSON: {resp.text[:500]}", file=sys.stderr)
            raise

        rows = _extract_rows(data)
        all_rows.extend(rows)

        # Capture metadata from first page
        if page_idx == 1:
            metadata = _extract_metadata(data)

        next_token = _extract_next_token(data)

        print(
            f"[page {page_idx}] fetched {len(rows)} rows "
            f"(total_rows={len(all_rows)}) "
            f"nextPageToken={'yes' if next_token else 'no'}",
            file=sys.stderr,
        )

        if not next_token:
            break
        page_token = next_token

        if sleep_between > 0:
            time.sleep(sleep_between)

    return all_rows, metadata


def load_filters_from_file(path: str) -> list[dict[str, Any]]:
    """Load filters from JSON file."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)

    # Support both direct list or nested under 'filters' key
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and "filters" in data:
        return data["filters"]

    raise ValueError(
        f"Invalid filters file format. Expected list or {{'filters': [...]}}. "
        f"Got: {type(data)}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--url",
        default=DEFAULT_URL,
        help="Prisma Cloud /v2/resource/scan_info endpoint",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help="page size (max 10000, default 10000)",
    )
    parser.add_argument(
        "--output",
        "-o",
        default="scan_info.json",
        help="output JSON file",
    )
    parser.add_argument(
        "--auth-token",
        default=os.environ.get("PRISMA_AUTH_TOKEN", ""),
        help="x-redlock-auth JWT (or set PRISMA_AUTH_TOKEN env var)",
    )
    parser.add_argument(
        "--filters-file",
        help="path to JSON file containing filters array",
    )
    parser.add_argument(
        "--filters-json",
        help="filters as inline JSON string (e.g., '[{\"name\":\"...\",\"value\":\"...\"}]')",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="per-request timeout seconds (default 120, V2 can be slow)",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=5,
        help="retries on transient errors",
    )
    parser.add_argument(
        "--sleep-between",
        type=float,
        default=0.5,
        help="seconds to sleep between pages (default 0.5 to avoid rate limits)",
    )
    args = parser.parse_args()

    if not args.auth_token:
        print(
            "ERROR: x-redlock-auth token missing. "
            "Pass --auth-token or set PRISMA_AUTH_TOKEN env var.",
            file=sys.stderr,
        )
        return 2

    # Validate limit
    if args.limit > 10000:
        print(
            f"WARNING: limit {args.limit} exceeds maximum 10000. Using 10000.",
            file=sys.stderr,
        )
        args.limit = 10000

    # Load filters
    filters: list[dict[str, Any]] | None = None
    if args.filters_file and args.filters_json:
        print(
            "ERROR: Cannot specify both --filters-file and --filters-json",
            file=sys.stderr,
        )
        return 2

    if args.filters_file:
        try:
            filters = load_filters_from_file(args.filters_file)
            print(f"Loaded {len(filters)} filters from {args.filters_file}", file=sys.stderr)
        except (FileNotFoundError, json.JSONDecodeError, ValueError) as exc:
            print(f"ERROR loading filters file: {exc}", file=sys.stderr)
            return 2
    elif args.filters_json:
        try:
            filters = json.loads(args.filters_json)
            if not isinstance(filters, list):
                raise ValueError("filters must be a JSON array")
            print(f"Loaded {len(filters)} filters from inline JSON", file=sys.stderr)
        except (json.JSONDecodeError, ValueError) as exc:
            print(f"ERROR parsing filters JSON: {exc}", file=sys.stderr)
            return 2

    rows, metadata = paginate(
        url=args.url,
        auth_token=args.auth_token,
        limit=args.limit,
        filters=filters,
        timeout=args.timeout,
        max_retries=args.max_retries,
        sleep_between=args.sleep_between,
    )

    output_data = {
        "metadata": metadata,
        "items": rows,
        "totalFetched": len(rows),
    }

    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(output_data, fh, indent=2)

    print("=" * 60)
    if metadata:
        print("METADATA:")
        for key, val in metadata.items():
            print(f"  {key}: {val}")
    print(f"Total rows fetched: {len(rows)}")
    print("=" * 60)
    print(f"Wrote {len(rows)} rows to {args.output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
