"""Elastic Load Balancing (ALB / NLB / GWLB): load balancers, listeners, target health."""

from __future__ import annotations

from collections import Counter
from typing import Any

from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsError
from aws_insights_mcp.tools._common import Registrar, aws, clamp, page, run


def _lb(lb: dict) -> dict:
    return {"name": lb["LoadBalancerName"], "type": lb.get("Type"), "scheme": lb.get("Scheme"),
            "state": lb.get("State", {}).get("Code"), "dns": lb.get("DNSName"),
            "vpc_id": lb.get("VpcId"), "created": lb.get("CreatedTime"),
            "azs": [z["ZoneName"] for z in lb.get("AvailabilityZones", [])],
            "arn": lb["LoadBalancerArn"]}


def find_lb(elb: Any, name_or_arn: str) -> dict:
    kw = ({"LoadBalancerArns": [name_or_arn]} if name_or_arn.startswith("arn:")
          else {"Names": [name_or_arn]})
    lbs = elb.describe_load_balancers(**kw)["LoadBalancers"]
    if not lbs:
        raise AwsError(f"Load balancer '{name_or_arn}' not found.")
    return lbs[0]


def metric_dimension(lb_arn: str) -> str:
    """CloudWatch's LoadBalancer dimension: 'app/name/id' from the ARN."""
    return lb_arn.split(":loadbalancer/", 1)[-1]


def target_health(elb: Any, tg_arn: str) -> dict:
    th = elb.describe_target_health(TargetGroupArn=tg_arn)["TargetHealthDescriptions"]
    states = Counter(d["TargetHealth"]["State"] for d in th)
    targets = [{"id": d["Target"]["Id"], "port": d["Target"].get("Port"),
                "az": d["Target"].get("AvailabilityZone"), "state": d["TargetHealth"]["State"],
                "reason": d["TargetHealth"].get("Reason"),
                "description": d["TargetHealth"].get("Description")} for d in th]
    return {"states": dict(states), "targets": targets}


def register(t: Registrar) -> None:
    @t.read
    async def elb_list_load_balancers(ctx: Context, region: str = "", limit: int = 50,
                                      next_token: str = "") -> dict:
        """List application / network / gateway load balancers (type, scheme, state, DNS)."""

        def work() -> dict:
            kw: dict = {"PageSize": clamp(limit, 400)}
            if next_token:
                kw["Marker"] = next_token
            r = aws(ctx).client("elbv2", region).describe_load_balancers(**kw)
            return page([_lb(lb) for lb in r.get("LoadBalancers", [])], r.get("NextMarker"))

        return await run(work)

    @t.read
    async def elb_get_load_balancer(ctx: Context, name: str, region: str = "") -> dict:
        """One load balancer (name or ARN): listeners with their default actions, and each
        target group with health-check settings and target health counts."""

        def work() -> dict:
            elb = aws(ctx).client("elbv2", region)
            lb = find_lb(elb, name)
            arn = lb["LoadBalancerArn"]
            listeners = [{
                "port": li.get("Port"), "protocol": li.get("Protocol"),
                "certificates": len(li.get("Certificates", [])) or None,
                "ssl_policy": li.get("SslPolicy"),
                "default_actions": [{"type": a.get("Type"),
                                     "target_group": (a.get("TargetGroupArn") or "")
                                     .rsplit("/", 2)[-2] or None,
                                     "redirect": a.get("RedirectConfig"),
                                     "status_code": a.get("FixedResponseConfig", {})
                                     .get("StatusCode")}
                                    for a in li.get("DefaultActions", [])],
            } for li in elb.describe_listeners(LoadBalancerArn=arn)["Listeners"]]
            groups = []
            for tg in elb.describe_target_groups(LoadBalancerArn=arn)["TargetGroups"]:
                groups.append({
                    "name": tg["TargetGroupName"], "arn": tg["TargetGroupArn"],
                    "protocol": tg.get("Protocol"), "port": tg.get("Port"),
                    "target_type": tg.get("TargetType"),
                    "health_check": {"path": tg.get("HealthCheckPath"),
                                     "port": tg.get("HealthCheckPort"),
                                     "interval_s": tg.get("HealthCheckIntervalSeconds"),
                                     "healthy_threshold": tg.get("HealthyThresholdCount"),
                                     "unhealthy_threshold": tg.get("UnhealthyThresholdCount"),
                                     "matcher": tg.get("Matcher", {}).get("HttpCode")},
                    "target_states": target_health(elb, tg["TargetGroupArn"])["states"],
                })
            return {**_lb(lb), "listeners": listeners, "target_groups": groups,
                    "metric_dimension": metric_dimension(arn)}

        return await run(work)

    @t.read
    async def elb_get_target_health(ctx: Context, target_group: str,
                                    region: str = "") -> dict:
        """Health of every target in a target group (name or ARN), with the reason AWS gives
        for unhealthy ones (e.g. Target.ResponseCodeMismatch, Target.Timeout)."""

        def work() -> dict:
            elb = aws(ctx).client("elbv2", region)
            kw = ({"TargetGroupArns": [target_group]} if target_group.startswith("arn:")
                  else {"Names": [target_group]})
            tg = elb.describe_target_groups(**kw)["TargetGroups"][0]
            return {"target_group": tg["TargetGroupName"],
                    **target_health(elb, tg["TargetGroupArn"])}

        return await run(work)
