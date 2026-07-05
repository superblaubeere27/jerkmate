'use strict';

// ── Constants ────────────────────────────────────────────────────────────────

const POS_LABELS = {
  NOUN:'Noun', PROPN:'Proper noun', VERB:'Verb', AUX:'Auxiliary verb',
  ADJ:'Adjective', ADV:'Adverb', PRON:'Pronoun', DET:'Determiner',
  NUM:'Numeral', ADP:'Preposition', CCONJ:'Conjunction',
  SCONJ:'Subord. conjunction', PART:'Particle', INTJ:'Interjection',
  PUNCT:'Punctuation', SYM:'Symbol', X:'Other',
};

const POS_COLORS = {
  NOUN:'#6b6560', PROPN:'#6b6560',
  VERB:'#6b6560', AUX:'#6b6560',
  ADJ:'#6b6560', ADV:'#6b6560',
  PRON:'#6b6560', DET:'#6b6560',
  NUM:'#6b6560', ADP:'#6b6560',
  CCONJ:'#6b6560', SCONJ:'#6b6560',
  PART:'#6b6560', INTJ:'#6b6560',
};

// Morphological feature display labels
const MORPH_LABELS = {
  Animacy:'Animacy', Aspect:'Aspect', Case:'Case', Degree:'Degree',
  Gender:'Gender', Mood:'Mood', Number:'Number', NumType:'Numeral type',
  Person:'Person', Polarity:'Polarity', Poss:'Possessive',
  PronType:'Pronoun type', Reflex:'Reflexive', Tense:'Tense',
  VerbForm:'Verb form', Voice:'Voice',
};

// Morphological value labels, keyed by feature then value
const MORPH_VALUES = {
  Animacy:  { Anim:'Animate', Inan:'Inanimate' },
  Aspect:   { Imp:'Imperfective', Perf:'Perfective' },
  Case:     { Nom:'Nominative', Gen:'Genitive', Dat:'Dative', Acc:'Accusative',
               Ins:'Instrumental', Loc:'Locative', Par:'Partitive', Voc:'Vocative' },
  Degree:   { Pos:'Positive', Cmp:'Comparative', Sup:'Superlative' },
  Gender:   { Masc:'Masculine', Fem:'Feminine', Neut:'Neuter' },
  Mood:     { Ind:'Indicative', Imp:'Imperative', Cnd:'Conditional' },
  Number:   { Sing:'Singular', Plur:'Plural' },
  Person:   { '1':'1st person', '2':'2nd person', '3':'3rd person' },
  Tense:    { Past:'Past', Pres:'Present', Fut:'Future' },
  VerbForm: { Fin:'Finite', Inf:'Infinitive', Part:'Participle', Conv:'Converb / gerund' },
  Voice:    { Act:'Active', Pass:'Passive', Mid:'Middle' },
};

// Preferred display order for morphological features
const MORPH_ORDER = [
  'VerbForm','Aspect','Tense','Mood','Person','Number',
  'Gender','Case','Animacy','Degree','PronType','NumType',
  'Polarity','Poss','Reflex','Voice',
];

const DEP_LABELS = {
  nsubj:'nominal subject', 'nsubj:pass':'passive subject',
  obj:'direct object', iobj:'indirect object',
  obl:'oblique nominal', 'obl:agent':'agent',
  advcl:'adverbial clause', advmod:'adverbial modifier',
  aux:'auxiliary', 'aux:pass':'passive auxiliary',
  cop:'copula', mark:'marker',
  nmod:'nominal modifier', appos:'appositive',
  nummod:'numeric modifier',
  acl:'adnominal clause', 'acl:relcl':'relative clause',
  amod:'adjectival modifier', det:'determiner',
  case:'case marker / preposition',
  conj:'conjunct', cc:'coordinating conjunction',
  parataxis:'parataxis', compound:'compound',
  flat:'flat', 'flat:name':'name',
  punct:'punctuation',
  root:'root (main predicate)', ROOT:'root (main predicate)',
  dep:'unspecified dependent',
};

const CASES = ['nominative','genitive','dative','accusative','instrumental','prepositional'];
const CASE_ABBR = {
  nominative:'Nom.', genitive:'Gen.', dative:'Dat.',
  accusative:'Acc.', instrumental:'Inst.', prepositional:'Prep.',
};

const PERSONS = ['first-person','second-person','third-person'];
const PERSON_ABBR = { 'first-person':'1st', 'second-person':'2nd', 'third-person':'3rd' };

// ── State ────────────────────────────────────────────────────────────────────

let originalText = '';
let showTimer    = null;
let hideTimer    = null;
let activeSpan   = null;   // currently highlighted .token--word element
let activeToken  = null;   // TokenAnalysis object

// ── DOM helpers ──────────────────────────────────────────────────────────────

const $  = id => document.getElementById(id);
const esc = s  => String(s ?? '')
  .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');

/** True if string contains at least one Cyrillic character (or is a dash placeholder). */
function isCyrillic(s) {
  if (!s || s === '-' || s === '—') return true;
  return /[\u0400-\u04FF]/.test(s);
}

