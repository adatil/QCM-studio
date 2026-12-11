# SPDX-License-Identifier: AGPL-3.0-or-later
"""Automatisation navigateur (Playwright + Chrome) pour synchroniser une évaluation avec Éléa (Moodle).

Permet de :
1. Créer un Devoir Éléa avec les bons réglages (feuille d'évaluation hors-ligne + fichiers de feedback).
2. Télécharger la feuille d'évaluation CSV depuis Éléa.
3. Uploader la feuille de notes complétée (elea_notes_import.csv) et le ZIP des copies (elea_copies_feedback.zip).

Utilise un profil Chrome persistant dans data/elea_chrome_profile afin de conserver
la session ENT / CAS entre deux utilisations.
"""

import json
import os
import re
from urllib.parse import parse_qs, urlparse


def parse_elea_url(url):
    """Analyse une URL de cours ou de devoir Éléa/Moodle.

    Retourne un dict :
        {"base_url": str, "host": str, "kind": "course"|"assign", "id": str, "section": str}
    """
    raw = (url or "").strip()
    if not raw:
        raise ValueError("URL Éléa vide.")
    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"URL Éléa invalide : {raw}")

    base_url = f"{parsed.scheme}://{parsed.netloc}"
    qs = parse_qs(parsed.query)
    item_id = (qs.get("id") or [""])[0].strip()
    section = (qs.get("section") or [""])[0].strip()
    if not section and parsed.fragment:
        m_sec = re.search(r"section-(\d+)", parsed.fragment)
        if m_sec:
            section = m_sec.group(1)
    section = section or "0"

    if "/mod/assign/" in parsed.path and item_id:
        kind = "assign"
    elif "/course/section.php" in parsed.path and item_id:
        kind = "section"
    elif "/course/" in parsed.path and item_id:
        kind = "course"
    else:
        raise ValueError(
            "L'URL doit pointer vers un cours Éléa (/course/view.php?id=...), "
            "une section (/course/section.php?id=...) ou un devoir (/mod/assign/view.php?id=...)."
        )

    return {
        "base_url": base_url,
        "host": parsed.netloc.lower(),
        "kind": kind,
        "id": item_id,
        "section": section,
        "url": raw,
    }


def _launch_chrome_context(playwright_inst, profile_dir):
    """Lance un contexte Chrome persistant en privilégiant Google Chrome système."""
    os.makedirs(profile_dir, exist_ok=True)
    common_kwargs = {
        "user_data_dir": profile_dir,
        "headless": False,
        "accept_downloads": True,
        "args": ["--disable-blink-features=AutomationControlled"],
    }
    try:
        return playwright_inst.chromium.launch_persistent_context(
            channel="chrome", **common_kwargs
        )
    except Exception:
        for exe in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/snap/bin/chromium"):
            if os.path.exists(exe):
                return playwright_inst.chromium.launch_persistent_context(
                    executable_path=exe, **common_kwargs
                )
        return playwright_inst.chromium.launch_persistent_context(**common_kwargs)


def _is_login_page(page, expected_host):
    cur_url = (page.url or "").lower()
    parsed = urlparse(cur_url)
    host = parsed.netloc.lower()
    if host and host != expected_host:
        return True
    if "/login/" in parsed.path or "cas/login" in cur_url or "auth" in parsed.path:
        return True
    try:
        if page.locator("input[type='password']").count() > 0:
            return True
    except Exception:
        pass
    return False


def _navigate_and_wait_moodle(page, url, expected_host, status_cb=None, login_timeout_ms=180_000):
    """Navigue vers une URL Moodle et attend la fin d'une éventuelle connexion ENT."""
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    if _is_login_page(page, expected_host):
        if status_cb:
            status_cb("Connexion ENT / Éléa requise dans la fenêtre Chrome...")
        page.wait_for_function(
            """(expectedHost) => {
                const u = window.location;
                return u.hostname.toLowerCase() === expectedHost
                    && !u.pathname.includes('/login/')
                    && !document.querySelector('input[type="password"]');
            }""",
            arg=expected_host,
            timeout=login_timeout_ms,
        )
        page.wait_for_load_state("domcontentloaded", timeout=30_000)
        # Après redirection SSO/CAS, l'ENT renvoie parfois sur /my/ ou perd l'ancre/paramètres :
        # on ré-ouvre explicitement l'URL cible une fois la session authentifiée.
        target_path = urlparse(url).path
        if urlparse(page.url).path != target_path or (urlparse(url).fragment and urlparse(url).fragment not in page.url):
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)


