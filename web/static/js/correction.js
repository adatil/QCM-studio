/*
 * AMC Studio — écran Correction (compatible @alpinejs/csp).
 *
 * Même contrat que app.js : les directives ne référencent que des propriétés, des getters
 * ou des méthodes sans arguments ; les méthodes appelées depuis @click/@change reçoivent
 * l'événement et lisent leurs paramètres dans les attributs data-* de event.currentTarget.
 *
 * Chargé de façon synchrone (bloc extra_scripts de base.html) avant Alpine (defer) pour
 * enregistrer le composant « correction » avant son démarrage.
 *
 * RGPD : mode anonyme par défaut ; « ?noms=1 » n'est demandé au serveur que lorsque
 * l'utilisateur décoche explicitement « Anonyme ».
 */
(function () {
  "use strict";

  var API = "/api/correction/evaluations/";
  var FACTORS = { full: 1, half: 0.5, zero: 0 };
  var COPY_STATUS = {
    corrigee: { cls: "badge badge--ok", label: "Corrigée", rank: 4 },
    pre_ia: { cls: "badge badge--ok", label: "◐ Pré-notée IA", rank: 3 },
    a_verifier: { cls: "badge badge--partial", label: "À vérifier", rank: 2 },
    incomplete: { cls: "badge badge--ko", label: "Incomplète", rank: 1 },
    non_notee: { cls: "badge badge--empty", label: "Non notée", rank: 0 },
  };
  var VERDICTS = {
    correct: { cls: "vignette--ok", badge: "badge badge--ok" },
    partial: { cls: "vignette--partial", badge: "badge badge--partial" },
    wrong: { cls: "vignette--ko", badge: "badge badge--ko" },
    pending: { cls: "vignette--pending", badge: "badge badge--empty" },
  };
  var AI_HINTS = { correct: "suggère ✓", wrong: "suggère ✗", doubt: "doute" };
  var COPY_ZOOMS = [75, 100, 125, 150];
  var CV_VERDICTS = {
    correct: { item: "cv-item cv-item--ok", badge: "badge badge--ok", mark: "✓ " },
    partial: { item: "cv-item cv-item--partial", badge: "badge badge--partial", mark: "◐ " },
    wrong: { item: "cv-item cv-item--ko", badge: "badge badge--ko", mark: "✗ " },
    pending: { item: "cv-item cv-item--pending", badge: "badge badge--empty", mark: "" },
  };
  var SORT_KEYS = ["copy", "name", "score", "note", "short", "status"];
  var TEXT_INPUTS = { text: true, search: true, number: true, email: true, password: true, url: true, tel: true };

  function seg(value) {
    return encodeURIComponent(String(value));
  }

  function escapeHtml(text) {
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function renderKatexExpr(expr) {
    if (!window.katex || typeof window.katex.renderToString !== "function") {
      return escapeHtml(expr);
    }
    try {
      return window.katex.renderToString(expr, {
        throwOnError: false,
        strict: false,
        output: "mathml",
      });
    } catch (_err) {
      return escapeHtml(expr);
    }
  }

  function renderMathHtml(raw) {
    if (!raw) {
      return "";
    }
    var s = String(raw).trim();
    if (!s) {
      return "";
    }
    if (/\$([^$]+)\$/.test(s)) {
      var out = "";
      var lastIndex = 0;
      var re = /\$([^$]+)\$/g;
      var match;
      while ((match = re.exec(s)) !== null) {
        if (match.index > lastIndex) {
          out += escapeHtml(s.slice(lastIndex, match.index));
        }
        out += renderKatexExpr(match[1]);
        lastIndex = re.lastIndex;
      }
      if (lastIndex < s.length) {
        out += escapeHtml(s.slice(lastIndex));
      }
      return out;
    }
    var hasLatexSyntax = /[\\_{}^]/.test(s);
    if (!hasLatexSyntax && /[A-Za-zÀ-ÿ]{3,}\s+[A-Za-zÀ-ÿ]{2,}/.test(s)) {
      return escapeHtml(s);
    }
    return renderKatexExpr(s);
  }

  function closestEl(target, selector) {
    return target && target.closest ? target.closest(selector) : null;
  }

  function dataOf(event, name) {
    var target = event && event.currentTarget;
    return target ? target.getAttribute("data-" + name) : null;
  }

  function factorOf(event) {
    var key = dataOf(event, "grade");
    return Object.prototype.hasOwnProperty.call(FACTORS, key) ? FACTORS[key] : null;
  }

  function fmt(value) {
    if (value === null || value === undefined || value === "" || isNaN(Number(value))) {
      return "—";
    }
    return Number(value).toLocaleString("fr-FR", { maximumFractionDigits: 2 });
  }

  function isTyping(target) {
    if (!target) {
      return false;
    }
    if (target.isContentEditable) {
      return true;
    }
    var tag = target.tagName;
    if (tag === "TEXTAREA" || tag === "SELECT") {
      return true;
    }
    return tag === "INPUT" && Boolean(TEXT_INPUTS[(target.type || "text").toLowerCase()]);
  }

  /* Requête same-origin ; les erreurs portent le « detail » FastAPI et le code HTTP. */
  function send(url, options, asText) {
    var opts = options || {};
    opts.credentials = "same-origin";
    opts.headers = Object.assign({ Accept: asText ? "text/plain" : "application/json" }, opts.headers || {});
    return window.fetch(url, opts).then(function (resp) {
      return resp.text().then(function (body) {
        if (!resp.ok) {
          var detail = null;
          try {
            detail = JSON.parse(body).detail;
          } catch (err) {
            detail = null;
          }
          var error = new Error(typeof detail === "string" ? detail : "Requête refusée (HTTP " + resp.status + ").");
          error.status = resp.status;
          throw error;
        }
        if (asText) {
          return body;
        }
        return body ? JSON.parse(body) : null;
      });
    });
  }

  function postJson(url, payload) {
    return send(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  }

  /* Confirmation RGPD explicite avant l'envoi de données d'élèves à un moteur marqué data-consent
     (Albert 🟡…). Renvoie null si l'enseignant refuse, sinon le booléen « consent » à transmettre. */
  function rgpdConsent(select, what) {
    var opt = select && select.selectedOptions ? select.selectedOptions[0] : null;
    if (!opt || !opt.dataset || !opt.dataset.consent) {
      return false;
    }
    var ok = window.confirm(
      "Données personnelles — " + opt.textContent.trim() + "\n\n" +
        what + " vont être envoyés à ce service en ligne (hors de cet ordinateur).\n" +
        "Assurez-vous que ce traitement est conforme au cadre RGPD de votre établissement.\n\n" +
        "Confirmer l'envoi ?"
    );
    return ok ? true : null;
  }

  function compare(a, b) {
    if (a === b) {
      return 0;
    }
    if (typeof a === "number" && typeof b === "number") {
      return a < b ? -1 : 1;
    }
    return String(a).localeCompare(String(b), "fr", { numeric: true, sensitivity: "base" });
  }

  function versionLetter(badge) {
    return String(badge || "").replace(/[[\]]/g, "");
  }

  /*
   * Type d'URL Éléa/Moodle (même règle que core.elea_client.parse_elea_url) :
   * { kind: "" | "invalid" | "course" | "section" | "assign", section: "" }.
   */
  function parseEleaUrl(raw) {
    var text = String(raw || "").trim();
    if (!text) {
      return { kind: "", section: "" };
    }
    var url;
    try {
      url = new window.URL(text);
    } catch (err) {
      return { kind: "invalid", section: "" };
    }
    if ((url.protocol !== "https:" && url.protocol !== "http:") || !url.host) {
      return { kind: "invalid", section: "" };
    }
    var id = (url.searchParams.get("id") || "").trim();
    var section = (url.searchParams.get("section") || "").trim();
    if (!section) {
      var m = /section-(\d+)/.exec(url.hash || "");
      section = m ? m[1] : "";
    }
    var path = url.pathname || "";
    var kind = "invalid";
    if (id && path.indexOf("/mod/assign/") >= 0) {
      kind = "assign";
    } else if (id && path.indexOf("/course/section.php") >= 0) {
      kind = "section";
    } else if (id && path.indexOf("/course/") >= 0) {
      kind = "course";
    }
    return { kind: kind, section: section === "0" ? "" : section };
  }

  function isHttpUrl(value) {
    return /^https?:\/\//i.test(String(value || ""));
  }

  /* Suit une tâche de fond en SSE : handlers.progress(data), handlers.done(result), handlers.error(message). */
  function followJob(jobId, handlers) {
    var source = new window.EventSource("/api/jobs/" + encodeURIComponent(jobId) + "/events");
    function parse(ev) {
      try {
        return JSON.parse((ev && ev.data) || "{}");
      } catch (e) {
        return {};
      }
    }
    source.addEventListener("progress", function (ev) {
      handlers.progress(parse(ev));
    });
    source.addEventListener("done", function (ev) {
      source.close();
      handlers.done(parse(ev).result || {});
    });
    source.addEventListener("cancelled", function () {
      source.close();
      handlers.error("Tâche annulée.");
    });
    source.addEventListener("error", function (ev) {
      if (!ev.data) {
        return; /* coupure réseau : EventSource se reconnecte seul */
      }
      source.close();
      handlers.error(parse(ev).error || "Erreur pendant la tâche.");
    });
    return source;
  }

  document.addEventListener("alpine:init", function () {
    var Alpine = window.Alpine;

    Alpine.data("correction", function () {
      return {
        /* ---------------------------------------------------------- état */
        evalId: "",
        anonymous: true,
        view: "results",
        overview: null,
        overviewError: "",
        overviewLoading: false,
        overviewStale: false,
        overviewToken: 0,
        overviewScale: "20",
        customScaleValue: "",
        scaleBusy: false,
        scaleMessage: "",
        manualCopyOpen: false,
        manualCopyBusy: false,
        manualCopyMessage: "",
        manualCopyStudents: [],
        manualShortInputs: {},
        manualEntryMessage: "",
        questions: [],
        questionsError: "",
        questionsLoading: false,
        activeQid: "",
        mosaic: null,
        mosaicError: "",
        mosaicLoading: false,
        mosaicToken: 0,
        filter: "all",
        activeIndex: 0,
        selected: {},
        busy: false,
        zoomOpen: false,
        zoomComment: "",
        errorMessage: "",
        flash: "",
        sortKey: "copy",
        sortDir: 1,
        pronoteState: "",
        pronoteText: "",
        pronotePanel: false,
        gridCols: 2,
        scanBusy: false,
        scanOpen: false,
        scanPct: 0,
        scanMessage: "",
        copyViewerOpen: false,
        copyViewerLoading: false,
        copyViewerCopyId: "",
        copyViewerPages: [],
        copyViewerIndex: 0,
        copyViewerMessage: "",
        copyViewerIds: [],
        copyViewerToken: 0,
        copyViewerZoom: 100,
        copyViewerAnnotated: true,
        copyViewerRotate: 0,
        copyViewerRev: 0,
        copyDetail: null,
        copyQcmSel: {},
        eleaOpen: false,
        eleaBusy: false,
        eleaPct: 0,
        eleaMessage: "",
        eleaBundleReady: false,
        eleaUrl: "",
        eleaTitle: "",
        eleaSection: "",
        eleaMax: "20",
        eleaConfigLoading: false,
        eleaResult: null,
        eleaToken: 0,
        doubts: null,
        doubtsOpen: false,
        doubtsLoading: false,
        doubtsError: "",
        doubtIndex: 0,
        doubtSel: {},
        names: null,
        namesOpen: false,
        namesLoading: false,
        namesError: "",
        nameIndex: 0,
        nameWarning: "",
        nameRecoBusy: false,
        nameRecoMessage: "",
        absents: null,
        absentsOpen: false,
        absentsLoading: false,
        absentsError: "",
        makeupBusy: false,
        makeupReady: false,
        makeupMessage: "",
        makeupUrl: "#",
        orphans: null,
        orphansOpen: false,
        orphansLoading: false,
        orphansError: "",
        orphanIndex: 0,
        orphanRotate: 0,
        orphanZoom: 1,
        orphanTargetValue: "",
        aiBusy: false,
        aiEngineChoice: "manual",
        aiPct: 0,
        aiMessage: "",
        pdfBusy: false,
        pdfPct: 0,
        pdfMessage: "",
        pdfReady: false,
        pdfUrl: "#",
        pdfRegenerate: false,
        _flashTimer: 0,
        _pronoteTimer: 0,

        init: function () {
          var self = this;
          document.addEventListener("keydown", function (event) {
            self.onKey(event);
          });
          this.$nextTick(function () {
            if (self.$refs.aiEngine && self.$refs.aiEngine.value) {
              self.aiEngineChoice = self.$refs.aiEngine.value;
            }
            var select = self.$refs.evalSelect;
            if (select && select.value) {
              self.selectEval(select.value);
            }
          });
        },

        /* ------------------------------------------------ URLs */
        _evalUrl: function () {
          return API + seg(this.evalId);
        },
        _namesQuery: function () {
          return this.anonymous ? "" : "?noms=1";
        },

        /* ------------------------------------------------ messages */
        get hasError() {
          return this.errorMessage !== "";
        },
        get hasFlash() {
          return this.flash !== "";
        },
        clearError: function () {
          this.errorMessage = "";
        },
        _setError: function (err) {
          this.errorMessage = err && err.message ? err.message : "Une erreur est survenue.";
        },
        _setFlash: function (text) {
          var self = this;
          this.flash = text;
          window.clearTimeout(this._flashTimer);
          this._flashTimer = window.setTimeout(function () {
            self.flash = "";
          }, 2500);
        },

        /* ------------------------------------------------ contexte : classe / évaluation */
        onClassChange: function (event) {
          var classe = event.target.value;
          var select = this.$refs.evalSelect;
          if (!select) {
            return;
          }
          var firstVisible = "";
          Array.prototype.forEach.call(select.options, function (option) {
            var visible = !classe || option.getAttribute("data-classe") === classe;
            option.hidden = !visible;
            option.disabled = !visible;
            if (visible && !firstVisible && option.value) {
              firstVisible = option.value;
            }
          });
          var current = select.options[select.selectedIndex];
          if (!current || current.hidden) {
            select.value = firstVisible;
            this.selectEval(firstVisible);
          }
        },
        onEvalChange: function (event) {
          this.selectEval(event.target.value);
        },
        selectEval: function (evalId) {
          this.evalId = evalId || "";
          this.overview = null;
          this.overviewError = "";
          this.questions = [];
          this.questionsError = "";
          this.activeQid = "";
          this.mosaic = null;
          this.mosaicError = "";
          this.selected = {};
          this.activeIndex = 0;
          this.zoomOpen = false;
          this.pronotePanel = false;
          this.pronoteText = "";
          this.errorMessage = "";
          this.doubts = null;
          this.doubtsOpen = false;
          this.doubtIndex = 0;
          this.names = null;
          this.namesOpen = false;
          this.nameIndex = 0;
          this.nameRecoMessage = "";
          this.absents = null;
          this.absentsOpen = false;
          this.copyViewerOpen = false;
          this.copyDetail = null;
          this.orphans = null;
          this.orphansOpen = false;
          this.orphanIndex = 0;
          this.aiMessage = "";
          this.pdfReady = false;
          this.pdfMessage = "";
          if (!this.eleaBusy) {
            this.eleaOpen = false;
            this.eleaResult = null;
            this.eleaMessage = "";
            this.eleaBundleReady = false;
          }
          if (this.evalId) {
            this.loadOverview();
            this.loadQuestions();
            this.loadDoubts();
            this.loadOrphans();
          }
        },
        get noEval() {
          return this.evalId === "";
        },
        get isLocked() {
          return Boolean(this.overview && this.overview.evaluation && this.overview.evaluation.locked);
        },

        /* ------------------------------------------------ onglets */
        get isResults() {
          return this.view === "results";
        },
        get isMosaic() {
          return this.view === "mosaic";
        },
        get resultsTabClass() {
          return this.isResults ? "seg__btn--active" : "";
        },
        get mosaicTabClass() {
          return this.isMosaic ? "seg__btn--active" : "";
        },
        get resultsTabSelected() {
          return this.isResults ? "true" : "false";
        },
        get mosaicTabSelected() {
          return this.isMosaic ? "true" : "false";
        },
        showResults: function () {
          this.view = "results";
          this.zoomOpen = false;
          if (this.overviewStale && this.evalId) {
            this.loadOverview();
          }
        },
        showMosaic: function () {
          this.view = "mosaic";
          if (!this.mosaic && this.activeQid && !this.mosaicLoading) {
            this.loadMosaic();
          }
        },
        get pendingTotal() {
          if (this.questions.length) {
            return this.questions.reduce(function (sum, q) {
              return sum + (q.pending || 0);
            }, 0);
          }
          return (this.overview && this.overview.kpis && this.overview.kpis.short_pending_count) || 0;
        },
        get hasPending() {
          return this.pendingTotal > 0;
        },

        /* ------------------------------------------------ anonymat (RGPD) */
        onAnonymousChange: function (event) {
          this.anonymous = Boolean(event.target.checked);
          if (!this.evalId) {
            return;
          }
          this.loadOverview();
          if (this.mosaic) {
            this.loadMosaic(true);
          }
          if (this.doubts) {
            this.loadDoubts();
          }
        },
        get showNames() {
          return !this.anonymous;
        },

        /* ------------------------------------------------ vue 1 : synthèse */
        loadOverview: function () {
          var self = this;
          this.overviewToken += 1;
          var token = this.overviewToken;
          this.overviewLoading = true;
          this.overviewStale = false;
          return send(this._evalUrl() + this._namesQuery())
            .then(function (data) {
              if (token === self.overviewToken) {
                self.overview = data;
                self.overviewError = "";
                self._syncScaleFromOverview();
                self._syncEvalOptionFromOverview();
              }
            })
            .catch(function (err) {
              if (token === self.overviewToken) {
                self.overview = null;
                self.overviewError = err.message;
              }
            })
            .finally(function () {
              if (token === self.overviewToken) {
                self.overviewLoading = false;
              }
            });
        },
        get hasOverview() {
          return Boolean(this.overview);
        },
        get showCustomScaleInput() {
          return this.overviewScale === "custom";
        },
        _syncScaleFromOverview: function () {
          var evalMeta = (this.overview && this.overview.evaluation) || {};
          var gs = evalMeta.grade_scale;
          if (gs === undefined) {
            var gm = this.overview && this.overview.kpis && this.overview.kpis.grade_max;
            gs = typeof gm === "number" && gm > 0 ? gm : 20;
          }
          if (gs === null || gs === "") {
            this.overviewScale = "";
            this.customScaleValue = "";
            if (this.$refs.overviewScaleSelect) {
              this.$refs.overviewScaleSelect.value = "";
            }
            if (this.$refs.scanScale) {
              this.$refs.scanScale.value = "";
            }
            return;
          }
          var num = Number(gs);
          var str = Number.isInteger(num) ? String(num) : String(Math.round(num * 100) / 100);
          if (str === "20" || str === "10" || str === "5") {
            this.overviewScale = str;
            this.customScaleValue = "";
          } else {
            this.overviewScale = "custom";
            this.customScaleValue = str;
          }
          if (this.$refs.overviewScaleSelect) {
            this.$refs.overviewScaleSelect.value = this.overviewScale;
          }
          if (this.$refs.scanScale) {
            if (str === "20" || str === "10" || str === "5") {
              this.$refs.scanScale.value = str;
            } else {
              var opt = this.$refs.scanScale.querySelector('option[value="' + str + '"]');
              if (!opt) {
                opt = document.createElement("option");
                opt.value = str;
                opt.textContent = "/ " + str;
                this.$refs.scanScale.appendChild(opt);
              }
              this.$refs.scanScale.value = str;
            }
          }
        },
        _syncEvalOptionFromOverview: function () {
          var select = this.$refs.evalSelect;
          if (!select || !this.overview || !this.evalId) {
            return;
          }
          var opt = Array.prototype.find.call(select.options, function (o) {
            return o.value === this.evalId;
          }, this);
          if (!opt) {
            return;
          }
          var ev = this.overview.evaluation || {};
          var k = this.overview.kpis || {};
          var classe = ev.classe || opt.getAttribute("data-classe") || "";
          var name = ev.name || opt.getAttribute("data-name") || "";
          if (!name) {
            return;
          }
          var count = Number(k.count || 0);
          var pending = Number(k.short_pending_count || 0);
          var label = "[" + classe + "] " + name + (count ? " · " + count + " copies" : " · non scannée");
          if (ev.locked) {
            label += " 🔒";
          }
          if (pending > 0) {
            label += " · " + pending + " à valider";
          }
          opt.textContent = label;
        },
        onOverviewScaleChange: function (event) {
          var valStr = event && event.target ? event.target.value : this.overviewScale;
          this.overviewScale = valStr;
          if (valStr === "custom") {
            this.scaleMessage = "";
            return;
          }
          var val = valStr === "" ? null : Number(valStr);
          this._applyGradeScale(val);
        },
        applyCustomScale: function () {
          var raw = String(this.customScaleValue || "").replace(",", ".").trim();
          var val = Number(raw);
          if (!raw || !Number.isFinite(val) || val <= 0 || val > 1000) {
            this.scaleMessage = "Saisissez un barème valide (entre 0,5 et 1000).";
            return;
          }
          this._applyGradeScale(val);
        },
        _applyGradeScale: function (scaleVal) {
          if (!this.evalId || this.scaleBusy) {
            return;
          }
          var self = this;
          this.scaleBusy = true;
          this.scaleMessage = "Recalcul des notes…";
          return send(this._evalUrl() + "/echelle", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ grade_scale: scaleVal, include_names: !this.anonymous }),
          })
            .then(function (data) {
              if (data && data.overview) {
                self.overview = data.overview;
                self._syncScaleFromOverview();
              } else {
                self.loadOverview();
              }
              self.scaleMessage = scaleVal === null ? "Barème : points bruts." : "Barème : / " + fmt(scaleVal) + ".";
            })
            .catch(function (err) {
              self.scaleMessage = err.message;
              self._syncScaleFromOverview();
            })
            .finally(function () {
              self.scaleBusy = false;
            });
        },
        get showOverviewMessage() {
          return !this.overview;
        },
        get overviewMessage() {
          if (this.noEval) {
            return "Sélectionnez une évaluation.";
          }
          if (this.overviewLoading) {
            return "Chargement des résultats…";
          }
          return this.overviewError || "Aucun résultat pour cette évaluation.";
        },
        get kpiCards() {
          var k = (this.overview && this.overview.kpis) || {};
          var scale = k.grade_max ? "/ " + fmt(k.grade_max) : "points bruts";
          var pending = k.short_pending_count || 0;
          return [
            { key: "graded", cls: "", label: "Copies corrigées", value: (k.graded_count || 0) + " / " + (k.count || 0), hint: "copies notées" },
            { key: "mean", cls: "", label: "Moyenne", value: fmt(k.mean), hint: scale },
            { key: "median", cls: "", label: "Médiane", value: fmt(k.median), hint: scale },
            { key: "range", cls: "", label: "Min / Max", value: fmt(k.min) + " / " + fmt(k.max), hint: scale },
            {
              key: "pending",
              cls: pending ? "kpi--warn" : "",
              label: "Réponses courtes en attente",
              value: String(pending),
              hint: (k.short_questions_count || 0) + " question(s) courte(s)",
            },
          ];
        },
        sortBy: function (event) {
          var key = dataOf(event, "key");
          if (SORT_KEYS.indexOf(key) < 0) {
            return;
          }
          if (this.sortKey === key) {
            this.sortDir = -this.sortDir;
          } else {
            this.sortKey = key;
            this.sortDir = 1;
          }
        },
        get sortState() {
          var state = {};
          var self = this;
          SORT_KEYS.forEach(function (key) {
            state[key] = key !== self.sortKey ? "none" : self.sortDir > 0 ? "ascending" : "descending";
          });
          return state;
        },
        get sortIcons() {
          var icons = {};
          var self = this;
          SORT_KEYS.forEach(function (key) {
            icons[key] = key !== self.sortKey ? "" : self.sortDir > 0 ? "▲" : "▼";
          });
          return icons;
        },
        _sortValue: function (copy) {
          switch (this.sortKey) {
            case "name":
              return (copy.student_name || "").toLowerCase();
            case "score":
              return typeof copy.score === "number" ? copy.score : -Infinity;
            case "note":
              return typeof copy.note_20 === "number" ? copy.note_20 : -Infinity;
            case "short":
              return copy.short_total ? copy.short_done / copy.short_total : -1;
            case "status":
              return (COPY_STATUS[copy.status] || COPY_STATUS.non_notee).rank;
            default:
              return /^\d+$/.test(copy.copy_id) ? Number(copy.copy_id) : copy.copy_id;
          }
        },
        get copyRows() {
          var self = this;
          var copies = ((this.overview && this.overview.copies) || []).slice();
          var dir = this.sortDir;
          copies.sort(function (a, b) {
            return dir * compare(self._sortValue(a), self._sortValue(b));
          });
          return copies.map(function (c) {
            var status = COPY_STATUS[c.status] || COPY_STATUS.non_notee;
            var name = c.student_name || (c.associated ? "—" : "Non associée");
            return {
              key: c.copy_id,
              copyId: c.copy_id,
              label: c.anonymous_label,
              name: name,
              score: typeof c.score === "number" ? fmt(c.score) + " / " + fmt(c.max_score) : "—",
              note: fmt(c.note_20),
              short: c.short_total ? c.short_done + " / " + c.short_total : "—",
              statusCls: status.cls,
              statusLabel: status.label,
            };
          });
        },

        /* ------------------------------------------------ vue 2 : questions courtes */
        loadQuestions: function () {
          var self = this;
          var evalId = this.evalId;
          this.questionsLoading = true;
          return send(this._evalUrl() + "/mosaique")
            .then(function (data) {
              if (evalId !== self.evalId) {
                return;
              }
              self.questions = (data && data.questions) || [];
              self.questionsError = "";
              var known = self.questions.some(function (q) {
                return q.qid === self.activeQid;
              });
              if (!known) {
                self.activeQid = self.questions.length ? self.questions[0].qid : "";
                self.mosaic = null;
              }
              if (self.isMosaic && self.activeQid && !self.mosaic) {
                self.loadMosaic();
              }
            })
            .catch(function (err) {
              if (evalId === self.evalId) {
                self.questions = [];
                self.questionsError = err.message;
              }
            })
            .finally(function () {
              self.questionsLoading = false;
            });
        },
        get noQuestions() {
          return this.questions.length === 0;
        },
        get hasQuestions() {
          return this.questions.length > 0;
        },
        get questionsMessage() {
          if (this.noEval) {
            return "Sélectionnez une évaluation.";
          }
          if (this.questionsLoading) {
            return "Chargement des questions…";
          }
          return this.questionsError || "Aucune réponse courte dans cette évaluation.";
        },
        get questionList() {
          var active = this.activeQid;
          return this.questions.map(function (q) {
            var cls = "mq";
            if (q.qid === active) {
              cls += " mq--active";
            }
            if (!q.pending) {
              cls += " mq--done";
            }
            var version = versionLetter(q.version_badge);
            return {
              qid: q.qid,
              cls: cls,
              current: q.qid === active ? "true" : "false",
              label: q.label || q.qid,
              version: version,
              hasVersion: version !== "",
              total: q.total || 1,
              validated: q.validated || 0,
              progressLabel: (q.validated || 0) + " / " + (q.total || 0) + " validées",
              correct: q.correct || 0,
              partial: q.partial || 0,
              wrong: q.wrong || 0,
            };
          });
        },
        selectQuestion: function (event) {
          var qid = dataOf(event, "qid");
          if (!qid || (qid === this.activeQid && this.mosaic)) {
            return;
          }
          this.activeQid = qid;
          this.mosaic = null;
          this.selected = {};
          this.activeIndex = 0;
          this.loadMosaic();
        },

        /* ------------------------------------------------ mosaïque */
        loadMosaic: function (keepPosition) {
          var self = this;
          if (!this.evalId || !this.activeQid) {
            return Promise.resolve();
          }
          this.mosaicToken += 1;
          var token = this.mosaicToken;
          this.mosaicLoading = true;
          this.mosaicError = "";
          var url = this._evalUrl() + "/mosaique/" + seg(this.activeQid) + this._namesQuery();
          return send(url)
            .then(function (data) {
              if (token === self.mosaicToken) {
                if (!keepPosition) {
                  self.activeIndex = 0;
                }
                self._applyMosaic(data);
              }
            })
            .catch(function (err) {
              if (token === self.mosaicToken) {
                self.mosaic = null;
                self.mosaicError = err.message;
              }
            })
            .finally(function () {
              if (token === self.mosaicToken) {
                self.mosaicLoading = false;
              }
            });
        },
        _applyMosaic: function (data) {
          if (!data || !data.items) {
            return;
          }
          this.mosaic = data;
          var present = {};
          data.items.forEach(function (item) {
            present[item.copy_id] = true;
          });
          var kept = {};
          Object.keys(this.selected).forEach(function (id) {
            if (present[id]) {
              kept[id] = true;
            }
          });
          this.selected = kept;
          var count = this.visibleItems.length;
          if (this.activeIndex >= count) {
            this.activeIndex = Math.max(0, count - 1);
          }
          /* Compteurs de la liste de gauche synchronisés sur la réponse du serveur */
          this.questions = this.questions.map(function (q) {
            if (q.qid !== data.qid) {
              return q;
            }
            var updated = Object.assign({}, q);
            ["total", "validated", "pending", "blank", "correct", "partial", "wrong"].forEach(function (key) {
              updated[key] = data[key];
            });
            return updated;
          });
        },
        get hasMosaic() {
          return Boolean(this.mosaic);
        },
        get showMosaicMessage() {
          return !this.mosaic && !this.noQuestions;
        },
        get mosaicMessage() {
          if (this.mosaicLoading) {
            return "Chargement des vignettes…";
          }
          return this.mosaicError || "Choisissez une question à gauche.";
        },
        get maxPoints() {
          var value = this.mosaic && Number(this.mosaic.max_points);
          return value > 0 ? value : 1;
        },
        get mosaicLabel() {
          return this.mosaic ? this.mosaic.label || this.mosaic.qid : "";
        },
        get mosaicVersion() {
          return this.mosaic ? versionLetter(this.mosaic.version_badge) : "";
        },
        get mosaicHasVersion() {
          return this.mosaicVersion !== "";
        },
        get mosaicStatement() {
          return (this.mosaic && this.mosaic.statement) || "";
        },
        get hasStatement() {
          return this.mosaicStatement !== "";
        },
        get mosaicExpected() {
          return (this.mosaic && (this.mosaic.expected || this.mosaic.expected_latex)) || "—";
        },
        get mosaicExpectedHtml() {
          var raw = (this.mosaic && (this.mosaic.expected_latex || this.mosaic.expected)) || "";
          return raw ? renderMathHtml(raw) : "—";
        },
        get mosaicMaxLabel() {
          return "barème : " + fmt(this.maxPoints) + " pt";
        },

        /* filtre */
        setFilter: function (event) {
          var value = dataOf(event, "filter");
          if (value === "all" || value === "pending" || value === "validated") {
            this.filter = value;
            this.activeIndex = 0;
          }
        },
        get filterAllCls() {
          return this.filter === "all" ? "seg__btn--active" : "";
        },
        get filterPendingCls() {
          return this.filter === "pending" ? "seg__btn--active" : "";
        },
        get filterValidatedCls() {
          return this.filter === "validated" ? "seg__btn--active" : "";
        },
        get filterAllPressed() {
          return this.filter === "all" ? "true" : "false";
        },
        get filterPendingPressed() {
          return this.filter === "pending" ? "true" : "false";
        },
        get filterValidatedPressed() {
          return this.filter === "validated" ? "true" : "false";
        },

        /* groupes IA */
        get groupList() {
          var m = this.mosaic;
          var groups = (m && m.groups) || [];
          var itemsByCopy = {};
          ((m && m.items) || []).forEach(function (it) {
            itemsByCopy[String(it.copy_id)] = it;
          });
          return groups.map(function (g, index) {
            var cids = g.copy_ids || [];
            var valCount = 0;
            var verdicts = {};
            for (var i = 0; i < cids.length; i += 1) {
              var it = itemsByCopy[String(cids[i])];
              if (it && it.validated) {
                valCount += 1;
                if (it.verdict) {
                  verdicts[it.verdict] = true;
                }
              }
            }
            var cls = "ai-pill";
            var statusLabel = "";
            if (valCount > 0 && valCount === cids.length) {
              var keys = Object.keys(verdicts);
              if (keys.length === 1) {
                if (keys[0] === "correct") {
                  cls += " ai-pill--ok";
                  statusLabel = "Validé ✓";
                } else if (keys[0] === "partial") {
                  cls += " ai-pill--partial";
                  statusLabel = "Validé ½";
                } else if (keys[0] === "wrong") {
                  cls += " ai-pill--ko";
                  statusLabel = "Validé ✗";
                }
              } else {
                cls += " ai-pill--mixed";
                statusLabel = "Validé (mixte)";
              }
            } else if (valCount > 0) {
              cls += " ai-pill--mixed";
              statusLabel = valCount + "/" + cids.length + " validé(s)";
            }
            var rawText = String(g.text || "");
            return {
              key: g.norm || String(index),
              index: index,
              rawText: rawText,
              text: "« " + rawText + " »",
              html: "«\u00a0" + renderMathHtml(rawText) + "\u00a0»",
              countLabel: "(" + g.count + ")",
              cls: cls,
              statusLabel: statusLabel,
            };
          });
        },
        get hasGroups() {
          return this.groupList.length > 0;
        },

        /* vignettes */
        _matchesFilter: function (item) {
          if (this.filter === "pending") {
            return item.verdict === null;
          }
          if (this.filter === "validated") {
            return Boolean(item.validated);
          }
          return true;
        },
        get visibleItems() {
          var self = this;
          var m = this.mosaic;
          if (!m || !m.items) {
            return [];
          }
          var base = this._evalUrl() + "/vignettes/";
          var qidPart = "/" + seg(m.qid) + ".webp";
          var active = this.activeIndex;
          var selected = this.selected;
          var anonymous = this.anonymous;
          return m.items
            .filter(function (item) {
              return self._matchesFilter(item);
            })
            .map(function (item, index) {
              var state = item.verdict || "pending";
              var look = VERDICTS[state] || VERDICTS.pending;
              var isSelected = Boolean(selected[item.copy_id]);
              var label = anonymous ? item.anonymous_label : item.student_name || item.anonymous_label;
              var badgeText = "À valider";
              if (item.is_blank) {
                badgeText = "Blanc · 0 pt";
              } else if (item.verdict) {
                badgeText = fmt(item.points) + " pt";
              }
              var aiHint = "";
              if (item.verdict === null && item.ai_verdict) {
                aiHint = AI_HINTS[item.ai_verdict] || "";
                if (typeof item.ai_confidence === "number" && !isNaN(item.ai_confidence)) {
                  var confPct = item.ai_confidence <= 1 ? item.ai_confidence * 100 : item.ai_confidence;
                  confPct = Math.max(0, Math.min(100, Math.round(confPct)));
                  aiHint += " (" + confPct + " %)";
                }
              }
              var cls = "vignette " + look.cls;
              if (index === active) {
                cls += " vignette--active";
              }
              if (isSelected) {
                cls += " vignette--selected";
              }
              return {
                key: item.copy_id,
                index: index,
                copyId: item.copy_id,
                cls: cls,
                label: label,
                checkLabel: "Sélectionner " + label,
                zoomLabel: "Agrandir la réponse de " + label,
                selected: isSelected,
                ariaSelected: isSelected ? "true" : "false",
                hasCrop: Boolean(item.has_crop),
                noCrop: !item.has_crop,
                src: base + seg(item.copy_id) + qidPart,
                ai: item.ai_latex || "",
                aiHtml: renderMathHtml(item.ai_latex || ""),
                hasAi: Boolean(item.ai_latex),
                aiHint: aiHint,
                comment: item.comment || "",
                hasComment: Boolean(item.comment),
                badgeCls: look.badge,
                badgeText: badgeText,
              };
            });
        },
        get visibleLabel() {
          var total = this.mosaic && this.mosaic.items ? this.mosaic.items.length : 0;
          return this.visibleItems.length + " / " + total + " réponse(s)";
        },
        get activeItem() {
          return this.visibleItems[this.activeIndex] || null;
        },
        onImgError: function (event) {
          var wrap = closestEl(event.target, ".vignette__zoom");
          if (wrap) {
            wrap.classList.add("is-broken");
          }
        },
        _scrollToActive: function () {
          var index = this.activeIndex;
          var zoom = this.zoomOpen;
          this.$nextTick(function () {
            var card = document.querySelector('.vignette-grid .vignette[data-index="' + index + '"]');
            if (!card) {
              return;
            }
            if (!zoom) {
              card.focus({ preventScroll: true });
            }
            card.scrollIntoView({ block: "nearest" });
          });
        },
        _move: function (delta) {
          var count = this.visibleItems.length;
          if (!count) {
            return;
          }
          this.activeIndex = Math.min(count - 1, Math.max(0, this.activeIndex + delta));
          if (this.zoomOpen && this.activeItem) {
            this.zoomComment = this.activeItem.comment;
          }
          this._scrollToActive();
        },
        _focusCopy: function (copyId) {
          var items = this.visibleItems;
          var index = -1;
          for (var i = 0; i < items.length; i += 1) {
            if (items[i].copyId === copyId) {
              index = i;
              break;
            }
          }
          this.activeIndex = index >= 0 ? index : Math.max(0, Math.min(this.activeIndex, items.length - 1));
          this._scrollToActive();
        },
        onCardClick: function (event) {
          if (closestEl(event.target, "button, input, textarea, a")) {
            return;
          }
          var index = parseInt(dataOf(event, "index"), 10);
          var item = this.visibleItems[index];
          if (!item) {
            return;
          }
          if (event.shiftKey) {
            this._toggle(item.copyId);
          }
          this.activeIndex = index;
        },

        /* sélection multiple */
        _toggle: function (copyId) {
          var next = Object.assign({}, this.selected);
          if (next[copyId]) {
            delete next[copyId];
          } else {
            next[copyId] = true;
          }
          this.selected = next;
        },
        toggleSelect: function (event) {
          var copyId = dataOf(event, "copy");
          if (copyId) {
            this._toggle(copyId);
          }
        },
        selectAllVisible: function () {
          var next = {};
          this.visibleItems.forEach(function (item) {
            next[item.copyId] = true;
          });
          this.selected = next;
        },
        clearSelection: function () {
          this.selected = {};
        },
        get selectedIds() {
          return Object.keys(this.selected);
        },
        get hasSelection() {
          return this.selectedIds.length > 0;
        },
        get selectionLabel() {
          var n = this.selectedIds.length;
          return n + (n > 1 ? " copies sélectionnées" : " copie sélectionnée");
        },

        /* ------------------------------------------------ notation */
        _points: function (factor) {
          return Math.round(this.maxPoints * factor * 1000) / 1000;
        },
        _afterWriteError: function (err) {
          this._setError(err);
          if (err && err.status === 409) {
            this.loadOverview(); /* rafraîchit le badge « Verrouillée » */
          }
        },
        _grade: function (copyIds, factor, comment) {
          var self = this;
          if (this.busy || !this.mosaic || !copyIds.length || factor === null) {
            return Promise.resolve(false);
          }
          var payload = { copy_ids: copyIds, points: this._points(factor) };
          if (typeof comment === "string") {
            payload.comment = comment;
          }
          var token = this.mosaicToken;
          var url = this._evalUrl() + "/mosaique/" + seg(this.mosaic.qid) + "/noter" + this._namesQuery();
          this.busy = true;
          return postJson(url, payload)
            .then(function (data) {
              if (token === self.mosaicToken) {
                self._applyMosaic(data);
              }
              self.overviewStale = true;
              self.errorMessage = "";
              self._setFlash(copyIds.length > 1 ? copyIds.length + " copies notées." : "Copie notée.");
              return true;
            })
            .catch(function (err) {
              self._afterWriteError(err);
              return false;
            })
            .finally(function () {
              self.busy = false;
            });
        },
        gradeCard: function (event) {
          var copyId = dataOf(event, "copy");
          var factor = factorOf(event);
          var index = parseInt(closestEl(event.currentTarget, ".vignette").getAttribute("data-index"), 10);
          if (!isNaN(index)) {
            this.activeIndex = index;
          }
          if (copyId) {
            this._grade([copyId], factor);
          }
        },
        gradeSelection: function (event) {
          var self = this;
          var ids = this.selectedIds;
          this._grade(ids, factorOf(event)).then(function (ok) {
            if (ok) {
              self.selected = {};
            }
          });
        },
        gradeActive: function (factor) {
          var self = this;
          var items = this.visibleItems;
          var current = items[this.activeIndex];
          if (!current) {
            return;
          }
          var next = items[this.activeIndex + 1];
          var nextId = next ? next.copyId : null;
          var comment = this.zoomOpen ? this.zoomComment : undefined;
          this._grade([current.copyId], factor, comment).then(function (ok) {
            if (!ok) {
              return;
            }
            self._focusCopy(nextId || current.copyId);
            if (self.zoomOpen) {
              if (!nextId && !self.activeItem) {
                self.zoomOpen = false;
              } else if (self.activeItem) {
                self.zoomComment = self.activeItem.comment;
              }
            }
          });
        },
        gradeZoom: function (event) {
          this.gradeActive(factorOf(event));
        },
        gradeGroup: function (event) {
          var self = this;
          var index = parseInt(dataOf(event, "index"), 10);
          var factor = factorOf(event);
          var groups = (this.mosaic && this.mosaic.groups) || [];
          var group = groups[index];
          if (!group || factor === null || this.busy) {
            return;
          }
          var token = this.mosaicToken;
          var url = this._evalUrl() + "/mosaique/" + seg(this.mosaic.qid) + "/noter-groupe" + this._namesQuery();
          this.busy = true;
          postJson(url, { target_ai_latex: group.text, points: this._points(factor), is_correct: factor >= 1 })
            .then(function (data) {
              if (token === self.mosaicToken && data) {
                self._applyMosaic(data.mosaic);
              }
              self.overviewStale = true;
              self.errorMessage = "";
              self._setFlash((data && data.updated_count) + " copie(s) notée(s) d'un coup.");
            })
            .catch(function (err) {
              self._afterWriteError(err);
            })
            .finally(function () {
              self.busy = false;
            });
        },

        /* ------------------------------------------------ colonnes mosaïque & confirmer IA */
        setGridCols: function (event) {
          var cols = parseInt(dataOf(event, "cols"), 10);
          if (cols === 2 || cols === 3 || cols === 4) {
            this.gridCols = cols;
          }
        },
        get vignetteGridCls() {
          return "vignette-grid vignette-grid--cols-" + this.gridCols;
        },
        get cols2Cls() {
          return this.gridCols === 2 ? "seg__btn--active" : "";
        },
        get cols3Cls() {
          return this.gridCols === 3 ? "seg__btn--active" : "";
        },
        get cols4Cls() {
          return this.gridCols === 4 ? "seg__btn--active" : "";
        },
        _confirmAi: function (qid) {
          var self = this;
          if (!this.evalId || this.busy) {
            return;
          }
          this.busy = true;
          postJson(this._evalUrl() + "/mosaique/confirmer-ia", qid ? { qid: qid } : {})
            .then(function (data) {
              self.questions = (data && data.questions) || self.questions;
              self.overviewStale = true;
              self._setFlash(((data && data.updated_count) || 0) + " réponse(s) IA confirmée(s).");
              if (self.activeQid) {
                self.loadMosaic(self.activeQid);
              }
            })
            .catch(function (err) {
              self._afterWriteError(err);
            })
            .finally(function () {
              self.busy = false;
            });
        },
        confirmQuestionAi: function () {
          if (this.activeQid) {
            this._confirmAi(this.activeQid);
          }
        },
        confirmAllAi: function () {
          this._confirmAi(null);
        },

        /* ------------------------------------------------ scan OMR PDF */
        get hasEval() {
          return Boolean(this.evalId);
        },
        get showScanBar() {
          return this.hasEval && (!this.hasOverview || this.scanOpen || this.scanBusy);
        },
        get shortActionBtnClass() {
          return this.hasPending ? "btn--primary" : "btn--ghost";
        },
        toggleScanBar: function () {
          this.scanOpen = !this.scanOpen;
        },
        get scanBtnLabel() {
          return this.scanBusy ? "Analyse OMR…" : "Scanner & noter les QCM";
        },
        launchScan: function () {
          var self = this;
          if (!this.evalId || this.scanBusy) {
            return;
          }
          var input = this.$refs.scanFile;
          var file = input && input.files && input.files[0];
          if (!file) {
            this.scanMessage = "Sélectionnez d'abord un fichier PDF de copies scannées.";
            return;
          }
          var scanInsertMode = (this.$refs.scanInsertMode && this.$refs.scanInsertMode.value) || "auto";
          if (
            scanInsertMode === "replace" &&
            this.overview &&
            this.overview.copies &&
            this.overview.copies.length > 0 &&
            !window.confirm("Réinitialiser toute la correction existante et remplacer par ce nouveau scan ?")
          ) {
            return;
          }
          var form = new window.FormData();
          form.append("file", file);
          form.append("scoring_mode", (this.$refs.scanMode && this.$refs.scanMode.value) || "mz1");
          form.append("grade_scale", (this.$refs.scanScale && this.$refs.scanScale.value) || "");
          form.append("use_name_ai", this.$refs.scanNameAi && this.$refs.scanNameAi.checked ? "1" : "0");
          form.append("mode", scanInsertMode);
          this.scanBusy = true;
          this.scanPct = 5;
          this.scanMessage = "Envoi du PDF…";
          window
            .fetch(this._evalUrl() + "/scanner", {
              method: "POST",
              credentials: "same-origin",
              headers: { Accept: "application/json" },
              body: form,
            })
            .then(function (resp) {
              return resp.json().then(function (data) {
                if (!resp.ok) {
                  throw new Error((data && data.detail) || "HTTP " + resp.status);
                }
                return data;
              });
            })
            .then(function (data) {
              var source = new window.EventSource("/api/jobs/" + encodeURIComponent(data.job_id) + "/events");
              source.addEventListener("progress", function (ev) {
                try {
                  var d = JSON.parse(ev.data || "{}");
                  self.scanPct = d.pct || self.scanPct;
                  if (d.message) {
                    self.scanMessage = d.message;
                  }
                } catch (e) {}
              });
              source.addEventListener("done", function (ev) {
                source.close();
                self.scanBusy = false;
                self.scanOpen = false;
                self.scanPct = 100;
                var res = {};
                try {
                  res = (JSON.parse(ev.data || "{}").result) || {};
                } catch (e) {}
                self.scanMessage = "Scan terminé : " + (res.copies_count || 0) + " copie(s) traitée(s).";
                self.loadOverview();
                self.loadQuestions();
              });
              source.addEventListener("error", function (ev) {
                if (!ev.data) {
                  return;
                }
                source.close();
                self.scanBusy = false;
                try {
                  self.scanMessage = JSON.parse(ev.data).error || "Erreur pendant le scan OMR.";
                } catch (e) {
                  self.scanMessage = "Erreur pendant le scan OMR.";
                }
              });
            })
            .catch(function (err) {
              self.scanBusy = false;
              self.scanMessage = err && err.message ? err.message : "Échec de l'envoi du scan.";
            });
        },

        /* ------------------------------------------------ visionneuse de copie complète */
        _copyUrl: function () {
          return this._evalUrl() + "/copies/" + seg(this.copyViewerCopyId);
        },
        openCopyViewer: function (event) {
          var copyId = dataOf(event, "copy");
          this._openCopyId(copyId);
        },
        _openCopyId: function (copyId) {
          if (!copyId || !this.evalId) {
            return;
          }
          /* Navigation ‹ Copie / Copie › dans l'ordre courant du tableau */
          this.copyViewerIds = this.copyRows.map(function (row) {
            return row.copyId;
          });
          this.copyViewerOpen = true;
          this.copyViewerRotate = 0;
          this._loadCopy(copyId, false);
        },
        get manualCopyStudentOptions() {
          return (this.manualCopyStudents || []).map(function (st) {
            var suffix = st.copy_ids && st.copy_ids.length ? " (déjà " + st.copy_ids.length + " copie)" : " (sans copie)";
            return { id: st.id, label: st.label + suffix };
          });
        },
        get manualCopyHasAb() {
          return Boolean(this.overview && this.overview.evaluation && this.overview.evaluation.has_ab);
        },
        openManualCopyModal: function () {
          if (!this.evalId) {
            return;
          }
          var self = this;
          this.manualCopyMessage = "";
          this.manualCopyOpen = true;
          send(this._evalUrl() + "/noms")
            .then(function (data) {
              var list = (data && data.students) || [];
              /* Élèves sans copie en premier */
              list.sort(function (a, b) {
                var ha = a.copy_ids && a.copy_ids.length ? 1 : 0;
                var hb = b.copy_ids && b.copy_ids.length ? 1 : 0;
                return ha - hb;
              });
              self.manualCopyStudents = list;
            })
            .catch(function (err) {
              self.manualCopyMessage = err.message;
            });
        },
        closeManualCopyModal: function () {
          this.manualCopyOpen = false;
        },
        submitManualCopy: function () {
          if (!this.evalId || this.manualCopyBusy) {
            return;
          }
          var self = this;
          var sid = this.$refs.manualCopyStudent ? this.$refs.manualCopyStudent.value : "";
          var ver = this.$refs.manualCopyVersion ? this.$refs.manualCopyVersion.value : "";
          this.manualCopyBusy = true;
          this.manualCopyMessage = "Création de la copie…";
          send(this._evalUrl() + "/copies/manuelle", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              student_id: sid || "",
              version: ver || null,
              include_names: !this.anonymous,
            }),
          })
            .then(function (data) {
              if (data && data.overview) {
                self.overview = data.overview;
                self._syncScaleFromOverview();
              }
              self.manualCopyOpen = false;
              if (data && data.copy_id) {
                self._openCopyId(data.copy_id);
              }
            })
            .catch(function (err) {
              self.manualCopyMessage = err.message;
            })
            .finally(function () {
              self.manualCopyBusy = false;
            });
        },
        _loadCopy: function (copyId, keepPage) {
          var self = this;
          this.copyViewerToken += 1;
          var token = this.copyViewerToken;
          this.copyViewerCopyId = copyId;
          this.copyViewerLoading = true;
          this.copyViewerMessage = "";
          if (!keepPage) {
            this.copyDetail = null;
            this.copyViewerPages = [];
            this.copyViewerIndex = 0;
            this.copyQcmSel = {};
          }
          return send(this._copyUrl() + this._namesQuery())
            .then(function (data) {
              if (token === self.copyViewerToken) {
                self._applyCopyDetail(data, keepPage);
              }
            })
            .catch(function (err) {
              if (token === self.copyViewerToken) {
                self.copyDetail = null;
                self.copyViewerPages = [];
                self.copyViewerMessage = err && err.message ? err.message : "Impossible de charger la copie.";
              }
            })
            .finally(function () {
              if (token === self.copyViewerToken) {
                self.copyViewerLoading = false;
              }
            });
        },
        _applyCopyDetail: function (data, keepPage) {
          var sel = {};
          var shortMap = {};
          this.copyDetail = data || null;
          this.copyViewerPages = (data && data.pages) || [];
          this.manualEntryMessage = "";
          if (!keepPage || this.copyViewerIndex >= this.copyViewerPages.length) {
            this.copyViewerIndex = 0;
          }
          ((data && data.qcm_items) || []).forEach(function (q) {
            var letters = {};
            (q.checked_letters || []).forEach(function (letter) {
              letters[letter] = true;
            });
            sel[q.qid] = letters;
          });
          ((data && data.short_items) || []).forEach(function (s) {
            shortMap[s.qid] = s.ai_latex || "";
          });
          this.copyQcmSel = sel;
          this.manualShortInputs = shortMap;
          this.copyViewerRev += 1; /* force le rechargement de la page annotée */
          if (this.copyViewerPages.length) {
            this.copyViewerMessage = "";
          } else if (data && data.manual_copy) {
            this.copyViewerMessage = "";
          } else {
            this.copyViewerMessage = "Aucune page numérisée disponible pour cette copie.";
          }
        },
        get manualEntryReady() {
          return !this.copyViewerLoading && !this.copyViewerHasPage && Boolean(this.copyDetail) && (this.hasCopyQcm || this.hasCopyShort);
        },
        onManualShortInput: function (event) {
          var qid = dataOf(event, "qid");
          if (qid) {
            this.manualShortInputs[qid] = event.target.value;
          }
        },
        submitManualAnswers: function () {
          if (!this.copyDetail || this.busy) {
            return;
          }
          var self = this;
          var qcmPayload = {};
          Object.keys(this.copyQcmSel || {}).forEach(function (qid) {
            qcmPayload[qid] = Object.keys(self.copyQcmSel[qid] || {}).sort();
          });
          this.busy = true;
          this.manualEntryMessage = "Pré-correction en cours…";
          postJson(this._copyUrl() + "/reponses" + this._namesQuery(), {
            qcm: qcmPayload,
            short: this.manualShortInputs || {},
            include_names: !this.anonymous,
          })
            .then(function (data) {
              self._applyCopyDetail(data, true);
              self.overviewStale = true;
              self.manualEntryMessage = "Réponses enregistrées et pré-corrigées.";
              self.loadOverview();
            })
            .catch(function (err) {
              self.manualEntryMessage = err.message;
            })
            .finally(function () {
              self.busy = false;
            });
        },
        closeCopyViewer: function () {
          this.copyViewerOpen = false;
        },
        get _copyNavIndex() {
          return this.copyViewerIds.indexOf(this.copyViewerCopyId);
        },
        get isFirstCopy() {
          return this._copyNavIndex <= 0;
        },
        get isLastCopy() {
          var i = this._copyNavIndex;
          return i < 0 || i >= this.copyViewerIds.length - 1;
        },
        get copyNavLabel() {
          var i = this._copyNavIndex;
          return i < 0 ? "" : i + 1 + " / " + this.copyViewerIds.length;
        },
        _stepCopy: function (delta) {
          var i = this._copyNavIndex;
          var next = this.copyViewerIds[i + delta];
          if (i < 0 || next === undefined) {
            return;
          }
          this.copyViewerRotate = 0;
          this._loadCopy(next, false);
        },
        prevCopy: function () {
          this._stepCopy(-1);
        },
        nextCopy: function () {
          this._stepCopy(1);
        },
        prevCopyPage: function () {
          if (this.copyViewerIndex > 0) {
            this.copyViewerIndex -= 1;
          }
        },
        nextCopyPage: function () {
          if (this.copyViewerIndex < this.copyViewerPages.length - 1) {
            this.copyViewerIndex += 1;
          }
        },
        gotoCopyPage: function (event) {
          var page = parseInt(dataOf(event, "page"), 10);
          var index = this.copyViewerPages.indexOf(page);
          if (index >= 0) {
            this.copyViewerIndex = index;
          }
        },
        get copyViewerTitle() {
          var d = this.copyDetail;
          if (!d) {
            return "Copie #" + this.copyViewerCopyId;
          }
          return this._copyLabel(d);
        },
        get copyStatusCls() {
          var d = this.copyDetail;
          return d ? (COPY_STATUS[d.status] || COPY_STATUS.non_notee).cls : "";
        },
        get copyStatusLabel() {
          var d = this.copyDetail;
          return d ? (COPY_STATUS[d.status] || COPY_STATUS.non_notee).label : "";
        },
        get copyLocked() {
          return Boolean(this.copyDetail && this.copyDetail.locked);
        },
        get copyViewerHasPage() {
          return !this.copyViewerLoading && this.copyViewerPages.length > 0;
        },
        get copyViewerEmpty() {
          return !this.copyViewerLoading && this.copyViewerPages.length === 0;
        },
        get copyPageSrc() {
          if (!this.copyViewerHasPage) {
            return "";
          }
          var p = this.copyViewerPages[this.copyViewerIndex];
          return (
            this._copyUrl() +
            "/pages/" +
            seg(p) +
            ".webp?annotated=" +
            (this.copyViewerAnnotated ? "1" : "0") +
            "&rotate=" +
            this.copyViewerRotate +
            "&v=" +
            this.copyViewerRev
          );
        },
        /* zoom, cadres, rotation */
        get copyZoomLevels() {
          var current = this.copyViewerZoom;
          return COPY_ZOOMS.map(function (value) {
            return {
              value: value,
              label: value + " %",
              cls: "seg__btn" + (value === current ? " seg__btn--active" : ""),
              pressed: value === current ? "true" : "false",
            };
          });
        },
        setCopyZoom: function (event) {
          var value = parseInt(dataOf(event, "zoom"), 10);
          if (COPY_ZOOMS.indexOf(value) >= 0) {
            this.copyViewerZoom = value;
          }
        },
        get copyImgCls() {
          return "copy-viewer__img zoom-" + this.copyViewerZoom;
        },
        onCopyAnnotatedChange: function (event) {
          this.copyViewerAnnotated = Boolean(event.target.checked);
        },
        rotateCopyPage: function () {
          this.copyViewerRotate = this.copyViewerRotate === 180 ? 0 : 180;
        },
        get copyRotateCls() {
          return "btn btn--sm " + (this.copyViewerRotate ? "btn--primary" : "btn--ghost");
        },
        get copyRotatePressed() {
          return this.copyViewerRotate ? "true" : "false";
        },
        /* fiche de correction */
        get copyScoreLabel() {
          var d = this.copyDetail;
          if (!d || typeof d.score !== "number") {
            return "Score : —";
          }
          return "Score : " + fmt(d.score) + " / " + fmt(d.max_score);
        },
        get copyNoteLabel() {
          var d = this.copyDetail;
          return d && typeof d.note_20 === "number" ? fmt(d.note_20) + " / 20" : "";
        },
        _pageInfo: function (page) {
          var known = typeof page === "number" && this.copyViewerPages.indexOf(page) >= 0;
          return { page: known ? page : "", noPage: !known, pageTitle: known ? "Afficher la page " + page : "" };
        },
        get copyQcmItems() {
          return (this.copyDetail && this.copyDetail.qcm_items) || [];
        },
        get copyShortItems() {
          return (this.copyDetail && this.copyDetail.short_items) || [];
        },
        get hasCopyQcm() {
          return this.copyQcmItems.length > 0;
        },
        get hasCopyShort() {
          return this.copyShortItems.length > 0;
        },
        get copyNoQuestions() {
          return Boolean(this.copyDetail) && !this.hasCopyQcm && !this.hasCopyShort;
        },
        get copyQcmSummary() {
          var items = this.copyQcmItems;
          var ok = items.filter(function (q) {
            return q.is_correct;
          }).length;
          return "· " + ok + " / " + items.length + " juste(s)";
        },
        get copyShortSummary() {
          var items = this.copyShortItems;
          var total = items.reduce(function (sum, s) {
            return sum + (s.verdict === "pending" ? 0 : Number(s.points) || 0);
          }, 0);
          return "· " + fmt(total) + " / " + items.length + " pt";
        },
        _qcmDirty: function (q) {
          var sel = this.copyQcmSel[q.qid] || {};
          var chosen = Object.keys(sel).sort().join(",");
          return chosen !== (q.checked_letters || []).slice().sort().join(",");
        },
        get copyQcmList() {
          var self = this;
          return this.copyQcmItems.map(function (q) {
            var look = CV_VERDICTS[q.verdict] || CV_VERDICTS.pending;
            var sel = self.copyQcmSel[q.qid] || {};
            var correct = q.correct_letters || [];
            var amb = q.ambiguous_letters || [];
            var dirty = self._qcmDirty(q);
            var badgeText = q.points === null || q.points === undefined ? "?" : fmt(q.points) + " / " + fmt(q.max_points);
            if (amb.length) {
              badgeText = "⚠ doute";
            }
            return Object.assign(
              {
                qid: q.qid,
                cls: look.item + (dirty ? " cv-item--dirty" : ""),
                badgeCls: look.badge,
                badgeText: look.mark + badgeText,
                dirty: dirty,
                groupLabel: "Réponses cochées pour " + q.qid,
                letters: (q.available_letters || []).map(function (letter) {
                  var on = Boolean(sel[letter]);
                  var isKey = correct.indexOf(letter) >= 0;
                  var cls = "letter-btn letter-btn--sm" + (on ? " letter-btn--on" : "");
                  if (isKey) {
                    cls += " letter-btn--key";
                  }
                  if (amb.indexOf(letter) >= 0) {
                    cls += " letter-btn--doubt";
                  }
                  return {
                    key: q.qid + "|" + letter,
                    letter: letter,
                    cls: cls,
                    pressed: on ? "true" : "false",
                    title: isKey ? "Bonne réponse" : "",
                  };
                }),
              },
              self._pageInfo(q.page)
            );
          });
        },
        toggleCopyLetter: function (event) {
          var qid = dataOf(event, "qid");
          var letter = dataOf(event, "letter");
          if (!qid || !letter) {
            return;
          }
          var next = Object.assign({}, this.copyQcmSel);
          var letters = Object.assign({}, next[qid] || {});
          if (letters[letter]) {
            delete letters[letter];
          } else {
            letters[letter] = true;
          }
          next[qid] = letters;
          this.copyQcmSel = next;
        },
        resetCopyQcm: function (event) {
          var qid = dataOf(event, "qid");
          var item = this.copyQcmItems.filter(function (q) {
            return q.qid === qid;
          })[0];
          if (!item) {
            return;
          }
          var letters = {};
          (item.checked_letters || []).forEach(function (letter) {
            letters[letter] = true;
          });
          var next = Object.assign({}, this.copyQcmSel);
          next[qid] = letters;
          this.copyQcmSel = next;
        },
        _afterViewerWrite: function (data, message) {
          this._applyCopyDetail(data, true);
          this.errorMessage = "";
          this._setFlash(message);
          this._afterCopyWrite();
        },
        saveCopyQcm: function (event) {
          var self = this;
          var qid = dataOf(event, "qid");
          if (!qid || this.busy || !this.copyDetail) {
            return;
          }
          var letters = Object.keys(this.copyQcmSel[qid] || {}).sort();
          this.busy = true;
          postJson(this._copyUrl() + "/qcm/" + seg(qid) + this._namesQuery(), { letters: letters })
            .then(function (data) {
              self._afterViewerWrite(data, "Réponse QCM modifiée : note recalculée.");
              if (self.doubts) {
                self.loadDoubts();
              }
            })
            .catch(function (err) {
              self._afterWriteError(err);
            })
            .finally(function () {
              self.busy = false;
            });
        },
        get copyShortList() {
          var self = this;
          return this.copyShortItems.map(function (s) {
            var look = CV_VERDICTS[s.verdict] || CV_VERDICTS.pending;
            var badgeText = "À valider";
            if (s.is_blank) {
              badgeText = "Blanc · 0 pt";
            } else if (s.verdict !== "pending") {
              badgeText = look.mark + fmt(s.points) + " pt" + (s.validated ? "" : " (IA)");
            }
            return Object.assign(
              {
                qid: s.qid,
                label: s.label || s.qid,
                cls: look.item,
                badgeCls: look.badge,
                badgeText: badgeText,
                expected: s.expected || "",
                expectedHtml: renderMathHtml(s.expected_latex || s.expected || ""),
                hasExpected: Boolean(s.expected),
                ai: s.ai_latex || "",
                aiHtml: renderMathHtml(s.ai_latex || ""),
                hasAi: Boolean(s.ai_latex),
                comment: s.comment || "",
                hasComment: Boolean(s.comment),
              },
              self._pageInfo(s.page)
            );
          });
        },
        gradeCopyShort: function (event) {
          var self = this;
          var qid = dataOf(event, "qid");
          var factor = factorOf(event);
          if (!qid || factor === null || this.busy || !this.copyDetail) {
            return;
          }
          this.busy = true;
          postJson(this._copyUrl() + "/courtes/" + seg(qid) + this._namesQuery(), { points: factor })
            .then(function (data) {
              self._afterViewerWrite(data, "Réponse courte notée.");
              self.loadQuestions();
              if (self.mosaic && self.mosaic.qid === qid) {
                self.loadMosaic(true);
              }
            })
            .catch(function (err) {
              self._afterWriteError(err);
            })
            .finally(function () {
              self.busy = false;
            });
        },
        _onViewerKey: function (event) {
          if (isTyping(event.target) || event.ctrlKey || event.metaKey || event.altKey) {
            return;
          }
          var handled = true;
          switch (event.key) {
            case "Escape":
              this.closeCopyViewer();
              break;
            case "ArrowLeft":
              this.prevCopyPage();
              break;
            case "ArrowRight":
              this.nextCopyPage();
              break;
            case "PageUp":
              this.prevCopy();
              break;
            case "PageDown":
              this.nextCopy();
              break;
            default:
              handled = false;
          }
          if (handled) {
            event.preventDefault();
          }
        },
        get copyPageLabel() {
          if (!this.copyViewerPages.length) {
            return "0 / 0";
          }
          return (this.copyViewerIndex + 1) + " / " + this.copyViewerPages.length;
        },
        get isFirstCopyPage() {
          return this.copyViewerIndex <= 0;
        },
        get isLastCopyPage() {
          return this.copyViewerIndex >= this.copyViewerPages.length - 1;
        },

        /* ------------------------------------------------ Export & Synchro Éléa */
        openElea: function () {
          if (!this.evalId) {
            return;
          }
          this.eleaOpen = true;
          if (this.eleaBusy) {
            return; /* synchro en cours : on conserve la saisie et la progression */
          }
          this.eleaMessage = "";
          this.eleaResult = null;
          this.loadEleaConfig();
        },
        closeElea: function () {
          this.eleaOpen = false;
        },
        /* Pré-remplit URL mémorisée, titre daté et note maximale de l'évaluation. */
        loadEleaConfig: function () {
          var self = this;
          var evalId = this.evalId;
          var token = ++this.eleaToken;
          this.eleaConfigLoading = true;
          return send(this._evalUrl() + "/elea/config")
            .then(function (cfg) {
              if (token !== self.eleaToken || evalId !== self.evalId || !cfg) {
                return;
              }
              self.eleaUrl = cfg.default_url || "";
              self.eleaTitle = cfg.default_title || "";
              self.eleaSection = "";
              var max = Number(cfg.default_max_grade);
              self.eleaMax = String(max > 0 ? max : 20);
            })
            .catch(function (err) {
              if (token === self.eleaToken) {
                self.eleaMessage = err && err.message ? err.message : "Valeurs Éléa par défaut indisponibles.";
              }
            })
            .finally(function () {
              if (token === self.eleaToken) {
                self.eleaConfigLoading = false;
              }
            });
        },
        get eleaUrlInfo() {
          return parseEleaUrl(this.eleaUrl);
        },
        get eleaUrlKind() {
          return this.eleaUrlInfo.kind;
        },
        get eleaHasUrlHint() {
          return this.eleaUrlKind !== "";
        },
        get eleaUrlHint() {
          var info = this.eleaUrlInfo;
          switch (info.kind) {
            case "assign":
              return "✓ URL de devoir détectée : notes et copies seront déposées dans ce devoir (titre et section ignorés).";
            case "section":
              return "✓ URL de section détectée : un devoir sera créé dans cette section avec le titre indiqué.";
            case "course":
              return (
                "✓ URL de cours détectée : un devoir sera créé avec le titre indiqué" +
                (info.section ? " (section " + info.section + " de l'URL par défaut)." : ".")
              );
            case "invalid":
              return "⚠ URL non reconnue : utilisez une URL Éléa de cours (/course/view.php?id=…), de section (/course/section.php?id=…) ou de devoir (/mod/assign/view.php?id=…).";
            default:
              return "";
          }
        },
        get eleaUrlHintCls() {
          return this.eleaUrlKind === "invalid" ? "badge badge--partial" : "badge badge--ok";
        },
        get eleaTitleDisabled() {
          return this.eleaBusy || this.eleaUrlKind === "assign";
        },
        get eleaTitleRequired() {
          return this.eleaUrlKind === "course" || this.eleaUrlKind === "section";
        },
        get eleaTitleHelp() {
          return this.eleaUrlKind === "assign"
            ? "Inutile : le devoir existe déjà sur Éléa."
            : "Titre du devoir créé sur Éléa (obligatoire pour une URL de cours ou de section).";
        },
        get eleaSectionDisabled() {
          return this.eleaBusy || this.eleaUrlKind === "assign" || this.eleaUrlKind === "section";
        },
        get eleaSectionHelp() {
          if (this.eleaUrlKind === "assign") {
            return "Inutile : le devoir existe déjà sur Éléa.";
          }
          if (this.eleaUrlKind === "section") {
            return "Inutile : la section est déjà désignée par l'URL.";
          }
          return "Numéro de section ou extrait de son titre (vide = section de l'URL, sinon section 0).";
        },
        get eleaSyncDisabled() {
          var kind = this.eleaUrlKind;
          if (this.eleaBusy || kind === "" || kind === "invalid") {
            return true;
          }
          return this.eleaTitleRequired && String(this.eleaTitle || "").trim() === "";
        },
        get eleaHasResult() {
          return Boolean(this.eleaResult);
        },
        get eleaResultLines() {
          var r = this.eleaResult;
          if (!r) {
            return [];
          }
          var lines = [
            "Notes appariées : " + (r.matched || 0) + " / " + (r.elea_total || 0) + " participant(s) Éléa",
            "Copies PDF annotées déposées : " + (r.pdfs_added || 0),
          ];
          if (r.unmatched_count) {
            lines.push("Copies sans élève associé (non exportées) : " + r.unmatched_count);
          }
          if (r.incomplete_count) {
            lines.push("Copies incomplètes (note laissée vide) : " + r.incomplete_count);
          }
          var missingCopies = r.missing_from_elea_copies || [];
          if (missingCopies.length) {
            var namesByCopy = {};
            ((this.overview && this.overview.copies) || []).forEach(function (c) {
              if (c.student_name) {
                namesByCopy[String(c.copy_id)] = c.student_name;
              }
            });
            var labels = missingCopies.map(function (cid) {
              var nm = namesByCopy[String(cid)];
              return nm ? nm + " (copie #" + cid + ")" : "copie #" + cid;
            });
            lines.push(
              "⚠️ Copie(s) corrigée(s) introuvable(s) dans Éléa (élève absent ou suspendu ?) : " + labels.join(", ")
            );
          }
          if (r.elea_only_count) {
            var eNames = r.elea_only_names || [];
            if (eNames.length) {
              lines.push(
                "ℹ️ Présent(s) sur Éléa mais absent(s) de students.csv (" + r.elea_only_count + ") : " + eNames.join(", ")
              );
            } else {
              lines.push(
                "ℹ️ Présent(s) sur Éléa mais absent(s) de students.csv : " + r.elea_only_count + " participant(s) (liste de classe à vérifier)."
              );
            }
          }
          if (r.grades_summary) {
            lines.push("Éléa (notes) : " + r.grades_summary);
          }
          if (r.zip_summary) {
            lines.push("Éléa (copies) : " + r.zip_summary);
          }
          if (r.url_saved) {
            lines.push("URL du devoir mémorisée pour les prochaines synchronisations.");
          }
          return lines.map(function (text, index) {
            return { key: "l" + index, text: text };
          });
        },
        get eleaAssignUrl() {
          var url = this.eleaResult && this.eleaResult.assign_url;
          return isHttpUrl(url) ? url : "#";
        },
        get eleaHasAssignUrl() {
          return this.eleaAssignUrl !== "#";
        },
        get eleaCsvUrl() {
          return this.evalId ? this._evalUrl() + "/elea/download/csv" : "#";
        },
        get eleaZipUrl() {
          return this.evalId ? this._evalUrl() + "/elea/download/zip" : "#";
        },
        buildEleaBundle: function () {
          var self = this;
          var input = this.$refs.eleaCsvFile;
          var file = input && input.files && input.files[0];
          if (!file || !this.evalId || this.eleaBusy) {
            this.eleaMessage = "Sélectionnez d'abord la feuille CSV téléchargée depuis Éléa.";
            return;
          }
          var form = new window.FormData();
          form.append("file", file);
          this.eleaBusy = true;
          this.eleaPct = 35;
          this.eleaBundleReady = false;
          this.eleaMessage = "Génération du CSV et du ZIP de copies Éléa…";
          window
            .fetch(this._evalUrl() + "/elea/bundle", {
              method: "POST",
              credentials: "same-origin",
              headers: { Accept: "application/json" },
              body: form,
            })
            .then(function (resp) {
              return resp.json().then(function (data) {
                if (!resp.ok) {
                  throw new Error((data && data.detail) || "HTTP " + resp.status);
                }
                return data;
              });
            })
            .then(function (data) {
              self.eleaBusy = false;
              self.eleaPct = 100;
              self.eleaBundleReady = Boolean(data && (data.csv_ready || data.zip_ready));
              var s = (data && data.summary) || {};
              self.eleaResult = {
                matched: s.matched || 0,
                elea_total: s.elea_total || 0,
                pdfs_added: s.pdfs_added || 0,
                unmatched_count: (s.unmatched_copies || []).length,
                incomplete_count: (s.incomplete_skipped || []).length,
                missing_from_elea_copies: s.missing_from_elea_copies || [],
                elea_only_count: s.elea_only_count || 0,
                elea_only_names: (s.elea_only_participants || []).map(function (p) {
                  return p && p.name ? p.name : "";
                }).filter(Boolean),
              };
              self.eleaMessage =
                "Export Éléa prêt (" + (s.matched || 0) + " note(s), " + (s.pdfs_added || 0) + " copie(s) PDF).";
            })
            .catch(function (err) {
              self.eleaBusy = false;
              self.eleaMessage = err && err.message ? err.message : "Échec de la génération Éléa.";
            });
        },
        onEleaUrlInput: function (event) {
          this.eleaUrl = (event && event.target && event.target.value) || "";
        },
        onEleaTitleInput: function (event) {
          this.eleaTitle = (event && event.target && event.target.value) || "";
        },
        onEleaSectionInput: function (event) {
          this.eleaSection = (event && event.target && event.target.value) || "";
        },
        onEleaMaxInput: function (event) {
          this.eleaMax = (event && event.target && event.target.value) || "";
        },
        launchEleaSync: function () {
          var self = this;
          if (this.$refs.eleaUrlInput) {
            this.eleaUrl = this.$refs.eleaUrlInput.value || "";
          }
          if (this.$refs.eleaTitleInput) {
            this.eleaTitle = this.$refs.eleaTitleInput.value || "";
          }
          if (this.$refs.eleaSectionInput) {
            this.eleaSection = this.$refs.eleaSectionInput.value || "";
          }
          if (this.$refs.eleaMaxInput) {
            this.eleaMax = this.$refs.eleaMaxInput.value || "";
          }
          var url = String(this.eleaUrl || "").trim();
          var kind = this.eleaUrlKind;
          if (!url || !this.evalId || this.eleaBusy) {
            if (!url) {
              this.eleaMessage = "Collez l'URL du cours, de la section ou du devoir Éléa.";
            }
            return;
          }
          if (kind === "invalid") {
            this.eleaMessage = this.eleaUrlHint;
            return;
          }
          if (this.eleaTitleRequired && !String(this.eleaTitle || "").trim()) {
            this.eleaMessage = "Indiquez le titre du devoir à créer sur Éléa.";
            return;
          }
          var max = parseFloat(String(this.eleaMax || "").replace(",", "."));
          var payload = {
            target_url: url,
            create_title: kind === "assign" ? "" : String(this.eleaTitle || "").trim(),
            section: kind === "course" ? String(this.eleaSection || "").trim() : "",
            max_grade: max > 0 && max <= 100 ? max : 20,
          };
          this.eleaBusy = true;
          this.eleaPct = 3;
          this.eleaResult = null;
          this.eleaMessage = "Démarrage de la synchronisation Éléa…";
          postJson(this._evalUrl() + "/elea/sync", payload)
            .then(function (data) {
              followJob(data.job_id, {
                progress: function (d) {
                  if (typeof d.pct === "number") {
                    self.eleaPct = d.pct;
                  }
                  if (d.message) {
                    self.eleaMessage = d.message;
                  }
                },
                done: function (result) {
                  self.eleaBusy = false;
                  self.eleaPct = 100;
                  self.eleaBundleReady = true;
                  self.eleaResult = result || {};
                  if (result && isHttpUrl(result.assign_url)) {
                    self.eleaUrl = result.assign_url; /* prochaine synchro : directement sur ce devoir */
                  }
                  self.eleaMessage = "Synchronisation Éléa terminée avec succès.";
                },
                error: function (message) {
                  self.eleaBusy = false;
                  self.eleaMessage = message || "Erreur pendant la synchro Éléa.";
                },
              });
            })
            .catch(function (err) {
              self.eleaBusy = false;
              self.eleaMessage = err && err.message ? err.message : "Échec de la synchro Éléa.";
            });
        },

        /* ------------------------------------------------ doutes QCM */
        _copyLabel: function (item) {
          return this.anonymous ? item.anonymous_label : item.student_name || item.anonymous_label;
        },
        _afterCopyWrite: function () {
          this.overviewStale = true;
          if (this.isResults) {
            this.loadOverview();
          }
        },
        loadDoubts: function () {
          var self = this;
          var evalId = this.evalId;
          if (!evalId) {
            return Promise.resolve();
          }
          this.doubtsLoading = true;
          return send(this._evalUrl() + "/doutes" + this._namesQuery())
            .then(function (data) {
              if (evalId === self.evalId) {
                self.doubtsError = "";
                self._applyDoubts(data);
              }
            })
            .catch(function (err) {
              if (evalId === self.evalId) {
                self.doubts = null;
                self.doubtsError =
                  err && err.status === 404 ? "Aucune session de correction pour cette évaluation." : err.message;
              }
            })
            .finally(function () {
              self.doubtsLoading = false;
            });
        },
        _applyDoubts: function (data) {
          this.doubts = data && data.items ? data : { items: [], count: 0, relevant_count: 0 };
          var n = this.doubts.items.length;
          if (this.doubtIndex >= n) {
            this.doubtIndex = Math.max(0, n - 1);
          }
          this._resetDoubtSelection();
        },
        _resetDoubtSelection: function () {
          var current = this.currentDoubt;
          var sel = {};
          if (current) {
            (current.checked_letters || []).forEach(function (letter) {
              sel[letter] = true;
            });
          }
          this.doubtSel = sel;
        },
        openDoubts: function () {
          if (!this.evalId) {
            return;
          }
          this.doubtsOpen = true;
          this.doubtIndex = 0;
          this.loadDoubts();
        },
        closeDoubts: function () {
          this.doubtsOpen = false;
        },
        get doubtItems() {
          return (this.doubts && this.doubts.items) || [];
        },
        get doubtCount() {
          return this.doubtItems.length;
        },
        get hasDoubts() {
          return this.doubtCount > 0;
        },
        get hasDoubtItems() {
          return !this.doubtsLoading && this.doubtCount > 0;
        },
        get doubtsEmpty() {
          return !this.doubtsLoading && this.doubtCount === 0;
        },
        get doubtsMessage() {
          return this.doubtsError || "Aucun doute QCM : toutes les cases ont été lues avec certitude.";
        },
        get doubtSummary() {
          if (!this.doubts || !this.doubtCount) {
            return "";
          }
          return "· " + this.doubtCount + " doute(s), dont " + (this.doubts.relevant_count || 0) + " pouvant changer la note";
        },
        get currentDoubt() {
          return this.doubtItems[this.doubtIndex] || null;
        },
        get hasCurrentDoubt() {
          return Boolean(this.currentDoubt);
        },
        get doubtList() {
          var self = this;
          var active = this.doubtIndex;
          return this.doubtItems.map(function (d, index) {
            return {
              key: d.copy_id + "|" + d.qid,
              index: index,
              cls: "parity-list__btn" + (index === active ? " parity-list__btn--active" : ""),
              title: self._copyLabel(d) + " · " + d.qid,
              sub: d.reason + (d.affects_score ? "" : " (sans effet sur la note)"),
            };
          });
        },
        selectDoubt: function (event) {
          var index = parseInt(dataOf(event, "index"), 10);
          if (!isNaN(index) && this.doubtItems[index]) {
            this.doubtIndex = index;
            this._resetDoubtSelection();
          }
        },
        get doubtTitle() {
          var d = this.currentDoubt;
          return d ? this._copyLabel(d) + " — question " + d.qid : "";
        },
        get doubtReason() {
          var d = this.currentDoubt;
          return d ? d.reason : "";
        },
        get doubtHasCrop() {
          return Boolean(this.currentDoubt && this.currentDoubt.has_crop);
        },
        get doubtCropSrc() {
          var d = this.currentDoubt;
          return d && d.has_crop ? this._evalUrl() + "/doutes/" + seg(d.copy_id) + "/" + seg(d.qid) + ".webp" : "";
        },
        get doubtPageSrc() {
          var d = this.currentDoubt;
          if (!d || !d.page) {
            return "#";
          }
          return this._evalUrl() + "/copies/" + seg(d.copy_id) + "/pages/" + seg(d.page) + ".webp";
        },
        get doubtLetters() {
          var d = this.currentDoubt;
          var sel = this.doubtSel;
          if (!d) {
            return [];
          }
          var amb = d.ambiguous_letters || [];
          return (d.available_letters || []).map(function (letter) {
            var on = Boolean(sel[letter]);
            var cls = "letter-btn" + (on ? " letter-btn--on" : "") + (amb.indexOf(letter) >= 0 ? " letter-btn--doubt" : "");
            return { letter: letter, cls: cls, pressed: on ? "true" : "false" };
          });
        },
        toggleDoubtLetter: function (event) {
          var letter = dataOf(event, "letter");
          if (!letter) {
            return;
          }
          var next = Object.assign({}, this.doubtSel);
          if (next[letter]) {
            delete next[letter];
          } else {
            next[letter] = true;
          }
          this.doubtSel = next;
        },
        get isLastDoubt() {
          return this.doubtIndex >= this.doubtCount - 1;
        },
        nextDoubt: function () {
          if (!this.isLastDoubt) {
            this.doubtIndex += 1;
            this._resetDoubtSelection();
          }
        },
        validateDoubt: function () {
          var self = this;
          var d = this.currentDoubt;
          if (!d || this.busy) {
            return;
          }
          var url = this._evalUrl() + "/doutes/" + seg(d.copy_id) + "/" + seg(d.qid) + this._namesQuery();
          this.busy = true;
          postJson(url, { letters: Object.keys(this.doubtSel).sort() })
            .then(function (data) {
              self._applyDoubts(data);
              self.errorMessage = "";
              self._setFlash("Doute tranché : note recalculée.");
              self._afterCopyWrite();
            })
            .catch(function (err) {
              self._afterWriteError(err);
            })
            .finally(function () {
              self.busy = false;
            });
        },

        /* ------------------------------------------------ association des noms */
        openNames: function () {
          if (!this.evalId) {
            return;
          }
          this.namesOpen = true;
          this.nameWarning = "";
          if (!this.nameRecoBusy) {
            this.nameRecoMessage = "";
          }
          this.loadNames();
        },
        get nameRecoLabel() {
          return this.nameRecoBusy ? "Reconnaissance en cours…" : "🧠 Reconnaître les noms";
        },
        get nameRecoDisabled() {
          return this.nameRecoBusy || this.busy;
        },
        get hasNameRecoMessage() {
          return this.nameRecoMessage !== "";
        },
        /* Reconnaissance avec apprentissage : banque d'écritures + alias de la classe (+ moteur choisi). */
        recognizeNames: function () {
          var self = this;
          if (!this.evalId || this.nameRecoBusy || this.busy) {
            return;
          }
          var engineSel = this.$refs.nameEngine;
          var forceBox = this.$refs.nameForce;
          var evalId = this.evalId;
          var consent = rgpdConsent(engineSel, "Les bandeaux de noms manuscrits et la liste de la classe");
          if (consent === null) {
            return;
          }
          this.nameRecoBusy = true;
          this.busy = true;
          this.nameWarning = "";
          this.nameRecoMessage = "Lecture des noms manuscrits…";
          postJson(this._evalUrl() + "/noms/reconnaitre", {
            engine: (engineSel && engineSel.value) || "local_only",
            force: Boolean(forceBox && forceBox.checked),
            consent: consent,
          })
            .then(function (data) {
              if (evalId !== self.evalId) {
                return;
              }
              self._applyNames(data);
              var r = (data && data.recognition) || {};
              var warn = r.warnings && r.warnings.length ? " ⚠ " + r.warnings[0] : "";
              self.nameRecoMessage = r.processed
                ? "Reconnaissance terminée : " + (r.updated || 0) + " copie(s) associée(s) sur " + r.processed + " analysée(s)." + warn
                : "Aucune copie à reconnaître : toutes sont déjà associées.";
              self.errorMessage = "";
              self.absents = null;
              self._afterCopyWrite();
            })
            .catch(function (err) {
              self.nameRecoMessage = err && err.message ? err.message : "Échec de la reconnaissance des noms.";
              self._afterWriteError(err);
            })
            .finally(function () {
              self.nameRecoBusy = false;
              self.busy = false;
            });
        },
        closeNames: function () {
          this.namesOpen = false;
        },
        loadNames: function () {
          var self = this;
          var evalId = this.evalId;
          this.namesLoading = true;
          return send(this._evalUrl() + "/noms")
            .then(function (data) {
              if (evalId === self.evalId) {
                self.namesError = "";
                self._applyNames(data);
              }
            })
            .catch(function (err) {
              if (evalId === self.evalId) {
                self.names = null;
                self.namesError = err.message;
              }
            })
            .finally(function () {
              self.namesLoading = false;
            });
        },
        _applyNames: function (data) {
          this.names = data;
          var n = this.nameCopies.length;
          if (this.nameIndex >= n) {
            this.nameIndex = Math.max(0, n - 1);
          }
          this._syncNameSelect();
        },
        _syncNameSelect: function () {
          var self = this;
          this.$nextTick(function () {
            var select = self.$refs.nameStudentSelect;
            var current = self.currentNameCopy;
            if (select) {
              select.value = current ? current.student_id || "" : "";
            }
          });
        },
        get nameCopies() {
          return (this.names && this.names.copies) || [];
        },
        get hasNameCopies() {
          return !this.namesLoading && this.nameCopies.length > 0;
        },
        get namesEmpty() {
          return !this.namesLoading && this.nameCopies.length === 0;
        },
        get namesMessage() {
          return this.namesError || "Aucune copie scannée pour cette évaluation.";
        },
        get namesSummary() {
          if (!this.names) {
            return "";
          }
          return "· " + (this.names.associated_count || 0) + " / " + (this.names.count || 0) + " copie(s) associée(s)";
        },
        get currentNameCopy() {
          return this.nameCopies[this.nameIndex] || null;
        },
        get hasCurrentNameCopy() {
          return Boolean(this.currentNameCopy);
        },
        get nameCopyList() {
          var active = this.nameIndex;
          return this.nameCopies.map(function (c, index) {
            var sub = c.associated ? c.student_name || c.student_id : "Non associée";
            if (c.duplicate) {
              sub += " · ⚠ doublon";
            }
            return {
              key: c.copy_id,
              index: index,
              cls: "parity-list__btn" + (index === active ? " parity-list__btn--active" : ""),
              title: c.anonymous_label,
              sub: sub,
              subCls: "parity-list__sub" + (c.associated && !c.duplicate ? " muted" : ""),
            };
          });
        },
        selectNameCopy: function (event) {
          var index = parseInt(dataOf(event, "index"), 10);
          if (!isNaN(index) && this.nameCopies[index]) {
            this.nameIndex = index;
            this.nameWarning = "";
            this._syncNameSelect();
          }
        },
        get nameCopyTitle() {
          var c = this.currentNameCopy;
          if (!c) {
            return "";
          }
          var conf = typeof c.confidence === "number" ? " · confiance " + Math.round(c.confidence) + " %" : "";
          return c.anonymous_label + conf;
        },
        get nameHasHeader() {
          return Boolean(this.currentNameCopy && this.currentNameCopy.has_header_crop);
        },
        get nameNoHeader() {
          return Boolean(this.currentNameCopy) && !this.nameHasHeader;
        },
        get nameHeaderSrc() {
          var c = this.currentNameCopy;
          return c && c.has_header_crop ? this._evalUrl() + "/noms/" + seg(c.copy_id) + "/entete.webp" : "";
        },
        get nameStudentOptions() {
          var current = this.currentNameCopy;
          var currentSid = current ? current.student_id : "";
          var currentCopy = current ? current.copy_id : "";
          var students = (this.names && this.names.students) || [];
          return students.map(function (st) {
            var others = (st.copy_ids || []).filter(function (id) {
              return id !== currentCopy;
            });
            return {
              id: st.id,
              label: st.label + (others.length ? " (déjà : copie #" + others.join(", #") + ")" : ""),
              selected: st.id === currentSid,
            };
          });
        },
        get isLastNameCopy() {
          return this.nameIndex >= this.nameCopies.length - 1;
        },
        nextNameCopy: function () {
          if (!this.isLastNameCopy) {
            this.nameIndex += 1;
            this.nameWarning = "";
            this._syncNameSelect();
          }
        },
        associateName: function () {
          var select = this.$refs.nameStudentSelect;
          this._setCopyStudent(select ? select.value : "");
        },
        dissociateName: function () {
          this._setCopyStudent("");
        },
        _setCopyStudent: function (studentId) {
          var self = this;
          var c = this.currentNameCopy;
          if (!c || this.busy) {
            return;
          }
          this.busy = true;
          postJson(this._evalUrl() + "/noms/" + seg(c.copy_id), { student_id: studentId || "" })
            .then(function (data) {
              self._applyNames(data);
              self.nameWarning = (data && data.warning) || "";
              self.errorMessage = "";
              var learned = (data && data.learned) || {};
              var memo = learned.sample || learned.alias ? " Écriture mémorisée pour les prochaines évaluations." : "";
              self._setFlash(studentId ? "Copie associée." + memo : "Copie dissociée.");
              self.absents = null;
              self._afterCopyWrite();
            })
            .catch(function (err) {
              self._afterWriteError(err);
            })
            .finally(function () {
              self.busy = false;
            });
        },

        /* ------------------------------------------------ absents & rattrapage */
        openAbsents: function () {
          if (!this.evalId) {
            return;
          }
          this.absentsOpen = true;
          this.makeupReady = false;
          this.makeupMessage = "";
          this.loadAbsents();
        },
        closeAbsents: function () {
          this.absentsOpen = false;
        },
        loadAbsents: function () {
          var self = this;
          var evalId = this.evalId;
          this.absentsLoading = true;
          this.absentsError = "";
          return send(this._evalUrl() + "/absents")
            .then(function (data) {
              if (evalId === self.evalId) {
                self.absents = data;
              }
            })
            .catch(function (err) {
              if (evalId === self.evalId) {
                self.absents = null;
                self.absentsError = err.message;
              }
            })
            .finally(function () {
              self.absentsLoading = false;
            });
        },
        get hasAbsentsData() {
          return !this.absentsLoading && Boolean(this.absents);
        },
        get absentsCount() {
          return this.absents ? this.absents.count || 0 : 0;
        },
        get hasAbsents() {
          return this.absentsCount > 0;
        },
        get absentsLabel() {
          if (!this.hasAbsents) {
            return "absent : chaque élève de students.csv a une copie associée.";
          }
          return this.absentsCount > 1 ? "élèves sans copie associée (absents)" : "élève sans copie associée (absent)";
        },
        get absentsList() {
          return ((this.absents && this.absents.missing) || []).map(function (st) {
            return { id: st.id, label: ((st.nom || "") + " " + (st.prenom || "")).trim() || st.id };
          });
        },
        get makeupBtnLabel() {
          return this.makeupBusy ? "Compilation LaTeX…" : "Générer PDF rattrapage";
        },
        generateMakeup: function () {
          var self = this;
          if (!this.evalId || this.makeupBusy) {
            return;
          }
          this.makeupBusy = true;
          this.makeupReady = false;
          this.makeupMessage = "Génération du sujet de rattrapage (nouveaux numéros de copie)…";
          postJson(this._evalUrl() + "/rattrapage", {})
            .then(function (data) {
              self.makeupUrl = (data && data.download_url) || "#";
              self.makeupReady = true;
              self.makeupMessage =
                "Sujet prêt (" + ((data && data.filename) || "PDF") + "). Ses copies pourront être ajoutées au scan.";
            })
            .catch(function (err) {
              self.makeupMessage = err && err.message ? err.message : "Échec de la génération du rattrapage.";
              if (err && err.status === 409) {
                self.loadOverview();
              }
            })
            .finally(function () {
              self.makeupBusy = false;
            });
        },

        /* ------------------------------------------------ pages orphelines */
        loadOrphans: function () {
          var self = this;
          var evalId = this.evalId;
          if (!evalId) {
            return Promise.resolve();
          }
          this.orphansLoading = true;
          return send(this._evalUrl() + "/orphelines")
            .then(function (data) {
              if (evalId === self.evalId) {
                self.orphansError = "";
                self._applyOrphans(data);
              }
            })
            .catch(function (err) {
              if (evalId === self.evalId) {
                self.orphans = null;
                self.orphansError =
                  err && err.status === 404 ? "Aucune session de correction pour cette évaluation." : err.message;
              }
            })
            .finally(function () {
              self.orphansLoading = false;
            });
        },
        _applyOrphans: function (data) {
          this.orphans = data && data.orphans ? data : { orphans: [], copies: [], count: 0 };
          var n = this.orphans.orphans.length;
          if (this.orphanIndex >= n) {
            this.orphanIndex = Math.max(0, n - 1);
          }
          var self = this;
          this.$nextTick(function () {
            self._applyOrphanHint();
          });
        },
        openOrphans: function () {
          if (!this.evalId) {
            return;
          }
          this.orphansOpen = true;
          this.orphanIndex = 0;
          this.loadOrphans();
        },
        closeOrphans: function () {
          this.orphansOpen = false;
        },
        get orphanItems() {
          return (this.orphans && this.orphans.orphans) || [];
        },
        get orphanCount() {
          return this.orphanItems.length;
        },
        get hasOrphans() {
          return this.orphanCount > 0;
        },
        get hasOrphanItems() {
          return !this.orphansLoading && this.orphanCount > 0;
        },
        get orphansEmpty() {
          return !this.orphansLoading && this.orphanCount === 0;
        },
        get orphansMessage() {
          return this.orphansError || "Aucune page orpheline : toutes les pages scannées ont été identifiées.";
        },
        get orphanSummary() {
          return this.orphanCount ? "· " + this.orphanCount + " page(s) à rattacher" : "";
        },
        get currentOrphan() {
          return this.orphanItems[this.orphanIndex] || null;
        },
        get hasCurrentOrphan() {
          return Boolean(this.currentOrphan);
        },
        get orphanList() {
          var active = this.orphanIndex;
          return this.orphanItems.map(function (o, index) {
            return {
              key: String(o.index),
              index: index,
              cls: "parity-list__btn" + (index === active ? " parity-list__btn--active" : ""),
              title: o.page_num ? "Page " + o.page_num + " du scan" : "Page orpheline #" + (o.index + 1),
              sub: o.reason,
            };
          });
        },
        selectOrphan: function (event) {
          var index = parseInt(dataOf(event, "index"), 10);
          if (!isNaN(index) && this.orphanItems[index]) {
            this.orphanIndex = index;
            this.orphanRotate = 0;
            this.orphanZoom = 1;
            var self = this;
            this.$nextTick(function () {
              self._applyOrphanHint();
            });
          }
        },
        get currentOrphanHint() {
          var o = this.currentOrphan;
          if (!o || !this.orphans || !this.orphans.orphan_hints) {
            return null;
          }
          return this.orphans.orphan_hints[String(o.index)] || null;
        },
        get hasOrphanHint() {
          return Boolean(this.currentOrphanHint && (this.currentOrphanHint.copy_id || this.currentOrphanHint.page_num));
        },
        get orphanHintText() {
          var h = this.currentOrphanHint;
          if (!h) {
            return "";
          }
          var parts = [];
          if (h.copy_id) {
            parts.push("Copie #" + h.copy_id);
          }
          if (h.page_num) {
            parts.push("p. " + h.page_num);
          }
          return parts.length ? "💡 Détecté sur la feuille : " + parts.join(" · ") : "";
        },
        _applyOrphanHint: function () {
          var h = this.currentOrphanHint;
          if (!h) {
            return;
          }
          if (h.copy_id && this.$refs.orphanCopy) {
            this.$refs.orphanCopy.value = String(h.copy_id);
          }
          if (h.copy_id && !this.orphanTargetValue && this.$refs.orphanTarget) {
            var copies = (this.orphans && this.orphans.copies) || [];
            var match = copies.some(function (c) {
              return String(c.copy_id) === String(h.copy_id);
            });
            if (match) {
              var val = "copy:" + h.copy_id;
              this.$refs.orphanTarget.value = val;
              this.orphanTargetValue = val;
            }
          }
        },
        get orphanTitle() {
          var o = this.currentOrphan;
          if (!o) {
            return "";
          }
          return o.page_num ? "Page " + o.page_num + " du PDF scanné" : "Page orpheline #" + (o.index + 1);
        },
        get orphanReason() {
          var o = this.currentOrphan;
          return o ? "Motif : " + o.reason : "";
        },
        get orphanHasImage() {
          return Boolean(this.currentOrphan && this.currentOrphan.has_image);
        },
        get orphanNoImage() {
          return Boolean(this.currentOrphan) && !this.orphanHasImage;
        },
        get orphanSrc() {
          var o = this.currentOrphan;
          /* « v » : l'index d'une page change après chaque rattachement */
          return o && o.has_image
            ? this._evalUrl() + "/orphelines/" + seg(o.index) + ".webp?v=" + this.orphanCount + "&rotate=" + this.orphanRotate
            : "";
        },
        get orphanRotateLabel() {
          return this.orphanRotate ? "↻ Pivotée " + this.orphanRotate + "°" : "↻ Pivoter 90°";
        },
        get orphanZoomLabel() {
          return this.orphanZoom === 1 ? "100 %" : this.orphanZoom === 2 ? "150 %" : "220 %";
        },
        get orphanImgClass() {
          return "parity-crop orphan-page orphan-page--zoom-" + this.orphanZoom;
        },
        toggleOrphanRotate: function () {
          this.orphanRotate = (this.orphanRotate + 90) % 360;
        },
        orphanZoomIn: function () {
          if (this.orphanZoom < 3) {
            this.orphanZoom += 1;
          }
        },
        orphanZoomOut: function () {
          if (this.orphanZoom > 1) {
            this.orphanZoom -= 1;
          }
        },
        orphanZoomReset: function () {
          this.orphanZoom = 1;
        },
        get orphanCopyOptions() {
          return ((this.orphans && this.orphans.copies) || []).map(function (c) {
            var pages = c.pages && c.pages.length ? " · p. " + c.pages.join(", ") : " · aucune page";
            var name = c.student_name ? c.student_name + " — " : "";
            return { value: "copy:" + c.copy_id, label: name + c.anonymous_label + pages };
          });
        },
        get orphanUnassignedOptions() {
          return ((this.orphans && this.orphans.unassigned_students) || []).map(function (st) {
            var hint = st.expected_copy_id ? "Copie #" + st.expected_copy_id : "n° de copie à préciser";
            return {
              value: "student:" + st.student_id + ":" + (st.expected_copy_id || ""),
              label: "➕ " + st.student_name + " (" + hint + ")",
            };
          });
        },
        get orphanMissingCopies() {
          return (this.orphans && this.orphans.missing_layout_copies) || [];
        },
        get hasOrphanUnassigned() {
          return this.orphanUnassignedOptions.length > 0;
        },
        get orphanManualCopy() {
          if (this.orphanTargetValue === "__manual__") {
            return true;
          }
          if (this.orphanTargetValue.indexOf("student:") === 0) {
            return !this.orphanTargetValue.slice(8).split(":")[1];
          }
          return false;
        },
        onOrphanTargetChange: function (event) {
          this.orphanTargetValue = (event && event.target && event.target.value) || "";
        },
        assignOrphan: function () {
          var self = this;
          var o = this.currentOrphan;
          var targetSel = this.$refs.orphanTarget;
          var copyInput = this.$refs.orphanCopy;
          var pageInput = this.$refs.orphanPage;
          var target = (targetSel && targetSel.value) || this.orphanTargetValue || "";
          var copyId = "";
          var studentId = null;
          if (target.indexOf("copy:") === 0) {
            copyId = target.slice(5);
          } else if (target.indexOf("student:") === 0) {
            var parts = target.slice(8).split(":");
            studentId = parts[0] || null;
            copyId = parts[1] || ((copyInput && copyInput.value) || "").trim();
          } else if (target === "__manual__") {
            copyId = ((copyInput && copyInput.value) || "").trim();
          }
          var page = parseInt((pageInput && pageInput.value) || "", 10);
          if (!o || this.busy) {
            return;
          }
          if (!copyId || isNaN(page) || page < 1 || page > 50) {
            this._setError({
              message: "Indiquez le numéro de copie imprimé sur la feuille (ex. Copie 16) ainsi qu'un numéro de page (1 à 50).",
            });
            return;
          }
          this.busy = true;
          var body = { copy_id: copyId, page_num: page, rotate: this.orphanRotate };
          if (studentId) {
            body.student_id = studentId;
          }
          postJson(this._evalUrl() + "/orphelines/" + seg(o.index) + "/rattacher", body)
            .then(function (data) {
              self._applyOrphans(data);
              self.orphanRotate = 0;
              self.orphanZoom = 1;
              self.orphanTargetValue = "";
              self.errorMessage = "";
              var assignedPage = (data && data.assigned && data.assigned.page_num) || page;
              self._setFlash("Page rattachée à la copie #" + copyId + " (page " + assignedPage + ").");
              if (targetSel) {
                targetSel.value = "";
              }
              if (copyInput) {
                copyInput.value = "";
              }
              self.loadQuestions();
              self.loadDoubts();
              self._afterCopyWrite();
            })
            .catch(function (err) {
              self._afterWriteError(err);
            })
            .finally(function () {
              self.busy = false;
            });
        },
        dismissOrphan: function () {
          var self = this;
          var o = this.currentOrphan;
          if (!o || this.busy) {
            return;
          }
          this.busy = true;
          postJson(this._evalUrl() + "/orphelines/" + seg(o.index) + "/ignorer", {})
            .then(function (data) {
              self._applyOrphans(data);
              self.orphanRotate = 0;
              self.orphanZoom = 1;
              self.errorMessage = "";
              self._setFlash("Page orpheline ignorée.");
              self._afterCopyWrite();
            })
            .catch(function (err) {
              self._afterWriteError(err);
            })
            .finally(function () {
              self.busy = false;
            });
        },
        reprocessCopy: function () {
          var self = this;
          var copyId = this.copyViewerCopyId;
          if (!copyId || this.busy) {
            return;
          }
          this.busy = true;
          postJson(this._evalUrl() + "/copies/" + seg(copyId) + "/relire", {})
            .then(function (data) {
              self._applyCopyDetail(data, true);
              self.errorMessage = "";
              var info = (data && data.reprocessed) || {};
              if (info.omr_pages) {
                self._setFlash("Copie #" + copyId + " relue par OMR (" + info.omr_pages + " page(s)).");
              } else if (info.manual_added) {
                self._setFlash("Notation manuelle activée pour la copie #" + copyId + " (" + info.manual_added + " questions).");
              } else {
                self._setFlash("Relecture terminée pour la copie #" + copyId + ".");
              }
              self.loadQuestions();
              self.loadDoubts();
              self._afterCopyWrite();
            })
            .catch(function (err) {
              self._afterWriteError(err);
            })
            .finally(function () {
              self.busy = false;
            });
        },
        detachCopyPage: function () {
          var self = this;
          var copyId = this.copyViewerCopyId;
          var pageNum = this.copyViewerPages[this.copyViewerIndex];
          if (!copyId || !pageNum || this.busy) {
            return;
          }
          var msg = "Renvoyer la page " + pageNum + " de la copie #" + copyId + " vers les pages orphelines ?";
          if (this.copyViewerPages.length <= 1) {
            msg += "\n(La copie #" + copyId + " n'ayant plus de page, elle sera retirée jusqu'au rattachement.)";
          }
          if (!window.confirm(msg)) {
            return;
          }
          this.busy = true;
          postJson(this._evalUrl() + "/copies/" + seg(copyId) + "/pages/" + seg(pageNum) + "/detacher", {})
            .then(function (data) {
              if (data && data.copy_deleted) {
                self.closeCopyViewer();
              } else {
                self._applyCopyDetail(data, false);
              }
              self.errorMessage = "";
              self._setFlash("Page " + pageNum + " renvoyée vers les pages orphelines.");
              self.loadOrphans();
              self.loadQuestions();
              self.loadDoubts();
              self._afterCopyWrite();
            })
            .catch(function (err) {
              self._afterWriteError(err);
            })
            .finally(function () {
              self.busy = false;
            });
        },
        deleteCopy: function () {
          var self = this;
          var copyId = this.copyViewerCopyId;
          if (!copyId || this.busy) {
            return;
          }
          if (!window.confirm("Supprimer la copie #" + copyId + " de cette session ?\n(Vous pourrez toujours la rescanner ensuite.)")) {
            return;
          }
          this.busy = true;
          postJson(this._evalUrl() + "/copies/" + seg(copyId) + "/supprimer", {})
            .then(function () {
              self.closeCopyViewer();
              self.errorMessage = "";
              self._setFlash("Copie #" + copyId + " supprimée de la session.");
              self.loadQuestions();
              self.loadDoubts();
              self._afterCopyWrite();
            })
            .catch(function (err) {
              self._afterWriteError(err);
            })
            .finally(function () {
              self.busy = false;
            });
        },

        /* ------------------------------------------------ pré-correction IA (mosaïque) */
        onAiEngineChange: function (event) {
          this.aiEngineChoice = (event && event.target && event.target.value) || "manual";
        },
        get aiBtnDisabled() {
          return this.aiBusy || this.busy || this.noEval || this.aiEngineChoice === "manual";
        },
        get aiBtnLabel() {
          if (this.aiBusy) {
            return "🤖 Pré-correction…";
          }
          return this.aiEngineChoice === "manual" ? "Correction manuelle (sans IA)" : "🤖 Pré-corriger IA";
        },
        runMosaicAi: function () {
          var self = this;
          if (this.aiBtnDisabled) {
            return;
          }
          var select = this.$refs.aiEngine;
          var engine = (select && select.value) || "manual";
          if (engine === "manual") {
            return;
          }
          var evalId = this.evalId;
          var consent = rgpdConsent(select, "Des extraits manuscrits des réponses des élèves");
          if (consent === null) {
            return;
          }
          this.aiBusy = true;
          this.aiPct = 2;
          this.aiMessage = "Démarrage de la pré-correction IA…";
          postJson(this._evalUrl() + "/mosaique/precorriger-ia", { engine: engine, consent: consent })
            .then(function (data) {
              followJob(data.job_id, {
                progress: function (d) {
                  self.aiPct = d.pct || self.aiPct;
                  if (d.message) {
                    self.aiMessage = d.message;
                  }
                },
                done: function (res) {
                  self.aiBusy = false;
                  self.aiPct = 100;
                  var errs = (res.errors || []).length;
                  self.aiMessage =
                    (res.updated || 0) + " réponse(s) pré-corrigée(s) sur " + (res.eligible || 0) +
                    (errs ? " · " + errs + " lot(s) en erreur" : "") + ".";
                  if (evalId !== self.evalId) {
                    return;
                  }
                  self.overviewStale = true;
                  self.loadQuestions();
                  if (self.activeQid) {
                    self.loadMosaic(true);
                  }
                },
                error: function (message) {
                  self.aiBusy = false;
                  self.aiMessage = message;
                },
              });
            })
            .catch(function (err) {
              self.aiBusy = false;
              self.aiMessage = err && err.message ? err.message : "Échec du lancement de la pré-correction IA.";
              if (err && err.status === 409) {
                self.loadOverview();
              }
            });
        },

        /* ------------------------------------------------ PDF des copies annotées fusionnées */
        get pdfBtnLabel() {
          return this.pdfBusy ? "📑 Génération…" : "📑 PDF copies annotées";
        },
        onPdfRegenerateChange: function (event) {
          this.pdfRegenerate = Boolean(event.target.checked);
        },
        mergePdf: function () {
          var self = this;
          if (!this.evalId || this.pdfBusy) {
            return;
          }
          var evalId = this.evalId;
          this.pdfBusy = true;
          this.pdfReady = false;
          this.pdfPct = 2;
          this.pdfMessage = "Fusion des copies annotées…";
          postJson(this._evalUrl() + "/copies/fusionner-pdf", { regenerate: this.pdfRegenerate })
            .then(function (data) {
              var url = (data && data.download_url) || self._evalUrl() + "/copies/fusionnees.pdf";
              followJob(data.job_id, {
                progress: function (d) {
                  self.pdfPct = d.pct || self.pdfPct;
                  if (d.message) {
                    self.pdfMessage = d.message;
                  }
                },
                done: function (res) {
                  self.pdfBusy = false;
                  self.pdfPct = 100;
                  if (evalId !== self.evalId) {
                    return;
                  }
                  self.pdfUrl = url + "?v=" + Date.now();
                  self.pdfReady = true;
                  self.pdfMessage =
                    "PDF prêt : " + (res.copies || 0) + " copie(s), " + (res.pages || 0) + " page(s)" +
                    (res.source === "session" ? " (rendu depuis la session)." : " (copies_corrigees/).");
                  var link = document.createElement("a");
                  link.href = self.pdfUrl;
                  link.download = res.filename || "copies_corrigees_fusionnees.pdf";
                  document.body.appendChild(link);
                  link.click();
                  link.remove();
                },
                error: function (message) {
                  self.pdfBusy = false;
                  self.pdfMessage = message;
                },
              });
            })
            .catch(function (err) {
              self.pdfBusy = false;
              self.pdfMessage = err && err.message ? err.message : "Échec de la génération du PDF.";
            });
        },

        /* ------------------------------------------------ zoom */
        openZoom: function () {
          var item = this.activeItem;
          if (!item) {
            return;
          }
          this.zoomComment = item.comment;
          this.zoomOpen = true;
        },
        openZoomFromEvent: function (event) {
          var index = parseInt(dataOf(event, "index"), 10);
          if (!isNaN(index)) {
            this.activeIndex = index;
          }
          this.openZoom();
        },
        closeZoom: function () {
          this.zoomOpen = false;
          this._scrollToActive();
        },
        get zoomTitle() {
          var item = this.activeItem;
          return item ? item.label + " — " + this.mosaicLabel : "";
        },
        get zoomSrc() {
          var item = this.activeItem;
          return item && item.hasCrop ? item.src : "";
        },
        get zoomHasCrop() {
          return Boolean(this.activeItem && this.activeItem.hasCrop);
        },
        get zoomNoCrop() {
          return !this.zoomHasCrop;
        },
        get zoomAi() {
          return this.activeItem ? this.activeItem.ai : "";
        },
        get zoomAiHtml() {
          return this.activeItem ? this.activeItem.aiHtml : "";
        },
        get zoomHasAi() {
          return this.zoomAi !== "";
        },
        get zoomBadgeCls() {
          return this.activeItem ? this.activeItem.badgeCls : "";
        },
        get zoomBadgeText() {
          return this.activeItem ? this.activeItem.badgeText : "";
        },

        /* ------------------------------------------------ clavier */
        onKey: function (event) {
          if (this.copyViewerOpen) {
            this._onViewerKey(event);
            return;
          }
          if (!this.isMosaic || !this.mosaic || event.ctrlKey || event.metaKey || event.altKey) {
            return;
          }
          var key = event.key;
          if (isTyping(event.target)) {
            if (key === "Escape" && this.zoomOpen) {
              event.preventDefault();
              this.closeZoom();
            }
            return;
          }
          var handled = true;
          if (key === "j" || key === "ArrowDown") {
            this._move(1);
          } else if (key === "k" || key === "ArrowUp") {
            this._move(-1);
          } else if (key === "1") {
            this.gradeActive(FACTORS.full);
          } else if (key === "2") {
            this.gradeActive(FACTORS.half);
          } else if (key === "3") {
            this.gradeActive(FACTORS.zero);
          } else if (key === " " || key === "Spacebar") {
            if (this.zoomOpen) {
              this.closeZoom();
            } else {
              this.openZoom();
            }
          } else if (key === "Escape") {
            if (this.zoomOpen) {
              this.closeZoom();
            } else {
              this.clearSelection();
            }
          } else {
            handled = false;
          }
          if (handled) {
            event.preventDefault();
          }
        },

        /* ------------------------------------------------ export Pronote */
        get pronoteLabel() {
          if (this.pronoteState === "loading") {
            return "📋 Copie…";
          }
          return this.pronoteState === "copied" ? "✓ Copié !" : "📋 Copier Pronote";
        },
        get pronoteBtnClass() {
          return this.pronoteState === "copied" ? "btn--copied" : "";
        },
        closePronote: function () {
          this.pronotePanel = false;
        },
        _showPronotePanel: function () {
          var self = this;
          this.pronotePanel = true;
          this.$nextTick(function () {
            var area = self.$refs.pronoteArea;
            if (area) {
              area.value = self.pronoteText;
              area.focus();
              area.select();
            }
          });
        },
        copyPronote: function () {
          var self = this;
          if (!this.evalId || this.pronoteState === "loading") {
            return;
          }
          this.pronoteState = "loading";
          send(this._evalUrl() + "/pronote", {}, true)
            .then(function (text) {
              self.pronoteText = text;
              var clipboard = window.navigator.clipboard;
              if (!clipboard || !window.isSecureContext) {
                self.pronoteState = "";
                self._showPronotePanel();
                return null;
              }
              return clipboard.writeText(text).then(
                function () {
                  self.pronoteState = "copied";
                  self.pronotePanel = false;
                  window.clearTimeout(self._pronoteTimer);
                  self._pronoteTimer = window.setTimeout(function () {
                    self.pronoteState = "";
                  }, 2500);
                },
                function () {
                  self.pronoteState = "";
                  self._showPronotePanel();
                }
              );
            })
            .catch(function (err) {
              self.pronoteState = "";
              self._setError(err);
            });
        },
      };
    });
  });
})();