// ── Initialisation ───────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  $('analyze-btn').addEventListener('click', doAnalyze);

  $('text-input').addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') doAnalyze();
  });

  // Tab buttons
  document.querySelectorAll('.tab-btn').forEach(btn =>
    btn.addEventListener('click', () => switchTab(btn.dataset.tab))
  );

  // Play pronunciation button
  $('play-btn').addEventListener('click', () => {
    const btn = $('play-btn');
    const url = btn.dataset.audioUrl;
    if (!url) return;

    btn.title = 'Playing…';
    btn.setAttribute('aria-label', 'Playing…');
    btn.classList.add('play-btn--playing');

    const audio = new Audio(url);
    audio.addEventListener('ended', () => {
      btn.title = 'Play pronunciation';
      btn.setAttribute('aria-label', 'Play pronunciation');
      btn.classList.remove('play-btn--playing');
    });
    audio.addEventListener('error', () => {
      btn.title = 'Playback failed';
      btn.setAttribute('aria-label', 'Playback failed');
      btn.classList.remove('play-btn--playing');
    });
    audio.play().catch(() => {
      btn.title = 'Playback failed';
      btn.setAttribute('aria-label', 'Playback failed');
      btn.classList.remove('play-btn--playing');
    });
  });

  // Keep popup alive when the mouse moves onto it
  $('popup').addEventListener('mouseenter', () => clearTimeout(hideTimer));
  $('popup').addEventListener('mouseleave', () => scheduleHide());
});

// ── API call ─────────────────────────────────────────────────────────────────

async function doAnalyze() {
  const text = $('text-input').value.trim();
  if (!text) return;

  setLoading(true);
  setStatus('');

  try {
    const res = await fetch('/analyze', {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ text }),
    });

    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `HTTP ${res.status}`);
    }

    const data = await res.json();
    originalText = text;
    renderOutput(data);
    $('output-card').hidden = false;

    const n = data.sentences.length;
    setStatus(`${n} sentence${n !== 1 ? 's' : ''}`);
  } catch (err) {
    setStatus('Error: ' + err.message, true);
  } finally {
    setLoading(false);
  }
}

function setLoading(on) {
  const btn = $('analyze-btn');
  btn.disabled    = on;
  btn.textContent = on ? 'Analyzing…' : 'Analyze';
}

function setStatus(msg, isError = false) {
  const el = $('status-msg');
  el.textContent = msg || 'Ctrl+Enter to analyze';
  el.className   = 'status-msg' + (isError ? ' status-msg--error' : '');
}

// ── Text rendering ───────────────────────────────────────────────────────────

function renderOutput(data) {
  const container = $('output-text');
  container.innerHTML = '';
  hidePopupNow();

  // Flatten tokens from all sentences, already in document order
  const allTokens = data.sentences.flatMap(s => s.tokens);
  allTokens.sort((a, b) => a.span.start - b.span.start);

  let pos = 0;
  const frag = document.createDocumentFragment();

  for (const tok of allTokens) {
    // Whitespace gap between tokens (spaces, newlines, etc.)
    if (tok.span.start > pos) {
      frag.appendChild(document.createTextNode(originalText.slice(pos, tok.span.start)));
    }

    if (tok.is_space) {
      // spaCy whitespace-only token — render as plain text
      frag.appendChild(document.createTextNode(tok.surface));
    } else if (tok.is_punct) {
      const span = document.createElement('span');
      span.className   = 'token token--punct';
      span.textContent = tok.surface;
      frag.appendChild(span);
    } else {
      // Real word — always hoverable; solid underline if DB entry found, dotted if not
      const span = document.createElement('span');
      span.className   = 'token token--word' + (tok.entry ? '' : ' token--no-entry');
      span.textContent = tok.surface;
      span.addEventListener('mouseenter', () => scheduleShow(tok, span));
      span.addEventListener('mouseleave', () => scheduleHide());
      frag.appendChild(span);
    }

    pos = tok.span.end;
  }

  // Any trailing characters after the last token
  if (pos < originalText.length) {
    frag.appendChild(document.createTextNode(originalText.slice(pos)));
  }

  container.appendChild(frag);
}

// ── Popup lifecycle ──────────────────────────────────────────────────────────

function scheduleShow(tok, spanEl) {
  clearTimeout(hideTimer);
  clearTimeout(showTimer);
  showTimer = setTimeout(() => showPopup(tok, spanEl), 80);
}

function scheduleHide() {
  clearTimeout(showTimer);
  hideTimer = setTimeout(hidePopupNow, 150);
}

function showPopup(tok, spanEl) {
  if (activeSpan) activeSpan.classList.remove('token--active');
  activeToken = tok;
  activeSpan  = spanEl;
  spanEl.classList.add('token--active');

  fillPopup(tok);

  const popup = $('popup');
  popup.style.display = 'block';
  popup.setAttribute('aria-hidden', 'false');

  // Defer positioning until after layout so offsetHeight is correct
  requestAnimationFrame(() => positionPopup(spanEl.getBoundingClientRect()));
}

function hidePopupNow() {
  clearTimeout(showTimer);
  clearTimeout(hideTimer);
  if (activeSpan) activeSpan.classList.remove('token--active');
  activeToken = null;
  activeSpan  = null;
  const popup = $('popup');
  popup.style.display = 'none';
  popup.setAttribute('aria-hidden', 'true');
}

function positionPopup(anchor) {
  const popup  = $('popup');
  const W      = popup.offsetWidth  || 420;
  const H      = popup.offsetHeight || 420;
  const margin = 10;
  const vw     = window.innerWidth;
  const sy     = window.scrollY;

  // Prefer above the word; fall back to below if not enough space
  let top = anchor.top + sy - H - margin;
  if (top < sy + margin) top = anchor.bottom + sy + margin;

  // Horizontal: centre on word, clamp to viewport
  let left = anchor.left + window.scrollX + anchor.width / 2 - W / 2;
  left = Math.max(margin, Math.min(vw - W - margin, left));

  popup.style.top  = `${top}px`;
  popup.style.left = `${left}px`;
}

