"""W3 Phase 4 tests for quarantined secure WAVE attachment pipeline."""

from __future__ import annotations

import hashlib
import json
import re
import struct
import sys
import tracemalloc
import unittest
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.wave.access import WaveAccessController
from engine.wave.attachments import (
    MAX_DOWNLOAD_TOKEN_TTL_SECONDS,
    MAX_IMAGE_HEIGHT,
    MAX_IMAGE_PIXELS,
    MAX_IMAGE_WIDTH,
    AttachmentQuarantinePipeline,
    AttachmentScannerPort,
    sanitize_filename,
)
from engine.wave.contracts import (
    MAX_JSON_DEPTH,
    WaveAuthDenied,
    WaveBoundaryViolation,
    WaveInvalidOperation,
    WaveRevokedError,
    WaveletName,
)


def _make_png(width: int, height: int, *, total_pad: int = 0) -> bytes:
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr_chunk = struct.pack(">I4s", 13, b"IHDR") + ihdr_data + b"\x00\x00\x00\x00"
    iend_chunk = struct.pack(">I4s", 0, b"IEND") + b"\x00\x00\x00\x00"
    payload = b"\x89PNG\r\n\x1a\n" + ihdr_chunk
    if total_pad > 0:
        payload += b"\x00" * total_pad
    return payload + iend_chunk


def _make_jpeg(width: int, height: int, *, sof_marker: int = 0xC0) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof_body = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    sof = bytes([0xFF, sof_marker]) + struct.pack(">H", len(sof_body) + 2) + sof_body
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


def _make_webp_vp8(width: int, height: int) -> bytes:
    vp8_payload = b"\x00\x00\x00" + b"\x9d\x01\x2a" + struct.pack("<HH", width & 0x3FFF, height & 0x3FFF)
    chunk = b"VP8 " + struct.pack("<I", len(vp8_payload)) + vp8_payload
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def _make_webp_vp8l(width: int, height: int) -> bytes:
    bits = ((width - 1) & 0x3FFF) | (((height - 1) & 0x3FFF) << 14)
    vp8l_payload = b"\x2f" + struct.pack("<I", bits)
    chunk = b"VP8L" + struct.pack("<I", len(vp8l_payload)) + vp8l_payload + (b"\x00" if len(vp8l_payload) % 2 else b"")
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def _make_webp_vp8x(width: int, height: int) -> bytes:
    w_bytes = (width - 1).to_bytes(3, "little")
    h_bytes = (height - 1).to_bytes(3, "little")
    vp8x_payload = b"\x00\x00\x00\x00" + w_bytes + h_bytes
    chunk = b"VP8X" + struct.pack("<I", len(vp8x_payload)) + vp8x_payload
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


class _CleanScanner:
    def scan(self, raw_bytes: bytes, *, detected_mime: str, sha256_digest: str) -> Mapping[str, Any]:
        return {"verdict": "CLEAN", "detail": f"clean:{detected_mime}:{len(raw_bytes)}"}


class _FixedScanner:
    def __init__(self, result: Any = None, exc: Exception | None = None) -> None:
        self._result = result
        self._exc = exc

    def scan(self, raw_bytes: bytes, *, detected_mime: str, sha256_digest: str) -> Mapping[str, Any]:
        if self._exc is not None:
            raise self._exc
        return self._result


