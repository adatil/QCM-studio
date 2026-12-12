/*
 * AMC Studio — comportement de l'interface (compatible @alpinejs/csp).
 *
 * Contraintes CSP : aucune évaluation dynamique de code. Les directives des templates ne
 * référencent que des propriétés, des getters ou des méthodes (sans arguments) déclarés ici.
 * Les méthodes appelées depuis @click/@keydown reçoivent l'événement en premier argument.
 *
 * Ce fichier est chargé de manière synchrone dans <head> (avant Alpine, chargé en defer)
 * pour appliquer le thème et la densité sans flash, et enregistrer les composants
 * avant le démarrage d'Alpine.
 */
(function () {
  "use strict";

  var THEME_KEY = "amc.theme";
  var DENSITY_KEY = "amc.density";
  var TERMINAL = { done: true, error: true, cancelled: true };
  var STATUS_LABELS = {
    pending: "En attente",
    running: "En cours",
    done: "Terminé",
    error: "Erreur",
    cancelled: "Annulé",
  };
  var PRIVACY_LABELS = {
    local: "100 % local",
    "local-verrouille": "Local verrouillé",
    distant: "Appels distants",
  };

  function readPref(key, allowed, fallback) {
    try {
      var value = window.localStorage.getItem(key);
      return allowed.indexOf(value) >= 0 ? value : fallback;
    } catch (err) {
      return fallback;
    }
  }

  function writePref(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (err) {
      /* stockage indisponible (navigation privée) : on ignore */
    }
  }

  function systemTheme() {
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  var root = document.documentElement;
  // Les préférences enregistrées côté serveur (config.json, rendues dans <html>) font foi : elles
  // survivent au port aléatoire (--port 0), qui change l'origine et donc le localStorage.
  // Sans rendu serveur, repli historique sur localStorage puis sur le thème système.
  var SERVER_PREFS = root.getAttribute("data-ui-server") === "1";
  if (!SERVER_PREFS) {
    root.setAttribute("data-theme", readPref(THEME_KEY, ["light", "dark"], systemTheme()));
    root.setAttribute("data-density", readPref(DENSITY_KEY, ["compact", "confort"], "confort"));
  }
  var CONFIG_URL = "/api/parametres/configuration";

  function saveServerPrefs(patch) {
    // Synchronisation silencieuse : un échec (session expirée…) ne bloque jamais l'interface.
    try {
      return window
        .fetch(CONFIG_URL, {
          method: "POST",
          credentials: "same-origin",
          headers: { Accept: "application/json", "Content-Type": "application/json" },
          body: JSON.stringify(patch),
        })
        .then(function (resp) {
          return resp.ok;
        })
        .catch(function () {
          return false;
        });
    } catch (err) {
      return Promise.resolve(false);
    }
  }

  function jsonFetch(url, options) {
    var opts = options || {};
    opts.credentials = "same-origin";
    opts.headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    return window.fetch(url, opts).then(function (resp) {
      if (!resp.ok) {
        throw new Error("HTTP " + resp.status);
      }
      return resp.json();
    });
  }

  function formatTime(ts) {
    try {
      return new Date(ts * 1000).toLocaleTimeString("fr-FR");
    } catch (err) {
      return "";
    }
  }

  document.addEventListener("alpine:init", function () {
    var Alpine = window.Alpine;

    Alpine.store("ui", {
      theme: root.getAttribute("data-theme"),
      density: root.getAttribute("data-density"),
      setTheme: function (value) {
        this.theme = value === "dark" ? "dark" : "light";
        root.setAttribute("data-theme", this.theme);
        writePref(THEME_KEY, this.theme);
        saveServerPrefs({ theme: this.theme });
      },
      setDensity: function (value) {
        this.density = value === "compact" ? "compact" : "confort";
        root.setAttribute("data-density", this.density);
        writePref(DENSITY_KEY, this.density);
        saveServerPrefs({ density: this.density === "compact" ? "compact" : "comfortable" });
      },
    });

    // Bannière de premier démarrage : « Masquer » enregistre ui.first_run_done côté serveur.
    Alpine.data("firstRunBanner", function () {
      return {
        visible: true,
        busy: false,
        dismiss: function () {
          var self = this;
          this.busy = true;
          this.visible = false;
          saveServerPrefs({ first_run_done: true }).then(function () {
            self.busy = false;
          });
        },
      };
    });

    Alpine.data("amcApp", function () {
      return {
        /* ---------------------------------------------------------- état */
        privacyOpen: false,
        privacy: null,
        privacyError: "",
        paletteOpen: false,
        query: "",
        activeIndex: 0,
        jobs: [],
        _sources: {},

        init: function () {
          var self = this;
          document.addEventListener("keydown", function (event) {
            self.onGlobalKey(event);
          });
          document.addEventListener("amc:job", function (event) {
            var detail = event.detail || {};
            if (detail.id) {
              self.trackJob(detail.id, detail.label || "");
            }
          });
          this.refreshPrivacy();
          this.restoreJobs();
        },

        /* ---------------------------------------------------- thème/densité */
        get isDark() {
          return Alpine.store("ui").theme === "dark";
        },
        get themeIcon() {
          return this.isDark ? "☀" : "☾";
        },
        get themeLabel() {
          return this.isDark ? "Passer en thème clair" : "Passer en thème sombre";
        },
        get densityIcon() {
          return Alpine.store("ui").density === "compact" ? "☰" : "≡";
        },
        get densityLabel() {
          return Alpine.store("ui").density === "compact" ? "Densité confort" : "Densité compacte";
        },
        toggleTheme: function () {
          Alpine.store("ui").setTheme(this.isDark ? "light" : "dark");
        },
        toggleDensity: function () {
          var store = Alpine.store("ui");
          store.setDensity(store.density === "compact" ? "confort" : "compact");
        },

        /* ------------------------------------------------------------ RGPD */
        refreshPrivacy: function () {
          var self = this;
          return jsonFetch("/api/confidentialite/etat")
            .then(function (data) {
              self.privacy = data;
              self.privacyError = "";
            })
            .catch(function () {
              self.privacyError = "État de confidentialité indisponible.";
            });
        },
        openPrivacy: function () {
          this.paletteOpen = false;
          this.privacyOpen = true;
          this.refreshPrivacy();
        },
        closePrivacy: function () {
          this.privacyOpen = false;
        },
        togglePrivacy: function () {
          if (this.privacyOpen) {
            this.closePrivacy();
          } else {
            this.openPrivacy();
          }
        },
        cutRemote: function () {
          var self = this;
          return jsonFetch("/api/confidentialite/couper-distant", { method: "POST" })
            .then(function (data) {
              self.privacy = data;
            })
            .catch(function () {
              self.privacyError = "Impossible d'activer le verrou local.";
            });
        },
        get privacyState() {
          return this.privacy ? this.privacy.etat : "local";
        },
        get privacyLabel() {
          return PRIVACY_LABELS[this.privacyState] || "100 % local";
        },
        get privacyBadgeClass() {
          if (this.privacyState === "local-verrouille") {
            return "rgpd-badge--locked";
          }
          return this.privacyState === "distant" ? "rgpd-badge--cloud" : "rgpd-badge--local";
        },
        get remoteAllowed() {
          return !this.privacy || this.privacy.distant_autorise;
        },
        get remoteLocked() {
          return !this.remoteAllowed;
        },
        get providers() {
          var list = [];
          var raw = (this.privacy && this.privacy.fournisseurs) || {};
          var names = { ollama: "Ollama (local)", albert: "Albert (État)", claude: "Claude (cloud)", agy: "agy (cloud)" };
          Object.keys(raw).forEach(function (key) {
            var p = raw[key];
            list.push({
              key: key,
              name: names[key] || key,
              statusLabel: p.disponible ? "Disponible" : "Absent",
              cls: p.disponible ? "badge badge--ok" : "badge badge--empty",
            });
          });
          return list;
        },
        get journal() {
          var entries = (this.privacy && this.privacy.journal) || [];
          return entries
            .slice()
            .reverse()
            .map(function (e, i) {
              return { key: i, text: formatTime(e.ts) + " — " + e.fournisseur + (e.usage ? " · " + e.usage : "") };
            });
        },
        get journalEmpty() {
          return this.journal.length === 0;
        },

        /* --------------------------------------------- palette Ctrl+K */
        get commands() {
          var self = this;
          return [
            { id: "nav-conception", icon: "✎", label: "Aller à Conception", hint: "Page", run: function () { self.go("/conception"); } },
            { id: "nav-banque", icon: "▤", label: "Aller à Banque", hint: "Page", run: function () { self.go("/banque"); } },
            { id: "nav-correction", icon: "✓", label: "Aller à Correction", hint: "Page", run: function () { self.go("/correction"); } },
            { id: "nav-suivi", icon: "◐", label: "Aller à Suivi", hint: "Page", run: function () { self.go("/suivi"); } },
            { id: "nav-classes", icon: "👥", label: "Aller à Classes", hint: "Page", run: function () { self.go("/classes"); } },
            { id: "nav-parametres", icon: "⚙", label: "Aller à Paramètres", hint: "Page", run: function () { self.go("/parametres"); } },
            { id: "theme", icon: "☾", label: "Basculer thème clair / sombre", hint: "Affichage", run: function () { self.toggleTheme(); } },
            { id: "density", icon: "≡", label: "Basculer densité compacte / confort", hint: "Affichage", run: function () { self.toggleDensity(); } },
            { id: "privacy", icon: "⛨", label: "Ouvrir le panneau de confidentialité", hint: "RGPD", run: function () { self.openPrivacy(); } },
            { id: "cut-remote", icon: "⏻", label: "Couper tous les appels distants", hint: "RGPD", run: function () { self.cutRemote(); self.openPrivacy(); } },
          ];
        },
        get filteredCommands() {
          var q = (this.query || "").trim().toLowerCase();
          var active = this.activeIndex;
          return this.commands
            .filter(function (cmd) {
              return !q || cmd.label.toLowerCase().indexOf(q) >= 0 || cmd.hint.toLowerCase().indexOf(q) >= 0;
            })
            .map(function (cmd, index) {
              cmd.index = index;
              cmd.cls = index === active ? "palette__item palette__item--active" : "palette__item";
              return cmd;
            });
        },
        get paletteEmpty() {
          return this.filteredCommands.length === 0;
        },
        go: function (url) {
          window.location.assign(url);
        },
        openPalette: function () {
          var self = this;
          this.privacyOpen = false;
          this.query = "";
          this.activeIndex = 0;
          this.paletteOpen = true;
          this.$nextTick(function () {
            if (self.$refs.paletteInput) {
              self.$refs.paletteInput.focus();
            }
          });
        },
        closePalette: function () {
          this.paletteOpen = false;
        },
        onQueryInput: function () {
          this.activeIndex = 0;
        },
        runCommand: function (index) {
          var cmd = this.filteredCommands[index];
          if (!cmd) {
            return;
          }
          this.paletteOpen = false;
          cmd.run();
        },
        runFromEvent: function (event) {
          var target = event && event.currentTarget;
          var index = target ? parseInt(target.getAttribute("data-index"), 10) : NaN;
          if (!isNaN(index)) {
            this.runCommand(index);
          }
        },
        onPaletteKey: function (event) {
          var count = this.filteredCommands.length;
          if (event.key === "ArrowDown") {
            event.preventDefault();
            this.activeIndex = count ? (this.activeIndex + 1) % count : 0;
          } else if (event.key === "ArrowUp") {
            event.preventDefault();
            this.activeIndex = count ? (this.activeIndex - 1 + count) % count : 0;
          } else if (event.key === "Enter") {
            event.preventDefault();
            this.runCommand(this.activeIndex);
          } else if (event.key === "Escape") {
            event.preventDefault();
            this.closePalette();
          }
        },
        onGlobalKey: function (event) {
          var key = (event.key || "").toLowerCase();
          if ((event.ctrlKey || event.metaKey) && key === "k") {
            event.preventDefault();
            if (this.paletteOpen) {
              this.closePalette();
            } else {
              this.openPalette();
            }
          } else if (key === "escape") {
            this.paletteOpen = false;
            this.privacyOpen = false;
          }
        },
        closeOverlays: function () {
          this.paletteOpen = false;
          this.privacyOpen = false;
        },
        get overlayOpen() {
          return this.paletteOpen || this.privacyOpen;
        },

        /* --------------------------------------------- tâches (SSE) */
        get jobList() {
          return this.jobs.map(function (job) {
            var status = job.status || "pending";
            return {
              id: job.id,
              label: job.label,
              message: job.message,
              pct: job.pct || 0,
              statusLabel: STATUS_LABELS[status] || status,
              cls: "toast toast--" + status,
              running: !TERMINAL[status],
            };
          });
        },
        get hasJobs() {
          return this.jobs.length > 0;
        },
        _findJob: function (id) {
          for (var i = 0; i < this.jobs.length; i += 1) {
            if (this.jobs[i].id === id) {
              return this.jobs[i];
            }
          }
          return null;
        },
        restoreJobs: function () {
          var self = this;
          jsonFetch("/api/jobs?limit=10")
            .then(function (data) {
              (data.jobs || []).forEach(function (job) {
                if (!TERMINAL[job.status]) {
                  self.trackJob(job.id, job.label);
                }
              });
            })
            .catch(function () {
              /* pas de tâche à restaurer */
            });
        },
        trackJob: function (id, label) {
          var self = this;
          if (this._sources[id]) {
            return;
          }
          if (!this._findJob(id)) {
            this.jobs.push({ id: id, label: label || "Tâche", status: "pending", pct: 0, message: "" });
          }
          var source = new window.EventSource("/api/jobs/" + encodeURIComponent(id) + "/events");
          this._sources[id] = source;

          function handle(event) {
            var data = {};
            try {
              data = JSON.parse(event.data || "{}");
            } catch (err) {
              data = {};
            }
            var job = self._findJob(id);
            if (!job) {
              return;
            }
            if (data.label) {
              job.label = data.label;
            }
            if (event.type === "progress") {
              job.pct = data.pct || 0;
              job.message = data.message || job.message;
            } else if (event.type === "log") {
              job.message = data.line || job.message;
            } else if (data.status) {
              job.status = data.status;
            }
            if (event.type === "error") {
              job.message = data.error || "Erreur";
            }
            if (TERMINAL[event.type]) {
              if (event.type === "done") {
                job.pct = 100;
                job.message = job.message || "Terminé";
              }
              source.close();
              delete self._sources[id];
              window.setTimeout(function () {
                self.dismissJobById(id);
              }, event.type === "done" ? 6000 : 15000);
            }
          }

          ["status", "progress", "log", "done", "error", "cancelled"].forEach(function (type) {
            source.addEventListener(type, handle);
          });
        },
        dismissJobById: function (id) {
          var source = this._sources[id];
          if (source) {
            source.close();
            delete this._sources[id];
          }
          this.jobs = this.jobs.filter(function (job) {
            return job.id !== id;
          });
        },
        _idFromEvent: function (event) {
          var target = event && event.currentTarget;
          return target ? target.getAttribute("data-id") : null;
        },
        dismissJob: function (event) {
          var id = this._idFromEvent(event);
          if (id) {
            this.dismissJobById(id);
          }
        },
        cancelJob: function (event) {
          var id = this._idFromEvent(event);
          if (id) {
            jsonFetch("/api/jobs/" + encodeURIComponent(id), { method: "DELETE" }).catch(function () {
              /* la tâche s'est peut-être déjà terminée */
            });
          }
        },
      };
    });

    /* ================================================================ Conception */
    var ZOOMS = [50, 75, 100, 125, 150, 200];
    var COMPILE_LABEL = "Aperçu PDF";
    var LOUPE_LABEL = "Loupe question";
    var EMPTY_MESSAGES = {
      subject: "Aucun aperçu : sélectionnez des questions puis compilez.",
      loupe: "Cliquez sur 🔎 à côté d'une question pour l'afficher seule, en un instant.",
    };

    function closestEl(target, selector) {
      return target && target.closest ? target.closest(selector) : null;
    }

    function emptyView() {
      return { preview: null, page: 1, busy: false, pct: 0, message: "", jobId: "", token: 0 };
    }

    function postJson(url, payload) {
      return window
        .fetch(url, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify(payload),
        })
        .then(function (resp) {
          return resp.json().then(function (data) {
            if (!resp.ok) {
              var detail = data && data.detail;
              throw new Error(typeof detail === "string" ? detail : "Requête refusée (HTTP " + resp.status + ")");
            }
            return { status: resp.status, data: data };
          });
        });
    }

    Alpine.data("conception", function () {
      /* Flux SSE hors de l'état réactif : un par vue (sujet complet / loupe). */
      var sources = { subject: null, loupe: null };

      return {
        basket: [],
        activeKey: "",
        activeId: "",
        activeTheme: "",
        activeQid: "",
        activeText: "",
        view: "subject",
        subject: emptyView(),
        loupe: emptyView(),
        loupeName: "",
        zoomIndex: 2,
        genBusy: false,
        genPct: 0,
        genMessage: "",
        genEvalId: "",
        genHasSubject: false,
        genHasCorrige: false,
        drawBusy: false,
        drawMessage: "",
        aiOpen: false,
        aiBusy: false,
        aiPct: 0,
        aiMessage: "",
        aiCards: [],
        aiLevel: "",
        aiSubject: "",
        detBusy: false,
        detPct: 0,
        detMessage: "",
        detEvalId: "",
        detHasPdf: false,
        detHasTex: false,
        twoVerEnabled: false,
        askedByQid: {},
        askedCount: 0,
        hideAsked: false,
        activeDynamic: false,
        levelsStatus: "",

        init: function () {
          var self = this;
          document.addEventListener("htmx:afterSwap", function () {
            self.syncChecks();
          });
          this.$nextTick(function () {
            self.detailedLoad();
            self.loadAskedForClass();
          });
        },
        noop: function () {},
        get hasAskedInfo() {
          return this.askedCount > 0;
        },
        get canEditActiveLevels() {
          return Boolean(this.activeKey) && !this.activeDynamic;
        },
        onGenClassChange: function () {
          this.loadAskedForClass();
        },
        onHideAskedChange: function () {
          this.hideAsked = this._checked("hideAskedCheck");
          this.syncChecks();
        },
        loadAskedForClass: function () {
          var self = this;
          var classe = (this.$refs.genClass && this.$refs.genClass.value) || "";
          if (!classe) {
            this.askedByQid = {};
            this.askedCount = 0;
            this.syncChecks();
            return;
          }
          window
            .fetch("/api/suivi/classes/" + encodeURIComponent(classe) + "/questions", {
              credentials: "same-origin",
              headers: { Accept: "application/json" },
            })
            .then(function (resp) {
              if (!resp.ok) {
                return { questions: [] };
              }
              return resp.json();
            })
            .then(function (data) {
              var map = {};
              var list = (data && data.questions) || [];
              list.forEach(function (q) {
                map[q.qid] = q;
                (q.variants || []).forEach(function (v) {
                  map[v] = q;
                });
              });
              self.askedByQid = map;
              self.askedCount = list.length;
              self.syncChecks();
            })
            .catch(function () {
              self.askedByQid = {};
              self.askedCount = 0;
              self.syncChecks();
            });
        },

        /* ------------------------------------------------ panier */
        get basketCount() {
          return this.basket.length;
        },
        get basketEmpty() {
          return this.basket.length === 0;
        },
        get canSplitAb() {
          return this.twoVerEnabled && this.basket.length >= 2;
        },
        onTwoVerChange: function () {
          this.twoVerEnabled = this._checked("genTwoVer");
        },
        cycleAbTarget: function (event) {
          var key = this._keyFromEvent(event);
          var idx = this._indexOf(key);
          if (idx < 0) {
            return;
          }
          var order = ["AB", "A", "B"];
          var cur = this.basket[idx].ab || "AB";
          this.basket[idx].ab = order[(order.indexOf(cur) + 1) % order.length];
        },
        splitAbEvenly: function () {
          for (var i = 0; i < this.basket.length; i += 1) {
            this.basket[i].ab = i % 2 === 0 ? "A" : "B";
          }
        },
        get basketList() {
          var active = this.activeKey;
          return this.basket.map(function (item) {
            var ab = item.ab || "AB";
            return {
              key: item.key,
              id: item.theme + " / " + item.id,
              preview: item.preview,
              abLabel: ab === "AB" ? "A+B" : ab,
              cls: item.key === active ? "basket__item basket__item--active" : "basket__item",
            };
          });
        },
        _indexOf: function (key) {
          for (var i = 0; i < this.basket.length; i += 1) {
            if (this.basket[i].key === key) {
              return i;
            }
          }
          return -1;
        },
        _itemFromRow: function (row) {
          var text = row.querySelector(".question-item__text");
          var latex = row.querySelector(".question-item__latex");
          var rawLevels = row.getAttribute("data-levels") || "";
          return {
            key: row.getAttribute("data-key") || "",
            theme: row.getAttribute("data-theme") || "",
            id: row.getAttribute("data-qid") || "",
            preview: text ? text.textContent : "",
            latex: latex ? latex.textContent : "",
            dynamic: row.getAttribute("data-dynamic") === "1",
            levels: rawLevels ? rawLevels.split(",").filter(Boolean) : [],
          };
        },
        _setBasketState: function (row, checked) {
          var item = this._itemFromRow(row);
          var index = this._indexOf(item.key);
          if (checked && index < 0) {
            this.basket.push(item);
          } else if (!checked && index >= 0) {
            this.basket.splice(index, 1);
          }
        },
        _syncLevelChecks: function (levels) {
          var set = {};
          (levels || []).forEach(function (lv) {
            set[String(lv).toLowerCase()] = true;
          });
          if (this.$refs.lvlCheck2nde) {
            this.$refs.lvlCheck2nde.checked = Boolean(set["2nde"]);
          }
          if (this.$refs.lvlCheck1ere) {
            this.$refs.lvlCheck1ere.checked = Boolean(set["1ere"] || set["1ère"]);
          }
          if (this.$refs.lvlCheckTerm) {
            this.$refs.lvlCheckTerm.checked = Boolean(set["terminale"]);
          }
        },
        _setActive: function (item) {
          this.activeKey = item.key;
          this.activeId = item.theme + " / " + item.id;
          this.activeTheme = item.theme;
          this.activeQid = item.id;
          this.activeText = item.latex;
          this.activeDynamic = Boolean(item.dynamic);
          this.levelsStatus = "";
          var levels = item.levels;
          if (!levels) {
            var row = document.querySelector('#questions-list .question-item[data-key="' + CSS.escape(item.key) + '"]');
            var raw = row ? row.getAttribute("data-levels") || "" : "";
            levels = raw ? raw.split(",").filter(Boolean) : [];
          }
          this._syncLevelChecks(levels);
        },
        onActiveLevelChange: function () {
          var self = this;
          if (!this.activeQid || !this.activeTheme || this.activeDynamic) {
            return;
          }
          var selected = [];
          if (this.$refs.lvlCheck2nde && this.$refs.lvlCheck2nde.checked) {
            selected.push("2nde");
          }
          if (this.$refs.lvlCheck1ere && this.$refs.lvlCheck1ere.checked) {
            selected.push("1ere");
          }
          if (this.$refs.lvlCheckTerm && this.$refs.lvlCheckTerm.checked) {
            selected.push("Terminale");
          }
          if (!selected.length) {
            this.levelsStatus = "Au moins un niveau requis.";
            return;
          }
          this.levelsStatus = "Enregistrement…";
          window
            .fetch("/api/conception/question/niveaux", {
              method: "PATCH",
              credentials: "same-origin",
              headers: { Accept: "application/json", "Content-Type": "application/json" },
              body: JSON.stringify({
                level: this._formValue("level", ""),
                subject: this._formValue("subject", ""),
                theme: this.activeTheme,
                qid: this.activeQid,
                levels: selected,
              }),
            })
            .then(function (resp) {
              return resp.json().then(function (data) {
                if (!resp.ok) {
                  var detail = data && data.detail;
                  throw new Error(typeof detail === "string" ? detail : "HTTP " + resp.status);
                }
                return data;
              });
            })
            .then(function (res) {
              self.activeText = res.latex || self.activeText;
              self._syncLevelChecks(res.levels);
              self.levelsStatus = "✓ Enregistré";
              var row = document.querySelector('#questions-list .question-item[data-key="' + CSS.escape(self.activeKey) + '"]');
              if (row) {
                row.setAttribute("data-levels", (res.levels || []).join(","));
                var latexEl = row.querySelector(".question-item__latex");
                if (latexEl && res.latex) {
                  latexEl.textContent = res.latex;
                }
                var idEl = row.querySelector(".question-item__id");
                if (idEl) {
                  var lvlBadge = idEl.querySelector(".question-item__levels");
                  if (!lvlBadge) {
                    lvlBadge = document.createElement("span");
                    lvlBadge.className = "badge question-item__levels";
                    idEl.appendChild(lvlBadge);
                  }
                  lvlBadge.textContent = (res.levels || []).join(" · ");
                  lvlBadge.title = "Niveaux ciblés (tag « % niveaux: ») : " + (res.levels || []).join(", ");
                }
              }
            })
            .catch(function (err) {
              self.levelsStatus = err && err.message ? err.message : "Erreur d'enregistrement.";
            });
        },
        syncChecks: function () {
          var self = this;
          var rows = document.querySelectorAll("#questions-list .question-item");
          Array.prototype.forEach.call(rows, function (row) {
            var box = row.querySelector(".question-item__check");
            var key = row.getAttribute("data-key");
            var qid = row.getAttribute("data-qid") || "";
            if (box) {
              box.checked = self._indexOf(key) >= 0;
            }
            row.classList.toggle("question-item--active", key === self.activeKey);
            var info = self.askedByQid[qid] || null;
            row.classList.toggle("question-item--asked", Boolean(info));
            row.classList.toggle("question-item--hidden", Boolean(info && self.hideAsked));
            var idEl = row.querySelector(".question-item__id");
            if (idEl) {
              var badge = idEl.querySelector(".question-item__asked");
              if (info) {
                if (!badge) {
                  badge = document.createElement("span");
                  badge.className = "badge question-item__asked";
                  idEl.appendChild(badge);
                }
                var datePart = info.last_date ? " (" + info.last_date.slice(5) + ")" : "";
                badge.textContent = "Posée " + (info.eval_count || 1) + "×" + datePart;
                var lines = (info.evaluations || []).map(function (ev) {
                  return "• " + (ev.date ? ev.date + " · " : "") + ev.name;
                });
                if (info.rate !== null && info.rate !== undefined) {
                  lines.push("Réussite : " + Math.round(info.rate) + " %");
                }
                badge.title = "Déjà posée à cette classe :\n" + lines.join("\n");
              } else if (badge) {
                badge.remove();
              }
            }
          });
        },
        onListClick: function (event) {
          var loupeButton = closestEl(event.target, ".question-item__loupe");
          var button = loupeButton || closestEl(event.target, ".question-item__open");
          var row = closestEl(button, ".question-item");
          if (!row) {
            return;
          }
          var item = this._itemFromRow(row);
          this._setActive(item);
          this.syncChecks();
          if (loupeButton || this._checked("loupeAuto") || this.view === "loupe") {
            this.openLoupe(item);
          }
        },
        onListChange: function (event) {
          var target = event.target;
          if (!target || !target.classList || !target.classList.contains("question-item__check")) {
            return;
          }
          var row = closestEl(target, ".question-item");
          if (row) {
            this._setBasketState(row, target.checked);
          }
        },
        onListDblClick: function (event) {
          if (closestEl(event.target, ".question-item__loupe")) {
            return; /* double-clic sur la loupe : ne pas (dé)cocher la question */
          }
          var row = closestEl(event.target, ".question-item");
          var box = row ? row.querySelector(".question-item__check") : null;
          if (box && !box.disabled) {
            box.checked = !box.checked;
            this._setBasketState(row, box.checked);
          }
        },
        onFormChange: function (event) {
          var name = event && event.target ? event.target.name : "";
          if (name === "level" || name === "subject") {
            this.clearBasket();
          }
        },
        _keyFromEvent: function (event) {
          var target = event && event.currentTarget;
          return target ? target.getAttribute("data-key") : null;
        },
        showFromBasket: function (event) {
          var index = this._indexOf(this._keyFromEvent(event));
          if (index >= 0) {
            this._setActive(this.basket[index]);
            this.syncChecks();
            if (this._checked("loupeAuto")) {
              this.openLoupe(this.basket[index]);
            }
          }
        },
        _move: function (event, delta) {
          var index = this._indexOf(this._keyFromEvent(event));
          var target = index + delta;
          if (index < 0 || target < 0 || target >= this.basket.length) {
            return;
          }
          var item = this.basket.splice(index, 1)[0];
          this.basket.splice(target, 0, item);
        },
        moveUp: function (event) {
          this._move(event, -1);
        },
        moveDown: function (event) {
          this._move(event, 1);
        },
        removeFromBasket: function (event) {
          var index = this._indexOf(this._keyFromEvent(event));
          if (index >= 0) {
            this.basket.splice(index, 1);
            this.syncChecks();
          }
        },
        clearBasket: function () {
          this.basket = [];
          this.activeKey = "";
          this.activeId = "";
          this.activeTheme = "";
          this.activeQid = "";
          this.activeText = "";
          this.syncChecks();
        },
        get hasActive() {
          return this.activeKey !== "";
        },
        get noActive() {
          return this.activeKey === "";
        },
        get activeLatex() {
          return this.activeText;
        },
        get activeTitle() {
          return this.activeId ? "· " + this.activeId : "";
        },

        /* ------------------------------------------------ compilation */
        get compiling() {
          return this.subject.busy;
        },
        get compileDisabled() {
          return this.subject.busy || this.basket.length === 0;
        },
        get compileLabel() {
          return this.subject.busy ? "Compilation…" : "Compiler l'aperçu";
        },
        _formValue: function (name, fallback) {
          var form = this.$refs.form;
          var field = form && form.elements ? form.elements.namedItem(name) : null;
          return field && field.value ? field.value : fallback;
        },
        _checked: function (ref) {
          var el = this.$refs[ref];
          return Boolean(el && el.checked);
        },
        compile: function () {
          var self = this;
          if (this.compileDisabled) {
            return;
          }
          var payload = {
            level: this._formValue("level", ""),
            subject: this._formValue("subject", ""),
            answer_format: this._formValue("answer_format", "qcm"),
            columns: this._checked("twoColumns") ? 2 : 1,
            show_themes: this._checked("showThemes"),
            is_solution: this._checked("solution"),
            questions: this.basket.map(function (item) {
              return { theme: item.theme, id: item.id };
            }),
          };
          var view = this.subject;
          view.token += 1;
          view.busy = true;
          view.pct = 0;
          view.message = "Envoi de la sélection…";
          this.view = "subject";
          var token = view.token;
          postJson("/api/conception/compiler", payload)
            .then(function (res) {
              if (self.subject.token !== token) {
                return;
              }
              self.subject.jobId = res.data.job_id;
              document.dispatchEvent(
                new window.CustomEvent("amc:job", { detail: { id: res.data.job_id, label: COMPILE_LABEL } })
              );
              self._listen("subject", res.data.job_id);
            })
            .catch(function (err) {
              if (self.subject.token === token) {
                self.subject.busy = false;
                self.subject.message = err && err.message ? err.message : "Échec de l'envoi.";
              }
            });
        },

        /* ------------------------------------------------ loupe (question seule) */
        openLoupe: function (item) {
          var self = this;
          if (!item || !item.theme || !item.id) {
            return;
          }
          if (sources.loupe) {
            sources.loupe.close();
            sources.loupe = null;
          }
          var view = this.loupe;
          view.token += 1;
          var token = view.token;
          view.preview = null;
          view.page = 1;
          view.busy = true;
          view.pct = 0;
          view.message = "Recherche de l'aperçu de " + item.id + "…";
          this.view = "loupe";
          this.loupeName = item.theme + " / " + item.id;
          var payload = {
            level: this._formValue("level", ""),
            subject: this._formValue("subject", ""),
            theme: item.theme,
            id: item.id,
            answer_format: this._formValue("answer_format", "qcm"),
            is_solution: this._checked("solution"),
          };
          postJson("/api/conception/loupe", payload)
            .then(function (res) {
              var current = self.loupe;
              if (current.token !== token) {
                return; /* une autre question a été demandée entre-temps */
              }
              var data = res.data || {};
              if (data.cached) {
                current.preview = { rev: data.rev, ok: true, page_count: data.page_count, errors: [], log: "" };
                current.page = 1;
                current.busy = false;
                current.pct = 100;
                current.message = "Aperçu instantané (déjà compilé).";
                return;
              }
              current.jobId = data.job_id;
              current.message = "Compilation de " + item.id + "…";
              document.dispatchEvent(
                new window.CustomEvent("amc:job", {
                  detail: { id: data.job_id, label: LOUPE_LABEL + " · " + item.id },
                })
              );
              self._listen("loupe", data.job_id);
            })
            .catch(function (err) {
              if (self.loupe.token === token) {
                self.loupe.busy = false;
                self.loupe.message = err && err.message ? err.message : "Échec de la loupe.";
              }
            });
        },
        loupeActive: function () {
          if (this.activeQid) {
            this.openLoupe({ theme: this.activeTheme, id: this.activeQid });
          }
        },
        showSubject: function () {
          this.view = "subject";
        },
        showLoupe: function () {
          this.view = "loupe";
        },

        /* ------------------------------------------------ suivi SSE (par vue) */
        _listen: function (kind, id) {
          var self = this;
          if (sources[kind]) {
            sources[kind].close();
          }
          var source = new window.EventSource("/api/jobs/" + encodeURIComponent(id) + "/events");
          var token = this[kind].token;
          sources[kind] = source;

          function parse(event) {
            try {
              return JSON.parse(event.data || "{}");
            } catch (err) {
              return {};
            }
          }
          function isCurrent() {
            return sources[kind] === source && self[kind].token === token;
          }
          function finish() {
            source.close();
            if (!isCurrent()) {
              return false;
            }
            sources[kind] = null;
            self[kind].busy = false;
            return true;
          }

          source.addEventListener("progress", function (event) {
            if (!isCurrent()) {
              return;
            }
            var data = parse(event);
            self[kind].pct = data.pct || 0;
            if (data.message) {
              self[kind].message = data.message;
            }
          });
          source.addEventListener("done", function (event) {
            var result = parse(event).result || {};
            if (!finish()) {
              return;
            }
            if (result.rev) {
              self.loadPreview(kind, result.rev, token);
            } else {
              self[kind].message = "Compilation interrompue.";
            }
          });
          source.addEventListener("error", function (event) {
            if (!event.data) {
              return; /* coupure réseau : EventSource se reconnecte seul */
            }
            if (finish()) {
              self[kind].message = parse(event).error || "Erreur pendant la compilation.";
            }
          });
          source.addEventListener("cancelled", function () {
            if (finish()) {
              self[kind].message = "Compilation annulée.";
            }
          });
        },
        loadPreview: function (kind, rev, token) {
          var self = this;
          return jsonFetch("/api/conception/apercu/" + encodeURIComponent(rev) + "/meta")
            .then(function (meta) {
              var view = self[kind];
              if (view.token !== token) {
                return;
              }
              view.preview = meta;
              view.page = 1;
              view.message = meta.ok ? "Aperçu prêt : " + meta.page_count + " page(s)." : "La compilation LaTeX a échoué.";
            })
            .catch(function () {
              if (self[kind].token === token) {
                self[kind].message = "Aperçu introuvable.";
              }
            });
        },

        /* ------------------------------------------------ aperçu (vue courante) */
        get current() {
          return this.view === "loupe" ? this.loupe : this.subject;
        },
        get subjectTabClass() {
          return this.view === "subject" ? "seg__btn--active" : "";
        },
        get loupeTabClass() {
          return this.view === "loupe" ? "seg__btn--active" : "";
        },
        get subjectTabSelected() {
          return this.view === "subject" ? "true" : "false";
        },
        get loupeTabSelected() {
          return this.view === "loupe" ? "true" : "false";
        },
        get preview() {
          return this.current.preview;
        },
        get page() {
          return this.current.page;
        },
        get busy() {
          return this.current.busy;
        },
        get progressPct() {
          return this.current.pct;
        },
        get statusMessage() {
          return this.current.message;
        },
        get emptyMessage() {
          return EMPTY_MESSAGES[this.view] || EMPTY_MESSAGES.subject;
        },
        get pageAlt() {
          return this.view === "loupe" ? "Aperçu de la question " + this.loupeName : "Aperçu de la page du sujet";
        },
        get hasErrors() {
          return Boolean(this.preview && !this.preview.ok);
        },
        get errorList() {
          var errors = (this.preview && this.preview.errors) || [];
          return errors.map(function (text, i) {
            return { key: i, text: text };
          });
        },
        get hasLog() {
          return Boolean(this.preview && this.preview.log);
        },
        get previewLog() {
          return (this.preview && this.preview.log) || "";
        },
        get pageCount() {
          return this.preview && this.preview.ok ? this.preview.page_count || 0 : 0;
        },
        get hasPages() {
          return this.pageCount > 0;
        },
        get previewEmpty() {
          return !this.preview && !this.busy;
        },
        get isFirstPage() {
          return this.page <= 1;
        },
        get isLastPage() {
          return this.page >= this.pageCount;
        },
        get pageLabel() {
          return this.page + " / " + this.pageCount;
        },
        get pageSrc() {
          if (!this.hasPages) {
            return "";
          }
          return "/api/conception/apercu/" + encodeURIComponent(this.preview.rev) + "/pages/" + this.page + ".webp";
        },
        prevPage: function () {
          var view = this.current;
          if (view.page > 1) {
            view.page -= 1;
          }
        },
        nextPage: function () {
          var view = this.current;
          if (view.page < this.pageCount) {
            view.page += 1;
          }
        },
        get zoomLabel() {
          return ZOOMS[this.zoomIndex] + " %";
        },
        get zoomClass() {
          return "preview-page-img zoom-" + ZOOMS[this.zoomIndex];
        },
        zoomIn: function () {
          this.zoomIndex = Math.min(this.zoomIndex + 1, ZOOMS.length - 1);
        },
        zoomOut: function () {
          this.zoomIndex = Math.max(this.zoomIndex - 1, 0);
        },

        /* ------------------------------------------------ génération complète */
        get genDisabled() {
          return this.genBusy || this.basket.length === 0;
        },
        get genLabel() {
          return this.genBusy ? "Génération…" : "Générer le sujet PDF";
        },
        get hasGenSubject() {
          return Boolean(this.genEvalId && this.genHasSubject);
        },
        get hasGenCorrige() {
          return Boolean(this.genEvalId && this.genHasCorrige);
        },
        get subjectPdfUrl() {
          return this.genEvalId ? "/api/conception/evaluations/" + encodeURIComponent(this.genEvalId) + "/pdf/sujet" : "#";
        },
        get corrigePdfUrl() {
          return this.genEvalId ? "/api/conception/evaluations/" + encodeURIComponent(this.genEvalId) + "/pdf/corrige" : "#";
        },
        generateEvaluation: function () {
          var self = this;
          if (this.genDisabled) {
            return;
          }
          var classe = (this.$refs.genClass && this.$refs.genClass.value) || "anonyme";
          var anon = this._checked("genAnon") || !(this.$refs.genClass && this.$refs.genClass.value);
          var payload = {
            classe: classe,
            level: this._formValue("level", ""),
            subject: this._formValue("subject", ""),
            questions: this.basket.map(function (it) {
              return { theme: it.theme, id: it.id, ab: it.ab || "AB" };
            }),
            eval_name: (this.$refs.genName && this.$refs.genName.value) || "",
            answer_format: this._formValue("answer_format", "qcm"),
            columns: this._checked("twoColumns") ? 2 : 1,
            paper_format: this._checked("genA5") ? "A5" : "A4",
            two_versions: this._checked("genTwoVer"),
            anonymous_mode: anon,
            shuffle: this._checked("genShuffle"),
            show_themes: this._checked("showThemes"),
          };
          this.genBusy = true;
          this.genPct = 5;
          this.genMessage = "Lancement de la génération…";
          this.genEvalId = "";
          this.genHasSubject = false;
          this.genHasCorrige = false;
          postJson("/api/conception/generer", payload)
            .then(function (res) {
              var jobId = res.data && res.data.job_id;
              var source = new window.EventSource("/api/jobs/" + encodeURIComponent(jobId) + "/events");
              source.addEventListener("progress", function (ev) {
                try {
                  var d = JSON.parse(ev.data || "{}");
                  self.genPct = d.pct || self.genPct;
                  if (d.message) {
                    self.genMessage = d.message;
                  }
                } catch (e) {}
              });
              source.addEventListener("done", function (ev) {
                source.close();
                self.genBusy = false;
                self.genPct = 100;
                var result = {};
                try {
                  result = (JSON.parse(ev.data || "{}").result) || {};
                } catch (e) {}
                if (result.ok) {
                  self.genEvalId = result.eval_id || "";
                  self.genHasSubject = Boolean(result.subject_pdf);
                  self.genHasCorrige = Boolean(result.corrige_pdf);
                  self.genMessage = "Évaluation générée et archivée : " + (result.eval_name || "");
                  self._detailedSelectEval(self.genEvalId, classe + " · " + (result.eval_name || self.genEvalId));
                  if (self.genEvalId && self._checked("detAuto")) {
                    self.generateDetailed();
                  }
                } else {
                  self.genMessage = (result.errors && result.errors[0]) || "Échec de la génération LaTeX.";
                }
              });
              source.addEventListener("error", function (ev) {
                if (!ev.data) {
                  return;
                }
                source.close();
                self.genBusy = false;
                try {
                  self.genMessage = JSON.parse(ev.data).error || "Erreur de génération.";
                } catch (e) {
                  self.genMessage = "Erreur de génération.";
                }
              });
            })
            .catch(function (err) {
              self.genBusy = false;
              self.genMessage = err && err.message ? err.message : "Échec de la génération.";
            });
        },

        /* ------------------------------------------------ corrigé détaillé (IA) pour Pronote */
        get detDisabled() {
          return this.detBusy || !this.detEvalId;
        },
        get detLabel() {
          return this.detBusy ? "Rédaction en cours…" : "✨ Générer le corrigé Pronote";
        },
        get detailedPdfUrl() {
          return this.detEvalId
            ? "/api/conception/evaluations/" + encodeURIComponent(this.detEvalId) + "/pdf/detaille"
            : "#";
        },
        _detailedApi: function (suffix) {
          return "/api/conception/evaluations/" + encodeURIComponent(this.detEvalId) + "/corrige-detaille" + (suffix || "");
        },
        _detailedSelectEval: function (evalId, label) {
          var sel = this.$refs.detEval;
          if (!sel || !evalId) {
            return;
          }
          var exists = Array.prototype.some.call(sel.options, function (opt) {
            return opt.value === evalId;
          });
          if (!exists) {
            Array.prototype.slice.call(sel.options).forEach(function (opt) {
              if (!opt.value) {
                sel.removeChild(opt);
              }
            });
            var opt = document.createElement("option");
            opt.value = evalId;
            opt.textContent = label || evalId;
            sel.insertBefore(opt, sel.firstChild);
          }
          sel.value = evalId;
          this.detailedLoad();
        },
        _detailedSetTex: function (tex) {
          if (this.$refs.detTex) {
            this.$refs.detTex.value = tex || "";
          }
          this.detHasTex = Boolean(tex);
        },
        detailedLoad: function () {
          var self = this;
          this.detEvalId = (this.$refs.detEval && this.$refs.detEval.value) || "";
          this.detHasPdf = false;
          this._detailedSetTex("");
          if (!this.detEvalId || this.detBusy) {
            return;
          }
          this.detMessage = "";
          var evalId = this.detEvalId;
          window
            .fetch(this._detailedApi(), { credentials: "same-origin", headers: { Accept: "application/json" } })
            .then(function (resp) {
              return resp.ok ? resp.json() : null;
            })
            .then(function (data) {
              if (!data || self.detEvalId !== evalId) {
                return;
              }
              self.detHasPdf = Boolean(data.has_pdf);
              self._detailedSetTex(data.tex || "");
            })
            .catch(function () {});
        },
        _detailedRun: function (url, payload, startMessage) {
          var self = this;
          this.detBusy = true;
          this.detPct = 5;
          this.detMessage = startMessage;
          postJson(url, payload)
            .then(function (res) {
              var jobId = res.data && res.data.job_id;
              document.dispatchEvent(new window.CustomEvent("amc:job", { detail: { id: jobId, label: "Corrigé détaillé (IA)" } }));
              var source = new window.EventSource("/api/jobs/" + encodeURIComponent(jobId) + "/events");
              source.addEventListener("progress", function (ev) {
                try {
                  var d = JSON.parse(ev.data || "{}");
                  self.detPct = d.pct || self.detPct;
                  if (d.message) {
                    self.detMessage = d.message;
                  }
                } catch (e) {}
              });
              source.addEventListener("done", function (ev) {
                source.close();
                self.detBusy = false;
                self.detPct = 100;
                var result = {};
                try {
                  result = (JSON.parse(ev.data || "{}").result) || {};
                } catch (e) {}
                if (result.ok) {
                  self.detHasPdf = true;
                  if (typeof result.tex === "string") {
                    self._detailedSetTex(result.tex);
                  }
                  var missing = (result.missing_qids || []).length;
                  self.detMessage =
                    "✅ Corrigé détaillé prêt : " + (result.pdf_name || "") +
                    (result.engine ? " (" + result.engine + ")" : "") +
                    (missing ? " — " + missing + " question(s) non détaillée(s) par l'IA" : "");
                } else {
                  self.detMessage = (result.errors && result.errors[0]) || "Échec du corrigé détaillé.";
                }
              });
              source.addEventListener("cancelled", function () {
                source.close();
                self.detBusy = false;
                self.detMessage = "Corrigé détaillé annulé.";
              });
              source.addEventListener("error", function (ev) {
                if (!ev.data) {
                  return;
                }
                source.close();
                self.detBusy = false;
                try {
                  self.detMessage = "❌ " + (JSON.parse(ev.data).error || "Erreur du corrigé détaillé.");
                } catch (e) {
                  self.detMessage = "❌ Erreur du corrigé détaillé.";
                }
              });
            })
            .catch(function (err) {
              self.detBusy = false;
              self.detMessage = err && err.message ? err.message : "Échec du corrigé détaillé.";
            });
        },
        generateDetailed: function () {
          if (this.detBusy) {
            return;
          }
          this.detEvalId = (this.$refs.detEval && this.$refs.detEval.value) || this.detEvalId;
          if (!this.detEvalId) {
            this.detMessage = "Générez d'abord le sujet PDF de l'évaluation.";
            return;
          }
          var payload = {
            engine: (this.$refs.detEngine && this.$refs.detEngine.value) || "auto",
            detail_level: (this.$refs.detLevel && this.$refs.detLevel.value) || "standard",
            include_tips: this._checked("detTips"),
            explain_distractors: this._checked("detDistractors"),
            custom_instructions: ((this.$refs.detCustom && this.$refs.detCustom.value) || "").trim(),
          };
          this._detailedRun(this._detailedApi(), payload, "Lancement de la rédaction par l'IA…");
        },
        recompileDetailed: function () {
          if (this.detBusy || !this.detEvalId) {
            return;
          }
          var tex = (this.$refs.detTex && this.$refs.detTex.value) || "";
          if (!tex.trim()) {
            this.detMessage = "Le code LaTeX est vide.";
            return;
          }
          this._detailedRun(this._detailedApi("/recompiler"), { tex: tex }, "Compilation du LaTeX édité…");
        },

        /* ------------------------------------------------ tirage aléatoire par thèmes */
        _selectedTheme: function () {
          var radio = document.querySelector("#themes-list input[name='theme']:checked");
          return radio ? radio.value : "";
        },
        _drawThemes: function () {
          var boxes = document.querySelectorAll("#themes-list .theme-item__draw:checked");
          var themes = Array.prototype.map.call(boxes, function (box) {
            return box.value;
          });
          if (!themes.length && this._selectedTheme()) {
            themes.push(this._selectedTheme());
          }
          return themes;
        },
        drawRandom: function () {
          var self = this;
          if (this.drawBusy) {
            return;
          }
          var themes = this._drawThemes();
          if (!themes.length) {
            this.drawMessage = "Cochez au moins un thème (case ☑ à droite du thème) pour le tirage.";
            return;
          }
          var count = parseInt((this.$refs.drawCount && this.$refs.drawCount.value) || "3", 10);
          count = isNaN(count) ? 3 : Math.min(Math.max(count, 1), 50);
          var themeCounts = {};
          themes.forEach(function (theme) {
            themeCounts[theme] = count;
          });
          var payload = {
            level: this._formValue("level", ""),
            subject: this._formValue("subject", ""),
            theme_counts: themeCounts,
            answer_format: this._formValue("answer_format", "qcm"),
            bank_source: (this.$refs.drawSource && this.$refs.drawSource.value) || "all",
            exclude_qids: this.hideAsked ? Object.keys(this.askedByQid) : [],
          };
          this.drawBusy = true;
          this.drawMessage = "Tirage en cours…";
          postJson("/api/conception/tirage", payload)
            .then(function (res) {
              var added = 0;
              (res.data.questions || []).forEach(function (q) {
                var key = q.theme + "::" + q.id;
                if (self._indexOf(key) < 0) {
                  self.basket.push({
                    key: key,
                    theme: q.theme,
                    id: q.id,
                    preview: (q.dynamic ? "🎲 " : "") + (q.preview_text || ""),
                    latex: q.latex || "",
                  });
                  added += 1;
                }
              });
              self.syncChecks();
              self.drawMessage =
                res.data.drawn + " question(s) tirée(s) sur " + res.data.requested + " demandée(s) · " +
                added + " ajoutée(s) à la sélection.";
            })
            .catch(function (err) {
              self.drawMessage = err && err.message ? err.message : "Échec du tirage.";
            })
            .then(function () {
              self.drawBusy = false;
            });
        },

        /* ------------------------------------------------ générateur IA */
        openAi: function () {
          var self = this;
          this.aiOpen = true;
          if (this.$refs.aiTheme && !this.$refs.aiTheme.value) {
            this.$refs.aiTheme.value = this._selectedTheme();
          }
          if (this.$refs.aiFormat) {
            this.$refs.aiFormat.value = this._formValue("answer_format", "qcm");
          }
          this.$nextTick(function () {
            if (self.$refs.aiTopic) {
              self.$refs.aiTopic.focus();
            }
          });
        },
        closeAi: function () {
          this.aiOpen = false;
        },
        get aiLabel() {
          return this.aiBusy ? "Génération…" : "Générer";
        },
        get aiCardList() {
          return this.aiCards.map(function (card) {
            var status = card.saved ? "✓ Dans la banque" : card.valid === false ? "Invalide" : "Prête";
            return {
              key: card.key,
              id: card.id,
              preview: card.preview,
              latex: card.latex,
              error: card.error || "",
              hasError: Boolean(card.error),
              status: status,
              badgeCls: card.saved ? "badge badge--ok" : card.valid === false ? "badge badge--ko" : "badge",
              cls: card.valid === false ? "ai-card ai-card--invalid" : "ai-card",
              saveDisabled: card.saved || card.saving || card.valid === false,
              saveLabel: card.saved ? "✓ Ajoutée" : card.saving ? "Ajout…" : "+ Ajouter à la banque",
            };
          });
        },
        generateAi: function () {
          var self = this;
          if (this.aiBusy) {
            return;
          }
          var count = parseInt((this.$refs.aiCount && this.$refs.aiCount.value) || "3", 10);
          var rawTheme = ((this.$refs.aiTheme && this.$refs.aiTheme.value) || "").trim();
          var cleanTheme = rawTheme;
          if (rawTheme && rawTheme.indexOf("..") === -1 && rawTheme.indexOf("/") === -1 && rawTheme.indexOf("\\") === -1) {
            cleanTheme = rawTheme
              .replace(/\.tex$/i, "")
              .normalize("NFKD")
              .replace(/[\u0300-\u036f]/g, "")
              .toLowerCase()
              .replace(/[^a-z0-9-]+/g, "-")
              .replace(/^-+|-+$/g, "");
            if (this.$refs.aiTheme && cleanTheme) {
              this.$refs.aiTheme.value = cleanTheme;
            }
          }
          var payload = {
            topic: ((this.$refs.aiTopic && this.$refs.aiTopic.value) || "").trim(),
            level: this._formValue("level", ""),
            subject: this._formValue("subject", ""),
            theme: cleanTheme,
            count: isNaN(count) ? 3 : Math.min(Math.max(count, 1), 50),
            answer_format: (this.$refs.aiFormat && this.$refs.aiFormat.value) || "qcm",
            engine: (this.$refs.aiEngine && this.$refs.aiEngine.value) || "auto",
          };
          if (!payload.topic || !payload.theme) {
            this.aiMessage = "Renseignez le sujet / notion et le thème cible.";
            return;
          }
          this.aiLevel = payload.level;
          this.aiSubject = payload.subject;
          this.aiBusy = true;
          this.aiPct = 5;
          this.aiCards = [];
          this.aiMessage = "Envoi de la demande…";
          postJson("/api/conception/ia/generer", payload)
            .then(function (res) {
              var jobId = res.data.job_id;
              document.dispatchEvent(new window.CustomEvent("amc:job", { detail: { id: jobId, label: "Génération IA" } }));
              var source = new window.EventSource("/api/jobs/" + encodeURIComponent(jobId) + "/events");
              function parse(ev) {
                try {
                  return JSON.parse(ev.data || "{}");
                } catch (e) {
                  return {};
                }
              }
              function stop(message) {
                source.close();
                self.aiBusy = false;
                self.aiMessage = message;
              }
              source.addEventListener("progress", function (ev) {
                var d = parse(ev);
                self.aiPct = d.pct || self.aiPct;
                if (d.message) {
                  self.aiMessage = d.message;
                }
              });
              source.addEventListener("done", function (ev) {
                var result = parse(ev).result || {};
                self.aiPct = 100;
                self.aiCards = (result.cards || []).map(function (card, i) {
                  return {
                    key: i + "::" + card.id,
                    id: card.id,
                    theme: card.theme,
                    latex: card.latex,
                    preview: card.preview,
                    valid: card.valid,
                    error: card.error,
                    saved: false,
                    saving: false,
                  };
                });
                stop(
                  result.ok
                    ? self.aiCards.length + " question(s) générée(s) (" + (result.engine || "IA") + ") : relisez avant ajout."
                    : (result.errors && result.errors[0]) || "Aucune question générée."
                );
              });
              source.addEventListener("error", function (ev) {
                if (ev.data) {
                  stop(parse(ev).error || "Erreur de génération IA.");
                }
              });
              source.addEventListener("cancelled", function () {
                stop("Génération annulée.");
              });
            })
            .catch(function (err) {
              self.aiBusy = false;
              self.aiMessage = err && err.message ? err.message : "Échec de la génération IA.";
            });
        },
        saveAiCard: function (event) {
          var self = this;
          var key = this._keyFromEvent(event);
          var card = null;
          for (var i = 0; i < this.aiCards.length; i += 1) {
            if (this.aiCards[i].key === key) {
              card = this.aiCards[i];
            }
          }
          if (!card || card.saved || card.saving) {
            return;
          }
          card.saving = true;
          postJson("/api/conception/ia/enregistrer", {
            level: this.aiLevel,
            subject: this.aiSubject,
            theme: card.theme,
            latex: card.latex,
          })
            .then(function (res) {
              card.saved = true;
              card.error = "";
              self.aiMessage = "Question " + res.data.id + " ajoutée à " + res.data.theme + ".tex.";
              self._refreshBank(res.data.theme, res.data.created);
            })
            .catch(function (err) {
              card.error = err && err.message ? err.message : "Échec de l'enregistrement.";
            })
            .then(function () {
              card.saving = false;
            });
        },
        _refreshBank: function (theme, _created) {
          if (this.aiLevel !== this._formValue("level", "") || this.aiSubject !== this._formValue("subject", "")) {
            return;
          }
          if (!window.htmx) {
            return;
          }
          var req = window.htmx.ajax("GET", "/api/conception/themes", {
            target: "#themes-list",
            values: { level: this.aiLevel, subject: this.aiSubject },
          });
          Promise.resolve(req).then(function () {
            var radios = document.querySelectorAll("#themes-list input[name='theme']");
            for (var i = 0; i < radios.length; i += 1) {
              if (radios[i].value === theme) {
                radios[i].checked = true;
                radios[i].dispatchEvent(new window.Event("change", { bubbles: true }));
                break;
              }
            }
          });
        },
      };
    });
  });
})();
