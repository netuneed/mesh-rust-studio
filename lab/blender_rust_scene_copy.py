"""Open a scene from a Blender library as a separate, editable project."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import bpy
from bpy.props import BoolProperty, IntProperty, StringProperty


def _publish(staged, source, scene_name):
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", scene_name).strip(" .") or "Scene"
    stem = f"{source.stem[:70]} - {label[:70]}"
    serial = 1
    while True:
        suffix = "" if serial == 1 else f" ({serial})"
        destination = source.with_name(f"{stem}{suffix}.blend")
        try:
            # Both operations fail if another process already published this name.
            if os.name == "nt":
                staged.rename(destination)
            else:
                os.link(staged, destination)
            return destination
        except FileExistsError:
            serial += 1


def _create_copy(source, scene_name):
    if not bpy.app.background or bpy.app.autoexec:
        raise RuntimeError("A background Blender with Python auto-execution disabled is required")
    if source.suffix.lower() not in {".blend", ".blend1"} or not source.is_file():
        raise ValueError("Choose an existing Blender project")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.preferences.filepaths.save_version = 0
    placeholder = bpy.context.scene
    placeholder.name = "__Scene Copy Startup__"
    fd, tmp = tempfile.mkstemp(dir=source.parent, prefix=".scene-copy-", suffix=".blend")
    os.close(fd)
    staged = Path(tmp)
    try:
        # Establish a base path before Append rebases relative images and linked libraries.
        if bpy.ops.wm.save_as_mainfile(filepath=tmp) != {"FINISHED"}:
            raise RuntimeError("Could not initialize a work file beside the source")
        with bpy.data.libraries.load(str(source), link=False, relative=True) as (available, requested):
            if scene_name not in available.scenes:
                raise ValueError(f"Scene no longer present in the source: {scene_name}")
            requested.scenes = [scene_name]
        scene = requested.scenes[0]
        if scene is None:
            raise RuntimeError("Blender could not append the selected scene")
        for window in bpy.context.window_manager.windows:
            window.scene = scene
        bpy.data.scenes.remove(placeholder)
        scene.name = scene_name
        if bpy.ops.wm.save_as_mainfile(filepath=tmp, compress=True) != {"FINISHED"}:
            raise RuntimeError("Could not save the scene copy")
        return _publish(staged, source, scene_name)
    finally:
        staged.unlink(missing_ok=True)
        Path(tmp + "@").unlink(missing_ok=True)


def _worker(arguments):
    source, scene_name, result = arguments
    try:
        path = _create_copy(Path(source), scene_name)
        message = {"path": str(path)}
    except Exception as error:
        Path(result).write_text(json.dumps({"error": str(error)}), encoding="utf-8")
        raise
    Path(result).write_text(json.dumps(message), encoding="utf-8")


def _extract_in_background(source, scene_name):
    status = tempfile.TemporaryDirectory(prefix="scene-copy-")
    result = Path(status.name) / "result.json"
    try:
        process = subprocess.Popen([
            bpy.app.binary_path, "--background", "--factory-startup", "--offline-mode",
            "--disable-autoexec", "--python-exit-code", "1", "--python", __file__,
            "--", str(source), scene_name, str(result),
        ], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        status.cleanup()
        raise

    def finish():
        if process.poll() is None:
            return 0.5
        saved_path = None
        try:
            report = json.loads(result.read_text(encoding="utf-8")) if result.is_file() else {}
            if process.returncode or "path" not in report:
                raise RuntimeError(report.get("error") or f"Blender exited with code {process.returncode}")
            saved_path = report["path"]
            env = dict(os.environ, BLENDER_RUST_OPENING_PROJECT="1")
            subprocess.Popen([bpy.app.binary_path, "--disable-autoexec", saved_path], env=env,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, ValueError, RuntimeError) as error:
            message = str(error)
            if saved_path:
                message = f"Copy saved at {saved_path}. {message}"
            print(f"Scene copy: {message}")
            bpy.context.window_manager.popup_menu(
                lambda menu, ctx: menu.layout.label(text=message),
                title="Could not open scene copy", icon="ERROR",
            )
        finally:
            status.cleanup()
        return None

    bpy.app.timers.register(finish, first_interval=0.5, persistent=True)


class WM_OT_open_scene_copy(bpy.types.Operator):
    bl_idname = "wm.open_scene_copy"
    bl_label = "Open Scene as Separate Project"
    bl_description = "Browse into a .blend file, open Scene, and select a scene to copy beside the source"

    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})
    filename: StringProperty(subtype="FILE_NAME", options={"HIDDEN", "SKIP_SAVE"})
    # These are the same file-selector settings as Blender's built-in Append operator.
    filemode: IntProperty(default=1, options={"HIDDEN"})
    filter_blender: BoolProperty(default=True, options={"HIDDEN"})
    filter_backup: BoolProperty(default=True, options={"HIDDEN"})
    filter_blenlib: BoolProperty(default=True, options={"HIDDEN"})
    filter_folder: BoolProperty(default=True, options={"HIDDEN"})
    link: BoolProperty(options={"HIDDEN"})
    autoselect: BoolProperty(options={"HIDDEN"})
    active_collection: BoolProperty(options={"HIDDEN"})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        group = Path(bpy.path.abspath(self.directory))
        source = group.parent
        if group.name != "Scene" or not self.filename or not source.is_file():
            self.report({"ERROR"}, "Browse into the .blend file, open the Scene folder and select a scene")
            return {"CANCELLED"}
        try:
            _extract_in_background(source, self.filename)
        except OSError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, "Copying the scene. The work file will open in a new Blender window")
        return {"FINISHED"}


def _file_menu(menu, context):
    menu.layout.operator(WM_OT_open_scene_copy.bl_idname, icon="SCENE_DATA")


def register():
    bpy.utils.register_class(WM_OT_open_scene_copy)
    bpy.types.TOPBAR_MT_file.append(_file_menu)


def unregister():
    bpy.types.TOPBAR_MT_file.remove(_file_menu)
    bpy.utils.unregister_class(WM_OT_open_scene_copy)


if __name__ == "__main__":
    _worker(sys.argv[sys.argv.index("--") + 1:])
