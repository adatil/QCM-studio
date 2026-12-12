# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fabrique de l'application FastAPI de QCM Studio (interface Web locale)."""

from __future__ import annotations

import logging
import shutil
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from core.paths import bank_root, code_root, legacy_mode_warning, resolve_paths, workspace_root
from web.jobs import JobManager
from web.routers import bank as bank_router
from web.routers import classes as classes_router
from web.routers import conception as conception_router
from web.routers import correction as correction_router
from web.routers import jobs as jobs_router
from web.routers import privacy as privacy_router
from web.routers import settings as settings_router
from web.routers import tracking as tracking_router
from web.routers.privacy import PrivacyState
from web.security import SecurityMiddleware, auth_router, generate_session_token
from web.services import settings_service

__all__ = ["NAV_ITEMS", "create_app", "licence_notice"]

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = WEB_DIR.parent
STATIC_DIR = WEB_DIR / "static"
TEMPLATES_DIR = WEB_DIR / "templates"
LICENSE_FILE = PROJECT_ROOT / "LICENSE"

LICENCE_HEADER = """\
QCM Studio · AGPL-3.0-or-later
© 2026 Anthony Datil et contributeurs

QCM Studio est un logiciel libre : vous pouvez le redistribuer et/ou le modifier selon les
termes de la GNU Affero General Public License, version 3 ou (à votre choix) toute version
ultérieure. Il est fourni SANS AUCUNE GARANTIE.

Accès au code source (AGPL-3.0, article 13) : le code source complet correspondant à cette
instance est le dossier d'installation de l'application (fichiers LICENSE, NOTICE.md,
CREDITS.md et LICENSES/). Si vous rendez une version MODIFIÉE accessible à d'autres
personnes via un réseau, vous devez leur proposer son code source.

Autres licences : core/qcm_engine.sty (LPPL-1.3c), banque de démonstration demo/
(CC-BY-SA-4.0), polices Inter et JetBrains Mono (OFL-1.1), htmx (0BSD), Alpine.js (MIT).
QCM Studio est distinct d'Auto Multiple Choice (© Alexis Bienvenüe et contributeurs,
GPL-2.0-or-later) et n'en contient aucun code.

Les sujets, corrigés et exports produits avec QCM Studio appartiennent à leur auteur.
"""


def licence_notice() -> str:
    """Texte servi par ``/licence`` : avis de licence suivi du texte intégral de l'AGPL s'il est présent."""
    try:
        full_text = LICENSE_FILE.read_text(encoding="utf-8")
    except OSError:
        full_text = "Texte intégral : https://www.gnu.org/licenses/agpl-3.0.txt\n"
    return f"{LICENCE_HEADER}\n{'=' * 72}\n\n{full_text}"


def warn_legacy_mode(base_dir: Path | None) -> str | None:
    """Avertit au démarrage si l'interface tourne en mode historique (espace = dépôt applicatif)
    alors qu'un espace de travail configuré (``config.json`` → ``workspace``) ou ``~/QCM-Studio``
    existe. Ne fait rien si ``base_dir`` désigne un autre dossier (tests, espace explicite)."""
    if base_dir is not None and Path(base_dir).resolve() != code_root():
        return None
    paths = resolve_paths()
    if base_dir is not None and not paths.legacy:
        # base_dir forcé sur le dépôt : même risque que le mode historique.
        paths = replace(paths, workspace=paths.app, legacy=True)
    message = legacy_mode_warning(paths, log=False, bank=bank_root(base_dir) if base_dir else None)
    if message:
        logger.warning("Démarrage de QCM Studio — %s", message)
    return message

