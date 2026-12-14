"""Deterministic generator for an independently structured unfamiliar FoundUp Git repository (B3)."""

import io
import json
import math
import os
import struct
import subprocess
import wave
from pathlib import Path
from typing import Dict


FIXED_ENV = {
    "GIT_AUTHOR_NAME": "Fixture Author",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_AUTHOR_DATE": "2026-12-08T00:00:00+0000",
    "GIT_COMMITTER_NAME": "Fixture Author",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_DATE": "2026-12-08T00:00:00+0000",
}


def synthesize_wav_bytes(seconds: float = 2.0, freq_hz: float = 440.0, rate: int = 8000) -> bytes:
    """Create a rights-cleared deterministic PCM WAV tone in memory."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        n_frames = int(seconds * rate)
        frames = bytearray()
        for i in range(n_frames):
            val = int(8000 * math.sin(2.0 * math.pi * freq_hz * i / rate))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def _git(repo_dir: Path, *args: str) -> str:
    env = os.environ.copy()
    env.update(FIXED_ENV)
    return subprocess.check_output(["git", "-C", str(repo_dir), *args], env=env, text=True).strip()


def build_unfamiliar_repo(target_dir: Path, cross_link_target: str = "tile:observatory:module") -> Dict[str, object]:
    """Create a standalone Git repo with an unfamiliar tree structure and declarative layout adapter."""
    repo = Path(target_dir).resolve()
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "--quiet")

    manifest = {
        "foundup_id": "botanical_atlas",
        "name": "Botanical Atlas",
        "version": "0.1.0",
        "tier": "F0_DAE",
        "lifecycle_stage": "poc",
        "category": "science",
        "route": "/f/botanical_atlas/",
        "allowed_hosts": ["botanical-atlas.example.invalid"],
        "capabilities": ["document", "audio"],
        "is_invite_only": False,
        "description": "Independently authored field botanical atlas attached strictly via contracts.",
    }
    adapter = {
        "schema_version": "fractal_layout_adapter.v1",
        "manifest_path": "foundup_manifest.json",
        "ignore_globs": ["foundup_manifest.json", "layout_adapter.json"],
        "private_globs": ["internal_private/**"],
        "cross_links_by_path": {
            "field_notes/chapters/field_guide.md": [cross_link_target],
        },
        "denied_embed_paths": ["media/denied_embed.txt"],
        "resource_ids": {
            "field_notes/chapters/field_guide.md": "field_guide",
            "field_notes/overview.md": "overview_note",
            "specimens/fern_01.json": "fern_specimen",
            "media/rain_tone.wav": "rain_audio",
            "media/denied_embed.txt": "denied_clip",
            "internal_private/unpublished_coordinates.md": "secret_coords",
        },
        "rules": [
            {
                "name": "chapters_markdown",
                "glob": "field_notes/chapters/*.md",
                "group_key": "field_notes",
                "group_label": "Field Notes",
                "visibility": "public",
                "surfaces": ["document", "canvas"],
                "extract_chapters": True,
            },
            {
                "name": "plain_markdown",
                "glob": "field_notes/*.md",
                "group_key": "field_notes",
                "group_label": "Field Notes",
                "visibility": "public",
                "surfaces": ["document", "canvas"],
                "extract_chapters": False,
            },
            {
                "name": "specimen_records",
                "glob": "specimens/*.json",
                "group_key": "specimens",
                "group_label": "Specimens",
                "visibility": "public",
                "surfaces": ["code", "document"],
            },
            {
                "name": "audio_media",
                "glob": "media/*.wav",
                "group_key": "recordings",
                "group_label": "Field Recordings",
                "visibility": "public",
                "surfaces": ["audio"],
                "media_path": True,
            },
            {
                "name": "denied_embed_stub",
                "glob": "media/denied_embed.txt",
                "group_key": "recordings",
                "group_label": "Field Recordings",
                "visibility": "public",
                "surfaces": ["video", "document"],
                "denied_embed": True,
                "embed_provider": "ExternalEmbedStub",
                "fallback_note": "External iframe denied by minimum dimensions or frame policy.",
            },
        ],
    }

    (repo / "foundup_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (repo / "layout_adapter.json").write_text(json.dumps(adapter, indent=2) + "\n", encoding="utf-8")

    (repo / "field_notes/chapters").mkdir(parents=True, exist_ok=True)
    (repo / "specimens").mkdir(parents=True, exist_ok=True)
    (repo / "media").mkdir(parents=True, exist_ok=True)
    (repo / "internal_private").mkdir(parents=True, exist_ok=True)

    guide_text = (
        "# Botanical Field Guide\n\n"
        "## Canopy Layers\n"
        "Upper canopy ferns capture mist along ridge lines above 900 meters.\n\n"
        "## Root Symbiosis\n"
        "Mycorrhizal fungi exchange soil phosphorus across neighboring moss colonies.\n\n"
        "## Alpine Spores\n"
        "Dormant winter spores germinate during brief spring snowmelt windows.\n"
    )
    (repo / "field_notes/chapters/field_guide.md").write_bytes(guide_text.encode("utf-8"))
    (repo / "field_notes/overview.md").write_bytes(
        b"# Botanical Atlas Overview\nPublic botanical specimen index for contract testing.\n"
    )
    (repo / "specimens/fern_01.json").write_bytes(
        json.dumps({"specimen_id": "fern_01", "genus": "Polystichum", "elevation_m": 940}, indent=2).encode("utf-8") + b"\n"
    )
    (repo / "media/rain_tone.wav").write_bytes(synthesize_wav_bytes())
    (repo / "media/denied_embed.txt").write_bytes(b"Simulated external clip subject to embed denial.\n")
    (repo / "internal_private/unpublished_coordinates.md").write_bytes(
        b"# Private Location Coordinates\nSECRET_CANARY_DO_NOT_LEAK_9481 Ridge Sector 4B.\n"
    )

    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "fixture: initial unfamiliar botanical atlas")
    initial_commit = _git(repo, "rev-parse", "HEAD")

    return {
        "repo_root": repo,
        "initial_commit": initial_commit,
        "manifest": manifest,
        "adapter": adapter,
    }


def apply_b1_mutation_sequence(repo_dir: Path) -> Dict[str, str]:
    """Commit an edit, rename, and deletion in an unfamiliar repo for B1 identity-diff checks."""
    repo = Path(repo_dir).resolve()

    # 1. Edit existing specimen file.
    (repo / "specimens/fern_01.json").write_bytes(
        json.dumps({"specimen_id": "fern_01", "genus": "Polystichum", "elevation_m": 1020}, indent=2).encode("utf-8") + b"\n"
    )
    # 2. Rename overview.md -> field_notes/summary.md (exact content preserved for object_id/sha256 match).
    content = (repo / "field_notes/overview.md").read_bytes()
    (repo / "field_notes/summary.md").write_bytes(content)
    (repo / "field_notes/overview.md").unlink()
    # 3. Delete denied_embed.txt.
    (repo / "media/denied_embed.txt").unlink()
    # 4. Also leave an untracked scratch file in working tree that mapper MUST NOT read.
    (repo / "uncommitted_scratch.md").write_bytes(b"UNCOMMITTED_SHOULD_NEVER_APPEAR\n")

    _git(repo, "add", "specimens/fern_01.json", "field_notes/summary.md", "field_notes/overview.md", "media/denied_embed.txt")
    _git(repo, "commit", "-m", "fixture: edit, rename, and delete sequence")
    mutated_commit = _git(repo, "rev-parse", "HEAD")
    return {"mutated_commit": mutated_commit}
