"""Collect notices for the portable build from the installed, locked packages."""
from collections import defaultdict
from pathlib import Path
import json
import re
import subprocess
import sys

SCRIPTS = Path(__file__).resolve().parent
WINDOWS = SCRIPTS.parent


def read(path):
    return path.read_text(encoding="utf-8-sig").strip()


def notices(folder):
    return [read(p) for p in sorted(folder.iterdir()) if p.is_file() and
            p.name.upper().startswith(("LICENSE", "LICENCE", "NOTICE", "COPYING", "COPYRIGHT"))]


def frontend():
    node = WINDOWS / "node_modules"
    pending = [(node, name) for name in json.loads(read(WINDOWS / "package.json"))["dependencies"]]
    seen = set()
    while pending:
        modules, name = pending.pop()
        path = (modules / name).resolve()
        if not (path / "package.json").is_file():
            path = (node / name).resolve()
        if path in seen:
            continue
        seen.add(path)
        package = json.loads(read(path / "package.json"))
        for child in package.get("dependencies", {}):
            parents = [path / "node_modules"] + [p for p in path.parents if p.name == "node_modules"]
            location = next((p for p in parents if (p / child / "package.json").is_file()), node)
            pending.append((location, child))
        texts = notices(path)
        if name.startswith("@tauri-apps/") and not any("Permission is hereby granted" in s for s in texts):
            texts.append(read(SCRIPTS / "notices" / "tauri-plugin.txt"))
        yield name + " " + package["version"], package["license"], texts


def native():
    host = next(s.split(": ", 1)[1] for s in subprocess.check_output(
        ["rustc", "-vV"], encoding="utf8").splitlines() if s.startswith("host: "))
    metadata = json.loads(subprocess.check_output(
        ["cargo", "metadata", "--format-version", "1", "--locked", "--offline",
         "--filter-platform", host, "--features", "tauri/custom-protocol"],
        cwd=WINDOWS / "src-tauri"))
    packages = metadata["packages"]
    for package in packages:
        if package["id"] == metadata["resolve"]["root"]:
            continue
        name, version = package["name"], package["version"]
        texts = notices(Path(package["manifest_path"]).parent)
        if not texts and name == "selectors":
            # Unmodified MPL 2.0 text in the matching cssparser dependency.
            parser = next(p for p in packages if p["name"] == "cssparser" and p["license"] == "MPL-2.0")
            texts.append(read(Path(parser["manifest_path"]).parent / "LICENSE"))
        if not texts:
            family = "webview2-com" if name.startswith("webview2-com") else name
            texts.append(read(SCRIPTS / "notices" / (family + ".txt")))
        yield f"{name} {version}   https://crates.io/crates/{name}/{version}", package["license"], texts


def main(output):
    groups = defaultdict(set)
    for name, license_name, texts in [*frontend(), *native()]:
        if not texts or not all(texts):
            raise ValueError("Missing notice for " + name)
        for text in texts:
            groups[text].add(f"{name}  ({license_name})")
    lines = ["QuotaLens | Dependency licenses and notices", "",
             "Includes build-time dependencies. Each notice applies to its listed components.",
             "Unmodified Rust crate sources are available at the versioned crates.io URLs below.",
             "See also THIRD_PARTY_NOTICES.md and the licenses distributed with Python."]
    for text, components in sorted(groups.items(), key=lambda item: sorted(item[1])):
        lines += ["", "=" * 72, *sorted(components), "", text]
    result = "\n".join(lines) + "\n"
    if re.search(r"(?i)[a-z]:[\\/]users[\\/]", result):
        raise ValueError("Unexpected local profile path in license text")
    with output.open("x", encoding="utf-8", newline="\n") as f:
        f.write(result)
    print("Collected", len(groups), "distinct notice texts")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
