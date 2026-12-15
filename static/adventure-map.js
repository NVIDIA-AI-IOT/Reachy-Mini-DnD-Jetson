// SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/* Illustrated places, driven only by the server's resolved journey. */
(() => {
  'use strict';
  const HEROES = new Set(['fighter', 'rogue', 'wizard']);
  const LOCATION_NAMES = { gate: 'Gate', courtyard: 'Courtyard', bridge: 'Bridge', runes: 'Rune chamber', treasure: 'Treasure room' };
  const LOCATION_IDS = Object.keys(LOCATION_NAMES);
  const REACTION_MS = 620;
  const MOVE_MS = 580;
  const FIGURES = {
    fighter: `<ellipse class="mini-base" cx="26" cy="53" rx="18" ry="5"/><path fill="#80998b" d="M20 26h14l5 23H15z"/><path fill="#d3d8ce" d="M20 12q6-7 12 0v13H20z"/><path fill="#40584c" d="M19 15h15v5H19z"/><path stroke="#e8e5d5" stroke-width="3" d="M39 14v27"/><path stroke="#d8b57b" stroke-width="3" d="M33 30h12"/><path fill="#435e56" stroke="#d8b57b" stroke-width="2" d="m10 27 13-3v15q-3 7-9 9-7-7-7-14z"/><path fill="none" stroke="#d8b57b" stroke-width="1.5" d="m12 31 6 9m0-10-6 9"/><path stroke="#263a30" stroke-width="5" d="M23 47v5m10-5v5"/>`,
    rogue: `<ellipse class="mini-base" cx="26" cy="53" rx="18" ry="5"/><path fill="#a798b5" stroke="#cfc0d2" stroke-width="1" d="m26 7 10 14-3 11 8 19H12l6-20-4-10z"/><path fill="#26332e" d="m26 13 7 10-4 7h-8l-3-7z"/><path stroke="#f0d8b7" stroke-width="2" d="M23 23h6"/><path fill="#63546f" d="m18 30 15 15-18 5z"/><path stroke="#d8b57b" stroke-width="3" d="m17 34 16 4"/><path fill="#dce3d9" d="m40 28-8 11 2 3z"/><path stroke="#d8b57b" stroke-width="2" d="m30 37 7 6"/><path stroke="#263a30" stroke-width="5" d="M22 48v5m10-5v5"/>`,
    wizard: `<ellipse class="mini-base" cx="26" cy="53" rx="18" ry="5"/><path fill="#719ca5" stroke="#b9cfd0" stroke-width="1" d="m20 27 12-1 9 24H11z"/><path fill="#e8d0ab" d="M21 20h10v12H21z"/><path fill="#e5e5d3" d="m20 27 6 13 7-13-7 3z"/><path fill="#719ca5" stroke="#b9cfd0" stroke-width="1" d="m27 3 7 18 6 2-1 4H12v-4l7-3z"/><path fill="#d8b57b" d="m27 11 1 3 3 1-3 1-1 3-1-3-3-1 3-1z"/><path stroke="#cba16c" stroke-width="3" d="M43 17v36"/><path fill="#bdd29c" stroke="#dfebc9" stroke-width="1.5" d="m43 10 5 6-5 6-5-6z"/>`
  };
  const GATE = `<svg viewBox="0 0 160 100" aria-hidden="true"><path class="map-ground" d="M14 88h132M24 93h22m57 0h25"/><g class="map-stone"><path d="M29 87V26h-6V12h13v10h11V12h13v14h-6v61M106 87V26h-6V12h13v10h11V12h13v14h-6v61"/><path d="M54 87V47q26-34 52 0v40"/><path class="map-mortar" d="M30 41h24M30 63h24M37 26v15m8 0v22m-8 0v23m70-45h24m-24 22h24m-18-37v15m8 0v22m-8 0v23M58 41l9 6m13-20v13m13-4-4 11"/></g><path class="map-doorway" d="M61 88V50q19-26 38 0v38z"/><g class="map-gate-left"><path class="map-door" d="M62 88V51q7-11 18-12v49z"/><path class="map-iron" d="M66 55h13M65 76h14m-8-30v40"/></g><g class="map-gate-right"><path class="map-door" d="M80 39q11 1 18 12v37H80z"/><path class="map-iron" d="M81 55h13M81 76h14m-7-30v40"/></g><path class="map-gate-rune" d="m80 19 4 6-4 6-4-6z"/><path class="map-vine" d="M27 84q-11-8-4-21m3 9-9-2m7 5 8-5M134 80q10-7 5-18m0 10 7-6"/></svg>`;
  const COURTYARD = `<svg viewBox="0 0 160 100" aria-hidden="true"><path class="map-ground" d="M10 89h140M19 94h24m75 0h22"/><path class="map-stone" d="M23 87V42h-7V29h13v9h12V24h12v14h14V27h12v14h14V30h12v10h16V26h12v15h10v46z"/><path class="map-mortar" d="M24 57h111M24 73h23m68 0h20M34 42v15m18-19v19m18-16v16m19-15v15m20-17v17m17-16v16M31 57v16m94-16v16"/><path class="map-doorway" d="M92 88V63q13-21 26 0v25z"/><path class="map-courtyard-path" d="m103 81-4 5m12-5 5 5m-7 3v5"/><g class="map-armor"><path class="map-armor-metal" d="m52 48 10-4 10 4 6 15-11 5H54l-10-6z"/><path class="map-armor-metal" d="M53 27q9-7 18 0v15l-9 8-9-8z"/><path class="map-armor-visor" d="M53 33h18m-12-3v11m7-11v11"/><path class="map-armor-metal" d="m54 63-6 16 11 2 4-16 3 16 11-2-8-16z"/><path class="map-armor-iron" d="M54 81v7m17-7v7m-24 0h11m9 0h11"/><path class="map-armor-shield" d="m40 51 15 4-4 21q-10-1-15-11z"/><path class="map-armor-crest" d="m44 57 4 6-4 6-4-6z"/><g class="map-armor-weapon"><path class="map-armor-iron" d="m73 52 13 11"/><path class="map-armor-blade" d="m85 61 32-23-24 32z"/><path class="map-armor-hilt" d="m82 57 15 15m-15 0 8-8"/></g></g><path class="map-vine" d="m136 85 3-13m-2 7-5-5m6 1 6-5"/></svg>`;
  const BRIDGE = `<svg viewBox="0 0 160 100" aria-hidden="true"><path class="map-chasm" d="m42 57 17 11-8 23 24-8 10 11 12-15 15 11 4-28-10-8z"/><path class="map-ground" d="M9 87h35m74 0h33M14 92h18m100 0h15"/><path class="map-stone" d="m11 84 8-20 23-6 10 8-6 18zm98 0-4-18 11-9 26 8 8 19z"/><path class="map-bridge-rope" d="M22 44q30 14 52 17m15-1q28-6 49-16M23 66q24 9 46 10m23-1q27-3 45-9"/><path class="map-bridge-post" d="M22 38v44m115-44v44M34 48v23m17-17v21m57-20v20m16-25v22"/><path class="map-plank" d="m28 70 13 3-4 13-14-4zm17 4 12 2-2 13-13-3zm15 3 11 1-1 12-12-1zm34 0 12-2 3 14-13 1zm15-3 12-3 5 14-13 3zm15-4 13-5 5 15-12 4z"/><path class="map-loose-plank" d="m75 80 10 4-6 12-9-5z"/><g class="map-bridge-lights"><path d="m35 63 3 4-3 4-3-4zm15 5 3 4-3 4-3-4zm15 2 3 4-3 4-3-4zm31 0 3 4-3 4-3-4zm16-3 3 4-3 4-3-4zm16-5 3 4-3 4-3-4z"/></g></svg>`;
  const RUNES = `<svg viewBox="0 0 160 100" aria-hidden="true"><path class="map-ground" d="M13 89h134M24 94h22m67 0h24"/><path class="map-stone" d="M35 87V44q0-29 45-34 45 5 45 34v43h-22V47q-23-18-46 0v40z"/><path class="map-mortar" d="m36 45 20 6M39 31l21 13m-5-23 15 18m10-28v24m25-14L90 39m31-8-21 13m24 1-21 6M36 68h21m47 0h21"/><path class="map-doorway" d="M57 88V47q23-18 46 0v41z"/><g class="map-rune-door"><path class="map-rune-slab" d="M59 88V49q21-16 42 0v39z"/><path class="map-rune-groove" d="M80 42v46m-18-9h36"/><path class="map-rune-seal" d="m80 52 9 10-9 10-9-10z"/></g><g class="map-rune-ring"><path class="map-rune-tile" d="m72 12 16 0 0 14-16 0zm33 18 14 7-6 14-14-7zm-5 40 14-7 6 14-14 7zm-39-6 3 16-16 4-3-16zM43 29l15 5-4 15-15-5z"/><path class="map-rune-writing" d="m77 17 6 4-6 2m29 14 6 6-7 0m1 27 6 4-4 5m-59-2 5-6 2 6m-10-42 6 4-5 3"/></g><path class="map-rune-path" d="M70 84h20m-15-5h10"/></svg>`;
  const TREASURE = `<svg viewBox="0 0 160 100" aria-hidden="true"><path class="map-room" d="M22 85V34L47 13h68l23 21v51M23 34h115M47 14v20m68-20v20"/><path class="map-ground" d="M12 88h137m-120 5h15m73 0h20"/><g class="map-goblin"><path fill="#58733e" stroke="#bdd29c" stroke-width="1.5" d="m42 46-16-9 4 19 12 2m20-12 16-9-4 19-12 2"/><path fill="#8d9e5a" stroke="#bdd29c" stroke-width="1.5" d="M40 44q13-9 25 0l-1 22-12 8-12-8z"/><path fill="#e8d9ac" d="m43 53 7 2-7 2zm11 2 7-2v4z"/><path fill="#243529" d="m47 53 2 1v3h-2zm9 0h2v4h-2z"/><path stroke="#2e3f28" stroke-width="2" d="m46 64 12-2"/><path stroke="#e8d9ac" stroke-width="2" d="m47 62 1 5m9-6v5"/><path fill="#82684d" stroke="#ad9770" stroke-width="1.5" d="m42 69 11 5 11-5 6 17H35z"/><path stroke="#bdd29c" stroke-width="4" d="m37 72-9 10m39-10 6 7"/><path class="map-goblin-sword" fill="#b8c1aa" d="m27 54-5 27 5 1z"/><path stroke="#d8b57b" stroke-width="2" d="M19 79h12"/><path stroke="#8d9e5a" stroke-width="4" d="M42 85v4m20-4v4"/></g><g class="map-goblin-loot"><path fill="#ab8950" stroke="#e0c488" stroke-width="1.1" d="m71 76 7-1-2 4q7 8-3 8-8-1-3-8z"/><path stroke="#59472c" stroke-width="1.3" d="m70 80 7-1"/></g><g class="map-chest"><path class="map-chest-gold" d="m88 69 6-8 7 5 8-5 9 8 7-3 5 8H87z"/><path class="map-chest-body" d="M85 69h45v21H85z"/><path class="map-chest-bands" d="M92 71v18m31-18v18M86 88h44"/><g class="map-chest-lid"><path class="map-chest-body" d="M85 68v-9q22-12 45 0v9z"/><path class="map-chest-bands" d="M92 56v12m31-12v12M86 67h44"/><path fill="#d8b57b" d="M104 64h7v10h-7z"/><path stroke="#594830" stroke-width="2" d="M107 67v4"/></g></g><g class="map-gold-sparks"><path d="m95 43 2 6 6 2-6 2-2 6-2-6-6-2 6-2zm29-5 1 4 4 1-4 1-1 4-1-4-4-1 4-1zm-10-15 2 5 5 2-5 2-2 5-2-5-5-2 5-2z"/><circle cx="137" cy="55" r="2"/><circle cx="83" cy="40" r="2"/></g></svg>`;

  const ILLUSTRATIONS = { gate: GATE, courtyard: COURTYARD, bridge: BRIDGE, runes: RUNES, treasure: TREASURE };

  // A short victory flourish stays inside the map and owns only one animation frame.
  class MapCelebration {
    constructor(container, motionQuery) {
      this.el = container;
      this.motionQuery = motionQuery;
      this.canvas = document.createElement('canvas');
      this.canvas.className = 'map-celebration-canvas';
      this.canvas.setAttribute('aria-hidden', 'true');
      this.canvas.width = this.canvas.height = 0;
      this.el.append(this.canvas);
      this.ctx = this.canvas.getContext('2d');
      this.raf = 0;
      this.running = false;
      this.particles = [];
      this.bursts = [];
      this.el.dataset.celebrating = 'false';
      this.onVisibilityChange = () => { if (document.hidden) this.cancel(); };
      document.addEventListener('visibilitychange', this.onVisibilityChange);
      this.resizeObserver = new ResizeObserver(() => { if (this.running) this._resize(); });
      this.resizeObserver.observe(this.el);
      this.frame = now => this._frame(now);
    }

    _resize() {
      const rect = this.el.getBoundingClientRect();
      this.width = rect.width;
      this.height = rect.height;
      const labels = [...this.el.querySelectorAll('.map-location-label')];
      // Keep the progress labels and controls completely clear of falling paper.
      this.sky = Math.max(1, Math.min(rect.height, ...labels.map(label => label.getBoundingClientRect().top - rect.top - 8)));
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      this.canvas.width = Math.ceil(rect.width * dpr);
      this.canvas.height = Math.ceil(rect.height * dpr);
      this.ctx?.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.centers = [...this.el.querySelectorAll('.map-location')].map(location => {
        const box = location.getBoundingClientRect();
        return (box.left + box.width / 2 - rect.left) / Math.max(1, rect.width);
      });
    }

    start() {
      this.cancel();
      if (!this.ctx || this.motionQuery.matches || document.hidden) return;
      this._resize();
      if (!this.width || !this.height) return;
      this.running = true;
      this.el.dataset.celebrating = 'true';
      this.el.classList.add('map-terminal-celebration');
      this.started = performance.now();
      this.previous = this.started;
      this.bursts = this.centers.map((_, index) => ({ site: index, at: index * 260, finale: false, emitted: false }));
      this.bursts.push({ site: this.centers.length - 1, at: 1580, finale: true, emitted: false });
      this.raf = requestAnimationFrame(this.frame);
    }

    cancel() {
      if (this.raf) cancelAnimationFrame(this.raf);
      this.raf = 0;
      this.running = false;
      this.particles = [];
      this.bursts = [];
      this._clear();
      this.el.dataset.celebrating = 'false';
      this.el.classList.remove('map-terminal-celebration');
    }

    _clear() {
      if (!this.ctx) return;
      // CSS widths can be fractional; clear every backing pixel, including the
      // rounded-up edge column, independently of the current DPR transform.
      this.ctx.save();
      this.ctx.setTransform(1, 0, 0, 1, 0, 0);
      this.ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
      this.ctx.restore();
    }

    _burst(burst) {
      const compact = this.width < 650;
      const count = (compact ? 12 : 18) * (burst.finale ? 2 : 1);
      const colors = ['#f4d887', '#bdd29c', '#83c3bd', '#efa48d'];
      const x = this.centers[burst.site];
      const y = burst.finale ? .3 : .34 + (burst.site % 2) * .09;
      const spread = Math.min(this.width / this.centers.length * .6, this.sky * .75);
      for (let index = 0; index < count; index++) {
        const angle = index * Math.PI * 2 / count + Math.random() * .16;
        const speed = spread * (.55 + Math.random() * .45) * (burst.finale ? 1.15 : 1);
        this.particles.push({
          kind: 'spark', x, y, vx: Math.cos(angle) * speed / this.width,
          vy: Math.sin(angle) * speed / this.sky, age: 0,
          life: 1 + Math.random() * .6, size: burst.finale ? 2 : 1.6,
          color: burst.finale && index % 2 === 0 ? colors[0] : colors[index % colors.length]
        });
      }
      const papers = (compact ? 6 : 10) * (burst.finale ? 2 : 1);
      for (let index = 0; index < papers; index++) {
        this.particles.push({
          kind: 'paper', x, y, vx: (Math.random() - .5) * spread * 1.9 / this.width,
          vy: (-.18 - Math.random() * .5), age: 0, life: 1.6 + Math.random() * .4,
          spin: (Math.random() - .5) * 10, angle: Math.random() * Math.PI * 2,
          size: compact ? 2 : 2.6, color: colors[index % colors.length]
        });
      }
      // Bound work even if a delayed frame catches up several bursts at once.
      if (this.particles.length > 220) this.particles.splice(0, this.particles.length - 220);
    }

    _frame(now) {
      this.raf = 0;
      if (!this.running) return;
      const elapsed = now - this.started;
      if (elapsed >= 3900 || document.hidden || this.motionQuery.matches) {
        this.cancel();
        return;
      }
      const dt = Math.min(Math.max((now - this.previous) / 1000, 0), .05);
      this.previous = now;
      const ctx = this.ctx;
      this._clear();
      ctx.save();
      ctx.beginPath();
      ctx.rect(0, 0, this.width, this.sky);
      ctx.clip();
      const finishFade = Math.min(1, (3900 - elapsed) / 450);
      for (const burst of this.bursts) {
        const age = elapsed - burst.at;
        if (age < 0) continue;
        if (age < 260) {
          const x = this.centers[burst.site] * this.width;
          const endY = (burst.finale ? .3 : .34 + (burst.site % 2) * .09) * this.sky;
          const y = this.sky * .89 + (endY - this.sky * .89) * (age / 260);
          ctx.globalAlpha = .85 * finishFade;
          ctx.strokeStyle = '#f4d887';
          ctx.lineWidth = burst.finale ? 2 : 1.5;
          ctx.beginPath();
          ctx.moveTo(x, y);
          ctx.lineTo(x, Math.min(this.sky, y + 13));
          ctx.stroke();
        } else if (!burst.emitted) {
          burst.emitted = true;
          // Discard stale launches after an unusually long background stall.
          if (age < 750) this._burst(burst);
        }
      }
      this.particles = this.particles.filter(particle => {
        particle.age += dt;
        if (particle.age >= particle.life) return false;
        particle.x += particle.vx * dt;
        particle.y += particle.vy * dt;
        particle.vy += (particle.kind === 'paper' ? .62 : .48) * dt;
        const fade = Math.min(1, (particle.life - particle.age) / .65) * finishFade;
        ctx.globalAlpha = fade * .95;
        ctx.strokeStyle = ctx.fillStyle = particle.color;
        const x = particle.x * this.width;
        const y = particle.y * this.sky;
        if (particle.kind === 'spark') {
          ctx.lineWidth = particle.size;
          ctx.beginPath();
          ctx.moveTo(x, y);
          ctx.lineTo(x - particle.vx * this.width * .04, y - particle.vy * this.sky * .04);
          ctx.stroke();
        } else {
          ctx.save();
          ctx.translate(x, y);
          ctx.rotate(particle.angle + particle.spin * particle.age);
          ctx.scale(Math.cos(particle.age * 8 + particle.angle) * .65 + .35, 1);
          ctx.fillRect(-particle.size / 2, -particle.size, particle.size, particle.size * 2.2);
          ctx.restore();
        }
        return true;
      });
      ctx.restore();
      this.raf = requestAnimationFrame(this.frame);
    }
  }

  class AdventureMap {
    constructor(containerElement) {
      this.el = containerElement;
      this.timers = new Set();
      this.motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
      this.el.innerHTML = `<div class="map-road" aria-hidden="true"><span></span></div><div class="map-locations"></div><div class="map-party" role="group" aria-label="Your heroes on the adventure path"></div><p class="map-summary sr-only" role="status" aria-live="polite" aria-atomic="true"></p>`;
      this._setLocations(LOCATION_IDS);
      this.party = this.el.querySelector('.map-party');
      this.minis = new Map();
      this.summary = this.el.querySelector('.map-summary');
      this.celebration = new MapCelebration(this.el, this.motionQuery);
      this.onMotionChange = () => {
        if (this.motionQuery.matches && this.latest) {
          this._cancelMotion();
          this._settle(this.latest, this.activePlayer);
          this.victorySeen ||= this._isVictory(this.latest.journey);
        }
      };
      this.motionQuery.addEventListener?.('change', this.onMotionChange);
      this.reset();
    }

    reset() {
      this._cancelMotion();
      this.session = null;
      this.victorySeen = false;
      this.seenCount = 0;
      this.latest = null;
      this.activePlayer = null;
      this.el.dataset.stage = '0';
      this.el.dataset.position = 'gate';
      this.el.dataset.ending = 'none';
      this.el.dataset.treasure = 'closed';
      this.el.dataset.hero = 'none';
      this.el.dataset.reacting = 'none';
      this.el.dataset.settled = 'true';
      this.el.classList.remove('map-terminal-celebration', 'map-retreat');
      this.el.style.setProperty('--map-progress', '0%');
      this.el.style.setProperty('--map-extra-rows', '0');
      this._setParty({ players: [] }, null);
      this.locations.forEach((location, index) => {
        location.dataset.result = 'none';
        location.dataset.crossed = 'false';
        location.classList.toggle('is-current', index === 0);
        location.classList.remove('map-reaction');
      });
      this.summary.textContent = `Adventure map: ${this.locationIds.map(id => LOCATION_NAMES[id]).join(', ')}. Choose a hero to begin.`;
    }

    render(state, activePlayer) {
      if (!state || !state.journey) return;
      const player = typeof activePlayer === 'object' && activePlayer !== null
        ? activePlayer
        : (state.players || []).find(item => item.id === activePlayer) || (state.players || [])[0];
      const journey = state.journey;
      const locationsChanged = this._configureLocations(state);
      const resolved = Array.isArray(journey.resolved) ? journey.resolved : [];
      const sessionChanged = this.session !== state.session_id;
      if (sessionChanged || locationsChanged || resolved.length < this.seenCount) {
        this.reset();
        this.session = state.session_id;
        this.seenCount = resolved.length;
        this.latest = state;
        this.activePlayer = player;
        this._settle(state, player);
        // A finished adventure never replays. A page opened during final
        // narration can still celebrate when that reply reaches the table.
        this.victorySeen = this._isVictory(journey) && !state.busy;
        return;
      }
      this.latest = state;
      this.activePlayer = player;
      this._setParty(state, player);
      if (resolved.length > this.seenCount) {
        this.seenCount = resolved.length;
        this._cancelMotion();
        if (this.motionQuery.matches) {
          this._settle(state, player);
          this.victorySeen ||= this._isVictory(journey);
        } else {
          this._react(resolved[resolved.length - 1], state);
        }
      } else if (!this.animating) {
        this._settle(state, player);
        // The roll publishes its ending before narration is ready. Revisit an
        // unchanged ending so the final reply, not the early roll, starts the party.
        this._terminalReaction(journey);
      }
    }

    _schedule(callback, delay) {
      const timer = window.setTimeout(() => {
        this.timers.delete(timer);
        callback();
      }, delay);
      this.timers.add(timer);
    }

    _cancelMotion() {
      this.timers.forEach(timer => window.clearTimeout(timer));
      this.timers.clear();
      this.animating = false;
      this.celebration?.cancel();
      if (!this.el) return;
      this.el.dataset.reacting = 'none';
      this.el.dataset.settled = 'true';
      this.el.classList.remove('map-in-motion', 'map-terminal-celebration');
      this.el.querySelectorAll('.map-reaction').forEach(item => item.classList.remove('map-reaction'));
      this._clearReactions();
    }

    _clearReactions() {
      this.minis?.forEach(mini => {
        mini.dataset.reacting = 'none';
        mini.querySelector('.map-hp-loss').textContent = '';
      });
    }

    _setParty(state, activePlayer) {
      const members = (state.players || []).map((player, index) => ({ player, number: index + 1 }))
        .filter(({ player }) => HEROES.has(player.hero)).slice(0, 5);
      const ids = new Set(members.map(({ player }) => String(player.id)));
      this.minis.forEach((mini, id) => {
        if (!ids.has(id)) { mini.remove(); this.minis.delete(id); }
      });
      members.forEach(({ player, number }, index) => {
        const id = String(player.id);
        let mini = this.minis.get(id);
        if (!mini) {
          mini = document.createElement('button');
          mini.type = 'button';
          mini.className = 'map-mini';
          mini.dataset.playerId = id;
          mini.dataset.reacting = 'none';
          mini.innerHTML = '<span class="map-mini-reaction" aria-hidden="true"><svg class="map-figure" viewBox="0 0 52 60"></svg><span class="map-player-badge"></span><span class="map-hp-loss"></span><span class="map-impact"></span></span>';
          mini.addEventListener('click', () => {
            this.el.dispatchEvent(new CustomEvent('hero-select', { detail: { playerId: id }, bubbles: true }));
          });
          this.minis.set(id, mini);
        }
        const heroName = player.hero_name || player.hero[0].toUpperCase() + player.hero.slice(1);
        const active = id === String(activePlayer?.id);
        const position = this._playerStage(player, state);
        const finished = ['victory', 'retreat', 'escape'].includes(player.status);
        const label = `Player ${number}: ${player.name || 'Hero'}, ${heroName}, ${player.hp ?? 3} HP, at ${LOCATION_NAMES[this.locationIds[position]]}${finished ? ', ' + player.status : ''}${active && state.status === 'active' ? ', your turn' : ''}`;
        if (mini.dataset.hero !== player.hero) mini.querySelector('.map-figure').innerHTML = FIGURES[player.hero];
        mini.dataset.hero = player.hero;
        mini.dataset.playerNumber = String(number);
        mini.dataset.active = String(active);
        mini.dataset.finished = String(finished);
        mini.dataset.status = player.status || 'active';
        mini.style.setProperty('--map-slot', String(index));
        mini.querySelector('.map-player-badge').textContent = `P${number}${player.status === 'victory' ? ' ✓' : player.status === 'retreat' ? ' ×' : player.status === 'escape' ? ' ↩' : ''}`;
        mini.setAttribute('aria-label', label);
        mini.setAttribute('aria-pressed', String(active));
        mini.title = label;
        // Busy tables keep every figure visible; only selecting is unavailable.
        mini.disabled = Boolean(state.busy || state.status !== 'setup');
        if (this.party.children[index] !== mini) this.party.insertBefore(mini, this.party.children[index] || null);
      });
      this.el.dataset.hero = HEROES.has(activePlayer?.hero) ? activePlayer.hero : 'none';
      this.el.dataset.partyCount = String(members.length);
      this.el.style.setProperty('--map-party-count', String(Math.max(1, members.length)));
      this.party.hidden = members.length === 0;
    }

    _setLocations(ids) {
      this.locationIds = [...ids];
      this.el.querySelector('.map-locations').innerHTML = ids.map((id, index) =>
        `<div class="map-location" data-location="${index}" data-site="${id}">${ILLUSTRATIONS[id]}<span class="map-location-label">${LOCATION_NAMES[id]}</span></div>`
      ).join('');
      this.locations = [...this.el.querySelectorAll('.map-location')];
      this.el.style.setProperty('--map-count', String(ids.length));
      this.el.style.setProperty('--map-edge', `${50 / ids.length}%`);
    }

    _configureLocations(state) {
      const configured = state.journey.locations;
      const ids = Array.isArray(configured) && configured.length > 1
        && configured.every(location => Object.hasOwn(LOCATION_NAMES, location?.id))
        && new Set(configured.map(location => location.id)).size === configured.length
        ? configured.map(location => location.id)
        : state.max_turns === 3 ? ['gate', 'bridge', 'treasure'] : LOCATION_IDS;
      if (ids.join(',') === this.locationIds.join(',')) return false;
      this._setLocations(ids);
      return true;
    }

    _setStage(stage) {
      const count = this.locationIds.length;
      const safeStage = Math.max(0, Math.min(count - 1, Math.trunc(Number(stage)) || 0));
      this.el.dataset.stage = String(safeStage);
      this.el.dataset.position = this.locationIds[safeStage];
      this.el.style.setProperty('--map-progress', `${safeStage * 100 / (count - 1)}%`);
      this.locations.forEach((location, index) => location.classList.toggle('is-current', index === safeStage));
    }

    _playerStage(player, state) {
      const raw = player.journey_stage ?? state.journey?.stage ?? 0;
      return Math.max(0, Math.min(this.locationIds.length - 1, Math.trunc(Number(raw)) || 0));
    }

    _setPositions(state) {
      const count = this.locationIds.length;
      const groups = new Map();
      (state.players || []).forEach(player => {
        if (!HEROES.has(player.hero)) return;
        const stage = this._playerStage(player, state);
        if (!groups.has(stage)) groups.set(stage, []);
        groups.get(stage).push(String(player.id));
      });
      this.el.style.setProperty('--map-extra-rows', String(Math.max(0, ...[...groups.values()].map(group => Math.ceil(group.length / 2) - 1))));
      (state.players || []).forEach(player => {
        const mini = this.minis.get(String(player.id));
        if (!mini) return;
        const stage = this._playerStage(player, state);
        mini.dataset.stage = String(Math.max(0, Math.min(count, Math.trunc(Number(player.journey_stage ?? stage)) || 0)));
        mini.style.setProperty('--map-position', `${50 / count + stage * 100 / count}%`);
        const group = groups.get(stage) || [String(player.id)], slot = group.indexOf(String(player.id));
        const row = Math.floor(slot / 2), rowCount = Math.min(2, group.length - row * 2);
        mini.style.setProperty('--map-row', String(row));
        mini.style.setProperty('--map-column', String((slot % 2) - (rowCount - 1) / 2));
      });
    }

    _setResults(resolved, playerId = this.activePlayer?.id) {
      this.locations.forEach(location => { location.dataset.result = 'none'; location.dataset.crossed = 'false'; });
      resolved.filter(result => String(result.player_id) === String(playerId)).forEach(result => {
        const location = this.locations[result.stage];
        if (!location) return;
        location.dataset.result = result.success ? 'success' : 'setback';
        location.dataset.crossed = String(result.crossed === true);
      });
    }

    _settle(state, player) {
      const journey = state.journey;
      this._setResults(journey.resolved || [], player?.id);
      this._setParty(state, player);
      this._setStage(player?.journey_stage ?? journey.stage);
      this._setPositions(state);
      const ending = ['victory', 'escape', 'retreat'].includes(player?.status) ? player.status : 'none';
      this.el.dataset.ending = ending;
      this.el.dataset.treasure = ending === 'victory' ? 'open' : 'closed';
      this.el.classList.remove('map-retreat');
      this._describe(state, player);
    }

    _react(result, state) {
      this.animating = true;
      this.el.dataset.settled = 'false';
      this.el.classList.remove('map-retreat');
      this.el.dataset.ending = 'none';
      this.el.dataset.treasure = 'closed';
      this._setStage(result.stage);
      this._setResults((state.journey.resolved || []).slice(0, -1), result.player_id);
      const actor = (state.players || []).find(player => player.id === result.player_id);
      this._setParty(state, this.activePlayer);
      const actingMini = this.minis.get(String(result.player_id));
      this.el.dataset.reacting = result.success ? 'success' : 'setback';
      if (actingMini) {
        actingMini.dataset.reacting = this.el.dataset.reacting;
        actingMini.querySelector('.map-hp-loss').textContent = result.hp_lost ? `−${result.hp_lost} HP` : '';
      }
      this.locations[result.stage]?.classList.add('map-reaction');
      // Read after classes reset so a second setback restarts its one-shot animation.
      void this.party.offsetWidth;
      this.el.classList.add('map-in-motion');
      this._setResults(state.journey.resolved || [], result.player_id);
      this._describe(state, actor, result);
      this._schedule(() => {
        this.el.dataset.reacting = 'none';
        this._clearReactions();
        this.locations.forEach(location => location.classList.remove('map-reaction'));
        this._settle(this.latest, this.activePlayer);
        this._terminalReaction(this.latest.journey);
        this._schedule(() => {
          this.animating = false;
          this.el.dataset.settled = 'true';
          this.el.classList.remove('map-in-motion');
          this._clearReactions();
          this._settle(this.latest, this.activePlayer);
          this._terminalReaction(this.latest.journey);
        }, MOVE_MS);
      }, REACTION_MS);
    }

    _isVictory(journey) {
      return this.latest?.results_final === true && (this.latest?.winner_ids || []).length > 0;
    }

    _terminalReaction(journey) {
      if (this._isVictory(journey) && !this.latest?.busy && !this.victorySeen) {
        this.victorySeen = true;
        if (!this.motionQuery.matches) this.celebration.start();
      }
    }

    _describe(state, player, result) {
      const journey = state.journey;
      const stage = Math.max(0, Math.min(this.locationIds.length - 1, Math.trunc(Number(journey.stage)) || 0));
      const parts = [`Adventure map: ${LOCATION_NAMES[this.locationIds[stage]]}.`];
      const party = (state.players || []).filter(member => HEROES.has(member.hero));
      if (party.length) {
        parts.push(party.length > 1 ? 'Each hero follows their own path and takes turns rolling. Only the hero taking the check moves or loses HP.' : 'Your hero travels along the path.');
        party.forEach(member => {
          const heroName = member.hero_name || member.hero[0].toUpperCase() + member.hero.slice(1);
          parts.push(`${member.name || 'Your hero'}, ${heroName}, ${member.hp ?? 3} HP, ${member.status || 'active'}, at ${LOCATION_NAMES[this.locationIds[this._playerStage(member, state)]]}${String(member.id) === String(this.activePlayer?.id) ? ', current turn' : ''}.`);
        });
        if (player?.hero === 'wizard' && Number.isFinite(player.spells_left)) parts.push(`${player.spells_left ? 'One spell available' : 'Spell spent'}.`);
      } else {
        parts.push('Choose a hero to begin.');
      }
      if (Number.isFinite(player?.hp)) parts.push(`${player.name}: ${player.hp} of ${player.max_hp} HP.`);
      const latestResult = result || (journey.resolved || []).at(-1);
      if (latestResult) {
        parts.push(`${LOCATION_NAMES[this.locationIds[latestResult.stage]]}: ${latestResult.success ? 'success' : 'setback'}${latestResult.hp_lost ? `, this hero lost ${latestResult.hp_lost} HP` : ''}.`);
        if (!latestResult.success && !journey.ending) parts.push('The obstacle still blocks the way. Try another approach.');
      }
      if (player?.status === 'victory') parts.push(`${player.name} recovered the treasure.`);
      else if (player?.status === 'escape') parts.push(`${player.name} escaped without treasure.`);
      else if (player?.status === 'retreat') parts.push(`${player.name} is out of HP and has retreated.`);
      if (state.results_final) parts.push('All heroes have finished. Final standings are available.');
      this.summary.textContent = parts.join(' ');
    }
  }
  window.AdventureMap = AdventureMap;
})();
