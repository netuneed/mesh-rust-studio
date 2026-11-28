"""Open a scene from a Blender library as a separate, editable project."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, IntProperty, StringProperty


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


def _open_file(path, startup_scene=0):
    if (startup_scene and not bpy.data.is_dirty and not bpy.data.filepath and
            any(scene.as_pointer() == startup_scene for scene in bpy.data.scenes)):
        window = bpy.context.window_manager.windows[0]
        with bpy.context.temp_override(window=window):
            if bpy.ops.wm.open_mainfile(filepath=str(path), use_scripts=False) != {"FINISHED"}:
                raise RuntimeError("Blender could not open the file")
    else:
        env = dict(os.environ, BLENDER_RUST_OPENING_PROJECT="1")
        subprocess.Popen([bpy.app.binary_path, "--disable-autoexec", str(path)], env=env,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _extract_in_background(source, scene_name, startup_scene=0):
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
            _open_file(saved_path, startup_scene)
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
    startup_scene: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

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
            _extract_in_background(source, self.filename, int(self.startup_scene or "0"))
        except OSError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, "Copying the scene. The work file will open in a new Blender window")
        return {"FINISHED"}


class SceneCopyName(bpy.types.PropertyGroup):
    pass


class WM_OT_choose_project_scene(bpy.types.Operator):
    bl_idname = "wm.choose_project_scene"
    bl_label = "Open Blender Project"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    startup_scene: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    names_json: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    choices: CollectionProperty(type=SceneCopyName, options={"HIDDEN", "SKIP_SAVE"})
    scene_name: StringProperty(name="Scene", options={"SKIP_SAVE"})
    mode: EnumProperty(name="Open", items=[
        ("COPY", "Separate Scene", "Create a new file containing the chosen scene and its dependencies"),
        ("FULL", "Entire Project", "Open the original project with all its scenes"),
    ], options={"SKIP_SAVE"})

    def invoke(self, context, event):
        for name in json.loads(self.names_json):
            self.choices.add().name = name
        return context.window_manager.invoke_props_dialog(self, width=470, confirm_text="Open")

    def draw(self, context):
        layout = self.layout
        source = Path(self.filepath)
        layout.label(text=source.name, icon="FILE_BLEND")
        layout.prop(self, "mode", expand=True)
        if self.mode == "FULL":
            layout.label(text="Open the original file with all scenes and workspaces.")
        elif self.choices:
            layout.prop_search(self, "scene_name", self, "choices", text="Scene", icon="SCENE_DATA")
            layout.label(text="Save a new editable file beside the original.")
            if len(self.choices) == 1:
                layout.label(text="This scene still needs all of its objects and dependencies.")
        else:
            layout.label(text="Choose a scene in Blender's library browser.")

    def execute(self, context):
        source = Path(self.filepath)
        try:
            if self.mode == "FULL":
                _open_file(source, int(self.startup_scene or "0"))
            elif self.scene_name and self.scene_name in json.loads(self.names_json):
                _extract_in_background(source, self.scene_name, int(self.startup_scene or "0"))
                self.report({"INFO"}, "Creating the editable scene copy")
            else:
                bpy.ops.wm.open_scene_copy("INVOKE_DEFAULT", directory=str(source / "Scene") + os.sep,
                                           startup_scene=self.startup_scene)
        except (OSError, RuntimeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


def _request_choices(source, startup_scene=0):
    def show(report):
        scenes = report.get("scenes", [])
        active = report.get("active_scene")
        window = bpy.context.window_manager.windows[0]
        with bpy.context.temp_override(window=window, area=window.screen.areas[0]):
            bpy.ops.wm.choose_project_scene("INVOKE_DEFAULT", filepath=str(source),
                names_json=json.dumps(scenes), scene_name=active if active in scenes else next(iter(scenes), ""),
                startup_scene=str(startup_scene))

    helper = Path(bpy.app.binary_path).with_name("blend-inspect.exe")
    output = tempfile.TemporaryFile()
    try:
        process = subprocess.Popen([str(helper), "--scenes", str(source)], stdout=output,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        output.close()
        show({})
        return

    deadline = time.monotonic() + 10

    def poll():
        if process.poll() is None:
            if time.monotonic() > deadline:
                process.kill()
            return 0.1
        try:
            output.seek(0)
            report = json.loads(output.read(4 << 20)) if process.returncode == 0 else {}
            if not isinstance(report, dict) or not isinstance(report.get("scenes"), list):
                report = {}
        except (UnicodeError, ValueError):
            report = {}
        finally:
            output.close()
        show(report)
        return None

    bpy.app.timers.register(poll, first_interval=0.05)


def launch_preflight():
    source = Path(os.environ.pop("BLENDER_RUST_LARGE_PROJECT"))
    # Suppress only the initial splash while this launch is opening a project.
    view = bpy.context.preferences.view
    previous_splash = view.show_splash
    view.show_splash = False

    def ready():
        view.show_splash = previous_splash
        _request_choices(source, bpy.context.scene.as_pointer())
        return None

    bpy.app.timers.register(ready, first_interval=0.1)


class WM_OT_open_project_scenes(bpy.types.Operator):
    bl_idname = "wm.open_project_scenes"
    bl_label = "Open Project or Separate Scene"
    bl_description = "Choose a .blend file and open it in full or extract one editable scene"

    filepath: StringProperty(subtype="FILE_PATH", options={"SKIP_SAVE"})
    filter_glob: StringProperty(default="*.blend;*.blend1", options={"HIDDEN"})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        path = Path(bpy.path.abspath(self.filepath))
        if not path.is_file() or path.suffix.lower() not in {".blend", ".blend1"}:
            self.report({"ERROR"}, "Choose an existing .blend or .blend1 file")
            return {"CANCELLED"}
        _request_choices(path)
        return {"FINISHED"}


def _file_menu(menu, context):
    menu.layout.operator(WM_OT_open_project_scenes.bl_idname, icon="SCENE_DATA")


def _selected_blend(context):
    space = context.space_data
    operator = space.active_operator
    if not operator or operator.bl_idname != "WM_OT_open_mainfile" or not space.params.filename:
        return None
    path = Path(os.fsdecode(space.params.directory)) / space.params.filename
    return path if path.suffix.lower() in {".blend", ".blend1"} else None


class FILE_OT_choose_large_project(bpy.types.Operator):
    bl_idname = "file.choose_large_project"
    bl_label = "Open Project or Separate Scene"
    bl_description = "Choose how to open this file while keeping the current project open"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        path = _selected_blend(context)
        if path is None or not path.is_file():
            return {"CANCELLED"}
        # Close just the native file picker before the options dialog opens.
        if bpy.ops.file.cancel() != {"FINISHED"}:
            return {"CANCELLED"}
        bpy.app.timers.register(lambda: _request_choices(path), first_interval=0.1)
        return {"FINISHED"}


def _browser_options(panel, context):
    if _selected_blend(context):
        panel.layout.operator(FILE_OT_choose_large_project.bl_idname, icon="SCENE_DATA")


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file.append(_file_menu)
    bpy.types.FILEBROWSER_PT_directory_path.append(_browser_options)


def unregister():
    bpy.types.FILEBROWSER_PT_directory_path.remove(_browser_options)
    bpy.types.TOPBAR_MT_file.remove(_file_menu)
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)


_CLASSES = (SceneCopyName, WM_OT_open_scene_copy, WM_OT_choose_project_scene,
            WM_OT_open_project_scenes, FILE_OT_choose_large_project)


if __name__ == "__main__":
    _worker(sys.argv[sys.argv.index("--") + 1:])
