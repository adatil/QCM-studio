# SPDX-License-Identifier: AGPL-3.0-or-later
"""Isolation commune : aucun test ne lit ni n'écrit la configuration / les secrets réels.

* ``XDG_CONFIG_HOME`` pointe vers un dossier temporaire (``~/.config/qcm-studio`` intact) ;
* ``XDG_CACHE_HOME`` aussi (``~/.cache/qcm-studio`` intact, y compris l'éventuel ``studio-*.db``
  du mode historique) ;
* ``QCM_STUDIO_SECRETS_BACKEND=file`` : le trousseau système n'est jamais sollicité
  (les tests du trousseau le simulent explicitement).
"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_user_config(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path_factory.mktemp("xdg-config")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(Path(cfg)))
    monkeypatch.setenv("XDG_CACHE_HOME", str(Path(tmp_path_factory.mktemp("xdg-cache"))))
    monkeypatch.setenv("QCM_STUDIO_SECRETS_BACKEND", "file")
