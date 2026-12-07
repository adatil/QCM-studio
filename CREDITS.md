# Crédits — QCM Studio

**QCM Studio** — © 2026 Anthony Datil et contributeurs — `AGPL-3.0-or-later`.
Répartition des licences et audit du moteur LaTeX : voir [`NOTICE.md`](NOTICE.md) (§ 0).

## Composants propres au projet
| Composant | Licence |
|---|---|
| Code Python, interface web, `Makefile`, scripts d'installation | `AGPL-3.0-or-later` ([`LICENSE`](LICENSE)) |
| `core/qcm_engine.sty` (moteur LaTeX autonome) | `LPPL-1.3c` ([`LICENSES/LPPL-1.3c.txt`](LICENSES/LPPL-1.3c.txt)) |
| Banque et classe de démonstration `demo/` | `CC-BY-SA-4.0` ([`demo/README.md`](demo/README.md)) |

## Ressources tierces redistribuées dans ce dépôt
| Ressource | Emplacement | Auteurs | Licence |
|---|---|---|---|
| Inter | `web/static/fonts/inter-latin.woff2` | © 2016 The Inter Project Authors (Rasmus Andersson) | `OFL-1.1` ([texte](LICENSES/OFL-1.1.txt)) |
| JetBrains Mono | `web/static/fonts/jetbrains-mono-latin.woff2` | © 2020 The JetBrains Mono Project Authors | `OFL-1.1` ([texte](LICENSES/OFL-1.1.txt)) |
| htmx | `web/static/vendor/htmx.min.js` | Big Sky Software et contributeurs | `0BSD` ([texte](LICENSES/0BSD.txt)) |
| htmx — extension SSE | `web/static/vendor/htmx-sse.js` | Big Sky Software et contributeurs | `0BSD` ([texte](LICENSES/0BSD.txt)) |
| Alpine.js (build CSP) | `web/static/vendor/alpine-csp.min.js` | © Caleb Porzio et contributeurs | `MIT` ([texte](LICENSES/MIT.txt)) |

## Dépendances installées séparément (non redistribuées)
Bibliothèques Python (`requirements.txt`), installées par `pip`/`uv` avec leurs propres licences :
`numpy` (BSD-3-Clause), `opencv-python` (Apache-2.0 / MIT), `pillow` (MIT-CMU), `pymupdf` (AGPL-3.0 ou licence commerciale Artifex), `pypdf` (BSD-3-Clause), `pyzbar` (MIT), `sympy` (BSD-3-Clause), `matplotlib` (licence PSF-like de Matplotlib), `python-pptx` (MIT), `rapidocr-onnxruntime` (Apache-2.0), `fastapi` (MIT), `uvicorn` (BSD-3-Clause), `jinja2` (BSD-3-Clause), `python-multipart` (Apache-2.0), `httpx` (BSD-3-Clause), `keyring` (MIT).

Outils système appelés en sous-processus : TeX Live / `pdflatex` et ses paquets (LPPL et autres), `zbar`, `tesseract` (Apache-2.0), `poppler-utils` (GPL).

**Auto Multiple Choice** (facultatif, héritage) — © Alexis Bienvenüe et contributeurs, `GPL-2.0-or-later` — <https://www.auto-multiple-choice.net/>. Projet distinct ; QCM Studio n'en contient aucun code et reprend seulement, pour compatibilité, les noms de l'interface LaTeX des banques de questions (`\element`, `question`, `choices`…). Merci à ses auteurs d'avoir popularisé ce format.

> Les licences indiquées pour les dépendances non redistribuées le sont à titre informatif ; seule fait foi la licence publiée par chaque projet.
