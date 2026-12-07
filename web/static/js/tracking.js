/*
 * AMC Studio — écran Suivi Élèves (compatible @alpinejs/csp).
 * Zéro eval, zéro style inline, zéro requête externe.
 */
(function () {
  "use strict";

  var REMEDIATION_CHOICES = 12;
  var DEFAULT_WEAK_COUNT = 4;

  function fetchJson(url) {
    return window
      .fetch(url, {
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

  function fmtNum(val, digits) {
    if (val === null || val === undefined || isNaN(val)) {
      return "—";
    }
    return Number(val).toFixed(digits).replace(".", ",");
  }

  document.addEventListener("alpine:init", function () {
    var Alpine = window.Alpine;

    Alpine.data("tracking", function () {
      return {
        classe: "",
        subject: "Toutes",
        subjects: ["Toutes"],
        view: "notes",
        projection: false,
        loading: false,
        errorMessage: "",
        data: null,
        skillsData: null,
        selectedStudentId: "",
        sortKey: "name",
        sortAsc: true,
        remediationSel: null,
        remediationBusy: false,
        remediationReady: false,
        remediationMessage: "",
        remediationUrl: "#",
        remediationCorrigeUrl: "#",

        init: function () {
          var sel = this.$refs.classSelect;
          if (sel && sel.value) {
            this.classe = sel.value;
            this.loadAll();
          }
        },

        onClassChange: function () {
          var sel = this.$refs.classSelect;
          this.classe = sel ? sel.value : "";
          this.subject = "Toutes";
          this.selectedStudentId = "";
          if (this.classe) {
            this.loadAll();
          } else {
            this.data = null;
            this.skillsData = null;
          }
        },

        onSubjectChange: function () {
          var sel = this.$refs.subjectSelect;
          this.subject = sel ? sel.value : "Toutes";
          this.selectedStudentId = "";
          if (this.classe) {
            this.loadAll();
          }
        },

        onProjectionChange: function () {
          var box = this.$refs.projectionCheck;
          this.projection = Boolean(box && box.checked);
          this.selectedStudentId = "";
          if (this.classe) {
            this.loadAll();
          }
        },

        showNotes: function () {
          this.view = "notes";
        },

        showSkills: function () {
          this.view = "skills";
          if (this.classe && !this.skillsData) {
            this.loadSkills();
          }
        },

        _queryString: function () {
          var params = [];
          if (this.subject && this.subject !== "Toutes") {
            params.push("subject=" + encodeURIComponent(this.subject));
          }
          if (this.projection) {
            params.push("projection=1");
          }
          return params.length ? "?" + params.join("&") : "";
        },

        loadAll: function () {
          var self = this;
          this.loading = true;
          this.errorMessage = "";
          var base = "/api/suivi/classes/" + encodeURIComponent(this.classe);
          var qs = this._queryString();
          fetchJson(base + qs)
            .then(function (payload) {
              self.data = payload;
              self.subjects = payload.subjects || ["Toutes"];
              self.loading = false;
              if (self.view === "skills") {
                self.loadSkills();
              } else {
                self.skillsData = null;
              }
            })
            .catch(function (err) {
              self.loading = false;
              self.errorMessage = err && err.message ? err.message : "Erreur de chargement du suivi.";
            });
        },

        loadSkills: function () {
          var self = this;
          var base = "/api/suivi/classes/" + encodeURIComponent(this.classe) + "/competences";
          fetchJson(base + this._queryString())
            .then(function (payload) {
              self.skillsData = payload;
              self.remediationSel = null;
              self.remediationReady = false;
              self.remediationMessage = "";
            })
            .catch(function (err) {
              self.errorMessage = err && err.message ? err.message : "Erreur de chargement des compétences.";
            });
        },

        _setSort: function (key) {
          if (this.sortKey === key) {
            this.sortAsc = !this.sortAsc;
          } else {
            this.sortKey = key;
            this.sortAsc = key === "name";
          }
        },
        sortByName: function () {
          this._setSort("name");
        },
        sortByMean: function () {
          this._setSort("mean");
        },
        sortByTrend: function () {
          this._setSort("trend");
        },
        sortByAbs: function () {
          this._setSort("abs");
        },

        selectStudent: function (event) {
          var row = event && event.currentTarget;
          var sid = row ? row.getAttribute("data-sid") : "";
          if (sid) {
            this.selectedStudentId = sid;
          }
        },

        /* ------------------------------------------------ getters état */
        get hasClass() {
          return Boolean(this.classe);
        },
        get noClasses() {
          return !this.classe && !this.loading;
        },
        get hasError() {
          return Boolean(this.errorMessage);
        },
        get hasData() {
          return Boolean(this.data && !this.loading);
        },
        get isNotesView() {
          return this.hasData && this.view === "notes";
        },
        get isSkillsView() {
          return this.hasData && this.view === "skills";
        },
        get notesTabClass() {
          return this.view === "notes" ? "seg__btn--active" : "";
        },
        get skillsTabClass() {
          return this.view === "skills" ? "seg__btn--active" : "";
        },
        get notesTabSelected() {
          return this.view === "notes" ? "true" : "false";
        },
        get skillsTabSelected() {
          return this.view === "skills" ? "true" : "false";
        },
        get exportUrl() {
          if (!this.classe) {
            return "#";
          }
          var base = "/api/suivi/classes/" + encodeURIComponent(this.classe) + "/export.csv";
          if (this.subject && this.subject !== "Toutes") {
            return base + "?subject=" + encodeURIComponent(this.subject);
          }
          return base;
        },

        /* ------------------------------------------------ KPIs & alertes */
        get kpiStudents() {
          return this.data ? this.data.student_count : 0;
        },
        get kpiMean() {
          return this.data ? fmtNum(this.data.class_mean_20, 2) : "—";
        },
        get kpiEvals() {
          return this.data ? this.data.eval_count : 0;
        },
        get kpiAlerts() {
          return this.data && this.data.alerts ? this.data.alerts.length : 0;
        },
        get hasAlerts() {
          return this.hasData && this.kpiAlerts > 0;
        },
        get alerts() {
          if (!this.data || !this.data.alerts) {
            return [];
          }
          return this.data.alerts.map(function (al, idx) {
            return {
              key: al.student_id + "-" + al.kind + "-" + idx,
              student_label: al.student_label,
              message: al.message,
            };
          });
        },

        /* ------------------------------------------------ tableau notes */
        get evaluations() {
          if (!this.data || !this.data.evaluations) {
            return [];
          }
          return this.data.evaluations.map(function (ev, idx) {
            var shortTitle = ev.date ? ev.date.slice(5) : "Év. " + (idx + 1);
            return {
              id: ev.id,
              short_title: shortTitle,
              tooltip: ev.name + (ev.subject ? " (" + ev.subject + ")" : ""),
            };
          });
        },
        get hasEvaluations() {
          return this.evaluations.length > 0;
        },
        get noEvaluations() {
          return this.hasData && this.evaluations.length === 0;
        },
        get sortedStudents() {
          if (!this.data || !this.data.students) {
            return [];
          }
          var selected = this.selectedStudentId;
          var key = this.sortKey;
          var dir = this.sortAsc ? 1 : -1;
          var list = this.data.students.slice();
          list.sort(function (a, b) {
            if (key === "mean") {
              var ma = a.mean_20 === null ? -1 : a.mean_20;
              var mb = b.mean_20 === null ? -1 : b.mean_20;
              return (ma - mb) * dir;
            }
            if (key === "trend") {
              var ta = a.trend_20 === null ? -999 : a.trend_20;
              var tb = b.trend_20 === null ? -999 : b.trend_20;
              return (ta - tb) * dir;
            }
            if (key === "abs") {
              return (a.nb_abs - b.nb_abs) * dir;
            }
            return a.display_name.localeCompare(b.display_name, "fr") * dir;
          });
          return list.map(function (st) {
            var trend = st.trend_20;
            var trendLabel = trend === null ? "—" : (trend > 0 ? "+" : "") + fmtNum(trend, 1);
            var trendCls = trend === null ? "muted" : trend > 0.5 ? "trend--up" : trend < -0.5 ? "trend--down" : "muted";
            var cells = (st.history || []).map(function (h) {
              var lbl = h.absent ? "Abs" : fmtNum(h.note_20, 1);
              return {
                key: st.id + ":" + h.eval_id,
                label: lbl,
                heat_class: h.heat_class,
                tooltip: h.eval_name + " : " + (h.absent ? "Absent" : fmtNum(h.note_20, 2) + "/20"),
              };
            });
            return {
              id: st.id,
              display_name: st.display_name,
              meanLabel: fmtNum(st.mean_20, 2),
              mean_heat_class: st.mean_heat_class,
              trendLabel: trendLabel,
              trendCls: trendCls,
              nb_abs: st.nb_abs,
              rowCls: st.id === selected ? "tracking-table__row tracking-table__row--active" : "tracking-table__row",
              cells: cells,
            };
          });
        },

        /* ------------------------------------------------ fiche élève */
        get _selectedStudent() {
          if (!this.data || !this.selectedStudentId) {
            return null;
          }
          var target = this.selectedStudentId;
          var list = this.data.students || [];
          for (var i = 0; i < list.length; i += 1) {
            if (list[i].id === target) {
              return list[i];
            }
          }
          return null;
        },
        get hasSelectedStudent() {
          return Boolean(this._selectedStudent);
        },
        get noSelectedStudent() {
          return !this._selectedStudent;
        },
        get detailTitle() {
          var st = this._selectedStudent;
          return st ? st.display_name : "Fiche élève";
        },
        get selectedMeanBadge() {
          var st = this._selectedStudent;
          return st ? "Moy. " + fmtNum(st.mean_20, 2) + "/20" : "";
        },
        get selectedTrendBadge() {
          var st = this._selectedStudent;
          if (!st || st.trend_20 === null) {
            return "Évol. —";
          }
          return "Évol. " + (st.trend_20 > 0 ? "+" : "") + fmtNum(st.trend_20, 1);
        },
        get selectedAbsBadge() {
          var st = this._selectedStudent;
          return st ? st.nb_abs + " abs." : "";
        },
        get selectedHistory() {
          var st = this._selectedStudent;
          if (!st) {
            return [];
          }
          return (st.history || []).map(function (h) {
            return {
              eval_id: h.eval_id,
              eval_name: h.eval_name,
              meta: [h.date, h.subject].filter(Boolean).join(" · "),
              hasRemarque: Boolean(h.remarque),
              remarque: h.remarque || "",
              gradeLabel: h.absent ? "Abs" : fmtNum(h.grade, 1) + "/" + fmtNum(h.grade_max, 0),
              note20Label: h.absent ? "Abs" : fmtNum(h.note_20, 1),
              classMeanLabel: fmtNum(h.class_mean_20, 1),
              heat_class: h.heat_class,
            };
          });
        },

        /* ------------------------------------------------ compétences */
        get skills() {
          if (!this.skillsData || !this.skillsData.skills) {
            return [];
          }
          return this.skillsData.skills.map(function (sk) {
            var lbl = sk.label || sk.skill_id;
            var shortLbl = lbl.length > 26 ? lbl.slice(0, 25) + "…" : lbl;
            var idHint = lbl !== sk.skill_id ? " [" + sk.skill_id + "]" : "";
            return {
              skill_id: sk.skill_id,
              label: lbl,
              shortLabel: shortLbl,
              rateLabel: fmtNum(sk.rate, 0) + " %",
              heat_class: sk.heat_class,
              tooltip: lbl + idHint + " (" + fmtNum(sk.rate, 1) + " %, " + sk.attempts + " essais)",
            };
          });
        },
        get weakestSkills() {
          return this.skills.slice(0, 4);
        },
        get hasWeakestSkills() {
          return this.weakestSkills.length > 0;
        },
        get hasSkills() {
          return this.skills.length > 0 && this.skillRows.length > 0;
        },
        get noSkills() {
          return this.isSkillsView && this.skillsData !== null && !this.hasSkills;
        },
        /* ------------------------------------------------ fiche de remédiation */
        get remediationChoices() {
          var sel = this.remediationSel;
          return this.skills.slice(0, REMEDIATION_CHOICES).map(function (sk, index) {
            var checked = sel ? Boolean(sel[sk.skill_id]) : index < DEFAULT_WEAK_COUNT;
            return {
              skill_id: sk.skill_id,
              label: sk.label,
              tooltip: sk.tooltip,
              rateLabel: sk.rateLabel,
              heat_class: sk.heat_class,
              checked: checked,
            };
          });
        },
        get remediationSkills() {
          return this.remediationChoices
            .filter(function (sk) {
              return sk.checked;
            })
            .map(function (sk) {
              return sk.skill_id;
            });
        },
        toggleRemediationSkill: function (event) {
          var target = event && event.currentTarget;
          var skill = target ? target.getAttribute("data-skill") : "";
          if (!skill) {
            return;
          }
          var next = {};
          this.remediationChoices.forEach(function (sk) {
            if (sk.checked) {
              next[sk.skill_id] = true;
            }
          });
          if (target.checked) {
            next[skill] = true;
          } else {
            delete next[skill];
          }
          this.remediationSel = next;
        },
        get remediationBtnLabel() {
          return this.remediationBusy ? "Compilation LaTeX…" : "🩹 Générer fiche de remédiation";
        },
        generateRemediation: function () {
          var self = this;
          var skills = this.remediationSkills;
          if (!this.classe || this.remediationBusy) {
            return;
          }
          if (!skills.length) {
            this.remediationMessage = "Cochez au moins une compétence.";
            return;
          }
          var countSel = this.$refs.remediationCount;
          var formatSel = this.$refs.remediationFormat;
          var body = {
            skills: skills,
            subject: this.subject && this.subject !== "Toutes" ? this.subject : null,
            nb_questions: parseInt((countSel && countSel.value) || "6", 10) || 6,
            answer_format: (formatSel && formatSel.value) || "short",
          };
          this.remediationBusy = true;
          this.remediationReady = false;
          this.remediationMessage = "Génération de la fiche (" + skills.length + " compétence(s))…";
          window
            .fetch("/api/suivi/classes/" + encodeURIComponent(this.classe) + "/remediation", {
              method: "POST",
              credentials: "same-origin",
              headers: { Accept: "application/json", "Content-Type": "application/json" },
              body: JSON.stringify(body),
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
            .then(function (data) {
              self.remediationUrl = data.download_url || "#";
              self.remediationCorrigeUrl = data.corrige_url || "#";
              self.remediationReady = true;
              self.remediationMessage = "Fiche prête : " + (data.filename || "PDF") + ".";
              window.open(self.remediationUrl, "_blank", "noopener");
            })
            .catch(function (err) {
              self.remediationMessage = err && err.message ? err.message : "Échec de la génération de la fiche.";
            })
            .finally(function () {
              self.remediationBusy = false;
            });
        },

        get skillRows() {
          if (!this.skillsData || !this.skillsData.rows) {
            return [];
          }
          return this.skillsData.rows.map(function (row) {
            return {
              id: row.id,
              display_name: row.display_name,
              cells: (row.cells || []).map(function (c) {
                var lbl = c.skill_label || c.skill_id;
                return {
                  skill_id: c.skill_id,
                  label: c.rate === null ? "—" : fmtNum(c.rate, 0) + "%",
                  heat_class: c.heat_class,
                  tooltip: lbl + " : " + (c.rate === null ? "Non évaluée" : fmtNum(c.rate, 1) + " %"),
                };
              }),
            };
          });
        },
      };
    });
  });
})();
