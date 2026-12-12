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

  function sendJson(url, method, body) {
    return window
      .fetch(url, {
        method: method,
        credentials: "same-origin",
        headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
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

  function listenJob(jobId, onProgress) {
    return new Promise(function (resolve, reject) {
      var source = new window.EventSource("/api/jobs/" + encodeURIComponent(jobId) + "/events");
      function parse(event) {
        try {
          return JSON.parse(event.data || "{}");
        } catch (err) {
          return {};
        }
      }
      source.addEventListener("progress", function (event) {
        if (onProgress) {
          onProgress(parse(event));
        }
      });
      source.addEventListener("done", function (event) {
        source.close();
        resolve(parse(event).result || {});
      });
      source.addEventListener("error", function (event) {
        if (!event.data) {
          return; // reconnexion automatique EventSource
        }
        source.close();
        reject(new Error(parse(event).error || "Échec de la tâche."));
      });
      source.addEventListener("cancelled", function () {
        source.close();
        reject(new Error("Tâche annulée."));
      });
    });
  }

  var REMOTE_ENGINES = { albert: true, mistral: true, auto: true, claude: true, agy: true, openai: true, custom: true };
  var KIND_LABELS = {
    need: "Non acquis",
    fragile: "Fragile",
    deepening: "Approfondissement",
    catchup: "À rattraper",
    custom: "Personnalisé",
  };

  function fmtNum(val, digits) {
    if (val === null || val === undefined || isNaN(val)) {
      return "—";
    }
    return Number(val).toFixed(digits).replace(".", ",");
  }

  var SVG_NS = "http://www.w3.org/2000/svg";

  function svgEl(tag, attrs, text) {
    var el = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        if (attrs[k] !== null && attrs[k] !== undefined) {
          el.setAttribute(k, String(attrs[k]));
        }
      });
    }
    if (text !== undefined && text !== null) {
      el.textContent = String(text);
    }
    return el;
  }

  function renderEmptyChart(container, msg) {
    if (!container) {
      return;
    }
    var svg = svgEl("svg", { viewBox: "0 0 420 120", class: "chart-svg" });
    svg.appendChild(svgEl("text", { x: 210, y: 64, "text-anchor": "middle", class: "chart-empty" }, msg));
    container.replaceChildren(svg);
  }

  function renderDistChart(container, data) {
    if (!container) {
      return;
    }
    var means = [];
    (data && data.students ? data.students : []).forEach(function (st) {
      if (st.mean_20 !== null && st.mean_20 !== undefined && !isNaN(st.mean_20)) {
        means.push(Number(st.mean_20));
      }
    });
    if (!means.length) {
      renderEmptyChart(container, "Aucune moyenne disponible.");
      return;
    }

    var bins = new Array(10).fill(0);
    means.forEach(function (v) {
      var idx = Math.min(9, Math.max(0, Math.floor(v / 2)));
      bins[idx] += 1;
    });
    var maxCount = Math.max.apply(null, bins.concat([1]));

    var sorted = means.slice().sort(function (a, b) {
      return a - b;
    });
    var mid = Math.floor(sorted.length / 2);
    var median = sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
    var mean =
      data.class_mean_20 !== null && data.class_mean_20 !== undefined
        ? Number(data.class_mean_20)
        : means.reduce(function (acc, x) {
            return acc + x;
          }, 0) / means.length;

    var W = 460;
    var H = 185;
    var padL = 32;
    var padR = 14;
    var padT = 26;
    var padB = 26;
    var plotW = W - padL - padR;
    var plotH = H - padT - padB;

    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, class: "chart-svg" });

    // Grille Y
    var ySteps = Math.min(4, maxCount);
    for (var s = 0; s <= ySteps; s += 1) {
      var val = Math.round((maxCount * s) / ySteps);
      var gy = padT + plotH - (val / maxCount) * plotH;
      svg.appendChild(svgEl("line", { x1: padL, y1: gy, x2: W - padR, y2: gy, class: "chart-grid" }));
      svg.appendChild(svgEl("text", { x: padL - 5, y: gy + 4, "text-anchor": "end", class: "chart-label--muted" }, val));
    }

    // Axes
    svg.appendChild(svgEl("line", { x1: padL, y1: padT, x2: padL, y2: padT + plotH, class: "chart-axis" }));
    svg.appendChild(svgEl("line", { x1: padL, y1: padT + plotH, x2: W - padR, y2: padT + plotH, class: "chart-axis" }));

    // Barres
    var bw = plotW / 10;
    for (var b = 0; b < 10; b += 1) {
      var count = bins[b];
      var bh = (count / maxCount) * plotH;
      var bx = padL + b * bw + 2;
      var by = padT + plotH - bh;
      var rect = svgEl("rect", {
        x: bx.toFixed(1),
        y: by.toFixed(1),
        width: Math.max(2, bw - 4).toFixed(1),
        height: Math.max(0, bh).toFixed(1),
        rx: 2,
        class: "chart-bar--accent",
      });
      var rangeTxt = "[" + b * 2 + "–" + (b + 1) * 2 + (b === 9 ? "]" : "[");
      rect.appendChild(svgEl("title", null, rangeTxt + " : " + count + " élève(s)"));
      svg.appendChild(rect);
      if (count > 0) {
        svg.appendChild(
          svgEl(
            "text",
            { x: (bx + (bw - 4) / 2).toFixed(1), y: Math.max(padT + 8, by - 4).toFixed(1), "text-anchor": "middle", class: "chart-label" },
            count
          )
        );
      }
      svg.appendChild(
        svgEl("text", { x: (padL + b * bw).toFixed(1), y: padT + plotH + 14, "text-anchor": "middle", class: "chart-label--muted" }, b * 2)
      );
    }
    svg.appendChild(svgEl("text", { x: W - padR, y: padT + plotH + 14, "text-anchor": "middle", class: "chart-label--muted" }, "20"));

    // Repères Moyenne & Médiane
    var meanX = padL + (Math.min(20, Math.max(0, mean)) / 20) * plotW;
    var medX = padL + (Math.min(20, Math.max(0, median)) / 20) * plotW;
    var meanLine = svgEl("line", { x1: meanX.toFixed(1), y1: padT, x2: meanX.toFixed(1), y2: padT + plotH, class: "chart-line--mean" });
    meanLine.appendChild(svgEl("title", null, "Moyenne : " + fmtNum(mean, 2) + "/20"));
    svg.appendChild(meanLine);

    var medLine = svgEl("line", { x1: medX.toFixed(1), y1: padT, x2: medX.toFixed(1), y2: padT + plotH, class: "chart-line--median" });
    medLine.appendChild(svgEl("title", null, "Médiane : " + fmtNum(median, 2) + "/20"));
    svg.appendChild(medLine);

    // Légende
    svg.appendChild(svgEl("line", { x1: padL + 4, y1: 11, x2: padL + 20, y2: 11, class: "chart-line--mean" }));
    svg.appendChild(svgEl("text", { x: padL + 24, y: 15, class: "chart-label" }, "Moy. " + fmtNum(mean, 2)));
    svg.appendChild(svgEl("line", { x1: padL + 108, y1: 11, x2: padL + 124, y2: 11, class: "chart-line--median" }));
    svg.appendChild(svgEl("text", { x: padL + 128, y: 15, class: "chart-label" }, "Méd. " + fmtNum(median, 2)));

    container.replaceChildren(svg);
  }

  function renderClassEvolutionChart(container, data) {
    if (!container) {
      return;
    }
    var evals = (data && data.evaluations ? data.evaluations : []).filter(function (ev) {
      return ev.class_mean_20 !== null && ev.class_mean_20 !== undefined && !isNaN(ev.class_mean_20);
    });
    if (!evals.length) {
      renderEmptyChart(container, "Aucune évaluation corrigée.");
      return;
    }

    var W = 460;
    var H = 185;
    var padL = 32;
    var padR = 18;
    var padT = 22;
    var padB = 30;
    var plotW = W - padL - padR;
    var plotH = H - padT - padB;

    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, class: "chart-svg" });

    [0, 5, 10, 15, 20].forEach(function (tick) {
      var gy = padT + plotH - (tick / 20) * plotH;
      svg.appendChild(svgEl("line", { x1: padL, y1: gy, x2: W - padR, y2: gy, class: "chart-grid" }));
      svg.appendChild(svgEl("text", { x: padL - 5, y: gy + 4, "text-anchor": "end", class: "chart-label--muted" }, tick));
    });

    svg.appendChild(svgEl("line", { x1: padL, y1: padT, x2: padL, y2: padT + plotH, class: "chart-axis" }));
    svg.appendChild(svgEl("line", { x1: padL, y1: padT + plotH, x2: W - padR, y2: padT + plotH, class: "chart-axis" }));

    var n = evals.length;
    var pts = evals.map(function (ev, idx) {
      var x = n === 1 ? padL + plotW / 2 : padL + (idx / (n - 1)) * plotW;
      var y = padT + plotH - (Math.min(20, Math.max(0, Number(ev.class_mean_20))) / 20) * plotH;
      return { x: x, y: y, ev: ev };
    });

    if (pts.length >= 2) {
      var poly = pts
        .map(function (p) {
          return p.x.toFixed(1) + "," + p.y.toFixed(1);
        })
        .join(" ");
      svg.appendChild(svgEl("polyline", { points: poly, class: "chart-line--student" }));
    }

    pts.forEach(function (p) {
      var dot = svgEl("circle", { cx: p.x.toFixed(1), cy: p.y.toFixed(1), r: 4.2, class: "chart-dot--student" });
      dot.appendChild(svgEl("title", null, p.ev.name + " (" + (p.ev.date || "") + ") : " + fmtNum(p.ev.class_mean_20, 2) + "/20"));
      svg.appendChild(dot);
      svg.appendChild(
        svgEl("text", { x: p.x.toFixed(1), y: Math.max(padT + 8, p.y - 8).toFixed(1), "text-anchor": "middle", class: "chart-label--bold" }, fmtNum(p.ev.class_mean_20, 1))
      );
      var lbl = (p.ev.name || "").length > 11 ? p.ev.name.slice(0, 10) + "…" : p.ev.name || "";
      svg.appendChild(svgEl("text", { x: p.x.toFixed(1), y: padT + plotH + 15, "text-anchor": "middle", class: "chart-label--muted" }, lbl));
    });

    container.replaceChildren(svg);
  }

  function renderStudentChart(container, student) {
    if (!container) {
      return;
    }
    var history = student && student.history ? student.history : [];
    if (!history.length) {
      renderEmptyChart(container, "Aucune évaluation pour cet élève.");
      return;
    }

    var W = 420;
    var H = 195;
    var padL = 30;
    var padR = 16;
    var padT = 26;
    var padB = 30;
    var plotW = W - padL - padR;
    var plotH = H - padT - padB;

    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, class: "chart-svg" });

    [0, 5, 10, 15, 20].forEach(function (tick) {
      var gy = padT + plotH - (tick / 20) * plotH;
      svg.appendChild(svgEl("line", { x1: padL, y1: gy, x2: W - padR, y2: gy, class: "chart-grid" }));
      svg.appendChild(svgEl("text", { x: padL - 5, y: gy + 4, "text-anchor": "end", class: "chart-label--muted" }, tick));
    });

    svg.appendChild(svgEl("line", { x1: padL, y1: padT, x2: padL, y2: padT + plotH, class: "chart-axis" }));
    svg.appendChild(svgEl("line", { x1: padL, y1: padT + plotH, x2: W - padR, y2: padT + plotH, class: "chart-axis" }));

    var n = history.length;
    function xAt(idx) {
      return n === 1 ? padL + plotW / 2 : padL + (idx / (n - 1)) * plotW;
    }
    function yAt(val) {
      return padT + plotH - (Math.min(20, Math.max(0, Number(val))) / 20) * plotH;
    }

    // Courbe moyenne classe
    var clsPts = [];
    history.forEach(function (h, idx) {
      if (h.class_mean_20 !== null && h.class_mean_20 !== undefined && !isNaN(h.class_mean_20)) {
        clsPts.push({ x: xAt(idx), y: yAt(h.class_mean_20), h: h });
      }
    });
    if (clsPts.length >= 2) {
      svg.appendChild(
        svgEl("polyline", {
          points: clsPts
            .map(function (p) {
              return p.x.toFixed(1) + "," + p.y.toFixed(1);
            })
            .join(" "),
          class: "chart-line--class",
        })
      );
    }
    clsPts.forEach(function (p) {
      var cdot = svgEl("circle", { cx: p.x.toFixed(1), cy: p.y.toFixed(1), r: 3, class: "chart-dot--class" });
      cdot.appendChild(svgEl("title", null, p.h.eval_name + " — Moy. classe : " + fmtNum(p.h.class_mean_20, 2) + "/20"));
      svg.appendChild(cdot);
    });

    // Courbe élève
    var stuPts = [];
    history.forEach(function (h, idx) {
      if (!h.absent && h.note_20 !== null && h.note_20 !== undefined && !isNaN(h.note_20)) {
        stuPts.push({ x: xAt(idx), y: yAt(h.note_20), h: h });
      }
    });
    if (stuPts.length >= 2) {
      svg.appendChild(
        svgEl("polyline", {
          points: stuPts
            .map(function (p) {
              return p.x.toFixed(1) + "," + p.y.toFixed(1);
            })
            .join(" "),
          class: "chart-line--student",
        })
      );
    }
    stuPts.forEach(function (p) {
      var sdot = svgEl("circle", { cx: p.x.toFixed(1), cy: p.y.toFixed(1), r: 4.5, class: "chart-dot--student" });
      var rawTag = fmtNum(p.h.grade, 1) + "/" + fmtNum(p.h.grade_max, 0);
      sdot.appendChild(svgEl("title", null, p.h.eval_name + " : " + rawTag + " (" + fmtNum(p.h.note_20, 2) + "/20)"));
      svg.appendChild(sdot);
      svg.appendChild(
        svgEl("text", { x: p.x.toFixed(1), y: Math.max(padT + 8, p.y - 8).toFixed(1), "text-anchor": "middle", class: "chart-label--bold" }, fmtNum(p.h.note_20, 1))
      );
    });

    // Labels X
    history.forEach(function (h, idx) {
      var lbl = (h.eval_name || "").length > 10 ? h.eval_name.slice(0, 9) + "…" : h.eval_name || "";
      svg.appendChild(svgEl("text", { x: xAt(idx).toFixed(1), y: padT + plotH + 15, "text-anchor": "middle", class: "chart-label--muted" }, lbl));
    });

    // Légende
    svg.appendChild(svgEl("line", { x1: padL + 4, y1: 11, x2: padL + 22, y2: 11, class: "chart-line--student" }));
    svg.appendChild(svgEl("text", { x: padL + 26, y: 15, class: "chart-label" }, "Élève (/20)"));
    svg.appendChild(svgEl("line", { x1: padL + 115, y1: 11, x2: padL + 133, y2: 11, class: "chart-line--class" }));
    svg.appendChild(svgEl("text", { x: padL + 137, y: 15, class: "chart-label" }, "Moy. classe (/20)"));

    container.replaceChildren(svg);
  }

  function renderSkillsChart(container, skills) {
    if (!container) {
      return;
    }
    if (!skills || !skills.length) {
      renderEmptyChart(container, "Aucune compétence évaluée.");
      return;
    }

    var rowH = 24;
    var padL = 210;
    var padR = 46;
    var padT = 18;
    var padB = 22;
    var W = 680;
    var plotW = W - padL - padR;
    var plotH = skills.length * rowH;
    var H = padT + plotH + padB;

    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, class: "chart-svg" });

    // Seuils 40% et 70%
    [0, 40, 70, 100].forEach(function (pct) {
      var gx = padL + (pct / 100) * plotW;
      var cls = pct === 40 || pct === 70 ? "chart-line--threshold" : "chart-grid";
      svg.appendChild(svgEl("line", { x1: gx.toFixed(1), y1: padT, x2: gx.toFixed(1), y2: padT + plotH, class: cls }));
      svg.appendChild(svgEl("text", { x: gx.toFixed(1), y: padT + plotH + 14, "text-anchor": "middle", class: "chart-label--muted" }, pct + " %"));
    });

    skills.forEach(function (sk, idx) {
      var rate = Math.min(100, Math.max(0, Number(sk.rate || 0)));
      var y = padT + idx * rowH;
      var barH = 15;
      var by = y + (rowH - barH) / 2;
      var bw = (rate / 100) * plotW;
      var lbl = sk.label || sk.skill_id;
      var shortLbl = lbl.length > 30 ? lbl.slice(0, 29) + "…" : lbl;

      var txt = svgEl("text", { x: padL - 8, y: y + rowH / 2 + 4, "text-anchor": "end", class: "chart-label" }, shortLbl);
      txt.appendChild(svgEl("title", null, lbl + " (" + fmtNum(rate, 1) + " %, " + sk.attempts + " essais)"));
      svg.appendChild(txt);

      var barCls = rate >= 70 ? "chart-bar--ok" : rate >= 40 ? "chart-bar--partial" : "chart-bar--ko";
      var rect = svgEl("rect", {
        x: padL,
        y: by.toFixed(1),
        width: Math.max(2, bw).toFixed(1),
        height: barH,
        rx: 3,
        class: barCls,
      });
      rect.appendChild(svgEl("title", null, lbl + " : " + fmtNum(rate, 1) + " % (" + sk.attempts + " essais)"));
      svg.appendChild(rect);

      svg.appendChild(
        svgEl("text", { x: (padL + bw + 6).toFixed(1), y: y + rowH / 2 + 4, class: "chart-label--bold" }, fmtNum(rate, 0) + " %")
      );
    });

    container.replaceChildren(svg);
  }

  function renderQuestionsChart(container, questions) {
    if (!container) {
      return;
    }
    var scored = (questions || []).filter(function (q) {
      return q.rate !== null && q.rate !== undefined && !isNaN(q.rate);
    });
    if (!scored.length) {
      renderEmptyChart(container, "Aucune question corrigée pour cette sélection.");
      return;
    }
    var slice = scored
      .slice()
      .sort(function (a, b) {
        return Number(a.rate) - Number(b.rate);
      })
      .slice(0, 20);

    var mapped = slice.map(function (q) {
      return {
        skill_id: q.qid,
        label: q.qid + (q.skill_label ? " · " + q.skill_label : ""),
        rate: q.rate,
        attempts: q.attempts,
      };
    });
    renderSkillsChart(container, mapped);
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
        questionsData: null,
        questionQuery: "",
        questionSortKey: "rate",
        questionSortAsc: true,
        selectedStudentId: "",
        sortKey: "name",
        sortAsc: true,
        remediationSel: null,
        remediationBusy: false,
        remediationReady: false,
        remediationMessage: "",
        remediationUrl: "#",
        remediationCorrigeUrl: "#",
        groupsData: null,
        groupsEdit: [],
        groupsEval: "latest",
        groupsDirty: false,
        groupsBusy: false,
        groupsLoading: false,
        groupsMessage: "",
        groupPreviews: {},
        aiEngine: "ollama",
        aiBusy: false,
        aiMessage: "",
        lotBusy: false,
        lotPct: 0,
        lotMessage: "",
        lotResult: null,
        sheetEngine: "ollama",
        sheetBusy: false,
        sheetBusyGid: "",
        sheetMessage: "",
        sheetResults: {},
        lotSource: "bank",
        bankBusy: false,
        bankMessage: "",
        remEleaOpen: false,
        remEleaBusy: false,
        remEleaPct: 0,
        remEleaMessage: "",
        remEleaAssignUrl: "",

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
          this._resetGroupsState();
          if (this.classe) {
            this.loadAll();
          } else {
            this.data = null;
            this.skillsData = null;
            this.questionsData = null;
          }
        },

        onSubjectChange: function () {
          var sel = this.$refs.subjectSelect;
          this.subject = sel ? sel.value : "Toutes";
          this.selectedStudentId = "";
          this._resetGroupsState();
          if (this.classe) {
            this.loadAll();
          }
        },

        onProjectionChange: function () {
          var box = this.$refs.projectionCheck;
          this.projection = Boolean(box && box.checked);
          this.selectedStudentId = "";
          if (this.projection && this.view === "groups") {
            this.view = "notes";
          }
          if (this.classe) {
            this.loadAll();
          }
        },

        showNotes: function () {
          var self = this;
          this.view = "notes";
          this.$nextTick(function () {
            self._renderClassCharts();
            self._renderStudentChart();
          });
        },

        showSkills: function () {
          var self = this;
          this.view = "skills";
          if (this.classe && !this.skillsData) {
            this.loadSkills();
          } else {
            this.$nextTick(function () {
              self._renderSkillsChart();
            });
          }
        },

        showQuestions: function () {
          var self = this;
          this.view = "questions";
          if (this.classe && !this.questionsData) {
            this.loadQuestions();
          } else {
            this.$nextTick(function () {
              self._renderQuestionsChart();
            });
          }
        },

        showGroups: function () {
          if (this.projection) {
            return;
          }
          this.view = "groups";
          if (this.classe && !this.groupsData) {
            this.loadGroups();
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
              self.$nextTick(function () {
                self._renderClassCharts();
                self._renderStudentChart();
              });
              if (self.view === "skills") {
                self.loadSkills();
              } else {
                self.skillsData = null;
              }
              if (self.view === "questions") {
                self.loadQuestions();
              } else {
                self.questionsData = null;
              }
              if (self.view === "groups") {
                self.loadGroups();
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
              self.$nextTick(function () {
                self._renderSkillsChart();
              });
            })
            .catch(function (err) {
              self.errorMessage = err && err.message ? err.message : "Erreur de chargement des compétences.";
            });
        },

        loadQuestions: function () {
          var self = this;
          var base = "/api/suivi/classes/" + encodeURIComponent(this.classe) + "/questions";
          var qs = this.subject && this.subject !== "Toutes" ? "?subject=" + encodeURIComponent(this.subject) : "";
          fetchJson(base + qs)
            .then(function (payload) {
              self.questionsData = payload;
              self.$nextTick(function () {
                self._renderQuestionsChart();
              });
            })
            .catch(function (err) {
              self.errorMessage = err && err.message ? err.message : "Erreur de chargement des questions.";
            });
        },

        onQuestionSearch: function () {
          var self = this;
          var inp = this.$refs.questionSearch;
          this.questionQuery = inp ? inp.value.trim().toLowerCase() : "";
          this.$nextTick(function () {
            self._renderQuestionsChart();
          });
        },

        _setQuestionSort: function (key) {
          if (this.questionSortKey === key) {
            this.questionSortAsc = !this.questionSortAsc;
          } else {
            this.questionSortKey = key;
            this.questionSortAsc = key === "rate" || key === "qid";
          }
        },
        sortQuestionsByRate: function () {
          this._setQuestionSort("rate");
        },
        sortQuestionsByDate: function () {
          this._setQuestionSort("date");
        },
        sortQuestionsByCount: function () {
          this._setQuestionSort("count");
        },
        sortQuestionsById: function () {
          this._setQuestionSort("qid");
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
          var self = this;
          var row = event && event.currentTarget;
          var sid = row ? row.getAttribute("data-sid") : "";
          if (sid) {
            this.selectedStudentId = sid;
            this.$nextTick(function () {
              self._renderStudentChart();
            });
          }
        },

        _renderClassCharts: function () {
          if (!this.data) {
            return;
          }
          renderDistChart(this.$refs.distChart, this.data);
          renderClassEvolutionChart(this.$refs.classEvolutionChart, this.data);
        },

        _renderStudentChart: function () {
          var st = this._selectedStudent;
          if (st) {
            renderStudentChart(this.$refs.studentChart, st);
          }
        },

        _renderSkillsChart: function () {
          if (this.skillsData && this.skillsData.skills) {
            renderSkillsChart(this.$refs.skillsChart, this.skillsData.skills);
          }
        },

        _renderQuestionsChart: function () {
          renderQuestionsChart(this.$refs.questionsChart, this._filteredQuestions());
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
        get isNotesWithEvals() {
          return this.isNotesView && this.hasEvaluations;
        },
        get isSkillsView() {
          return this.hasData && this.view === "skills";
        },
        get isQuestionsView() {
          return this.hasData && this.view === "questions";
        },
        get notesTabClass() {
          return this.view === "notes" ? "seg__btn--active" : "";
        },
        get skillsTabClass() {
          return this.view === "skills" ? "seg__btn--active" : "";
        },
        get questionsTabClass() {
          return this.view === "questions" ? "seg__btn--active" : "";
        },
        get questionsTabSelected() {
          return this.view === "questions" ? "true" : "false";
        },
        get groupsTabClass() {
          return this.view === "groups" ? "seg__btn--active" : "";
        },
        get groupsTabSelected() {
          return this.view === "groups" ? "true" : "false";
        },
        get canShowGroups() {
          return !this.projection;
        },
        get isGroupsView() {
          return this.hasData && this.view === "groups" && !this.projection;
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

        /* ------------------------------------------------ questions posées */
        _filteredQuestions: function () {
          var list = this.questionsData && this.questionsData.questions ? this.questionsData.questions : [];
          var q = this.questionQuery;
          if (!q) {
            return list;
          }
          return list.filter(function (item) {
            var hay = [
              item.qid || "",
              item.theme || "",
              item.skill_label || "",
              item.prompt || "",
              (item.evaluations || [])
                .map(function (e) {
                  return (e.name || "") + " " + (e.date || "");
                })
                .join(" "),
            ]
              .join(" ")
              .toLowerCase();
            return hay.indexOf(q) !== -1;
          });
        },
        get hasQuestions() {
          return this._filteredQuestions().length > 0;
        },
        get noQuestions() {
          return this.isQuestionsView && this.questionsData !== null && !this.hasQuestions;
        },
        get hasScoredQuestions() {
          return this._filteredQuestions().some(function (item) {
            return item.rate !== null && item.rate !== undefined;
          });
        },
        get questionsCountBadge() {
          var total = this.questionsData ? this.questionsData.question_count || 0 : 0;
          var shown = this._filteredQuestions().length;
          return shown === total ? total + " question(s)" : shown + " / " + total + " question(s)";
        },
        get sortedQuestions() {
          var key = this.questionSortKey;
          var asc = this.questionSortAsc;
          var list = this._filteredQuestions().slice();
          list.sort(function (a, b) {
            var cmp = 0;
            if (key === "rate") {
              var ra = a.rate === null || a.rate === undefined ? (asc ? 999 : -1) : Number(a.rate);
              var rb = b.rate === null || b.rate === undefined ? (asc ? 999 : -1) : Number(b.rate);
              cmp = ra - rb;
            } else if (key === "date") {
              cmp = (a.last_date || "").localeCompare(b.last_date || "");
            } else if (key === "count") {
              cmp = (a.eval_count || 0) - (b.eval_count || 0);
            } else {
              cmp = (a.qid || "").localeCompare(b.qid || "");
            }
            if (cmp === 0) {
              cmp = (a.qid || "").localeCompare(b.qid || "");
            }
            return asc ? cmp : -cmp;
          });
          return list.map(function (item) {
            var evals = item.evaluations || [];
            var evalNames = evals.map(function (e) {
              return (e.date ? e.date + " · " : "") + e.name;
            });
            var summary =
              evalNames.length <= 2
                ? evalNames.join(", ")
                : evalNames.slice(0, 2).join(", ") + " +" + (evalNames.length - 2);
            return {
              qid: item.qid,
              hasPrompt: Boolean(item.prompt),
              prompt: item.prompt || "",
              skillLabel: item.skill_label || item.qid,
              hasTheme: Boolean(item.theme && item.theme !== item.skill_label),
              theme: item.theme || "",
              eval_count: item.eval_count || 0,
              lastDateLabel: item.last_date || "—",
              evalsSummary: summary || "—",
              evalsTooltip: evalNames.join("\n"),
              attempts: item.attempts || 0,
              heat_class: item.heat_class,
              rateLabel: item.rate === null || item.rate === undefined ? "—" : fmtNum(item.rate, 0) + " %",
            };
          });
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

        /* ------------------------------------------------ groupes de besoins */
        _resetGroupsState: function () {
          this.groupsData = null;
          this.groupsEdit = [];
          this.groupsEval = "latest";
          this.groupsDirty = false;
          this.groupsMessage = "";
          this.groupPreviews = {};
          this.lotResult = null;
          this.lotMessage = "";
          this.aiMessage = "";
          this.sheetResults = {};
          this.sheetMessage = "";
          this.bankMessage = "";
          this.remEleaOpen = false;
          this.remEleaMessage = "";
          this.remEleaAssignUrl = "";
        },
        _groupsQuery: function () {
          var params = ["eval=" + encodeURIComponent(this.groupsEval || "latest")];
          if (this.subject && this.subject !== "Toutes") {
            params.push("subject=" + encodeURIComponent(this.subject));
          }
          return "?" + params.join("&");
        },
        _groupsBase: function () {
          return "/api/suivi/classes/" + encodeURIComponent(this.classe) + "/remediation";
        },
        _groupsBody: function (extra) {
          var body = {
            subject: this.subject && this.subject !== "Toutes" ? this.subject : null,
            eval: this.groupsEval || "latest",
          };
          Object.keys(extra || {}).forEach(function (k) {
            body[k] = extra[k];
          });
          return body;
        },
        _applyGroups: function (payload) {
          this.groupsData = payload;
          this.groupsEdit = (payload.groups || []).map(function (g) {
            return {
              id: g.id,
              name: g.name,
              kind: g.kind,
              skill_ids: (g.skill_ids || []).slice(),
              student_ids: (g.student_ids || []).slice(),
              ai_variant_ids: (g.ai_variant_ids || []).slice(),
            };
          });
          this.groupsDirty = false;
          this.groupPreviews = {};
        },
        loadGroups: function () {
          var self = this;
          if (!this.classe) {
            return;
          }
          this.groupsLoading = true;
          this.groupsMessage = "";
          fetchJson(this._groupsBase() + "/groupes" + this._groupsQuery())
            .then(function (payload) {
              self._applyGroups(payload);
            })
            .catch(function (err) {
              self.groupsData = null;
              self.groupsEdit = [];
              self.groupsMessage = err && err.message ? err.message : "Erreur de chargement des groupes.";
            })
            .finally(function () {
              self.groupsLoading = false;
            });
        },
        onGroupsEvalChange: function () {
          var sel = this.$refs.groupsEvalSelect;
          this.groupsEval = sel ? sel.value : "latest";
          this.lotResult = null;
          this.loadGroups();
        },
        get groupsEvalOptions() {
          var current = this.groupsEval;
          var evals = (this.groupsData && this.groupsData.evaluations) || [];
          var latestName = evals.length ? evals[0].name : "";
          var opts = [
            {
              value: "latest",
              label: "Dernière évaluation" + (latestName ? " (" + latestName + ")" : ""),
              selected: current === "latest",
            },
          ];
          evals.forEach(function (ev) {
            opts.push({ value: ev.name, label: ev.name, selected: current === ev.name });
          });
          opts.push({ value: "all", label: "Cumul de toutes les évaluations", selected: current === "all" });
          return opts;
        },
        get groupsScopeBadge() {
          return this.groupsData ? this.groupsData.scope_label : "";
        },
        get groupsLevelBadge() {
          return this.groupsData && this.groupsData.level ? "Niveau " + this.groupsData.level : "";
        },
        get groupsModeBadge() {
          if (!this.groupsData) {
            return "";
          }
          if (this.groupsDirty) {
            return "Modifications non enregistrées";
          }
          return this.groupsData.customized ? "Groupes personnalisés" : "Groupes automatiques";
        },
        get groupsSaveDisabled() {
          return this.groupsBusy || !this.groupsDirty;
        },
        get noGroups() {
          return Boolean(this.groupsData) && !this.groupsLoading && this.groupsEdit.length === 0;
        },
        get _studentLabels() {
          var map = {};
          ((this.groupsData && this.groupsData.students) || []).forEach(function (st) {
            map[st.id] = st.display_name;
          });
          return map;
        },
        get _skillMap() {
          var map = {};
          ((this.groupsData && this.groupsData.skills) || []).forEach(function (sk) {
            map[sk.skill_id] = sk;
          });
          return map;
        },
        get _studentRates() {
          var map = {};
          ((this.groupsData && this.groupsData.groups) || []).forEach(function (g) {
            (g.members || []).forEach(function (m) {
              map[m.id] = m.rates || {};
            });
          });
          return map;
        },
        get _variantMap() {
          var map = {};
          ((this.groupsData && this.groupsData.ai_variants) || []).forEach(function (v) {
            map[v.id] = v;
          });
          return map;
        },
        _moveOptions: function (sid, currentGid) {
          var opts = [{ key: sid + ":none", value: "", label: "— Sans groupe —", selected: !currentGid }];
          this.groupsEdit.forEach(function (g) {
            opts.push({ key: sid + ":" + g.id, value: g.id, label: "→ " + g.name, selected: g.id === currentGid });
          });
          return opts;
        },
        get _storedSheets() {
          var map = {};
          ((this.groupsData && this.groupsData.groups) || []).forEach(function (g) {
            if (g.ai_sheet) {
              map[g.id] = g.ai_sheet;
            }
          });
          return map;
        },
        _sheetView: function (gid, stored) {
          var fresh = this.sheetResults[gid];
          var src = fresh || stored;
          if (!src) {
            return { hasSheet: false, fiche_url: "#", corrige_url: "#", hasFiche: false, hasCorrige: false,
              label: "", warning: "", exercises: [], hasExercises: false };
          }
          var exercises = (fresh && fresh.exercises) || [];
          var valid = fresh
            ? exercises.filter(function (e) {
                return e.valid;
              }).length
            : src.valid_count || 0;
          var total = fresh ? exercises.length : src.count || 0;
          var label = "🤖 Fiche 100 % IA : " + valid + "/" + total + " exercice(s) validé(s)";
          if (src.has_memo) {
            label += " · mémo inclus";
          }
          return {
            hasSheet: true,
            fiche_url: src.fiche_url || "#",
            corrige_url: src.corrige_url || "#",
            hasFiche: Boolean(src.fiche_url),
            hasCorrige: Boolean(src.corrige_url),
            label: label,
            warning: (fresh && fresh.warning) || "",
            exercises: exercises.map(function (e) {
              return {
                key: gid + ":x:" + e.id,
                preview: e.preview || e.id,
                badge: e.valid ? "✓ LaTeX valide" : "✗ Rejeté",
                badgeCls: e.valid ? "badge--ok" : "badge--ko",
                error: e.valid ? "" : e.error || "",
              };
            }),
            hasExercises: exercises.length > 0,
          };
        },
        get groupCards() {
          var self = this;
          var stored = this._storedSheets;
          var labels = this._studentLabels;
          var skillMap = this._skillMap;
          var rates = this._studentRates;
          var variants = this._variantMap;
          var allSkills = (this.groupsData && this.groupsData.skills) || [];
          return this.groupsEdit.map(function (g) {
            var preview = self.groupPreviews[g.id];
            var members = g.student_ids.map(function (sid) {
              var r = rates[sid] || {};
              var vals = g.skill_ids
                .map(function (k) {
                  return r[k];
                })
                .filter(function (v) {
                  return v !== null && v !== undefined;
                });
              var avg = vals.length
                ? vals.reduce(function (a, b) {
                    return a + b;
                  }, 0) / vals.length
                : null;
              return {
                key: g.id + ":" + sid,
                id: sid,
                display_name: labels[sid] || sid,
                rateLabel: avg === null ? "" : fmtNum(avg, 0) + " %",
                moveOptions: self._moveOptions(sid, g.id),
              };
            });
            var vlist = (g.ai_variant_ids || [])
              .filter(function (vid) {
                return Boolean(variants[vid]);
              })
              .map(function (vid) {
                return { key: g.id + ":" + vid, preview: variants[vid].preview || vid };
              });
            return {
              id: g.id,
              name: g.name,
              cardCls: "group-card--" + (g.kind || "custom"),
              kindLabel: KIND_LABELS[g.kind] || KIND_LABELS.custom,
              countLabel: g.student_ids.length + " élève(s)",
              skills: g.skill_ids.map(function (k) {
                return { key: g.id + ":" + k, label: (skillMap[k] && skillMap[k].label) || k };
              }),
              noSkills: g.skill_ids.length === 0,
              skillOptions: allSkills.map(function (sk) {
                return {
                  key: g.id + ":opt:" + sk.skill_id,
                  skill_id: sk.skill_id,
                  label: sk.label + " (" + fmtNum(sk.rate, 0) + " %)",
                  checked: g.skill_ids.indexOf(sk.skill_id) !== -1,
                };
              }),
              members: members,
              variants: vlist,
              hasVariants: vlist.length > 0,
              sheet: self._sheetView(g.id, stored[g.id]),
              sheetBtnLabel: self.sheetBusyGid === g.id ? "Conception IA…" : "🤖 Fiche 100 % IA",
              hasPreview: Boolean(preview && preview.length),
              previewEmpty: Boolean(preview && !preview.length),
              previewItems: (preview || []).map(function (it, idx) {
                return {
                  key: g.id + ":p:" + idx,
                  sourceLabel: it.source === "dynamic" ? "Tirage neuf" : "Banque",
                  preview: it.preview || it.qid,
                };
              }),
            };
          });
        },
        get unassignedStudents() {
          var self = this;
          if (!this.groupsData) {
            return [];
          }
          var assigned = {};
          this.groupsEdit.forEach(function (g) {
            g.student_ids.forEach(function (sid) {
              assigned[sid] = true;
            });
          });
          return (this.groupsData.students || [])
            .filter(function (st) {
              return !assigned[st.id];
            })
            .map(function (st) {
              return {
                key: "free:" + st.id,
                id: st.id,
                display_name: st.display_name,
                moveOptions: self._moveOptions(st.id, ""),
              };
            });
        },
        get hasUnassigned() {
          return this.unassignedStudents.length > 0;
        },
        _findGroup: function (gid) {
          for (var i = 0; i < this.groupsEdit.length; i += 1) {
            if (this.groupsEdit[i].id === gid) {
              return this.groupsEdit[i];
            }
          }
          return null;
        },
        _touchGroups: function () {
          this.groupsEdit = this.groupsEdit.slice();
          this.groupsDirty = true;
        },
        renameGroup: function (event) {
          var el = event && event.currentTarget;
          var grp = el ? this._findGroup(el.getAttribute("data-gid")) : null;
          var name = el ? String(el.value || "").trim().slice(0, 80) : "";
          if (grp && name) {
            grp.name = name;
            this._touchGroups();
          }
        },
        toggleGroupSkill: function (event) {
          var el = event && event.currentTarget;
          var grp = el ? this._findGroup(el.getAttribute("data-gid")) : null;
          var skill = el ? el.getAttribute("data-skill") : "";
          if (!grp || !skill) {
            return;
          }
          var idx = grp.skill_ids.indexOf(skill);
          if (el.checked && idx === -1) {
            if (grp.skill_ids.length >= 12) {
              el.checked = false;
              this.groupsMessage = "12 compétences maximum par groupe.";
              return;
            }
            grp.skill_ids.push(skill);
          } else if (!el.checked && idx !== -1) {
            grp.skill_ids.splice(idx, 1);
          }
          delete this.groupPreviews[grp.id];
          this._touchGroups();
        },
        moveStudent: function (event) {
          var el = event && event.currentTarget;
          var sid = el ? el.getAttribute("data-sid") : "";
          var target = el ? el.value : "";
          if (!sid) {
            return;
          }
          this.groupsEdit.forEach(function (g) {
            var idx = g.student_ids.indexOf(sid);
            if (idx !== -1) {
              g.student_ids.splice(idx, 1);
            }
          });
          var grp = target ? this._findGroup(target) : null;
          if (grp) {
            grp.student_ids.push(sid);
          }
          this._touchGroups();
        },
        addGroup: function () {
          if (this.groupsEdit.length >= 12) {
            this.groupsMessage = "12 groupes maximum.";
            return;
          }
          var gid = "custom-" + Date.now().toString(36);
          this.groupsEdit.push({
            id: gid,
            name: "Nouveau groupe " + (this.groupsEdit.length + 1),
            kind: "custom",
            skill_ids: [],
            student_ids: [],
            ai_variant_ids: [],
          });
          this._touchGroups();
        },
        deleteGroup: function (event) {
          var el = event && event.currentTarget;
          var gid = el ? el.getAttribute("data-gid") : "";
          this.groupsEdit = this.groupsEdit.filter(function (g) {
            return g.id !== gid;
          });
          delete this.groupPreviews[gid];
          this.groupsDirty = true;
        },
        saveGroups: function () {
          var self = this;
          if (!this.classe || this.groupsBusy) {
            return Promise.resolve(false);
          }
          this.groupsBusy = true;
          this.groupsMessage = "Enregistrement des groupes…";
          return sendJson(this._groupsBase() + "/groupes", "PUT", this._groupsBody({ groups: this.groupsEdit }))
            .then(function (payload) {
              self._applyGroups(payload);
              self.groupsMessage = "Groupes enregistrés (identifiants uniquement).";
              return true;
            })
            .catch(function (err) {
              self.groupsMessage = err && err.message ? err.message : "Échec de l'enregistrement.";
              return false;
            })
            .finally(function () {
              self.groupsBusy = false;
            });
        },
        resetGroups: function () {
          var self = this;
          if (!this.classe || this.groupsBusy) {
            return;
          }
          this.groupsBusy = true;
          sendJson(this._groupsBase() + "/groupes" + this._groupsQuery(), "DELETE")
            .then(function (payload) {
              self._applyGroups(payload);
              self.groupsMessage = "Groupes automatiques rétablis.";
            })
            .catch(function (err) {
              self.groupsMessage = err && err.message ? err.message : "Échec de la réinitialisation.";
            })
            .finally(function () {
              self.groupsBusy = false;
            });
        },
        previewGroup: function (event) {
          var self = this;
          var el = event && event.currentTarget;
          var grp = el ? this._findGroup(el.getAttribute("data-gid")) : null;
          if (!grp) {
            return;
          }
          if (!grp.skill_ids.length) {
            this.groupsMessage = "Ajoutez au moins une compétence à ce groupe.";
            return;
          }
          var countSel = this.$refs.lotCount;
          var formatSel = this.$refs.lotFormat;
          var gid = grp.id;
          sendJson(
            this._groupsBase() + "/apercu",
            "POST",
            this._groupsBody({
              skill_ids: grp.skill_ids.slice(0, 12),
              nb_questions: parseInt((countSel && countSel.value) || "6", 10) || 6,
              answer_format: (formatSel && formatSel.value) || "short",
            })
          )
            .then(function (data) {
              var next = {};
              Object.keys(self.groupPreviews).forEach(function (k) {
                next[k] = self.groupPreviews[k];
              });
              next[gid] = data.items || [];
              self.groupPreviews = next;
            })
            .catch(function (err) {
              self.groupsMessage = err && err.message ? err.message : "Aperçu impossible.";
            });
        },

        /* ------------------------------------------------ variantes IA (option explicite) */
        onAiEngineChange: function () {
          var sel = this.$refs.aiEngine;
          this.aiEngine = sel ? sel.value : "ollama";
        },
        get aiRemote() {
          return Boolean(REMOTE_ENGINES[this.aiEngine]);
        },
        get aiEngineBadge() {
          return this.aiRemote ? "Service en ligne : confirmation requise" : "100 % local";
        },
        get aiSkills() {
          if (!this.groupsData) {
            return [];
          }
          return (this.groupsData.skills || [])
            .filter(function (sk) {
              return sk.status !== "acquis" && sk.missed_qids && sk.missed_qids.length;
            })
            .slice(0, 8)
            .map(function (sk) {
              return {
                skill_id: sk.skill_id,
                label: sk.label,
                heat_class: sk.heat_class,
                rateLabel: fmtNum(sk.rate, 0) + " %",
                qids: sk.missed_qids.slice(0, 4).map(function (q) {
                  return { key: sk.skill_id + ":" + q, qid: q, label: "🤖 Variante de " + q };
                }),
              };
            });
        },
        get noAiSkills() {
          return Boolean(this.groupsData) && this.aiSkills.length === 0;
        },
        generateVariant: function (event) {
          var self = this;
          var el = event && event.currentTarget;
          var qid = el ? el.getAttribute("data-qid") : "";
          if (!qid || this.aiBusy) {
            return;
          }
          var consentBox = this.$refs.aiConsent;
          var consent = Boolean(consentBox && consentBox.checked);
          if (this.aiRemote && !consent) {
            this.aiMessage = "Cochez la confirmation avant tout envoi à un service d'IA en ligne.";
            return;
          }
          var countSel = this.$refs.aiCount;
          this.aiBusy = true;
          this.aiMessage = "Génération de variantes pour " + qid + "…";
          sendJson(
            this._groupsBase() + "/ia",
            "POST",
            this._groupsBody({
              qid: qid,
              count: parseInt((countSel && countSel.value) || "2", 10) || 2,
              engine: this.aiEngine,
              consent: consent,
            })
          )
            .then(function (data) {
              return listenJob(data.job_id, function (p) {
                if (p.message) {
                  self.aiMessage = p.message;
                }
              });
            })
            .then(function (result) {
              var list = result.variants || [];
              var ok = list.filter(function (v) {
                return v.valid;
              }).length;
              self.aiMessage = list.length + " variante(s) générée(s), " + ok + " valide(s). Ajoutez-les à un groupe puis enregistrez.";
              var keepEdit = self.groupsEdit;
              var dirty = self.groupsDirty;
              return fetchJson(self._groupsBase() + "/groupes" + self._groupsQuery()).then(function (payload) {
                self._applyGroups(payload);
                if (dirty) {
                  self.groupsEdit = keepEdit;
                  self.groupsDirty = true;
                }
              });
            })
            .catch(function (err) {
              self.aiMessage = err && err.message ? err.message : "Échec de la génération IA.";
            })
            .finally(function () {
              self.aiBusy = false;
            });
        },
        get aiVariants() {
          var self = this;
          var owner = {};
          this.groupsEdit.forEach(function (g) {
            (g.ai_variant_ids || []).forEach(function (vid) {
              owner[vid] = g.id;
            });
          });
          return ((this.groupsData && this.groupsData.ai_variants) || []).map(function (v) {
            var current = owner[v.id] || "";
            var opts = [{ key: v.id + ":none", value: "", label: "Non utilisée", selected: !current }];
            self.groupsEdit.forEach(function (g) {
              opts.push({ key: v.id + ":" + g.id, value: g.id, label: "→ " + g.name, selected: g.id === current });
            });
            var tag = v.origin === "sheet" ? "[Fiche IA] " : v.source_qid ? "[" + v.source_qid + "] " : "";
            return {
              key: "v:" + v.id,
              id: v.id,
              preview: tag + (v.preview || ""),
              canSave: Boolean(v.valid && !v.saved_qid),
              savedLabel: v.saved_qid ? "En banque : " + v.saved_qid : "",
              badge: v.valid ? "✓ LaTeX valide" : "✗ À revoir",
              badgeCls: v.valid ? "badge--ok" : "badge--ko",
              invalid: !v.valid,
              assignOptions: opts,
            };
          });
        },
        get hasAiVariants() {
          return this.aiVariants.length > 0;
        },
        assignVariant: function (event) {
          var el = event && event.currentTarget;
          var vid = el ? el.getAttribute("data-vid") : "";
          var target = el ? el.value : "";
          if (!vid) {
            return;
          }
          this.groupsEdit.forEach(function (g) {
            g.ai_variant_ids = (g.ai_variant_ids || []).filter(function (x) {
              return x !== vid;
            });
          });
          var grp = target ? this._findGroup(target) : null;
          if (grp) {
            grp.ai_variant_ids.push(vid);
          }
          this._touchGroups();
        },

        get defaultBankTheme() {
          var subj = this.subject && this.subject !== "Toutes" ? this.subject : "";
          var slug = String(subj || "remediation")
            .toLowerCase()
            .normalize("NFD")
            .replace(/[\u0300-\u036f]/g, "")
            .replace(/[^a-z0-9-]+/g, "-")
            .replace(/^-+|-+$/g, "");
          return (slug || "remediation") + (slug === "remediation" ? "-ia" : "-remediation");
        },
        saveVariantToBank: function (event) {
          var self = this;
          var el = event && event.currentTarget;
          var vid = el ? el.getAttribute("data-vid") : "";
          var themeInput = this.$refs.bankTheme;
          var theme = String((themeInput && themeInput.value) || "").trim().toLowerCase();
          if (!vid || this.bankBusy) {
            return;
          }
          if (!/^[a-z0-9][a-z0-9-]{1,59}$/.test(theme)) {
            this.bankMessage = "Thème invalide : minuscules, chiffres et tirets uniquement (préfixe de matière conseillé).";
            return;
          }
          this.bankBusy = true;
          this.bankMessage = "Enregistrement dans la banque…";
          sendJson(this._groupsBase() + "/ia/banque", "POST", this._groupsBody({ variant_id: vid, theme: theme }))
            .then(function (data) {
              self.bankMessage =
                "Exercice ajouté à la banque : " + data.level + "/" + data.subject + "/" + data.theme + ".tex (" + data.qid + ").";
              return self._refreshGroupsKeepEdit();
            })
            .catch(function (err) {
              self.bankMessage = err && err.message ? err.message : "Échec de l'enregistrement en banque.";
            })
            .finally(function () {
              self.bankBusy = false;
            });
        },
        _refreshGroupsKeepEdit: function () {
          var self = this;
          var keepEdit = this.groupsEdit;
          var dirty = this.groupsDirty;
          var keepPreviews = this.groupPreviews;
          return fetchJson(this._groupsBase() + "/groupes" + this._groupsQuery()).then(function (payload) {
            self._applyGroups(payload);
            self.groupPreviews = keepPreviews;
            if (dirty) {
              self.groupsEdit = keepEdit;
              self.groupsDirty = true;
            }
          });
        },

        /* ------------------------------------------------ fiche 100 % IA (option explicite) */
        onSheetEngineChange: function () {
          var sel = this.$refs.sheetEngine;
          this.sheetEngine = sel ? sel.value : "ollama";
        },
        get sheetRemote() {
          return Boolean(REMOTE_ENGINES[this.sheetEngine]);
        },
        get sheetEngineBadge() {
          return this.sheetRemote ? "Service en ligne : confirmation requise" : "100 % local";
        },
        onLotSourceChange: function () {
          var sel = this.$refs.lotSource;
          this.lotSource = sel && sel.value === "ai" ? "ai" : "bank";
        },
        get lotIsAi() {
          return this.lotSource === "ai";
        },
        _sheetOptions: function () {
          var consentBox = this.$refs.sheetConsent;
          var memoBox = this.$refs.sheetMemo;
          var consent = Boolean(consentBox && consentBox.checked);
          if (this.sheetRemote && !consent) {
            return { error: "Cochez la confirmation avant tout envoi à un service d'IA en ligne." };
          }
          return {
            source: "ai",
            engine: this.sheetEngine,
            consent: consent,
            include_memo: Boolean(memoBox ? memoBox.checked : true),
          };
        },
        _lotParams: function () {
          var countSel = this.$refs.lotCount;
          var formatSel = this.$refs.lotFormat;
          return {
            nb_questions: parseInt((countSel && countSel.value) || "6", 10) || 6,
            answer_format: (formatSel && formatSel.value) || "short",
          };
        },
        generateGroupSheet: function (event) {
          var self = this;
          var el = event && event.currentTarget;
          var grp = el ? this._findGroup(el.getAttribute("data-gid")) : null;
          if (!grp || this.sheetBusy || this.lotBusy) {
            return;
          }
          if (!grp.skill_ids.length) {
            this.groupsMessage = "Ajoutez au moins une compétence à ce groupe avant la fiche IA.";
            return;
          }
          var opts = this._sheetOptions();
          if (opts.error) {
            this.sheetMessage = opts.error;
            return;
          }
          var params = this._lotParams();
          var body = this._groupsBody({
            nb_questions: params.nb_questions,
            answer_format: params.answer_format,
            group_ids: [grp.id],
            source: opts.source,
            engine: opts.engine,
            consent: opts.consent,
            include_memo: opts.include_memo,
          });
          var gid = grp.id;
          this.sheetBusy = true;
          this.sheetBusyGid = gid;
          this.sheetMessage = "Fiche 100 % IA « " + grp.name + " » : préparation…";
          var ready = this.groupsDirty ? this.saveGroups() : Promise.resolve(true);
          ready
            .then(function (ok) {
              if (!ok) {
                throw new Error("Enregistrez d'abord des groupes valides.");
              }
              return sendJson(self._groupsBase() + "/lot", "POST", body);
            })
            .then(function (data) {
              return listenJob(data.job_id, function (p) {
                if (p.message) {
                  self.sheetMessage = p.message;
                }
              });
            })
            .then(function (result) {
              var next = {};
              Object.keys(self.sheetResults).forEach(function (k) {
                next[k] = self.sheetResults[k];
              });
              (result.groups || []).forEach(function (g) {
                next[g.id] = g;
              });
              self.sheetResults = next;
              self.sheetMessage = "Fiche 100 % IA prête (moteur : " + (result.engine || self.sheetEngine) + ").";
              return self._refreshGroupsKeepEdit();
            })
            .catch(function (err) {
              self.sheetMessage = err && err.message ? err.message : "Échec de la fiche 100 % IA.";
            })
            .finally(function () {
              self.sheetBusy = false;
              self.sheetBusyGid = "";
            });
        },

        /* ------------------------------------------------ lot PDF par groupe */
        get lotBtnLabel() {
          if (this.lotBusy) {
            return this.lotIsAi ? "Conception IA du lot…" : "Compilation du lot…";
          }
          return this.lotIsAi ? "🤖 Générer le lot 100 % IA" : "📦 Générer le lot PDF";
        },
        get hasLotResult() {
          return Boolean(this.lotResult);
        },
        get lotZipUrl() {
          return this.lotResult ? this.lotResult.zip_url : "#";
        },
        get lotRecapUrl() {
          return this.lotResult ? this.lotResult.recap_url : "#";
        },
        get lotGroups() {
          if (!this.lotResult) {
            return [];
          }
          return (this.lotResult.groups || []).map(function (g, idx) {
            return {
              key: "lot:" + idx,
              name: g.name,
              countLabel: g.count + " exercice(s)" + (g.source === "ai" ? " · 🤖 IA" : ""),
              fiche_url: g.fiche_url || "#",
              corrige_url: g.corrige_url || "#",
              hasFiche: Boolean(g.fiche_url),
              hasCorrige: Boolean(g.corrige_url),
              warning: g.warning || "",
            };
          });
        },
        generateLot: function () {
          var self = this;
          if (!this.classe || this.lotBusy || this.sheetBusy) {
            return;
          }
          var params = this._lotParams();
          var extra = { nb_questions: params.nb_questions, answer_format: params.answer_format };
          if (this.lotIsAi) {
            var opts = this._sheetOptions();
            if (opts.error) {
              this.lotMessage = opts.error;
              return;
            }
            extra.source = opts.source;
            extra.engine = opts.engine;
            extra.consent = opts.consent;
            extra.include_memo = opts.include_memo;
          }
          var isAi = this.lotIsAi;
          var body = this._groupsBody(extra);
          this.lotBusy = true;
          this.lotPct = 0;
          this.lotResult = null;
          this.lotMessage = "Préparation du lot…";
          var ready = this.groupsDirty ? this.saveGroups() : Promise.resolve(true);
          ready
            .then(function (ok) {
              if (!ok) {
                throw new Error("Enregistrez d'abord des groupes valides.");
              }
              return sendJson(self._groupsBase() + "/lot", "POST", body);
            })
            .then(function (data) {
              return listenJob(data.job_id, function (p) {
                self.lotPct = p.pct || 0;
                if (p.message) {
                  self.lotMessage = p.message;
                }
              });
            })
            .then(function (result) {
              self.lotResult = result;
              self.lotMessage = "Lot prêt (" + (result.groups || []).length + " groupe(s)).";
              if (isAi) {
                var next = {};
                (result.groups || []).forEach(function (g) {
                  next[g.id] = g;
                });
                self.sheetResults = next;
                return self._refreshGroupsKeepEdit();
              }
              return null;
            })
            .catch(function (err) {
              self.lotMessage = err && err.message ? err.message : "Échec de la génération du lot.";
            })
            .finally(function () {
              self.lotBusy = false;
            });
        },
        get remEleaHasAssignUrl() {
          return Boolean(this.remEleaAssignUrl);
        },
        openRemElea: function () {
          var self = this;
          if (!this.classe || !this.lotResult) {
            return;
          }
          this.remEleaOpen = true;
          this.remEleaMessage = "";
          fetchJson(this._groupsBase() + "/elea/config" + this._groupsQuery())
            .then(function (cfg) {
              if (self.$refs.remEleaUrl && !self.$refs.remEleaUrl.value && cfg.default_url) {
                self.$refs.remEleaUrl.value = cfg.default_url;
              }
              if (self.$refs.remEleaTitle && !self.$refs.remEleaTitle.value && cfg.suggested_title) {
                self.$refs.remEleaTitle.value = cfg.suggested_title;
              }
            })
            .catch(function () {});
        },
        closeRemElea: function () {
          this.remEleaOpen = false;
        },
        launchRemElea: function () {
          var self = this;
          if (!this.classe || !this.lotResult || !this.lotResult.lot_id || this.remEleaBusy) {
            return;
          }
          var url = (this.$refs.remEleaUrl && this.$refs.remEleaUrl.value || "").trim();
          var title = (this.$refs.remEleaTitle && this.$refs.remEleaTitle.value || "").trim();
          var section = (this.$refs.remEleaSection && this.$refs.remEleaSection.value || "").trim();
          var includeCorrige = !(this.$refs.remEleaCorrige && this.$refs.remEleaCorrige.checked === false);
          if (!url) {
            this.remEleaMessage = "Saisissez l'URL du cours ou du devoir Éléa.";
            return;
          }
          this.remEleaBusy = true;
          this.remEleaPct = 0;
          this.remEleaAssignUrl = "";
          this.remEleaMessage = "Connexion à Éléa…";
          var body = this._groupsBody({
            lot_id: this.lotResult.lot_id,
            target_url: url,
            create_title: title,
            section: section,
            include_corrige: includeCorrige,
          });
          sendJson(this._groupsBase() + "/elea/sync", "POST", body)
            .then(function (data) {
              return listenJob(data.job_id, function (p) {
                self.remEleaPct = p.pct || 0;
                if (p.message) {
                  self.remEleaMessage = p.message;
                }
              });
            })
            .then(function (res) {
              self.remEleaAssignUrl = res.assign_url || "";
              self.remEleaMessage =
                "Diffusion terminée : " +
                (res.pdfs_added || 0) +
                " fiche(s) envoyée(s) (" +
                (res.matched_count || 0) +
                "/" +
                (res.elea_total || 0) +
                " élève(s) apparié(s)).";
            })
            .catch(function (err) {
              self.remEleaMessage = err && err.message ? err.message : "Échec de la diffusion Éléa.";
            })
            .finally(function () {
              self.remEleaBusy = false;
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