// ── Tab switching ────────────────────────────────────────────────────────────

function switchTab(tabName) {
  document.querySelectorAll('.tab-btn').forEach(b => {
    const on = b.dataset.tab === tabName;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', String(on));
  });
  document.querySelectorAll('.tab-panel').forEach(p =>
    p.classList.toggle('active', p.id === 'tab-' + tabName)
  );
  // Do NOT reposition — the popup is still under the mouse and
  // resizing/moving it would cause the mouseleave to fire and close it.
}

// ── Popup content ────────────────────────────────────────────────────────────

function fillPopup(tok) {
  const { entry } = tok;

  // If no DB entry, land on Analysis (Meanings would be empty)
  switchTab(entry ? 'meanings' : 'analysis');

  // ── Header ──────────────────────────────────────────────────────────────
  $('popup-headword').textContent = getCanonicalForm(tok);

  const posEl = $('popup-pos');
  posEl.textContent = POS_LABELS[tok.pos] || tok.pos || '';
  posEl.style.color = POS_COLORS[tok.pos] || '#64748b';

  const ipa = entry?.pronunciations?.[0]?.ipa || '';
  const ipaEl = $('popup-ipa');
  ipaEl.textContent = ipa ? `/${ipa}/` : '';
  ipaEl.hidden = !ipa;

  // ── Play button ─────────────────────────────────────────────────────────
  const audioUrl = getAudioUrl(tok);
  const playBtn = $('play-btn');
  if (audioUrl) {
    playBtn.hidden = false;
    playBtn.dataset.audioUrl = audioUrl;
    playBtn.classList.remove('play-btn--playing');
    playBtn.title = 'Play pronunciation';
    playBtn.setAttribute('aria-label', 'Play pronunciation');
  } else {
    playBtn.hidden = true;
    delete playBtn.dataset.audioUrl;
  }

  // ── Tab panels ───────────────────────────────────────────────────────────
  $('tab-meanings').innerHTML    = renderMeanings(tok);
  $('tab-analysis').innerHTML    = renderAnalysis(tok);
  $('tab-inflections').innerHTML = renderInflections(tok);
}

/**
 * Find the best available audio URL for a token.
 * Prefers the entry resolved from the surface form; falls back to alternatives.
 * Prefers OGG over MP3 when both are available.
 */
function getAudioUrl(tok) {
  const sources = [tok.entry, ...(tok.alternatives ?? [])];
  for (const src of sources) {
    if (!src?.pronunciations) continue;
    for (const pron of src.pronunciations) {
      if (pron.audio_ogg_url) return pron.audio_ogg_url;
      if (pron.audio_mp3_url) return pron.audio_mp3_url;
    }
  }
  return null;
}

/**
 * Return the best canonical display form for a token.
 * For nouns/adjectives: accented nominative singular from the declension table.
 * For verbs: accented infinitive from the conjugation table.
 * Fallback: entry.word, then surface form.
 */
function getCanonicalForm(tok) {
  if (!tok.entry) return tok.surface;

  const decl = tok.entry.inflections?.declension?.rows  ?? [];
  const conj  = tok.entry.inflections?.conjugation?.rows ?? [];

  // Nominative singular (nouns/adjectives)
  const nomSg = decl.find(r =>
    r.tags.includes('nominative') &&
    r.tags.includes('singular') &&
    (tok.entry.pos_group === 'noun' || r.tags.includes('masculine'))
  );
  if (nomSg && isCyrillic(nomSg.form)) return nomSg.form;

  // Infinitive (verbs)
  const inf = conj.find(r => r.tags.includes('infinitive'));
  if (inf && isCyrillic(inf.form)) return inf.form;

  return tok.entry.word || tok.surface;
}

// ── Meanings tab ─────────────────────────────────────────────────────────────

function renderMeanings(tok) {
  const senses = tok.entry?.senses;
  if (!senses?.length) return '<p class="empty-msg">No meaning data available.</p>';

  return senses.map((sense, i) => {
    let h = '<div class="sense">';
    h += '<div class="sense-gloss">';
    h += `<span class="sense-num">${i + 1}</span>`;
    h += `<span class="sense-def">${esc(sense.gloss_text || '—')}</span>`;
    h += '</div>';

    const tags = (sense.tags ?? []).filter(t => t && typeof t === 'string');
    if (tags.length) {
      h += '<div class="sense-tags">';
      h += tags.map(t => `<span class="tag">${esc(t)}</span>`).join('');
      h += '</div>';
    }

    const exs = (sense.examples ?? []).filter(e => e.text);
    if (exs.length) {
      h += '<div class="examples">';
      for (const ex of exs) {
        h += '<div class="example">';
        h += `<span class="example-ru">${esc(ex.text)}</span>`;
        const en = ex.english || ex.translation;
        if (en) h += `<span class="example-en">${esc(en)}</span>`;
        h += '</div>';
      }
      h += '</div>';
    }

    h += '</div>';
    return h;
  }).join('');
}

// ── Analysis tab ──────────────────────────────────────────────────────────────

