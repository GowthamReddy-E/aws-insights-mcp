"""S3: buckets, object listings, (size-capped, text-only) object reads and presigned download
links; uploads, upload links and deletes in write mode."""

from __future__ import annotations

from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsError
from aws_insights_mcp.tools._common import Registrar, aws, clamp, page, run

MAX_OBJECT_BYTES = 200_000
MAX_PUT_BYTES = 1_000_000
MAX_URL_SECONDS = 12 * 3600  # links signed with temporary credentials expire with them anyway
_TEXT_TYPES = ("text/", "application/json", "application/xml", "application/yaml",
               "application/x-yaml", "application/javascript", "application/x-ndjson",
               "application/csv")


def _bucket_region(ctx: Context, bucket: str) -> str:
    """The bucket's region, checked against the allow-list."""
    loc = aws(ctx).global_client("s3").get_bucket_location(Bucket=bucket)
    region = loc.get("LocationConstraint") or "us-east-1"  # None means us-east-1
    region = "eu-west-1" if region == "EU" else region  # legacy value
    return aws(ctx).resolve_region(region)


def _is_text(content_type: str, data: bytes) -> bool:
    if b"\x00" in data[:8000]:
        return False
    if content_type.startswith(_TEXT_TYPES):
        return True
    try:
        data[:8000].decode("utf-8")
    except UnicodeDecodeError as e:
        return e.start >= 7996  # only a multi-byte char cut at the sample edge
    return True


