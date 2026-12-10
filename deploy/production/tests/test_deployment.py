import copy
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

from assets import preserve_assets
from common import ConfigurationError, deployment_config, image_reference, read_env
from edge import apply_bypasses, include_existing_canaries, route_plan, verify_routes, wrangler_config
from fetch_origin_assets import CHECK
from release import Release, deployment_lock
from transport import UNPACK, make_bundle


REVISION = "a" * 40
IMAGE = "registry.example.com/app@sha256:" + "b" * 64
PUBLIC = {
    "APP_DOMAIN": "example.com", "API_HOSTNAME": "api.example.com", "FRONTEND_URL": "https://example.com",
    "CLOUDFLARE_WORKER_NAME": "test-frontend", "EDGE_MODE": "canary", "CANARY_HOSTNAME": "tenant.example.com",
    "LEGACY_ORIGIN_PREFIXES": "/api/,/ws/", "CLOUDFLARE_ACCOUNT_ID": "1" * 32,
    "CLOUDFLARE_ZONE_ID": "2" * 32, "CLOUDFLARE_COMPATIBILITY_DATE": "2026-12-01",
}


class FakeCloudflare:
    def __init__(self, routes=()):
        self.items = copy.deepcopy(list(routes))
        self.calls = []

    def routes(self):
        return copy.deepcopy(self.items)

    def request(self, method, suffix="", payload=None):
        self.calls.append((method, suffix, payload))
        if method == "POST":
            self.items.append({"id": str(len(self.items) + 1), **payload})
        elif method == "PUT":
            self.items = [r for r in self.items if r["id"] != suffix[1:]]
            self.items.append({"id": suffix[1:], **payload})


