"""EC2: instances and security groups; launch / start / stop / reboot / terminate in write mode."""

from __future__ import annotations

import re

from botocore.exceptions import ClientError
from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsError
from aws_insights_mcp.tools._common import Registrar, aws, clamp, page, run, tags_dict

_WORLD = {"0.0.0.0/0", "::/0"}
_INSTANCE_ID_RX = re.compile(r"^i-[0-9a-f]{8,17}$")
MAX_INSTANCES_PER_CALL = 20
MAX_LAUNCH_COUNT = 10
CREATED_BY_TAG = {"Key": "created-by", "Value": "aws-insights-mcp"}
# Latest Amazon Linux 2023 image, by architecture (found with DescribeImages, owner amazon).
_AL2023_NAME = "al2023-ami-2023*-kernel-*-{arch}"


def _instance_ids(ids: list[str]) -> list[str]:
    """Validate instance IDs for a state change; refuse empty, malformed or too many."""
    ids = [i.strip() for i in ids or [] if i.strip()]
    if not ids:
        raise AwsError("Pass at least one instance ID (i-...).")
    bad = [i for i in ids if not _INSTANCE_ID_RX.match(i)]
    if bad:
        raise AwsError(f"Not EC2 instance IDs: {', '.join(bad)} (expected i-0123456789abcdef0).")
    if len(ids) > MAX_INSTANCES_PER_CALL:
        raise AwsError(f"At most {MAX_INSTANCES_PER_CALL} instances per call ({len(ids)} given).")
    return list(dict.fromkeys(ids))


def _transitions(changes: list[dict]) -> list[dict]:
    return [{"instance_id": c["InstanceId"], "previous_state": c["PreviousState"]["Name"],
             "current_state": c["CurrentState"]["Name"]} for c in changes]


def _latest_al2023(ec2, instance_type: str) -> dict:
    types = ec2.describe_instance_types(InstanceTypes=[instance_type])["InstanceTypes"]
    archs = types[0]["ProcessorInfo"]["SupportedArchitectures"] if types else ["x86_64"]
    arch = "x86_64" if "x86_64" in archs else "arm64"
    images = ec2.describe_images(Owners=["amazon"], Filters=[
        {"Name": "name", "Values": [_AL2023_NAME.format(arch=arch)]},
        {"Name": "state", "Values": ["available"]},
    ])["Images"]
    if not images:
        raise AwsError(f"No Amazon Linux 2023 image found for {arch}; pass `image_id`.")
    return max(images, key=lambda i: i["CreationDate"])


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

    # ---- write mode ------------------------------------------------------------------------

    @t.write
    async def ec2_run_instance(
        ctx: Context, name: str, instance_type: str = "t3.micro", image_id: str = "",
        subnet_id: str = "", security_group_ids: list[str] | None = None, key_name: str = "",
        volume_size_gb: int = 0, count: int = 1, dry_run: bool = False, region: str = "",
    ) -> dict:
        """Launch EC2 instance(s); this starts billing. Defaults: latest Amazon Linux 2023 for
        the type's architecture, the default VPC/subnet and security group, no SSH key, IMDSv2
        required. Tags: Name=`name` and created-by=aws-insights-mcp (instance and volumes).
        `dry_run` checks permissions and parameters without launching. Up to 10 at once."""
        if not name.strip():
            raise AwsError("Pass a `name` (the Name tag) for the new instance.")
        if not 1 <= count <= MAX_LAUNCH_COUNT:
            raise AwsError(f"`count` must be between 1 and {MAX_LAUNCH_COUNT}.")
        if volume_size_gb and not 1 <= volume_size_gb <= 16384:
            raise AwsError("`volume_size_gb` must be between 1 and 16384.")

        def work() -> dict:
            ec2 = aws(ctx).client("ec2", region)
            image = ({"ImageId": image_id} if image_id
                     else _latest_al2023(ec2, instance_type))
            tags = [{"Key": "Name", "Value": name.strip()}, CREATED_BY_TAG]
            kw: dict = {
                "ImageId": image["ImageId"], "InstanceType": instance_type,
                "MinCount": count, "MaxCount": count, "DryRun": dry_run,
                "MetadataOptions": {"HttpTokens": "required", "HttpEndpoint": "enabled"},
                "TagSpecifications": [{"ResourceType": "instance", "Tags": tags},
                                      {"ResourceType": "volume", "Tags": tags}],
            }
            if subnet_id:
                kw["SubnetId"] = subnet_id
            if security_group_ids:
                kw["SecurityGroupIds"] = security_group_ids
            if key_name:
                kw["KeyName"] = key_name
            if volume_size_gb:
                root = (ec2.describe_images(ImageIds=[image["ImageId"]])["Images"][0]
                        .get("RootDeviceName", "/dev/xvda"))
                kw["BlockDeviceMappings"] = [{"DeviceName": root, "Ebs": {
                    "VolumeSize": volume_size_gb, "VolumeType": "gp3",
                    "DeleteOnTermination": True}}]
            plan = {"image_id": image["ImageId"], "image_name": image.get("Name"),
                    "instance_type": instance_type, "count": count}
            try:
                r = ec2.run_instances(**kw)
            except ClientError as e:
                if dry_run and e.response.get("Error", {}).get("Code") == "DryRunOperation":
                    return {"dry_run": True, "would_succeed": True, **plan}
                raise
            return {**plan, "instances": [_instance(i) for i in r["Instances"]],
                    "note": "Billing has started. Stop or terminate the instance when done."}

        return await run(work)

    @t.write
    async def ec2_start_instance(ctx: Context, instance_ids: list[str],
                                 region: str = "") -> dict:
        """Start stopped EC2 instances (up to 20). Returns each one's state change."""
        ids = _instance_ids(instance_ids)

        def work() -> dict:
            r = aws(ctx).client("ec2", region).start_instances(InstanceIds=ids)
            return {"changes": _transitions(r["StartingInstances"])}

        return await run(work)

    @t.write
    async def ec2_stop_instance(ctx: Context, instance_ids: list[str], force: bool = False,
                                region: str = "") -> dict:
        """Stop running EC2 instances (up to 20). Data on instance-store volumes is lost;
        EBS volumes are kept. `force` skips the OS shutdown (last resort)."""
        ids = _instance_ids(instance_ids)

        def work() -> dict:
            r = aws(ctx).client("ec2", region).stop_instances(InstanceIds=ids, Force=force)
            return {"changes": _transitions(r["StoppingInstances"])}

        return await run(work)

    @t.write
    async def ec2_reboot_instance(ctx: Context, instance_ids: list[str],
                                  region: str = "") -> dict:
        """Reboot EC2 instances (up to 20). The request is asynchronous; check the state with
        ec2_get_instance afterwards."""
        ids = _instance_ids(instance_ids)

        def work() -> dict:
            aws(ctx).client("ec2", region).reboot_instances(InstanceIds=ids)
            return {"rebooting": ids}

        return await run(work)

    @t.destructive
    async def ec2_terminate_instance(ctx: Context, instance_ids: list[str],
                                     region: str = "") -> dict:
        """Terminate EC2 instances (up to 20). PERMANENT: the instances and volumes marked
        delete-on-termination are deleted. Confirm the exact IDs with the user first."""
        ids = _instance_ids(instance_ids)

        def work() -> dict:
            r = aws(ctx).client("ec2", region).terminate_instances(InstanceIds=ids)
            return {"changes": _transitions(r["TerminatingInstances"])}

        return await run(work)
