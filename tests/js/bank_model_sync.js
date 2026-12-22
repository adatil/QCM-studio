// SPDX-License-Identifier: AGPL-3.0-or-later
/*
 * Harnais Node (sans dépendance) du composant Alpine « bankManager » (web/static/js/bank.js).
 *
 * Simule la build @alpinejs/csp 3.14 où x-model n'écrit jamais dans l'état : l'état du composant reste
 * vide pendant que le DOM porte les saisies. Vérifie que les points d'entrée utilisateur relisent le DOM
 * (data-model) et que les appels internes ne relisent pas un DOM pas encore mis à jour.
 * Lancé par tests/test_web_bank.py ; sort avec un code ≠ 0 et un message en cas d'échec.
 */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const BANK_JS = process.env.BANK_JS || path.resolve(__dirname, "..", "..", "web", "static", "js", "bank.js");

const ALL_FACETS = {
  levels: ["1ere", "2nde"],
  subjects: ["hg", "maths", "nsi"],
  themes: [
    { subject: "maths", theme: "maths-automatismes" },
    { subject: "maths", theme: "maths-fonctions" },
    { subject: "nsi", theme: "nsi-listes" },
    { subject: "hg", theme: "hg-rome" },
  ],
  files: [{ relpath: "2nde/hg/hg-rome.tex" }],
  skills: [],
};

function element(attrs, props) {
  const el = {
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(attrs, name) ? attrs[name] : null;
    },
    focus() {},
    setSelectionRange() {},
  };
  return Object.assign(el, props || {});
}

function control(model, value, extra) {
  const props = extra && extra.type === "checkbox" ? { type: "checkbox", checked: Boolean(value) } : { value };
  return element({ "data-model": model }, Object.assign(props, extra || {}));
}

function container(children) {
  return element({}, {
    querySelectorAll(selector) {
      assert.equal(selector, "[data-model]");
      return children.filter((c) => c.getAttribute("data-model") !== null);
    },
  });
}

function loadFactory(calls, overrides) {
  let factory = null;
  let initCb = null;
  let maJobSeq = 0;
  calls.sources = [];
  function respond(url) {
    const ov = overrides || {};
    for (const prefix of Object.keys(ov)) {
      if (url.startsWith(prefix)) return typeof ov[prefix] === "function" ? ov[prefix](url) : ov[prefix];
    }
    if (url === "/api/banque/mathalea/generer") {
      maJobSeq += 1;
      return { job_id: "ma-job-" + maJobSeq, label: "Import MathALÉA" };
    }
    if (url.startsWith("/api/banque/facettes")) return ALL_FACETS;
    if (url.startsWith("/api/banque/questions")) return { questions: [], total: 0 };
    if (url === "/api/banque/ia/generer") return { job_id: "job-1", label: "IA" };
    if (url === "/api/banque/analyser") return { visual: null, raw_reason: "Question complexe." };
    if (url === "/api/banque/convertir") return { ok: true, latex: "", snippets: {} };
    if (url === "/api/confidentialite/etat") return { local_uniquement: false };
    if (url === "/api/banque/question") return { relpath: "2nde/hg/hg-rome.tex", qid: "x", latex: "", created: true };
    return {};
  }
  const ctx = {
    console,
    URLSearchParams,
    Promise,
    setTimeout,
    fetch(url, opts) {
      calls.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
      const data = respond(url);
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(data) });
    },
    EventSource: class {
      constructor(url) {
        this.url = url;
        this.closed = false;
        this.listeners = {};
        calls.sources.push(this);
      }
      addEventListener(type, cb) {
        this.listeners[type] = cb;
      }
      close() {
        this.closed = true;
      }
      emit(type, payload) {
        if (this.listeners[type]) this.listeners[type]({ data: JSON.stringify(payload) });
      }
    },
    CustomEvent: class {
      constructor(type, init) {
        this.type = type;
        this.detail = init && init.detail;
      }
    },
    document: {
      addEventListener(type, cb) {
        if (type === "alpine:init") initCb = cb;
      },
      dispatchEvent() {},
    },
    Alpine: {
      data(name, fn) {
        if (name === "bankManager") factory = fn;
      },
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(BANK_JS, "utf8"), ctx, { filename: BANK_JS });
  assert.ok(initCb, "bank.js doit s'enregistrer sur alpine:init");
  initCb();
  assert.ok(factory, "Alpine.data('bankManager') absent");
  return factory;
}

