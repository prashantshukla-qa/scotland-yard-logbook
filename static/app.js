(() => {
  "use strict";

  const MODE_ORDER = ["taxi", "bus", "underground", "water"];
  const ROUTE_LABELS = {
    taxi: "Taxi",
    bus: "Bus",
    underground: "Underground",
    water: "Waterway",
  };
  const MODE_LABELS = {
    taxi: "Taxi",
    bus: "Bus",
    underground: "Underground",
    water: "Black Ticket · Waterways",
    secret: "Black Ticket",
  };
  const REVEAL_SET = new Set([3, 8, 13, 18, 24]);

  const appState = {
    gameId: null,
    role: "detectives", // "detectives" | "mrx"
    pinsByGame: {}, // in-memory per-game PIN cache
    data: null,
    eventSource: null,
    showPossible: true,
    pollTimer: null,
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(message, type = "info") {
    const container = $("toast-container");
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    toast.textContent = message;
    container.appendChild(toast);
    setTimeout(() => {
      toast.remove();
    }, 3600);
  }

  function getPin(gameId) {
    if (!gameId) return "";
    return appState.pinsByGame[gameId] || sessionStorage.getItem(`sy_pin_${gameId}`) || "";
  }

  function setPin(gameId, pin) {
    if (!gameId) return;
    appState.pinsByGame[gameId] = pin;
    sessionStorage.setItem(`sy_pin_${gameId}`, pin);
  }

  async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    if (options.pin) {
      headers["X-MrX-Pin"] = options.pin;
    }
    const res = await fetch(path, {
      method: options.method || "GET",
      headers,
      body: options.body ? JSON.stringify(options.body) : undefined,
    });
    const text = await res.text();
    let json = {};
    try {
      json = text ? JSON.parse(text) : {};
    } catch {
      json = { error: text || "Unexpected server response" };
    }
    if (!res.ok) {
      const err = new Error(json.error || `HTTP ${res.status}`);
      err.status = res.status;
      throw err;
    }
    return json;
  }

  function syncUrl() {
    const url = new URL(window.location.href);
    if (appState.gameId) {
      url.searchParams.set("game", appState.gameId);
      url.searchParams.set("role", appState.role);
    } else {
      url.searchParams.delete("game");
      url.searchParams.delete("role");
    }
    window.history.replaceState({}, "", url.toString());
  }

  function showView(viewId) {
    for (const id of ["lobby-view", "pin-view", "game-view"]) {
      $(id).classList.toggle("hidden", id !== viewId);
    }
    $("game-header-controls").classList.toggle("hidden", viewId === "lobby-view");
  }

  function closeLiveStream() {
    if (appState.eventSource) {
      appState.eventSource.close();
      appState.eventSource = null;
    }
    if (appState.pollTimer) {
      clearInterval(appState.pollTimer);
      appState.pollTimer = null;
    }
    $("live-dot").classList.remove("connected");
  }

  function openLiveStream(gameId) {
    closeLiveStream();
    if (!gameId) return;

    const es = new EventSource(`/api/games/${encodeURIComponent(gameId)}/events`);
    appState.eventSource = es;

    es.addEventListener("connected", () => {
      $("live-dot").classList.add("connected");
    });

    es.addEventListener("update", () => {
      if (appState.gameId === gameId) {
        refreshCurrentGame({ silent: true });
      }
    });

    es.onerror = () => {
      $("live-dot").classList.remove("connected");
    };

    // Light backup poll every 10s in case browser suspends SSE tab
    appState.pollTimer = setInterval(() => {
      if (appState.gameId === gameId && !document.hidden) {
        refreshCurrentGame({ silent: true });
      }
    }, 10000);
  }

  // Lobby functions
  async function loadGamesList() {
    try {
      const res = await api("/api/games");
      const list = $("games-list");
      if (!res.games.length) {
        list.innerHTML = `<p class="muted">No active cases yet. Create a new game above to begin.</p>`;
        return;
      }
      list.innerHTML = res.games
        .map((g) => {
          const statusLabel = g.status.toUpperCase();
          const lockBadge = g.has_pin ? " · PIN Protected" : "";
          return `
            <div class="game-item">
              <div class="game-item-top">
                <div>
                  <div class="game-item-title">${escapeHtml(g.title)}</div>
                  <div class="game-item-meta">
                    Code: <code>${escapeHtml(g.game_id)}</code> · Round ${g.round}/${g.max_rounds} · ${escapeHtml(statusLabel)}${lockBadge}
                  </div>
                </div>
                <button type="button" class="btn btn-ghost btn-sm" data-delete-game="${escapeHtml(g.game_id)}" title="Delete Case">✕</button>
              </div>
              <div class="btn-row">
                <button type="button" class="btn btn-secondary btn-sm" data-open-game="${escapeHtml(g.game_id)}" data-open-role="detectives">Open Detectives</button>
                <button type="button" class="btn btn-accent btn-sm" data-open-game="${escapeHtml(g.game_id)}" data-open-role="mrx">Open Mr. X</button>
              </div>
            </div>
          `;
        })
        .join("");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function enterGame(gameId, role = "detectives") {
    appState.gameId = gameId.trim().toUpperCase();
    appState.role = role === "mrx" ? "mrx" : "detectives";
    syncUrl();

    const loaded = await refreshCurrentGame();
    if (loaded) {
      openLiveStream(appState.gameId);
    }
  }

  function exitToLobby() {
    closeLiveStream();
    appState.gameId = null;
    appState.data = null;
    syncUrl();
    showView("lobby-view");
    loadGamesList();
  }

  async function refreshCurrentGame({ silent = false } = {}) {
    if (!appState.gameId) return false;
    const pin = appState.role === "mrx" ? getPin(appState.gameId) : "";
    try {
      const state = await api(
        `/api/games/${encodeURIComponent(appState.gameId)}?role=${encodeURIComponent(appState.role)}`,
        { pin }
      );
      appState.data = state;
      showView("game-view");
      renderGameState(state);
      return true;
    } catch (err) {
      if (err.status === 403 && appState.role === "mrx") {
        showView("pin-view");
        $("header-title").textContent = `Case ${appState.gameId}`;
        $("header-code").textContent = appState.gameId;
        updateRoleButtons();
        if (!silent) {
          $("pin-input").focus();
        }
        return false;
      }
      if (!silent) {
        showToast(err.message, "error");
      }
      if (err.status === 404) {
        exitToLobby();
      }
      return false;
    }
  }

  function updateRoleButtons() {
    const isMrx = appState.role === "mrx";
    $("role-switch").classList.toggle("hidden", !isMrx);
    $("detectives-role-badge").classList.toggle("hidden", isMrx);
    $("btn-switch-detectives").classList.toggle("active", !isMrx);
    $("btn-switch-mrx").classList.toggle("active-mrx", isMrx);
  }

  function clearMrXPanel() {
    $("mrx-current-station").textContent = "--";
    $("mrx-round-progress").textContent = "0 / 24";
    $("mrx-next-reveal").textContent = "--";
    $("mrx-detective-count").textContent = "0";
    $("mrx-black-cards").textContent = "5 / 5";
    $("mrx-log-start").textContent = "--";
    $("mrx-start-grid").innerHTML = "";
    $("mrx-legal-moves").innerHTML = "";
    $("mrx-secret-log").innerHTML = "";
  }

  function renderGameState(state) {
    $("header-title").textContent = state.title;
    $("header-code").textContent = state.game_id;
    updateRoleButtons();

    // Outcome banner
    const banner = $("outcome-banner");
    banner.className = "outcome-banner hidden";
    if (state.status === "captured" && state.captured_by) {
      banner.className = "outcome-banner captured";
      banner.textContent = `CASE CLOSED: ${state.captured_by.detective} captured Mr. X at Station ${state.captured_by.station}!`;
    } else if (state.status === "escaped") {
      banner.className = "outcome-banner escaped";
      banner.textContent = `MR. X ESCAPED! All 24 rounds completed without capture.`;
    }

    const isMrx = state.role === "mrx";
    $("mrx-panel").classList.toggle("hidden", !isMrx);
    $("detectives-panel").classList.toggle("hidden", isMrx);

    if (isMrx) {
      renderMrXPanel(state);
    } else {
      clearMrXPanel();
      renderDetectivesPanel(state);
    }
  }

  function renderMrXPanel(state) {
    $("mrx-current-station").textContent =
      state.current_station !== null ? `#${state.current_station}` : "Pick Start";
    $("mrx-round-progress").textContent = `${state.current_round} / ${state.max_rounds}`;
    $("mrx-next-reveal").textContent = state.next_reveal_round
      ? `Round ${state.next_reveal_round}`
      : "Complete";
    $("mrx-detective-count").textContent = String(state.detectives.length);
    const totalBlack = state.black_tickets_total ?? state.black_cards_total ?? 5;
    const remainingBlack = state.black_tickets_remaining ?? state.black_cards_remaining ?? totalBlack;
    $("mrx-black-cards").textContent = `${remainingBlack} / ${totalBlack}`;
    $("mrx-log-start").textContent =
      state.start_station !== null ? `Station ${state.start_station}` : "Not selected";

    const inSetup = state.status === "setup";
    const isActive = state.status === "active";

    $("mrx-start-card").classList.toggle("hidden", !inSetup);
    $("mrx-move-card").classList.toggle("hidden", inSetup);

    if (inSetup) {
      $("mrx-start-grid").innerHTML = state.legal_start_positions
        .map(
          (pos) =>
            `<button type="button" class="station-btn" data-start-station="${pos}">${pos}</button>`
        )
        .join("");
    }

    if (!inSetup) {
      const nextR = state.next_round;
      $("mrx-move-heading").textContent = isActive
        ? `Record Round ${nextR} Move`
        : `Game Finished (${state.status.toUpperCase()})`;
      $("mrx-move-subheading").textContent = isActive
        ? `Select a destination connected to Station ${state.current_station}.`
        : "Use Undo Last Move or Reset Game to continue or start over.";
      $("mrx-reveal-alert").classList.toggle("hidden", !(isActive && state.next_is_reveal));
      $("btn-undo-move").disabled = state.moves.length === 0;

      const chkBlack = $("chk-black-ticket");
      const toggleRow = $("black-card-toggle-row");
      const exhausted = remainingBlack <= 0 || !isActive;
      chkBlack.disabled = exhausted;
      if (exhausted) chkBlack.checked = false;
      toggleRow.classList.toggle("is-exhausted", exhausted);
      toggleRow.classList.toggle("is-active", chkBlack.checked && !exhausted);

      const pips = [];
      for (let i = 0; i < totalBlack; i++) {
        const isUsed = i >= remainingBlack;
        pips.push(`<span class="black-pip${isUsed ? " used" : ""}" title="${isUsed ? "Used" : "Available"} Black Ticket"></span>`);
      }
      $("mrx-black-pips").innerHTML = pips.join("");

      const columns = $("mrx-legal-moves");
      columns.classList.toggle("black-active", chkBlack.checked && !exhausted);
      if (!isActive) {
        columns.innerHTML = `<p class="muted">No further moves in this state.</p>`;
      } else {
        columns.innerHTML = MODE_ORDER.map((mode) => {
          const options = state.legal_moves[mode] || [];
          const isWater = mode === "water";
          const boxModeClass = isWater ? "mode-secret" : `mode-${mode}`;
          const badgeClass = isWater ? "mode-secret" : `mode-${mode}`;
          const buttonsHtml = options.length
            ? options
                .map((opt) => {
                  const noBlack = Boolean(opt.blocked_by_no_black_ticket || (isWater && remainingBlack <= 0));
                  const disabled = opt.blocked_by || noBlack ? "disabled" : "";
                  let title = `Move to ${opt.station} via ${ROUTE_LABELS[mode]}`;
                  if (opt.blocked_by) {
                    title = `Occupied by ${escapeHtml(opt.blocked_by)}`;
                  } else if (noBlack) {
                    title = "No Black Tickets left (required for Waterways)";
                  } else if (isWater) {
                    title = `Move to ${opt.station} through Waterways using 1 Black Ticket`;
                  }
                  return `<button type="button" class="dest-btn ${boxModeClass}" data-move-mode="${mode}" data-move-dest="${opt.station}" title="${title}" ${disabled}>${opt.station}</button>`;
                })
                .join("")
            : `<span class="muted">No connections</span>`;
          return `
            <div class="transport-box ${boxModeClass}">
              <div class="transport-box-head">
                <span class="badge ${badgeClass}">${MODE_LABELS[mode]}</span>
                <span class="muted">${options.length}</span>
              </div>
              <div class="move-dest-list">${buttonsHtml}</div>
            </div>
          `;
        }).join("");
      }
    }

    // Secret 24-slot logbook
    const moveByRound = new Map(state.moves.map((m) => [m.round, m]));
    const slots = [];
    for (let r = 1; r <= state.max_rounds; r++) {
      const m = moveByRound.get(r);
      const isReveal = REVEAL_SET.has(r);
      const isNext = state.next_round === r;
      const cls = `log-slot${isReveal ? " is-reveal" : ""}${isNext ? " is-current-next" : ""}`;
      if (m) {
        const ticketHtml =
          m.mode === "water"
            ? `<span class="badge mode-secret">Black Ticket</span> <span class="hint">(Waterway)</span>`
            : `<span class="badge mode-${m.mode}">${ROUTE_LABELS[m.mode]}</span>${
                m.black_ticket ? ` <span class="badge mode-secret">Black Ticket</span>` : ""
              }`;
        slots.push(`
          <div class="${cls}">
            <div class="log-slot-head">
              <span>R${r}</span>
              ${isReveal ? `<span class="reveal-tag">REVEAL</span>` : ""}
            </div>
            <div class="log-slot-route">${m.from_station} → ${m.to_station}</div>
            <div>${ticketHtml}</div>
          </div>
        `);
      } else {
        slots.push(`
          <div class="${cls}">
            <div class="log-slot-head">
              <span>R${r}</span>
              ${isReveal ? `<span class="reveal-tag">REVEAL</span>` : ""}
            </div>
            <div class="log-slot-empty">${isNext ? "Next move" : "—"}</div>
          </div>
        `);
      }
    }
    $("mrx-secret-log").innerHTML = slots.join("");
  }

  function renderDetectivesPanel(state) {
    $("det-round-progress").textContent = `${state.current_round} / ${state.max_rounds}`;
    if (state.last_revealed) {
      $("det-last-revealed").textContent = `Station ${state.last_revealed.station}`;
      $("det-last-revealed-round").textContent = `Revealed at Round ${state.last_revealed.round}`;
    } else {
      $("det-last-revealed").textContent = state.status === "setup" ? "Waiting..." : "Hidden";
      $("det-last-revealed-round").textContent =
        state.status === "setup" ? "Mr. X choosing start" : "First reveal at Round 3";
    }
    $("det-next-reveal").textContent = state.next_reveal_round
      ? `Round ${state.next_reveal_round}`
      : "Complete";
    $("det-possible-count").textContent = String(state.possible_locations.length);
    const totalBlack = state.black_tickets_total ?? state.black_cards_total ?? 5;
    const remainingBlack = state.black_tickets_remaining ?? state.black_cards_remaining ?? totalBlack;
    $("det-black-cards-badge").textContent = `Black Tickets Left: ${remainingBlack} / ${totalBlack}`;

    // Public 24-round logbook
    const moveByRound = new Map(state.moves.map((m) => [m.round, m]));
    const slots = [];
    for (let r = 1; r <= state.max_rounds; r++) {
      const m = moveByRound.get(r);
      const isReveal = REVEAL_SET.has(r);
      const isNext = state.next_round === r;
      const cls = `log-slot${isReveal ? " is-reveal" : ""}${isNext ? " is-current-next" : ""}`;
      if (m) {
        const stationLine =
          m.revealed_station !== null
            ? `<div class="log-slot-station">#${m.revealed_station}</div>`
            : `<div class="log-slot-empty">Hidden</div>`;
        slots.push(`
          <div class="${cls}">
            <div class="log-slot-head">
              <span>R${r}</span>
              ${isReveal ? `<span class="reveal-tag">REVEAL</span>` : ""}
            </div>
            ${stationLine}
            <div><span class="badge mode-${escapeHtml(m.public_mode)}">${escapeHtml(m.public_mode_label)}</span></div>
          </div>
        `);
      } else {
        slots.push(`
          <div class="${cls}">
            <div class="log-slot-head">
              <span>R${r}</span>
              ${isReveal ? `<span class="reveal-tag">REVEAL</span>` : ""}
            </div>
            <div class="log-slot-empty">${isNext ? "Awaiting Mr. X" : "—"}</div>
          </div>
        `);
      }
    }
    $("det-public-log").innerHTML = slots.join("");

    // Final debrief
    const debriefCard = $("det-final-trail-card");
    if (state.final_reveal) {
      debriefCard.classList.remove("hidden");
      $("det-final-start").textContent = `Station ${state.final_reveal.start_station}`;
      $("det-final-end").textContent = `Station ${state.final_reveal.current_station}`;
      $("det-final-trail").innerHTML = state.final_reveal.moves
        .map((m) => {
          const modeInfo = m.black_ticket
            ? `${ROUTE_LABELS[m.mode]} · Black Ticket`
            : ROUTE_LABELS[m.mode];
          return `<span class="station-chip">R${m.round}: ${m.from_station} → ${m.to_station} (${modeInfo})</span>`;
        })
        .join("");
    } else {
      debriefCard.classList.add("hidden");
    }

    // Possible locations
    const possibleList = $("det-possible-list");
    possibleList.classList.toggle("hidden", !appState.showPossible);
    $("btn-toggle-possible").textContent = appState.showPossible ? "Hide" : "Show";
    possibleList.innerHTML = state.possible_locations.length
      ? state.possible_locations
          .map((s) => `<span class="station-chip">${s}</span>`)
          .join("")
      : `<span class="muted">No candidate stations found.</span>`;

    // Detective pawns
    const detList = $("detectives-list");
    if (!state.detectives.length) {
      detList.innerHTML = `<p class="muted">No detective pawns added yet. Add pawns above if you want to track detective positions here too.</p>`;
    } else {
      detList.innerHTML = state.detectives
        .map((d) => {
          const moveGroups = ["taxi", "bus", "underground"]
            .map((mode) => {
              const dests = d.legal_moves[mode] || [];
              if (!dests.length) return "";
              const btns = dests
                .map(
                  (dest) =>
                    `<button type="button" class="dest-btn mode-${mode}" data-det-id="${escapeHtml(d.id)}" data-det-mode="${mode}" data-det-dest="${dest}">${dest}</button>`
                )
                .join("");
              return `<div class="det-move-group"><span class="badge mode-${mode}">${MODE_LABELS[mode]}</span>${btns}</div>`;
            })
            .filter(Boolean)
            .join("");

          return `
            <div class="detective-card">
              <div class="detective-head">
                <div class="detective-name">
                  <span class="color-dot" style="background:${escapeHtml(d.color)}"></span>
                  <span>${escapeHtml(d.name)}</span>
                  <span class="station-chip">Station ${d.station}</span>
                </div>
                <button type="button" class="btn btn-ghost btn-sm" data-remove-det="${escapeHtml(d.id)}" title="Remove Detective">✕</button>
              </div>
              ${moveGroups}
            </div>
          `;
        })
        .join("");
    }
  }

  // Event wiring
  function bindEvents() {
    $("brand-home").addEventListener("click", exitToLobby);
    $("btn-back-lobby").addEventListener("click", exitToLobby);
    $("btn-refresh-games").addEventListener("click", loadGamesList);

    $("create-game-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const title = $("new-game-title").value.trim();
      const pin = $("new-game-pin").value.trim();
      try {
        const created = await api("/api/games", {
          method: "POST",
          body: { title, mrx_pin: pin },
        });
        if (pin) {
          setPin(created.game_id, pin);
        }
        $("new-game-title").value = "";
        $("new-game-pin").value = "";
        showToast(`Created case ${created.game_id}`, "success");
        await enterGame(created.game_id, "mrx");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("join-game-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const code = $("join-game-code").value.trim().toUpperCase();
      if (!code) return;
      const role = e.submitter?.dataset?.role || "detectives";
      await enterGame(code, role);
    });

    $("games-list").addEventListener("click", async (e) => {
      const openBtn = e.target.closest("[data-open-game]");
      if (openBtn) {
        await enterGame(openBtn.dataset.openGame, openBtn.dataset.openRole);
        return;
      }
      const delBtn = e.target.closest("[data-delete-game]");
      if (delBtn) {
        const code = delBtn.dataset.deleteGame;
        if (!window.confirm(`Delete case ${code}?`)) return;
        try {
          await api(`/api/games/${encodeURIComponent(code)}`, { method: "DELETE" });
          showToast(`Deleted ${code}`, "info");
          loadGamesList();
        } catch (err) {
          showToast(err.message, "error");
        }
      }
    });

    $("btn-switch-detectives").addEventListener("click", async () => {
      if (!appState.gameId || appState.role === "detectives") return;
      appState.role = "detectives";
      syncUrl();
      await refreshCurrentGame();
    });

    $("btn-switch-mrx").addEventListener("click", async () => {
      if (!appState.gameId || appState.role === "mrx") return;
      appState.role = "mrx";
      syncUrl();
      await refreshCurrentGame();
    });

    $("btn-copy-detective").addEventListener("click", async () => {
      if (!appState.gameId) return;
      const url = new URL(window.location.href);
      url.searchParams.set("game", appState.gameId);
      url.searchParams.set("role", "detectives");
      try {
        await navigator.clipboard.writeText(url.toString());
        showToast("Copied Detective link to clipboard!", "success");
      } catch {
        showToast(`Share code: ${appState.gameId}`, "info");
      }
    });

    $("pin-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const pin = $("pin-input").value.trim();
      setPin(appState.gameId, pin);
      $("pin-input").value = "";
      const ok = await refreshCurrentGame();
      if (ok) {
        openLiveStream(appState.gameId);
      }
    });

    $("btn-pin-back-detective").addEventListener("click", async () => {
      appState.role = "detectives";
      syncUrl();
      const ok = await refreshCurrentGame();
      if (ok) openLiveStream(appState.gameId);
    });

    // Mr. X start selection
    $("mrx-start-grid").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-start-station]");
      if (!btn) return;
      const station = Number(btn.dataset.startStation);
      try {
        const state = await api(`/api/games/${encodeURIComponent(appState.gameId)}/mrx/start`, {
          method: "POST",
          pin: getPin(appState.gameId),
          body: { station },
        });
        appState.data = state;
        renderGameState(state);
        showToast(`Started at Station ${station}`, "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("btn-random-start").addEventListener("click", async () => {
      try {
        const state = await api(`/api/games/${encodeURIComponent(appState.gameId)}/mrx/start`, {
          method: "POST",
          pin: getPin(appState.gameId),
          body: { random: true },
        });
        appState.data = state;
        renderGameState(state);
        showToast(`Randomly started at Station ${state.start_station}`, "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Mr. X black card visual toggle
    $("chk-black-ticket").addEventListener("change", () => {
      const checked = $("chk-black-ticket").checked;
      $("black-card-toggle-row").classList.toggle("is-active", checked);
      $("mrx-legal-moves").classList.toggle("black-active", checked);
    });

    // Mr. X move click
    $("mrx-legal-moves").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-move-dest]");
      if (!btn || btn.disabled) return;
      const mode = btn.dataset.moveMode;
      const toStation = Number(btn.dataset.moveDest);
      const blackTicket = mode === "water" ? true : $("chk-black-ticket").checked;

      try {
        const state = await api(`/api/games/${encodeURIComponent(appState.gameId)}/mrx/move`, {
          method: "POST",
          pin: getPin(appState.gameId),
          body: { to_station: toStation, mode, black_card: blackTicket, black_ticket: blackTicket },
        });
        $("chk-black-ticket").checked = false;
        $("black-card-toggle-row").classList.remove("is-active");
        $("mrx-legal-moves").classList.remove("black-active");
        appState.data = state;
        renderGameState(state);
        const last = state.moves[state.moves.length - 1];
        const moveLabel = blackTicket
          ? mode === "water"
            ? "Black Ticket (Waterway)"
            : "Black Ticket"
          : ROUTE_LABELS[mode];
        if (last?.is_reveal) {
          showToast(`Round ${last.round}: Moved to #${toStation} via ${moveLabel} (REVEALED to Detectives!)`, "success");
        } else {
          showToast(`Round ${last.round}: Moved to #${toStation} via ${moveLabel}`, "success");
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("btn-undo-move").addEventListener("click", async () => {
      try {
        const state = await api(`/api/games/${encodeURIComponent(appState.gameId)}/mrx/undo`, {
          method: "POST",
          pin: getPin(appState.gameId),
        });
        appState.data = state;
        renderGameState(state);
        showToast("Undid last Mr. X move", "info");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("btn-reset-game").addEventListener("click", async () => {
      if (!window.confirm("Reset Mr. X's moves and choose a new starting position?")) return;
      try {
        const state = await api(`/api/games/${encodeURIComponent(appState.gameId)}/reset`, {
          method: "POST",
          pin: getPin(appState.gameId),
        });
        appState.data = state;
        renderGameState(state);
        showToast("Case reset to setup", "info");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Detective helper & pawns
    $("btn-toggle-possible").addEventListener("click", () => {
      appState.showPossible = !appState.showPossible;
      if (appState.data) renderDetectivesPanel(appState.data);
    });

    $("add-detective-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = $("det-name-input").value.trim();
      const station = Number($("det-station-input").value);
      try {
        const state = await api(`/api/games/${encodeURIComponent(appState.gameId)}/detectives`, {
          method: "POST",
          body: { name, station },
        });
        $("det-name-input").value = "";
        $("det-station-input").value = "";
        appState.data = state;
        renderGameState(state);
        showToast(`Added detective at Station ${station}`, "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("detectives-list").addEventListener("click", async (e) => {
      const moveBtn = e.target.closest("[data-det-dest]");
      if (moveBtn) {
        const detId = moveBtn.dataset.detId;
        const mode = moveBtn.dataset.detMode;
        const toStation = Number(moveBtn.dataset.detDest);
        try {
          const state = await api(
            `/api/games/${encodeURIComponent(appState.gameId)}/detectives/${encodeURIComponent(detId)}/move`,
            {
              method: "POST",
              body: { to_station: toStation, mode },
            }
          );
          appState.data = state;
          renderGameState(state);
        } catch (err) {
          showToast(err.message, "error");
        }
        return;
      }

      const removeBtn = e.target.closest("[data-remove-det]");
      if (removeBtn) {
        const detId = removeBtn.dataset.removeDet;
        try {
          const state = await api(
            `/api/games/${encodeURIComponent(appState.gameId)}/detectives/${encodeURIComponent(detId)}`,
            { method: "DELETE" }
          );
          appState.data = state;
          renderGameState(state);
        } catch (err) {
          showToast(err.message, "error");
        }
      }
    });

    // Station lookup
    $("station-lookup-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const stationId = Number($("lookup-station-input").value);
      try {
        const info = await api(`/api/stations/${stationId}`);
        const el = $("station-lookup-result");
        el.classList.remove("muted");
        el.innerHTML = MODE_ORDER.map((mode) => {
          const targets = info.connections[mode] || [];
          const isWater = mode === "water";
          const boxClass = isWater ? "mode-secret" : `mode-${mode}`;
          const chips = targets.length
            ? targets.map((t) => `<span class="station-chip">${t}</span>`).join("")
            : `<span class="muted">None</span>`;
          return `
            <div class="transport-box ${boxClass}">
              <div class="transport-box-head">
                <span class="badge ${boxClass}">${MODE_LABELS[mode]}</span>
                <span class="muted">${info.is_legal_mrx_start ? "Legal Start" : ""}</span>
              </div>
              <div class="move-dest-list">${chips}</div>
            </div>
          `;
        }).join("");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  async function init() {
    bindEvents();
    const params = new URLSearchParams(window.location.search);
    const gameCode = params.get("game");
    const role = params.get("role") || "detectives";
    if (gameCode) {
      await enterGame(gameCode, role);
    } else {
      showView("lobby-view");
      await loadGamesList();
    }
  }

  init();
})();
