"""Phase 4 W1 tests for hosted identity binding, delegated 0102 tokens, and loopback guard."""

from __future__ import annotations

import ast
import http.client
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.server import EngineServerState, create_engine_server
from engine.wave.auth_host import (
    DelegatedAgentTokenAuthority,
    HostedIdentityContext,
    bind_hosted_identity,
    reject_forged_identity_inputs,
)
from engine.wave.contracts import (
    MAX_GRANT_SECONDS,
    WaveAction,
    WaveAuthDenied,
    WaveInvalidOperation,
    WaveRevokedError,
    WaveletName,
)


class FakeClock:
    def __init__(self, initial: float = 1_700_000_000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class WavePhase4AuthTests(unittest.TestCase):
    SECRET_A = b"server-signing-secret-0123456789abcdef"
    SECRET_B = b"other-signing-secret-fedcba9876543210!"

    def setUp(self) -> None:
        self.clock = FakeClock()
        self.authority = DelegatedAgentTokenAuthority(
            self.SECRET_A, time_provider=self.clock
        )
        self.wavelet = WaveletName("mall", "tile:alpha", "member", "main")
        self.other_wavelet = WaveletName("mall", "tile:beta", "member", "main")
        self.foreign_wavelet = WaveletName("tenant_two", "tile:gamma", "member", "main")

    def _issue_default_token(self, **overrides) -> str:
        params = {
            "agent_id": "agent:0102:w1",
            "session_id": "sess-001",
            "principal_id": "agent:0102:w1",
            "delegated_by": "human:alice",
            "tenant_id": "mall",
            "allowed_wavelets": (self.wavelet.uri,),
            "allowed_actions": (WaveAction.READ_ROOM, WaveAction.POST_BLIP),
            "policy_revision": 3,
            "ttl_seconds": 300,
            "jti": "jti-001",
        }
        params.update(overrides)
        return self.authority.issue_token(**params)

    def test_authority_secret_bounds_and_repr_redaction(self) -> None:
        with self.assertRaises(WaveInvalidOperation):
            DelegatedAgentTokenAuthority(b"too-short-secret")
        with self.assertRaises(WaveInvalidOperation):
            DelegatedAgentTokenAuthority("short-text-secret")
        self.assertNotIn("0123456789", repr(self.authority))

    def test_valid_token_issue_and_verify(self) -> None:
        token = self._issue_default_token()
        self.assertTrue(token.startswith("wdt1."))
        self.assertEqual(len(token.split(".")), 3)

        ctx = self.authority.verify_token(
            token,
            required_tenant="mall",
            required_wavelet=self.wavelet,
            required_action=WaveAction.POST_BLIP,
            current_policy_revision=3,
        )
        self.assertIsInstance(ctx, HostedIdentityContext)
        self.assertEqual(ctx.principal_id, "agent:0102:w1")
        self.assertEqual(ctx.actor_kind, "agent_0102")
        self.assertEqual(ctx.agent_id, "agent:0102:w1")
        self.assertEqual(ctx.session_id, "sess-001")
        self.assertEqual(ctx.delegated_by, "human:alice")
        self.assertEqual(ctx.tenant_id, "mall")
        self.assertEqual(ctx.allowed_wavelets, (self.wavelet.uri,))
        self.assertEqual(ctx.allowed_actions, ("READ_ROOM", "POST_BLIP"))
        self.assertEqual(ctx.policy_revision, 3)
        self.assertEqual(ctx.auth_source, "delegated_agent_token")

    def test_ttl_bounds_and_expiry(self) -> None:
        with self.assertRaises(WaveInvalidOperation):
            self._issue_default_token(ttl_seconds=0)
        with self.assertRaises(WaveInvalidOperation):
            self._issue_default_token(ttl_seconds=-10)
        with self.assertRaises(WaveInvalidOperation):
            self._issue_default_token(ttl_seconds=MAX_GRANT_SECONDS + 1)
        with self.assertRaises(WaveInvalidOperation):
            self._issue_default_token(ttl_seconds=True)

        token = self._issue_default_token(ttl_seconds=60)
        self.clock.advance(59.0)
        ctx = self.authority.verify_token(token)
        self.assertEqual(ctx.agent_id, "agent:0102:w1")

        self.clock.advance(1.0)  # now == exp -> fail closed
        with self.assertRaises(WaveAuthDenied):
            self.authority.verify_token(token)

    def test_tampered_and_wrong_secret_and_malformed_tokens_fail_closed(self) -> None:
        token = self._issue_default_token()
        prefix, b64_payload, b64_sig = token.split(".")

        # Tamper payload character
        flipped_payload = ("A" if b64_payload[0] != "A" else "B") + b64_payload[1:]
        with self.assertRaises(WaveAuthDenied):
            self.authority.verify_token(f"{prefix}.{flipped_payload}.{b64_sig}")

        # Tamper signature character
        flipped_sig = ("A" if b64_sig[0] != "A" else "B") + b64_sig[1:]
        with self.assertRaises(WaveAuthDenied):
            self.authority.verify_token(f"{prefix}.{b64_payload}.{flipped_sig}")

        # Wrong secret
        other_auth = DelegatedAgentTokenAuthority(
            self.SECRET_B, time_provider=self.clock
        )
        with self.assertRaises(WaveAuthDenied):
            other_auth.verify_token(token)

        # Malformed variants
        for bad in (
            "",
            "   ",
            "wdt2." + b64_payload + "." + b64_sig,
            "wdt1.onlytwo",
            "wdt1.a.b.c",
            "wdt1.not!base64." + b64_sig,
            f"{token}\n",
        ):
            with self.assertRaises(WaveAuthDenied):
                self.authority.verify_token(bad)

    def test_immediate_revocation_by_jti_session_principal_and_policy_revision(self) -> None:
        tok_jti = self._issue_default_token(jti="jti-revoke-me", session_id="sess-a")
        tok_sess = self._issue_default_token(jti="jti-keep-1", session_id="sess-revoke-me")
        tok_owner = self._issue_default_token(
            jti="jti-keep-2",
            session_id="sess-b",
            delegated_by="human:bob",
            principal_id="agent:0102:bob-helper",
        )

        # Revoke by jti
        self.authority.revoke_token(jti="jti-revoke-me")
        with self.assertRaises(WaveRevokedError):
            self.authority.verify_token(tok_jti)
        self.assertEqual(self.authority.verify_token(tok_sess).session_id, "sess-revoke-me")

        # Revoke by session_id
        self.authority.revoke_token(session_id="sess-revoke-me")
        with self.assertRaises(WaveRevokedError):
            self.authority.verify_token(tok_sess)

        # Revoke by delegating principal_id
        self.authority.revoke_token(principal_id="human:bob")
        with self.assertRaises(WaveRevokedError):
            self.authority.verify_token(tok_owner)

        # Policy revision bump supersedes older token
        tok_rev3 = self._issue_default_token(jti="jti-rev3", session_id="sess-c", policy_revision=3)
        with self.assertRaises(WaveRevokedError):
            self.authority.verify_token(tok_rev3, current_policy_revision=4)

        with self.assertRaises(WaveInvalidOperation):
            self.authority.revoke_token()

    def test_agent_0102_manage_membership_escalation_blocked(self) -> None:
        with self.assertRaises(WaveAuthDenied):
            self._issue_default_token(
                allowed_actions=(WaveAction.READ_ROOM, WaveAction.MANAGE_MEMBERSHIP)
            )

        # Explicitly authorized delegation succeeds
        privileged_tok = self._issue_default_token(
            allowed_actions=(WaveAction.READ_ROOM, WaveAction.MANAGE_MEMBERSHIP),
            allow_membership_delegation=True,
        )
        ctx = self.authority.verify_token(
            privileged_tok,
            required_tenant="mall",
            required_wavelet=self.wavelet,
            required_action=WaveAction.MANAGE_MEMBERSHIP,
        )
        self.assertIn(WaveAction.MANAGE_MEMBERSHIP.value, ctx.allowed_actions)

    def test_cross_tenant_and_cross_wavelet_and_action_denial(self) -> None:
        with self.assertRaises(WaveAuthDenied):
            self._issue_default_token(
                tenant_id="mall",
                allowed_wavelets=(self.foreign_wavelet.uri,),
            )

        token = self._issue_default_token(
            tenant_id="mall",
            allowed_wavelets=(self.wavelet.uri,),
            allowed_actions=(WaveAction.READ_ROOM,),
        )
        with self.assertRaises(WaveAuthDenied):
            self.authority.verify_token(token, required_tenant="tenant_two")
        with self.assertRaises(WaveAuthDenied):
            self.authority.verify_token(token, required_wavelet=self.other_wavelet)
        with self.assertRaises(WaveAuthDenied):
            self.authority.verify_token(token, required_wavelet=self.foreign_wavelet)
        with self.assertRaises(WaveAuthDenied):
            self.authority.verify_token(token, required_action=WaveAction.EDIT_BLIP)

    def test_reject_forged_identity_inputs(self) -> None:
        forbidden_headers = [
            "X-Mall-Principal",
            "x-wave-principal",
            "X-TEST-PRINCIPAL",
            "X-Forwarded-" + "U" + "ser",
            "x-actor-kind",
            "X-Wave-Role",
        ]
        for hdr in forbidden_headers:
            with self.assertRaises(WaveAuthDenied) as cm:
                reject_forged_identity_inputs({hdr: "human:spoof"})
            self.assertNotIn(hdr.lower(), str(cm.exception).lower())

        # Verify stdlib HTTPMessage headers work cleanly and reject forged ones
        clean_http_headers = http.client.HTTPMessage()
        clean_http_headers["Authorization"] = "Bearer opaque"
        clean_http_headers["Content-Type"] = "application/json"
        reject_forged_identity_inputs(clean_http_headers)

        dirty_http_headers = http.client.HTTPMessage()
        dirty_http_headers["X-Mall-Principal"] = "human:spoof"
        with self.assertRaises(WaveAuthDenied):
            reject_forged_identity_inputs(dirty_http_headers)

        # Query params (Mapping and query string)
        for qk in ("principal", "PRINCIPAL_ID", "actor_id", "Role"):
            with self.assertRaises(WaveAuthDenied):
                reject_forged_identity_inputs({}, query_params={qk: "spoof"})
            with self.assertRaises(WaveAuthDenied):
                reject_forged_identity_inputs({}, query_params=f"foo=1&{qk}=spoof")

        # Body fields (top-level, nested, JSON string/bytes)
        for bk in ("principal", "principal_id", "ROLE", "tenant_override"):
            with self.assertRaises(WaveAuthDenied):
                reject_forged_identity_inputs({}, body={bk: "spoof"})
            with self.assertRaises(WaveAuthDenied):
                reject_forged_identity_inputs({}, body={"nested": [{bk: "spoof"}]})
            with self.assertRaises(WaveAuthDenied):
                reject_forged_identity_inputs({}, body=json.dumps({bk: "spoof"}))

        # Clean request passes
        reject_forged_identity_inputs(
            {"Authorization": "Bearer ok", "Host": "127.0.0.1"},
            query_params="tenant_id=mall&thread_id=main",
            body={"anchor_key": "root", "body": "clean draft", "payload": {"step": 1}},
        )

    def test_bind_hosted_identity_human_and_delegated_agent(self) -> None:
        # Verified human identity
        human_ctx = bind_hosted_identity(
            "human:alice",
            delegated_authority=self.authority,
            headers={"Host": "localhost"},
            name=self.wavelet,
            action=WaveAction.READ_ROOM,
            current_policy_revision=5,
        )
        self.assertEqual(human_ctx.principal_id, "human:alice")
        self.assertEqual(human_ctx.actor_kind, "human")
        self.assertEqual(human_ctx.tenant_id, "mall")
        self.assertEqual(human_ctx.allowed_wavelets, (self.wavelet.uri,))
        self.assertEqual(human_ctx.allowed_actions, ("READ_ROOM",))
        self.assertEqual(human_ctx.policy_revision, 5)
        self.assertEqual(human_ctx.auth_source, "verified_human")

        # Delegated 0102 agent matching verified_principal_id
        token = self._issue_default_token(delegated_by="human:alice", policy_revision=5)
        agent_ctx = bind_hosted_identity(
            "human:alice",
            delegated_authority=self.authority,
            agent_token=token,
            name=self.wavelet,
            action=WaveAction.POST_BLIP,
            current_policy_revision=5,
        )
        self.assertEqual(agent_ctx.actor_kind, "agent_0102")
        self.assertEqual(agent_ctx.delegated_by, "human:alice")
        self.assertEqual(agent_ctx.agent_id, "agent:0102:w1")

        # Delegated token whose delegated_by does not match verified_principal_id
        with self.assertRaises(WaveAuthDenied):
            bind_hosted_identity(
                "human:mallory",
                delegated_authority=self.authority,
                agent_token=token,
                name=self.wavelet,
                action=WaveAction.POST_BLIP,
                current_policy_revision=5,
            )

        # Never downgrade to unauthenticated fallback
        for bad_principal in (None, "", "   "):
            with self.assertRaises(WaveAuthDenied):
                bind_hosted_identity(bad_principal, delegated_authority=self.authority)
            with self.assertRaises(WaveAuthDenied):
                bind_hosted_identity(
                    bad_principal,
                    delegated_authority=self.authority,
                    agent_token=token,
                )

        with self.assertRaises(WaveAuthDenied):
            bind_hosted_identity(
                "human:alice",
                delegated_authority=self.authority,
                agent_token="",
            )

        # Forged header blocks even valid human/agent credentials
        with self.assertRaises(WaveAuthDenied):
            bind_hosted_identity(
                "human:alice",
                delegated_authority=self.authority,
                agent_token=token,
                headers={"X-Wave-Role": "owner"},
                name=self.wavelet,
                action=WaveAction.POST_BLIP,
                current_policy_revision=5,
            )

    def test_create_engine_server_refuses_non_loopback_hosts(self) -> None:
        state = EngineServerState()
        try:
            for non_loopback in ("0.0.0.0", "::", "localhost", "192.168.1.50"):
                with self.assertRaises(ValueError):
                    create_engine_server(state, host=non_loopback, port=0)

            srv = create_engine_server(state, host="127.0.0.1", port=0, max_lifetime_seconds=None)
            try:
                self.assertEqual(srv.server_address[0], "127.0.0.1")
            finally:
                srv.server_close()
        finally:
            state.close()

    def test_word_guard_tenant_purity_and_stdlib_only_imports(self) -> None:
        import re

        word_guard = re.compile(r"\b" + "u" + "ser" + r"\b", re.I)
        forbidden_tokens = (
            "obser" + "vatory",
            "work" + "shop",
            "botanical_" + "atlas",
            "SECRET_" + "CANARY",
        )

        auth_host_path = ROOT / "engine" / "wave" / "auth_host.py"
        auth_host_src = auth_host_path.read_text(encoding="utf-8")
        self.assertIsNone(word_guard.search(auth_host_src))
        for marker in forbidden_tokens:
            self.assertNotIn(marker, auth_host_src)

        test_src = Path(__file__).read_text(encoding="utf-8")
        self.assertIsNone(word_guard.search(test_src))
        for marker in forbidden_tokens:
            self.assertNotIn(marker, test_src)

        # Verify engine/wave/auth_host.py only imports stdlib modules and local .contracts
        tree = ast.parse(auth_host_src)
        imported_roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    imported_roots.add(node.module.split(".")[0])
                elif node.level > 0:
                    self.assertEqual(node.module, "contracts")
        for forbidden_pkg in ("fastapi", "jwt", "cryptography", "psycopg"):
            self.assertNotIn(forbidden_pkg, imported_roots)
        self.assertTrue(imported_roots.issubset(sys.stdlib_module_names))


if __name__ == "__main__":
    unittest.main()
