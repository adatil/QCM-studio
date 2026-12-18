/*
 * AMC Studio — écran Paramètres & Diagnostic (compatible @alpinejs/csp).
 */
(function () {
  "use strict";

  function sendJson(method, url, payload) {
    var headers = { Accept: "application/json" };
    var opts = { method: method, credentials: "same-origin", headers: headers };
    if (payload !== undefined) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(payload);
    }
    return window.fetch(url, opts).then(function (resp) {
      return resp
        .json()
        .catch(function () {
          return {};
        })
        .then(function (data) {
          if (!resp.ok) {
            var detail = data && data.detail;
            throw new Error(typeof detail === "string" ? detail : "HTTP " + resp.status);
          }
          return data;
        });
    });
  }

  function postJson(url) {
    return window
      .fetch(url, {
        method: "POST",
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      })
      .then(function (resp) {
        return resp.json().then(function (data) {
          if (!resp.ok) {
            var detail = data && data.detail;
            throw new Error(typeof detail === "string" ? detail : "HTTP " + resp.status);
          }
          return data;
        });
      });
  }

  document.addEventListener("alpine:init", function () {
    var Alpine = window.Alpine;

    Alpine.data("settings", function () {
      return {
        testing: false,
        disablingAi: false,
        remoteLocked: false,
        privacyModeLabel: "100 % local",
        ollamaResult: null,
        albertResult: null,

        init: function () {
          var self = this;
          window
            .fetch("/api/confidentialite/etat", {
              credentials: "same-origin",
              headers: { Accept: "application/json" },
            })
            .then(function (resp) {
              return resp.ok ? resp.json() : null;
            })
            .then(function (data) {
              if (!data) {
                return;
              }
              self.remoteLocked = Boolean(data.local_uniquement);
              if (data.local_uniquement) {
                self.privacyModeLabel = "Local verrouillé";
              } else if (data.etat === "distant") {
                self.privacyModeLabel = "Appels distants";
              } else {
                self.privacyModeLabel = "100 % local";
              }
            })
            .catch(function () {});
        },

        setLight: function () {
          Alpine.store("ui").setTheme("light");
        },
        setDark: function () {
          Alpine.store("ui").setTheme("dark");
        },
        setCompact: function () {
          Alpine.store("ui").setDensity("compact");
        },
        setConfort: function () {
          Alpine.store("ui").setDensity("confort");
        },
        lockLocal: function () {
          var self = this;
          postJson("/api/confidentialite/couper-distant")
            .then(function () {
              self.remoteLocked = true;
              self.privacyModeLabel = "Local verrouillé";
            })
            .catch(function () {});
        },

        disableAi: function () {
          var self = this;
          this.disablingAi = true;
          sendJson("POST", "/api/parametres/ia/profil", { provider: "" })
            .then(function () {
              window.location.reload();
            })
            .catch(function () {
              self.disablingAi = false;
            });
        },

        testProvider: function (event) {
          var self = this;
          var btn = event && event.currentTarget;
          var provider = btn ? btn.getAttribute("data-provider") : "";
          if (!provider) {
            return;
          }
          this.testing = true;
          postJson("/api/parametres/tester/" + encodeURIComponent(provider))
            .then(function (data) {
              self.testing = false;
              if (provider === "ollama") {
                self.ollamaResult = data;
              } else if (provider === "albert") {
                self.albertResult = data;
              }
            })
            .catch(function (err) {
              self.testing = false;
              var fallback = { ok: false, message: err && err.message ? err.message : "Erreur de test.", models: [] };
              if (provider === "ollama") {
                self.ollamaResult = fallback;
              } else if (provider === "albert") {
                self.albertResult = fallback;
              }
            });
        },

        get lightClass() {
          return Alpine.store("ui").theme === "light" ? "seg__btn--active" : "";
        },
        get darkClass() {
          return Alpine.store("ui").theme === "dark" ? "seg__btn--active" : "";
        },
        get compactClass() {
          return Alpine.store("ui").density === "compact" ? "seg__btn--active" : "";
        },
        get confortClass() {
          return Alpine.store("ui").density === "confort" ? "seg__btn--active" : "";
        },
        get isLocked() {
          return this.remoteLocked;
        },
        get privacyLabel() {
          return this.privacyModeLabel;
        },
        get privacyBadgeClass() {
          return "badge--ok";
        },

        get hasOllamaResult() {
          return Boolean(this.ollamaResult);
        },
        get ollamaBadgeClass() {
          return this.ollamaResult && this.ollamaResult.ok ? "badge--ok" : "badge--ko";
        },
        get ollamaMessage() {
          if (!this.ollamaResult) {
            return "";
          }
          var ms = this.ollamaResult.latency_ms ? " (" + this.ollamaResult.latency_ms + " ms)" : "";
          return this.ollamaResult.message + ms;
        },
        get ollamaModels() {
          if (!this.ollamaResult || !this.ollamaResult.models || !this.ollamaResult.models.length) {
            return "";
          }
          return "Modèles : " + this.ollamaResult.models.join(", ");
        },

        get hasAlbertResult() {
          return Boolean(this.albertResult);
        },
        get albertBadgeClass() {
          return this.albertResult && this.albertResult.ok ? "badge--ok" : "badge--ko";
        },
        get albertMessage() {
          if (!this.albertResult) {
            return "";
          }
          var ms = this.albertResult.latency_ms ? " (" + this.albertResult.latency_ms + " ms)" : "";
          return this.albertResult.message + ms;
        },
        get albertModels() {
          if (!this.albertResult || !this.albertResult.models || !this.albertResult.models.length) {
            return "";
          }
          return "Modèles : " + this.albertResult.models.slice(0, 6).join(", ");
        },
      };
    });

    // Carte « Dossiers & intégrations » : valeurs initiales lues dans les attributs data-*.
    Alpine.data("userConfig", function () {
      return {
        banqueDir: "",
        coursesDir: "",
        suggestion: "",
        boPdf: "",
        eleaUrl: "",
        webdavUrl: "",
        webdavUsername: "",
        webdavLevels: "",
        webdavSubjects: "",
        webdavPassword: "",
        webdavHasPassword: false,
        webdavPasswordMasked: "",
        webdavBusy: false,
        webdavTestMsg: "",
        saving: false,
        message: "",
        ok: false,
        warnings: [],

        init: function () {
          var ds = this.$el.dataset;
          this.banqueDir = ds.banqueDir || "";
          this.coursesDir = ds.coursesDir || "";
          this.suggestion = ds.coursesSuggestion || "";
          this.boPdf = ds.boPdf || "";
          this.eleaUrl = ds.eleaUrl || "";
          this.webdavUrl = ds.webdavUrl || "";
          this.webdavUsername = ds.webdavUsername || "";
          this.webdavLevels = ds.webdavLevels || "";
          this.webdavSubjects = ds.webdavSubjects || "";
          this.webdavHasPassword = ds.webdavHasPassword === "1";
          this.webdavPasswordMasked = ds.webdavPasswordMasked || "";
        },

        useSuggestion: function () {
          this.coursesDir = this.suggestion;
        },

        saveConfig: function () {
          var self = this;
          this.saving = true;
          this.message = "";
          this.warnings = [];
          sendJson("POST", "/api/parametres/configuration", {
            banque_dir: this.banqueDir,
            courses_dir: this.coursesDir,
            official_bo_pdf: this.boPdf,
            elea_url: this.eleaUrl,
            webdav_url: this.webdavUrl,
            webdav_username: this.webdavUsername,
            webdav_levels: this.webdavLevels,
            webdav_subjects: this.webdavSubjects,
          })
            .then(function (data) {
              self.saving = false;
              self.ok = true;
              self.message = "Réglages enregistrés.";
              self.banqueDir = data.banque_dir || "";
              self.coursesDir = data.courses_dir || "";
              self.boPdf = data.official_bo_pdf || "";
              self.eleaUrl = data.elea_url || "";
              self.webdavUrl = data.webdav_url || "";
              self.webdavUsername = data.webdav_username || "";
              self.webdavLevels = data.webdav_levels || "";
              self.webdavSubjects = data.webdav_subjects || "";
              self.warnings = data.warnings || [];
            })
            .catch(function (err) {
              self.saving = false;
              self.ok = false;
              self.message = err && err.message ? err.message : "Enregistrement impossible.";
            });
        },

        saveWebdavPassword: function () {
          var self = this;
          if (!this.webdavPassword.trim()) {
            this.webdavTestMsg = "Saisissez un mot de passe d'application.";
            return;
          }
          this.webdavBusy = true;
          this.webdavTestMsg = "";
          sendJson("PUT", "/api/parametres/webdav/mot-de-passe", { value: this.webdavPassword })
            .then(function (data) {
              self.webdavBusy = false;
              self.webdavHasPassword = Boolean(data.has_password);
              self.webdavPasswordMasked = data.password_masked || "";
              self.webdavPassword = "";
              self.webdavTestMsg = "Mot de passe enregistré (" + (data.backend || "trousseau") + ").";
            })
            .catch(function (err) {
              self.webdavBusy = false;
              self.webdavTestMsg = err && err.message ? err.message : "Erreur d'enregistrement.";
            });
        },

        clearWebdavPassword: function () {
          var self = this;
          this.webdavBusy = true;
          sendJson("DELETE", "/api/parametres/webdav/mot-de-passe")
            .then(function () {
              self.webdavBusy = false;
              self.webdavHasPassword = false;
              self.webdavPasswordMasked = "";
              self.webdavTestMsg = "Mot de passe supprimé.";
            })
            .catch(function (err) {
              self.webdavBusy = false;
              self.webdavTestMsg = err && err.message ? err.message : "Suppression impossible.";
            });
        },

        testWebdav: function () {
          var self = this;
          this.webdavBusy = true;
          this.webdavTestMsg = "Test de connexion…";
          sendJson("POST", "/api/parametres/webdav/tester", {
            url: this.webdavUrl,
            username: this.webdavUsername,
            password: this.webdavPassword || null,
          })
            .then(function (data) {
              self.webdavBusy = false;
              self.webdavTestMsg = data.ok ? data.message || "Connexion réussie." : data.error || "Échec.";
            })
            .catch(function (err) {
              self.webdavBusy = false;
              self.webdavTestMsg = err && err.message ? err.message : "Test impossible.";
            });
        },

        get webdavPwBadge() {
          return this.webdavHasPassword ? this.webdavPasswordMasked || "Enregistré" : "Aucun";
        },

        get hasMessage() {
          return Boolean(this.message);
        },
        get messageClass() {
          return this.ok ? "badge--ok" : "badge--ko";
        },
        get hasWarnings() {
          return this.warnings.length > 0;
        },
        get warningItems() {
          return this.warnings.map(function (text, i) {
            return { key: i, text: text };
          });
        },
      };
    });

    // Carte de profil OpenAI-compatible : état initial lu dans les attributs data-* (CSP stricte).
    Alpine.data("llmProfile", function () {
      return {
        provider: "",
        blocking: false,
        editable: false,
        baseUrl: "",
        model: "",
        visionModel: "",
        masked: "",
        keyInput: "",
        ackOffshore: false,
        busy: false,
        result: null,
        availableModels: [],

        init: function () {
          var ds = this.$el.dataset;
          this.provider = ds.provider || "";
          this.blocking = ds.blocking === "true";
          this.editable = ds.editable === "true";
          this.baseUrl = ds.baseUrl || "";
          this.model = ds.model || "";
          this.visionModel = ds.visionModel || "";
          this.masked = ds.masked || "";
          this.ackOffshore = ds.acknowledged === "true";
        },

        _fail: function (err) {
          this.busy = false;
          this.result = { ok: false, message: err && err.message ? err.message : "Erreur.", models: [] };
        },

        saveKey: function () {
          var self = this;
          var value = ((this.$refs && this.$refs.keyField ? this.$refs.keyField.value : "") || this.keyInput || "").trim();
          if (!value) {
            this.result = { ok: false, message: "Collez d'abord une clé d'API.", models: [] };
            return;
          }
          this.busy = true;
          sendJson("PUT", "/api/parametres/ia/cle/" + encodeURIComponent(this.provider), { value: value })
            .then(function (data) {
              self.busy = false;
              self.keyInput = "";
              if (self.$refs && self.$refs.keyField) {
                self.$refs.keyField.value = "";
              }
              self.masked = data.key_masked || "";
              self.result = { ok: true, message: "Clé enregistrée (" + (data.backend || "") + ").", models: [] };
            })
            .catch(function (err) {
              self.keyInput = "";
              if (self.$refs && self.$refs.keyField) {
                self.$refs.keyField.value = "";
              }
              self._fail(err);
            });
        },

        deleteKey: function () {
          var self = this;
          if (!window.confirm("Supprimer la clé d'API de ce profil ?")) {
            return;
          }
          this.busy = true;
          sendJson("DELETE", "/api/parametres/ia/cle/" + encodeURIComponent(this.provider))
            .then(function () {
              self.busy = false;
              self.masked = "";
              self.result = { ok: true, message: "Clé supprimée.", models: [] };
            })
            .catch(function (err) {
              self._fail(err);
            });
        },

        activate: function () {
          var self = this;
          if (this.blocking && !this.ackOffshore) {
            this.result = {
              ok: false,
              message: "Cochez l'avertissement RGPD hors UE avant d'activer ce profil.",
              models: [],
            };
            return;
          }
          this.busy = true;
          sendJson("POST", "/api/parametres/ia/profil", {
            provider: this.provider,
            base_url: this.editable ? this.baseUrl : "",
            model: this.model,
            vision_model: this.visionModel,
            acknowledge_offshore: this.blocking ? this.ackOffshore : false,
          })
            .then(function () {
              window.location.reload();
            })
            .catch(function (err) {
              self._fail(err);
            });
        },

        test: function () {
          var self = this;
          this.busy = true;
          postJson("/api/parametres/tester/" + encodeURIComponent(this.provider))
            .then(function (data) {
              self.busy = false;
              self.result = data;
              if (data && Array.isArray(data.models) && data.models.length) {
                self.availableModels = data.models;
                if (!self.model) {
                  self.model = data.models[0];
                }
              }
            })
            .catch(function (err) {
              self._fail(err);
            });
        },

        get hasKey() {
          return Boolean(this.masked);
        },
        get keyLabel() {
          return this.masked || "Aucune clé";
        },
        get keyBadgeClass() {
          return this.masked ? "badge--ok" : "badge--empty";
        },
        get cannotSaveKey() {
          return this.busy || !this.keyInput;
        },
        get cannotDeleteKey() {
          return this.busy || !this.masked;
        },
        get cannotActivate() {
          return this.busy || (this.blocking && !this.ackOffshore);
        },
        get hasAvailableModels() {
          return this.availableModels.length > 0;
        },
        get hasResult() {
          return Boolean(this.result);
        },
        get resultBadgeClass() {
          return this.result && this.result.ok ? "badge--ok" : "badge--ko";
        },
        get resultMessage() {
          if (!this.result) {
            return "";
          }
          var ms = this.result.latency_ms ? " (" + this.result.latency_ms + " ms)" : "";
          return (this.result.message || "") + ms;
        },
        get resultModels() {
          if (!this.result || !this.result.models || !this.result.models.length) {
            return "";
          }
          return "Modèles : " + this.result.models.slice(0, 8).join(", ");
        },
      };
    });
  });
})();