function renderAnalysis(tok) {
  let h = '<table class="info-table">';

  // Surface form / lemma
  h += tr('Surface form', `<span class="chip">${esc(tok.surface)}</span>`);
  if (tok.lemma && tok.lemma !== tok.surface) {
    h += tr('Lemma', `<span class="chip">${esc(tok.lemma)}</span>`);
  }
  h += tr('Part of speech', esc(POS_LABELS[tok.pos] || tok.pos || '—'));

  // Morphological features in preferred order
  const morph = tok.morph ?? {};
  const orderedKeys = [
    ...MORPH_ORDER.filter(k => k in morph),
    ...Object.keys(morph).filter(k => !MORPH_ORDER.includes(k)),
  ];
  for (const feat of orderedKeys) {
    const val      = morph[feat];
    const featLabel = MORPH_LABELS[feat]  || feat;
    const valLabel  = (MORPH_VALUES[feat] ?? {})[val] || val;
    h += tr(featLabel, esc(valLabel));
  }

  // Dependency
  if (tok.dep) {
    const relLabel = DEP_LABELS[tok.dep.relation] || tok.dep.relation;
    h += tr('Role in sentence', esc(relLabel));
    if (!['ROOT','root'].includes(tok.dep.relation)) {
      h += tr('Head word',
        `<span class="chip">${esc(tok.dep.head_text)}</span>`
      );
    }
  }

  // Ambiguity note
  const altCount = tok.alternatives?.length ?? 0;
  if (altCount > 0) {
    const posLabels = tok.alternatives
      .map(a => POS_LABELS[a.pos] || a.pos_group || a.pos || '?')
      .join(', ');
    h += tr(
      'Other readings',
      `${altCount} (${esc(posLabels)})`
    );
  }

  h += '</table>';
  return h;
}

function tr(label, value) {
  return `<tr><td class="info-label">${esc(label)}</td><td class="info-value">${value}</td></tr>`;
}

// ── Inflections tab ───────────────────────────────────────────────────────────

function renderInflections(tok) {
  const entry = tok.entry;
  if (!entry) return '<p class="empty-msg">No inflection data available.</p>';

  const { inflections, related_forms, pos_group } = entry;
  let h = '';

  if (pos_group === 'noun' && inflections?.declension) {
    h += renderNounDeclension(inflections.declension, tok.surface);
  } else if (pos_group === 'verb' && inflections?.conjugation) {
    h += renderVerbConjugation(inflections.conjugation, tok.surface);
  } else if (pos_group === 'adjective' && inflections?.declension) {
    h += renderAdjDeclension(inflections.declension, tok.surface);
  } else if (pos_group === 'pronoun' && inflections?.declension) {
    h += renderPronounDeclension(inflections.declension, tok.surface);
  } else if (pos_group === 'numeral' && inflections?.declension) {
    h += renderNumeralDeclension(inflections.declension, tok.surface);
  } else {
    // Generic: list all Cyrillic inflected rows
    const rows = [
      ...(inflections?.declension?.rows  ?? []),
      ...(inflections?.conjugation?.rows ?? []),
    ].filter(r => isCyrillic(r.form) && r.form !== '-');
    if (rows.length) {
      h += '<table class="infl-table infl-table--list">';
      for (const r of rows) {
        h += `<tr><td class="case-label">${esc(r.tags.join(', '))}</td>`;
        h += `<td>${cellHtml([r.form], tok.surface)}</td></tr>`;
      }
      h += '</table>';
    }
  }

  if (related_forms?.length) h += renderRelatedForms(related_forms);

  return h || '<p class="empty-msg">No inflection data available.</p>';
}

// ── Inflection helpers ────────────────────────────────────────────────────────

function classNote(table) {
  return table.class_tags?.length
    ? `<p class="class-note">${esc(table.class_tags.join(' · '))}</p>`
    : '';
}

/**
 * Returns cells for a given case + number combination.
 * Filters to Cyrillic-only and deduplicates.
 */
function cells(rows, ...requiredTags) {
  const seen = new Set();
  return rows
    .filter(r => requiredTags.every(t => r.tags.includes(t)) && isCyrillic(r.form) && r.form !== '-')
    .map(r => r.form)
    .filter(f => { if (seen.has(f)) return false; seen.add(f); return true; });
}

/**
 * Like cells() but more flexible for numerals:
 * requireTags must ALL be present, forbidTags must ALL be absent.
 * If requireTags is empty, matches rows with no tag requirement other than the case.
 */
function cellsFiltered(rows, requireTags, forbidTags) {
  const seen = new Set();
  return rows
    .filter(r => {
      if (!isCyrillic(r.form) || r.form === '-') return false;
      if (requireTags.length && !requireTags.every(t => r.tags.includes(t))) return false;
      if (forbidTags.some(t => r.tags.includes(t))) return false;
      return true;
    })
    .map(r => r.form)
    .filter(f => { if (seen.has(f)) return false; seen.add(f); return true; });
}

/**
 * Renders a cell's forms as escaped HTML, joined by <br>.
 * Marks any form that matches the surface token as .cell--current.
 */
function cellHtml(forms, surface) {
  if (!forms.length) return '—';
  const surfaceNorm = surface.replace(/\u0301/g, '').toLowerCase();
  return forms.map(f => {
    const norm  = f.replace(/\u0301/g, '').toLowerCase();   // strip accent & case for comparison
    const match = norm === surfaceNorm;
    return match
      ? `<span style="color:var(--accent);font-weight:600">${esc(f)}</span>`
      : esc(f);
  }).join('<br>');
}

// ── Noun ──────────────────────────────────────────────────────────────────────

