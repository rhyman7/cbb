// The NCAA tournament bracket (bracket.html; N4 part 4, approved from a mockup Dec 31, 2026). It reads
// data/bracket.json, which scripts/build_data.py fills from the schedule. Nothing is typed in: a region's
// games are put in bracket order by seed (first round) and by who won (later rounds), so the page needs no
// list of who plays whom, and a slot with no game yet says so. Teams are matched by name, never by which one
// is listed as home: ESPN can swap the two on a neutral floor. No picks and no chances to advance.
const NB_REGIONS = ["East", "South", "West", "Midwest"];
const NB_ROUNDS = [["r1", "1st round", "1st"], ["r2", "2nd round", "2nd"], ["s16", "Sweet 16", "Sweet 16"], ["e8", "Elite 8", "Elite 8"]];
const NB_SEEDS = [1, 8, 5, 4, 6, 3, 7, 2];      // the better seed of each first-round game, top to bottom
const nbBox = document.getElementById("bracket");
let NB = [], nbTab = null;

nbInit();

async function nbInit() {
  try {
    await loadData();
    const res = await fetch("data/bracket.json", { cache: "no-store" });
    if (!res.ok) throw new Error("HTTP " + res.status);
    NB = (await res.json()).games || [];
  } catch (err) {
    loadError(nbBox);
    return;
  }
  if (!NB.length) {
    document.getElementById("bracketSub").textContent = "The bracket shows here once it is out, after Selection Sunday in mid-March.";
    nbBox.innerHTML = `<div class="empty-note">No bracket yet. <a href="index.html">See tonight's games</a>.</div>`;
    return;
  }
  nbTab = nbFirstTab();
  nbDraw(true);
  nbBox.addEventListener("click", e => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.tab) { nbTab = b.dataset.tab; nbDraw(true); nbBox.querySelector(`[data-tab="${nbTab}"]`).focus({ preventScroll: true }); }
    if (b.dataset.col) { const t = nbBox.querySelector(".nb-tree"); t.scrollTo({ left: b.dataset.col * (t.clientWidth + 12), behavior: "smooth" }); }
  });
  const today = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" }).format(new Date());
  if (NB.some(g => g.day === today && g.home.p == null)) startLive(today, () => nbDraw(false));
}

/* ---- one game's state ---- */
function nbScore(g, k) {                         // ESPN's live score for a side, found by the team's name
  const L = LIVE[g.id];
  if (!L || (L.state !== "in" && L.state !== "post")) return null;
  const s = [L.home, L.away].find(x => x && x.abbr === g[k].a);
  return s ? s.score : null;
}
function nbState(g) {
  if (g.home.p != null && g.away.p != null) return "final";
  const L = LIVE[g.id];
  if (L && nbScore(g, "home") != null && nbScore(g, "away") != null) return L.state === "post" ? "final" : "live";
  return "pre";
}
const nbPts = (g, k) => g[k].p != null ? g[k].p : nbScore(g, k);
function nbWinner(g) {
  if (!g || nbState(g) !== "final") return null;
  return nbPts(g, "home") > nbPts(g, "away") ? g.home : g.away;
}
const nbSet = t => !!t && t.a !== "TBD" && t.n != null;
const nbHas = (g, t) => nbSet(t) && (g.home.a === t.a || g.away.a === t.a);
const nbFav = (g, v) => v == null ? "none yet" : v === 0 ? "even" : `${v > 0 ? g.home.a : g.away.a} ${MINUS}${Math.abs(v)}`;
function nbLine(g) {                             // the browser's current line before tip, else the build's
  const ln = nbState(g) === "pre" ? lineFor({ id: g.id, away: g.away.a, home: g.home.a, spread: g.line }) : null;
  return ln ? (ln.pick ? 0 : ln.fav === "home" ? ln.spread : ln.fav === "away" ? -ln.spread : g.line) : g.line;
}