def _set_checkbox(page, selector, checked):
    loc = page.locator(selector)
    if loc.count() == 0:
        return False
    el = loc.first
    try:
        if not el.is_visible():
            return False
        is_checked = el.is_checked()
        if bool(is_checked) != bool(checked):
            el.set_checked(bool(checked))
        return True
    except Exception:
        return False


def _upload_via_moodle_filepicker(page, file_path, status_cb=None):
    """Dépose un fichier dans un formulaire Moodle (filepicker .fp-btn-choose, filemanager .fp-btn-add ou input[type=file])."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Fichier introuvable : {file_path}")

    # Moodle initialise le filepicker en JS après domcontentloaded : attendre qu'un contrôle apparaisse
    picker_sel = (
        "input.fp-btn-choose, button.fp-btn-choose, .fp-btn-choose, "
        ".fp-btn-add a, .fp-btn-add button, .fp-btn-add, "
        "input[type='file']"
    )
    try:
        page.locator(picker_sel).first.wait_for(state="attached", timeout=15_000)
    except Exception as exc:
        raise RuntimeError(
            f"Impossible de trouver la zone de dépôt de fichier sur la page Éléa ({page.url})."
        ) from exc

    # 1. Filepicker / Filemanager Moodle (.fp-btn-choose ou .fp-btn-add)
    fp_btn = page.locator(
        "input.fp-btn-choose, button.fp-btn-choose, .fp-btn-choose, "
        ".fp-btn-add a, .fp-btn-add button, .fp-btn-add"
    )
    if fp_btn.count() > 0:
        fp_btn.first.wait_for(state="visible", timeout=15_000)
        fp_btn.first.click()

        # Onglet "Déposer un fichier" dans la modale filepicker
        upload_tab = page.locator(
            ".fp-repo-area a:has-text('Déposer'), "
            ".fp-repo-area a:has-text('Upload'), "
            ".fp-repo-upload a"
        )
        try:
            upload_tab.first.wait_for(state="visible", timeout=8_000)
            upload_tab.first.click()
        except Exception:
            # Parfois l'onglet "Déposer un fichier" est déjà sélectionné par défaut
            pass

        repo_input = page.locator("input[name='repo_upload_file']")
        repo_input.first.wait_for(state="attached", timeout=15_000)
        repo_input.first.set_input_files(file_path)

        upload_confirm = page.locator(".fp-upload-btn")
        upload_confirm.first.wait_for(state="visible", timeout=15_000)
        upload_confirm.first.click()

        # Attendre la fin du téléversement (disparition du bouton de la modale)
        upload_confirm.first.wait_for(state="hidden", timeout=90_000)
        return

    # 2. Repli : input[type=file] direct
    file_inputs = page.locator("input[type='file']")
    if file_inputs.count() > 0:
        file_inputs.first.set_input_files(file_path)
        return

    raise RuntimeError(f"Impossible de trouver la zone de dépôt de fichier sur la page Éléa ({page.url}).")


def _click_and_wait_navigation(page, locator, timeout_ms=120_000):
    """Clique sur un bouton de soumission Moodle et attend réellement le chargement de la réponse."""
    with page.expect_navigation(wait_until="domcontentloaded", timeout=timeout_ms):
        locator.click()


def _extract_moodle_summary(page):
    """Extrait le message de bilan affiché par Moodle dans #region-main (ex. X notes modifiées)."""
    try:
        txt = page.evaluate(
            """() => {
                const main = document.querySelector('#region-main');
                if (!main) return '';
                const lines = (main.innerText || '')
                    .split('\\n')
                    .map(s => s.trim())
                    .filter(s => s.length > 0 && s.length < 180);
                return lines.slice(0, 6).join(' | ');
            }"""
        )
        return (txt or "").strip()
    except Exception:
        return ""