function renderNounDeclension(table, surface) {
  const rows = table.rows;
  let h = classNote(table);
  h += '<table class="infl-table">';
  h += '<thead><tr><th></th><th>Singular</th><th>Plural</th></tr></thead>';
  h += '<tbody>';

  for (const c of CASES) {
    const sg = cells(rows, c, 'singular');
    const pl = cells(rows, c, 'plural');
    if (!sg.length && !pl.length) continue;
    h += `<tr><td class="case-label">${CASE_ABBR[c]}</td>`;
    h += `<td>${cellHtml(sg, surface)}</td>`;
    h += `<td>${cellHtml(pl, surface)}</td></tr>`;
  }

  h += '</tbody></table>';
  return h;
}

// ── Verb ──────────────────────────────────────────────────────────────────────

function renderVerbConjugation(table, surface) {
  const rows = table.rows;
  let h = classNote(table);

  // Non-past: forms with a person tag + present or future tense
  const nonPast = rows.filter(r =>
    (r.tags.includes('present') || r.tags.includes('future')) &&
    r.tags.some(t => t.endsWith('-person')) &&
    isCyrillic(r.form)
  );
  if (nonPast.length) {
    const hasPres  = nonPast.some(r => r.tags.includes('present'));
    h += `<p class="infl-section">${hasPres ? 'Present' : 'Future'}</p>`;
    h += '<table class="infl-table">';
    h += '<thead><tr><th></th><th>Singular</th><th>Plural</th></tr></thead>';
    h += '<tbody>';
    for (const p of PERSONS) {
      const sg = cells(nonPast, p, 'singular');
      const pl = cells(nonPast, p, 'plural');
      if (!sg.length && !pl.length) continue;
      h += `<tr><td class="case-label">${PERSON_ABBR[p]}</td>`;
      h += `<td>${cellHtml(sg, surface)}</td>`;
      h += `<td>${cellHtml(pl, surface)}</td></tr>`;
    }
    h += '</tbody></table>';
  }

  // Past tense (conjugated, not participles)
  const past = rows.filter(r =>
    r.tags.includes('past') &&
    !r.tags.includes('participle') &&
    !r.tags.includes('adverbial') &&
    isCyrillic(r.form)
  );
  if (past.length) {
    h += '<p class="infl-section">Past</p>';
    h += '<table class="infl-table">';
    h += '<thead><tr><th>Masc.</th><th>Fem.</th><th>Neut.</th><th>Plur.</th></tr></thead>';
    h += '<tbody><tr>';
    for (const g of ['masculine','feminine','neuter']) {
      const fs = cells(past, g).filter(f => {
        // exclude rows also tagged as plural
        return !past.find(r => r.form === f && r.tags.includes('plural'));
      });
      h += `<td>${cellHtml(fs, surface)}</td>`;
    }
    const pl = cells(past, 'plural');
    h += `<td>${cellHtml(pl, surface)}</td>`;
    h += '</tr></tbody></table>';
  }

  // Imperative
  const imp = rows.filter(r => r.tags.includes('imperative') && isCyrillic(r.form));
  if (imp.length) {
    h += '<p class="infl-section">Imperative</p>';
    h += '<table class="infl-table">';
    h += '<thead><tr><th>Singular</th><th>Plural</th></tr></thead>';
    h += '<tbody><tr>';
    h += `<td>${cellHtml(cells(imp, 'singular'), surface)}</td>`;
    h += `<td>${cellHtml(cells(imp, 'plural'),   surface)}</td>`;
    h += '</tr></tbody></table>';
  }

  // Non-finite forms: infinitive, participles, gerunds
  const nonFinite = rows.filter(r =>
    (r.tags.includes('infinitive') || r.tags.includes('participle') || r.tags.includes('adverbial')) &&
    isCyrillic(r.form)
  );
  if (nonFinite.length) {
    h += '<p class="infl-section">Non-finite forms</p>';
    h += '<table class="infl-table">';
    for (const f of nonFinite) {
      const label = f.tags
        .filter(t => !['imperfective','perfective'].includes(t))
        .join(', ');
      const disp  = f.form !== '-' ? esc(f.form) : '—';
      h += `<tr><td class="case-label">${esc(label)}</td><td>${disp}</td></tr>`;
    }
    h += '</table>';
  }

  return h;
}

// ── Personal pronoun helpers ──────────────────────────────────────────────────

/** Known 1st-person singular forms (to distinguish from plural when tags lack number). */
const PRON_1SG = new Set(['я','меня','мне','мной','мною']);
/** Known 1st-person plural forms. */
const PRON_1PL = new Set(['мы','нас','нам','нами']);
/** Known 2nd-person singular forms. */
const PRON_2SG = new Set(['ты','тебя','тебе','тобой','тобою']);
/** Known 2nd-person plural forms. */
const PRON_2PL = new Set(['вы','вас','вам','вами']);

/** Map a raw form (stripped of accent) to its number if known. */
function pronounNumber(form) {
  const plain = form.replace(/\u0301/g, '');
  if (PRON_1SG.has(plain) || PRON_2SG.has(plain)) return 'singular';
  if (PRON_1PL.has(plain) || PRON_2PL.has(plain)) return 'plural';
  return null;
}

/**
 * Get Cyrillic forms for a (case, person, number, genderOpt) combination.
 * genderOpt: 'masc' | 'fem' | null (match any or no gender)
 */
