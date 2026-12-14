"""Phase 4 unit and security invariant tests for engine.wave.edge_guard."""

from __future__ import annotations

import ast
import re
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.wave.contracts import MAX_JSON_DEPTH, MAX_JSON_ITEMS, MAX_OT_LAG, WaveAuthDenied, WaveError, WaveInvalidOperation
from engine.wave.edge_guard import (
    SlidingWindowQuota,
    StreamConnectionTracker,
    WaveCapacityError,
    WaveEdgeGuard,
    WaveEdgePolicy,
    WavePayloadTooLargeError,
    WaveRateLimitError,
    redact_audit_event,
)


class FakeClock:
    """Deterministic monotonic clock for sliding-window quota tests."""

    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class WavePhase4EdgeGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.allowed_origin = "https://portal.example"
        self.alt_origin = "https://studio.example:8443"
        self.policy = WaveEdgePolicy(
            allowed_origins=(self.allowed_origin, self.alt_origin),
            require_tls=True,
            trusted_proxy=False,
            max_body_bytes=1024,
            max_history_limit=50,
            max_ot_catchup=MAX_OT_LAG,
            rate_limit_requests=3,
            rate_limit_window_seconds=60,
            max_streams_per_principal=2,
            max_total_streams=3,
        )
        self.clock = FakeClock()
        self.guard = WaveEdgeGuard(self.policy, clock=self.clock)

    def test_error_hierarchy_and_codes(self) -> None:
        self.assertTrue(issubclass(WaveRateLimitError, WaveError))
        self.assertEqual(WaveRateLimitError.code, "RATE_LIMITED")
        self.assertEqual(WaveRateLimitError.http_status, 429)

        self.assertTrue(issubclass(WaveCapacityError, WaveError))
        self.assertEqual(WaveCapacityError.code, "STREAM_CAPACITY_EXCEEDED")
        self.assertEqual(WaveCapacityError.http_status, 503)

        self.assertTrue(issubclass(WavePayloadTooLargeError, WaveError))
        self.assertEqual(WavePayloadTooLargeError.code, "PAYLOAD_TOO_LARGE")
        self.assertEqual(WavePayloadTooLargeError.http_status, 413)

    def test_policy_rejects_invalid_origins_and_bounds(self) -> None:
        bad_origins = (
            "*",
            "https://*.example",
            "http://portal.example",
            "https://portal.example/",
            "https://portal.example/path",
            "https://portal.example?q=1",
            "https://portal.example?",
            "https://portal.example#frag",
            "https://portal.example#",
            "https://actor:pass@portal.example",
            "https://portal.example ",
            " https://portal.example",
            "https://portal.example:",
            "HTTPS://portal.example",
            "",
        )
        for origin in bad_origins:
            with self.assertRaises(WaveInvalidOperation, msg=f"Should reject {origin!r}"):
                WaveEdgePolicy(allowed_origins=(origin,))

        with self.assertRaises(WaveInvalidOperation):
            WaveEdgePolicy(allowed_origins="https://portal.example")  # type: ignore[arg-type]

        with self.assertRaises(WaveInvalidOperation):
            WaveEdgePolicy(max_body_bytes=0)

        with self.assertRaises(WaveInvalidOperation):
            WaveEdgePolicy(max_streams_per_principal=True)  # type: ignore[arg-type]

    def test_security_headers_and_strict_cors_allowlist(self) -> None:
        base_headers = self.guard.security_headers()
        self.assertEqual(base_headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(base_headers["X-Frame-Options"], "DENY")
        self.assertEqual(base_headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(base_headers["Cache-Control"], "no-store")
        self.assertEqual(base_headers["Pragma"], "no-cache")
        self.assertIn("Strict-Transport-Security", base_headers)
        self.assertEqual(
            base_headers["Content-Security-Policy"],
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.assertNotIn("Access-Control-Allow-Origin", base_headers)

        forged = self.guard.security_headers(origin="https://evil.example")
        self.assertNotIn("Access-Control-Allow-Origin", forged)
        self.assertNotIn("Vary", forged)

        wildcard = self.guard.security_headers(origin="*")
        self.assertNotIn("Access-Control-Allow-Origin", wildcard)

        allowed = self.guard.security_headers(origin=self.alt_origin)
        self.assertEqual(allowed["Access-Control-Allow-Origin"], self.alt_origin)
        self.assertEqual(allowed["Vary"], "Origin")

    def test_origin_validation_rejects_forged_wildcard_missing_and_duplicate(self) -> None:
        for bad_origin in ("https://evil.example", "*", "null", "", "https://portal.example, https://evil.example"):
            with self.assertRaises(WaveAuthDenied):
                self.guard.validate_request(
                    "POST",
                    scheme="https",
                    headers={"Origin": bad_origin},
                )

        # Duplicate Origin headers must fail closed.
        with self.assertRaises(WaveAuthDenied):
            self.guard.validate_request(
                "POST",
                scheme="https",
                headers={"Origin": [self.allowed_origin, self.alt_origin]},
            )
        with self.assertRaises(WaveAuthDenied):
            self.guard.validate_request(
                "POST",
                scheme="https",
                headers={"Origin": self.allowed_origin, "origin": self.alt_origin},
            )

        # Missing Origin on mutating request or cross-origin GET fails closed.
        with self.assertRaises(WaveAuthDenied):
            self.guard.validate_request("POST", scheme="https", headers={})
        with self.assertRaises(WaveAuthDenied):
            self.guard.validate_request("GET", scheme="https", headers={}, cross_origin=True)
        with self.assertRaises(WaveAuthDenied):
            self.guard.validate_request("GET", scheme="https", headers={"Sec-Fetch-Site": "cross-site"})

        # Forged Origin on GET also fails closed.
        with self.assertRaises(WaveAuthDenied):
            self.guard.validate_request("GET", scheme="https", headers={"Origin": "https://evil.example"})

        # Direct same-origin GET without Origin passes; allowlisted POST passes.
        get_res = self.guard.validate_request("GET", scheme="https", headers={})
        self.assertEqual(get_res["scheme"], "https")
        self.assertIsNone(get_res["origin"])

        post_res = self.guard.validate_request(
            "POST",
            scheme="https",
            headers={"Origin": self.allowed_origin},
        )
        self.assertEqual(post_res["origin"], self.allowed_origin)

    def test_tls_enforcement_and_trusted_proxy_handling(self) -> None:
        # HTTP downgrade rejected even with spoofed X-Forwarded-Proto when trusted_proxy=False.
        with self.assertRaises(WaveAuthDenied):
            self.guard.validate_request(
                "GET",
                scheme="http",
                headers={"X-Forwarded-Proto": "https"},
            )

        # Accepted when trusted_proxy=True and X-Forwarded-Proto is https.
        proxied_policy = WaveEdgePolicy(
            allowed_origins=(self.allowed_origin,),
            require_tls=True,
            trusted_proxy=True,
        )
        proxied_guard = WaveEdgeGuard(proxied_policy)
        res = proxied_guard.validate_request(
            "GET",
            scheme="http",
            headers={"X-Forwarded-Proto": "https"},
        )
        self.assertEqual(res["scheme"], "https")

        # Proxy reporting http or ambiguous chain still fails closed.
        with self.assertRaises(WaveAuthDenied):
            proxied_guard.validate_request(
                "GET",
                scheme="https",
                headers={"X-Forwarded-Proto": "http"},
            )
        with self.assertRaises(WaveAuthDenied):
            proxied_guard.validate_request(
                "GET",
                scheme="http",
                headers={"X-Forwarded-Proto": "https, http"},
            )

        # Explicit require_tls=False permits local non-TLS testing.
        dev_guard = WaveEdgeGuard(
            WaveEdgePolicy(allowed_origins=(self.allowed_origin,), require_tls=False)
        )
        dev_res = dev_guard.validate_request("GET", scheme="http", headers={})
        self.assertEqual(dev_res["scheme"], "http")

    def test_csrf_protection_for_cookie_mutations(self) -> None:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            # Cookie mutation without Sec-Fetch-Site or CSRF token fails.
            with self.assertRaises(WaveAuthDenied):
                self.guard.validate_request(
                    method,
                    scheme="https",
                    headers={
                        "Origin": self.allowed_origin,
                        "Cookie": "wave_session=sess123",
                    },
                )

            # Wrong Sec-Fetch-Site fails without matching CSRF token.
            with self.assertRaises(WaveAuthDenied):
                self.guard.validate_request(
                    method,
                    scheme="https",
                    headers={
                        "Origin": self.allowed_origin,
                        "Cookie": "wave_session=sess123; csrf_token=secret_tok_1",
                        "Sec-Fetch-Site": "cross-site",
                    },
                )

        # Mismatched CSRF token rejected even if Sec-Fetch-Site is same-origin.
        with self.assertRaises(WaveAuthDenied):
            self.guard.validate_request(
                "POST",
                scheme="https",
                headers={
                    "Origin": self.allowed_origin,
                    "Cookie": "wave_session=sess123; csrf_token=good_token",
                    "Sec-Fetch-Site": "same-origin",
                    "X-CSRF-Token": "wrong_token",
                },
            )

        # Empty CSRF tokens cannot satisfy equality check.
        with self.assertRaises(WaveAuthDenied):
            self.guard.validate_request(
                "POST",
                scheme="https",
                headers={"Origin": self.allowed_origin},
                has_session_cookie=True,
                csrf_cookie_token="",
                csrf_header_token="",
            )

        # Valid Sec-Fetch-Site in {"same-origin", "same-site"} succeeds.
        for sfs in ("same-origin", "same-site"):
            res = self.guard.validate_request(
                "POST",
                scheme="https",
                headers={
                    "Origin": self.allowed_origin,
                    "Cookie": "wave_session=sess123",
                    "Sec-Fetch-Site": sfs,
                },
            )
            self.assertTrue(res["csrf_checked"])

        # Valid matching constant-time CSRF header + cookie token succeeds.
        res_tok = self.guard.validate_request(
            "PATCH",
            scheme="https",
            headers={
                "Origin": self.allowed_origin,
                "Cookie": "wave_session=sess123; csrf_token=tok_alpha_99",
                "Sec-Fetch-Site": "cross-site",
                "X-CSRF-Token": "tok_alpha_99",
            },
        )
        self.assertTrue(res_tok["csrf_checked"])

    def test_payload_size_json_depth_items_and_window_bounds(self) -> None:
        # Oversized body_bytes -> 413 WavePayloadTooLargeError.
        with self.assertRaises(WavePayloadTooLargeError) as ctx:
            self.guard.validate_request(
                "POST",
                scheme="https",
                headers={"Origin": self.allowed_origin},
                body_bytes=b"x" * 1025,
            )
        self.assertEqual(ctx.exception.http_status, 413)

        # Oversized Content-Length header -> 413.
        with self.assertRaises(WavePayloadTooLargeError):
            self.guard.validate_request(
                "POST",
                scheme="https",
                headers={"Origin": self.allowed_origin, "Content-Length": "2048"},
            )

        # JSON depth > MAX_JSON_DEPTH rejected.
        deep: dict = {"leaf": 1}
        for _ in range(MAX_JSON_DEPTH + 1):
            deep = {"nested": deep}
        with self.assertRaises(WaveInvalidOperation):
            self.guard.validate_request(
                "POST",
                scheme="https",
                headers={"Origin": self.allowed_origin},
                json_payload=deep,
            )

        # JSON items > MAX_JSON_ITEMS rejected.
        wide = list(range(MAX_JSON_ITEMS + 1))
        with self.assertRaises(WaveInvalidOperation):
            self.guard.validate_request(
                "POST",
                scheme="https",
                headers={"Origin": self.allowed_origin},
                json_payload={"items": wide},
            )

        # Prototype pollution keys rejected.
        with self.assertRaises(WaveInvalidOperation):
            self.guard.validate_request(
                "POST",
                scheme="https",
                headers={"Origin": self.allowed_origin},
                json_payload={"__proto__": {"admin": True}},
            )

        # history_limit and ot_catchup bounds.
        with self.assertRaises(WaveInvalidOperation):
            self.guard.validate_request("GET", scheme="https", history_limit=51)
        with self.assertRaises(WaveInvalidOperation):
            self.guard.validate_request("GET", scheme="https", history_limit=0)
        with self.assertRaises(WaveInvalidOperation):
            self.guard.validate_request("GET", scheme="https", ot_catchup=MAX_OT_LAG + 1)
        with self.assertRaises(WaveInvalidOperation):
            self.guard.validate_request("GET", scheme="https", ot_catchup=-1)

        ok = self.guard.validate_request(
            "POST",
            scheme="https",
            headers={"Origin": self.allowed_origin},
            body_bytes=b'{"op":"ok"}',
            parse_json=True,
            history_limit=50,
            ot_catchup=MAX_OT_LAG,
        )
        self.assertEqual(ok["method"], "POST")

    def test_sliding_window_quota_isolation_and_spoofed_ip_resistance(self) -> None:
        # Rotating spoofed X-Forwarded-For / X-Real-IP headers cannot bypass principal/tenant quota.
        for idx in range(3):
            res = self.guard.validate_request(
                "GET",
                scheme="https",
                headers={
                    "X-Forwarded-For": f"198.51.100.{idx + 1}",
                    "X-Real-IP": f"203.0.113.{idx + 1}",
                    "X-RateLimit-Remaining": "9999",
                },
                principal_id="principal_a",
                tenant_id="tenant_alpha",
            )
            self.assertEqual(res["quota_remaining"], 2 - idx)

        with self.assertRaises(WaveRateLimitError) as rate_ctx:
            self.guard.validate_request(
                "GET",
                scheme="https",
                headers={
                    "X-Forwarded-For": "192.0.2.77",
                    "X-Real-IP": "192.0.2.88",
                },
                principal_id="principal_a",
                tenant_id="tenant_alpha",
            )
        self.assertEqual(rate_ctx.exception.http_status, 429)

        # Different tenant for same principal has isolated quota.
        self.assertEqual(self.guard.check_quota("principal_a", "tenant_beta"), 2)
        # Different principal in same tenant has isolated quota.
        self.assertEqual(self.guard.check_quota("principal_b", "tenant_alpha"), 2)

        # Sliding window refills deterministically after advancing clock.
        self.clock.advance(60.0)
        self.assertEqual(self.guard.quota.remaining("principal_a", "tenant_alpha"), 3)
        self.assertEqual(self.guard.check_quota("principal_a", "tenant_alpha"), 2)

    def test_sliding_window_quota_thread_safety(self) -> None:
        quota = SlidingWindowQuota(limit=25, window_seconds=60, clock=self.clock)
        errors: list[Exception] = []
        allowed_count = 0
        count_lock = threading.Lock()

        def worker() -> None:
            nonlocal allowed_count
            for _ in range(10):
                try:
                    quota.consume("principal_thread", "tenant_alpha")
                    with count_lock:
                        allowed_count += 1
                except WaveRateLimitError:
                    pass
                except Exception as exc:  # pragma: no cover - defensive
                    with count_lock:
                        errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertEqual(allowed_count, 25)
        self.assertEqual(quota.remaining("principal_thread", "tenant_alpha"), 0)

    def test_stream_connection_tracker_caps_release_and_exception_cleanup(self) -> None:
        tracker = StreamConnectionTracker(max_streams_per_principal=2, max_total_streams=3)

        tracker.acquire_stream("principal_a", "s1")
        tracker.acquire_stream("principal_a", "s2")
        self.assertEqual(tracker.active_for_principal("principal_a"), 2)
        self.assertEqual(tracker.active_count(), 2)

        # Per-principal cap (2) raises 503 without leaking counts.
        with self.assertRaises(WaveCapacityError) as cap_ctx:
            tracker.acquire_stream("principal_a", "s3")
        self.assertEqual(cap_ctx.exception.http_status, 503)
        self.assertEqual(tracker.active_for_principal("principal_a"), 2)
        self.assertEqual(tracker.active_count(), 2)

        # Different principal takes the 3rd global slot; 4th global slot hits total cap (3).
        tracker.acquire_stream("principal_b", "s3")
        with self.assertRaises(WaveCapacityError):
            tracker.acquire_stream("principal_c", "s4")
        self.assertEqual(tracker.active_count(), 3)

        # Release frees capacity and idempotent repeat release returns False.
        self.assertTrue(tracker.release_stream("s1"))
        self.assertFalse(tracker.release_stream("s1"))
        self.assertEqual(tracker.active_for_principal("principal_a"), 1)
        self.assertEqual(tracker.active_count(), 2)

        # stream_session releases cleanly when body raises an exception.
        with self.assertRaises(RuntimeError):
            with tracker.stream_session("principal_c", "s4"):
                self.assertEqual(tracker.active_count(), 3)
                raise RuntimeError("simulated disconnect")
        self.assertEqual(tracker.active_count(), 2)
        self.assertEqual(tracker.active_for_principal("principal_c"), 0)

    def test_redact_audit_event_strips_secrets_cookies_drafts_and_jwts(self) -> None:
        fake_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJwcmluY2lwYWxfMSJ9.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        raw_event = {
            "event_type": "WAVE_REQUEST_REJECTED",
            "principal_id": "principal_a",
            "tenant_id": "tenant_alpha",
            "authorization": f"Bearer {fake_jwt}",
            "Cookie": "wave_session=super_secret_cookie",
            "Set-Cookie": "wave_session=new_secret; HttpOnly",
            "access_token": "tok_secret_value",
            "client_secret": "shh_secret",
            "password": "hunter2_password",
            "signing_key": "pem_key_material",
            "draft": {"text": "private unpublished draft"},
            "body": "sensitive blip body content",
            "nested": [
                {
                    "detail": f"failed auth for Bearer super_long_bearer_secret_12345 and jwt {fake_jwt}",
                    "blip_body": "nested body text",
                    "safe_count": 42,
                }
            ],
        }

        redacted = redact_audit_event(raw_event)
        self.assertEqual(redacted["event_type"], "WAVE_REQUEST_REJECTED")
        self.assertEqual(redacted["principal_id"], "principal_a")
        self.assertEqual(redacted["tenant_id"], "tenant_alpha")
        for key in (
            "authorization",
            "Cookie",
            "Set-Cookie",
            "access_token",
            "client_secret",
            "password",
            "signing_key",
            "draft",
            "body",
        ):
            self.assertEqual(redacted[key], "REDACTED")

        nested_item = redacted["nested"][0]
        self.assertEqual(nested_item["blip_body"], "REDACTED")
        self.assertEqual(nested_item["safe_count"], 42)
        self.assertIn("REDACTED", nested_item["detail"])
        self.assertNotIn("super_long_bearer_secret_12345", nested_item["detail"])
        self.assertNotIn(fake_jwt, nested_item["detail"])
        # Original mapping is not mutated.
        self.assertEqual(raw_event["body"], "sensitive blip body content")

    def test_edge_guard_stdlib_purity_and_tenant_word_guards(self) -> None:
        edge_path = ROOT / "engine" / "wave" / "edge_guard.py"
        text = edge_path.read_text(encoding="utf-8")

        word_guard = re.compile(r"\buser\b", re.I)
        self.assertIsNone(word_guard.search(text))
        for marker in ("observatory", "workshop", "botanical_atlas", "SECRET_CANARY"):
            self.assertNotIn(marker, text)

        tree = ast.parse(text)
        forbidden_imports = {"fastapi", "jwt", "cryptography", "psycopg", "starlette", "httpx", "requests"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], forbidden_imports)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".")[0], forbidden_imports)


if __name__ == "__main__":
    unittest.main()