def _submit_and_confirm_moodle_import(page, timeout_ms=120_000):
    """Soumet le formulaire d'import Moodle puis valide l'écran de confirmation."""
    # Sur uploadgrades, cocher l'option permettant de mettre à jour les notes déjà enregistrées
    _set_checkbox(page, "#id_drafts", True)
    _set_checkbox(page, "input[name='drafts']", True)

    submit = page.locator(
        "#region-main #id_submitbutton, "
        "#region-main input[type='submit'][name='submitbutton'], "
        "#region-main form.mform input[type='submit']:not([name='cancel']), "
        "#region-main form.mform button[type='submit']:not([name='cancel'])"
    )
    if submit.count() == 0:
        raise RuntimeError("Bouton de soumission introuvable sur la page Éléa.")
    submit.first.wait_for(state="visible", timeout=15_000)
    _click_and_wait_navigation(page, submit.first, timeout_ms=timeout_ms)

    # Étape 2 : écran de confirmation Moodle (l'URL POST est /mod/assign/view.php sans query string)
    confirm_btn = page.locator(
        "#region-main input[type='submit'][value*='Confirmer']:visible, "
        "#region-main button[type='submit']:has-text('Confirmer'):visible, "
        "#region-main input[type='submit'][value*='Confirm']:visible, "
        "#region-main button[type='submit']:has-text('Confirm'):visible, "
        "#region-main #id_submitbutton:visible"
    )
    if confirm_btn.count() > 0:
        _click_and_wait_navigation(page, confirm_btn.first, timeout_ms=timeout_ms)

    summary = _extract_moodle_summary(page)

    # Étape 3 : écran de bilan ("X notes modifiées" / "X fichiers ajoutés") + bouton "Continuer"
    continue_btn = page.locator(
        "#region-main input[type='submit'][value*='Continuer']:visible, "
        "#region-main button[type='submit']:has-text('Continuer'):visible, "
        "#region-main input[type='submit'][value*='Continue']:visible, "
        "#region-main button[type='submit']:has-text('Continue'):visible"
    )
    if continue_btn.count() > 0:
        _click_and_wait_navigation(page, continue_btn.first, timeout_ms=timeout_ms)

    return summary


def _resolve_course_section_num(page, course_info, section_hint, status_cb=None):
    """Résout un numéro ou nom de section Moodle en numéro de section (chaîne d'entier)."""
    raw = str(section_hint or "").strip()
    if not raw:
        return course_info.get("section", "0") or "0"
    if raw.isdigit():
        return raw

    if status_cb:
        status_cb(f"Recherche de la section « {raw} » dans le cours Éléa...")
    course_url = f"{course_info['base_url']}/course/view.php?id={course_info['id']}"
    _navigate_and_wait_moodle(page, course_url, course_info["host"], status_cb=status_cb)

    found = page.evaluate(
        """(needle) => {
            const norm = s => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().trim();
            const target = norm(needle);
            const nodes = Array.from(document.querySelectorAll('li[id^="section-"], [data-section]'));
            for (const el of nodes) {
                const secNum = el.getAttribute('data-section')
                    || (el.id && el.id.startsWith('section-') ? el.id.replace('section-', '') : '');
                if (!secNum || !/^\\d+$/.test(secNum)) continue;
                const titleEl = el.querySelector('.sectionname, h3, h2, [data-for="section_title"]');
                const txt = norm(titleEl ? titleEl.textContent : el.textContent);
                if (txt && txt.includes(target)) {
                    return secNum;
                }
            }
            return '';
        }""",
        raw,
    )
    if not found:
        raise ValueError(
            f"Section « {raw} » introuvable dans le cours Éléa. "
            "Indiquez son numéro (ex. 1, 2, 3…) ou un extrait exact de son titre."
        )
    return str(found)


