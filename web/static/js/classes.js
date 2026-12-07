/*
 * AMC Studio — Gestion des classes (compatible @alpinejs/csp).
 */
(function () {
  "use strict";

  function fetchJson(url, options) {
    var opts = options || {};
    opts.credentials = "same-origin";
    opts.headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    return window.fetch(url, opts).then(function (resp) {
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

    Alpine.data("classesManager", function () {
      return {
        rawClasses: [],
        activeName: "",
        activeLevel: "",
        activeSubject: "",
        students: [],
        busy: false,
        statusMessage: "",
        errorMessage: "",

        init: function () {
          this.refreshList();
        },

        refreshList: function (selectAfter) {
          var self = this;
          fetchJson("/api/classes")
            .then(function (data) {
              self.rawClasses = (data && data.classes) || [];
              if (selectAfter) {
                self.loadClass(selectAfter);
              } else if (!self.activeName && self.rawClasses.length) {
                self.loadClass(self.rawClasses[0].name);
              }
            })
            .catch(function (err) {
              self.errorMessage = err && err.message ? err.message : "Impossible de lister les classes.";
            });
        },

        selectClass: function (event) {
          var btn = event && event.currentTarget;
          var name = btn ? btn.getAttribute("data-name") : "";
          if (name) {
            this.loadClass(name);
          }
        },

        loadClass: function (name) {
          var self = this;
          this.errorMessage = "";
          this.statusMessage = "";
          fetchJson("/api/classes/" + encodeURIComponent(name))
            .then(function (data) {
              self.activeName = data.name;
              self.activeLevel = data.level || "";
              self.activeSubject = data.subject || "";
              self.students = (data.students || []).slice();
            })
            .catch(function (err) {
              self.errorMessage = err && err.message ? err.message : "Impossible de charger la classe.";
            });
        },

        createOrImport: function () {
          var self = this;
          var name = (this.$refs.newName && this.$refs.newName.value || "").trim();
          if (!name || this.busy) {
            return;
          }
          var level = (this.$refs.newLevel && this.$refs.newLevel.value) || "";
          var subject = (this.$refs.newSubject && this.$refs.newSubject.value || "").trim();
          var fileInput = this.$refs.newFile;
          var file = fileInput && fileInput.files && fileInput.files[0];

          this.busy = true;
          this.errorMessage = "";
          this.statusMessage = "";

          var req;
          if (file) {
            var form = new window.FormData();
            form.append("classe", name);
            form.append("level", level);
            form.append("subject", subject);
            form.append("file", file);
            req = fetchJson("/api/classes/importer", { method: "POST", body: form });
          } else {
            req = fetchJson("/api/classes/" + encodeURIComponent(name), {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ level: level, subject: subject, students: [] }),
            });
          }

          req
            .then(function (data) {
              self.busy = false;
              if (self.$refs.newName) {
                self.$refs.newName.value = "";
              }
              if (self.$refs.newFile) {
                self.$refs.newFile.value = "";
              }
              self.statusMessage = "Classe « " + data.name + " » prête (" + (data.students || []).length + " élève(s)).";
              self.refreshList(data.name);
            })
            .catch(function (err) {
              self.busy = false;
              self.errorMessage = err && err.message ? err.message : "Échec de la création.";
            });
        },

        addStudent: function () {
          var nom = (this.$refs.addNom && this.$refs.addNom.value || "").trim().toUpperCase();
          var prenom = (this.$refs.addPrenom && this.$refs.addPrenom.value || "").trim();
          if (!nom && !prenom) {
            return;
          }
          this.students.push({ id: null, nom: nom, prenom: prenom });
          if (this.$refs.addNom) {
            this.$refs.addNom.value = "";
          }
          if (this.$refs.addPrenom) {
            this.$refs.addPrenom.value = "";
          }
          this.statusMessage = "Élève ajouté (pensez à cliquer sur Enregistrer).";
        },

        removeStudent: function (event) {
          var btn = event && event.currentTarget;
          var idx = parseInt(btn ? btn.getAttribute("data-index") : "-1", 10);
          if (idx >= 0 && idx < this.students.length) {
            this.students.splice(idx, 1);
            this.statusMessage = "Élève retiré (pensez à cliquer sur Enregistrer).";
          }
        },

        saveActive: function () {
          var self = this;
          if (!this.activeName || this.busy) {
            return;
          }
          this.busy = true;
          this.errorMessage = "";
          fetchJson("/api/classes/" + encodeURIComponent(this.activeName), {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              level: this.activeLevel,
              subject: this.activeSubject,
              students: this.students,
            }),
          })
            .then(function (data) {
              self.busy = false;
              self.students = (data.students || []).slice();
              self.statusMessage = "Classe « " + data.name + " » enregistrée (" + self.students.length + " élève(s)).";
              self.refreshList();
            })
            .catch(function (err) {
              self.busy = false;
              self.errorMessage = err && err.message ? err.message : "Échec de l'enregistrement.";
            });
        },

        deleteActive: function () {
          var self = this;
          if (!this.activeName || this.busy) {
            return;
          }
          if (!window.confirm("Supprimer définitivement la classe « " + this.activeName + " » ?")) {
            return;
          }
          this.busy = true;
          this.errorMessage = "";
          var target = this.activeName;
          fetchJson("/api/classes/" + encodeURIComponent(target), { method: "DELETE" })
            .then(function () {
              self.busy = false;
              self.activeName = "";
              self.students = [];
              self.statusMessage = "Classe « " + target + " » supprimée.";
              self.refreshList();
            })
            .catch(function (err) {
              self.busy = false;
              self.errorMessage = err && err.message ? err.message : "Échec de la suppression.";
            });
        },

        get classCount() {
          return this.rawClasses.length;
        },
        get noClasses() {
          return this.rawClasses.length === 0;
        },
        get hasSelection() {
          return Boolean(this.activeName);
        },
        get noSelection() {
          return !this.activeName;
        },
        get studentCountLabel() {
          return this.students.length + " élève(s)";
        },
        get classes() {
          var active = this.activeName;
          return this.rawClasses.map(function (cl) {
            var parts = [cl.student_count + " él."];
            if (cl.level) {
              parts.push(cl.level);
            }
            if (cl.subject) {
              parts.push(cl.subject);
            }
            return {
              name: cl.name,
              metaLabel: parts.join(" · "),
              cls: cl.name === active ? "classes-list__btn classes-list__btn--active" : "classes-list__btn",
            };
          });
        },
        get studentRows() {
          return this.students.map(function (st, idx) {
            return {
              key: (st.id || "new") + "-" + idx,
              index: idx,
              id: st.id || "—",
              nom: st.nom,
              prenom: st.prenom,
            };
          });
        },
      };
    });
  });
})();
