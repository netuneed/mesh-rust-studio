"""Exercise Work's native file picker, background extraction and new project window."""

import argparse
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback
from types import SimpleNamespace


MODULE_DIR = Path(__file__).resolve().parents[1] / "lab"


def fixture(bpy, root):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    unrelated = bpy.context.scene
    unrelated.name = "Unrelated"
    unrelated.collection.objects.link(bpy.data.objects.new("Unused", None))
    target = bpy.data.scenes.new("Selected")
    target.render.resolution_x = 1360
    kept = bpy.data.objects.new("Kept", None)
    target.collection.objects.link(kept)
    material = bpy.data.materials.new("Linked material")
    library = root / "materials.blend"
    bpy.data.libraries.write(str(library), {material})
    bpy.data.materials.remove(material)
    with bpy.data.libraries.load(str(library), link=True) as (available, requested):
        requested.materials = ["Linked material"]
    kept["material"] = requested.materials[0]

    image = bpy.data.images.new("Relative", width=4, height=4)
    (root / "maps").mkdir()
    image.save_render(filepath=str(root / "maps/external.png"))
    image.source = "FILE"
    image.filepath = "//maps/external.png"
    kept["image"] = image
    code = bpy.data.texts.new("embedded.py")
    code.write(f"from pathlib import Path\nPath({str(root / 'EXECUTED')!r}).touch()")
    code.use_module = True
    kept["code"] = code
    bpy.ops.wm.save_as_mainfile(filepath=str(root / "source.blend"))
    bpy.ops.file.make_paths_relative()
    bpy.ops.wm.save_mainfile()


def probe_copy(bpy, root):
    assert Path(bpy.data.filepath) == root / "source - Selected (2).blend"
    assert list(bpy.data.scenes.keys()) == ["Selected"]
    assert bpy.context.scene.render.resolution_x == 1360
    assert list(bpy.data.objects.keys()) == ["Kept"]
    image = bpy.data.objects["Kept"]["image"]
    assert image.filepath.startswith("//") and image.size[0] == 4
    assert Path(bpy.path.abspath(image.filepath)).resolve() == root / "maps/external.png"
    assert bpy.data.objects["Kept"]["code"].use_module
    library = bpy.data.objects["Kept"]["material"].library
    assert library and Path(bpy.path.abspath(library.filepath)).resolve() == root / "materials.blend"
    assert not bpy.app.autoexec and not (root / "EXECUTED").exists()
    bpy.data.objects["Kept"].location.x = 1.25
    assert bpy.ops.wm.save_mainfile() == {"FINISHED"}
    (root / "child.ok").touch()
    bpy.ops.wm.quit_blender()


def reopen_copy(bpy, root):
    assert bpy.data.objects["Kept"].location.x == 1.25
    assert not (root / "EXECUTED").exists()


def test_picker(bpy, root):
    sys.path.append(str(MODULE_DIR))
    import blender_rust_scene_copy as module

    if not hasattr(bpy.types, "WM_OT_open_scene_copy"):
        module.register()
    real_popen = subprocess.Popen

    def instrument_new_window(args, **kwargs):
        if "--background" not in args:
            args += ["--python", __file__, "--", "probe", str(root)]
        return real_popen(args, **kwargs)

    module.subprocess = SimpleNamespace(Popen=instrument_new_window,
                                        CREATE_NO_WINDOW=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    scene = bpy.context.scene
    scene["unsaved"] = True
    original_filepath = bpy.data.filepath
    state = "invoke"
    deadline = time.monotonic() + 65

    def advance():
        nonlocal state
        try:
            assert time.monotonic() < deadline, f"Timed out in {state}"
            windows = bpy.context.window_manager.windows
            if state == "invoke":
                with bpy.context.temp_override(window=windows[0], area=windows[0].screen.areas[0]):
                    status = bpy.ops.wm.open_scene_copy("INVOKE_DEFAULT",
                        directory=str(root / "source.blend/Scene") + os.sep, filename="Selected")
                assert status == {"RUNNING_MODAL"}, status
                state = "browse"
                return 1.0
            if state == "browse":
                for window in windows:
                    for area in window.screen.areas:
                        if area.type == "FILE_BROWSER" and area.spaces.active.params:
                            params = area.spaces.active.params
                            assert os.fsdecode(params.directory).rstrip("/\\").endswith("Scene")
                            assert params.filename == "Selected"
                            region = next(r for r in area.regions if r.type == "WINDOW")
                            with bpy.context.temp_override(window=window, area=area, region=region):
                                assert bpy.ops.file.execute() == {"FINISHED"}
                            state = "worker and new window"
                            return 0.2
            if (root / "child.ok").exists():
                assert bpy.context.scene == scene and scene["unsaved"] and bpy.data.filepath == original_filepath
                (root / "picker.ok").touch()
                bpy.ops.wm.quit_blender()
                return None
        except Exception:
            (root / "failure.txt").write_text(traceback.format_exc(), encoding="utf-8")
            bpy.ops.wm.quit_blender()
            return None
        return 0.2

    bpy.app.timers.register(advance, first_interval=0.5)


def run(blender, root):
    root.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, BLENDER_USER_RESOURCES=str(root / "profile"),
               TEMP=str(root), TMP=str(root))
    common = [str(blender), "--factory-startup", "--offline-mode", "--disable-autoexec"]
    worker = ["--python-exit-code", "1", "--python", __file__, "--"]
    log = root / "test.log"
    with log.open("wb") as stream:
        def call(args, check=True):
            return subprocess.run(args, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL, timeout=80, check=check)

        call(common + ["-b", *worker, "fixture", str(root)])
        source = root / "source.blend"
        initial_hash = sha256(source.read_bytes()).digest()
        occupied = root / "source - Selected.blend"
        occupied.write_bytes(b"existing file")
        call(common + [*worker, "picker", str(root)])
        failure = root / "failure.txt"
        assert (root / "picker.ok").exists(), failure.read_text() if failure.exists() else log
        call(common + ["-b", str(root / "source - Selected (2).blend"), *worker, "reopen", str(root)])
        result = root / "missing.json"
        failed = call(common + ["-b", "--python-exit-code", "12", "--python",
                      str(MODULE_DIR / "blender_rust_scene_copy.py"), "--",
                      str(source), "Absent", str(result)], check=False)
        assert failed.returncode == 12 and "Absent" in result.read_text()
        assert not list(root.glob(".scene-copy-*"))
        assert sha256(source.read_bytes()).digest() == initial_hash
        assert occupied.read_bytes() == b"existing file"
    print(f"Scene picker, editable copy, paths, autoexec, collisions, failure, and original window passed. {log}")


if __name__ == "__main__":
    if "--" in sys.argv:
        import bpy
        mode, directory = sys.argv[sys.argv.index("--") + 1:]
        {"fixture": fixture, "picker": test_picker, "probe": probe_copy,
         "reopen": reopen_copy}[mode](bpy, Path(directory))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("blender", type=Path)
        parser.add_argument("--output", type=Path)
        args = parser.parse_args()
        run(args.blender.resolve(strict=True), (args.output or Path(tempfile.mkdtemp(prefix="scene-test-"))).resolve())