def _resolve_section_page_info(page, section_info, status_cb=None):
    """Depuis une URL Moodle 4.x /course/section.php?id=..., extrait le vrai course_id et le numéro de section."""
    if status_cb:
        status_cb("Lecture de la section Éléa...")
    _navigate_and_wait_moodle(page, section_info["url"], section_info["host"], status_cb=status_cb)

    resolved = page.evaluate(
        """(sectionDbId) => {
            let courseId = '';
            if (window.M && window.M.cfg && window.M.cfg.courseId) {
                courseId = String(window.M.cfg.courseId);
            }
            if (!courseId) {
                const m = (document.body.className || '').match(/\\bcourse-(\\d+)\\b/);
                if (m) courseId = m[1];
            }
            if (!courseId) {
                const a = document.querySelector('a[href*="/course/view.php?id="]');
                if (a) {
                    const m = (a.getAttribute('href') || '').match(/[?&]id=(\\d+)/);
                    if (m) courseId = m[1];
                }
            }

            let secNum = '';
            const byId = document.querySelector(`[data-sectionid="${sectionDbId}"], [data-id="${sectionDbId}"][data-for="section"]`);
            if (byId) {
                secNum = byId.getAttribute('data-number') || byId.getAttribute('data-section') || '';
            }
            if (!secNum) {
                const el = document.querySelector('#region-main [data-sectionnum], #region-main li[id^="section-"], #region-main [data-for="section"][data-number]');
                if (el) {
                    secNum = el.getAttribute('data-sectionnum')
                        || el.getAttribute('data-number')
                        || el.getAttribute('data-section')
                        || (el.id && el.id.startsWith('section-') ? el.id.replace('section-', '') : '');
                }
            }
            return { courseId, secNum };
        }""",
        section_info["id"],
    )
    course_id = str((resolved or {}).get("courseId") or "").strip()
    sec_num = str((resolved or {}).get("secNum") or "").strip()
    if not course_id:
        raise RuntimeError(
            f"Impossible d'identifier l'ID du cours depuis la page de section ({section_info['url']})."
        )
    return {
        "base_url": section_info["base_url"],
        "host": section_info["host"],
        "kind": "course",
        "id": course_id,
        "section": sec_num or "0",
        "url": f"{section_info['base_url']}/course/view.php?id={course_id}",
    }