function makeComponent(refs, overrides) {
  const calls = [];
  const comp = loadFactory(calls, overrides)();
  comp.$refs = refs || {};
  comp.$nextTick = (fn) => fn();
  comp.allFacets = ALL_FACETS;
  comp.facets = ALL_FACETS;
  return { comp, calls };
}

/* Objets créés dans le contexte vm : autre realm (prototypes distincts) → comparaison sur leur forme JSON. */
const plain = (value) => JSON.parse(JSON.stringify(value));

const flush = async () => {
  for (let i = 0; i < 5; i += 1) await new Promise((r) => setTimeout(r, 0));
};

function aiPanel(values) {
  const v = Object.assign(
    {
      aiFormat: "qcm",
      aiLevelChoice: "",
      aiLevelCustom: "",
      aiSubjectChoice: "",
      aiSubjectCustom: "",
      aiThemeChoice: "",
      aiThemeCustom: "",
      aiTopic: "",
      aiValidate: true,
    },
    values
  );
  const children = Object.keys(v).map((k) =>
    control(k, v[k], k === "aiValidate" ? { type: "checkbox" } : undefined)
  );
  children.push(element({}, { value: "ignored-no-model" }));
  return container(children);
}

function aiRefs(values) {
  return {
    aiPanel: aiPanel(values),
    aiCount: element({ max: "50" }, { value: "3" }),
    aiEngine: element({}, { value: "ollama", options: [], selectedIndex: 0 }),
  };
}