class RouteTests(unittest.TestCase):
    def test_canary_gets_exact_host_exclusions_and_api_never_runs_worker(self):
        plan = route_plan(PUBLIC)
        self.assertEqual(plan["routes"], ["tenant.example.com/*"])
        self.assertIn("api.example.com/*", plan["bypasses"])
        self.assertIn("tenant.example.com/manifest.json*", plan["bypasses"])
        self.assertIn("tenant.example.com/ws/*", plan["bypasses"])
        self.assertTrue(all("?" not in p for p in plan["bypasses"]))

    def test_wildcard_only_matches_domain_and_subdomains(self):
        plan = route_plan({**PUBLIC, "EDGE_MODE": "wildcard"})
        self.assertEqual(plan["routes"], ["example.com/*", "*.example.com/*"])
        self.assertNotIn("*example.com/*", plan["routes"])

    def test_old_exact_canary_is_protected_after_global_cutover(self):
        plan = route_plan({**PUBLIC, "EDGE_MODE": "wildcard", "CANARY_HOSTNAME": ""})
        expanded = include_existing_canaries(plan, [{"pattern": "older.example.com/*", "script": "test-frontend"}])
        self.assertIn("older.example.com/manifest.json*", expanded["bypasses"])
        self.assertIn("older.example.com/api/*", expanded["bypasses"])

    def test_no_script_is_omitted_and_repeat_is_idempotent(self):
        client = FakeCloudflare()
        plan = route_plan(PUBLIC)
        apply_bypasses(client, plan)
        self.assertGreater(len(client.calls), 0)
        self.assertTrue(all(set(payload) == {"pattern"} for _, _, payload in client.calls))
        client.calls.clear()
        apply_bypasses(client, plan)
        self.assertEqual(client.calls, [])

    def test_conflict_fails_before_any_route_mutation(self):
        client = FakeCloudflare([{"id": "existing", "pattern": "api.example.com/*", "script": "another-app"}])
        with self.assertRaisesRegex(RuntimeError, "conflicts"):
            apply_bypasses(client, route_plan(PUBLIC))
        self.assertEqual(client.calls, [])

    def test_canary_cannot_remove_existing_wildcard_ownership(self):
        client = FakeCloudflare([{"id": "existing", "pattern": "*.example.com/*", "script": "test-frontend"}])
        with self.assertRaisesRegex(RuntimeError, "separate canary"):
            apply_bypasses(client, route_plan(PUBLIC))
        self.assertEqual(client.calls, [])

    def test_fresh_release_rejects_existing_worker_routes_before_mutation(self):
        client = FakeCloudflare([{"id": "existing", "pattern": "tenant.example.com/*", "script": "test-frontend"}])
        plan = route_plan({**PUBLIC, "FRESH_FRONTEND_DEPLOYMENT": "true"})
        with self.assertRaisesRegex(RuntimeError, "Fresh deployment"):
            apply_bypasses(client, plan)
        self.assertEqual(client.calls, [])

    def test_fresh_release_allows_first_route_setup(self):
        client = FakeCloudflare()
        plan = route_plan({**PUBLIC, "FRESH_FRONTEND_DEPLOYMENT": "true"})
        apply_bypasses(client, plan)
        verify_routes(client, plan, require_frontend=False)

    def test_postdeploy_verification_detects_lost_bypass(self):
        client = FakeCloudflare()
        plan = route_plan(PUBLIC)
        apply_bypasses(client, plan)
        client.items = [r for r in client.items if r["pattern"] != "api.example.com/*"]
        with self.assertRaisesRegex(RuntimeError, "bypass"):
            verify_routes(client, plan)

    def test_generated_config_has_no_worker_code_or_bypass_assignments(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = wrangler_config(PUBLIC, TOOLS.parents[1] / "frontend/wrangler.jsonc", Path(tmp) / "wrangler.json")
        self.assertNotIn("main", result)
        self.assertFalse(result["assets"]["run_worker_first"])
        self.assertEqual([r["pattern"] for r in result["routes"]], ["tenant.example.com/*"])

    def test_invalid_domain_and_legacy_patterns_fail(self):
        for values in ({**PUBLIC, "API_HOSTNAME": "api.attacker.example"},
                       {**PUBLIC, "LEGACY_ORIGIN_PREFIXES": "/api/?token=x"},
                       {**PUBLIC, "CANARY_HOSTNAME": "api.example.com"}):
            with self.assertRaises(ConfigurationError):
                route_plan(values)


class ArtifactTests(unittest.TestCase):
    def test_origin_capture_rejects_private_environment_and_key_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text("public")
            (root / "assets").mkdir()
            for name in ("application.env", "deployment.env", "application.env.production", "certificate.pfx", "identity.p12"):
                private = root / name
                private.write_text("private")
                result = subprocess.run([sys.executable, "-O", "-c", CHECK, str(root)], capture_output=True)
                self.assertNotEqual(result.returncode, 0, name)
                private.unlink()

    def test_old_chunks_are_retained_without_replacing_new_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            old, new = Path(tmp) / "old", Path(tmp) / "new"
            for p, marker in ((old, "old"), (new, "new")):
                (p / "assets").mkdir(parents=True)
                (p / "index.html").write_text(marker)
                (p / "assets" / (marker + ".js")).write_text(marker)
            preserve_assets(old, new)
            self.assertEqual((new / "index.html").read_text(), "new")
            self.assertEqual({p.name for p in (new / "assets").iterdir()}, {"old.js", "new.js"})
            preserve_assets(new, old)
            self.assertEqual((old / "index.html").read_text(), "old")
            self.assertTrue((old / "assets/new.js").is_file())

    def test_conflicting_immutable_assets_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            roots = [Path(tmp) / "old", Path(tmp) / "new"]
            for i, root in enumerate(roots):
                (root / "assets").mkdir(parents=True)
                (root / "index.html").write_text("index")
                (root / "assets/same.js").write_text(str(i))
            with self.assertRaisesRegex(ValueError, "immutable"):
                preserve_assets(*roots)

    def test_release_bundle_is_deterministic_and_unpacks_once(self):
        manifest = {"schema_version": 1, "revision": REVISION, "backend_image": IMAGE, "app_domain": "example.com"}
        data = make_bundle(TOOLS, manifest)
        self.assertEqual(data, make_bundle(TOOLS, manifest))
        with tempfile.TemporaryDirectory(prefix="release folder ") as tmp:
            args = [sys.executable, "-c", UNPACK, tmp, REVISION, hashlib.sha256(data).hexdigest()]
            first = subprocess.run(args, input=data, capture_output=True)
            second = subprocess.run(args, input=data, capture_output=True)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(json.loads((Path(tmp) / "releases" / REVISION / "manifest.json").read_text()), manifest)

    def test_archive_path_traversal_is_rejected_without_writing_outside(self):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as archive:
            member = tarfile.TarInfo("../../escaped")
            member.size = 1
            archive.addfile(member, io.BytesIO(b"x"))
        data = output.getvalue()
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run([sys.executable, "-c", UNPACK, tmp, REVISION, hashlib.sha256(data).hexdigest()],
                                    input=data, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((Path(tmp) / "escaped").exists())


class ConfigurationTests(unittest.TestCase):
    def test_first_backend_release_requires_the_preserved_origin_frontend(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = {
                "DEPLOY_ROOT": str(Path(tmp) / "releases"), "APP_ENV_FILE": str(Path(tmp) / "application.env"),
                "COMPOSE_PROJECT_NAME": "existing-app", "APP_DOMAIN": "example.com",
                "API_HOSTNAME": "api.example.com", "FRONTEND_URL": "https://example.com",
                "API_LISTEN_PORT": "8088", "POSTGRES_IMAGE": IMAGE, "REDIS_IMAGE": IMAGE, "NGINX_IMAGE": IMAGE,
                "POSTGRES_VOLUME_NAME": "existing-postgres", "REDIS_VOLUME_NAME": "existing-redis",
                "STATIC_VOLUME_NAME": "existing-static", "BEAT_VOLUME_NAME": "prepared-beat",
            }
            path = Path(tmp) / "deployment.env"
            path.write_text("\n".join(f"{key}={value}" for key, value in values.items()))
            with self.assertRaisesRegex(ConfigurationError, "Preserve LEGACY_FRONTEND_DIR"):
                deployment_config(path)
            values["LEGACY_FRONTEND_DIR"] = str(Path(tmp) / "public-artifact")
            path.write_text("\n".join(f"{key}={value}" for key, value in values.items()))
            self.assertEqual(deployment_config(path)["ORIGIN_FRONTEND_MODE"], "legacy")
            values["ORIGIN_FRONTEND_MODE"] = "api-only"
            path.write_text("\n".join(f"{key}={value}" for key, value in values.items()))
            with self.assertRaisesRegex(ConfigurationError, "Remove LEGACY_FRONTEND_DIR"):
                deployment_config(path)
            del values["LEGACY_FRONTEND_DIR"]
            path.write_text("\n".join(f"{key}={value}" for key, value in values.items()))
            self.assertEqual(deployment_config(path)["ORIGIN_FRONTEND_MODE"], "api-only")

    def test_mutable_image_and_shell_configuration_rejected(self):
        with self.assertRaises(ConfigurationError):
            image_reference("app:latest")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.env"
            path.write_text("DEPLOY_ROOT=$(touch /tmp/not-executed)\n")
            with self.assertRaises(ConfigurationError):
                read_env(path)

    def test_literal_paths_with_spaces_are_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.env"
            path.write_text('DEPLOY_ROOT="/srv/my releases"\n')
            self.assertEqual(read_env(path)["DEPLOY_ROOT"], "/srv/my releases")

    def test_concurrent_release_lock_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with deployment_lock(Path(tmp)):
                with self.assertRaisesRegex(RuntimeError, "Another deployment"):
                    with deployment_lock(Path(tmp)):
                        self.fail("Acquired two deployment locks")

    def test_gateway_smoke_requires_real_readiness_body(self):
        release = Release.__new__(Release)
        release.config = {"API_LISTEN_PORT": "8088", "API_HOSTNAME": "api.example.com"}
        release.dc, release.inspect, release.service = Mock(), Mock(return_value="true"), Mock(return_value="beat")
        response = io.BytesIO(b'{"status":"unavailable"}')
        response.status = 200
        with patch("release.urllib.request.urlopen", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "readiness"):
                release.services()
        calls = [call.args for call in release.dc.call_args_list]
        self.assertIn(("stop", "beat"), calls)
        self.assertEqual(sum(args[:4] == ("up", "-d", "--no-deps", "beat") for args in calls), 1)
        self.assertTrue(all("postgres" not in args and "redis" not in args for args in calls))


if __name__ == "__main__":
    unittest.main()