/* ---- the bracket's shape ---- */
const nbOpening = () => NB.filter(g => g.round === "opening");
// A slot: { game, sides: [{ t } or { from: [teams still playing for it], seed }] }
function nbFirstRound(region) {
  const games = NB.filter(g => g.region === region && g.round === "r1"), left = new Set(games);
  const slots = NB_SEEDS.map(s => {
    const game = games.find(g => left.has(g) && [g.home.s, g.away.s].some(v => v === s || v === 17 - s));
    if (game) left.delete(game);
    return { s, game };
  });
  slots.filter(x => !x.game).forEach(x => { const g = [...left][0]; if (g) { x.game = g; left.delete(g); } });   // a game with no seeds still shows
  const side = (game, seed) => {
    const t = game && [game.home, game.away].find(v => v.s === seed && nbSet(v));
    if (t) return { t };
    const q = nbOpening().find(g => g.region === region && (g.home.s === seed || g.away.s === seed) && !(game && [game.home, game.away].some(v => nbHas(g, v))));
    const w = nbWinner(q);
    return w ? { t: w } : { seed, from: q ? [q.home, q.away].filter(nbSet) : [] };
  };
  return slots.map(({ s, game }) => {
    const both = game && nbSet(game.home) && nbSet(game.away);
    return { game, sides: both ? nbOrder(game) : [side(game, s), side(game, 17 - s)] };
  });
}
const nbOrder = g => ((g.home.s || 99) <= (g.away.s || 99) ? [g.home, g.away] : [g.away, g.home]).map(t => ({ t }));
// The next round: each slot's sides are the winners of two earlier ones, and its game is the one they play.
function nbNext(prev, pool) {
  const out = [];
  for (let i = 0; i < prev.length; i += 2) {
    const feeds = [prev[i], prev[i + 1]], wins = feeds.map(f => nbWinner(f.game));
    const game = pool.find(g => wins.some(w => nbHas(g, w)));
    const both = game && nbSet(game.home) && nbSet(game.away);
    out.push({ game, sides: both ? nbOrder(game) : wins.map((w, k) => w ? { t: w } : { from: feeds[k].game && feeds[k].sides.every(x => x.t) ? feeds[k].sides.map(x => x.t) : [] }) });
  }
  if (out.length === 1 && !out[0].game && pool.length === 1) out[0].game = pool[0];          // only one game it can be: show its time
  return out;
}
function nbRegion(region) {
  const cols = [nbFirstRound(region)];
  for (const [key] of NB_ROUNDS.slice(1)) cols.push(nbNext(cols[cols.length - 1], NB.filter(g => g.region === region && g.round === key)));
  return cols;
}
function nbFinals() {
  const champs = NB_REGIONS.map(r => ({ r, slot: nbRegion(r)[3][0] })), ff = NB.filter(g => g.round === "ff");
  const wins = champs.map(c => nbWinner(c.slot.game));
  // the pairing of regions changes each year, so a semifinal is filled from its own game once ESPN names a team
  const semis = [0, 1].map(i => {
    const game = ff[i];
    return { game, sides: game ? [game.home, game.away].map(t => nbSet(t) ? { t } : { from: [] }) : [{ from: [] }, { from: [] }] };
  });
  const last = nbNext(semis, NB.filter(g => g.round === "final"));
  return { semis, last, waiting: champs.filter((c, i) => wins[i] && !ff.some(g => nbHas(g, wins[i]))).map(c => `${c.r}: ${nbWinner(c.slot.game).n}`) };
}

