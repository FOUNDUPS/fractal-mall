"""Rebuild the edition 2 survey from two pinned Git trees, without checking them out."""

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote


CURRENT = "d7ce4e974226651844945ece38270d609c30c0f0"
CENSUS = "7432d31e5a68544d2bbab6715f02f64b0b5b6f85"
BASE = "https://github.com/FOUNDUPS/Foundups-Agent"
PROJECTIONS = "modules/foundups/pfmall/projections/"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def objects(repo, rev):
    records = git(repo, "ls-tree", "-rz", "--full-tree", rev)
    tree = {}
    for record in records.split(b"\0"):
        if record:
            meta, path = record.split(b"\t", 1)
            tree[path.decode("utf-8")] = meta.split()[2].decode("ascii")
    return tree


def catalog(read):
    page = read("public/member/discovery/catalog.json")
    generation, total = page["generation"], page["total"]
    cards, sizes = [], []
    while True:
        if (page["generation"] != generation or page["page"] != len(sizes)
                or page["total"] != total or not page["items"]):
            raise ValueError("inconsistent discovery sequence")
        sizes.append(len(page["items"]))
        cards.extend(page["items"])
        if not page["next"]:
            break
        expected = "/member/discovery/{}/catalog/{:04d}.json".format(generation, len(sizes))
        if page["next"] != expected or len(cards) >= total:
            raise ValueError("unexpected discovery page")
        page = read("public" + expected)
    if len(cards) != total:
        raise ValueError("incomplete discovery sequence")
    return cards, sizes


def is_skill(path):
    return path.rsplit("/", 1)[-1].casefold() in {"skill.md", "skillz.md"}


def changes(paths, before, after):
    missing = set(paths).difference(before)
    if missing:
        raise ValueError("source path absent from census")
    return {
        "changed_in_place": sum(p in after and before[p] != after[p] for p in set(paths)),
        "missing_now": len(set(paths).difference(after)),
    }


def survey(repo):
    def read(path):
        return json.loads(git(repo, "show", CURRENT + ":" + path))

    before, after = objects(repo, CENSUS), objects(repo, CURRENT)
    registry = read("modules/foundups/foundup_registry.json")["entities"]
    legacy = read("public/member/mall-catalog.json")
    cards, sizes = catalog(read)
    ids = [x["canonical_foundup_id"] for x in cards if x.get("canonical_foundup_id")]
    eligible = {x["foundup_id"] for x in registry if x["public_surface_status"] != "hidden"}
    g = read(PROJECTIONS + "fractal_tile_graph.public.json")
    index = read(PROJECTIONS + "fractal_source_files.public.json")
    if index["source_revision"] != CENSUS or index["git_revision"] != g["git_revision"]:
        raise ValueError("unexpected census or graph revision")
    tiles = g["tiles"]
    if isinstance(tiles, dict):
        tiles = list(tiles.values())
    modules = [x for x in tiles if x["tile_kind"] == "code_module"]
    paths = [v["path_prefix"] + p for v in index["tiles"].values() for p in v["files"]]
    targets = {m["action_target"]["repo_path"] for m in modules}
    folders = {str(parent.as_posix()) for p in before for parent in Path(p).parents}
    if targets.difference(before).difference(folders):
        raise ValueError("module target missing at the census revision")
    skills = sorted(p for p in after if is_skill(p))
    mapped = set(p for p in paths if is_skill(p))
    wre = read("modules/infrastructure/wre_core/skillz/skills_registry_v2.json")["skills"]
    locations = {x["location"].rstrip("/") for x in wre.values()}
    result = {
        "snapshot": CURRENT, "census": CENSUS, "graph_revision": g["git_revision"],
        "discovery": {
            "registry": len(registry), "non_hidden": len(eligible), "legacy": len(legacy),
            "cards_per_page": sizes, "unique_ids": len(set(ids)),
            "duplicate_ids": len(ids) - len(set(ids)), "without_id": len(cards) - len(ids),
            "missing_non_hidden": len(eligible.difference(ids)),
            "outside_non_hidden": len(set(ids).difference(eligible)),
        },
        "graph": {
            "tiles": len(tiles), "kinds": len({x["tile_kind"] for x in tiles}),
            "code_modules": len(modules),
            "modules_with_files": sum(m["tile_id"] in index["tiles"] for m in modules),
            "registry_module_path_matches": sum(r.get("module_path") in targets for r in registry),
            "file_owners": len(index["tiles"]), "distinct_paths": len(set(paths)),
            **changes(paths, before, after),
        },
        "skill_files": {
            "tracked": len(skills), "distinct_blobs": len({after[p] for p in skills}),
            "mapped": len(mapped), "present_before_but_unmapped": len(set(skills).intersection(before) - mapped),
            "added_since_census": len(set(skills).difference(before)),
            "registry_locations": len(locations),
            "mapped_registry_locations": len(locations.intersection(p.rsplit("/", 1)[0] for p in mapped)),
            "registry_labels": dict(Counter(v["promotion_state"] for v in wre.values())),
            **changes(mapped, before, after),
        },
    }
    return result, registry, modules, skills, mapped, locations, folders


def local_index(data):
    """Build on demand. File presence does not authorize release or execution."""
    _, registry, modules, skills, mapped, locations, folders = data
    print("# Internal research index\n")
    print("Local inventory only. A path match is a lead. Verify audience and use separately.\n")
    print("## Registry at " + CURRENT + "\n")
    for row in registry:
        print("- {} · {} · {}".format(row["foundup_id"], row["public_surface_status"],
                                      row.get("module_path") or "external or unresolved"))
    print("\n## Module targets at " + CENSUS + "\n")
    for m in sorted(modules, key=lambda x: x["tile_id"]):
        path = m["action_target"]["repo_path"]
        kind = "tree" if path in folders else "blob"
        print("- [{}]({}/{}/{}/{}) · {}".format(m["tile_id"], BASE, kind, CENSUS,
                                                quote(path), m["parent_tile_id"]))
    print("\n## Definitions at " + CURRENT + "\n")
    for p in skills:
        tags = ["mapped" if p in mapped else "outside earlier index"]
        if p.rsplit("/", 1)[0] in locations:
            tags.append("WRE location")
        print("- [{}]({}/blob/{}/{}) · {}".format(p, BASE, CURRENT, quote(p), ", ".join(tags)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help="Foundups-Agent clone containing both pinned revisions")
    parser.add_argument("--index", action="store_true", help="write the local path inventory instead of aggregate counts")
    args = parser.parse_args()
    try:
        data = survey(args.checkout)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(1, "Cannot reconstruct the pinned survey: {}\n".format(exc))
    if args.index:
        # Keep the Markdown portable when output is redirected on Windows.
        sys.stdout.reconfigure(encoding="utf-8")
        local_index(data)
    else:
        json.dump(data[0], sys.stdout, indent=2, sort_keys=True)
        print()


if __name__ == "__main__":
    main()