function pronCells(rows, case_, person, number, genderOpt) {
  const seen = new Set();
  return rows
    .filter(r => {
      if (!isCyrillic(r.form) || r.form === '-') return false;
      if (!r.tags.includes(case_)) return false;
      if (!r.tags.includes(person)) return false;

      // Number check
      if (r.tags.includes('plural') || r.tags.includes('singular')) {
        if (!r.tags.includes(number)) return false;
      } else {
        // 1st/2nd person rows often lack number tags — use form heuristic
        const n = pronounNumber(r.form);
        if (n && n !== number) return false;
      }

      // Gender check
      if (genderOpt === 'masc') {
        if (!r.tags.includes('masculine') && !r.tags.includes('neuter')) return false;
      } else if (genderOpt === 'fem') {
        if (!r.tags.includes('feminine')) return false;
      } else {
        // no gender restriction — skip rows that DO have gender (they belong elsewhere)
        if (r.tags.includes('masculine') || r.tags.includes('feminine') || r.tags.includes('neuter')) return false;
      }

      // Exclude reflexive
      if (r.tags.includes('reflexive')) return false;

      // Exclude error tags
      if (r.tags.includes('error-unrecognized-form')) return false;

      return true;
    })
    .map(r => r.form)
    .filter(f => { if (seen.has(f)) return false; seen.add(f); return true; });
}

/** Check if these declension rows represent personal pronouns. */
function isPersonalPronoun(rows) {
  return rows.some(r => r.tags.includes('personal'));
}

/** Check if these declension rows represent adjectival pronouns (decline like adjectives). */
function isAdjectivalPronoun(rows) {
  return rows.some(r => r.tags.includes('possessive') || r.tags.includes('demonstrative') || r.tags.includes('determiner'))
    || (rows.filter(r => r.tags.includes('masculine') && r.tags.includes('nominative')).length > 0
     && rows.filter(r => r.tags.includes('feminine') && r.tags.includes('nominative')).length > 0
     && rows.filter(r => r.tags.includes('neuter') && r.tags.includes('nominative')).length > 0
     && rows.filter(r => r.tags.includes('plural') && r.tags.includes('nominative')).length > 0);
}

// ── Pronoun declension ────────────────────────────────────────────────────────

function renderPronounDeclension(table, surface) {
  const rows = table.rows;

  // Personal pronouns (я, ты, он, она, оно, мы, вы, они)
  if (isPersonalPronoun(rows)) {
    return renderPersonalPronouns(rows, table, surface);
  }

  // Adjectival pronouns (мой, твой, наш, ваш, этот, тот, etc.)
  if (isAdjectivalPronoun(rows)) {
    return renderAdjDeclension(table, surface);
  }

  // Fallback: generic case-number table (for other pronoun types)
  return renderGenericPronounDeclension(table, surface);
}

function renderPersonalPronouns(rows, table, surface) {
  let h = classNote(table);

  // ── Singular table ──────────────────────────────────────────────────────
  h += '<p class="infl-section">Singular</p>';
  h += '<table class="infl-table">';
  h += '<thead><tr><th></th><th>1st</th><th>2nd</th><th>3rd m/n</th><th>3rd f</th></tr></thead>';
  h += '<tbody>';
  for (const c of CASES) {
    const c1sg = pronCells(rows, c, 'first-person',  'singular', null);
    const c2sg = pronCells(rows, c, 'second-person', 'singular', null);
    const c3mn = pronCells(rows, c, 'third-person',  'singular', 'masc');
    const c3f  = pronCells(rows, c, 'third-person',  'singular', 'fem');
    if (!c1sg.length && !c2sg.length && !c3mn.length && !c3f.length) continue;
    h += `<tr><td class="case-label">${CASE_ABBR[c]}</td>`;
    h += `<td>${cellHtml(c1sg, surface)}</td>`;
    h += `<td>${cellHtml(c2sg, surface)}</td>`;
    h += `<td>${cellHtml(c3mn, surface)}</td>`;
    h += `<td>${cellHtml(c3f, surface)}</td></tr>`;
  }
  h += '</tbody></table>';

  // ── Plural table ────────────────────────────────────────────────────────
  h += '<p class="infl-section">Plural</p>';
  h += '<table class="infl-table">';
  h += '<thead><tr><th></th><th>1st</th><th>2nd</th><th>3rd</th></tr></thead>';
  h += '<tbody>';
  for (const c of CASES) {
    const c1pl = pronCells(rows, c, 'first-person',  'plural', null);
    const c2pl = pronCells(rows, c, 'second-person', 'plural', null);
    const c3pl = pronCells(rows, c, 'third-person',  'plural', null);
    if (!c1pl.length && !c2pl.length && !c3pl.length) continue;
    h += `<tr><td class="case-label">${CASE_ABBR[c]}</td>`;
    h += `<td>${cellHtml(c1pl, surface)}</td>`;
    h += `<td>${cellHtml(c2pl, surface)}</td>`;
    h += `<td>${cellHtml(c3pl, surface)}</td></tr>`;
  }
  h += '</tbody></table>';

  // ── Reflexive table ─────────────────────────────────────────────────────
  const refRows = rows.filter(r =>
    r.tags.includes('reflexive') && isCyrillic(r.form) && r.form !== '-'
  );
  if (refRows.length) {
    h += '<p class="infl-section">Reflexive</p>';
    h += '<table class="infl-table">';
    h += '<thead><tr><th></th><th>Form</th></tr></thead>';
    h += '<tbody>';
    for (const c of CASES) {
      const seen = new Set();
      const fs = refRows
        .filter(r => r.tags.includes(c))
        .map(r => r.form)
        .filter(f => { if (seen.has(f)) return false; seen.add(f); return true; });
      if (!fs.length) continue;
      h += `<tr><td class="case-label">${CASE_ABBR[c]}</td>`;
      h += `<td>${cellHtml(fs, surface)}</td></tr>`;
    }
    h += '</tbody></table>';
  }

  return h;
}