def create_elea_assignment(page, course_info, title, max_grade=20.0, section=None, status_cb=None):
    """Crée un Devoir Éléa configuré pour l'import hors-ligne + feedback PDF."""
    if course_info.get("kind") == "section":
        course_info = _resolve_section_page_info(page, course_info, status_cb=status_cb)
        sec_num = course_info.get("section", "0") or "0"
    else:
        sec_num = _resolve_course_section_num(
            page, course_info, section if section is not None else course_info.get("section", "0"), status_cb=status_cb
        )
    if status_cb:
        status_cb(f"Création du devoir « {title} » (section {sec_num}) sur Éléa...")
    modedit_url = (
        f"{course_info['base_url']}/course/modedit.php"
        f"?add=assign&type=&course={course_info['id']}&section={sec_num}&return=0&sr=0"
    )
    _navigate_and_wait_moodle(page, modedit_url, course_info["host"], status_cb=status_cb)

    page.locator("#id_name").wait_for(state="visible", timeout=20_000)
    page.locator("#id_name").fill(title)

    # Déplier TOUTES les sections du formulaire Moodle 3.x / 4.x (Éléa) :
    # sinon « Types de feedback » et « Note » restent fermés et invisibles !
    expand_all = page.locator("a.collapseexpand, button.collapseexpand")
    if expand_all.count() > 0:
        try:
            cls = (expand_all.first.get_attribute("class") or "")
            if "collapse-all" not in cls:
                expand_all.first.click()
                page.wait_for_timeout(300)
        except Exception:
            pass

    for header_sel in (
        "#id_submissiontypescontainer a[aria-expanded='false']",
        "#id_feedbacktypescontainer a[aria-expanded='false']",
        "#id_modstandardgrade a[aria-expanded='false']",
        "#id_submissiontypescontainer legend a",
        "#id_feedbacktypescontainer legend a",
        "#id_modstandardgrade legend a",
        "fieldset a.fheader[aria-expanded='false']",
    ):
        hdr = page.locator(header_sel)
        for idx in range(hdr.count()):
            try:
                el = hdr.nth(idx)
                if el.is_visible() and el.get_attribute("aria-expanded") != "true":
                    el.click()
            except Exception:
                pass

    page.wait_for_timeout(200)
    _set_checkbox(page, "#id_assignsubmission_file_enabled", False)
    _set_checkbox(page, "#id_assignsubmission_onlinetext_enabled", False)
    _set_checkbox(page, "#id_assignfeedback_file_enabled", True)
    _set_checkbox(page, "#id_assignfeedback_offline_enabled", True)

    grade_input = page.locator("#id_grade_modgrade_point, input[name='grade[modgrade_point]']")
    if grade_input.count() > 0 and max_grade:
        val = str(int(max_grade)) if float(max_grade).is_integer() else str(max_grade)
        try:
            grade_input.first.scroll_into_view_if_needed(timeout=3_000)
            grade_input.first.fill(val, timeout=5_000)
        except Exception:
            # Repli JS si l'accordéon Moodle 4.x garde le champ dans un conteneur en transition
            page.evaluate(
                "(v) => { const el = document.querySelector('#id_grade_modgrade_point, input[name=\"grade[modgrade_point]\"]'); if (el) { el.value = v; el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('change', {bubbles:true})); } }",
                val,
            )

    # Enregistrer et afficher
    save_btn = page.locator("#id_submitbutton")
    if save_btn.count() == 0:
        save_btn = page.locator("#id_submitbutton2")
    save_btn.first.click()
    page.wait_for_url(re.compile(r"/mod/assign/view\.php\?id=\d+"), timeout=45_000)
    return page.url


def _find_grading_action_url(page, base_url, keywords, fallback_url):
    """Cherche l'URL exacte d'une action dans le menu « Action d'évaluation » Moodle."""
    raw = page.evaluate(
        """(keywords) => {
            const opts = Array.from(document.querySelectorAll('select option'));
            for (const opt of opts) {
                const val = (opt.value || '').trim();
                const txt = (opt.textContent || '').toLowerCase();
                if (keywords.some(k => val.toLowerCase().includes(k) || txt.includes(k))) {
                    if (val) return val;
                }
            }
            const links = Array.from(document.querySelectorAll('a[href]'));
            for (const a of links) {
                const href = (a.getAttribute('href') || '').trim();
                const txt = (a.textContent || '').toLowerCase();
                if (keywords.some(k => href.toLowerCase().includes(k) || txt.includes(k))) {
                    if (href) return href;
                }
            }
            return '';
        }""",
        keywords,
    )
    if raw:
        if raw.startswith("http://") or raw.startswith("https://"):
            return raw
        if raw.startswith("/"):
            return f"{base_url}{raw}"
        return f"{base_url}/mod/assign/{raw.lstrip('./')}"
    return fallback_url


