/*
 * QCM Studio — Gestionnaire de banque (/banque) : explorateur studio.db + éditeur Question ↔ LaTeX
 * + générateur IA (tâche SSE, garde RGPD « local uniquement », enregistrement validé par le linter).
 * Compatible @alpinejs/csp : aucune expression inline ni évaluation dynamique de code, DOM jamais injecté en HTML brut.
 */
(function () {
  "use strict";

  var MAX_CHOICES = 12;
  var NEW_FILE = "__new__";
  var FORMAT_LABELS = { qcm: "QCM", questionmult: "QCM ♣", short: "Courte" }; /* nature affichée de la question */

  function errorFromDetail(data, status) {
    var detail = data && data.detail;
    var err = new Error("HTTP " + status);
    if (typeof detail === "string") {
      err.message = detail;
    } else if (detail && typeof detail.message === "string") {
      err.message = detail.message;
      err.errors = Array.isArray(detail.errors) ? detail.errors : [];
    } else if (Array.isArray(detail) && detail.length) {
      err.message = "Saisie invalide.";
      err.errors = detail.map(function (d) {
        return (d && d.msg) || "Valeur invalide.";
      });
    }
    return err;
  }

  function fetchJson(url, options) {
    var opts = options || {};
    opts.credentials = "same-origin";
    opts.headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    return window.fetch(url, opts).then(function (resp) {
      return resp
        .json()
        .catch(function () {
          return {};
        })
        .then(function (data) {
          if (!resp.ok) {
            throw errorFromDetail(data, resp.status);
          }
          return data;
        });
    });
  }

  function postJson(url, body) {
    return fetchJson(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  function indexOf(event) {
    var el = event && event.currentTarget;
    return parseInt(el ? el.getAttribute("data-index") : "-1", 10);
  }

  function splitLevels(text) {
    return String(text || "")
      .split(",")
      .map(function (s) {
        return s.trim();
      })
      .filter(function (s) {
        return s.length > 0;
      });
  }

  /* Libellé de thème saisi à la main (« Calcul littéral ») → nom de fichier (le serveur revalide). */
  function slugTheme(raw) {
    var text = String(raw || "").trim();
    if (!text || text.indexOf("..") !== -1 || text.indexOf("/") !== -1 || text.indexOf("\\") !== -1) {
      return text;
    }
    return text
      .replace(/\.tex$/i, "")
      .normalize("NFKD")
      .replace(/[̀-ͯ]/g, "")
      .toLowerCase()
      .replace(/[^a-z0-9-]+/g, "-")
      .replace(/^-+|-+$/g, "");
  }

  /*
   * Liaison formulaire ↔ état sous @alpinejs/csp.
   * La build CSP d'Alpine (3.14) n'évalue pas l'affectation que x-model génère (« champ = __placeholder ») :
   * x-model y est donc à sens unique (état → DOM) et l'état ne suit jamais la saisie. Les contrôles portent
   * à la place data-model="champ" + :value / :checked (état → DOM) ; le sens DOM → état passe par
   * syncField (évènements input/change délégués) et par une relecture explicite du DOM (_pullFields)
   * dans chaque point d'entrée déclenché par l'utilisateur (Rechercher, Générer, Enregistrer…).
   * Règle : ne jamais relire le DOM juste après une modification programmatique de l'état (le DOM n'est
   * mis à jour qu'au prochain cycle Alpine) — les appels internes utilisent les variantes « _ » sans relecture.
   */
  var MODEL_FIELDS = [
    "fLevel", "fSubject", "fTheme", "fSkill", "fDiff", "fFormat", "fText", "fNoSkill",
    "aiFormat", "aiLevelChoice", "aiLevelCustom", "aiSubjectChoice", "aiSubjectCustom",
    "aiThemeChoice", "aiThemeCustom", "aiTopic", "aiValidate",
    "targetRelpath", "newLevel", "newSubject", "newTheme", "qId", "metaSkill", "metaLevels", "metaDiff",
    "qType", "stem", "rawLatex",
    "subjSlug", "subjLabel",
    "docRelpath", "docLevel", "docSubject", "docTheme", "docTitle", "docId", "docText",
    "maFilterLevel", "maFilterTheme", "maFilterType", "maFilterText", "maAmcOnly",
    "maTargetRelpath", "maTargetLevel", "maTargetSubject", "maTargetTheme", "maTargetSkill", "maCount", "maValidate", "maRawTex",
    "dlgTargetRelpath", "dlgNewLevel", "dlgNewSubject", "dlgNewTheme",
    "dlgSetSkill", "dlgSkill", "dlgSetLevels", "dlgLevels", "dlgSetDiff", "dlgDiff",
    "dlgRenameTheme", "dlgMergeTarget", "dlgMergeDelete",
  ];
  var AI_TARGET_FIELDS = ["aiLevelChoice", "aiSubjectChoice", "aiThemeChoice"];

  function modelName(el) {
    var name = el && typeof el.getAttribute === "function" ? el.getAttribute("data-model") : null;
    return name && MODEL_FIELDS.indexOf(name) !== -1 ? name : "";
  }

  function readControl(el) {
    if (el.type === "checkbox") {
      return Boolean(el.checked);
    }
    return el.value === undefined || el.value === null ? "" : String(el.value);
  }

  /* Options de <select> générées par x-for : « selected » calculé pour que le choix survive au re-rendu. */
  function optionRows(values, current) {
    return (values || []).map(function (v) {
      return { value: v, label: v, selected: v === current };
    });
  }

  function themeRows(themes, subject, current) {
    var seen = {};
    return (themes || [])
      .filter(function (t) {
        return !subject || t.subject === subject;
      })
      .filter(function (t) {
        if (seen[t.theme]) {
          return false;
        }
        seen[t.theme] = true;
        return true;
      })
      .map(function (t) {
        // Domaine = sous-catégorie de la matière (ex. maths › automatismes)
        var name = t.domain ? t.domain + " › " + t.theme : t.theme;
        return {
          key: t.subject + "/" + t.theme,
          theme: t.theme,
          subject: t.subject,
          domain: t.domain || "",
          label: subject ? name : name + " (" + t.subject + ")",
          selected: t.theme === current,
        };
      });
  }

  function parseEvent(event) {
    try {
      return JSON.parse((event && event.data) || "{}");
    } catch (e) {
      return {};
    }
  }

  function rows(list, prefix) {
    return (list || []).map(function (text, idx) {
      return { key: prefix + idx, text: text };
    });
  }

  function escapeHtml(text) {
    return String(text || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function renderKatexMath(expr, displayMode) {
    var clean = String(expr || "").trim();
    if (!clean) {
      return "";
    }
    if (!window.katex || typeof window.katex.renderToString !== "function") {
      return escapeHtml(clean);
    }
    try {
      return window.katex.renderToString(clean, {
        throwOnError: false,
        strict: false,
        displayMode: Boolean(displayMode),
        output: "mathml",
      });
    } catch (_err) {
      return escapeHtml(clean);
    }
  }

  function formatProseSegment(seg) {
    var html = escapeHtml(seg);
    html = html.replace(/`([^`\n]+)`/g, "<code>$1</code>");
    html = html.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    html = html.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
    html = html.replace(/\\textbf\{([^{}]*)\}/g, "<strong>$1</strong>");
    html = html.replace(/\\(?:emph|textit)\{([^{}]*)\}/g, "<em>$1</em>");
    html = html.replace(/\\texttt\{([^{}]*)\}/g, "<code>$1</code>");
    html = html.replace(/\\par\b/g, "<br>");
    return html;
  }

  function renderInlineFormatted(text) {
    var s = String(text || "");
    if (!s) {
      return "";
    }
    var re = /(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^$\n]+?\$)/g;
    var out = "";
    var last = 0;
    var m;
    while ((m = re.exec(s)) !== null) {
      if (m.index > last) {
        out += formatProseSegment(s.slice(last, m.index));
      }
      var tok = m[0];
      if (tok.slice(0, 2) === "$$" && tok.slice(-2) === "$$") {
        out += renderKatexMath(tok.slice(2, -2), true);
      } else if (tok.slice(0, 2) === "\\[" && tok.slice(-2) === "\\]") {
        out += renderKatexMath(tok.slice(2, -2), true);
      } else if (tok.slice(0, 2) === "\\(" && tok.slice(-2) === "\\)") {
        out += renderKatexMath(tok.slice(2, -2), false);
      } else {
        out += renderKatexMath(tok.slice(1, -1), false);
      }
      last = re.lastIndex;
    }
    if (last < s.length) {
      out += formatProseSegment(s.slice(last));
    }
    return out;
  }

  function renderRichStemHtml(raw) {
    var s = String(raw || "").replace(/\r\n/g, "\n").trim();
    if (!s) {
      return '<span class="muted">Saisissez un énoncé pour voir l’aperçu…</span>';
    }
    var lines = s.split("\n");
    var htmlParts = [];
    var proseLines = [];
    var inCode = false;
    var codeLines = [];
    function flushProse() {
      var chunk = proseLines.join("\n").trim();
      proseLines = [];
      if (!chunk) {
        return;
      }
      chunk.split(/\n{2,}/).forEach(function (para) {
        var trimmed = para.trim();
        if (trimmed) {
          htmlParts.push("<p>" + renderInlineFormatted(trimmed).replace(/\n/g, "<br>") + "</p>");
        }
      });
    }
    lines.forEach(function (line) {
      if (!inCode && /^[ \t]*```/.test(line)) {
        flushProse();
        inCode = true;
        codeLines = [];
      } else if (inCode && /^[ \t]*```\s*$/.test(line)) {
        htmlParts.push('<pre class="bank-live__code"><code>' + escapeHtml(codeLines.join("\n")) + "</code></pre>");
        inCode = false;
        codeLines = [];
      } else if (inCode) {
        codeLines.push(line);
      } else {
        proseLines.push(line);
      }
    });
    if (inCode) {
      htmlParts.push('<pre class="bank-live__code"><code>' + escapeHtml(codeLines.join("\n")) + "</code></pre>");
    } else {
      flushProse();
    }
    return htmlParts.join("") || '<span class="muted">Aperçu vide</span>';
  }

  function extractBalanced(src, openIdx) {
    if (src[openIdx] !== "{") {
      return null;
    }
    var depth = 0;
    for (var i = openIdx; i < src.length; i++) {
      var ch = src[i];
      if (ch === "\\" && i + 1 < src.length) {
        i += 1;
        continue;
      }
      if (ch === "{") {
        depth += 1;
      } else if (ch === "}") {
        depth -= 1;
        if (depth === 0) {
          return { text: src.slice(openIdx + 1, i), end: i + 1 };
        }
      }
    }
    return null;
  }

  function extractRawPreviewParts(rawLatex) {
    var src = String(rawLatex || "");
    var qHead = /\\begin\{(question(?:mult)?)\}\{[^{}]*\}/.exec(src);
    var body = src;
    var qtype = qHead && qHead[1] === "questionmult" ? "questionmult" : "qcm";
    if (qHead) {
      var start = qHead.index + qHead[0].length;
      var endTag = "\\end{" + qHead[1] + "}";
      var endIdx = src.lastIndexOf(endTag);
      body = endIdx > start ? src.slice(start, endIdx) : src.slice(start);
    }
    body = body.replace(/^[ \t]*%[^\n]*\n?/gm, "");
    var choices = [];
    var choiceRe = /\\(correctchoice|wrongchoice|bonne|mauvaise)\s*\{/g;
    var cm;
    while ((cm = choiceRe.exec(body)) !== null) {
      var blk = extractBalanced(body, cm.index + cm[0].length - 1);
      if (blk) {
        choices.push({
          text: blk.text.trim(),
          correct: cm[1] === "correctchoice" || cm[1] === "bonne",
        });
        choiceRe.lastIndex = blk.end;
      }
    }
    var answers = [];
    var ansRe = /\\reponsecourte\s*\{/g;
    var am;
    while ((am = ansRe.exec(body)) !== null) {
      var ablk = extractBalanced(body, am.index + am[0].length - 1);
      if (ablk) {
        answers.push(ablk.text.trim());
        ansRe.lastIndex = ablk.end;
      }
    }
    if (answers.length && !choices.length) {
      qtype = "short";
    }
    var stem = body
      .replace(/\\begin\{(?:choices|choiceshoriz|reponses|reponseshoriz)\}[\s\S]*?\\end\{(?:choices|choiceshoriz|reponses|reponseshoriz)\}/g, "")
      .replace(/\\reponsecourte\s*\{[^{}]*\}/g, "")
      .trim();
    return { qtype: qtype, stem: stem, choices: choices, answers: answers };
  }

  function formatRawProse(seg) {
    var html = escapeHtml(seg);
    html = html.replace(/\\textbf\{([^{}]*)\}/g, "<strong>$1</strong>");
    html = html.replace(/\\(?:emph|textit)\{([^{}]*)\}/g, "<em>$1</em>");
    html = html.replace(/\\texttt\{([^{}]*)\}/g, "<code>$1</code>");
    html = html.replace(/\\underline\{([^{}]*)\}/g, "<u>$1</u>");
    html = html.replace(/\\\\(?:\[[^\]]*\])?/g, "<br>");
    html = html.replace(/\\par\b/g, "<br>");
    html = html.replace(/\\hspace\*?\s*\{[^{}]*\}/g, "&nbsp;&nbsp;&nbsp;&nbsp;");
    html = html.replace(/\\vspace\*?\s*\{[^{}]*\}/g, "");
    html = html.replace(/\\(?:noindent|centering|smallskip|medskip|bigskip|quad|qquad)\b/g, "");
    html = html.replace(/\\euro\b/g, "€");
    html = html.replace(/\\%/g, "%");
    html = html.replace(/\\_/g, "_");
    html = html.replace(/\\&amp;/g, "&amp;");
    html = html.replace(/\\\{/g, "{").replace(/\\\}/g, "}");
    html = html.replace(/\\[,;]/g, "&thinsp;");
    html = html.replace(/~/g, "&nbsp;");
    return html;
  }

  function renderRawInline(text) {
    var s = String(text || "");
    if (!s) {
      return "";
    }
    var re = /(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^$\n]+?\$)/g;
    var out = "";
    var last = 0;
    var m;
    while ((m = re.exec(s)) !== null) {
      if (m.index > last) {
        out += formatRawProse(s.slice(last, m.index));
      }
      var tok = m[0];
      if (tok.slice(0, 2) === "$$" && tok.slice(-2) === "$$") {
        out += renderKatexMath(tok.slice(2, -2), true);
      } else if (tok.slice(0, 2) === "\\[" && tok.slice(-2) === "\\]") {
        out += renderKatexMath(tok.slice(2, -2), true);
      } else if (tok.slice(0, 2) === "\\(" && tok.slice(-2) === "\\)") {
        out += renderKatexMath(tok.slice(2, -2), false);
      } else {
        out += renderKatexMath(tok.slice(1, -1), false);
      }
      last = re.lastIndex;
    }
    if (last < s.length) {
      out += formatRawProse(s.slice(last));
    }
    return out;
  }

  function renderRawTable(inner) {
    var cleaned = String(inner || "")
      .replace(/\\def\\arraystretch\{[^{}]*\}/g, "")
      .replace(/\\(?:hline|toprule|midrule|bottomrule)\b/g, "")
      .replace(/\\cline\{[^{}]*\}/g, "");
    var rawRows = cleaned.split(/\\\\(?:\[[^\]]*\])?/);
    var rowsHtml = rawRows
      .map(function (row) {
        var r = row.trim();
        if (!r) {
          return "";
        }
        var cells = r.split(/(?<!\\)&/).map(function (cell) {
          return "<td>" + renderRawInline(cell.trim()) + "</td>";
        });
        return "<tr>" + cells.join("") + "</tr>";
      })
      .filter(Boolean);
    if (!rowsHtml.length) {
      return "";
    }
    return '<div class="bank-live__table-wrap"><table class="bank-live__table"><tbody>' + rowsHtml.join("") + "</tbody></table></div>";
  }

  function renderRawList(tag, inner) {
    var parts = String(inner || "").split(/\\item\b/);
    var items = parts
      .slice(1)
      .map(function (it) {
        var t = it.trim();
        return t ? "<li>" + renderRawInline(t) + "</li>" : "";
      })
      .filter(Boolean);
    if (!items.length) {
      return "";
    }
    return "<" + tag + ' class="bank-live__list">' + items.join("") + "</" + tag + ">";
  }

  function renderRawMinipageCode(inner) {
    var code = String(inner || "")
      .replace(/\\ttfamily\b/g, "")
      .replace(/\\\\(?:\[[^\]]*\])?/g, "\n")
      .replace(/\\hspace\*?\s*\{[^{}]*\}/g, "    ")
      .replace(/\\_/g, "_");
    var lines = code
      .split("\n")
      .map(function (ln) {
        return ln.replace(/\s+$/, "");
      });
    while (lines.length && !lines[0].trim()) {
      lines.shift();
    }
    while (lines.length && !lines[lines.length - 1].trim()) {
      lines.pop();
    }
    var minIndent = Infinity;
    lines.forEach(function (ln) {
      if (ln.trim()) {
        var m = ln.match(/^ */);
        if (m && m[0].length < minIndent) {
          minIndent = m[0].length;
        }
      }
    });
    if (minIndent > 0 && minIndent < Infinity) {
      lines = lines.map(function (ln) {
        return ln.slice(minIndent);
      });
    }
    return '<pre class="bank-live__code"><code>' + escapeHtml(lines.join("\n")) + "</code></pre>";
  }

  function renderRawLatexStemHtml(rawStem, snippets) {
    var s = String(rawStem || "").replace(/\r\n/g, "\n").trim();
    if (!s) {
      return '<span class="muted">Aperçu vide</span>';
    }
    // Déplier \qcmoucourt{a}{b} en conservant la forme QCM (a)
    var qcMatch;
    var qcRe = /\\qcmoucourt\s*\{/g;
    while ((qcMatch = qcRe.exec(s)) !== null) {
      var aBlk = extractBalanced(s, qcMatch.index + qcMatch[0].length - 1);
      if (!aBlk) {
        break;
      }
      var bIdx = aBlk.end;
      while (bIdx < s.length && /\s/.test(s[bIdx])) {
        bIdx += 1;
      }
      var bBlk = extractBalanced(s, bIdx);
      var endPos = bBlk ? bBlk.end : aBlk.end;
      s = s.slice(0, qcMatch.index) + aBlk.text + s.slice(endPos);
      qcRe.lastIndex = qcMatch.index + aBlk.text.length;
    }

    var blocks = [];
    function stash(html) {
      var tok = "@@BLK" + blocks.length + "@@";
      blocks.push(html);
      return "\n\n" + tok + "\n\n";
    }

    s = s.replace(/\\begin\{tikzpicture\}[\s\S]*?\\end\{tikzpicture\}/g, function () {
      return stash('<div class="bank-live__figure">📐 Figure TikZ (utilisez « Aperçu PDF » pour le rendu complet)</div>');
    });
    s = s.replace(/\\begin\{tabular\}(?:\[[^\]]*\])?\{[^{}]*\}([\s\S]*?)\\end\{tabular\}/g, function (_m, inner) {
      return stash(renderRawTable(inner));
    });
    s = s.replace(/\\begin\{minipage\}(?:\[[^\]]*\])?\{[^{}]*\}([\s\S]*?)\\end\{minipage\}/g, function (_m, inner) {
      if (/\\ttfamily\b/.test(inner)) {
        return stash(renderRawMinipageCode(inner));
      }
      return inner;
    });
    s = s.replace(/\\begin\{itemize\}([\s\S]*?)\\end\{itemize\}/g, function (_m, inner) {
      return stash(renderRawList("ul", inner));
    });
    s = s.replace(/\\begin\{enumerate\}(?:\[[^\]]*\])?([\s\S]*?)\\end\{enumerate\}/g, function (_m, inner) {
      return stash(renderRawList("ol", inner));
    });
    s = s.replace(/\\codeSNT\s*\{([^{}]+)\}/g, function (_m, name) {
      var cleanName = String(name || "").trim();
      var code = snippets && snippets[cleanName];
      if (code) {
        return stash('<pre class="bank-live__code"><code>' + escapeHtml(String(code).replace(/\n+$/, "")) + "</code></pre>");
      }
      return stash('<div class="bank-live__figure">🐍 Code Python : <code>' + escapeHtml(cleanName) + ".py</code></div>");
    });
    s = s.replace(/\\includegraphics(?:\[[^\]]*\])?\{([^{}]+)\}/g, function (_m, path) {
      var base = String(path || "").split("/").pop();
      return stash('<div class="bank-live__figure">🖼️ Image : <code>' + escapeHtml(base) + "</code></div>");
    });
    s = s.replace(/\\(?:begin|end)\{center\}/g, "\n");

    var htmlParts = s
      .split(/\n{2,}/)
      .map(function (para) {
        var trimmed = para.trim();
        if (!trimmed) {
          return "";
        }
        var tokM = /^@@BLK(\d+)@@$/.exec(trimmed);
        if (tokM) {
          return blocks[parseInt(tokM[1], 10)] || "";
        }
        var rendered = renderRawInline(trimmed).replace(/\n/g, "<br>");
        return "<p>" + rendered.replace(/@@BLK(\d+)@@/g, function (_m, idx) {
          return blocks[parseInt(idx, 10)] || "";
        }) + "</p>";
      })
      .filter(Boolean);
    return htmlParts.join("") || '<span class="muted">Aperçu vide</span>';
  }

  function rewriteElementTheme(latex, theme) {
    var clean = String(theme || "").trim();
    if (!clean || !latex) {
      return latex;
    }
    return String(latex).replace(/^(\s*\\element\s*\{)[^{}]*(\}\s*\{)/, "$1" + clean + "$2");
  }

  function safeMathaleaTheme(ex) {
    var s = slugTheme((ex && (ex.theme_label || ex.theme_code || ("mathalea-" + ex.ref))) || "");
    if (s.length > 32) {
      var cut = s.slice(0, 32);
      var lastDash = cut.lastIndexOf("-");
      s = lastDash >= 12 ? cut.slice(0, lastDash) : cut;
    }
    s = s.replace(/-+$/, "");
    if (!s) {
      return "mathalea";
    }
    if (/\d$/.test(s)) {
      return s + "-ma";
    }
    return s;
  }

  document.addEventListener("alpine:init", function () {
    var Alpine = window.Alpine;
    var loupeSource = null; /* flux SSE hors de l'état réactif */
    var aiSource = null;
    var maSource = null;

    Alpine.data("bankManager", function () {
      return {
        facets: { levels: [], subjects: [], themes: [], files: [], skills: [] },
        allFacets: { levels: [], subjects: [], themes: [], files: [], skills: [] },
        _lastFacetKey: "",
        fLevel: "",
        fSubject: "",
        fTheme: "",
        fSkill: "",
        fDiff: "",
        fFormat: "",
        fText: "",
        fNoSkill: false,
        results: [],
        totalResults: 0,
        searchLimit: 200,
        searching: false,
        searched: false,
        searchError: "",
        syncingWebdav: false,
        explorerTab: "filters",
        treeSelectedRelpath: "",
        selectedKeys: [],

        dialogKind: "",
        dialogTitle: "",
        dialogError: "",
        dialogBusy: false,
        dlgTargetRelpath: "",
        dlgNewLevel: "",
        dlgNewSubject: "",
        dlgNewTheme: "",
        dlgSetSkill: false,
        dlgSkill: "",
        dlgSetLevels: false,
        dlgLevels: "",
        dlgSetDiff: false,
        dlgDiff: "",
        dlgRenameTheme: "",
        dlgMergeTarget: "",
        dlgMergeDelete: true,
        confirmTitle: "",
        confirmText: "",
        confirmBusy: false,
        _confirmAction: null,

        editorOpen: false,
        mode: "visual",
        isNewQuestion: true,
        relpath: "",
        originalQid: "",
        rawReason: "",
        targetRelpath: "",
        newLevel: "",
        newSubject: "",
        newTheme: "",
        qId: "",
        qType: "qcm",
        qOrigin: "editeur",
        stem: "",
        choices: [],
        answers: [""],
        metaSkill: "",
        metaLevels: "",
        metaDiff: "",
        rawLatex: "",
        latexPreview: "",
        snippets: {},
        formErrors: [],
        warnings: [],
        saveMessage: "",
        busy: false,
        dirty: false,
        previewTarget: null,

        loupeToken: 0,
        loupeVisible: false,
        loupeBusy: false,
        loupePct: 0,
        loupeMessage: "",
        loupeRev: "",
        loupePages: 0,
        loupeErrors: [],

        aiOpen: false,
        aiBusy: false,
        aiJobId: "",
        aiPct: 0,
        aiMessage: "",
        aiCards: [],
        aiTopic: "",
        aiLevelChoice: "",
        aiLevelCustom: "",
        aiSubjectChoice: "",
        aiSubjectCustom: "",
        aiThemeChoice: "",
        aiThemeCustom: "",
        aiFormat: "qcm",
        aiValidate: true,
        aiLocalOnly: false,
        aiRemoteSelected: false,
        aiTarget: null, /* {level, subject} de la dernière génération (destination des cartes) */

        ioOpen: false,
        ioBusy: false,
        ioFmt: "csv",
        ioRelpath: "",
        ioLevel: "",
        ioSubject: "",
        ioTheme: "",
        ioText: "",
        ioMessage: "",
        ioErrors: [],
        zipExportRelpath: "",
        zipLevel: "",
        zipSubject: "",
        zipTheme: "",

        subjectsOpen: false,
        subjBusy: false,
        subjSlug: "",
        subjLabel: "",
        subjMessage: "",
        subjectItems: [],

        docOpen: false,
        docBusy: false,
        docRelpath: "",
        docLevel: "",
        docSubject: "",
        docTheme: "",
        docTitle: "",
        docId: "",
        docText: "",
        docQuestions: [
          { qtype: "qcm", stem: "", choices: [{ text: "", correct: true }, { text: "", correct: false }, { text: "", correct: false }], shortAnswer: "" },
          { qtype: "qcm", stem: "", choices: [{ text: "", correct: true }, { text: "", correct: false }, { text: "", correct: false }], shortAnswer: "" },
        ],
        docMessage: "",
        docErrors: [],

        maOpen: false,
        _maAutoTried: false,
        maCatalogBusy: false,
        maCatalogLoaded: false,
        maCatalogUpdatedAt: "",
        maCatalogTotal: 0,
        maLevels: [],
        maThemes: [],
        maTypes: [],
        maExercises: [],
        maFilterLevel: "",
        maFilterTheme: "",
        maFilterType: "",
        maFilterText: "",
        maAmcOnly: true,
        maSelectedUuid: "",
        maSelectedRef: "",
        maSelectedTitle: "",
        maSelectedQcmS3: false,
        maSelectedFixed: false,
        maTargetRelpath: NEW_FILE,
        maTargetLevel: "2nde",
        maTargetSubject: "maths",
        maTargetTheme: "",
        maTargetSkill: "",
        maCount: "3",
        maValidate: true,
        maRawTex: "",
        maBusy: false,
        _maGen: 0,
        maJobId: "",
        maPct: 0,
        maMessage: "",
        maCards: [],
        maTarget: null,

        init: function () {
          this.loadAllFacets();
          this._search(false);
        },
        loadAllFacets: function () {
          var self = this;
          return fetchJson("/api/banque/facettes")
            .then(function (data) {
              if (data) {
                self.allFacets = data;
              }
            })
            .catch(function () {});
        },

        /* ------------------------------------------------ liaison DOM → état (voir MODEL_FIELDS) */
        _pullField: function (el) {
          var name = modelName(el);
          if (name) {
            var value = readControl(el);
            if (this[name] !== value) {
              this[name] = value;
            }
          }
          return name;
        },
        _pullFields: function (root) {
          var self = this;
          if (root && typeof root.querySelectorAll === "function") {
            Array.prototype.forEach.call(root.querySelectorAll("[data-model]"), function (el) {
              self._pullField(el);
            });
          }
        },
        syncField: function (event) {
          return this._pullField(event && event.target);
        },

        /* ------------------------------------------------ explorateur */
        toFiltersTab: function () {
          this.explorerTab = "filters";
        },
        toTreeTab: function () {
          this.explorerTab = "tree";
        },
        selectTreeFile: function (event) {
          var el = event && event.currentTarget;
          var rel = el ? el.getAttribute("data-relpath") : "";
          if (!rel) {
            return;
          }
          this.treeSelectedRelpath = rel;
          var file = (this.allFacets.files || []).find(function (f) {
            return f.relpath === rel;
          });
          if (!file) {
            return;
          }
          this.fLevel = file.level_home || "";
          this.fSubject = file.subject || "";
          this.fTheme = file.theme || "";
          this._search(false);
        },
        toggleSelectRow: function (event) {
          var el = event && event.currentTarget;
          var key = el ? el.getAttribute("data-key") : "";
          if (!key) {
            return;
          }
          var idx = this.selectedKeys.indexOf(key);
          if (el.checked && idx === -1) {
            this.selectedKeys.push(key);
          } else if (!el.checked && idx !== -1) {
            this.selectedKeys.splice(idx, 1);
          }
        },
        toggleSelectAll: function () {
          var visible = this.results.map(function (r) {
            return r.relpath + "#" + r.qid;
          });
          if (!visible.length) {
            return;
          }
          var self = this;
          var allSel = visible.every(function (k) {
            return self.selectedKeys.indexOf(k) !== -1;
          });
          this.selectedKeys = allSel ? [] : visible;
        },
        clearSelection: function () {
          this.selectedKeys = [];
        },
        _selectedItems: function () {
          return this.selectedKeys
            .map(function (k) {
              var pos = k.indexOf("#");
              if (pos <= 0) {
                return null;
              }
              return { relpath: k.slice(0, pos), qid: k.slice(pos + 1) };
            })
            .filter(Boolean);
        },
        _refreshAfterBankMutation: function () {
          var self = this;
          this._lastFacetKey = "";
          return Promise.all([this.loadAllFacets(), this._search(true)]);
        },

        onFilterChange: function (event) {
          /* Le champ texte a son propre @input (temporisé) : son « change » au blur ne relance rien. */
          if (event && event.target && event.target === this.$refs.fTextInput) {
            return;
          }
          this.search();
        },
        onFilterInput: function () {
          this.search();
        },
        loadFacets: function () {
          var self = this;
          var fp = new window.URLSearchParams();
          if (this.fLevel) {
            fp.set("level", this.fLevel);
          }
          if (this.fSubject) {
            fp.set("subject", this.fSubject);
          }
          if (this.fTheme) {
            fp.set("theme", this.fTheme);
          }
          var qs = fp.toString();
          return fetchJson("/api/banque/facettes" + (qs ? "?" + qs : ""))
            .then(function (data) {
              self.facets = data || self.facets;
              if (self.fTheme && !self.facetThemes.some(function (t) { return t.theme === self.fTheme; })) {
                self.fTheme = "";
              }
              if (self.fSkill && !self.facetSkills.some(function (s) { return s.label === self.fSkill; })) {
                self.fSkill = "";
              }
              /* Le DOM suit seul : :value sur les <select> + :selected sur les options x-for. */
            })
            .catch(function (err) {
              self.searchError = err.message || "Index de la banque indisponible.";
            });
        },
        /* Point d'entrée utilisateur (Rechercher, changement de filtre) : relit le formulaire. */
        search: function () {
          this._pullFields(this.$refs.filters);
          return this._search(false);
        },
        _search: function (keepLimit) {
          var self = this;
          if (keepLimit !== true) {
            this.searchLimit = 200;
          }
          var facetKey = this.fLevel + "|" + this.fSubject + "|" + this.fTheme;
          if (facetKey !== this._lastFacetKey) {
            this._lastFacetKey = facetKey;
            return this.loadFacets().then(function () {
              self._lastFacetKey = self.fLevel + "|" + self.fSubject + "|" + self.fTheme;
              return self._runSearch();
            });
          }
          return this._runSearch();
        },
        _runSearch: function () {
          var self = this;
          var skillVal = this.fSkill || "";
          var textVal = this.fText || "";
          var params = new window.URLSearchParams();
          var pairs = [
            ["level", this.fLevel],
            ["subject", this.fSubject],
            ["theme", this.fTheme],
            ["diff", this.fDiff],
            ["qformat", this.fFormat],
            ["q", textVal.trim()],
            ["limit", String(this.searchLimit)],
          ];
          if (this.fNoSkill) {
            params.set("no_skill", "true");
          } else {
            pairs.push(["skill", skillVal.trim()]);
          }
          pairs.forEach(function (p) {
            if (p[1]) {
              params.set(p[0], p[1]);
            }
          });
          this.searchError = "";
          this.searching = true;
          return fetchJson("/api/banque/questions?" + params.toString())
            .then(function (data) {
              self.results = (data && data.questions) || [];
              self.totalResults = Number((data && data.total !== undefined ? data.total : self.results.length) || 0);
              self.searched = true;
              self.searching = false;
            })
            .catch(function (err) {
              self.results = [];
              self.totalResults = 0;
              self.searching = false;
              self.searchError = err.message || "Recherche impossible.";
            });
        },
        loadMore: function () {
          this.searchLimit = Math.min(1000, this.searchLimit + 200);
          return this._search(true);
        },
        resetFilters: function () {
          this.fLevel = "";
          this.fSubject = "";
          this.fTheme = "";
          this.fSkill = "";
          this.fDiff = "";
          this.fFormat = "";
          this.fText = "";
          this.fNoSkill = false;
          this._search(false); /* sans relecture : le DOM n'a pas encore reçu la remise à zéro */
        },
        openFromList: function (event) {
          var el = event && event.currentTarget;
          if (el) {
            this.openQuestion(el.getAttribute("data-relpath"), el.getAttribute("data-qid"));
          }
        },
        openQuestion: function (relpath, qid) {
          var self = this;
          if (!relpath || !qid) {
            return;
          }
          var url = "/api/banque/question?relpath=" + encodeURIComponent(relpath) + "&qid=" + encodeURIComponent(qid);
          fetchJson(url)
            .then(function (data) {
              self._resetEditor();
              self.editorOpen = true;
              self.isNewQuestion = false;
              self.relpath = data.relpath;
              self.originalQid = data.qid;
              self.qId = data.qid;
              self.previewTarget = data.preview || null;
              self._setMeta(data.meta || {});
              self.rawLatex = data.latex || "";
              self.latexPreview = data.latex || "";
              self.snippets = data.snippets || {};
              if (data.visual) {
                self._fillVisual(data.visual);
                self.mode = "visual";
              } else {
                self.mode = "raw";
                self.rawReason = data.raw_reason || "Question complexe.";
              }
            })
            .catch(function (err) {
              self.searchError = err.message || "Question introuvable.";
            });
        },

        /* ------------------------------------------------ éditeur */
        _resetEditor: function () {
          this.mode = "visual";
          this.rawReason = "";
          this.relpath = "";
          this.originalQid = "";
          this.targetRelpath = "";
          this.newLevel = "";
          this.newSubject = "";
          this.newTheme = "";
          this.qId = "";
          this.qType = "qcm";
          this.qOrigin = "editeur";
          this.stem = "";
          this.choices = [
            { text: "", correct: true },
            { text: "", correct: false },
          ];
          this.answers = [""];
          this.metaSkill = "";
          this.metaLevels = "";
          this.metaDiff = "";
          this.rawLatex = "";
          this.latexPreview = "";
          this.snippets = {};
          this.formErrors = [];
          this.warnings = [];
          this.saveMessage = "";
          this.dirty = false;
          this.previewTarget = null;
          this.loupeVisible = false;
        },
        newQuestion: function () {
          this._resetEditor();
          this.editorOpen = true;
          this.isNewQuestion = true;
          if (this.fLevel) {
            this.metaLevels = this.fLevel;
          }
        },
        _setMeta: function (meta) {
          this.metaSkill = meta.skill || "";
          this.metaLevels = (meta.levels || []).join(", ");
          this.metaDiff = meta.diff ? String(meta.diff) : "";
        },
        _fillVisual: function (q) {
          this.qType = q.qtype || "qcm";
          this.qOrigin = q.origin || "";
          this.stem = q.stem || "";
          this.choices = (q.choices || []).map(function (c) {
            return { text: c.text || "", correct: Boolean(c.correct) };
          });
          if (this.qType !== "short" && this.choices.length === 0) {
            this.choices = [
              { text: "", correct: true },
              { text: "", correct: false },
            ];
          }
          this.answers = (q.short_answers || []).slice();
          if (!this.answers.length) {
            this.answers = [""];
          }
          this._setMeta({ skill: q.skill, levels: q.levels, diff: q.diff });
        },
        _targetTheme: function () {
          if (this.relpath) {
            return this.relpath.split("/").pop().replace(/\.tex$/, "");
          }
          if (this.targetRelpath === NEW_FILE) {
            return this.newTheme.trim();
          }
          if (this.targetRelpath) {
            return this.targetRelpath.split("/").pop().replace(/\.tex$/, "");
          }
          return "";
        },
        _questionPayload: function (generateId) {
          var theme = this._targetTheme() || "theme";
          var id = this.qId.trim();
          if (!id && this.isNewQuestion && generateId) {
            id = theme + "-" + Date.now().toString(36);
            this.qId = id;
          }
          var isShort = this.qType === "short";
          var apiQtype = this.qType === "truefalse" ? "qcm" : this.qType;
          return {
            id: id,
            theme: theme,
            qtype: apiQtype,
            stem: this.stem,
            choices: isShort ? [] : this.choices.slice(),
            short_answers: isShort ? this.answers.slice() : [],
            skill: this.metaSkill.trim(),
            levels: splitLevels(this.metaLevels),
            diff: this.metaDiff ? parseInt(this.metaDiff, 10) : null,
            origin: this.isNewQuestion ? "editeur" : this.qOrigin,
          };
        },
        /* Saisie dans l'éditeur (évènement utilisateur) : relit le formulaire puis rafraîchit l'aperçu LaTeX. */
        onFormInput: function () {
          this._pullFields(this.$refs.editorForm);
          this.dirty = true;
          this._refreshPreview();
        },
        onEditorKeydown: function (event) {
          if ((event.ctrlKey || event.metaKey) && String(event.key || "").toLowerCase() === "s") {
            event.preventDefault();
            this.save();
          }
        },
        onToolbarKeydown: function (event) {
          var key = event.key;
          if (key !== "ArrowRight" && key !== "ArrowLeft" && key !== "Home" && key !== "End") {
            return;
          }
          var bar = event.currentTarget;
          var btns = Array.prototype.slice.call(bar.querySelectorAll("button"));
          var idx = btns.indexOf(document.activeElement);
          if (idx === -1 || !btns.length) {
            return;
          }
          event.preventDefault();
          var next = idx;
          if (key === "ArrowRight") { next = (idx + 1) % btns.length; }
          else if (key === "ArrowLeft") { next = (idx - 1 + btns.length) % btns.length; }
          else if (key === "Home") { next = 0; }
          else if (key === "End") { next = btns.length - 1; }
          btns[next].focus();
        },
        applyToolbarTool: function (event) {
          var btn = event && event.currentTarget;
          var tool = btn ? btn.getAttribute("data-tool") : "";
          if (!tool) {
            return;
          }
          if (tool === "python") {
            this.insertCodeBlock();
            return;
          }
          var area = this.$refs.stem;
          var text = this.stem || "";
          var start = area && typeof area.selectionStart === "number" ? area.selectionStart : text.length;
          var end = area && typeof area.selectionEnd === "number" ? area.selectionEnd : start;
          var sel = text.slice(start, end);
          var insert = "";
          var caretOffset = 0;
          if (tool === "bold") {
            insert = sel ? "**" + sel + "**" : "**texte**";
            caretOffset = sel ? insert.length : 2;
          } else if (tool === "italic") {
            insert = sel ? "*" + sel + "*" : "*texte*";
            caretOffset = sel ? insert.length : 1;
          } else if (tool === "code") {
            insert = sel ? "`" + sel + "`" : "`code`";
            caretOffset = sel ? insert.length : 1;
          } else if (tool === "math") {
            insert = sel ? "$" + sel + "$" : "$x$";
            caretOffset = sel ? insert.length : 1;
          } else if (tool === "frac") {
            insert = sel ? "$\\dfrac{" + sel + "}{b}$" : "$\\dfrac{a}{b}$";
            caretOffset = insert.length;
          } else if (tool === "sup") {
            insert = sel ? sel + "^{2}" : "^{2}";
            caretOffset = insert.length;
          } else if (tool === "sqrt") {
            insert = sel ? "\\sqrt{" + sel + "}" : "\\sqrt{x}";
            caretOffset = insert.length;
          } else if (tool === "leq") {
            insert = "\\leqslant ";
            caretOffset = insert.length;
          } else {
            return;
          }
          this.stem = text.slice(0, start) + insert + text.slice(end);
          this.dirty = true;
          var caret = start + caretOffset;
          var self = this;
          this.$nextTick(function () {
            if (self.$refs.stem) {
              self.$refs.stem.focus();
              self.$refs.stem.setSelectionRange(caret, caret);
            }
            self._refreshPreview();
          });
        },
        moveChoiceUp: function (event) {
          var idx = indexOf(event);
          if (idx > 0 && idx < this.choices.length) {
            var tmp = this.choices[idx - 1];
            this.choices[idx - 1] = this.choices[idx];
            this.choices[idx] = tmp;
            this.dirty = true;
            this._refreshPreview();
          }
        },
        moveChoiceDown: function (event) {
          var idx = indexOf(event);
          if (idx >= 0 && idx + 1 < this.choices.length) {
            var tmp = this.choices[idx + 1];
            this.choices[idx + 1] = this.choices[idx];
            this.choices[idx] = tmp;
            this.dirty = true;
            this._refreshPreview();
          }
        },
        _currentResultIndex: function () {
          if (this.isNewQuestion || !this.relpath || !this.originalQid) {
            return -1;
          }
          var rel = this.relpath;
          var qid = this.originalQid;
          return this.results.findIndex(function (r) {
            return r.relpath === rel && r.qid === qid;
          });
        },
        openPrevResult: function () {
          var idx = this._currentResultIndex();
          if (idx > 0) {
            var prev = this.results[idx - 1];
            this.openQuestion(prev.relpath, prev.qid);
          }
        },
        openNextResult: function () {
          var idx = this._currentResultIndex();
          if (idx >= 0 && idx + 1 < this.results.length) {
            var next = this.results[idx + 1];
            this.openQuestion(next.relpath, next.qid);
          }
        },
        onQTypeChange: function () {
          this._pullFields(this.$refs.editorForm);
          if (this.qType === "truefalse") {
            var firstCorrect = !(this.choices[1] && this.choices[1].correct && !(this.choices[0] && this.choices[0].correct));
            this.choices = [
              { text: "Vrai", correct: firstCorrect },
              { text: "Faux", correct: !firstCorrect },
            ];
          }
          this._refreshPreview();
        },
        _refreshPreview: function () {
          if (this.mode !== "visual" || !this.editorOpen) {
            return;
          }
          var self = this;
          var payload = this._questionPayload(false);
          if (!payload.id) {
            payload.id = "apercu";
          }
          postJson("/api/banque/convertir", payload)
            .then(function (res) {
              self.latexPreview = res.ok ? res.latex : "";
              if (res.ok) {
                self.snippets = res.snippets || {};
              }
              self.formErrors = res.errors || [];
            })
            .catch(function (err) {
              self.formErrors = err.errors && err.errors.length ? err.errors : [err.message];
            });
        },
        toRaw: function () {
          var self = this;
          if (this.mode === "raw") {
            return;
          }
          this._pullFields(this.$refs.editorForm);
          postJson("/api/banque/convertir", this._questionPayload(true))
            .then(function (res) {
              if (res.ok) {
                self.rawLatex = res.latex;
                self.snippets = res.snippets || {};
              }
              self.formErrors = res.errors || [];
              self.mode = "raw";
            })
            .catch(function () {
              self.mode = "raw";
            });
        },
        toVisual: function () {
          if (this.mode === "visual") {
            return;
          }
          this._pullFields(this.$refs.editorForm);
          this._toVisual();
        },
        _toVisual: function () {
          var self = this;
          if (!this.rawLatex.trim()) {
            this.mode = "visual";
            return;
          }
          var fileRel = this.relpath || (this.targetRelpath !== NEW_FILE ? this.targetRelpath : "");
          postJson("/api/banque/analyser", {
            latex: this.rawLatex,
            theme: this._targetTheme() || null,
            relpath: fileRel || null,
            snippets: this.snippets,
          })
            .then(function (res) {
              if (res.visual) {
                self._fillVisual(res.visual);
                self.rawReason = "";
                self.mode = "visual";
                self._refreshPreview();
              } else {
                self.rawReason = res.raw_reason || "Question complexe.";
              }
            })
            .catch(function (err) {
              self.formErrors = [err.message];
            });
        },
        /* Blocs de code Python dans l'énoncé (```python … ```) : indentation conservée. */
        insertCodeBlock: function () {
          var area = this.$refs.stem;
          var text = this.stem || "";
          var pos = area && typeof area.selectionStart === "number" ? area.selectionStart : text.length;
          var before = text.slice(0, pos);
          var after = text.slice(pos);
          var head = before && before.slice(-1) !== "\n" ? "\n" : "";
          var block = head + "```python\n";
          this.stem = before + block + "\n```\n" + after;
          var caret = before.length + block.length;
          var self = this;
          this.$nextTick(function () {
            if (self.$refs.stem) {
              self.$refs.stem.focus();
              self.$refs.stem.setSelectionRange(caret, caret);
            }
            self._refreshPreview();
          });
        },
        onStemKeydown: function (event) {
          if (event.key !== "Tab" || event.ctrlKey || event.altKey || event.metaKey) {
            return;
          }
          var area = event.currentTarget;
          var text = area.value;
          var pos = area.selectionStart;
          var fences = text.slice(0, pos).split("\n").filter(function (line) {
            return /^[ \t]*```/.test(line);
          }).length;
          if (fences % 2 === 0) {
            return; // hors d'un bloc de code : Tab garde son rôle (navigation au clavier)
          }
          event.preventDefault();
          var lineStart = text.lastIndexOf("\n", pos - 1) + 1;
          var newText;
          var caret;
          if (event.shiftKey) {
            var removable = (text.slice(lineStart).match(/^ {1,4}/) || [""])[0].length;
            newText = text.slice(0, lineStart) + text.slice(lineStart + removable);
            caret = Math.max(lineStart, pos - removable);
          } else {
            newText = text.slice(0, pos) + "    " + text.slice(area.selectionEnd);
            caret = pos + 4;
          }
          this.stem = newText;
          this.$nextTick(function () {
            area.setSelectionRange(caret, caret);
          });
        },
        onChoiceText: function (event) {
          var idx = indexOf(event);
          if (idx >= 0 && idx < this.choices.length) {
            this.choices[idx].text = event.currentTarget.value;
          }
        },
        onChoiceCorrect: function (event) {
          var idx = indexOf(event);
          if (idx < 0 || idx >= this.choices.length) {
            return;
          }
          var checked = Boolean(event.currentTarget.checked);
          if (this.qType === "qcm" && checked) {
            this.choices.forEach(function (c) {
              c.correct = false;
            });
          }
          this.choices[idx].correct = checked;
        },
        addChoice: function () {
          if (this.choices.length < MAX_CHOICES) {
            this.choices.push({ text: "", correct: false });
          }
        },
        removeChoice: function (event) {
          var idx = indexOf(event);
          if (idx >= 0 && idx < this.choices.length) {
            this.choices.splice(idx, 1);
            this._refreshPreview();
          }
        },
        onAnswerText: function (event) {
          var idx = indexOf(event);
          if (idx >= 0 && idx < this.answers.length) {
            this.answers[idx] = event.currentTarget.value;
          }
        },
        addAnswer: function () {
          if (this.answers.length < 8) {
            this.answers.push("");
          }
        },
        removeAnswer: function (event) {
          var idx = indexOf(event);
          if (idx >= 0 && idx < this.answers.length && this.answers.length > 1) {
            this.answers.splice(idx, 1);
            this._refreshPreview();
          }
        },

        /* ------------------------------------------------ cycle de vie & modales */
        _openConfirm: function (title, text, actionFn) {
          this.confirmTitle = title;
          this.confirmText = text;
          this.dialogError = "";
          this.confirmBusy = false;
          this._confirmAction = actionFn;
          if (this.$refs.confirmDialog && !this.$refs.confirmDialog.open) {
            this.$refs.confirmDialog.showModal();
          }
        },
        cancelConfirmDialog: function () {
          if (this.$refs.confirmDialog && this.$refs.confirmDialog.open) {
            this.$refs.confirmDialog.close("cancel");
          }
        },
        onConfirmDialogClose: function () {
          if (this.$refs.confirmDialog) {
            this.$refs.confirmDialog.returnValue = "";
          }
          this._confirmAction = null;
          this.confirmBusy = false;
        },
        submitConfirmDialog: function () {
          var self = this;
          if (this.confirmBusy || typeof this._confirmAction !== "function") {
            return;
          }
          this.confirmBusy = true;
          this.dialogError = "";
          Promise.resolve(this._confirmAction())
            .then(function () {
              self.confirmBusy = false;
              if (self.$refs.confirmDialog && self.$refs.confirmDialog.open) {
                self.$refs.confirmDialog.close("confirm");
              }
            })
            .catch(function (err) {
              self.confirmBusy = false;
              self.dialogError = (err && err.message) || "Opération impossible.";
            });
        },
        _openActionDialog: function (kind, title) {
          this.dialogKind = kind;
          this.dialogTitle = title;
          this.dialogError = "";
          this.dialogBusy = false;
          if (this.$refs.actionDialog && !this.$refs.actionDialog.open) {
            this.$refs.actionDialog.showModal();
          }
        },
        cancelActionDialog: function () {
          if (this.$refs.actionDialog && this.$refs.actionDialog.open) {
            this.$refs.actionDialog.close("cancel");
          }
        },
        onActionDialogClose: function () {
          if (this.$refs.actionDialog) {
            this.$refs.actionDialog.returnValue = "";
          }
          this.dialogBusy = false;
        },
        duplicateCurrent: function () {
          var self = this;
          if (this.busy || this.isNewQuestion || !this.relpath || !this.originalQid) {
            return;
          }
          this.busy = true;
          this.formErrors = [];
          postJson("/api/banque/question/dupliquer", {
            relpath: this.relpath,
            qid: this.originalQid,
          })
            .then(function (res) {
              self.busy = false;
              return self._refreshAfterBankMutation().then(function () {
                self.openQuestion(res.relpath, res.qid);
                self.saveMessage = "Copie créée : " + res.qid + ".";
              });
            })
            .catch(function (err) {
              self.busy = false;
              self.formErrors = err.errors && err.errors.length ? err.errors : [err.message];
            });
        },
        openMoveCurrentModal: function () {
          if (this.isNewQuestion || !this.relpath || !this.originalQid) {
            return;
          }
          this.dlgTargetRelpath = "";
          this.dlgNewLevel = "";
          this.dlgNewSubject = "";
          this.dlgNewTheme = "";
          this._openActionDialog("move", "Déplacer « " + this.originalQid + " »");
        },
        confirmDeleteCurrent: function () {
          var self = this;
          if (this.isNewQuestion || !this.relpath || !this.originalQid) {
            return;
          }
          var rel = this.relpath;
          var qid = this.originalQid;
          this._openConfirm(
            "Supprimer la question ?",
            "La question « " + qid + " » sera retirée définitivement du fichier " + rel + ".",
            function () {
              return fetchJson(
                "/api/banque/question?relpath=" + encodeURIComponent(rel) + "&qid=" + encodeURIComponent(qid),
                { method: "DELETE" }
              ).then(function () {
                self.editorOpen = false;
                self._resetEditor();
                self.selectedKeys = self.selectedKeys.filter(function (k) {
                  return k !== rel + "#" + qid;
                });
                return self._refreshAfterBankMutation();
              });
            }
          );
        },
        openBulkTagModal: function () {
          if (!this.selectedKeys.length) {
            return;
          }
          this.dlgSetSkill = false;
          this.dlgSkill = "";
          this.dlgSetLevels = false;
          this.dlgLevels = "";
          this.dlgSetDiff = false;
          this.dlgDiff = "";
          this._openActionDialog("bulk-tag", "Tagger " + this.selectedKeys.length + " question(s)");
        },
        openBulkMoveModal: function () {
          if (!this.selectedKeys.length) {
            return;
          }
          this.dlgTargetRelpath = "";
          this.dlgNewLevel = "";
          this.dlgNewSubject = "";
          this.dlgNewTheme = "";
          this._openActionDialog("bulk-move", "Déplacer " + this.selectedKeys.length + " question(s)");
        },
        confirmBulkDelete: function () {
          var self = this;
          var items = this._selectedItems();
          if (!items.length) {
            return;
          }
          this._openConfirm(
            "Supprimer " + items.length + " question(s) ?",
            "Les " + items.length + " questions sélectionnées seront retirées définitivement de leurs fichiers.",
            function () {
              return postJson("/api/banque/questions/lot", {
                action: "delete",
                items: items,
              }).then(function () {
                var openKey = self.relpath + "#" + self.originalQid;
                if (self.editorOpen && !self.isNewQuestion && self.selectedKeys.indexOf(openKey) !== -1) {
                  self.editorOpen = false;
                  self._resetEditor();
                }
                self.selectedKeys = [];
                return self._refreshAfterBankMutation();
              });
            }
          );
        },
        openRenameThemeModal: function () {
          var file = this.selectedTreeFile;
          if (!file) {
            return;
          }
          this.dlgRenameTheme = file.theme || "";
          this._openActionDialog("rename-theme", "Renommer le thème");
        },
        openMergeThemeModal: function () {
          var file = this.selectedTreeFile;
          if (!file) {
            return;
          }
          this.dlgMergeTarget = "";
          this.dlgMergeDelete = true;
          this._openActionDialog("merge-theme", "Fusionner le thème");
        },
        confirmDeleteTheme: function () {
          var self = this;
          var file = this.selectedTreeFile;
          if (!file) {
            return;
          }
          this._openConfirm(
            "Supprimer le fichier thème ?",
            "Le fichier vide " + file.relpath + " sera supprimé de la banque.",
            function () {
              return fetchJson("/api/banque/theme?relpath=" + encodeURIComponent(file.relpath), {
                method: "DELETE",
              }).then(function () {
                self.treeSelectedRelpath = "";
                self.fTheme = "";
                return self._refreshAfterBankMutation();
              });
            }
          );
        },
        submitActionDialog: function () {
          var self = this;
          if (this.dialogBusy) {
            return;
          }
          this._pullFields(this.$refs.actionDialogForm);
          this.dialogError = "";
          this.dialogBusy = true;

          var req;
          if (this.dialogKind === "move") {
            var moveBody = { relpath: this.relpath, qid: this.originalQid };
            if (this.dlgTargetRelpath === NEW_FILE) {
              moveBody.new_file = {
                level: this.dlgNewLevel.trim(),
                subject: this.dlgNewSubject.trim(),
                theme: slugTheme(this.dlgNewTheme),
              };
            } else {
              moveBody.target_relpath = this.dlgTargetRelpath;
            }
            req = postJson("/api/banque/question/deplacer", moveBody).then(function (res) {
              return self._refreshAfterBankMutation().then(function () {
                self.openQuestion(res.to_relpath, res.qid);
                self.saveMessage = "Question déplacée vers " + res.to_relpath + ".";
              });
            });
          } else if (this.dialogKind === "bulk-move") {
            var bMove = { action: "move", items: this._selectedItems() };
            if (this.dlgTargetRelpath === NEW_FILE) {
              bMove.new_file = {
                level: this.dlgNewLevel.trim(),
                subject: this.dlgNewSubject.trim(),
                theme: slugTheme(this.dlgNewTheme),
              };
            } else {
              bMove.target_relpath = this.dlgTargetRelpath;
            }
            req = postJson("/api/banque/questions/lot", bMove).then(function () {
              self.selectedKeys = [];
              return self._refreshAfterBankMutation();
            });
          } else if (this.dialogKind === "bulk-tag") {
            req = postJson("/api/banque/questions/lot", {
              action: "tag",
              items: this._selectedItems(),
              set_skill: Boolean(this.dlgSetSkill),
              skill: this.dlgSkill.trim(),
              set_levels: Boolean(this.dlgSetLevels),
              levels: splitLevels(this.dlgLevels),
              set_diff: Boolean(this.dlgSetDiff),
              diff: this.dlgDiff ? parseInt(this.dlgDiff, 10) : null,
            }).then(function () {
              return self._refreshAfterBankMutation();
            });
          } else if (this.dialogKind === "rename-theme") {
            req = postJson("/api/banque/theme/renommer", {
              relpath: this.treeSelectedRelpath,
              new_theme: slugTheme(this.dlgRenameTheme),
            }).then(function (res) {
              self.treeSelectedRelpath = res.new_relpath;
              self.fTheme = res.theme;
              return self._refreshAfterBankMutation();
            });
          } else if (this.dialogKind === "merge-theme") {
            req = postJson("/api/banque/theme/fusionner", {
              source_relpath: this.treeSelectedRelpath,
              target_relpath: this.dlgMergeTarget,
              delete_source: Boolean(this.dlgMergeDelete),
            }).then(function (res) {
              if (res.deleted_source) {
                self.treeSelectedRelpath = res.target_relpath;
              }
              return self._refreshAfterBankMutation();
            });
          } else {
            this.dialogBusy = false;
            return;
          }

          req
            .then(function () {
              self.dialogBusy = false;
              if (self.$refs.actionDialog && self.$refs.actionDialog.open) {
                self.$refs.actionDialog.close("apply");
              }
            })
            .catch(function (err) {
              self.dialogBusy = false;
              self.dialogError = (err && err.message) || "Opération impossible.";
            });
        },

        /* ------------------------------------------------ enregistrement */
        save: function () {
          var self = this;
          if (this.busy) {
            return;
          }
          this._pullFields(this.$refs.editorForm);
          var body = { mode: this.mode };
          if (this.isNewQuestion) {
            if (this.targetRelpath === NEW_FILE) {
              body.new_file = { level: this.newLevel.trim(), subject: this.newSubject.trim(), theme: this.newTheme.trim() };
            } else if (this.targetRelpath) {
              body.relpath = this.targetRelpath;
            } else {
              this.formErrors = ["Choisissez le fichier (thème) de destination."];
              return;
            }
          } else {
            body.relpath = this.relpath;
            body.original_qid = this.originalQid;
          }
          if (this.mode === "visual") {
            body.question = this._questionPayload(true);
          } else {
            if (this.isNewQuestion) {
              var targetTheme = this._targetTheme();
              if (targetTheme) {
                this.rawLatex = rewriteElementTheme(this.rawLatex, targetTheme);
              }
            }
            body.latex = this.rawLatex;
            body.meta = {
              skill: this.metaSkill.trim(),
              levels: splitLevels(this.metaLevels),
              diff: this.metaDiff ? parseInt(this.metaDiff, 10) : null,
            };
            body.snippets = this.snippets;
          }
          this.busy = true;
          this.formErrors = [];
          this.warnings = [];
          this.saveMessage = "";
          postJson("/api/banque/question", body)
            .then(function (res) {
              self.busy = false;
              self.isNewQuestion = false;
              self.relpath = res.relpath;
              self.originalQid = res.qid;
              self.qId = res.qid;
              self.rawLatex = res.latex;
              self.latexPreview = res.latex;
              self.snippets = Object.assign({}, self.snippets, res.snippets || {});
              self.previewTarget = res.preview || null;
              self.warnings = res.warnings || [];
              self.dirty = false;
              self.saveMessage = (res.created ? "✓ Question créée dans " : "✓ Question enregistrée dans ") + res.relpath + ".";
              self._lastFacetKey = "";
              self._search(false);
            })
            .catch(function (err) {
              self.busy = false;
              self.formErrors = err.errors && err.errors.length ? err.errors : [err.message || "Échec de l'enregistrement."];
            });
        },

        /* ------------------------------------------------ aperçu PDF (loupe) */
        openLoupe: function () {
          var self = this;
          if (!this.editorOpen || this.loupeBusy) {
            return;
          }
          if (loupeSource) {
            loupeSource.close();
            loupeSource = null;
          }
          this.loupeToken += 1;
          var token = this.loupeToken;
          this.loupeVisible = true;
          this.loupeBusy = true;
          this.loupePct = 0;
          this.loupeRev = "";
          this.loupePages = 0;
          this.loupeErrors = [];
          this.loupeMessage = "Préparation de l'aperçu…";

          var useSaved = !this.isNewQuestion && !this.dirty && Boolean(this.previewTarget);
          if (useSaved) {
            var target = this.previewTarget;
            postJson("/api/conception/loupe", {
              level: target.level,
              subject: target.subject,
              theme: target.theme,
              id: target.id,
              answer_format: this.qType === "short" ? "short" : "qcm",
            })
              .then(function (data) {
                if (token !== self.loupeToken) {
                  return;
                }
                if (data.cached) {
                  self._loupeMeta(data.rev, token);
                  return;
                }
                document.dispatchEvent(new window.CustomEvent("amc:job", { detail: { id: data.job_id, label: "Loupe · " + target.id } }));
                self._listenLoupe(data.job_id, token);
              })
              .catch(function (err) {
                if (token === self.loupeToken) {
                  self.loupeBusy = false;
                  self.loupeMessage = err.message || "Aperçu impossible.";
                }
              });
            return;
          }

          this._pullFields(this.$refs.editorForm);
          var draftBody = {
            mode: this.mode,
            relpath: this.relpath || (this.targetRelpath && this.targetRelpath !== NEW_FILE ? this.targetRelpath : null),
            theme: this._targetTheme() || "apercu",
            level: this.newLevel ? this.newLevel.trim() : this.fLevel || "2nde",
            subject: this.newSubject ? this.newSubject.trim() : this.fSubject || "maths",
          };
          if (this.mode === "visual") {
            draftBody.question = this._questionPayload(false);
          } else {
            draftBody.latex = this.rawLatex;
            draftBody.snippets = this.snippets;
          }
          postJson("/api/banque/loupe-brouillon", draftBody)
            .then(function (data) {
              if (token !== self.loupeToken) {
                return;
              }
              document.dispatchEvent(new window.CustomEvent("amc:job", { detail: { id: data.job_id, label: data.label || "Aperçu PDF (brouillon)" } }));
              self._listenLoupe(data.job_id, token);
            })
            .catch(function (err) {
              if (token === self.loupeToken) {
                self.loupeBusy = false;
                self.loupeErrors = err.errors && err.errors.length ? err.errors : [];
                self.loupeMessage = err.message || "Aperçu brouillon impossible.";
              }
            });
        },
        _listenLoupe: function (jobId, token) {
          var self = this;
          var source = new window.EventSource("/api/jobs/" + encodeURIComponent(jobId) + "/events");
          loupeSource = source;
          function parse(event) {
            try {
              return JSON.parse(event.data || "{}");
            } catch (e) {
              return {};
            }
          }
          function finish() {
            source.close();
            if (loupeSource === source) {
              loupeSource = null;
            }
            return token === self.loupeToken;
          }
          source.addEventListener("progress", function (event) {
            if (token === self.loupeToken) {
              var data = parse(event);
              self.loupePct = data.pct || 0;
              if (data.message) {
                self.loupeMessage = data.message;
              }
            }
          });
          source.addEventListener("done", function (event) {
            var result = parse(event).result || {};
            if (finish()) {
              if (result.rev) {
                self._loupeMeta(result.rev, token);
              } else {
                self.loupeBusy = false;
                self.loupeMessage = "Compilation interrompue.";
              }
            }
          });
          source.addEventListener("error", function (event) {
            if (!event.data) {
              return;
            }
            if (finish()) {
              self.loupeBusy = false;
              self.loupeMessage = parse(event).error || "Erreur pendant la compilation.";
            }
          });
          source.addEventListener("cancelled", function () {
            if (finish()) {
              self.loupeBusy = false;
              self.loupeMessage = "Compilation annulée.";
            }
          });
        },
        _loupeMeta: function (rev, token) {
          var self = this;
          return fetchJson("/api/conception/apercu/" + encodeURIComponent(rev) + "/meta")
            .then(function (meta) {
              if (token !== self.loupeToken) {
                return;
              }
              self.loupeBusy = false;
              self.loupePct = 100;
              self.loupeRev = meta.ok ? rev : "";
              self.loupePages = meta.page_count || 0;
              /* Messages lisibles uniquement (jamais le journal LaTeX brut). */
              self.loupeErrors = (meta.errors || []).slice(0, 3);
              self.loupeMessage = meta.ok ? "Aperçu prêt." : "La compilation a échoué : vérifiez les formules et le texte.";
            })
            .catch(function () {
              if (token === self.loupeToken) {
                self.loupeBusy = false;
                self.loupeMessage = "Aperçu introuvable.";
              }
            });
        },

        /* ------------------------------------------------ synchro WebDAV */
        get syncWebdavLabel() {
          return this.syncingWebdav ? "☁️ Synchro…" : "☁️ Synchro";
        },

        syncWebdav: function () {
          var self = this;
          this.syncingWebdav = true;
          this.searchError = "";
          fetchJson("/api/banque/webdav/sync", { method: "POST" })
            .then(function (data) {
              self.syncingWebdav = false;
              var pulled = (data.pulled || []).length;
              var pushed = (data.pushed || []).length;
              var conflicts = (data.conflicts || []).length;
              var msg = data.read_only
                ? "Synchro Nuage (lecture seule) : " + pulled + " reçu(s)"
                : "Synchro Nuage : " + pulled + " reçu(s), " + pushed + " envoyé(s)";
              if (conflicts > 0) {
                msg += ", " + conflicts + " conflit(s) sauvegardé(s) (.conflit.*)";
              }
              Alpine.store("toast").show(msg, conflicts > 0 ? "warn" : "ok");
              self.loadFacets();
              self.search();
            })
            .catch(function (err) {
              self.syncingWebdav = false;
              var msg = err && err.message ? err.message : "Synchronisation WebDAV impossible.";
              self.searchError = msg;
              Alpine.store("toast").show(msg, "ko");
            });
        },

        _closeAuxPanels: function (keep) {
          if (keep !== "io") { this.ioOpen = false; }
          if (keep !== "subjects") { this.subjectsOpen = false; }
          if (keep !== "doc") { this.docOpen = false; }
          if (keep !== "ai") { this.aiOpen = false; }
          if (keep !== "ma") { this.maOpen = false; }
        },

        /* ------------------------------------------------ import / export & médias */
        toggleIo: function () {
          if (this.ioOpen) {
            this.closeIo();
          } else {
            this._closeAuxPanels("io");
            this.ioOpen = true;
            if (!this.ioLevel && this.fLevel) {
              this.ioLevel = this.fLevel;
            }
            if (!this.ioSubject && this.fSubject) {
              this.ioSubject = this.fSubject;
            }
            if (!this.zipLevel && this.fLevel) {
              this.zipLevel = this.fLevel;
            }
            if (!this.zipSubject && this.fSubject) {
              this.zipSubject = this.fSubject;
            }
          }
        },
        closeIo: function () {
          this.ioOpen = false;
        },

        /* ------------------------------------------------ matières (subjects.json) */
        toggleSubjects: function () {
          if (this.subjectsOpen) {
            this.closeSubjects();
          } else {
            this._closeAuxPanels("subjects");
            this.subjectsOpen = true;
            this.loadSubjects();
          }
        },
        closeSubjects: function () {
          this.subjectsOpen = false;
        },
        loadSubjects: function () {
          var self = this;
          fetchJson("/api/banque/matieres")
            .then(function (data) {
              self.subjectItems = (data && data.subjects) || [];
            })
            .catch(function () {});
        },
        saveSubject: function () {
          this._pullFields(this.$refs.subjectsPanel);
          var slug = this.subjSlug.trim();
          var label = this.subjLabel.trim();
          if (!slug) {
            this.subjMessage = "Saisissez un identifiant de matière (ex. biologie-cellulaire).";
            return;
          }
          var self = this;
          this.subjBusy = true;
          this.subjMessage = "";
          postJson("/api/banque/matieres", { slug: slug, label: label })
            .then(function (res) {
              self.subjBusy = false;
              self.subjSlug = "";
              self.subjLabel = "";
              self.subjMessage = "Matière enregistrée : " + (res.subject ? res.subject.label : slug);
              self.loadSubjects();
              self.loadAllFacets();
              self.loadFacets();
            })
            .catch(function (err) {
              self.subjBusy = false;
              self.subjMessage = (err && err.message) || "Impossible d'enregistrer la matière.";
            });
        },
        deleteSubject: function (event) {
          var el = event && event.currentTarget;
          var slug = el ? el.getAttribute("data-slug") : "";
          if (!slug) {
            return;
          }
          var self = this;
          this.subjBusy = true;
          window.fetch("/api/banque/matieres/" + encodeURIComponent(slug), { method: "DELETE" })
            .then(function (r) {
              if (!r.ok) {
                throw new Error("Suppression impossible.");
              }
              return r.json();
            })
            .then(function () {
              self.subjBusy = false;
              self.subjMessage = "Matière retirée de subjects.json : " + slug;
              self.loadSubjects();
              self.loadAllFacets();
              self.loadFacets();
            })
            .catch(function (err) {
              self.subjBusy = false;
              self.subjMessage = (err && err.message) || "Suppression impossible.";
            });
        },

        /* ------------------------------------------------ QCM sur document partagé */
        toggleDoc: function () {
          if (this.docOpen) {
            this.closeDoc();
          } else {
            this._closeAuxPanels("doc");
            this.docOpen = true;
            if (!this.docLevel && this.fLevel) { this.docLevel = this.fLevel; }
            if (!this.docSubject && this.fSubject) { this.docSubject = this.fSubject; }
          }
        },
        closeDoc: function () {
          this.docOpen = false;
        },
        addDocQuestion: function () {
          if (this.docQuestions.length >= 10) { return; }
          this.docQuestions.push({
            qtype: "qcm",
            stem: "",
            choices: [{ text: "", correct: true }, { text: "", correct: false }, { text: "", correct: false }],
            shortAnswer: "",
          });
        },
        removeDocQuestion: function (event) {
          var idx = parseInt(event.currentTarget.getAttribute("data-doc-q"), 10);
          if (this.docQuestions.length > 2 && !isNaN(idx)) {
            this.docQuestions.splice(idx, 1);
          }
        },
        onDocQType: function (event) {
          var idx = parseInt(event.currentTarget.getAttribute("data-doc-q"), 10);
          var q = this.docQuestions[idx];
          if (!q) { return; }
          q.qtype = event.currentTarget.value || "qcm";
          if (q.qtype === "truefalse") {
            q.choices = [{ text: "Vrai", correct: true }, { text: "Faux", correct: false }];
          } else if (q.qtype !== "short" && (!q.choices || !q.choices.length)) {
            q.choices = [{ text: "", correct: true }, { text: "", correct: false }];
          }
        },
        onDocQStem: function (event) {
          var idx = parseInt(event.currentTarget.getAttribute("data-doc-q"), 10);
          if (this.docQuestions[idx]) {
            this.docQuestions[idx].stem = event.currentTarget.value;
          }
        },
        onDocChoiceCorrect: function (event) {
          var qi = parseInt(event.currentTarget.getAttribute("data-doc-q"), 10);
          var ci = parseInt(event.currentTarget.getAttribute("data-doc-c"), 10);
          var q = this.docQuestions[qi];
          if (q && q.choices[ci]) {
            q.choices[ci].correct = Boolean(event.currentTarget.checked);
          }
        },
        onDocChoiceText: function (event) {
          var qi = parseInt(event.currentTarget.getAttribute("data-doc-q"), 10);
          var ci = parseInt(event.currentTarget.getAttribute("data-doc-c"), 10);
          var q = this.docQuestions[qi];
          if (q && q.choices[ci]) {
            q.choices[ci].text = event.currentTarget.value;
          }
        },
        onDocShortAnswer: function (event) {
          var qi = parseInt(event.currentTarget.getAttribute("data-doc-q"), 10);
          if (this.docQuestions[qi]) {
            this.docQuestions[qi].shortAnswer = event.currentTarget.value;
          }
        },
        saveSharedDocument: function () {
          this._pullFields(this.$refs.docPanel);
          var self = this;
          this.docBusy = true;
          this.docMessage = "";
          this.docErrors = [];
          var payload = {
            doc_title: this.docTitle.trim(),
            doc_text: this.docText.trim(),
            doc_id: this.docId.trim(),
            relpath: this.docRelpath || null,
            new_file: this.docRelpath ? null : {
              level: this.docLevel.trim(),
              subject: this.docSubject.trim(),
              theme: this.docTheme.trim(),
            },
            questions: this.docQuestions.map(function (q) {
              var isShort = q.qtype === "short";
              return {
                qtype: q.qtype === "truefalse" ? "qcm" : q.qtype,
                stem: q.stem.trim(),
                choices: isShort ? [] : (q.choices || []).map(function (c) {
                  return { text: c.text.trim(), correct: Boolean(c.correct) };
                }),
                short_answers: isShort && q.shortAnswer.trim() ? [q.shortAnswer.trim()] : [],
              };
            }),
          };
          postJson("/api/banque/document-partage", payload)
            .then(function (res) {
              self.docBusy = false;
              self.docMessage = res.count + " question(s) enregistrée(s) dans " + res.relpath + " (" + res.qids.join(", ") + ").";
              self.loadAllFacets();
              self.loadFacets();
              self.search();
            })
            .catch(function (err) {
              self.docBusy = false;
              self.docErrors = (err && err.errors && err.errors.length) ? err.errors : [err.message || "Enregistrement impossible."];
            });
        },
        exportCsv: function () {
          this._pullFields(this.$refs.filters);
          var params = new URLSearchParams();
          if (this.fLevel) { params.set("level", this.fLevel); }
          if (this.fSubject) { params.set("subject", this.fSubject); }
          if (this.fTheme) { params.set("theme", this.fTheme); }
          if (this.fSkill && !this.fNoSkill) { params.set("skill", this.fSkill); }
          if (this.fDiff) { params.set("diff", this.fDiff); }
          if (this.fFormat) { params.set("format", this.fFormat); }
          if (this.fText) { params.set("q", this.fText); }
          if (this.fNoSkill) { params.set("no_skill", "true"); }
          window.location.assign("/api/banque/export/csv?" + params.toString());
        },
        _buildImportForm: function () {
          this._pullFields(this.$refs.ioPanel);
          var form = new FormData();
          form.append("fmt", this.ioFmt || "csv");
          form.append("relpath", this.ioRelpath || "");
          form.append("level", this.ioLevel || "");
          form.append("subject", this.ioSubject || "");
          form.append("theme", this.ioTheme || "");
          form.append("text", this.ioText || "");
          var fileEl = this.$refs.ioFile;
          if (fileEl && fileEl.files && fileEl.files[0]) {
            form.append("file", fileEl.files[0]);
          }
          return form;
        },
        previewImport: function () {
          var self = this;
          if (this.ioBusy) {
            return;
          }
          this.ioBusy = true;
          this.ioErrors = [];
          this.ioMessage = "Analyse en cours…";
          fetchJson("/api/banque/import/apercu", { method: "POST", body: this._buildImportForm() })
            .then(function (data) {
              var dups = (data.duplicates || []).length;
              self.ioErrors = data.errors || [];
              self.ioMessage =
                data.count +
                " question(s) détectée(s) pour « " +
                data.theme +
                " »" +
                (dups ? " (" + dups + " doublon(s) ignoré(s))" : "") +
                ".";
            })
            .catch(function (err) {
              self.ioMessage = err.message || "Erreur d'analyse.";
              self.ioErrors = err.errors || [];
            })
            .finally(function () {
              self.ioBusy = false;
            });
        },
        commitImport: function () {
          var self = this;
          if (this.ioBusy) {
            return;
          }
          this.ioBusy = true;
          this.ioErrors = [];
          this.ioMessage = "Importation en cours…";
          fetchJson("/api/banque/import/appliquer", { method: "POST", body: this._buildImportForm() })
            .then(function (data) {
              self.ioErrors = data.errors || [];
              self.ioMessage =
                data.imported_count +
                " question(s) importée(s) dans " +
                data.relpath +
                ".";
              self.loadAllFacets();
              self._search(false);
            })
            .catch(function (err) {
              self.ioMessage = err.message || "Échec de l'import.";
              self.ioErrors = err.errors || [];
            })
            .finally(function () {
              self.ioBusy = false;
            });
        },
        exportThemeZip: function () {
          this._pullFields(this.$refs.ioPanel);
          if (!this.zipExportRelpath) {
            return;
          }
          window.location.assign("/api/banque/theme/export?relpath=" + encodeURIComponent(this.zipExportRelpath));
        },
        importThemeZip: function () {
          var self = this;
          this._pullFields(this.$refs.ioPanel);
          var fileEl = this.$refs.zipFile;
          if (!fileEl || !fileEl.files || !fileEl.files[0]) {
            this.ioMessage = "Sélectionnez une archive .zip à importer.";
            return;
          }
          if (!this.zipLevel || !this.zipSubject) {
            this.ioMessage = "Indiquez le niveau et la matière de destination.";
            return;
          }
          var form = new FormData();
          form.append("level", this.zipLevel);
          form.append("subject", this.zipSubject);
          form.append("theme", this.zipTheme || "");
          form.append("file", fileEl.files[0]);
          this.ioBusy = true;
          this.ioErrors = [];
          this.ioMessage = "Import du thème (.zip)…";
          fetchJson("/api/banque/theme/import", { method: "POST", body: form })
            .then(function (data) {
              self.ioMessage =
                data.imported_count + " question(s) importée(s) dans " + data.relpath + ".";
              self.loadAllFacets();
              self._search(false);
            })
            .catch(function (err) {
              self.ioMessage = err.message || "Échec de l'import .zip.";
              self.ioErrors = err.errors || [];
            })
            .finally(function () {
              self.ioBusy = false;
            });
        },
        triggerImageUpload: function () {
          if (this.$refs.imageInput) {
            this.$refs.imageInput.value = "";
            this.$refs.imageInput.click();
          }
        },
        onImageSelected: function (event) {
          var self = this;
          var file = event && event.target && event.target.files && event.target.files[0];
          if (!file) {
            return;
          }
          this._pullFields(this.$refs.editor);
          var form = new FormData();
          form.append("file", file);
          if (this.relpath) {
            form.append("relpath", this.relpath);
          } else if (this.targetRelpath && this.targetRelpath !== NEW_FILE) {
            form.append("relpath", this.targetRelpath);
          } else {
            form.append("level", this.newLevel || this.fLevel || "");
            form.append("subject", this.newSubject || this.fSubject || "");
          }
          this.busy = true;
          this.saveMessage = "Envoi et traitement de l'image…";
          fetchJson("/api/banque/image", { method: "POST", body: form })
            .then(function (data) {
              self.warnings = data.warnings || [];
              if (self.mode === "visual") {
                self.mode = "raw";
                self.rawReason = "Question avec figure (\\includegraphics).";
                if (!self.rawLatex && self.latexPreview) {
                  self.rawLatex = self.latexPreview;
                }
              }
              var raw = (self.rawLatex || "").trim();
              self.rawLatex = raw ? raw + "\n" + data.latex_snippet : data.latex_snippet;
              self.saveMessage = "Image enregistrée dans snippets/" + data.filename + " (balise LaTeX ajoutée).";
            })
            .catch(function (err) {
              self.formErrors = err.errors && err.errors.length ? err.errors : [err.message || "Échec upload image."];
              self.saveMessage = "";
            })
            .finally(function () {
              self.busy = false;
            });
        },

        /* ------------------------------------------------ générateur IA */
        toggleAi: function () {
          if (this.aiOpen) {
            this.closeAi();
          } else {
            this._closeAuxPanels("ai");
            this.openAi();
          }
        },
        openAi: function () {
          var self = this;
          this.aiOpen = true;
          if (!this.aiLevelChoice && this.fLevel) {
            this.aiLevelChoice = this.fLevel;
          }
          if (!this.aiSubjectChoice && this.fSubject) {
            this.aiSubjectChoice = this.fSubject;
          }
          if (!this.aiThemeChoice && this.fTheme) {
            this.aiThemeChoice = this.fTheme;
          }
          this._normalizeAiTarget("");
          this.refreshAiPrivacy();
          /* Le DOM suit seul (:value + :selected) ; on ne fait que placer le focus. */
          this.$nextTick(function () {
            if (self.$refs.aiTopicInput) {
              self.$refs.aiTopicInput.focus();
            }
          });
        },
        /* Tout changement dans le panneau IA : synchronise le champ, puis la cohérence niveau / discipline / thème. */
        onAiFieldChange: function (event) {
          var self = this;
          var name = this.syncField(event);
          if (AI_TARGET_FIELDS.indexOf(name) === -1) {
            return;
          }
          this._normalizeAiTarget(name);
          var customRef = { aiLevelChoice: "aiLevelCustom", aiSubjectChoice: "aiSubjectCustom", aiThemeChoice: "aiThemeCustom" }[name];
          if (this[name] === NEW_FILE) {
            this.$nextTick(function () {
              var input = self.$refs[customRef];
              if (input) {
                input.focus();
              }
            });
          }
        },
        /* Thème choisi sans discipline → discipline déduite ; thème absent de la discipline choisie → remis à zéro. */
        _normalizeAiTarget: function (changed) {
          var self = this;
          var theme = this.aiThemeChoice;
          if (changed === "aiThemeChoice" && theme && theme !== NEW_FILE && !this.aiSubjectChoice) {
            var owners = [];
            (this.allFacets.themes || []).forEach(function (t) {
              if (t.theme === theme && owners.indexOf(t.subject) === -1) {
                owners.push(t.subject);
              }
            });
            if (owners.length === 1) {
              this.aiSubjectChoice = owners[0];
            }
          }
          if (theme && theme !== NEW_FILE && !this.aiThemes.some(function (t) { return t.theme === self.aiThemeChoice; })) {
            this.aiThemeChoice = "";
          }
        },
        closeAi: function () {
          this.aiOpen = false;
        },
        /* Verrou « local uniquement » : moteurs distants désactivés (le serveur les refuse aussi en 403). */
        refreshAiPrivacy: function () {
          var self = this;
          return fetchJson("/api/confidentialite/etat")
            .then(function (data) {
              self.aiLocalOnly = Boolean(data && data.local_uniquement);
            })
            .catch(function () {
              self.aiLocalOnly = false;
            })
            .then(function () {
              self._applyEngineGuard();
            });
        },
        _applyEngineGuard: function () {
          var select = this.$refs.aiEngine;
          if (!select) {
            return;
          }
          var locked = this.aiLocalOnly;
          var firstAllowed = -1;
          Array.prototype.forEach.call(select.options, function (opt, idx) {
            opt.disabled = locked && opt.getAttribute("data-remote") === "1";
            if (!opt.disabled && firstAllowed < 0) {
              firstAllowed = idx;
            }
          });
          var current = select.options[select.selectedIndex];
          if (current && current.disabled && firstAllowed >= 0) {
            select.selectedIndex = firstAllowed;
          }
          this.onAiEngineChange();
        },
        onAiEngineChange: function () {
          var select = this.$refs.aiEngine;
          var opt = select ? select.options[select.selectedIndex] : null;
          this.aiRemoteSelected = Boolean(opt && opt.getAttribute("data-remote") === "1");
        },
        _closeAiSource: function () {
          if (aiSource) {
            aiSource.close();
            aiSource = null;
          }
        },
        generateAi: function () {
          var self = this;
          if (this.aiBusy) {
            return;
          }
          /* Source de vérité = ce que l'utilisateur voit : relecture de tout le panneau avant l'envoi. */
          this._pullFields(this.$refs.aiPanel);
          var countRef = this.$refs.aiCount;
          var maxCount = parseInt((countRef && countRef.getAttribute("max")) || "50", 10);
          var count = parseInt((countRef && countRef.value) || "3", 10);
          var rawTheme = this.aiThemeChoice === NEW_FILE ? this.aiThemeCustom : this.aiThemeChoice;
          var cleanTheme = slugTheme(rawTheme);
          if (this.aiThemeChoice === NEW_FILE) {
            this.aiThemeCustom = cleanTheme;
          }
          var payload = {
            topic: String(this.aiTopic || "").trim(),
            level: String((this.aiLevelChoice === NEW_FILE ? this.aiLevelCustom : this.aiLevelChoice) || "").trim(),
            subject: String((this.aiSubjectChoice === NEW_FILE ? this.aiSubjectCustom : this.aiSubjectChoice) || "").trim(),
            theme: cleanTheme,
            count: isNaN(count) ? 3 : Math.min(Math.max(count, 1), maxCount),
            answer_format: this.aiFormat === "short" ? "short" : "qcm",
            engine: (this.$refs.aiEngine && this.$refs.aiEngine.value) || "auto",
            validate_latex: Boolean(this.aiValidate),
          };
          var missing = [];
          if (!payload.level) {
            missing.push("le niveau");
          }
          if (!payload.subject) {
            missing.push("la discipline");
          }
          if (!payload.theme) {
            missing.push("le thème cible");
          }
          if (!payload.topic) {
            missing.push("le sujet / notion");
          }
          if (missing.length) {
            this.aiMessage = "Renseignez " + missing.join(", ") + ".";
            return;
          }
          this._closeAiSource();
          this.aiTarget = { level: payload.level, subject: payload.subject };
          this.aiBusy = true;
          this.aiPct = 5;
          this.aiCards = [];
          this.aiMessage = "Envoi de la demande…";
          postJson("/api/banque/ia/generer", payload)
            .then(function (res) {
              self.aiJobId = res.job_id;
              document.dispatchEvent(
                new window.CustomEvent("amc:job", { detail: { id: res.job_id, label: res.label || "Génération IA" } })
              );
              self._listenAi(res.job_id);
            })
            .catch(function (err) {
              self.aiBusy = false;
              self.aiMessage = (err && err.message) || "Échec de la génération IA.";
            });
        },
        _listenAi: function (jobId) {
          var self = this;
          var source = new window.EventSource("/api/jobs/" + encodeURIComponent(jobId) + "/events");
          aiSource = source;
          function stop(message) {
            source.close();
            if (aiSource === source) {
              aiSource = null;
            }
            self.aiBusy = false;
            self.aiJobId = "";
            self.aiMessage = message;
          }
          source.addEventListener("progress", function (event) {
            var data = parseEvent(event);
            self.aiPct = data.pct || self.aiPct;
            if (data.message) {
              self.aiMessage = data.message;
            }
          });
          source.addEventListener("done", function (event) {
            var result = parseEvent(event).result || {};
            self.aiPct = 100;
            self.aiCards = (result.cards || []).map(function (card, i) {
              return {
                key: i + "::" + card.id,
                id: card.id,
                theme: card.theme,
                latex: card.latex,
                preview: card.preview,
                valid: card.valid,
                error: card.error || "",
                saved: false,
                saving: false,
                relpath: "",
              };
            });
            stop(
              result.ok
                ? self.aiCards.length + " question(s) générée(s) (" + (result.engine || "IA") + ") : relisez avant enregistrement."
                : (result.errors && result.errors[0]) || "Aucune question générée."
            );
          });
          source.addEventListener("error", function (event) {
            if (event.data) {
              stop(parseEvent(event).error || "Erreur de génération IA.");
            }
          });
          source.addEventListener("cancelled", function () {
            stop("Génération annulée.");
          });
        },
        cancelAi: function () {
          if (this.aiJobId) {
            fetchJson("/api/jobs/" + encodeURIComponent(this.aiJobId), { method: "DELETE" }).catch(function () {});
          }
        },

        /* ------------------------------------------------ MathALÉA (CoopMaths) */
        toggleMathalea: function () {
          if (this.maOpen) {
            this.closeMathalea();
          } else {
            this._closeAuxPanels("ma");
            this.maOpen = true;
            if (this.fLevel) { this.maTargetLevel = this.fLevel; }
            if (this.fSubject) { this.maTargetSubject = this.fSubject; }
            if (this.fTheme) { this.maTargetTheme = this.fTheme; }
            var self = this;
            this._searchMathalea().then(function (loaded) {
              if (loaded || self._maAutoTried || self.maCatalogBusy) { return null; }
              /* Pas de téléchargement automatique sur coopmaths.fr si le verrou RGPD local est actif. */
              return fetchJson("/api/confidentialite/etat")
                .then(function (data) { return Boolean(data && data.local_uniquement); })
                .catch(function () { return true; })
                .then(function (localOnly) {
                  if (localOnly) {
                    self.maMessage = "Mode local verrouillé : catalogue CoopMaths non téléchargé. Collez un export .tex (options avancées).";
                    return;
                  }
                  if (!self._maAutoTried && !self.maCatalogBusy) {
                    self._maAutoTried = true;
                    self.refreshMathaleaCatalog();
                  }
                });
            });
          }
        },
        closeMathalea: function () {
          this.maOpen = false;
        },
        onMaLevelChange: function (event) {
          this.syncField(event);
          this.maFilterTheme = "";
          this._searchMathalea();
        },
        refreshMathaleaCatalog: function () {
          var self = this;
          if (this.maCatalogBusy) { return; }
          this.maCatalogBusy = true;
          this.maMessage = "Chargement du catalogue CoopMaths…";
          postJson("/api/banque/mathalea/catalogue/actualiser", {})
            .then(function (res) {
              self.maCatalogBusy = false;
              self.maMessage = (res.amc_supported_count || 0) + " exercices compatibles prêts (" + (res.count || 0) + " au total).";
              self._searchMathalea();
            })
            .catch(function (err) {
              self.maCatalogBusy = false;
              self.maMessage = (err && err.message) || "Impossible d'actualiser le catalogue MathALÉA.";
            });
        },
        searchMathalea: function () {
          this._pullFields(this.$refs.mathaleaPanel);
          return this._searchMathalea();
        },
        _searchMathalea: function () {
          var self = this;
          var params = new window.URLSearchParams();
          if (this.maFilterLevel) { params.set("level", this.maFilterLevel); }
          if (this.maFilterTheme) { params.set("theme", this.maFilterTheme); }
          if (this.maFilterType) { params.set("amc_type", this.maFilterType); }
          if (this.maFilterText) { params.set("text", this.maFilterText); }
          params.set("amc_only", this.maAmcOnly ? "true" : "false");
          params.set("limit", "100");
          return fetchJson("/api/banque/mathalea/catalogue?" + params.toString())
            .then(function (data) {
              if (!data) { return false; }
              self.maCatalogLoaded = Boolean(data.loaded);
              self.maCatalogUpdatedAt = data.updated_at || "";
              self.maCatalogTotal = data.total || 0;
              self.maLevels = data.levels || [];
              self.maThemes = data.themes || [];
              self.maTypes = data.amc_types || [];
              self.maExercises = data.exercises || [];
              return self.maCatalogLoaded;
            })
            .catch(function () { return false; });
        },
        selectMathaleaExercise: function (event) {
          var el = event && event.currentTarget;
          var uuid = el ? el.getAttribute("data-uuid") : "";
          var ref = el ? el.getAttribute("data-ref") : "";
          for (var i = 0; i < this.maExercises.length; i += 1) {
            var ex = this.maExercises[i];
            if (ex.uuid === uuid && ex.ref === ref) {
              if (this.maBusy) {
                this.cancelMathalea();
                this._closeMaSource();
                this.maBusy = false;
                this.maJobId = "";
              }
              this._maGen += 1;
              var gen = this._maGen;
              this.maSelectedUuid = ex.uuid;
              this.maSelectedRef = ex.ref;
              this.maSelectedTitle = ex.titre;
              this.maSelectedQcmS3 = Boolean(ex.qcm_mode_s3);
              this.maSelectedFixed = ex.aleatoire === false;
              if (ex.bank_level) { this.maTargetLevel = ex.bank_level; }
              if (!this.maTargetSubject) { this.maTargetSubject = "maths"; }
              this.maTargetRelpath = NEW_FILE;
              this.maTargetTheme = safeMathaleaTheme(ex);
              this.maTargetSkill = ex.titre || "";
              if (this.$refs.mathaleaPanel && typeof this.$refs.mathaleaPanel.querySelector === "function") {
                var cntEl = this.$refs.mathaleaPanel.querySelector('[data-model="maCount"]');
                if (cntEl) { this._pullField(cntEl); }
              }
              var self = this;
              postJson("/api/banque/mathalea/suggerer", {
                ref: ex.ref || "",
                titre: ex.titre || "",
                theme_code: ex.theme_code || "",
                theme_label: ex.theme_label || "",
                bank_level: ex.bank_level || "2nde",
              })
                .then(function (sug) {
                  if (gen !== self._maGen) { return; }
                  if (sug) {
                    if (sug.matched && sug.relpath) {
                      self.maTargetRelpath = sug.relpath;
                    } else {
                      self.maTargetRelpath = NEW_FILE;
                    }
                    if (sug.level) { self.maTargetLevel = sug.level; }
                    if (sug.subject) { self.maTargetSubject = sug.subject; }
                    if (sug.theme) { self.maTargetTheme = sug.theme; }
                    if (sug.skill !== undefined) { self.maTargetSkill = sug.skill; }
                  }
                  self._generateMathalea(false, gen);
                })
                .catch(function () {
                  if (gen !== self._maGen) { return; }
                  self._generateMathalea(false, gen);
                });
              break;
            }
          }
        },
        onMaTargetRelpathChange: function (event) {
          this.syncField(event);
          if (this.maTargetRelpath && this.maTargetRelpath !== NEW_FILE) {
            var files = (this.allFacets && this.allFacets.files) || [];
            for (var i = 0; i < files.length; i += 1) {
              if (files[i].relpath === this.maTargetRelpath) {
                if (files[i].level_home) { this.maTargetLevel = files[i].level_home; }
                if (files[i].subject) { this.maTargetSubject = files[i].subject; }
                if (files[i].theme) { this.maTargetTheme = files[i].theme; }
                break;
              }
            }
          }
        },
        _closeMaSource: function () {
          if (maSource) {
            maSource.close();
            maSource = null;
          }
        },
        /* « 🔄 Autres variantes » : toujours l'exercice sélectionné dans le catalogue. */
        generateMathalea: function () {
          this._pullFields(this.$refs.mathaleaPanel);
          this._generateMathalea(false);
        },
        /* « ⚡ Convertir le .tex collé » : mode hors-ligne explicite. */
        convertMathaleaRawTex: function () {
          this._pullFields(this.$refs.mathaleaPanel);
          this._generateMathalea(true);
        },
        _generateMathalea: function (useRaw, forcedGen) {
          var self = this;
          if (this.maBusy) { return; }
          var rawTex = useRaw ? (this.maRawTex || "").trim() : "";
          var count = parseInt(this.maCount || "3", 10);
          var isExisting = Boolean(this.maTargetRelpath && this.maTargetRelpath !== NEW_FILE);
          var cleanTheme = isExisting
            ? this.maTargetRelpath.split("/").pop().replace(/\.tex$/, "")
            : slugTheme(this.maTargetTheme);
          if (!isExisting && cleanTheme && /\d$/.test(cleanTheme)) {
            cleanTheme = cleanTheme + "-ma";
          }
          this.maTargetTheme = cleanTheme;
          var payload = {
            uuid: useRaw ? "" : this.maSelectedUuid || "",
            ref: this.maSelectedRef || "",
            titre: this.maSelectedTitle || "",
            level: (this.maTargetLevel || "").trim(),
            subject: (this.maTargetSubject || "").trim(),
            theme: cleanTheme,
            relpath: isExisting ? this.maTargetRelpath : null,
            skill: (this.maTargetSkill || "").trim(),
            count: isNaN(count) ? 3 : Math.min(Math.max(count, 1), 20),
            qcm_mode_s3: Boolean(this.maSelectedQcmS3),
            validate_latex: Boolean(this.maValidate),
            raw_tex: rawTex || null,
          };
          if (!payload.level || !payload.subject || !payload.theme) {
            this.maMessage = "Renseignez le niveau, la matière et le thème cible.";
            return;
          }
          if (useRaw && !payload.raw_tex) {
            this.maMessage = "Collez d'abord un export .tex MathALÉA.";
            return;
          }
          if (!useRaw && (!payload.uuid || !payload.ref)) {
            this.maMessage = "Sélectionnez un exercice dans le catalogue ou collez un export .tex.";
            return;
          }
          this._closeMaSource();
          var gen = forcedGen !== undefined ? forcedGen : ++this._maGen;
          this.maTarget = {
            level: payload.level,
            subject: payload.subject,
            theme: payload.theme,
            relpath: payload.relpath,
            skill: payload.skill,
          };
          this.maBusy = true;
          this.maPct = 5;
          this.maCards = [];
          this.maMessage = "Démarrage de l'import MathALÉA…";
          postJson("/api/banque/mathalea/generer", payload)
            .then(function (res) {
              if (gen !== self._maGen) {
                /* Un autre lancement (clic rapide A → B) a pris le relais : on abandonne ce job. */
                fetchJson("/api/jobs/" + encodeURIComponent(res.job_id), { method: "DELETE" }).catch(function () {});
                return;
              }
              self.maJobId = res.job_id;
              document.dispatchEvent(
                new window.CustomEvent("amc:job", { detail: { id: res.job_id, label: res.label || "Import MathALÉA" } })
              );
              self._listenMathalea(res.job_id, gen);
            })
            .catch(function (err) {
              if (gen !== self._maGen) { return; }
              self.maBusy = false;
              self.maMessage = (err && err.message) || "Impossible de lancer l'import MathALÉA.";
            });
        },
        _listenMathalea: function (jobId, gen) {
          var self = this;
          var source = new window.EventSource("/api/jobs/" + encodeURIComponent(jobId) + "/events");
          maSource = source;
          function stale() {
            if (gen === undefined || gen === self._maGen) { return false; }
            source.close();
            if (maSource === source) { maSource = null; }
            return true;
          }
          function stop(message) {
            source.close();
            if (maSource === source) { maSource = null; }
            if (stale()) { return; }
            self.maBusy = false;
            self.maJobId = "";
            self.maMessage = message;
          }
          source.addEventListener("progress", function (event) {
            if (stale()) { return; }
            var data = parseEvent(event);
            self.maPct = data.pct || self.maPct;
            if (data.message) { self.maMessage = data.message; }
          });
          source.addEventListener("done", function (event) {
            if (stale()) { return; }
            var result = parseEvent(event).result || {};
            self.maPct = 100;
            self.maCards = (result.cards || []).map(function (card, i) {
              return {
                key: "ma-" + i + "::" + card.id,
                id: card.id,
                theme: card.theme,
                latex: card.latex,
                preview: card.preview,
                statement: card.statement || card.preview || "",
                choices: card.choices || [],
                short_answer: card.short_answer || "",
                valid: card.valid,
                needsAnswer: Boolean(card.needs_answer),
                error: card.error || "",
                saved: false,
                saving: false,
                relpath: "",
              };
            });
            stop(
              result.ok
                ? self.maCards.length + " question(s) prête(s) à relire / importer."
                : (result.errors && result.errors[0]) || "Aucune question exploitable."
            );
          });
          source.addEventListener("error", function (event) {
            if (stale()) { return; }
            if (event.data) { stop(parseEvent(event).error || "Erreur lors de l'import MathALÉA."); }
          });
          source.addEventListener("cancelled", function () {
            if (stale()) { return; }
            stop("Import MathALÉA annulé.");
          });
        },
        cancelMathalea: function () {
          if (this.maJobId) {
            fetchJson("/api/jobs/" + encodeURIComponent(this.maJobId), { method: "DELETE" }).catch(function () {});
          }
        },
        _maCard: function (event) {
          var el = event && event.currentTarget;
          var key = el ? el.getAttribute("data-key") : "";
          for (var i = 0; i < this.maCards.length; i += 1) {
            if (this.maCards[i].key === key) { return this.maCards[i]; }
          }
          return null;
        },
        _saveMaCard: function (card) {
          if (!card || card.saved || card.saving || card.valid === false) {
            return Promise.resolve(false);
          }
          var isExisting = Boolean(this.maTargetRelpath && this.maTargetRelpath !== NEW_FILE);
          var relpath = isExisting ? this.maTargetRelpath : (this.maTarget && this.maTarget.relpath) || null;
          var level = (this.maTargetLevel || (this.maTarget && this.maTarget.level) || "").trim();
          var subject = (this.maTargetSubject || (this.maTarget && this.maTarget.subject) || "maths").trim();
          var theme = relpath
            ? relpath.split("/").pop().replace(/\.tex$/, "")
            : slugTheme(this.maTargetTheme || card.theme || (this.maTarget && this.maTarget.theme) || "");
          var skill = (this.maTargetSkill || (this.maTarget && this.maTarget.skill) || "").trim();
          if (!level || !subject || !theme) {
            card.error = "Renseignez le niveau, la matière et le thème cible.";
            return Promise.resolve(false);
          }
          var self = this;
          var latexToSave = rewriteElementTheme(card.latex, theme);
          card.saving = true;
          return postJson("/api/banque/mathalea/enregistrer", {
            level: level,
            subject: subject,
            theme: theme,
            relpath: relpath,
            skill: skill,
            latex: latexToSave,
          })
            .then(function (saved) {
              card.saving = false;
              card.saved = true;
              card.relpath = saved.relpath;
              return true;
            })
            .catch(function (err) {
              card.saving = false;
              card.error = (err && err.message) || "Enregistrement refusé.";
              return false;
            });
        },
        saveMathaleaCard: function (event) {
          var self = this;
          var card = this._maCard(event);
          this._pullFields(this.$refs.mathaleaPanel);
          this._saveMaCard(card).then(function (ok) {
            if (ok) {
              self.loadAllFacets();
              self.loadFacets();
              self._search(false);
              self.maMessage = "Question « " + card.id + " » enregistrée dans " + card.relpath + ".";
            }
          });
        },
        saveAllMathaleaCards: function () {
          var self = this;
          var todo = this.maCards.filter(function (c) { return c.valid !== false && !c.saved && !c.saving; });
          if (!todo.length) { return; }
          this._pullFields(this.$refs.mathaleaPanel); /* une seule relecture du DOM pour tout le lot */
          var okCount = 0;
          todo.reduce(function (chain, card) {
            return chain.then(function () {
              return self._saveMaCard(card).then(function (ok) { if (ok) { okCount += 1; } });
            });
          }, Promise.resolve()).then(function () {
            if (okCount > 0) {
              self.loadAllFacets();
              self.loadFacets();
              self._search(false);
            }
            self.maMessage = okCount + " / " + todo.length + " question(s) enregistrée(s) dans la banque.";
          });
        },
        editMathaleaCard: function (event) {
          var card = this._maCard(event);
          if (!card) { return; }
          this._pullFields(this.$refs.mathaleaPanel);
          var isExisting = Boolean(this.maTargetRelpath && this.maTargetRelpath !== NEW_FILE);
          var existingRelpath = isExisting ? this.maTargetRelpath : "";
          var level = (this.maTargetLevel || (this.maTarget && this.maTarget.level) || "2nde").trim();
          var subject = (this.maTargetSubject || (this.maTarget && this.maTarget.subject) || "maths").trim();
          var theme = existingRelpath
            ? existingRelpath.split("/").pop().replace(/\.tex$/, "")
            : slugTheme(this.maTargetTheme || card.theme || (this.maTarget && this.maTarget.theme) || "");
          this.newQuestion();
          if (!existingRelpath) {
            var suffix = "/" + theme + ".tex";
            var files = (this.allFacets && this.allFacets.files) || [];
            for (var i = 0; i < files.length; i += 1) {
              var rel = files[i].relpath || "";
              if (rel === theme + ".tex" || rel.slice(-suffix.length) === suffix) {
                existingRelpath = rel;
                break;
              }
            }
          }
          if (existingRelpath) {
            this.targetRelpath = existingRelpath;
          } else {
            this.newLevel = level;
            this.newSubject = subject;
            this.newTheme = theme;
            this.targetRelpath = NEW_FILE;
          }
          this.rawLatex = rewriteElementTheme(card.latex, theme);
          var lvlMatch = String(card.latex || "").match(/^[ \t]*%[ \t]*niveaux[ \t]*:[ \t]*([^\n]+)/im);
          this.metaLevels = lvlMatch ? lvlMatch[1].trim() : level;
          this.metaSkill = (this.maTargetSkill || (this.maTarget && this.maTarget.skill) || "").trim();
          this.mode = "raw";
          this.rawReason = "Import MathALÉA prêt à retoucher.";
          this.closeMathalea();
        },
        _aiCard: function (event) {
          var el = event && event.currentTarget;
          var key = el ? el.getAttribute("data-key") : "";
          for (var i = 0; i < this.aiCards.length; i += 1) {
            if (this.aiCards[i].key === key) {
              return this.aiCards[i];
            }
          }
          return null;
        },
        _saveCard: function (card) {
          if (!card || !this.aiTarget || card.saved || card.saving || card.valid === false) {
            return Promise.resolve(null);
          }
          card.saving = true;
          return postJson("/api/banque/ia/enregistrer", {
            level: this.aiTarget.level,
            subject: this.aiTarget.subject,
            theme: card.theme,
            latex: card.latex,
          })
            .then(function (res) {
              card.saved = true;
              card.error = "";
              card.relpath = res.relpath;
              card.id = res.qid;
              return res;
            })
            .catch(function (err) {
              var details = err && err.errors && err.errors.length ? err.errors.join("\n") : "";
              card.error = ((err && err.message) || "Échec de l'enregistrement.") + (details ? "\n" + details : "");
              return null;
            })
            .then(function (res) {
              card.saving = false;
              return res;
            });
        },
        _afterAiSave: function (res, label) {
          this.aiMessage = label;
          this._lastFacetKey = "";
          this._search(false);
          this.openQuestion(res.relpath, res.qid);
        },
        saveAiCard: function (event) {
          var self = this;
          this._saveCard(this._aiCard(event)).then(function (res) {
            if (res) {
              self._afterAiSave(res, "✓ Question " + res.qid + " enregistrée dans " + res.relpath + " (ouverte dans l'éditeur).");
            }
          });
        },
        saveAllAiCards: function () {
          var self = this;
          var pending = this.aiCards.filter(function (c) {
            return !c.saved && !c.saving && c.valid !== false;
          });
          var saved = 0;
          var last = null;
          pending
            .reduce(function (chain, card) {
              return chain.then(function () {
                return self._saveCard(card).then(function (res) {
                  if (res) {
                    saved += 1;
                    last = res;
                  }
                });
              });
            }, Promise.resolve())
            .then(function () {
              if (last) {
                self._afterAiSave(last, "✓ " + saved + " question(s) enregistrée(s) dans " + last.relpath + ".");
              } else {
                self.aiMessage = "Aucune question enregistrée : consultez les erreurs sur les cartes.";
              }
            });
        },
        /* Ouvre la carte dans l'éditeur (nouvelle question, LaTeX brut puis visuel si possible) sans l'écrire. */
        editAiCard: function (event) {
          var card = this._aiCard(event);
          if (!card || !this.aiTarget || card.saved) {
            return;
          }
          var target = this.aiTarget;
          var relpath = target.level + "/" + target.subject + "/" + card.theme + ".tex";
          var known = this.fileOptions.some(function (f) {
            return f.relpath === relpath;
          });
          this._resetEditor();
          this.editorOpen = true;
          this.isNewQuestion = true;
          if (known) {
            this.targetRelpath = relpath;
          } else {
            this.targetRelpath = NEW_FILE;
            this.newLevel = target.level;
            this.newSubject = target.subject;
            this.newTheme = card.theme;
          }
          this.qId = card.id;
          this.mode = "raw";
          this.rawLatex = card.latex;
          this.latexPreview = card.latex;
          this.saveMessage = "Question générée par IA : relisez-la puis « Enregistrer dans la banque ».";
          this._toVisual(); /* état fraîchement posé : pas de relecture du DOM */
        },
        openAiCard: function (event) {
          var card = this._aiCard(event);
          if (card && card.saved && card.relpath) {
            this.openQuestion(card.relpath, card.id);
          }
        },

        /* ------------------------------------------------ getters (CSP : aucune expression inline) */
        get aiLevels() {
          return this.allFacets.levels || [];
        },
        get aiSubjects() {
          return this.allFacets.subjects || [];
        },
        get aiLevelOptions() {
          return optionRows(this.aiLevels, this.aiLevelChoice);
        },
        get aiSubjectOptions() {
          return optionRows(this.aiSubjects, this.aiSubjectChoice);
        },
        /* Nouvelle discipline : aucun thème existant à proposer (seulement « + Nouveau thème… »). */
        get aiThemes() {
          if (this.aiSubjectChoice === NEW_FILE) {
            return [];
          }
          return themeRows(this.allFacets.themes, this.aiSubjectChoice, this.aiThemeChoice);
        },
        get aiLevelIsNew() {
          return this.aiLevelChoice === NEW_FILE;
        },
        get aiSubjectIsNew() {
          return this.aiSubjectChoice === NEW_FILE;
        },
        get aiThemeIsNew() {
          return this.aiThemeChoice === NEW_FILE;
        },
        get aiExpanded() {
          return this.aiOpen ? "true" : "false";
        },
        get aiLabel() {
          return this.aiBusy ? "Génération…" : "Générer";
        },
        get aiGenerateDisabled() {
          return this.aiBusy;
        },
        get aiCanSaveAll() {
          return (
            !this.aiBusy &&
            this.aiCards.filter(function (c) {
              return !c.saved && c.valid !== false;
            }).length > 1
          );
        },
        get aiCardList() {
          return this.aiCards.map(function (card) {
            var status = card.saved ? "✓ Dans la banque" : card.valid === false ? "Invalide" : "À relire";
            return {
              key: card.key,
              id: card.id,
              preview: card.preview,
              latex: card.latex,
              error: card.error || "",
              hasError: Boolean(card.error),
              status: status,
              saved: card.saved,
              badgeCls: card.saved ? "badge badge--ok" : card.valid === false ? "badge badge--ko" : "badge",
              cls: card.valid === false ? "ai-card ai-card--invalid" : "ai-card",
              saveDisabled: card.saved || card.saving || card.valid === false,
              editDisabled: card.saved || card.saving,
              saveLabel: card.saved ? "✓ Enregistrée" : card.saving ? "Enregistrement…" : "Enregistrer dans la banque",
            };
          });
        },
        get facetLevels() {
          return this.facets.levels || [];
        },
        get facetSubjects() {
          return this.facets.subjects || [];
        },
        get facetLevelOptions() {
          return optionRows(this.facetLevels, this.fLevel);
        },
        get facetSubjectOptions() {
          return optionRows(this.facetSubjects, this.fSubject);
        },
        get facetThemes() {
          return themeRows(this.facets.themes, this.fSubject, "");
        },
        get facetThemeOptions() {
          return themeRows(this.facets.themes, this.fSubject, this.fTheme);
        },
        get facetSkills() {
          return (this.facets.skills || []).map(function (s) {
            return {
              label: s.label,
              countLabel: s.count + " question(s)",
              selectLabel: s.label + " (" + s.count + ")",
            };
          });
        },
        get facetSkillOptions() {
          var current = this.fSkill;
          return this.facetSkills.map(function (s) {
            return { label: s.label, selectLabel: s.selectLabel, selected: s.label === current };
          });
        },
        get fileOptions() {
          return this.facets.files || [];
        },
        get fileOptionRows() {
          var current = this.targetRelpath;
          return this.fileOptions.map(function (f) {
            return { relpath: f.relpath, selected: f.relpath === current };
          });
        },
        get resultCountLabel() {
          if (this.totalResults > this.results.length) {
            return this.results.length + " / " + this.totalResults;
          }
          return String(this.results.length);
        },
        get hasMoreResults() {
          return this.results.length < this.totalResults && this.searchLimit < 1000;
        },
        get searchBtnLabel() {
          return this.searching ? "Recherche…" : "Rechercher";
        },
        get noResults() {
          return this.searched && !this.searchError && this.results.length === 0;
        },
        get resultRows() {
          var active = this.relpath + "#" + this.originalQid;
          var selected = this.selectedKeys;
          return this.results.map(function (r) {
            var fmt = r.multiple ? "questionmult" : r.compatible_qcm ? "qcm" : "short";
            var meta = [r.subject, r.theme];
            if (r.levels && r.levels.length) {
              meta.push(r.levels.join(", "));
            } else if (r.level_home) {
              meta.push(r.level_home);
            }
            meta.push(r.skill ? "🎯 " + r.skill : "sans compétence");
            var key = r.relpath + "#" + r.qid;
            return {
              key: key,
              relpath: r.relpath,
              qid: r.qid,
              preview: r.preview_text,
              formatLabel: FORMAT_LABELS[fmt],
              hasDiff: Boolean(r.diff),
              diffLabel: "diff. " + r.diff,
              metaLabel: meta.join(" · "),
              selected: selected.indexOf(key) !== -1,
              selectLabel: "Sélectionner " + r.qid,
              cls: key === active ? "bank-results__btn bank-results__btn--active" : "bank-results__btn",
            };
          });
        },
        get isFiltersTab() {
          return this.explorerTab === "filters";
        },
        get isTreeTab() {
          return this.explorerTab === "tree";
        },
        get filtersTabClass() {
          return this.explorerTab === "filters" ? "seg__btn seg__btn--active" : "seg__btn";
        },
        get treeTabClass() {
          return this.explorerTab === "tree" ? "seg__btn seg__btn--active" : "seg__btn";
        },
        get filtersTabSelected() {
          return this.explorerTab === "filters" ? "true" : "false";
        },
        get treeTabSelected() {
          return this.explorerTab === "tree" ? "true" : "false";
        },
        get treeGroups() {
          var files = this.allFacets.files || [];
          var sel = this.treeSelectedRelpath;
          var byLvl = {};
          files.forEach(function (f) {
            var lvl = f.level_home || "Transversal";
            var subj = f.subject || "general";
            if (!byLvl[lvl]) {
              byLvl[lvl] = {};
            }
            if (!byLvl[lvl][subj]) {
              byLvl[lvl][subj] = [];
            }
            byLvl[lvl][subj].push({
              relpath: f.relpath,
              label: f.domain ? f.domain + " / " + f.theme : f.theme,
              countLabel: String(f.count !== undefined ? f.count : 0),
              cls: f.relpath === sel ? "bank-tree__file bank-tree__file--active" : "bank-tree__file",
            });
          });
          return Object.keys(byLvl)
            .sort()
            .map(function (lvl) {
              var subjects = Object.keys(byLvl[lvl])
                .sort()
                .map(function (subj) {
                  return { key: lvl + "::" + subj, label: subj, files: byLvl[lvl][subj] };
                });
              return { key: lvl, label: lvl, subjects: subjects };
            });
        },
        get noTreeGroups() {
          return this.treeGroups.length === 0;
        },
        get selectedTreeFile() {
          var rel = this.treeSelectedRelpath;
          if (!rel) {
            return null;
          }
          return (this.allFacets.files || []).find(function (f) {
            return f.relpath === rel;
          }) || null;
        },
        get hasSelectedTreeFile() {
          return Boolean(this.selectedTreeFile);
        },
        get selectedTreeLabel() {
          var f = this.selectedTreeFile;
          return f ? "Thème sélectionné : " + f.relpath : "";
        },
        get selectedTreeDeleteDisabled() {
          var f = this.selectedTreeFile;
          return !f || Number(f.count || 0) > 0;
        },
        get hasResults() {
          return this.results.length > 0;
        },
        get hasSelection() {
          return this.selectedKeys.length > 0;
        },
        get selectionCountLabel() {
          return this.selectedKeys.length + " sélectionnée(s)";
        },
        get selectAllLabel() {
          if (!this.results.length) {
            return "Tout sélectionner";
          }
          var self = this;
          var allSel = this.results.every(function (r) {
            return self.selectedKeys.indexOf(r.relpath + "#" + r.qid) !== -1;
          });
          return allSel ? "Tout effacer" : "Tout sélectionner";
        },
        get isDlgMove() {
          return this.dialogKind === "move" || this.dialogKind === "bulk-move";
        },
        get isDlgBulkTag() {
          return this.dialogKind === "bulk-tag";
        },
        get isDlgRenameTheme() {
          return this.dialogKind === "rename-theme";
        },
        get isDlgMergeTheme() {
          return this.dialogKind === "merge-theme";
        },
        get dlgIsNewFile() {
          return this.dlgTargetRelpath === NEW_FILE;
        },
        get dlgSkillDisabled() {
          return !this.dlgSetSkill;
        },
        get dlgLevelsDisabled() {
          return !this.dlgSetLevels;
        },
        get dlgDiffDisabled() {
          return !this.dlgSetDiff;
        },
        get dlgFileOptionRows() {
          var cur = this.dlgTargetRelpath;
          return (this.allFacets.files || []).map(function (f) {
            return { relpath: f.relpath, selected: f.relpath === cur };
          });
        },
        get dlgMergeTargetRows() {
          var src = this.treeSelectedRelpath;
          var cur = this.dlgMergeTarget;
          return (this.allFacets.files || [])
            .filter(function (f) {
              return f.relpath !== src;
            })
            .map(function (f) {
              return { relpath: f.relpath, selected: f.relpath === cur };
            });
        },
        get hasEditor() {
          return this.editorOpen;
        },
        get noEditor() {
          return !this.editorOpen;
        },
        get isNew() {
          return this.isNewQuestion;
        },
        get isEditing() {
          return !this.isNewQuestion;
        },
        get isNewFile() {
          return this.targetRelpath === NEW_FILE;
        },
        get editorTitle() {
          return this.isNewQuestion ? "Nouvelle question" : "Question " + this.originalQid;
        },
        get editingLabel() {
          return "Fichier : " + this.relpath + " — l'identifiant " + this.originalQid + " est conservé (historique « déjà posée »).";
        },
        get isVisual() {
          return this.mode === "visual";
        },
        get isRaw() {
          return this.mode === "raw";
        },
        get visualTabClass() {
          return this.mode === "visual" ? "seg__btn seg__btn--active" : "seg__btn";
        },
        get rawTabClass() {
          return this.mode === "raw" ? "seg__btn seg__btn--active" : "seg__btn";
        },
        get visualTabSelected() {
          return this.mode === "visual" ? "true" : "false";
        },
        get rawTabSelected() {
          return this.mode === "raw" ? "true" : "false";
        },
        get rawReasonLabel() {
          return "Mode LaTeX brut : " + this.rawReason;
        },
        get isChoiceType() {
          return this.qType !== "short";
        },
        get isShortType() {
          return this.qType === "short";
        },
        get choicesFull() {
          return this.choices.length >= MAX_CHOICES;
        },
        get snippetRows() {
          var snippets = this.snippets || {};
          return Object.keys(snippets).map(function (name) {
            return { key: "s-" + name, title: "snippets/" + name + ".py", code: snippets[name] };
          });
        },
        get hasSnippets() {
          return Object.keys(this.snippets || {}).length > 0;
        },
        get choiceRows() {
          var total = this.choices.length;
          return this.choices.map(function (c, idx) {
            return {
              key: "c" + idx,
              index: idx,
              text: c.text,
              correct: c.correct,
              isFirst: idx === 0,
              isLast: idx === total - 1,
              checkLabel: "Bonne réponse (choix " + (idx + 1) + ")",
              textLabel: "Texte du choix " + (idx + 1),
            };
          });
        },
        get isDirty() {
          return Boolean(this.dirty);
        },
        get noPrevResult() {
          return this._currentResultIndex() <= 0;
        },
        get noNextResult() {
          var idx = this._currentResultIndex();
          return idx < 0 || idx + 1 >= this.results.length;
        },
        get _liveParts() {
          if (this.mode === "raw") {
            return extractRawPreviewParts(this.rawLatex);
          }
          var apiQtype = this.qType === "truefalse" ? "qcm" : this.qType;
          return {
            qtype: apiQtype,
            stem: this.stem,
            choices: apiQtype === "short" ? [] : this.choices,
            answers: apiQtype === "short" ? this.answers : [],
          };
        },
        get liveFormatLabel() {
          var fmt = this._liveParts.qtype;
          return FORMAT_LABELS[fmt] || "QCM";
        },
        get liveStemHtml() {
          if (this.mode === "raw") {
            return renderRawLatexStemHtml(this._liveParts.stem, this.snippets);
          }
          return renderRichStemHtml(this._liveParts.stem);
        },
        get liveChoiceRows() {
          var isRaw = this.mode === "raw";
          return (this._liveParts.choices || []).map(function (c, idx) {
            return {
              key: "lc" + idx,
              mark: c.correct ? "✓" : "○",
              cls: c.correct ? "bank-live__choice bank-live__choice--ok" : "bank-live__choice",
              html: isRaw ? renderRawInline(c.text || "…") : renderInlineFormatted(c.text || "…"),
            };
          });
        },
        get liveHasChoices() {
          return this.liveChoiceRows.length > 0;
        },
        get liveAnswerRows() {
          var isRaw = this.mode === "raw";
          return (this._liveParts.answers || [])
            .map(function (a, idx) {
              var clean = String(a || "").trim();
              if (!clean) {
                return null;
              }
              return { key: "la" + idx, html: isRaw ? renderRawInline(clean) : renderInlineFormatted(clean) };
            })
            .filter(Boolean);
        },
        get liveHasAnswers() {
          return this.liveAnswerRows.length > 0;
        },
        get answerRows() {
          return this.answers.map(function (a, idx) {
            return { key: "a" + idx, index: idx, text: a, label: idx === 0 ? "Réponse attendue" : "Variante " + idx };
          });
        },
        get hasFormErrors() {
          return this.formErrors.length > 0;
        },
        get formErrorRows() {
          return rows(this.formErrors, "e");
        },
        get hasWarnings() {
          return this.warnings.length > 0;
        },
        get warningRows() {
          return rows(this.warnings, "w");
        },
        get noLoupe() {
          return this.loupeBusy || !this.editorOpen;
        },
        get loupeHasPage() {
          return Boolean(this.loupeRev) && this.loupePages > 0;
        },
        get loupeHasErrors() {
          return this.loupeErrors.length > 0;
        },
        get loupeErrorRows() {
          return rows(this.loupeErrors, "l");
        },
        get loupeSrc() {
          return this.loupeRev ? "/api/conception/apercu/" + encodeURIComponent(this.loupeRev) + "/pages/1.webp" : "";
        },
        get ioExpanded() {
          return this.ioOpen ? "true" : "false";
        },
        get ioIsNewTarget() {
          return !this.ioRelpath;
        },
        get hasIoErrors() {
          return this.ioErrors.length > 0;
        },
        get ioErrorRows() {
          return rows(this.ioErrors, "io");
        },
        get noZipExport() {
          return !this.zipExportRelpath || this.ioBusy;
        },
        get subjectsExpanded() {
          return this.subjectsOpen ? "true" : "false";
        },
        get subjectItemRows() {
          return this.subjectItems || [];
        },
        get docExpanded() {
          return this.docOpen ? "true" : "false";
        },
        get docIsNewTarget() {
          return !this.docRelpath;
        },
        get docCantRemove() {
          return this.docQuestions.length <= 2;
        },
        get docFull() {
          return this.docQuestions.length >= 10;
        },
        get hasDocErrors() {
          return this.docErrors.length > 0;
        },
        get docErrorRows() {
          return rows(this.docErrors, "doc");
        },
        get docQuestionRows() {
          return this.docQuestions.map(function (q, qi) {
            return {
              key: "dq-" + qi,
              index: qi,
              title: "Question " + (qi + 1),
              qtype: q.qtype,
              stem: q.stem,
              isChoice: q.qtype !== "short",
              isShort: q.qtype === "short",
              shortAnswer: q.shortAnswer || "",
              choiceRows: (q.choices || []).map(function (c, ci) {
                return { key: "dc-" + qi + "-" + ci, index: ci, text: c.text, correct: c.correct };
              }),
            };
          });
        },
        get maExpanded() {
          return this.maOpen ? "true" : "false";
        },
        get maRefreshLabel() {
          return this.maCatalogBusy ? "Chargement…" : "🔄 Actualiser";
        },
        get maCatalogStatus() {
          if (this.maCatalogBusy && !this.maCatalogLoaded) {
            return "Chargement initial du catalogue MathALÉA…";
          }
          if (!this.maCatalogLoaded) {
            return "Catalogue non chargé. Cliquez sur « 🔄 Actualiser » pour récupérer les exercices CoopMaths.";
          }
          return this.maCatalogTotal + " exercice(s) trouvé(s) · cliquez sur un exercice pour voir des questions.";
        },
        get maLevelRows() {
          var cur = this.maFilterLevel;
          return (this.maLevels || []).map(function (lv) {
            return { code: lv.code, label: lv.label, selected: lv.code === cur };
          });
        },
        get maThemeRows() {
          var cur = this.maFilterTheme;
          return (this.maThemes || []).map(function (th) {
            return { code: th.code, label: th.label, selected: th.code === cur };
          });
        },
        get maTypeRows() {
          return this.maTypes || [];
        },
        get maHasExercises() {
          return (this.maExercises || []).length > 0;
        },
        get maShowEmptyHint() {
          return this.maCatalogLoaded && !this.maHasExercises;
        },
        get maCanConfigure() {
          return Boolean(this.maSelectedRef || (this.maRawTex && this.maRawTex.trim()));
        },
        get maTargetIsNew() {
          return !this.maTargetRelpath || this.maTargetRelpath === NEW_FILE;
        },
        get maFileOptionRows() {
          var cur = this.maTargetRelpath;
          return (this.allFacets.files || []).map(function (fl) {
            return { relpath: fl.relpath, selected: fl.relpath === cur };
          });
        },
        get maTargetSummary() {
          if (this.maTargetRelpath && this.maTargetRelpath !== NEW_FILE) {
            return "📁 Ajout dans le fichier existant : " + this.maTargetRelpath;
          }
          var lvl = (this.maTargetLevel || "2nde").trim();
          var subj = (this.maTargetSubject || "maths").trim();
          var th = (this.maTargetTheme || "mathalea").trim();
          return "✨ Création d'un nouveau fichier : " + lvl + "/" + subj + "/" + th + ".tex";
        },
        get maNeedSelection() {
          return !this.maCanConfigure && !this.maCards.length && !this.maBusy;
        },
        get maSelectedLegend() {
          if (!this.maSelectedRef) { return "Import depuis .tex collé"; }
          return this.maSelectedRef + " — " + this.maSelectedTitle;
        },
        get maExerciseRows() {
          var selUuid = this.maSelectedUuid;
          var selRef = this.maSelectedRef;
          var labels = {
            qcmMono: "QCM",
            qcmMult: "QCM mult.",
            AMCNum: "Réponse courte",
            AMCOpen: "Réponse libre",
          };
          return (this.maExercises || []).map(function (ex, idx) {
            var active = ex.uuid === selUuid && ex.ref === selRef;
            return {
              key: idx + "::" + ex.uuid + "::" + ex.ref,
              uuid: ex.uuid,
              ref: ex.ref,
              titre: ex.titre,
              amcLabel: labels[ex.amc_type] || ex.amc_type || "QCM",
              isFixed: ex.aleatoire === false,
              themeLabel: ex.theme_label || ex.theme_code,
              cls: active ? "bank-results__btn bank-results__btn--active" : "bank-results__btn",
            };
          });
        },
        get maRegenDisabled() {
          return this.maBusy || this.maSelectedFixed;
        },
        get maGenLabel() {
          if (this.maBusy) { return "Chargement…"; }
          return this.maSelectedFixed ? "Exercice fixe" : "🔄 Autres variantes";
        },
        get maCanSaveAll() {
          return this.maCards.some(function (c) { return c.valid !== false && !c.saved; });
        },
        get maCardList() {
          return this.maCards.map(function (c) {
            var ok = c.valid !== false;
            var choices = (c.choices || []).map(function (ch, ci) {
              return {
                key: c.key + "::ch-" + ci,
                label: (ch.correct ? "✓ " : "○ ") + ch.text,
                cls: ch.correct ? "ma-choice ma-choice--ok" : "ma-choice",
              };
            });
            return {
              key: c.key,
              id: c.id,
              statement: c.statement || c.preview,
              choices: choices,
              hasChoices: choices.length > 0,
              hasShortAnswer: Boolean(c.short_answer),
              shortLabel: c.short_answer ? "Réponse attendue : " + c.short_answer : "",
              latex: c.latex,
              error: c.error,
              hasError: Boolean(c.error),
              saved: c.saved,
              saveDisabled: c.saved || c.saving || !ok,
              editDisabled: c.saving,
              saveLabel: c.saved ? "✓ Ajoutée" : c.saving ? "Ajout…" : "+ Ajouter à la banque",
              status: c.saved ? "Ajoutée" : ok ? "Prête" : c.needsAnswer ? "À compléter" : "Incompatible",
              cls: ok ? "ai-card" : "ai-card ai-card--bad",
              badgeCls: c.saved ? "badge badge--ok" : ok ? "badge badge--ok" : "badge badge--ko",
            };
          });
        },
      };
    });
  });
})();
