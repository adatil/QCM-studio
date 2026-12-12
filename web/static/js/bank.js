/*
 * QCM Studio — Gestionnaire de banque (/banque) : explorateur studio.db + éditeur Question ↔ LaTeX.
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

  function rows(list, prefix) {
    return (list || []).map(function (text, idx) {
      return { key: prefix + idx, text: text };
    });
  }

  document.addEventListener("alpine:init", function () {
    var Alpine = window.Alpine;
    var loupeSource = null; /* flux SSE hors de l'état réactif */

    Alpine.data("bankManager", function () {
      return {
        facets: { levels: [], subjects: [], themes: [], files: [], skills: [] },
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
        previewTarget: null,

        loupeToken: 0,
        loupeVisible: false,
        loupeBusy: false,
        loupePct: 0,
        loupeMessage: "",
        loupeRev: "",
        loupePages: 0,
        loupeErrors: [],

        init: function () {
          this.loadFacets();
          this.search();
        },

        /* ------------------------------------------------ explorateur */
        _syncFiltersFromDom: function () {
          if (this.$refs.fLevelSelect) {
            this.fLevel = this.$refs.fLevelSelect.value || "";
          }
          if (this.$refs.fSubjectSelect) {
            this.fSubject = this.$refs.fSubjectSelect.value || "";
          }
          if (this.$refs.fThemeSelect) {
            this.fTheme = this.$refs.fThemeSelect.value || "";
          }
          if (this.$refs.fSkillSelect) {
            this.fSkill = this.$refs.fSkillSelect.value || "";
          }
          if (this.$refs.fDiffSelect) {
            this.fDiff = this.$refs.fDiffSelect.value || "";
          }
          if (this.$refs.fFormatSelect) {
            this.fFormat = this.$refs.fFormatSelect.value || "";
          }
          if (this.$refs.fTextInput) {
            this.fText = this.$refs.fTextInput.value || "";
          }
          if (this.$refs.fNoSkillCheck) {
            this.fNoSkill = Boolean(this.$refs.fNoSkillCheck.checked);
          }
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
              self.$nextTick(function () {
                if (self.$refs.fLevelSelect) {
                  self.$refs.fLevelSelect.value = self.fLevel;
                }
                if (self.$refs.fSubjectSelect) {
                  self.$refs.fSubjectSelect.value = self.fSubject;
                }
                if (self.$refs.fThemeSelect) {
                  self.$refs.fThemeSelect.value = self.fTheme;
                }
                if (self.$refs.fSkillSelect) {
                  self.$refs.fSkillSelect.value = self.fSkill;
                }
              });
            })
            .catch(function (err) {
              self.searchError = err.message || "Index de la banque indisponible.";
            });
        },
        search: function (keepLimit) {
          var self = this;
          this._syncFiltersFromDom();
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
          return this.search(true);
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
          this.search();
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
          return {
            id: id,
            theme: theme,
            qtype: this.qType,
            stem: this.stem,
            choices: isShort ? [] : this.choices.slice(),
            short_answers: isShort ? this.answers.slice() : [],
            skill: this.metaSkill.trim(),
            levels: splitLevels(this.metaLevels),
            diff: this.metaDiff ? parseInt(this.metaDiff, 10) : null,
            origin: this.isNewQuestion ? "editeur" : this.qOrigin,
          };
        },
        onFormInput: function () {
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
          var self = this;
          if (this.mode === "visual") {
            return;
          }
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
                self.onFormInput();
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
            self.onFormInput();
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
            this.onFormInput();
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
            this.onFormInput();
          }
        },

        /* ------------------------------------------------ enregistrement */
        save: function () {
          var self = this;
          if (this.busy) {
            return;
          }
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
              self.saveMessage = (res.created ? "✓ Question créée dans " : "✓ Question enregistrée dans ") + res.relpath + ".";
              self.loadFacets();
              self.search();
            })
            .catch(function (err) {
              self.busy = false;
              self.formErrors = err.errors && err.errors.length ? err.errors : [err.message || "Échec de l'enregistrement."];
            });
        },

        /* ------------------------------------------------ aperçu PDF (loupe) */
        openLoupe: function () {
          var self = this;
          var target = this.previewTarget;
          if (!target) {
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

        /* ------------------------------------------------ getters (CSP : aucune expression inline) */
        get facetLevels() {
          return this.facets.levels || [];
        },
        get facetSubjects() {
          return this.facets.subjects || [];
        },
        get facetThemes() {
          var subject = this.fSubject;
          var seen = {};
          return (this.facets.themes || [])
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
              return { key: t.subject + "/" + t.theme, theme: t.theme, label: subject ? t.theme : t.theme + " (" + t.subject + ")" };
            });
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
        get fileOptions() {
          return this.facets.files || [];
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
              cls: key === active ? "bank-results__btn bank-results__btn--active" : "bank-results__btn",
            };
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
          return this.choices.map(function (c, idx) {
            return {
              key: "c" + idx,
              index: idx,
              text: c.text,
              correct: c.correct,
              checkLabel: "Bonne réponse (choix " + (idx + 1) + ")",
              textLabel: "Texte du choix " + (idx + 1),
            };
          });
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
          return !this.previewTarget || this.loupeBusy;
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
      };
    });
  });
})();
