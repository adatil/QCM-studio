#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Client HTTP léger pour l'API Albert (DINUM / État français, compatible OpenAI).

Point unique pour les appels texte et vision/OCR vers Albert API :
- Configuration de l'URL et des modèles via core/config.py ;
- Clé secrète lue exclusivement depuis ALBERT_API_KEY (os.environ ou .env),
  jamais journalisée ni exposée dans les messages d'erreur ;
- Aucune dépendance externe (urllib de la bibliothèque standard uniquement).
"""

import base64
import json
import mimetypes
import os
import time
import urllib.error
import urllib.request

from core import ai_cli, config

DEFAULT_TIMEOUT_S = 120


class AlbertApiError(RuntimeError):
    """Échec d'un appel à l'API Albert (clé absente, erreur HTTP ou réponse vide)."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def _default_api_key():
    """Clé Albert : stockage sécurisé de Paramètres (core.secrets), sinon ALBERT_API_KEY historique.

    Même résolution que le connecteur unifié (``llm_openai_compat.profile_api_key``).
    """
    try:
        from core import llm_openai_compat

        return llm_openai_compat.profile_api_key("albert") or ""
    except Exception:
        return config.albert_api_key() or ""


def albert_available():
    """Retourne True si une clé Albert est configurée (Paramètres ou ALBERT_API_KEY)."""
    return bool(_default_api_key())


def _encode_image_data_url(path):
    mime, _ = mimetypes.guess_type(path)
    if not mime or not mime.startswith("image/"):
        mime = "image/png"
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _extract_message_text(body):
    """Extrait le texte de réponse d'une payload /v1/chat/completions."""
    choices = body.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return ""
    msg = choices[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(p for p in parts if p).strip()
    return ""


def chat_completion(
    prompt,
    *,
    model=None,
    image_paths=(),
    temperature=0.0,
    max_tokens=None,
    timeout=DEFAULT_TIMEOUT_S,
    strip_fences=False,
    base_url=None,
    api_key=None,
):
    """Appelle POST {base_url}/chat/completions sur Albert API.

    Retourne un tuple `(texte, libellé_moteur)`.
    """
    key = (api_key if api_key is not None else _default_api_key()).strip()
    if not key:
        raise AlbertApiError(
            "Clé API Albert absente. Ajoutez ALBERT_API_KEY=... dans le fichier .env à la racine du projet."
        )

    url_root = (base_url or config.albert_base_url()).strip().rstrip("/")
    chosen_model = (model or config.albert_generation_model()).strip()

    if image_paths:
        content = [{"type": "text", "text": prompt}]
        for img_path in image_paths:
            if not img_path or not os.path.exists(img_path):
                continue
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": _encode_image_data_url(img_path)},
                }
            )
    else:
        content = prompt

    payload = {
        "model": chosen_model,
        "temperature": temperature,
        "messages": [{"role": "user", "content": content}],
    }
    if max_tokens is not None:
        payload["max_tokens"] = int(max_tokens)

    req = urllib.request.Request(
        f"{url_root}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    max_retries = 2
    for attempt in range(max_retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            break
        except urllib.error.HTTPError as he:
            err_body = ""
            try:
                err_body = he.read().decode("utf-8", errors="replace")[:400]
            except Exception:
                pass
            if he.code == 429 and attempt < max_retries:
                retry_after = 0.0
                try:
                    retry_after = float((he.headers or {}).get("Retry-After") or 0)
                except (TypeError, ValueError):
                    retry_after = 0.0
                delay = min(max(retry_after, 3.0 * (attempt + 1)), 20.0)
                time.sleep(delay)
                continue
            if he.code in (401, 403):
                raise AlbertApiError(
                    f"Authentification Albert API refusée (HTTP {he.code}). Vérifiez ALBERT_API_KEY dans .env.",
                    status_code=he.code,
                ) from he
            if he.code == 404:
                raise AlbertApiError(
                    f"Modèle Albert '{chosen_model}' introuvable (HTTP 404) : {err_body or he}",
                    status_code=he.code,
                ) from he
            if he.code == 429:
                raise AlbertApiError(
                    f"Limite de requêtes Albert API atteinte (HTTP 429) : {err_body or he}",
                    status_code=he.code,
                ) from he
            raise AlbertApiError(
                f"Erreur Albert API HTTP {he.code} : {err_body or he}",
                status_code=he.code,
            ) from he
        except TimeoutError as exc:
            if chosen_model == "openweight-large":
                return chat_completion(
                    prompt,
                    model="openweight-medium",
                    image_paths=image_paths,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=min(int(timeout), 60),
                    strip_fences=strip_fences,
                    base_url=base_url,
                    api_key=api_key,
                )
            raise AlbertApiError(
                f"Le délai de l'API Albert ({timeout}s) a expiré pour le modèle {chosen_model}."
            ) from exc
        except Exception as exc:
            raise AlbertApiError(
                f"Erreur réseau lors de l'appel Albert API ({chosen_model}) : {exc}"
            ) from exc

    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise AlbertApiError(f"Réponse JSON invalide d'Albert API : {raw[:200]}") from exc

    text = _extract_message_text(body)
    if strip_fences:
        text = ai_cli.strip_code_fences(text)
    if not text:
        raise AlbertApiError(f"Albert API ({chosen_model}) a renvoyé une réponse vide.")

    return text, f"Albert API ({chosen_model})"