/** Generic pronoun declension (e.g. interrogative кто/что, negative никто/ничто). */
function renderGenericPronounDeclension(table, surface) {
  const rows = table.rows;
  let h = classNote(table);

  // Try a case × number table like nouns
  h += '<table class="infl-table">';
  h += '<thead><tr><th></th><th>Singular</th><th>Plural</th></tr></thead>';
  h += '<tbody>';
  for (const c of CASES) {
    const sg = cells(rows, c, 'singular');
    const pl = cells(rows, c, 'plural');
    // Also catch rows with no number tag
    const noNum = rows.filter(r =>
      isCyrillic(r.form) && r.form !== '-' &&
      r.tags.includes(c) &&
      !r.tags.includes('singular') && !r.tags.includes('plural') &&
      !r.tags.includes('personal')
    );
    const noNumForms = [...new Set(noNum.map(r => r.form))];
    if (!sg.length && !pl.length && !noNumForms.length) continue;
    h += `<tr><td class="case-label">${CASE_ABBR[c]}</td>`;
    h += `<td>${cellHtml([...sg, ...noNumForms], surface)}</td>`;
    h += `<td>${cellHtml(pl, surface)}</td></tr>`;
  }
  h += '</tbody></table>';

  return h;
}

// ── Numeral ───────────────────────────────────────────────────────────────────

function renderNumeralDeclension(table, surface) {
  const allRows = table.rows.filter(r =>
    isCyrillic(r.form) && r.form !== '-' && !r.tags.includes('dated')
  );

  const hasGender = allRows.some(r =>
    r.tags.includes('masculine') || r.tags.includes('feminine') || r.tags.includes('neuter')
  );

  if (!hasGender) {
    // Noun-like: case table (like nouns, but handle missing number tags)
    return renderNounLikeNumeral(table, surface);
  }

  // ── Adjective-like numeral ───────────────────────────────────────────────
  let h = classNote(table);

  // Determine columns
  const hasMasc = allRows.some(r => r.tags.includes('masculine') && !r.tags.includes('plural'));
  const hasFem  = allRows.some(r => r.tags.includes('feminine')  && !r.tags.includes('plural'));
  const hasPlur = allRows.some(r => r.tags.includes('plural'));

  // Check if masc and neut are always combined in a single tag set
  const mascNeutCombined = allRows.some(r =>
    r.tags.includes('masculine') && r.tags.includes('neuter') && !r.tags.includes('plural')
  );
  // Check if masc and neut ever appear separately
  const mascAlone = allRows.some(r => r.tags.includes('masculine') && !r.tags.includes('neuter') && !r.tags.includes('plural'));
  const neutAlone = allRows.some(r => r.tags.includes('neuter') && !r.tags.includes('masculine') && !r.tags.includes('plural'));

  const columns = [];
  if (mascNeutCombined) {
    columns.push({ key: 'masc-neut', label: 'Masc./Neut.' });
  } else {
    if (mascAlone) columns.push({ key: 'masc', label: 'Masc.' });
    if (neutAlone) columns.push({ key: 'neut', label: 'Neut.' });
  }
  if (hasFem)  columns.push({ key: 'fem', label: 'Fem.' });
  if (hasPlur) columns.push({ key: 'plur', label: 'Plur.' });

  h += '<table class="infl-table">';
  h += '<thead><tr><th></th>' + columns.map(c => `<th>${c.label}</th>`).join('') + '</tr></thead>';
  h += '<tbody>';

  for (const c of CASES) {
    const cellForms = columns.map(col => {
      return cellHtml(colForms(allRows, c, col), surface);
    });

    if (cellForms.every(cf => cf === '—')) continue;
    h += `<tr><td class="case-label">${CASE_ABBR[c]}</td>`;
    h += cellForms.map(cf => `<td>${cf}</td>`).join('');
    h += '</tr>';
  }

  h += '</tbody></table>';
  return h;

  /** Get forms for a specific case + column combination. */
  function colForms(rows, case_, col) {
    let forms;
    switch (col.key) {
      case 'masc':
        forms = cellsFiltered(rows, [case_, 'masculine'], ['plural']);
        break;
      case 'neut':
        // Don't forbid masculine — numerals like один share masc+neut forms in oblique cases
        forms = cellsFiltered(rows, [case_, 'neuter'], ['plural']);
        break;
      case 'masc-neut':
        // Try combined tag first
        forms = cellsFiltered(rows, [case_, 'masculine', 'neuter'], ['plural']);
        if (forms.length) break;
        // Fallback: union of masc and neut (for rows where they're separate)
        const m = cellsFiltered(rows, [case_, 'masculine'], ['plural']);
        const n = cellsFiltered(rows, [case_, 'neuter'], ['plural', 'masculine']);
        forms = [...new Set([...m, ...n])];
        break;
      case 'fem':
        forms = cellsFiltered(rows, [case_, 'feminine'], ['plural']);
        break;
      case 'plur':
        forms = cellsFiltered(rows, [case_, 'plural'], []);
        break;
    }
    // Fallback: if nothing found, try forms with just this case (no gender/number)
    // This handles numerals like "два" where oblique cases lose gender distinction.
    if (!forms.length) {
      // Try rows that have this case but none of the gender/plural tags
      const hasAnyGender = rows.some(r => r.tags.includes('masculine') || r.tags.includes('feminine') || r.tags.includes('neuter'));
      if (hasAnyGender) {
        const forbid = ['masculine', 'feminine', 'neuter', 'plural', 'singular', 'dated', 'canonical', 'alternative'];
        forms = cellsFiltered(rows, [case_], forbid);
      }
    }
    return forms;
  }
}



