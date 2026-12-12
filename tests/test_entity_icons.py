"""Offline regression contracts for native state-dependent entity icons."""

import ast
from pathlib import Path
import unittest

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "tapo_local"


def tree(module):
    return ast.parse((COMPONENT / f"{module}.py").read_text(encoding="utf-8"))


def entity_class(module, name):
    return next(node for node in tree(module).body
                if isinstance(node, ast.ClassDef) and node.name == name)


class EntityIconTests(unittest.TestCase):
    def test_stateful_platforms_do_not_override_native_icons(self):
        for module in ("light", "switch", "fan", "lock", "binary_sensor", "entity"):
            with self.subTest(module=module):
                for node in ast.walk(tree(module)):
                    if isinstance(node, ast.Attribute):
                        self.assertFalse(node.attr == "_attr_icon"
                                         and isinstance(node.ctx, ast.Store))
                    if isinstance(node, ast.Name):
                        self.assertFalse(node.id == "_attr_icon"
                                         and isinstance(node.ctx, ast.Store))
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        self.assertNotEqual(node.name, "icon")

    def test_stateful_features_opt_out_of_inherited_icons(self):
        for module, name in (
            ("switch", "_BaseFeatureSwitch"),
            ("binary_sensor", "TPLinkMotionBinarySensor"),
            ("binary_sensor", "TPLinkFeatureBinarySensor"),
        ):
            with self.subTest(entity=name):
                cls = entity_class(module, name)
                flags = [node.value for node in cls.body
                         if isinstance(node, ast.Assign)
                         and any(isinstance(target, ast.Name)
                                 and target.id == "_use_feature_icon"
                                 for target in node.targets)]
                self.assertEqual(len(flags), 1)
                self.assertIsInstance(flags[0], ast.Constant)
                self.assertIs(flags[0].value, False)

    def test_shared_feature_icon_is_conditional_and_enabled_by_default(self):
        cls = entity_class("kasa_feature_entity", "TPLinkKasaFeatureEntity")
        flags = [node.value for node in cls.body
                 if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name)
                         and target.id == "_use_feature_icon"
                         for target in node.targets)]
        self.assertEqual(len(flags), 1)
        self.assertIsInstance(flags[0], ast.Constant)
        self.assertIs(flags[0].value, True)
        assignments = [node for node in ast.walk(cls)
                       if isinstance(node, ast.Assign)
                       and any(isinstance(target, ast.Attribute)
                               and target.attr == "_attr_icon"
                               for target in node.targets)]
        self.assertEqual(len(assignments), 1)
        guards = [node for node in ast.walk(cls)
                  if isinstance(node, ast.If)
                  and ast.unparse(node.test) == "self._use_feature_icon"]
        self.assertEqual(len(guards), 1)
        self.assertIn(assignments[0], guards[0].body)
        self.assertEqual(ast.unparse(assignments[0].value), "feature.icon")


if __name__ == "__main__":
    unittest.main()
