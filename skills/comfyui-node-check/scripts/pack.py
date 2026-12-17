#!/usr/bin/env python3
"""Build a deterministic, clean offline ComfyUI node ZIP and .zip.sha256 sidecar. Python 3.11+."""

import argparse
import hashlib
import os
from pathlib import Path
import stat
import sys
import tomllib
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer is required")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import artifact
import check as checker

_FIXED_TIME = (2020, 1, 1, 0, 0, 0)


def _load_identity(staging: Path) -> tuple[str, str]:
    toml_path = staging / "pyproject.toml"
    if not toml_path.is_file() or toml_path.is_symlink():
        raise ValueError("Missing pyproject.toml at the staging root")
    config = tomllib.loads(artifact.read_file(toml_path, artifact.LIMITS["pyproject.toml"]).decode("utf-8"))
    project = config.get("project") if isinstance(config, dict) else None
    if not isinstance(project, dict):
        raise ValueError("pyproject.toml is missing [project]")
    name = project.get("name")
    version = project.get("version")
    if not isinstance(name, str) or not name.strip() or not isinstance(version, str) or not version.strip():
        raise ValueError("pyproject.toml must set project.name and project.version")
    return name, version


def _preflight_staging(staging: Path, *, strict: bool = False) -> None:
    """Run offline static checks on staging before building the final ZIP."""
    args = argparse.Namespace(
        target=staging, baseline=None, locale=False, offline=True, sha256=None,
        runtime=None, verification=None, dynamic_choice=[], startup=None,
        install=None, smoke=None, index=None, init_evidence=None, evidence=None,
        accept=None, strict=strict, json=False,
    )
    report = checker.run(args)
    if report["status"] != "pass":
        issues = [
            f"{f['level'].upper()} {f['code']} {f['path']}: {f['message']}"
            for f in report["findings"]
            if f["level"] == "error" or (strict and f["level"] == "warning")
        ]
        summary = "; ".join(issues[:5])
        more = f" (+{len(issues) - 5} more)" if len(issues) > 5 else ""
        raise ValueError(f"Staging failed offline pre-pack checks ({len(issues)} issue(s)): {summary}{more}")


def pack_node(staging: Path, out_dir: Path, *, force: bool = False,
              skip_check: bool = False, strict: bool = False) -> tuple[Path, Path, str, str, str]:
    if not staging.is_dir() or staging.is_symlink():
        raise ValueError(f"Staging path must be a real directory: {staging}")
    staging_real = staging.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_real = out_dir.resolve()
    if out_real == staging_real or staging_real in out_real.parents:
        raise ValueError("Output directory must be outside the staging directory")
    if not skip_check:
        _preflight_staging(staging, strict=strict)

    name, version = _load_identity(staging)
    zip_path = out_dir / f"{name}-{version}.zip"
    sha_path = out_dir / f"{name}-{version}.zip.sha256"
    if not force and (zip_path.exists() or sha_path.exists()):
        raise ValueError(f"Output already exists (bump version or pass --force): {zip_path}")

    entries = []
    expanded = 0
    for base, dirs, names in os.walk(staging):
        dirs[:] = sorted(d for d in dirs if d not in artifact.JUNK)
        for fname in sorted(names):
            full = Path(base, fname)
            rel = full.relative_to(staging).as_posix()
            if artifact.is_junk(rel):
                continue
            artifact.check_name(rel)
            st = full.lstat()
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"Refusing link or special file in staging: {rel!r}")
            if rel == "install.py":
                raise ValueError("Remove install.py from staging before packaging")
            if artifact._is_private_file(rel):
                raise ValueError(f"Remove private/credential file from staging: {rel!r}")
            expanded += st.st_size
            if len(entries) >= artifact.MAX_ENTRIES or expanded > artifact.MAX_EXPANDED:
                raise ValueError("Exceeded 20,000 files or 2 GiB expanded size")
            entries.append((rel, full, st.st_mode))

    entries.sort(key=lambda item: item[0])
    tmp_zip = zip_path.with_suffix(".zip.tmp")
    try:
        with ZipFile(tmp_zip, "w", compression=ZIP_DEFLATED, compresslevel=6) as zf:
            for rel, full, mode in entries:
                info = ZipInfo(filename=rel, date_time=_FIXED_TIME)
                info.compress_type = ZIP_DEFLATED
                perm = 0o755 if (mode & 0o111) else 0o644
                info.external_attr = (stat.S_IFREG | perm) << 16
                zf.writestr(info, full.read_bytes())
        if tmp_zip.stat().st_size > artifact.MAX_ARCHIVE:
            raise ValueError("Built ZIP exceeds 512 MiB limit")
        with tmp_zip.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        tmp_zip.replace(zip_path)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise

    sha_path.write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")
    return zip_path, sha_path, digest, name, version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging", type=Path, help="Staged custom node directory")
    parser.add_argument("--out", type=Path, required=True, help="Output directory outside staging")
    parser.add_argument("--force", action="store_true", help="Overwrite existing ZIP and sidecar")
    parser.add_argument("--strict", action="store_true", help="Fail pre-pack checks on warnings too")
    parser.add_argument("--skip-check", action="store_true",
                        help="Skip offline pre-pack check (not recommended for release builds)")
    args = parser.parse_args()
    try:
        zip_path, sha_path, digest, name, version = pack_node(
            args.staging, args.out, force=args.force, skip_check=args.skip_check, strict=args.strict
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"ZIP     {zip_path}")
    print(f"SHA256  {sha_path}")
    print(f"PIN     {name}@{version}#{digest}")


if __name__ == "__main__":
    main()
