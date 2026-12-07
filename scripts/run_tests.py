#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lance toute la suite de tests (utilisé par `make test`).

- Si pytest est installé : délègue à pytest (collecte unittest + fonctions test_*).
- Sinon : unittest discover, PUIS exécution des fonctions `test_*` de niveau module
  (style pytest) sans paramètre, qu'unittest ne collecte pas. Les tests qui
  attendent une fixture pytest sont signalés comme ignorés.
Code de sortie non nul en cas d'échec.
"""
import importlib
import inspect
import os
import sys
import traceback
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.join(BASE_DIR, "tests")


def _run_with_pytest(extra_args):
    import pytest  # noqa: F401

    return pytest.main(["-q", "-p", "no:cacheprovider", TESTS_DIR, *extra_args])


def _run_plain_functions():
    ok, failed, skipped = 0, [], []
    for fname in sorted(os.listdir(TESTS_DIR)):
        if not (fname.startswith("test_") and fname.endswith(".py")):
            continue
        mod_name = fname[:-3]
        module = importlib.import_module(mod_name)
        for name, fn in inspect.getmembers(module, inspect.isfunction):
            if not name.startswith("test_") or fn.__module__ != mod_name:
                continue
            if inspect.signature(fn).parameters:
                skipped.append(f"{mod_name}.{name} (fixture pytest requise)")
                continue
            try:
                fn()
                ok += 1
            except Exception:
                failed.append(f"{mod_name}.{name}\n{traceback.format_exc()}")
    return ok, failed, skipped


def main(argv):
    if BASE_DIR not in sys.path:
        sys.path.insert(0, BASE_DIR)
    if TESTS_DIR not in sys.path:
        sys.path.insert(0, TESTS_DIR)

    try:
        import pytest  # noqa: F401
        return _run_with_pytest(argv)
    except ImportError:
        print("pytest absent : unittest + fonctions de test de style pytest.\n")

    suite = unittest.defaultTestLoader.discover(TESTS_DIR, top_level_dir=TESTS_DIR)
    result = unittest.TextTestRunner(verbosity=1).run(suite)

    ok, failed, skipped = _run_plain_functions()
    print(f"\nFonctions de test (style pytest) : {ok} OK, {len(failed)} échec(s), {len(skipped)} ignorée(s)")
    for s in skipped:
        print(f"  - ignorée : {s}")
    for f in failed:
        print(f"  - ÉCHEC : {f}")

    return 0 if (result.wasSuccessful() and not failed) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
