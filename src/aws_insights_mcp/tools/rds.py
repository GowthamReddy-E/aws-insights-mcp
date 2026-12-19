"""RDS / Aurora: instances, clusters and recent events."""

from __future__ import annotations

import datetime as dt

from mcp.server.mcpserver import Context

from aws_insights_mcp.tools._common import Registrar, aws, clamp, now, page, run


def _instance(d: dict) -> dict:
    ep = d.get("Endpoint") or {}
    return {
        "id": d["DBInstanceIdentifier"], "engine": d.get("Engine"),
        "version": d.get("EngineVersion"), "class": d.get("DBInstanceClass"),
        "status": d.get("DBInstanceStatus"), "multi_az": d.get("MultiAZ"),
        "storage_gb": d.get("AllocatedStorage"), "storage_type": d.get("StorageType"),
        "endpoint": f"{ep['Address']}:{ep.get('Port')}" if ep.get("Address") else None,
        "az": d.get("AvailabilityZone"), "cluster": d.get("DBClusterIdentifier"),
        "public": d.get("PubliclyAccessible") or None,
    }


def recent_events(rds, source_type: str, source_id: str, hours: int = 24) -> list[dict]:
    r = rds.describe_events(SourceType=source_type, SourceIdentifier=source_id,
                            StartTime=now() - dt.timedelta(hours=hours), EndTime=now(),
                            MaxRecords=100)
    return [{"time": e.get("Date"), "message": e.get("Message"),
             "categories": e.get("EventCategories")} for e in r.get("Events", [])][-20:]


def register(t: Registrar) -> None:
    @t.read
    async def rds_list_instances(ctx: Context, region: str = "", limit: int = 50,
                                 next_token: str = "") -> dict:
        """List RDS DB instances (engine, class, status, Multi-AZ, storage, endpoint)."""

        def work() -> dict:
            kw: dict = {"MaxRecords": clamp(limit, 100, 20)}
            if next_token:
                kw["Marker"] = next_token
            r = aws(ctx).client("rds", region).describe_db_instances(**kw)
            return page([_instance(d) for d in r.get("DBInstances", [])], r.get("Marker"))

        return await run(work)

    @t.read
    async def rds_get_instance(ctx: Context, db_instance_id: str, region: str = "") -> dict:
        """One RDS instance: configuration, backups, maintenance, pending changes, encryption,
        Performance Insights, and the last 24 h of RDS events (failovers, reboots, storage
        warnings)."""

        def work() -> dict:
            rds = aws(ctx).client("rds", region)
            d = rds.describe_db_instances(DBInstanceIdentifier=db_instance_id)["DBInstances"][0]
            return {
                **_instance(d), "created": d.get("InstanceCreateTime"),
                "max_storage_gb": d.get("MaxAllocatedStorage"), "iops": d.get("Iops"),
                "encrypted": d.get("StorageEncrypted"),
                "backup_retention_days": d.get("BackupRetentionPeriod"),
                "latest_restorable": d.get("LatestRestorableTime"),
                "maintenance_window": d.get("PreferredMaintenanceWindow"),
                "backup_window": d.get("PreferredBackupWindow"),
                "pending_changes": d.get("PendingModifiedValues"),
                "parameter_groups": [p["DBParameterGroupName"]
                                     for p in d.get("DBParameterGroups", [])],
                "security_groups": [g["VpcSecurityGroupId"]
                                    for g in d.get("VpcSecurityGroups", [])],
                "performance_insights": d.get("PerformanceInsightsEnabled"),
                "deletion_protection": d.get("DeletionProtection"),
                "ca_cert": d.get("CACertificateIdentifier"),
                "replicas": d.get("ReadReplicaDBInstanceIdentifiers"),
                "replica_of": d.get("ReadReplicaSourceDBInstanceIdentifier"),
                "events_24h": recent_events(rds, "db-instance", db_instance_id),
            }

        return await run(work)

    @t.read
    async def rds_list_clusters(ctx: Context, region: str = "", limit: int = 50,
                                next_token: str = "") -> dict:
        """List Aurora / Multi-AZ DB clusters with their writer and reader members."""

        def work() -> dict:
            kw: dict = {"MaxRecords": clamp(limit, 100, 20)}
            if next_token:
                kw["Marker"] = next_token
            r = aws(ctx).client("rds", region).describe_db_clusters(**kw)
            items = [{
                "id": c["DBClusterIdentifier"], "engine": c.get("Engine"),
                "version": c.get("EngineVersion"), "status": c.get("Status"),
                "endpoint": c.get("Endpoint"), "reader_endpoint": c.get("ReaderEndpoint"),
                "multi_az": c.get("MultiAZ"),
                "writer": next((m["DBInstanceIdentifier"] for m in c.get("DBClusterMembers", [])
                                if m.get("IsClusterWriter")), None),
                "readers": [m["DBInstanceIdentifier"] for m in c.get("DBClusterMembers", [])
                            if not m.get("IsClusterWriter")],
                "serverless": c.get("ServerlessV2ScalingConfiguration"),
            } for c in r.get("DBClusters", [])]
            return page(items, r.get("Marker"))

        return await run(work)