const scenarios = {
  /* Bug signalé : sélections visibles à l'écran, état Alpine vide → la génération doit partir. */
  async generateReadsDomWhenStateIsStale() {
    const values = {
      aiLevelChoice: "2nde",
      aiSubjectChoice: "maths",
      aiThemeChoice: "maths-automatismes",
      aiTopic: "  calcul fractionnaire ",
    };
    const { comp, calls } = makeComponent(aiRefs(values));
    assert.equal(comp.aiTopic, "");
    comp.generateAi();
    await flush();
    const gen = calls.find((c) => c.url === "/api/banque/ia/generer");
    assert.ok(gen, "la requête de génération doit partir (message : " + comp.aiMessage + ")");
    assert.deepEqual(gen.body, {
      topic: "calcul fractionnaire",
      level: "2nde",
      subject: "maths",
      theme: "maths-automatismes",
      count: 3,
      answer_format: "qcm",
      engine: "ollama",
      validate_latex: true,
    });
    assert.deepEqual(plain(comp.aiTarget), { level: "2nde", subject: "maths" });
  },

  async generateWithNewTargetsUsesCustomInputs() {
    const values = {
      aiLevelChoice: "__new__",
      aiLevelCustom: " Terminale ",
      aiSubjectChoice: "__new__",
      aiSubjectCustom: "nsi",
      aiThemeChoice: "__new__",
      aiThemeCustom: "Calcul littéral",
      aiTopic: "x",
      aiValidate: false,
      aiFormat: "short",
    };
    const { comp, calls } = makeComponent(aiRefs(values));
    comp.generateAi();
    await flush();
    const body = calls.find((c) => c.url === "/api/banque/ia/generer").body;
    assert.equal(body.level, "Terminale");
    assert.equal(body.subject, "nsi");
    assert.equal(body.theme, "calcul-litteral");
    assert.equal(body.answer_format, "short");
    assert.equal(body.validate_latex, false);
  },

  async generateNamesOnlyMissingFields() {
    const { comp, calls } = makeComponent(
      aiRefs({ aiLevelChoice: "2nde", aiSubjectChoice: "maths", aiThemeChoice: "maths-automatismes" })
    );
    comp.generateAi();
    await flush();
    assert.equal(comp.aiMessage, "Renseignez le sujet / notion.");
    assert.ok(!calls.some((c) => c.url === "/api/banque/ia/generer"));
  },

  async aiFieldChangeKeepsTargetsConsistent() {
    const { comp } = makeComponent(aiRefs({}));
    comp.onAiFieldChange({ target: control("aiThemeChoice", "nsi-listes") });
    assert.equal(comp.aiThemeChoice, "nsi-listes");
    assert.equal(comp.aiSubjectChoice, "nsi", "discipline déduite du thème");
    comp.onAiFieldChange({ target: control("aiSubjectChoice", "maths") });
    assert.equal(comp.aiThemeChoice, "", "thème d'une autre discipline remis à zéro");
    comp.onAiFieldChange({ target: control("aiThemeChoice", "maths-automatismes") });
    assert.deepEqual(
      comp.aiThemes.filter((t) => t.selected).map((t) => t.theme),
      ["maths-automatismes"]
    );
    assert.deepEqual(
      comp.aiSubjectOptions.filter((o) => o.selected).map((o) => o.value),
      ["maths"]
    );
    comp.onAiFieldChange({ target: control("aiTopic", "fractions") });
    assert.equal(comp.aiTopic, "fractions");
    comp.onAiFieldChange({ target: control("aiValidate", false, { type: "checkbox" }) });
    assert.equal(comp.aiValidate, false);
    comp.onAiFieldChange({ target: control("aiSubjectChoice", "__new__") });
    assert.equal(comp.aiSubjectIsNew, true);
    assert.deepEqual(plain(comp.aiThemes), []);
    // Attribut data-model inconnu : jamais écrit dans l'état (pas d'écrasement de méthode).
    comp.syncField({ target: control("generateAi", "pirate") });
    assert.equal(typeof comp.generateAi, "function");
  },

  async openAiCopiesExplorerFilters() {
    const refs = aiRefs({});
    refs.aiTopicInput = element({}, { value: "" });
    const { comp } = makeComponent(refs);
    comp.fLevel = "2nde";
    comp.fSubject = "maths";
    comp.fTheme = "maths-fonctions";
    comp.openAi();
    await flush();
    assert.equal(comp.aiOpen, true);
    assert.equal(comp.aiLevelChoice, "2nde");
    assert.equal(comp.aiSubjectChoice, "maths");
    assert.equal(comp.aiThemeChoice, "maths-fonctions");
  },

  async searchReadsFiltersButResetDoesNot() {
    const filters = container([
      control("fLevel", "2nde"),
      control("fSubject", "maths"),
      control("fTheme", ""),
      control("fSkill", ""),
      control("fDiff", "3"),
      control("fFormat", ""),
      control("fText", " fraction "),
      control("fNoSkill", false, { type: "checkbox" }),
    ]);
    const { comp, calls } = makeComponent({ filters, fTextInput: element({}, {}) });
    comp.search();
    await flush();
    const url = calls.filter((c) => c.url.startsWith("/api/banque/questions")).pop().url;
    assert.match(url, /level=2nde/);
    assert.match(url, /subject=maths/);
    assert.match(url, /diff=3/);
    assert.match(url, /q=fraction/);
    // Réinitialiser : le DOM montre encore les anciens filtres (pas encore re-rendu) → ne pas les relire.
    comp.resetFilters();
    await flush();
    const after = calls.filter((c) => c.url.startsWith("/api/banque/questions")).pop().url;
    assert.doesNotMatch(after, /level=|subject=|diff=|q=/);
    assert.equal(comp.fLevel, "");
    // Le « change » du champ texte (blur) ne relance pas de recherche : son @input s'en charge.
    const before = calls.length;
    comp.onFilterChange({ target: comp.$refs.fTextInput });
    assert.equal(calls.length, before);
  },

  async editAiCardDoesNotReadStaleEditor() {
    const editorForm = container([control("rawLatex", ""), control("stem", "ancien")]);
    const { comp, calls } = makeComponent({ editorForm });
    const latex = "\\element{maths-automatismes}{\\begin{question}{q1} A ? \\end{question}}";
    comp.aiTarget = { level: "2nde", subject: "maths" };
    comp.aiCards = [{ key: "0::q1", id: "q1", theme: "maths-automatismes", latex, valid: true, saved: false }];
    comp.editAiCard({ currentTarget: element({ "data-key": "0::q1" }) });
    await flush();
    const analyse = calls.find((c) => c.url === "/api/banque/analyser");
    assert.ok(analyse, "l'analyse de la carte doit partir");
    assert.equal(analyse.body.latex, latex);
    assert.equal(comp.rawLatex, latex);
    assert.equal(comp.targetRelpath, "__new__");
    assert.equal(comp.newTheme, "maths-automatismes");
  },

  async saveReadsEditorForm() {
    const editorForm = container([
      control("targetRelpath", "2nde/hg/hg-rome.tex"),
      control("qId", ""),
      control("qType", "qcm"),
      control("stem", "Qui a fondé Rome ?"),
      control("metaSkill", " Situer "),
      control("metaLevels", "2nde, 1ere"),
      control("metaDiff", "2"),
      control("rawLatex", ""),
    ]);
    const { comp, calls } = makeComponent({ editorForm });
    comp.newQuestion();
    comp.save();
    await flush();
    const saved = calls.find((c) => c.url === "/api/banque/question");
    assert.ok(saved, "l'enregistrement doit partir (erreurs : " + comp.formErrors.join(" | ") + ")");
    assert.equal(saved.body.relpath, "2nde/hg/hg-rome.tex");
    assert.equal(saved.body.question.stem, "Qui a fondé Rome ?");
    assert.equal(saved.body.question.skill, "Situer");
    assert.deepEqual(saved.body.question.levels, ["2nde", "1ere"]);
    assert.equal(saved.body.question.diff, 2);
    assert.deepEqual(
      comp.fileOptionRows.filter((f) => f.selected).map((f) => f.relpath),
      ["2nde/hg/hg-rome.tex"]
    );
  },

  async selectMathaleaExerciseDoesNotPullStaleDom() {
    const mathaleaPanel = container([
      control("maTargetLevel", "2nde"),
      control("maTargetSubject", "maths"),
      control("maTargetTheme", ""),
      control("maCount", "3"),
      control("maValidate", false, { type: "checkbox" }),
      control("maRawTex", ""),
    ]);
    const { comp, calls } = makeComponent({ mathaleaPanel });
    comp.maExercises = [
      {
        uuid: "5df06",
        ref: "1A-A01-1",
        titre: "Amérique du Nord Spécialité",
        theme_code: "1A",
        theme_label: "Sujets 2026",
        bank_level: "1ere",
      },
    ];
    comp.selectMathaleaExercise({
      currentTarget: element({ "data-uuid": "5df06", "data-ref": "1A-A01-1" }),
    });
    await flush();
    const gen = calls.find((c) => c.url === "/api/banque/mathalea/generer");
    assert.ok(gen, "la génération MathALÉA doit partir dès le clic");
    assert.equal(gen.body.level, "1ere");
    assert.equal(gen.body.theme, "sujets-2026-ma");
    assert.doesNotMatch(gen.body.theme, /\d$/);
  },

  /* Élevé 1 : validation pdflatex activée par défaut. */
  async mathaleaValidateDefaultsToTrue() {
    const { comp, calls } = makeComponent({ mathaleaPanel: container([control("maCount", "2")]) });
    assert.equal(comp.maValidate, true);
    comp.maExercises = [maExercise("aaa11", "2F10-1")];
    comp.selectMathaleaExercise({ currentTarget: element({ "data-uuid": "aaa11", "data-ref": "2F10-1" }) });
    await flush();
    const gen = calls.find((c) => c.url === "/api/banque/mathalea/generer");
    assert.equal(gen.body.validate_latex, true);
  },

  /* Élevé 4 : clic rapide A → B, la réponse/les évènements de A ne doivent jamais écraser B. */
  async mathaleaRapidClicksIgnoreStaleJob() {
    const { comp, calls } = makeComponent({ mathaleaPanel: container([control("maCount", "2")]) });
    comp.maExercises = [maExercise("aaa11", "EXA"), maExercise("bbb22", "EXB")];
    comp.selectMathaleaExercise({ currentTarget: element({ "data-uuid": "aaa11", "data-ref": "EXA" }) });
    comp.selectMathaleaExercise({ currentTarget: element({ "data-uuid": "bbb22", "data-ref": "EXB" }) });
    await flush();
    const gens = calls.filter((c) => c.url === "/api/banque/mathalea/generer");
    assert.deepEqual(gens.map((c) => c.body.ref), ["EXB"]);
    assert.equal(comp.maJobId, "ma-job-1");
    assert.equal(calls.sources.length, 1, "un seul flux SSE (celui de B)");
    assert.match(calls.sources[0].url, /ma-job-1/);

    // Lancement C après ouverture du flux B : les évènements tardifs de B sont ignorés.
    const sourceB = calls.sources[0];
    comp.selectMathaleaExercise({ currentTarget: element({ "data-uuid": "aaa11", "data-ref": "EXA" }) });
    await flush();
    assert.equal(sourceB.closed, true);
    sourceB.emit("done", { result: { ok: true, cards: [{ id: "stale-b", valid: true }] } });
    assert.equal(comp.maCards.length, 0, "les cartes de B (périmé) ne doivent pas s'afficher");
    assert.equal(comp.maBusy, true, "le lancement courant reste en cours");
    const sourceC = calls.sources[calls.sources.length - 1];
    sourceC.emit("done", { result: { ok: true, cards: [{ id: "fresh-c", valid: true }] } });
    assert.deepEqual(plain(comp.maCards.map((c) => c.id)), ["fresh-c"]);
    assert.equal(comp.maBusy, false);
  },

  /* Moyen 6 : un .tex collé ne remplace jamais l'exercice cliqué ; le bouton dédié l'envoie. */
  async mathaleaClickIgnoresPastedTexButConvertSendsIt() {
    const pasted = "\\element{x}{\\begin{question}{q}a\\end{question}}";
    const mathaleaPanel = container([
      control("maTargetLevel", "2nde"),
      control("maTargetSubject", "maths"),
      control("maTargetTheme", "fonctions"),
      control("maCount", "2"),
      control("maRawTex", pasted),
    ]);
    const { comp, calls } = makeComponent({ mathaleaPanel });
    comp.maRawTex = pasted;
    comp.maExercises = [maExercise("aaa11", "2F10-1")];
    comp.selectMathaleaExercise({ currentTarget: element({ "data-uuid": "aaa11", "data-ref": "2F10-1" }) });
    await flush();
    let gen = calls.filter((c) => c.url === "/api/banque/mathalea/generer").pop();
    assert.equal(gen.body.raw_tex, null);
    assert.equal(gen.body.uuid, "aaa11");

    calls.sources[0].emit("done", { result: { ok: true, cards: [] } });
    comp.convertMathaleaRawTex();
    await flush();
    gen = calls.filter((c) => c.url === "/api/banque/mathalea/generer").pop();
    assert.equal(gen.body.raw_tex, pasted);
    assert.equal(gen.body.uuid, "");
  },

  /* Mineur : pas d'actualisation distante automatique du catalogue si le verrou RGPD est actif. */
  async toggleMathaleaRespectsLocalOnlyLock() {
    const { comp, calls } = makeComponent(
      { mathaleaPanel: container([]) },
      {
        "/api/banque/mathalea/catalogue?": { loaded: false },
        "/api/confidentialite/etat": { local_uniquement: true },
      }
    );
    comp.toggleMathalea();
    await flush();
    assert.ok(calls.some((c) => c.url === "/api/confidentialite/etat"));
    assert.ok(!calls.some((c) => c.url === "/api/banque/mathalea/catalogue/actualiser"));
    assert.match(comp.maMessage, /local/i);
  },

  async toggleMathaleaAutoRefreshesWhenAllowed() {
    const { comp, calls } = makeComponent(
      { mathaleaPanel: container([]) },
      { "/api/banque/mathalea/catalogue?": { loaded: false } }
    );
    comp.toggleMathalea();
    await flush();
    assert.ok(calls.some((c) => c.url === "/api/banque/mathalea/catalogue/actualiser"));
  },

  /* Mineur : « Tout ajouter » relit le DOM une seule fois (pas à chaque carte). */
  async saveAllMathaleaCardsPullsDomOnce() {
    const mathaleaPanel = container([
      control("maTargetLevel", "2nde"),
      control("maTargetSubject", "maths"),
      control("maTargetTheme", "fonctions"),
    ]);
    const { comp, calls } = makeComponent({ mathaleaPanel }, {
      "/api/banque/mathalea/enregistrer": { relpath: "2nde/maths/fonctions.tex" },
    });
    let pulls = 0;
    const orig = comp._pullFields;
    comp._pullFields = function (root) {
      if (root === mathaleaPanel) pulls += 1;
      return orig.call(this, root);
    };
    comp.maCards = ["a", "b", "c"].map((id) => ({
      key: "k-" + id, id, theme: "fonctions", latex: "\\element{fonctions}{x}", valid: true, saved: false, saving: false,
    }));
    comp.saveAllMathaleaCards();
    await flush();
    await flush();
    assert.equal(pulls, 1);
    assert.equal(calls.filter((c) => c.url === "/api/banque/mathalea/enregistrer").length, 3);
    assert.ok(comp.maCards.every((c) => c.saved));
  },

  async mathaleaSuggestsExistingFileAndSkill() {
    const mathaleaPanel = container([
      control("maTargetRelpath", "__new__"),
      control("maTargetLevel", "2nde"),
      control("maTargetSubject", "maths"),
      control("maTargetTheme", ""),
      control("maTargetSkill", ""),
      control("maCount", "3"),
    ]);
    const { comp, calls } = makeComponent({ mathaleaPanel }, {
      "/api/banque/mathalea/suggerer": {
        matched: true,
        relpath: "2nde/maths/automatismes/calcul-numerique.tex",
        level: "2nde",
        subject: "maths",
        theme: "calcul-numerique",
        skill: "Calculer avec des fractions",
      },
      "/api/banque/mathalea/generer": { job_id: "job-sug" },
    });
    comp.maExercises = [
      { uuid: "3dfef", ref: "2A-N2-2", titre: "Fractions", theme_code: "2A-N2", theme_label: "Fractions", bank_level: "2nde" },
    ];
    comp.selectMathaleaExercise({ currentTarget: element({ "data-uuid": "3dfef", "data-ref": "2A-N2-2" }) });
    await flush();
    const gen = calls.find((c) => c.url === "/api/banque/mathalea/generer");
    assert.ok(gen, "la génération doit partir après la suggestion");
    assert.equal(gen.body.relpath, "2nde/maths/automatismes/calcul-numerique.tex");
    assert.equal(gen.body.theme, "calcul-numerique");
    assert.equal(gen.body.skill, "Calculer avec des fractions");
    assert.equal(comp.maTargetRelpath, "2nde/maths/automatismes/calcul-numerique.tex");
    assert.equal(comp.maTargetSkill, "Calculer avec des fractions");
  },
};

function maExercise(uuid, ref) {
  return { uuid, ref, titre: "Exercice " + ref, theme_code: "2F1", theme_label: "Fonctions", bank_level: "2nde" };
}

(async () => {
  const only = process.argv[2];
  const names = only ? [only] : Object.keys(scenarios);
  for (const name of names) {
    try {
      await scenarios[name]();
      process.stdout.write("ok " + name + "\n");
    } catch (err) {
      process.stderr.write("ÉCHEC " + name + " : " + (err && err.stack ? err.stack : err) + "\n");
      process.exitCode = 1;
    }
  }
})();
