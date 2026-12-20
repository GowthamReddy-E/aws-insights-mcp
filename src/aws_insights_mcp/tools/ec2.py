"""EC2: instances and security groups."""

from __future__ import annotations

from mcp.server.mcpserver import Context

from aws_insights_mcp.tools._common import Registrar, aws, clamp, page, run, tags_dict

_WORLD = {"0.0.0.0/0", "::/0"}


def _instance(i: dict) -> dict:
    tags = tags_dict(i.get("Tags"))
    return {
        "instance_id": i["InstanceId"],
        "name": tags.get("Name"),
        "state": i.get("State", {}).get("Name"),
        "type": i.get("InstanceType"),
        "az": i.get("Placement", {}).get("AvailabilityZone"),
        "private_ip": i.get("PrivateIpAddress"),
        "public_ip": i.get("PublicIpAddress"),
        "launch_time": i.get("LaunchTime"),
        "image_id": i.get("ImageId"),
        "platform": i.get("PlatformDetails"),
        "vpc_id": i.get("VpcId"),
        "subnet_id": i.get("SubnetId"),
        "state_reason": i.get("StateTransitionReason") or None,
    }


def _rules(perms: list[dict]) -> list[dict]:
    out = []
    for p in perms:
        proto = p.get("IpProtocol")
        ports = ("all" if proto == "-1" else
                 str(p.get("FromPort")) if p.get("FromPort") == p.get("ToPort") else
                 f"{p.get('FromPort')}-{p.get('ToPort')}")
        sources = ([r["CidrIp"] for r in p.get("IpRanges", [])]
                   + [r["CidrIpv6"] for r in p.get("Ipv6Ranges", [])]
                   + [g["GroupId"] for g in p.get("UserIdGroupPairs", [])]
                   + [x["PrefixListId"] for x in p.get("PrefixListIds", [])])
        out.append({"protocol": "all" if proto == "-1" else proto, "ports": ports,
                    "sources": sources, "open_to_world": bool(_WORLD & set(sources)) or None})
    return out


def register(t: Registrar) -> None:
    @t.read
    async def ec2_list_instances(
        ctx: Context, state: str = "", name: str = "", tag: str = "",
        instance_ids: list[str] | None = None, region: str = "", limit: int = 50,
        next_token: str = "",
    ) -> dict:
        """List EC2 instances. Filters: `state` (running, stopped, ...), `name` (Name tag,
        `*` wildcards allowed), `tag` as 'Key=Value', or explicit `instance_ids`."""
        filters = []
        if state:
            filters.append({"Name": "instance-state-name", "Values": [state]})
        if name:
            filters.append({"Name": "tag:Name", "Values": [name]})
        if tag:
            key, _, value = tag.partition("=")
            filters.append({"Name": f"tag:{key.strip()}", "Values": [value.strip() or "*"]})

        def work() -> dict:
            kw: dict = {"Filters": filters}
            if instance_ids:
                kw["InstanceIds"] = instance_ids
            else:
                kw["MaxResults"] = clamp(limit, 1000, 5)
                if next_token:
                    kw["NextToken"] = next_token
            r = aws(ctx).client("ec2", region).describe_instances(**kw)
            items = [_instance(i) for res in r["Reservations"] for i in res["Instances"]]
            return page(items, r.get("NextToken"))

        return await run(work)

    @t.read
    async def ec2_get_instance(ctx: Context, instance_id: str, region: str = "") -> dict:
        """One EC2 instance in detail: state, network, security groups, IAM role, volumes,
        tags and the latest status checks."""

        def work() -> dict:
            ec2 = aws(ctx).client("ec2", region)
            res = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"]
            i = res[0]["Instances"][0]
            status = ec2.describe_instance_status(InstanceIds=[instance_id],
                                                  IncludeAllInstances=True)["InstanceStatuses"]
            st = status[0] if status else {}
            return {
                **_instance(i),
                "key_name": i.get("KeyName"),
                "iam_instance_profile": i.get("IamInstanceProfile", {}).get("Arn"),
                "security_groups": [{"id": g["GroupId"], "name": g["GroupName"]}
                                    for g in i.get("SecurityGroups", [])],
                "volumes": [{"device": b["DeviceName"], "volume_id": b["Ebs"]["VolumeId"]}
                            for b in i.get("BlockDeviceMappings", []) if "Ebs" in b],
                "architecture": i.get("Architecture"),
                "monitoring": i.get("Monitoring", {}).get("State"),
                "system_status": st.get("SystemStatus", {}).get("Status"),
                "instance_status": st.get("InstanceStatus", {}).get("Status"),
                "scheduled_events": [{"code": e.get("Code"), "not_before": e.get("NotBefore"),
                                      "description": e.get("Description")}
                                     for e in st.get("Events", [])],
                "tags": tags_dict(i.get("Tags")),
            }

        return await run(work)

    @t.read
    async def ec2_list_security_groups(
        ctx: Context, vpc_id: str = "", name: str = "", group_ids: list[str] | None = None,
        open_to_world_only: bool = False, region: str = "", limit: int = 50,
        next_token: str = "",
    ) -> dict:
        """List security groups with inbound rules summarized (protocol, ports, sources).
        Rules open to 0.0.0.0/0 or ::/0 are flagged; `open_to_world_only` keeps only groups
        that have one."""
        filters = []
        if vpc_id:
            filters.append({"Name": "vpc-id", "Values": [vpc_id]})
        if name:
            filters.append({"Name": "group-name", "Values": [name]})

        def work() -> dict:
            kw: dict = {"Filters": filters}
            if group_ids:
                kw["GroupIds"] = group_ids
            else:
                kw["MaxResults"] = clamp(limit, 1000, 5)
                if next_token:
                    kw["NextToken"] = next_token
            r = aws(ctx).client("ec2", region).describe_security_groups(**kw)
            items = []
            for g in r["SecurityGroups"]:
                inbound = _rules(g.get("IpPermissions", []))
                if open_to_world_only and not any(x["open_to_world"] for x in inbound):
                    continue
                items.append({"group_id": g["GroupId"], "name": g["GroupName"],
                              "vpc_id": g.get("VpcId"), "description": g.get("Description"),
                              "inbound": inbound,
                              "outbound_rules": len(g.get("IpPermissionsEgress", []))})
            return page(items, r.get("NextToken"))

        return await run(work)