class _Clock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class WavePhase4AttachmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _Clock()
        self.auth = WaveAccessController(time_provider=self.clock)
        self.pipeline = AttachmentQuarantinePipeline(
            signing_secret=b"phase4-test-signing-key-32-bytes",
            app_origins=("https://app.invalid", "http://localhost:8000"),
            time_provider=self.clock,
        )
        self.wavelet = WaveletName("alpha", "thread_doc_1", "member", "main")
        self.other_wavelet = WaveletName("beta", "thread_doc_2", "member", "main")
        self.auth.grant(
            principal_id="member_alpha",
            tenant_id="alpha",
            wavelet_uri=self.wavelet.uri,
            role="contributor",
            ttl_seconds=3600,
        )
        self.auth.grant(
            principal_id="reader_alpha",
            tenant_id="alpha",
            wavelet_uri=self.wavelet.uri,
            role="stakeholder",
            ttl_seconds=3600,
        )
        self.auth.grant(
            principal_id="member_beta",
            tenant_id="beta",
            wavelet_uri=self.other_wavelet.uri,
            role="contributor",
            ttl_seconds=3600,
        )
        self.scanner = _CleanScanner()

    def test_module_purity_and_stdlib_only(self) -> None:
        att_path = ROOT / "engine" / "wave" / "attachments.py"
        text = att_path.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\buser\b", text, re.I))
        for marker in ("observatory", "workshop", "botanical_atlas", "SECRET_CANARY"):
            self.assertNotIn(marker, text)
        for forbidden_pkg in ("PIL", "Pillow", "fastapi", "cryptography", "psycopg"):
            self.assertNotIn(forbidden_pkg, text)
        self.assertIsInstance(self.scanner, AttachmentScannerPort)

    def test_authorized_upload_and_download_all_allowed_types(self) -> None:
        cases = [
            ("diagram.png", "image/png", _make_png(640, 480), (640, 480)),
            ("photo_baseline.jpg", "image/jpeg", _make_jpeg(800, 600, sof_marker=0xC0), (800, 600)),
            ("photo_prog.jpg", "image/jpeg", _make_jpeg(1024, 768, sof_marker=0xC2), (1024, 768)),
            ("vp8.webp", "image/webp", _make_webp_vp8(320, 240), (320, 240)),
            ("vp8l.webp", "image/webp", _make_webp_vp8l(512, 384), (512, 384)),
            ("vp8x.webp", "image/webp", _make_webp_vp8x(1280, 720), (1280, 720)),
            ("spec.pdf", "application/pdf", b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF", None),
            ("notes.txt", "text/plain; charset=utf-8", "Safe UTF-8 notes\nLine 2\tOK".encode("utf-8"), None),
            ("manifest.json", "application/json", json.dumps({"ok": True, "count": 3}).encode("utf-8"), None),
        ]
        for fname, claimed, payload, dims in cases:
            rec = self.pipeline.stage_upload(
                payload,
                filename=fname,
                claimed_mime=claimed,
                wavelet_name=self.wavelet,
                principal_id="member_alpha",
                scanner=self.scanner,
                auth=self.auth,
            )
            self.assertEqual(rec.status, "READY")
            expected_mime = claimed.split(";", 1)[0]
            self.assertEqual(rec.detected_mime, expected_mime)
            self.assertEqual(rec.sha256_digest, hashlib.sha256(payload).hexdigest())
            if dims is not None:
                self.assertEqual((rec.width, rec.height), dims)
            else:
                self.assertIsNone(rec.width)
                self.assertIsNone(rec.height)

            proxy_res = self.pipeline.authorize_proxy_download(
                rec.attachment_id,
                principal_id="reader_alpha",
                auth=self.auth,
            )
            self.assertEqual(proxy_res["body"], payload)
            headers = proxy_res["headers"]
            self.assertEqual(headers["Content-Type"], expected_mime)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(headers["Content-Security-Policy"], "sandbox")
            self.assertEqual(headers["Digest"], f"sha-256={rec.sha256_digest}")
            self.assertEqual(headers["Cache-Control"], "private, no-store")
            self.assertTrue(headers["Content-Disposition"].startswith('attachment; filename="'))

            signed = self.pipeline.issue_signed_download(
                rec.attachment_id,
                principal_id="reader_alpha",
                auth=self.auth,
                asset_base_url="https://assets.invalid",
                ttl_seconds=60,
            )
            self.assertTrue(signed["url"].startswith("https://assets.invalid/attachments/"))
            verified = self.pipeline.verify_signed_download(signed["token"], auth=self.auth)
            self.assertEqual(verified["body"], payload)
            self.assertEqual(verified["headers"], headers)

    def test_filename_sanitization_strips_traversal_and_controls(self) -> None:
        safe = sanitize_filename('../../etc/..hidden\x00\r\n"evil".png')
        self.assertNotIn("..", safe)
        self.assertNotIn("/", safe)
        self.assertNotIn("\\", safe)
        self.assertNotIn('"', safe)
        self.assertNotIn("\n", safe)
        self.assertTrue(safe.endswith(".png"))

        with self.assertRaises(WaveInvalidOperation):
            sanitize_filename("../..")

    def test_cross_tenant_revocation_and_expiry_fail_closed(self) -> None:
        payload = _make_png(120, 90)
        rec = self.pipeline.stage_upload(
            payload,
            filename="alpha.png",
            claimed_mime="image/png",
            wavelet_name=self.wavelet,
            principal_id="member_alpha",
            scanner=self.scanner,
            auth=self.auth,
        )

        # Cross-tenant actor denied on proxy and signed mint.
        with self.assertRaises(WaveAuthDenied):
            self.pipeline.authorize_proxy_download(
                rec.attachment_id,
                principal_id="member_beta",
                auth=self.auth,
            )
        with self.assertRaises(WaveAuthDenied):
            self.pipeline.issue_signed_download(
                rec.attachment_id,
                principal_id="member_beta",
                auth=self.auth,
            )
        # Unknown principal denied on upload.
        with self.assertRaises(WaveAuthDenied):
            self.pipeline.stage_upload(
                payload,
                filename="unauth.png",
                claimed_mime="image/png",
                wavelet_name=self.wavelet,
                principal_id="intruder",
                scanner=self.scanner,
                auth=self.auth,
            )

        # Signed download clamps TTL <= 60s and rejects app origin.
        with self.assertRaises(WaveBoundaryViolation):
            self.pipeline.issue_signed_download(
                rec.attachment_id,
                principal_id="reader_alpha",
                auth=self.auth,
                asset_base_url="https://app.invalid",
            )
        with self.assertRaises(WaveBoundaryViolation):
            self.pipeline.issue_signed_download(
                rec.attachment_id,
                principal_id="reader_alpha",
                auth=self.auth,
                asset_base_url="http://localhost:8000",
            )

        minted = self.pipeline.issue_signed_download(
            rec.attachment_id,
            principal_id="reader_alpha",
            auth=self.auth,
            asset_base_url="https://assets.invalid",
            ttl_seconds=999,
        )
        self.assertEqual(minted["ttl_seconds"], MAX_DOWNLOAD_TOKEN_TTL_SECONDS)

        # Tampered token rejected.
        bad_token = minted["token"][:-4] + "AAAA"
        with self.assertRaises(WaveAuthDenied):
            self.pipeline.verify_signed_download(bad_token, auth=self.auth)

        # Expired token rejected even without auth controller.
        with self.assertRaises(WaveAuthDenied):
            self.pipeline.verify_signed_download(
                minted["token"],
                auth=None,
                now=self.clock.now + MAX_DOWNLOAD_TOKEN_TTL_SECONDS + 1,
            )

        # Post-revocation proxy and live-verified signed download fail closed immediately.
        self.auth.revoke(principal_id="reader_alpha", tenant_id="alpha", wavelet_uri=self.wavelet.uri)
        with self.assertRaises(WaveRevokedError):
            self.pipeline.authorize_proxy_download(
                rec.attachment_id,
                principal_id="reader_alpha",
                auth=self.auth,
            )
        with self.assertRaises(WaveAuthDenied):
            self.pipeline.verify_signed_download(minted["token"], auth=self.auth)

        # Even if re-granted at a new policy_revision, old token pinned to prior policy_revision fails.
        self.auth.grant(
            principal_id="reader_alpha",
            tenant_id="alpha",
            wavelet_uri=self.wavelet.uri,
            role="stakeholder",
            ttl_seconds=3600,
        )
        with self.assertRaises(WaveAuthDenied):
            self.pipeline.verify_signed_download(minted["token"], auth=self.auth)

    def test_spoofed_mime_executables_and_active_markup_rejected(self) -> None:
        rejected_cases = [
            ("evil.png", "image/png", b"<html><script>alert(1)</script></html>"),
            ("svg_fake.png", "image/png", b'<svg onload="alert(1)"></svg>'),
            ("note.txt", "text/plain", b"hello\n<script>alert(1)</script>"),
            ("svg_note.txt", "text/plain", b"ok\n<svg onload=alert(1)>"),
            ("doc_html.txt", "text/plain", b"<!doctype html><html><body>x</body></html>"),
            ("pe.png", "image/png", b"MZ\x90\x00\x03\x00\x00\x00PE\x00\x00"),
            ("elf.pdf", "application/pdf", b"\x7fELF\x02\x01\x01\x00\x00\x00"),
            ("zip.txt", "text/plain", b"PK\x03\x04\x14\x00\x00\x00"),
            ("mismatch.jpg", "image/jpeg", b"%PDF-1.7\n1 0 obj\n%%EOF"),
            ("html.html", "text/html", b"<html><body>hi</body></html>"),
            ("svg.svg", "image/svg+xml", b"<svg></svg>"),
            ("bad_utf8.txt", "text/plain", b"\xff\xfe\x00\x01"),
            ("null.txt", "text/plain", b"abc\x00def"),
            ("proto.json", "application/json", b'{"__proto__": {"admin": true}}'),
        ]
        for fname, claimed, payload in rejected_cases:
            with self.assertRaises(WaveInvalidOperation):
                self.pipeline.stage_upload(
                    payload,
                    filename=fname,
                    claimed_mime=claimed,
                    wavelet_name=self.wavelet,
                    principal_id="member_alpha",
                    scanner=self.scanner,
                    auth=self.auth,
                )

        # Deeply nested JSON exceeding MAX_JSON_DEPTH rejected.
        deep_json: Any = 1
        for _ in range(MAX_JSON_DEPTH + 3):
            deep_json = [deep_json]
        with self.assertRaises(WaveInvalidOperation):
            self.pipeline.stage_upload(
                json.dumps(deep_json).encode("utf-8"),
                filename="deep.json",
                claimed_mime="application/json",
                wavelet_name=self.wavelet,
                principal_id="member_alpha",
                scanner=self.scanner,
                auth=self.auth,
            )

        # Oversized payload rejected.
        small_pipe = AttachmentQuarantinePipeline(max_bytes=64, time_provider=self.clock)
        with self.assertRaises(WaveInvalidOperation):
            small_pipe.stage_upload(
                b"a" * 65,
                filename="big.txt",
                claimed_mime="text/plain",
                wavelet_name=self.wavelet,
                principal_id="member_alpha",
                scanner=self.scanner,
                auth=self.auth,
            )

        # None of the rejected uploads may ever become READY or downloadable.
        for rec in self.pipeline.list_records(self.wavelet.uri):
            self.assertEqual(rec.status, "REJECTED")
            with self.assertRaises(WaveAuthDenied):
                self.pipeline.authorize_proxy_download(
                    rec.attachment_id,
                    principal_id="reader_alpha",
                    auth=self.auth,
                )

    def test_header_only_pixel_bomb_rejected_without_memory_spike(self) -> None:
        tiny_png_bomb = _make_png(20_000, 20_000, total_pad=55)
        self.assertLessEqual(len(tiny_png_bomb), 120)

        tracemalloc.start()
        try:
            with self.assertRaises(WaveInvalidOperation):
                self.pipeline.stage_upload(
                    tiny_png_bomb,
                    filename="bomb.png",
                    claimed_mime="image/png",
                    wavelet_name=self.wavelet,
                    principal_id="member_alpha",
                    scanner=self.scanner,
                    auth=self.auth,
                )
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        # Header check must not allocate pixel buffer (peak far below 1 MiB).
        self.assertLess(peak, 1024 * 1024)

        # Individual caps <= 4096 but product > MAX_IMAGE_PIXELS (12_000_000) also rejected.
        self.assertGreater(MAX_IMAGE_WIDTH * MAX_IMAGE_HEIGHT, MAX_IMAGE_PIXELS)
        with self.assertRaises(WaveInvalidOperation):
            self.pipeline.stage_upload(
                _make_png(MAX_IMAGE_WIDTH, MAX_IMAGE_HEIGHT),
                filename="area_bomb.png",
                claimed_mime="image/png",
                wavelet_name=self.wavelet,
                principal_id="member_alpha",
                scanner=self.scanner,
                auth=self.auth,
            )

        with self.assertRaises(WaveInvalidOperation):
            self.pipeline.stage_upload(
                _make_jpeg(10_000, 10_000),
                filename="bomb.jpg",
                claimed_mime="image/jpeg",
                wavelet_name=self.wavelet,
                principal_id="member_alpha",
                scanner=self.scanner,
                auth=self.auth,
            )

        with self.assertRaises(WaveInvalidOperation):
            self.pipeline.stage_upload(
                _make_webp_vp8x(8000, 8000),
                filename="bomb.webp",
                claimed_mime="image/webp",
                wavelet_name=self.wavelet,
                principal_id="member_alpha",
                scanner=self.scanner,
                auth=self.auth,
            )

    def test_scanner_failures_and_non_clean_verdicts_quarantine_fail_closed(self) -> None:
        valid_png = _make_png(100, 100)
        bad_scanners = [
            _FixedScanner({"verdict": "INFECTED", "detail": "eicar"}),
            _FixedScanner({"verdict": "SUSPICIOUS", "detail": "heuristic"}),
            _FixedScanner({"verdict": "ERROR", "detail": "engine crash"}),
            _FixedScanner({"verdict": "clean", "detail": "wrong case"}),
            _FixedScanner(exc=RuntimeError("scanner down")),
            _FixedScanner(exc=TimeoutError("scan timed out")),
        ]
        for idx, scanner in enumerate(bad_scanners):
            with self.assertRaises(WaveInvalidOperation):
                self.pipeline.stage_upload(
                    valid_png,
                    filename=f"sample_{idx}.png",
                    claimed_mime="image/png",
                    wavelet_name=self.wavelet,
                    principal_id="member_alpha",
                    scanner=scanner,
                    auth=self.auth,
                )

        records = self.pipeline.list_records(self.wavelet.uri)
        self.assertEqual(len(records), len(bad_scanners))
        for rec in records:
            self.assertEqual(rec.status, "QUARANTINED")
            with self.assertRaises(WaveAuthDenied):
                self.pipeline.authorize_proxy_download(
                    rec.attachment_id,
                    principal_id="reader_alpha",
                    auth=self.auth,
                )
            with self.assertRaises(WaveAuthDenied):
                self.pipeline.issue_signed_download(
                    rec.attachment_id,
                    principal_id="reader_alpha",
                    auth=self.auth,
                )

    def test_delete_and_purge_expired_zero_payloads(self) -> None:
        rec_a = self.pipeline.stage_upload(
            b"first-payload",
            filename="first.txt",
            claimed_mime="text/plain",
            wavelet_name=self.wavelet,
            principal_id="member_alpha",
            scanner=self.scanner,
            auth=self.auth,
            retention_seconds=100,
        )
        rec_b = self.pipeline.stage_upload(
            b"second-payload",
            filename="second.txt",
            claimed_mime="text/plain",
            wavelet_name=self.wavelet,
            principal_id="member_alpha",
            scanner=self.scanner,
            auth=self.auth,
            retention_seconds=500,
        )

        # Stakeholder cannot delete attachment.
        with self.assertRaises(WaveAuthDenied):
            self.pipeline.delete_attachment(
                rec_b.attachment_id,
                principal_id="reader_alpha",
                auth=self.auth,
            )

        # Contributor deletes rec_b: underlying buffer is zeroed immediately.
        buf_b = self.pipeline._payloads[rec_b.attachment_id]
        del_res = self.pipeline.delete_attachment(
            rec_b.attachment_id,
            principal_id="member_alpha",
            auth=self.auth,
        )
        self.assertTrue(del_res["deleted"])
        self.assertEqual(bytes(buf_b), b"\x00" * len(b"second-payload"))
        self.assertTrue(self.pipeline.get_record(rec_b.attachment_id).deleted)
        with self.assertRaises(WaveAuthDenied):
            self.pipeline.authorize_proxy_download(
                rec_b.attachment_id,
                principal_id="reader_alpha",
                auth=self.auth,
            )

        # Advance clock past rec_a retention and purge.
        buf_a = self.pipeline._payloads[rec_a.attachment_id]
        self.clock.now += 101
        purge_res = self.pipeline.purge_expired()
        self.assertEqual(purge_res["purged_count"], 1)
        self.assertEqual(purge_res["purged_ids"], [rec_a.attachment_id])
        self.assertEqual(bytes(buf_a), b"\x00" * len(b"first-payload"))
        expired_rec = self.pipeline.get_record(rec_a.attachment_id)
        self.assertEqual(expired_rec.status, "EXPIRED")
        self.assertTrue(expired_rec.deleted)
        with self.assertRaises(WaveAuthDenied):
            self.pipeline.authorize_proxy_download(
                rec_a.attachment_id,
                principal_id="reader_alpha",
                auth=self.auth,
            )


if __name__ == "__main__":
    unittest.main()