def download_elea_worksheet(page, assign_info, dest_dir, status_cb=None):
    """Télécharge la feuille d'évaluation CSV depuis un Devoir Éléa."""
    if status_cb:
        status_cb("Téléchargement de la feuille d'évaluation Éléa...")
    grading_url = f"{assign_info['base_url']}/mod/assign/view.php?id={assign_info['id']}&action=grading"
    _navigate_and_wait_moodle(page, grading_url, assign_info["host"], status_cb=status_cb)

    fallback_dl = (
        f"{assign_info['base_url']}/mod/assign/view.php"
        f"?id={assign_info['id']}&action=viewpluginpage"
        f"&pluginsubtype=assignfeedback&plugin=offline&pluginaction=downloadgrades"
    )
    dl_url = _find_grading_action_url(
        page,
        assign_info["base_url"],
        ["downloadgrades", "télécharger la feuille d'évaluation", "download grading worksheet"],
        fallback_dl,
    )
    os.makedirs(dest_dir, exist_ok=True)
    try:
        with page.expect_download(timeout=45_000) as dl_info:
            page.evaluate("(u) => { window.location.href = u; }", dl_url)
    except Exception as exc:
        raise RuntimeError(
            "Impossible de télécharger la feuille d'évaluation CSV sur ce devoir Éléa.\n"
            "Vérifiez que l'option « Feuille d'évaluation hors-ligne » est bien cochée "
            "dans les paramètres (Types de feedback) du devoir.\n"
            f"Détail : {exc}"
        ) from exc
    download = dl_info.value
    filename = download.suggested_filename or "elea_worksheet.csv"
    dest_path = os.path.join(dest_dir, filename)
    download.save_as(dest_path)
    return dest_path


def upload_elea_worksheet(page, assign_info, csv_path, status_cb=None):
    """Envoie le fichier CSV des notes complété sur Éléa."""
    if status_cb:
        status_cb("Envoi de la feuille de notes CSV sur Éléa...")
    grading_url = f"{assign_info['base_url']}/mod/assign/view.php?id={assign_info['id']}&action=grading"
    _navigate_and_wait_moodle(page, grading_url, assign_info["host"], status_cb=status_cb)
    fallback_up = (
        f"{assign_info['base_url']}/mod/assign/view.php"
        f"?id={assign_info['id']}&action=viewpluginpage"
        f"&pluginsubtype=assignfeedback&plugin=offline&pluginaction=uploadgrades"
    )
    up_url = _find_grading_action_url(
        page,
        assign_info["base_url"],
        ["uploadgrades", "importer la feuille d'évaluation", "upload grading worksheet"],
        fallback_up,
    )
    _navigate_and_wait_moodle(page, up_url, assign_info["host"], status_cb=status_cb)
    _upload_via_moodle_filepicker(page, csv_path, status_cb=status_cb)
    return _submit_and_confirm_moodle_import(page)


def upload_elea_feedback_zip(page, assign_info, zip_path, status_cb=None):
    """Envoie le ZIP des copies corrigées PDF sur Éléa."""
    if status_cb:
        status_cb("Envoi du ZIP des copies corrigées sur Éléa...")
    grading_url = f"{assign_info['base_url']}/mod/assign/view.php?id={assign_info['id']}&action=grading"
    _navigate_and_wait_moodle(page, grading_url, assign_info["host"], status_cb=status_cb)
    fallback_zip = (
        f"{assign_info['base_url']}/mod/assign/view.php"
        f"?id={assign_info['id']}&action=viewpluginpage"
        f"&pluginsubtype=assignfeedback&plugin=file&pluginaction=uploadzip"
    )
    zip_url = _find_grading_action_url(
        page,
        assign_info["base_url"],
        ["uploadzip", "fichiers de feedback dans un fichier zip", "upload multiple feedback"],
        fallback_zip,
    )
    _navigate_and_wait_moodle(page, zip_url, assign_info["host"], status_cb=status_cb)
    _upload_via_moodle_filepicker(page, zip_path, status_cb=status_cb)
    return _submit_and_confirm_moodle_import(page)


def _load_session_cookies(context, cookies_path):
    """Restaure les cookies de session (MoodleSession / ENT) sauvegardés lors de la synchro précédente."""
    if not cookies_path or not os.path.exists(cookies_path):
        return
    try:
        with open(cookies_path, encoding="utf-8") as f:
            raw_cookies = json.load(f)
        valid = []
        for c in raw_cookies or []:
            if not isinstance(c, dict) or not c.get("name") or not c.get("domain"):
                continue
            item = {
                "name": c["name"],
                "value": c.get("value", ""),
                "domain": c["domain"],
                "path": c.get("path", "/"),
                "httpOnly": bool(c.get("httpOnly", False)),
                "secure": bool(c.get("secure", False)),
            }
            if c.get("sameSite") in ("Strict", "Lax", "None"):
                item["sameSite"] = c["sameSite"]
            if isinstance(c.get("expires"), (int, float)) and c["expires"] > 0:
                item["expires"] = c["expires"]
            valid.append(item)
        if valid:
            context.add_cookies(valid)
    except Exception:
        pass


