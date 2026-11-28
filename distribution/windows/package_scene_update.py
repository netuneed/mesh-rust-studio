# SPDX-License-Identifier: GPL-2.0-or-later
"""Build the Windows launcher, scene index and startup module for Work."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "distribution/windows"
TARGET = "x86_64-pc-windows-msvc"


def install_scene_update(out, compiler):
    crate = ROOT / "tools/blend-inspect"
    target_dir = ROOT / "build/scene-index"
    cargo_home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo")).resolve()
    env = os.environ.copy()
    flags = [f"--remap-path-prefix={ROOT}=/project",
             f"--remap-path-prefix={cargo_home}=/cargo",
             f"--remap-path-prefix={Path.home()}=/_user",
             "-C", "target-feature=+crt-static",
             "-C", "link-arg=/PDBALTPATH:blend-inspect.pdb"]
    env["CFLAGS"] = " ".join(filter(None, [env.get("CFLAGS"),
        f'"/pathmap:{cargo_home}=/cargo"', f'"/pathmap:{ROOT}=/project"']))
    env["CC_SHELL_ESCAPED_FLAGS"] = "1"
    original = env.get("CARGO_ENCODED_RUSTFLAGS")
    if original:
        flags.insert(0, original)
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(flags)
    subprocess.run(
        ["rustup", "run", "1.99.0-x86_64-pc-windows-msvc", "cargo", "build", "--locked", "--release", "--target", TARGET,
         "--manifest-path", str(crate / "Cargo.toml"), "--target-dir", str(target_dir)],
        env=env, check=True,
    )
    subprocess.run(
        [str(compiler), "/nologo", "/target:winexe", "/optimize+",
         "/reference:System.Windows.Forms.dll", f"/win32icon:{DIST / 'MeshRustStudio.ico'}",
         f"/out:{out / 'Mesh Rust Studio.exe'}", str(DIST / "PublicLauncher.cs"),
         str(DIST / "ProjectOpenSize.cs")],
        check=True,
    )
    files = {
        "blend-inspect.exe": target_dir / TARGET / "release/blend-inspect.exe",
        "5.3/scripts/startup/blender_rust_scene_copy.py": ROOT / "lab/blender_rust_scene_copy.py",
        "license/blend-inspect-notices.zip": DIST / "runtime/blend-inspect-notices.zip",
    }
    for name, source in files.items():
        path = out / name
        path.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(source, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(exist_ok=False, parents=True)
    install_scene_update(output, args.compiler.resolve(strict=True))
    with ZipFile(Path(str(output) + ".zip"),
                 "x", compression=ZIP_DEFLATED) as archive:
        for path in sorted(output.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(output))


if __name__ == "__main__":
    main()
