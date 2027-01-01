"""Structural checks of the app's modules. Run with python -B -m unittest test_modules.

Nothing here imports the app or its dependencies: the files are read and parsed, so these checks
run everywhere, with or without websockets, sounddevice or Windows."""

import ast
import builtins
import symtable
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

APP_FILES = sorted(path for path in HERE.glob("*.py") if not path.name.startswith("test_"))
TEST_FILES = sorted(HERE.glob("test_*.py"))
APP_MODULES = {path.stem for path in APP_FILES}

# What each new module may import of the app's, beyond the standard library and websockets.
DEPENDENCIES = {"net": {"diagnostics"}, "audio": {"diagnostics"}, "speech": {"net", "audio", "diagnostics"}}

TABLES = {}
DEFINED = {}


def table(path):
    if path not in TABLES:
        TABLES[path] = symtable.symtable(path.read_text(encoding="utf-8"), str(path), "exec")
    return TABLES[path]


def defined_names(module):
    """The names a module defines at its top level: the ones it merely imports do not count."""
    if module not in DEFINED:
        symbols = table(HERE / f"{module}.py").get_symbols()
        DEFINED[module] = {symbol.get_name() for symbol in symbols if symbol.is_assigned() or symbol.is_namespace()}
    return DEFINED[module]


def stray_globals(scope, known):
    """Yield (scope name, name) for each global a child scope uses that known does not cover."""
    for child in scope.get_children():
        for symbol in child.get_symbols():
            name = symbol.get_name()
            if symbol.is_global() and name not in known and not (name.startswith("__") and name.endswith("__")):
                yield child.get_name(), name
        yield from stray_globals(child, known)


def written_names(target):
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        return {name for element in target.elts for name in written_names(element)}
    return set()


def is_self_attribute(node):
    return isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self"


def imported_roots(tree):
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            roots.add(node.module.split(".")[0])
    return roots


class ModuleStructureTests(unittest.TestCase):
    def test_every_imported_name_is_defined_at_the_top_level_of_its_module(self):
        """No re-exports: a name taken from a module is one that module defines itself."""
        for path in APP_FILES + TEST_FILES:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom) or node.level or node.module not in APP_MODULES:
                    continue
                defined = defined_names(node.module)
                for alias in node.names:
                    with self.subTest(file=path.name, line=node.lineno, module=node.module, name=alias.name):
                        self.assertIn(alias.name, defined)

    def test_no_function_uses_a_global_name_the_module_never_defines_or_imports(self):
        for path in APP_FILES:
            module_table = table(path)
            known = set(dir(builtins)) | {symbol.get_name() for symbol in module_table.get_symbols()
                                          if symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace()}
            for scope, name in stray_globals(module_table, known):
                with self.subTest(file=path.name, scope=scope, name=name):
                    self.fail(f"{path.name}: {scope} uses {name}, which the module neither defines nor imports")

    def test_the_chain_classes_only_read_self_attributes_they_define(self):
        """VoiceSession, Microphone, Speakers and Speech read only what they or their methods set."""
        for module, class_name in (("voice", "VoiceSession"), ("audio", "Speakers"),
                                   ("audio", "Microphone"), ("speech", "Speech")):
            tree = ast.parse((HERE / f"{module}.py").read_text(encoding="utf-8"),
                             filename=str(HERE / f"{module}.py"))
            cls = next(node for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.name == class_name)
            known = set()
            for node in cls.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    known.add(node.name)
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        known |= written_names(target)
            for node in ast.walk(cls):
                if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        if is_self_attribute(target):
                            known.add(target.attr)
            for node in ast.walk(cls):
                if is_self_attribute(node) and isinstance(node.ctx, ast.Load):
                    with self.subTest(module=module, class_name=class_name, attribute=node.attr, line=node.lineno):
                        self.assertIn(node.attr, known)

    def test_the_new_modules_import_only_what_the_table_allows(self):
        for module, allowed in DEPENDENCIES.items():
            tree = ast.parse((HERE / f"{module}.py").read_text(encoding="utf-8"),
                             filename=str(HERE / f"{module}.py"))
            extra = imported_roots(tree) - set(sys.stdlib_module_names) - {"websockets"} - allowed
            with self.subTest(module=module):
                self.assertEqual(extra, set())


if __name__ == "__main__":
    unittest.main()