# (slug, libellé, icône, description) — rail de navigation principal.
NAV_ITEMS: tuple[tuple[str, str, str, str], ...] = (
    ("conception", "Conception", "✎", "Composer un sujet à partir de la banque de questions."),
    ("banque", "Banque", "▤", "Explorer, créer et modifier les questions de la banque (sans LaTeX)."),
    ("correction", "Correction", "✓", "Traiter les scans et calculer les notes."),
    ("suivi", "Suivi", "◐", "Résultats, statistiques et exports par classe."),
    ("classes", "Classes", "👥", "Gérer les classes, élèves CSV Pronote et niveaux."),
    ("parametres", "Paramètres", "⚙", "Moteurs d'IA, confidentialité et préférences."),
)


def create_app(
    base_dir: Path | None = None,
    session_token: str | None = None,
    allow_testserver: bool = False,
    preview_dir: Path | None = None,
    config_dir: Path | None = None,
) -> FastAPI:
    """Construit l'application ; ``allow_testserver`` n'est destiné qu'aux tests.

    ``config_dir`` : dossier de configuration utilisateur (réglages IA, ``secrets.env``) ;
    par défaut ``core.paths.resolve_paths().config_dir`` (``~/.config/qcm-studio``).

    ``preview_dir`` : dossier des aperçus PDF/WebP ; par défaut un dossier temporaire
    dédié (``amc_web_preview_*``) supprimé à l'arrêt du serveur.
    """
    token = session_token or generate_session_token()
    job_manager = JobManager(max_workers=2)
    owns_preview_dir = preview_dir is None
    if preview_dir is None:
        preview_root = Path(tempfile.mkdtemp(prefix="amc_web_preview_"))
    else:
        preview_root = Path(preview_dir).resolve()
        preview_root.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            job_manager.shutdown(wait=False)
            if owns_preview_dir:
                shutil.rmtree(preview_root, ignore_errors=True)

    app = FastAPI(
        title="QCM Studio",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.base_dir = Path(base_dir).resolve() if base_dir else workspace_root()
    warn_legacy_mode(base_dir)
    app.state.job_manager = job_manager
    app.state.preview_dir = preview_root
    app.state.privacy_state = PrivacyState()
    app.state.session_token = token
    app.state.config_dir = Path(config_dir).resolve() if config_dir else None

    app.add_middleware(SecurityMiddleware, session_token=token, allow_testserver=allow_testserver)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    templates = Jinja2Templates(directory=TEMPLATES_DIR)
    # Thème / densité / bannière de premier démarrage lus dans la configuration à chaque page :
    # l'apparence choisie survit au port aléatoire (--port 0), contrairement à localStorage.
    templates.env.globals["ui_prefs"] = settings_service.ui_template_context
    app.state.templates = templates

    app.include_router(auth_router)
    app.include_router(jobs_router.router)
    app.include_router(privacy_router.router)
    app.include_router(conception_router.router)
    app.include_router(bank_router.router)
    app.include_router(correction_router.router)
    app.include_router(tracking_router.router)
    app.include_router(classes_router.router)
    app.include_router(settings_router.router)

    @app.get("/", include_in_schema=False)
    async def index() -> RedirectResponse:
        return RedirectResponse("/conception", status_code=303)

    @app.get("/licence", include_in_schema=False)
    async def licence() -> PlainTextResponse:
        """Avis de licence et offre de code source (AGPL-3.0-or-later, article 13)."""
        return PlainTextResponse(licence_notice())

    def _make_page(slug: str, title: str, icon: str, description: str) -> None:
        async def page(request: Request) -> HTMLResponse:
            return templates.TemplateResponse(
                request,
                "pages/placeholder.html",
                {
                    "nav_items": NAV_ITEMS,
                    "active": slug,
                    "page_title": title,
                    "page_icon": icon,
                    "page_description": description,
                },
            )

        page.__name__ = f"page_{slug}"
        app.add_api_route(f"/{slug}", page, methods=["GET"], response_class=HTMLResponse, include_in_schema=False)

    real_pages = {"conception", "banque", "correction", "suivi", "classes", "parametres"}  # pages fournies par leurs routeurs dédiés
    for item in NAV_ITEMS:
        if item[0] not in real_pages:
            _make_page(*item)

    return app
