"""Checks for the lab copy. Run with python -B -m unittest test_lab.

LabDataTests runs everywhere: each check runs the app's modules in a subprocess with a temporary
LOCALAPPDATA. LabWindowTests needs Windows, so it is skipped elsewhere."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run_in_subprocess(code, local, lab, mutex=None, strip_keys=False):
    """Run code in a subprocess with this LOCALAPPDATA and return its JSON output."""
    env = dict(os.environ)
    env["LOCALAPPDATA"] = str(local)
    if lab:
        env["WORKSPACE_VOICE_LAB"] = "1"
    else:
        env.pop("WORKSPACE_VOICE_LAB", None)
    if mutex is None:
        env.pop("WORKSPACE_VOICE_MUTEX", None)
    else:
        env["WORKSPACE_VOICE_MUTEX"] = mutex
    if strip_keys:
        env.pop("OPENAI_API_KEY", None)
        env.pop("ELEVEN_LABS_API_KEY", None)
    done = subprocess.run([sys.executable, "-B", "-c", code], env=env, cwd=HERE,
                          capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


def data_values(local, lab):
    """What settings, diagnostics and memory see in a subprocess with this LOCALAPPDATA."""
    code = (
        "import diagnostics, json, memory, settings\n"
        "print(json.dumps({'LAB': settings.LAB, 'NAME': settings.NAME,\n"
        "                   'APP_DATA': str(settings.APP_DATA), 'SETTINGS': str(settings.SETTINGS),\n"
        "                   'VENV': str(settings.VENV), 'LOG_PATH': str(diagnostics.LOG_PATH),\n"
        "                   'MEMORY_FILE': str(memory.MEMORY_FILE)}))\n"
    )
    return run_in_subprocess(code, local, lab)


def window_values(lab, mutex=None):
    """What agent_voice and window see in a subprocess with a temporary LOCALAPPDATA."""
    with tempfile.TemporaryDirectory() as root:
        code = (
            "import agent_voice, json, window\n"
            "print(json.dumps({'MUTEX': agent_voice.MUTEX, 'FOLDER': str(agent_voice.FOLDER),\n"
            "                   'CHOICE': str(window.CHOICE),\n"
            "                   'OWN': agent_voice.is_app_window(agent_voice.NAME, 'TkTopLevel'),\n"
            "                   'FORMS': agent_voice.is_app_window(agent_voice.NAME, 'WindowsForms10.app'),\n"
            "                   'OTHER': agent_voice.is_app_window('Workspace Voice Lab' if not agent_voice.LAB\n"
            "                   else 'Workspace Voice', 'TkTopLevel')}))\n"
        )
        found = run_in_subprocess(code, root, lab, mutex=mutex)
    return root, found


class LabDataTests(unittest.TestCase):
    """Each copy keeps its own data apart, and importing the modules creates nothing."""

    def test_the_lab_has_its_own_data(self):
        with tempfile.TemporaryDirectory() as root:
            local = Path(root)
            found = data_values(local, lab=True)
            self.assertTrue(found["LAB"])
            self.assertEqual(found["NAME"], "Workspace Voice Lab")
            self.assertEqual(Path(found["APP_DATA"]), local / "WorkspaceVoice-Lab")
            self.assertEqual(Path(found["SETTINGS"]), local / "WorkspaceVoice-Lab" / "settings.dat")
            self.assertEqual(Path(found["VENV"]), local / "WorkspaceVoice" / "venv")
            self.assertEqual(Path(found["LOG_PATH"]), local / "WorkspaceVoice-Lab" / "workspace-voice.log")
            self.assertEqual(Path(found["MEMORY_FILE"]), local / "WorkspaceVoice-Lab" / "memories.md")
            self.assertEqual(list(local.iterdir()), [])

    def test_the_normal_app_keeps_its_data(self):
        with tempfile.TemporaryDirectory() as root:
            local = Path(root)
            found = data_values(local, lab=False)
            self.assertFalse(found["LAB"])
            self.assertEqual(found["NAME"], "Workspace Voice")
            self.assertEqual(Path(found["APP_DATA"]), local / "WorkspaceVoice")
            self.assertEqual(Path(found["SETTINGS"]), local / "WorkspaceVoice" / "settings.dat")
            self.assertEqual(Path(found["VENV"]), local / "WorkspaceVoice" / "venv")
            self.assertEqual(Path(found["LOG_PATH"]), local / "WorkspaceVoice" / "workspace-voice.log")
            self.assertEqual(Path(found["MEMORY_FILE"]), local / "WorkspaceVoice" / "memories.md")
            self.assertEqual(list(local.iterdir()), [])

    def test_the_lab_never_touches_the_normal_app(self):
        with tempfile.TemporaryDirectory() as root:
            local = Path(root)
            normal = local / "WorkspaceVoice"
            normal.mkdir()
            (normal / "settings.dat").write_text("normal app", encoding="utf-8")
            (normal / "memories.md").write_text("- a fact", encoding="utf-8")
            code = (
                "import json, memory, settings\n"
                "loaded = settings.load_settings()\n"
                "memory.MemoryStore().save('The lab keeps its own memories.')\n"
                "print(json.dumps({'loaded': loaded, 'APP_DATA': str(settings.APP_DATA),\n"
                "                   'SETTINGS': str(settings.SETTINGS),\n"
                "                   'MEMORY_FILE': str(memory.MEMORY_FILE)}))\n"
            )
            found = run_in_subprocess(code, local, lab=True)
            self.assertEqual(found["loaded"], {})
            self.assertEqual(Path(found["APP_DATA"]), local / "WorkspaceVoice-Lab")
            self.assertFalse(Path(found["SETTINGS"]).exists())
            lab_memories = Path(found["MEMORY_FILE"])
            self.assertTrue(lab_memories.exists())
            self.assertIn("The lab keeps its own memories.", lab_memories.read_text(encoding="utf-8"))
            self.assertNotIn("- a fact", lab_memories.read_text(encoding="utf-8"))
            self.assertEqual((normal / "settings.dat").read_text(encoding="utf-8"), "normal app")
            self.assertEqual((normal / "memories.md").read_text(encoding="utf-8"), "- a fact")
            self.assertEqual(sorted(path.name for path in local.iterdir()), ["WorkspaceVoice", "WorkspaceVoice-Lab"])


@unittest.skipUnless(sys.platform == "win32", "Windows only: agent_voice loads kernel32 and window loads winreg.")
class LabWindowTests(unittest.TestCase):
    """Each copy is its own app: its own mutex, folder and window choice, claiming no other window."""

    def test_the_lab_is_its_own_app(self):
        root, found = window_values(lab=True)
        local = Path(root)
        self.assertEqual(found["MUTEX"], r"Local\WorkspaceVoice-Lab")
        self.assertEqual(Path(found["FOLDER"]), local / "WorkspaceVoice-Lab" / "agent-voice")
        self.assertEqual(Path(found["CHOICE"]), local / "WorkspaceVoice-Lab" / "window.json")
        self.assertTrue(found["OWN"])
        self.assertTrue(found["FORMS"])
        self.assertFalse(found["OTHER"])

    def test_the_normal_app_is_its_own_app(self):
        root, found = window_values(lab=False)
        local = Path(root)
        self.assertEqual(found["MUTEX"], r"Local\WorkspaceVoice")
        self.assertEqual(Path(found["FOLDER"]), local / "WorkspaceVoice" / "agent-voice")
        self.assertEqual(Path(found["CHOICE"]), local / "WorkspaceVoice" / "window.json")
        self.assertTrue(found["OWN"])
        self.assertFalse(found["OTHER"])

    def test_a_set_mutex_name_wins(self):
        for lab in (False, True):
            with self.subTest(lab=lab):
                _, found = window_values(lab=lab, mutex=r"Local\CustomVoice")
                self.assertEqual(found["MUTEX"], r"Local\CustomVoice")

    def test_the_lab_windows_use_the_lab_title(self):
        with tempfile.TemporaryDirectory() as root:
            code = (
                "import classic, gc, json, sys, tkinter as tk, window\n"
                "from types import SimpleNamespace\n"
                "class Events(list):\n"
                "    def __iadd__(self, handler):\n"
                "        self.append(handler)\n"
                "        return self\n"
                "titles = []\n"
                "view = SimpleNamespace(events=SimpleNamespace(closing=Events()), destroy=lambda: None)\n"
                "def create_window(title, *args, **kwargs):\n"
                "    titles.append(title)\n"
                "    return view\n"
                "sys.modules['webview'] = SimpleNamespace(create_window=create_window, start=lambda **options: None)\n"
                "window.run([], [], {}, True)\n"
                "app = None\n"
                "root = tk.Tk()\n"
                "root.withdraw()\n"
                "try:\n"
                "    app = classic.App(root, [], [])\n"
                "    classic_title = root.title()\n"
                "finally:\n"
                "    root.destroy()\n"
                "    app = None\n"
                "    gc.collect()\n"
                "print(json.dumps({'window': titles, 'classic': classic_title}))\n"
            )
            found = run_in_subprocess(code, root, lab=True, strip_keys=True)
            self.assertEqual(found["window"], ["Workspace Voice Lab"])
            self.assertEqual(found["classic"], "Workspace Voice Lab")

    def test_a_lab_copy_reopens_as_a_lab_copy(self):
        with tempfile.TemporaryDirectory() as root:
            local = Path(root)
            python = local / "WorkspaceVoice" / "venv" / "Scripts" / "pythonw.exe"
            python.parent.mkdir(parents=True)
            python.touch()
            code = (
                "import agent_voice, json\n"
                "command, environment = agent_voice.app_command()\n"
                "print(json.dumps({'python': command[0], 'lab': environment.get('WORKSPACE_VOICE_LAB')}))\n"
            )
            found = run_in_subprocess(code, local, lab=True)
            self.assertEqual(Path(found["python"]), python)
            self.assertEqual(found["lab"], "1")

    def test_the_lab_launcher_only_adds_its_variable(self):
        normal = (HERE / "Open Workspace Voice.cmd").read_text(encoding="utf-8")
        lab = (HERE / "Open Workspace Voice Lab.cmd").read_text(encoding="utf-8")
        python_line = 'set "VOICE_PYTHON=%LOCALAPPDATA%\\WorkspaceVoice\\venv\\Scripts\\pythonw.exe"\n'
        self.assertIn(python_line, normal)
        self.assertEqual(lab, normal.replace(python_line, python_line + 'set "WORKSPACE_VOICE_LAB=1"\n', 1))


if __name__ == "__main__":
    unittest.main()