def register(t: Registrar) -> None:
    @t.read
    async def s3_list_buckets(ctx: Context, contains: str = "", limit: int = 200) -> dict:
        """List S3 buckets in the account (name, creation date, region).
        `contains` filters by a substring of the name."""

        def work() -> dict:
            s3 = aws(ctx).global_client("s3")
            buckets = s3.list_buckets().get("Buckets", [])
            names = [b for b in buckets if contains.lower() in b["Name"].lower()]
            n = clamp(limit, 1000)
            items = [{"name": b["Name"], "created": b.get("CreationDate"),
                      "region": b.get("BucketRegion")} for b in names[:n]]
            return page(items, None, total=len(names), truncated=len(names) > n or None)

        return await run(work)

    @t.read
    async def s3_list_objects(
        ctx: Context, bucket: str, prefix: str = "", delimiter: str = "/", limit: int = 100,
        next_token: str = "",
    ) -> dict:
        """List objects under `prefix`. With the default `delimiter` '/', sub-folders come back
        as `folders` (like `ls`); pass delimiter='' for a flat recursive listing."""

        def work() -> dict:
            region = _bucket_region(ctx, bucket)
            kw: dict = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": clamp(limit, 1000)}
            if delimiter:
                kw["Delimiter"] = delimiter
            if next_token:
                kw["ContinuationToken"] = next_token
            r = aws(ctx).client("s3", region).list_objects_v2(**kw)
            items = [{"key": o["Key"], "size": o.get("Size"),
                      "last_modified": o.get("LastModified"),
                      "storage_class": o.get("StorageClass")} for o in r.get("Contents", [])]
            return page(items, r.get("NextContinuationToken"),
                        folders=[p["Prefix"] for p in r.get("CommonPrefixes", [])])

        return await run(work)

    @t.read
    async def s3_get_object(ctx: Context, bucket: str, key: str,
                            max_bytes: int = 50_000) -> dict:
        """Read the start of a text object (logs, JSON, CSV, config). Reads at most
        `max_bytes` (cap 200000); binary objects return metadata only."""

        def work() -> dict:
            region = _bucket_region(ctx, bucket)
            s3 = aws(ctx).client("s3", region)
            n = clamp(max_bytes, MAX_OBJECT_BYTES, 1)
            r = s3.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{n - 1}")
            data = r["Body"].read(n)
            total = int(r.get("ContentRange", "/").rsplit("/", 1)[-1] or r.get("ContentLength", 0))
            ctype = r.get("ContentType", "")
            meta = {"bucket": bucket, "key": key, "size": total, "content_type": ctype,
                    "last_modified": r.get("LastModified"), "etag": r.get("ETag", "").strip('"')}
            if not _is_text(ctype, data):
                return {**meta, "binary": True,
                        "note": "Binary object: content not returned."}
            return {**meta, "content": data.decode("utf-8", errors="replace"),
                    "truncated": total > len(data) or None}

        try:
            return await run(work)
        except AwsError as e:
            if "InvalidRange" in str(e):  # empty object
                return {"bucket": bucket, "key": key, "size": 0, "content": ""}
            raise

    @t.read
    async def s3_get_presigned_url(ctx: Context, bucket: str, key: str,
                                   expires_in: int = 3600) -> dict:
        """A presigned HTTPS link that downloads one object without AWS credentials. Anyone
        with the link can read the object until it expires (`expires_in` seconds, max 12 h;
        sooner if the server's own credentials are temporary)."""
        seconds = clamp(expires_in, MAX_URL_SECONDS, 60)

        def work() -> dict:
            s3 = aws(ctx).client("s3", _bucket_region(ctx, bucket))
            head = s3.head_object(Bucket=bucket, Key=key)
            url = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key},
                                            ExpiresIn=seconds)
            return {"bucket": bucket, "key": key, "size": head.get("ContentLength"),
                    "url": url, "expires_in": seconds}

        return await run(work)

    @t.write
    async def s3_put_object(ctx: Context, bucket: str, key: str, content: str,
                            content_type: str = "text/plain; charset=utf-8") -> dict:
        """Write a text object (max 1 MB UTF-8), replacing any object with the same key. For
        bigger or binary files use s3_get_upload_url."""
        body = content.encode("utf-8")
        if len(body) > MAX_PUT_BYTES:
            raise AwsError(f"Content is {len(body)} bytes; the limit is {MAX_PUT_BYTES}. "
                           "Use s3_get_upload_url for bigger files.")

        def work() -> dict:
            s3 = aws(ctx).client("s3", _bucket_region(ctx, bucket))
            r = s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType=content_type)
            return {"bucket": bucket, "key": key, "size": len(body),
                    "etag": r.get("ETag", "").strip('"'), "version_id": r.get("VersionId")}

        return await run(work)

    @t.write
    async def s3_get_upload_url(ctx: Context, bucket: str, key: str, expires_in: int = 900,
                                content_type: str = "") -> dict:
        """A presigned HTTPS PUT link to upload one object (any size up to 5 GB) without AWS
        credentials, e.g. `curl -T file '<url>'`. Anyone with the link can write that key until
        it expires (`expires_in` seconds, max 12 h). With `content_type`, the upload must send
        the same Content-Type header."""
        seconds = clamp(expires_in, MAX_URL_SECONDS, 60)

        def work() -> dict:
            s3 = aws(ctx).client("s3", _bucket_region(ctx, bucket))
            params = {"Bucket": bucket, "Key": key}
            if content_type:
                params["ContentType"] = content_type
            url = s3.generate_presigned_url("put_object", Params=params, ExpiresIn=seconds)
            headers = {"Content-Type": content_type} if content_type else None
            return {"bucket": bucket, "key": key, "method": "PUT", "url": url,
                    "required_headers": headers, "expires_in": seconds}

        return await run(work)

    @t.destructive
    async def s3_delete_object(ctx: Context, bucket: str, key: str,
                               version_id: str = "") -> dict:
        """Delete one object. Without versioning this is PERMANENT; with versioning it adds a
        delete marker (pass `version_id` to delete a specific version for good). Confirm the
        bucket and key with the user first."""
        if not key:
            raise AwsError("Pass the exact object key (one object per call; prefixes are not "
                           "deleted).")

        def work() -> dict:
            s3 = aws(ctx).client("s3", _bucket_region(ctx, bucket))
            kw = {"Bucket": bucket, "Key": key}
            if version_id:
                kw["VersionId"] = version_id
            r = s3.delete_object(**kw)
            return {"bucket": bucket, "key": key, "deleted": True,
                    "version_id": r.get("VersionId"), "delete_marker": r.get("DeleteMarker")}

        return await run(work)