/**
 * Render noun-like numerals (e.g., пять, шесть, три, сто, тысяча, восемь).
 * These have case forms like nouns, but some (like "восемь") lack singular/plural tags.
 */
function renderNounLikeNumeral(table, surface) {
  const rows = table.rows.filter(r => isCyrillic(r.form) && r.form !== '-' && !r.tags.includes('dated'));
  let h = classNote(table);

  // Check if we have explicit number tags
  const hasNumber = rows.some(r => r.tags.includes('singular') || r.tags.includes('plural'));

  if (hasNumber) {
    // Full case × number table (like nouns)
    h += '<table class="infl-table">';
    h += '<thead><tr><th></th><th>Singular</th><th>Plural</th></tr></thead>';
    h += '<tbody>';
    for (const c of CASES) {
      const sg = cells(rows, c, 'singular');
      const pl = cells(rows, c, 'plural');
      if (!sg.length && !pl.length) continue;
      h += `<tr><td class="case-label">${CASE_ABBR[c]}</td>`;
      h += `<td>${cellHtml(sg, surface)}</td>`;
      h += `<td>${cellHtml(pl, surface)}</td></tr>`;
    }
    h += '</tbody></table>';
  } else {
    // No number tags — simple case list (e.g., восемь, сорок, девяносто)
    h += '<table class="infl-table">';
    h += '<thead><tr><th></th><th>Form</th></tr></thead>';
    h += '<tbody>';
    for (const c of CASES) {
      const fs = cellsFiltered(rows, [c], ['dated', 'canonical', 'alternative']);
      if (!fs.length) continue;
      h += `<tr><td class="case-label">${CASE_ABBR[c]}</td>`;
      h += `<td>${cellHtml(fs, surface)}</td></tr>`;
    }
    h += '</tbody></table>';
  }

  return h;
}

// ── Adjective ─────────────────────────────────────────────────────────────────

function renderAdjDeclension(table, surface) {
  const rows  = table.rows;
  const long  = rows.filter(r => !r.tags.includes('short-form'));
  const short = rows.filter(r =>  r.tags.includes('short-form'));

  let h = classNote(table);

  // Long-form table: cases × (masc, fem, neut, plur)
  h += '<table class="infl-table">';
  h += '<thead><tr><th></th><th>Masc.</th><th>Fem.</th><th>Neut.</th><th>Plur.</th></tr></thead>';
  h += '<tbody>';
  for (const c of CASES) {
    const masc = cells(long, c, 'masculine').filter(f => !long.find(r => r.form === f && r.tags.includes('plural')));
    const fem  = cells(long, c, 'feminine');
    const neut = cells(long, c, 'neuter');
    const pl   = cells(long, c, 'plural');
    if (!masc.length && !fem.length && !neut.length && !pl.length) continue;
    h += `<tr><td class="case-label">${CASE_ABBR[c]}</td>`;
    h += `<td>${cellHtml(masc, surface)}</td>`;
    h += `<td>${cellHtml(fem,  surface)}</td>`;
    h += `<td>${cellHtml(neut, surface)}</td>`;
    h += `<td>${cellHtml(pl,   surface)}</td></tr>`;
  }
  h += '</tbody></table>';

  // Short forms
  if (short.length) {
    h += '<p class="infl-section">Short forms</p>';
    h += '<table class="infl-table">';
    h += '<thead><tr><th>Masc.</th><th>Fem.</th><th>Neut.</th><th>Plur.</th></tr></thead>';
    h += '<tbody><tr>';
    for (const g of ['masculine','feminine','neuter']) {
      const fs = short.filter(r => r.tags.includes(g) && !r.tags.includes('plural'));
      h += `<td>${cellHtml(fs.map(r => r.form).filter(isCyrillic), surface)}</td>`;
    }
    const pl = short.filter(r => r.tags.includes('plural'));
    h += `<td>${cellHtml(pl.map(r => r.form).filter(isCyrillic), surface)}</td>`;
    h += '</tr></tbody></table>';
  }

  return h;
}

// ── Related forms ─────────────────────────────────────────────────────────────

function renderRelatedForms(forms) {
  const cyr = forms.filter(f => isCyrillic(f.form) && f.form !== '-');
  if (!cyr.length) return '';

  // Group rows by tag signature (excluding purely grammatical gender/number tags)
  const SKIP_TAGS = new Set(['animate','inanimate','masculine','feminine','neuter','singular','plural']);
  const groups    = new Map();
  for (const f of cyr) {
    const label = f.tags.filter(t => !SKIP_TAGS.has(t)).join(', ') || 'other';
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(f.form);
  }

  let h = '<p class="infl-section">Related forms</p>';
  h += '<table class="infl-table">';
  for (const [label, fms] of groups) {
    h += `<tr><td class="case-label">${esc(label)}</td>`;
    h += `<td>${fms.map(esc).join(', ')}</td></tr>`;
  }
  h += '</table>';
  return h;
}
