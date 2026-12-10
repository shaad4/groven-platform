#!/usr/bin/env python3
"""Plan Cloudflare routes, create origin bypasses, and generate Wrangler config."""

import argparse
from datetime import date
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.request

from common import ConfigurationError, domain_settings, hostname, required


def route_plan(values):
    domain, api, _ = domain_settings(values)
    worker = required(values, "CLOUDFLARE_WORKER_NAME")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", worker):
        raise ConfigurationError("Invalid CLOUDFLARE_WORKER_NAME")
    mode = required(values, "EDGE_MODE")
    if mode not in {"canary", "wildcard"}:
        raise ConfigurationError("EDGE_MODE must be canary or wildcard")
    canary = values.get("CANARY_HOSTNAME", "").strip()
    if mode == "canary":
        hostname(canary)
        if not canary.endswith("." + domain) or canary.count(".") != domain.count(".") + 1 or canary == api:
            raise ConfigurationError("CANARY_HOSTNAME must be a direct tenant subdomain, distinct from the API")
    positive_hosts = [canary] if mode == "canary" else [domain, "*." + domain]
    bypass_hosts = [domain, "*." + domain]
    if canary:
        hostname(canary)
        if not canary.endswith("." + domain) or canary == api:
            raise ConfigurationError("CANARY_HOSTNAME is outside the frontend domain")
        bypass_hosts.append(canary)
    prefixes = [p.strip() for p in values.get("LEGACY_ORIGIN_PREFIXES", "").split(",") if p.strip()]
    for prefix in prefixes:
        if not re.fullmatch(r"/[a-zA-Z0-9_-]+/", prefix):
            raise ConfigurationError("LEGACY_ORIGIN_PREFIXES must be comma-separated paths such as /api/,/ws/")
    bypasses = {api + "/*"}
    for host in bypass_hosts:
        bypasses.add(host + "/manifest.json*")
        for prefix in prefixes:
            bypasses.add(host + prefix + "*")
            # Exact bare paths have no query coverage: Cloudflare disallows query
            # parameters in patterns. Browser clients must use canonical /api/ URLs.
            bypasses.add(host + prefix.rstrip("/"))
    return {"domain": domain, "worker": worker, "mode": mode,
            "routes": [host + "/*" for host in positive_hosts],
            "bypasses": sorted(bypasses), "legacy_prefixes": prefixes,
            "fresh": values.get("FRESH_FRONTEND_DEPLOYMENT", "false").lower() == "true"}


def include_existing_canaries(plan, routes):
    """Exact-host routes outrank wildcard-host path exclusions; keep them safe."""
    bypasses = set(plan["bypasses"])
    for route in routes:
        pattern = route.get("pattern", "")
        if route.get("script") != plan["worker"] or "*" in pattern[:-2] or not pattern.endswith("/*"):
            continue
        host = pattern[:-2].removeprefix("https://").removeprefix("http://")
        if host.endswith("." + plan["domain"]):
            bypasses.add(host + "/manifest.json*")
            for prefix in plan["legacy_prefixes"]:
                bypasses.update({host + prefix + "*", host + prefix.rstrip("/")})
    return {**plan, "bypasses": sorted(bypasses)}


class Cloudflare:
    def __init__(self, values, opener=urllib.request.urlopen):
        zone = required(values, "CLOUDFLARE_ZONE_ID")
        if not re.fullmatch(r"[a-f0-9]{32}", zone):
            raise ConfigurationError("Invalid CLOUDFLARE_ZONE_ID")
        self.url = f"https://api.cloudflare.com/client/v4/zones/{zone}/workers/routes"
        self.token = required(values, "CLOUDFLARE_API_TOKEN")
        self.opener = opener

    def request(self, method, suffix="", payload=None):
        request = urllib.request.Request(
            self.url + suffix, method=method,
            data=None if payload is None else json.dumps(payload).encode(),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with self.opener(request, timeout=30) as response:
                result = json.load(response)
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"Cloudflare route API returned HTTP {error.code}") from None
        if not result.get("success"):
            raise RuntimeError("Cloudflare rejected the route request; inspect the account operation log")
        return result["result"]

    def routes(self):
        return self.request("GET")