/* ---- drawing ---- */
const nbColor = a => (TEAM_COLORS[a] || TC_FALLBACK)[0];
function nbWhen(g) {
  const d = new Date(g.day + "T12:00:00").toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
  return g.timeValid ? `${d}, ${new Date(g.start).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}` : d;
}
function nbGame(slot) {
  const g = slot.game, st = g ? nbState(g) : "pre", win = nbWinner(g), set = slot.sides.every(x => x.t);
  const row = x => {
    if (!x.t) {
      const who = x.from.length ? x.from.map(t => t.n).join(" or ") : "To be decided";
      return `<div class="nb-t unset"><small>${x.seed || ""}</small><i></i><b title="${escapeHtml(who)}">${escapeHtml(who)}</b><em></em></div>`;
    }
    const k = g && g.home.a === x.t.a ? "home" : "away", p = g && st !== "pre" ? nbPts(g, k) : null;
    return `<div class="nb-t${win && win.a !== x.t.a ? " out" : ""}"><small>${x.t.s || ""}</small><i style="background:${nbColor(x.t.a)}"></i><b>${escapeHtml(x.t.n || x.t.a)}</b><em>${p == null ? "" : p}</em></div>`;
  };
  const top = st === "live" ? `<span class="full"><b><span class="live-dot"></span> ${escapeHtml(LIVE[g.id].detail || "Live")}</b></span>`
    : st === "final" ? "" : g ? `<span class="full">${escapeHtml(nbWhen(g))}</span>` : "";
  const foot = set && g ? `<span>Line <b>${escapeHtml(nbFav(g, nbLine(g)))}</b></span><span>Ratings <b>${escapeHtml(nbFav(g, g.rate))}</b></span>`
    : `<span>${set ? "Game not on the schedule yet" : "No line until both teams are set"}</span>`;
  const cls = `nb-g${st === "live" ? " live" : st === "pre" && set ? " next" : ""}`, body = `${slot.sides.map(row).join("")}<div class="nb-f">${top}${foot}</div>`;
  // the matchup page covers the days on the site's date strip; an older game is not a link
  return g && set && findGame(g.id) ? `<a class="${cls}" href="matchup.html?game=${encodeURIComponent(g.id)}">${body}</a>` : `<article class="${cls}">${body}</article>`;
}
function nbTree(cols) {
  return `<div class="nb-rounds no-print">${cols.map((c, i) => `<button type="button" data-col="${i}">${escapeHtml(c[1])}</button>`).join("")}</div>
    <div class="nb-tree joined">${cols.map(c => `<section class="nb-col"><h2 class="nb-h">${escapeHtml(c[0])}</h2><div class="nb-games">${c[2].map(nbGame).join("")}</div></section>`).join("")}</div>`;
}
function nbFirstTab() {                          // where the next game is
  const open = NB.filter(g => nbState(g) !== "final").sort((a, b) => a.start.localeCompare(b.start))[0];
  if (!open || open.round === "ff" || open.round === "final") return "ff";
  return open.round === "opening" ? "opening" : open.region || "opening";
}
function nbDraw(fresh) {
  const old = nbBox.querySelector(".nb-tree"), oldLeft = old ? old.scrollLeft : 0, oldTabs = (nbBox.querySelector(".nb-tabs") || {}).scrollLeft || 0;
  const tabs = [...(nbOpening().length ? [["opening", "Opening round"]] : []), ...NB_REGIONS.map(r => [r, r]), ["ff", "Final Four"]];
  let body;
  if (nbTab === "opening") {
    body = `<h2 class="nb-h">${nbOpening().length} games for the last places in the bracket</h2><div class="nb-open">${nbOpening().map(g =>
      nbGame({ game: g, sides: [g.home, g.away].map(t => nbSet(t) ? { t } : { seed: t.s, from: [] }) })).join("")}</div>`;
  } else if (nbTab === "ff") {
    const f = nbFinals(), champ = nbWinner(f.last[0].game);
    body = (champ ? `<div class="nb-champ" style="--tc:${nbColor(champ.a)}">National champion<b>${escapeHtml(champ.n)}</b></div>` : "")
      + (f.waiting.length ? `<h2 class="nb-h">Through to the Final Four: ${escapeHtml(f.waiting.join(", "))}</h2>` : "")
      + nbTree([["Final Four", "Final Four", f.semis], ["Championship", "Championship", f.last]]);
  } else body = nbTree(nbRegion(nbTab).map((c, i) => [NB_ROUNDS[i][1], NB_ROUNDS[i][2], c]));
  // a round the build doesn't know, or a game with teams but no region: it still shows
  const other = NB.filter(g => g.round === "other" || (!g.region && NB_ROUNDS.some(r => r[0] === g.round) && nbSet(g.home) && nbSet(g.away)));
  if (other.length) body += `<h2 class="nb-h">Other tournament games</h2><div class="nb-open">${other.map(g => nbGame({ game: g, sides: nbOrder(g) })).join("")}</div>`;
  nbBox.innerHTML = `<div class="nb-tabs no-print" role="tablist" aria-label="Part of the bracket">${tabs.map(([k, n]) =>
    `<button type="button" role="tab" data-tab="${k}" aria-selected="${k === nbTab}">${n}</button>`).join("")}</div>${body}`;

  const done = NB.filter(g => nbState(g) === "final").length, next = NB.filter(g => nbState(g) === "pre" && (!g.timeValid || new Date(g.start) > Date.now())).sort((a, b) => a.start.localeCompare(b.start))[0];
  document.getElementById("bracketSub").textContent = `${done} of ${NB.length} games played.${next ? ` Next: ${nbWhen(next)}.` : ""} Pick a region to see its games.`;

  const strip = nbBox.querySelector(".nb-tabs");
  if (fresh) { const on = strip.querySelector('[aria-selected="true"]'); strip.scrollLeft = on.offsetLeft - strip.offsetLeft - (strip.clientWidth - on.offsetWidth) / 2; } else strip.scrollLeft = oldTabs;
  const tree = nbBox.querySelector(".nb-tree");
  if (!tree) return;
  const mark = () => { const i = Math.round(tree.scrollLeft / (tree.clientWidth + 12)); nbBox.querySelectorAll(".nb-rounds button").forEach((b, k) => b.classList.toggle("on", k === i)); };
  tree.addEventListener("scroll", mark, { passive: true });
  // on a phone, one round shows at a time: open on the round being played
  if (fresh) { const c = [...tree.children].findIndex(x => x.querySelector(".next, .live")); tree.scrollLeft = (c < 0 ? 0 : c) * (tree.clientWidth + 12); } else tree.scrollLeft = oldLeft;
  mark();
}