def _save_session_cookies(context, cookies_path):
    """Sauvegarde les cookies actifs (y compris cookies de session) en local (chmod 600)."""
    if not cookies_path:
        return
    try:
        cookies = context.cookies()
        os.makedirs(os.path.dirname(cookies_path), exist_ok=True)
        with open(cookies_path, "w", encoding="utf-8") as f:
            json.dump(cookies, f, ensure_ascii=False)
        try:
            os.chmod(cookies_path, 0o600)
        except OSError:
            pass
    except Exception:
        pass


def sync_to_elea(
    target_url,
    profile_dir,
    out_dir,
    build_bundle_fn,
    create_title=None,
    section=None,
    max_grade=20.0,
    upload_grades=True,
    status_cb=None,
):
    """Orchestre la synchronisation complète avec Éléa dans une seule session Chrome.

    Args:
        target_url: URL d'un cours Éléa (si create_title est fourni) ou d'un devoir Éléa existant.
        profile_dir: Dossier du profil Chrome persistant (ex. data/elea_chrome_profile).
        out_dir: Dossier local où sauvegarder le CSV téléchargé, elea_notes_import.csv et le ZIP.
        build_bundle_fn: Callable(downloaded_csv_path, out_csv_path, out_zip_path) -> dict résultat.
        create_title: Si non vide et target_url est un cours, crée le devoir avec ce titre.
        max_grade: Note maximale lors de la création du devoir (défaut 20).
        status_cb: Callable(message: str) optionnel pour remonter la progression à l'UI.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Le module 'playwright' n'est pas installé dans l'environnement Python (.venv)."
        ) from exc

    info = parse_elea_url(target_url)
    os.makedirs(out_dir, exist_ok=True)
    out_csv = os.path.join(out_dir, "elea_notes_import.csv")
    out_zip = os.path.join(out_dir, "elea_copies_feedback.zip")
    cookies_path = os.path.join(os.path.dirname(os.path.abspath(profile_dir)), "elea_session_cookies.json")

    with sync_playwright() as p:
        context = _launch_chrome_context(p, profile_dir)
        try:
            _load_session_cookies(context, cookies_path)
            page = context.pages[0] if context.pages else context.new_page()

            if info["kind"] in ("course", "section"):
                if not (create_title or "").strip():
                    raise ValueError(
                        "Vous avez fourni l'URL d'un cours ou d'une section Éléa : indiquez un titre de devoir à créer."
                    )
                assign_url = create_elea_assignment(
                    page,
                    info,
                    create_title.strip(),
                    max_grade=max_grade,
                    section=section,
                    status_cb=status_cb,
                )
                assign_info = parse_elea_url(assign_url)
            else:
                assign_url = target_url
                assign_info = info

            downloaded_csv = download_elea_worksheet(
                page, assign_info, out_dir, status_cb=status_cb
            )

            if status_cb:
                status_cb("Génération du CSV de notes et du ZIP des copies...")
            bundle_res = build_bundle_fn(downloaded_csv, out_csv, out_zip)

            grades_summary = ""
            if upload_grades:
                grades_summary = upload_elea_worksheet(page, assign_info, out_csv, status_cb=status_cb)
            zip_summary = ""
            if bundle_res.get("pdfs_added", 0) > 0 and os.path.exists(out_zip):
                zip_summary = upload_elea_feedback_zip(page, assign_info, out_zip, status_cb=status_cb)

            return {
                "assign_url": assign_url,
                "downloaded_csv": downloaded_csv,
                "out_csv": out_csv,
                "out_zip": out_zip,
                "bundle": bundle_res,
                "grades_summary": grades_summary,
                "zip_summary": zip_summary,
            }
        finally:
            _save_session_cookies(context, cookies_path)
            context.close()