def apply_bypasses(client, plan):
    existing = client.routes()
    if plan.get("fresh") and any(r.get("script") == plan["worker"] for r in existing):
        raise RuntimeError("Fresh deployment cannot replace an existing routed frontend; supply previous assets")
    plan = include_existing_canaries(plan, existing)
    by_pattern = {r["pattern"]: r for r in existing}
    if plan["mode"] == "canary":
        broad = {plan["domain"] + "/*", "*." + plan["domain"] + "/*"}
        if any(r.get("script") == plan["worker"] and r.get("pattern") in broad for r in existing):
            raise RuntimeError("This Worker already owns wildcard traffic; use a separate canary Worker name")
    for pattern in plan["routes"]:
        current = by_pattern.get(pattern)
        if current and current.get("script") not in {None, "", plan["worker"]}:
            raise RuntimeError(f"Frontend route already belongs to a different Worker: {pattern}")
    for pattern in plan["bypasses"]:
        current = by_pattern.get(pattern)
        if current and current.get("script") not in {None, "", plan["worker"]}:
            raise RuntimeError(f"Origin bypass conflicts with another Worker: {pattern}")
    for pattern in plan["bypasses"]:
        current = by_pattern.get(pattern)
        # The optional script field must be omitted, not assigned to the frontend.
        if not current:
            client.request("POST", payload={"pattern": pattern})
        elif current.get("script"):
            client.request("PUT", "/" + current["id"], {"pattern": pattern})
    verify_routes(client, plan, require_frontend=False)
    return plan


def verify_routes(client, plan, require_frontend=True):
    actual = client.routes()
    plan = include_existing_canaries(plan, actual)
    by_pattern = {r["pattern"]: r for r in actual}
    for pattern in plan["bypasses"]:
        if pattern not in by_pattern or by_pattern[pattern].get("script"):
            raise RuntimeError(f"Required origin bypass is missing or assigned to a Worker: {pattern}")
    if require_frontend:
        for pattern in plan["routes"]:
            if by_pattern.get(pattern, {}).get("script") != plan["worker"]:
                raise RuntimeError(f"Frontend route is not assigned to the expected Worker: {pattern}")


def wrangler_config(values, template, output):
    plan = route_plan(values)
    for key in ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_ZONE_ID"):
        if not re.fullmatch(r"[a-f0-9]{32}", required(values, key)):
            raise ConfigurationError(f"Invalid {key}")
    compatibility = required(values, "CLOUDFLARE_COMPATIBILITY_DATE")
    date.fromisoformat(compatibility)
    config = json.loads(Path(template).read_text())
    config.update(name=plan["worker"], account_id=values["CLOUDFLARE_ACCOUNT_ID"],
                  compatibility_date=compatibility,
                  routes=[{"pattern": p, "zone_id": values["CLOUDFLARE_ZONE_ID"]} for p in plan["routes"]])
    config["assets"]["directory"] = str((Path(template).resolve().parent / "dist").resolve())
    config.pop("$schema", None)
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2) + "\n")
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "render", "apply-bypasses", "verify"))
    parser.add_argument("--template", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    plan = route_plan(os.environ)
    if args.command == "plan":
        print(json.dumps(plan, indent=2))
    elif args.command == "render":
        if not args.template or not args.output:
            parser.error("render requires --template and --output")
        wrangler_config(os.environ, args.template, args.output)
    elif args.command == "apply-bypasses":
        apply_bypasses(Cloudflare(os.environ), plan)
        print("Required origin bypasses verified. Frontend routes have not been changed.")
    else:
        verify_routes(Cloudflare(os.environ), plan)
        print("Frontend routes and origin bypasses match the deployment plan.")


if __name__ == "__main__":
    try:
        main()
    except (ConfigurationError, RuntimeError, OSError, ValueError) as error:
        print(f"Edge deployment stopped: {error}", file=sys.stderr)
        sys.exit(1)
