/* Ambient interface — vanilla JS, no build step, no framework. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const state = { data: null, memories: [], query: "", chat: [] };
  let toastTimer = null;

  const api = async (path, options = {}) => {
    const response = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    return payload;
  };

  const toast = (message) => {
    const el = $("toast");
    el.textContent = message;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
  };

  const escape = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));

  const relTime = (ts) => {
    if (!ts) return "—";
    const seconds = Math.max(0, Math.floor(Date.now() / 1000 - ts));
    if (seconds < 60) return `${seconds}s`;
    if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
    return `${Math.floor(seconds / 3600)}h`;
  };

  const fmtDuration = (seconds) => {
    const total = Math.floor(seconds || 0);
    if (total < 60) return `${total}s`;
    if (total < 3600) return `${Math.floor(total / 60)} min`;
    return `${(total / 3600).toFixed(1)} h`;
  };

  // ---- rendering -------------------------------------------------------
  function renderStatus(data) {
    const monitoring = data.monitoring;
    const pill = $("status-monitor");
    pill.classList.toggle("on", !!monitoring.enabled);
    pill.classList.toggle("off", !monitoring.enabled);
    pill.querySelector("span").textContent = monitoring.enabled ? "monitorando" : "pausado";
    $("btn-stop").textContent = monitoring.enabled ? "Pausar monitoramento" : "Retomar monitoramento";
    $("btn-silent").textContent = data.proactive.silent ? "Reativar sugestões" : "Silenciar";
    $("btn-presence").textContent = data.presence && data.presence.enabled ? "Presença on" : "Presença off";
    $("status-uptime").textContent = `ativo há ${fmtDuration(data.uptime_seconds)}`;
    $("sys-backend").textContent = monitoring.backend || "—";
    $("provider-badge").textContent = data.provider.name === "local" ? "local" : `${data.provider.model}`;

    const facts = [
      ["backend", monitoring.backend || "—"],
      ["socket", monitoring.hyprland_socket ? "conectado" : "ausente"],
      ["provedor", data.provider.name],
      ["remoto", data.provider.allow_remote ? "permitido" : "desativado"],
      ["memórias", String(data.memory.total)],
      ["sugestões/h", String(data.proactive.suggestions_last_hour)],
      ["eventos", String(data.counts.events)],
      ["padrões", String((data.patterns && data.patterns.stats ? data.patterns.stats.patterns : 0) || 0)],
      ["trocas 10m", String((data.window && data.window.switch_count_10m) || 0)],
      ["falhas", String(data.counts.event_errors)],
    ];
    $("sys-facts").innerHTML = facts
      .map(([k, v]) => `<div><dt>${escape(k)}</dt><dd>${escape(v)}</dd></div>`)
      .join("");

    const suppressed = data.proactive.suppressed || {};
    $("suppressed").textContent =
      `suprimidas — cooldown ${suppressed.cooldown || 0} · dedupe ${suppressed.dedupe || 0} · ` +
      `orçamento ${suppressed.budget || 0} · feedback ${suppressed.feedback || 0} · regras ${suppressed.gate || 0}`;
    $("btn-proactive").textContent = data.proactive.enabled ? "Pausar proatividade" : "Retomar proatividade";
  }

  function renderContext(data) {
    const ctx = data.context;
    const win = data.window || {};
    if (!ctx) {
      $("ctx-category").textContent = "aguardando atividade";
      $("ctx-label").textContent = "Nenhum contexto interpretado ainda.";
      $("ctx-confidence").textContent = "—";
      $("ctx-bar").style.width = "0%";
      $("ctx-facts").innerHTML = "";
      $("ctx-apps").innerHTML = "";
      $("ctx-evidence").textContent = "";
    } else {
      $("ctx-category").textContent = ctx.category;
      $("ctx-label").textContent = ctx.label || "";
      $("ctx-confidence").textContent = `confiança ${Math.round(ctx.confidence * 100)}%`;
      $("ctx-bar").style.width = `${Math.round(ctx.confidence * 100)}%`;
      const session = win.session;
      $("ctx-facts").innerHTML = [
        ["janela", ctx.window_title || "—"],
        ["workspace", win.workspace || "—"],
        ["sessão", session ? fmtDuration(session.duration) : "—"],
        ["inferido desde", relTime(ctx.since)],
        ["observado", relTime(ctx.updated_at) + " atrás"],
      ]
        .map(([k, v]) => `<div><dt>${escape(k)}</dt><dd title="${escape(v)}">${escape(v)}</dd></div>`)
        .join("");
      $("ctx-apps").innerHTML = (ctx.apps || [])
        .map((app) => `<span class="chip active">${escape(app)}</span>`)
        .join("");
      $("ctx-evidence").textContent = (ctx.evidence || []).join("  ·  ");
    }
    $("open-apps").innerHTML = ((win.open_apps || []).length
      ? win.open_apps.map((app) => `<span class="chip">${escape(app)}</span>`).join("")
      : '<span class="empty">nenhuma janela visível</span>');
    $("switch-count").textContent = `${win.switch_count_10m || 0} trocas de janela nos últimos 10 min`;
  }

  function renderSuggestions(data) {
    const items = data.suggestions || [];
    $("suggest-count").textContent = String(items.length);
    const container = $("suggestions");
    if (!items.length) {
      container.innerHTML =
        '<p class="empty">Nada a sugerir. O Ambient fica em silêncio até algo relevante aparecer.</p>';
    } else {
      container.innerHTML = items
        .map(
          (s) => `
        <div class="suggestion" data-id="${escape(s.id)}">
          <h3>${escape(s.title)}</h3>
          <p>${escape(s.body)}</p>
          <div class="meta">
            <span>${escape(s.category)}</span>
            <span>conf. ${Math.round((s.confidence || 0) * 100)}%</span>
            <span>${escape(s.source)}</span>
            <span>${relTime(s.created_at)} atrás</span>
          </div>
          <div class="row">
            <button class="btn tiny ghost" data-dismiss="${escape(s.id)}" type="button">Dispensar</button>
          </div>
        </div>`
        )
        .join("");
    }

    const pending = (data.actions && data.actions.pending) || [];
    $("actions-block").hidden = pending.length === 0;
    $("pending-actions").innerHTML = pending
      .map(
        (a) => `
        <div class="action">
          <span class="tool">${escape(a.tool)} · risco ${escape(a.risk)}</span>
          <p>${escape(a.reason || "ação solicitada")}</p>
          <pre>${escape(JSON.stringify(a.params, null, 2))}</pre>
          <div class="row">
            <button class="btn tiny" data-approve="${escape(a.id)}" type="button">Aprovar e executar</button>
            <button class="btn tiny ghost" data-reject="${escape(a.id)}" type="button">Rejeitar</button>
          </div>
        </div>`
      )
      .join("");
  }

  function renderMemories(payload) {
    state.memories = payload.memories || [];
    $("memory-count").textContent = String(payload.stats ? payload.stats.total : state.memories.length);
    const container = $("memories");
    if (!state.memories.length) {
      container.innerHTML = '<p class="empty">Nenhuma memória ainda.</p>';
      return;
    }
    container.innerHTML = state.memories
      .map(
        (m) => `
        <div class="memory">
          <div class="top">
            <span class="key">${escape(m.key)}</span>
            <span class="kind ${escape(m.kind)}">${escape(m.kind)}</span>
          </div>
          <p>${escape(m.value)}</p>
          <div class="tools">
            <span class="link" style="cursor:default">${relTime(m.updated_at)} atrás · ${m.hits} usos</span>
            <button class="link" data-edit="${m.id}" type="button">editar</button>
            <button class="link" data-forget="${m.id}" type="button">excluir</button>
          </div>
        </div>`
      )
      .join("");
  }

  function renderPredictions(data) {
    const items = data.predictions || [];
    const container = $("predictions");
    if (!items.length) {
      container.innerHTML = "";
      return;
    }
    container.innerHTML = items
      .map(
        (p) => `<div class="prediction">
          <strong>${escape(p.label)}${p.already_open ? " (já aberto)" : ""}</strong>
          <span>conf. ${Math.round((p.confidence || 0) * 100)}% · ${escape(p.rationale)}</span>
        </div>`
      )
      .join("");
  }

  function renderWorkspaces(data) {
    const items = data.workspaces || [];
    $("workspace-count").textContent = String(items.length);
    const container = $("workspaces");
    if (!items.length) {
      container.innerHTML = '<p class="empty">Salve as janelas atuais para recriar este contexto depois.</p>';
      return;
    }
    container.innerHTML = items
      .map(
        (w) => `<div class="workspace">
          <div>
            <div class="name">${escape(w.name)}</div>
            <div class="meta">${escape(w.category)} · ${escape((w.apps || []).join(", "))}</div>
          </div>
          <div class="tools">
            <button class="link" data-restore-ws="${w.id}" type="button">restaurar</button>
            <button class="link" data-delete-ws="${w.id}" type="button">excluir</button>
          </div>
        </div>`
      )
      .join("");
  }

  function renderPatterns(data) {
    const patterns = (data.patterns && data.patterns.items) || [];
    const stats = (data.patterns && data.patterns.stats) || {};
    $("pattern-count").textContent = String(patterns.length);
    $("pattern-stats").textContent =
      `${stats.samples || 0} amostras · ${stats.reliable || 0} padrões confiáveis · ` +
      `${(data.patterns && data.patterns.feedback ? data.patterns.feedback.length : 0)} feedback(s)`;
    const container = $("patterns");
    if (!patterns.length) {
      container.innerHTML =
        '<p class="empty">Ainda sem evidência suficiente. Padrões exigem vários dias de uso real.</p>';
      return;
    }
    container.innerHTML = patterns
      .map(
        (p) => `<div class="pattern">
          <p>${escape(p.description)}</p>
          <div class="meta">${escape(p.kind)} · ${p.occurrences}x em ${p.support_days} dias ·
            conf. ${Math.round((p.confidence || 0) * 100)}% ${p.reliable ? "· confiável" : "· frágil"}</div>
        </div>`
      )
      .join("");
  }

  function renderCapabilities(data) {
    const caps = data.capabilities || {};
    const external = caps.capabilities || [];
    const granted = caps.granted_permissions || [];
    const container = $("capabilities");
    const rows = external.map(
      (cap) => `<div class="capability">
        <span>${escape(cap.name)}${cap.tools && cap.tools.length ? " · " + escape(cap.tools.join(", ")) : ""}</span>
        <span class="state ${cap.ok ? "ok" : "fail"}">${cap.ok ? "ativa" : "ignorada"}</span>
      </div>`
    );
    rows.unshift(
      `<div class="capability"><span>${data.tool_count || 0} ferramentas internas</span>
       <span class="state ok">${granted.length} permissões</span></div>`
    );
    if (!external.length) {
      rows.push('<p class="empty">Nenhuma capacidade externa em ~/.config/ambient/capabilities/.</p>');
    }
    container.innerHTML = rows.join("");
  }

  function renderEvents(events) {
    $("events").innerHTML = (events || [])
      .slice()
      .reverse()
      .slice(0, 24)
      .map((e) => {
        const time = new Date(e.ts * 1000).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
        return `<li><span class="time">${time}</span><span class="name">${escape(e.name)}</span></li>`;
      })
      .join("");
  }

  function renderChat() {
    const log = $("chat-log");
    if (!state.chat.length) {
      log.innerHTML = '<p class="empty">Pergunte sobre o que está acontecendo ou sobre suas memórias.</p>';
      return;
    }
    log.innerHTML = state.chat
      .map(
        (m) => `
        <div class="msg ${m.role}">${escape(m.text)}
          ${m.meta ? `<span class="meta">${escape(m.meta)}</span>` : ""}
        </div>`
      )
      .join("");
    log.scrollTop = log.scrollHeight;
  }

  const fmtBytes = (value) => {
    if (!value || value < 0) return "—";
    if (value < 1024 * 1024) return `${Math.round(value / 1024)} KB`;
    return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  };

  function renderSemantic(data) {
    const semantic = data.semantic || {};
    const ctx = semantic.context;
    if (!ctx) {
      $("sem-activity").textContent = "sem evidência suficiente";
      $("sem-intent").textContent = "O Ambient descreve a atividade só quando há evidências.";
      $("sem-confidence").textContent = "—";
      $("sem-bar").style.width = "0%";
      $("sem-facts").innerHTML = "";
      $("sem-tech").innerHTML = "";
      $("sem-evidence").textContent = semantic.enabled === false ? "camada semântica desativada" : "";
    } else {
      $("sem-activity").textContent = ctx.activity;
      $("sem-intent").textContent = ctx.intent;
      $("sem-confidence").textContent = `confiança ${Math.round((ctx.confidence || 0) * 100)}%`;
      $("sem-bar").style.width = `${Math.round((ctx.confidence || 0) * 100)}%`;
      const gap = ctx.project_gap_days > 0 ? ` · ${Math.round(ctx.project_gap_days)}d sem uso` : "";
      $("sem-facts").innerHTML = [
        ["projeto", ctx.project ? `${ctx.project}${gap}` : "não identificado"],
        ["aplicativo", ctx.application || "—"],
        ["branch", ctx.branch || "—"],
        ["categoria", ctx.category || "—"],
        ["fontes", (ctx.source_types || []).join(", ") || "—"],
      ]
        .map(([k, v]) => `<div><dt>${escape(k)}</dt><dd title="${escape(v)}">${escape(v)}</dd></div>`)
        .join("");
      $("sem-tech").innerHTML = (ctx.technologies || [])
        .map((tech) => `<span class="chip active">${escape(tech)}</span>`)
        .join("");
      $("sem-evidence").textContent = (ctx.evidence || []).slice(0, 6).join("  ·  ");
    }
    const shared = semantic.shared || [];
    $("share-status").textContent = shared.length
      ? `compartilhado: ${shared.map((item) => item.kind).join(", ")}`
      : "nada compartilhado nos últimos 30 min";

    const graph = semantic.graph || {};
    const edges = (graph.edges || []).slice(0, 18);
    $("graph-count").textContent = String(graph.total_nodes || 0);
    $("graph-stats").textContent = `${graph.total_nodes || 0} nós · ${graph.total_edges || 0} relações`;
    $("graph").innerHTML = edges.length
      ? edges
          .map(
            (edge) => `<li>
              <span class="node">${escape(edge.src.split(":").slice(1).join(":"))}</span>
              <span class="rel">${escape(edge.relation)}</span>
              <span class="node">${escape(edge.dst.split(":").slice(1).join(":"))}</span>
              <span class="kind">${escape(edge.weight)}x</span>
            </li>`
          )
          .join("")
      : '<li><span class="empty">O grafo cresce conforme projetos e tecnologias surgem.</span></li>';

    const sources = semantic.sources || [];
    $("source-count").textContent = String(sources.filter((source) => source.active).length);
    $("sources").innerHTML = sources
      .map((source) => {
        const stateClass = source.active ? "on" : source.available ? "off" : "blocked";
        const label = source.active ? "ativo" : source.available ? "desligado" : "indisponível";
        return `<div class="source">
          <div>
            <div class="name">${escape(source.name)}</div>
            <div class="desc">${escape(source.description)}</div>
            <div class="desc">${escape(source.privacy)}</div>
            ${source.availability && !source.available ? `<div class="desc">${escape(source.availability)}</div>` : ""}
          </div>
          <button class="link state ${stateClass}" data-source="${escape(source.name)}"
            data-enabled="${source.active ? "0" : "1"}" type="button"
            aria-pressed="${source.active}">${label}</button>
        </div>`;
      })
      .join("");
    $("source-roots").textContent = (semantic.roots || []).length
      ? `raízes autorizadas: ${semantic.roots.join("  ·  ")}`
      : "nenhuma raiz de projetos autorizada";
  }

  function renderInteraction(data) {
    const interaction = data.interaction || {};
    const pending = interaction.pending || [];
    const badge = $("ask-badge");
    badge.textContent = interaction.enabled === false ? "desligado" : pending.length ? `${pending.length} pergunta(s)` : "em silêncio";
    badge.style.color = interaction.enabled === false ? "var(--muted, #888)" : pending.length ? "var(--warn)" : "";

    const container = $("ask-questions");
    container.innerHTML = pending.length
      ? pending
          .map(
            (q) => `<div class="question">
              <p>${escape(q.prompt)}</p>
              <div class="row">
                ${(q.options || [])
                  .map(
                    (option) => `<button class="btn tiny" type="button"
                      data-answer-qid="${escape(q.id)}" data-answer-value="${escape(option.value)}">${escape(option.label)}</button>`
                  )
                  .join("")}
                <button class="btn tiny ghost" type="button" data-dismiss-qid="${escape(q.id)}">Ignorar</button>
              </div>
              <div class="meta">conf. ${Math.round((q.confidence || 0) * 100)}% · ${q.expires_at ? `expira em ${Math.max(0, Math.round((q.expires_at - Date.now() / 1000) / 60))} min` : "sem prazo"}</div>
            </div>`
          )
          .join("")
      : '<p class="empty">Nenhuma pergunta pendente.</p>';

    if (document.activeElement !== $("ask-enabled")) {
      $("ask-enabled").checked = interaction.enabled !== false;
    }
    if (document.activeElement !== $("ask-frequency")) {
      $("ask-frequency").value = String((interaction.budget && interaction.budget.questions_per_hour) || 0);
    }

    const preferences = interaction.preferences || [];
    $("preferences").innerHTML = preferences.length
      ? preferences
          .map(
            (p) => `<div class="preference">
              <div class="top">
                <span class="key">${escape(p.key)}</span>
                <span class="kind ${p.status === "confirmed" ? "preference" : "inference"}">${escape(p.status)}</span>
              </div>
              <p>${escape(p.label || p.value)}</p>
              <div class="tools">
                <span style="cursor:default">${p.evidence} resposta(s) · ${p.distinct_days} dia(s) · conf. ${Math.round((p.confidence || 0) * 100)}%</span>
                <button class="link" data-pref-edit="${p.id}" type="button">editar</button>
                <button class="link" data-pref-delete="${p.id}" type="button">excluir</button>
              </div>
            </div>`
          )
          .join("")
      : '<p class="empty">Nenhuma preferência aprendida ainda. Uma resposta isolada é inferência, não preferência.</p>';

    const answers = interaction.recent_answers || [];
    $("answers").innerHTML = answers.length
      ? answers
          .map(
            (a) => `<div class="answer">
              <p>${escape(a.answer_label || a.answer)}</p>
              <div class="meta">${escape(a.kind)} · ${escape(a.pref_key)} · ${relTime(a.created_at)} atrás</div>
            </div>`
          )
          .join("")
      : '<p class="empty">Nenhuma resposta registrada.</p>';

    const stats = interaction.stats || {};
    const families = interaction.feedback_prefixes || {};
    const familyText = Object.entries(families)
      .slice(0, 5)
      .map(([name, value]) => `${name} +${value.accepted}/-${value.rejected}`)
      .join(" · ");
    $("ask-stats").textContent =
      `suprimidas — cooldown ${stats.cooldown || 0} · já sabido ${stats.known || 0} · repetida ${stats.repeat || 0} · ` +
      `ignorada ${stats.dismissed || 0} · orçamento ${stats.budget || 0}` +
      (familyText ? `  |  feedback: ${familyText}` : "");
  }

  function renderIdle(data) {
    const idle = data.idle || {};
    const badge = $("idle-badge");
    badge.textContent = idle.enabled === false ? "desativado" : idle.idle ? "ausente" : "presente";
    badge.style.color = idle.idle ? "var(--warn)" : "";
    const facts = [
      ["estado", idle.idle ? "usuário ausente" : "usuário presente"],
      ["fonte", idle.active_source || "—"],
      ["limite", `${Math.round((idle.idle_after_seconds || 0) / 60)} min`],
      ["última atividade", idle.last_activity ? relTime(idle.last_activity) + " atrás" : "—"],
      ["ausência atual", idle.idle ? fmtDuration(idle.idle_for) : "—"],
      ["eventos", `${idle.idles || 0} pausas · ${idle.resumes || 0} retornos`],
    ];
    $("idle-facts").innerHTML = facts
      .map(([k, v]) => `<div><dt>${escape(k)}</dt><dd>${escape(v)}</dd></div>`)
      .join("");
    $("idle-detail").textContent = idle.detail || idle.probe_error || "";
    if (document.activeElement !== $("idle-enabled")) {
      $("idle-enabled").checked = idle.enabled !== false;
    }
    if (document.activeElement !== $("idle-threshold")) {
      $("idle-threshold").value = String(Math.round((idle.idle_after_seconds || 300) / 60));
    }
    $("btn-idle-toggle").textContent = idle.idle ? "marcar presente" : "marcar ausente";
  }

  function renderSystem(data) {
    const system = data.system || {};
    const badge = $("system-state");
    if (!system.supported) {
      badge.textContent = "systemd indisponível";
      badge.style.color = "var(--danger)";
    } else if (system.running) {
      badge.textContent = "em execução";
      badge.style.color = "var(--ok)";
    } else if (system.active_state === "failed") {
      badge.textContent = "falhou";
      badge.style.color = "var(--danger)";
    } else {
      badge.textContent = system.active_state || "parado";
      badge.style.color = "";
    }
    const facts = [
      ["serviço", system.unit || "—"],
      ["status", `${system.active_state || "—"}/${system.sub_state || "—"}`],
      ["início automático", system.startup_enabled || "—"],
      ["PID", system.pid ? String(system.pid) : "—"],
      ["uptime", system.uptime_seconds != null ? fmtDuration(system.uptime_seconds) : "—"],
      ["RAM", fmtBytes(system.memory_bytes)],
      ["unidade", system.installed ? "instalada" : "não instalada"],
      ["último erro", system.last_error || "—"],
    ];
    $("system-facts").innerHTML = facts
      .map(([k, v]) => `<div><dt>${escape(k)}</dt><dd title="${escape(v)}">${escape(v)}</dd></div>`)
      .join("");
    const toggle = $("startup-toggle");
    toggle.disabled = !system.supported;
    if (document.activeElement !== toggle) {
      toggle.checked = system.startup_enabled === "enabled";
    }
    $("startup-label").textContent = system.startup_enabled === "enabled" ? "ativado" : "desativado";
    $("startup-hint").textContent = system.setup_hint || system.supported_detail || "";
  }

  async function loadLogs() {
    try {
      const res = await api("/api/system/logs?lines=40");
      const box = $("system-logs");
      box.hidden = false;
      box.textContent = res.ok ? res.lines.join("\n") || "(sem linhas)" : `logs indisponíveis: ${res.detail}`;
    } catch (error) {
      toast(`Falha ao ler logs: ${error.message}`);
    }
  }

  let onboardingShown = false;
  function maybeShowOnboarding(data) {
    const onboarding = data.onboarding || {};
    if (!onboarding.needed || onboardingShown) return;
    onboardingShown = true;
    $("ob-startup").disabled = !onboarding.startup_supported;
    $("onboarding-note").textContent = onboarding.startup_supported
      ? "O início automático usa systemd --user; nada é habilitado sem sua escolha."
      : "Início automático indisponível: systemd --user não acessível.";
    const dialog = $("onboarding");
    if (typeof dialog.showModal === "function") dialog.showModal();
  }

  // ---- data ------------------------------------------------------------
  async function refresh() {
    try {
      const [data, events, memories] = await Promise.all([
        api("/api/state"),
        api("/api/events?limit=40"),
        api(`/api/memories?limit=30&q=${encodeURIComponent(state.query)}`),
      ]);
      state.data = data;
      renderStatus(data);
      renderContext(data);
      renderPredictions(data);
      renderSuggestions(data);
      renderWorkspaces(data);
      renderPatterns(data);
      renderCapabilities(data);
      renderSemantic(data);
      renderInteraction(data);
      renderIdle(data);
      renderSystem(data);
      renderMemories(memories);
      renderEvents(events.events);
      maybeShowOnboarding(data);
    } catch (error) {
      $("status-monitor").classList.remove("on");
      $("status-monitor").classList.add("off");
      $("status-monitor").querySelector("span").textContent = "desconectado";
    }
  }

  // ---- interactions ----------------------------------------------------
  document.addEventListener("click", async (event) => {
    const target = event.target.closest(
      "[data-approve], [data-reject], [data-dismiss], [data-forget], [data-edit], [data-restore-ws], [data-delete-ws], [data-source], " +
        "[data-answer-qid], [data-dismiss-qid], [data-pref-edit], [data-pref-delete]"
    );
    if (!target) return;
    try {
      if (target.dataset.approve) {
        const res = await api(`/api/actions/${target.dataset.approve}/approve`, { method: "POST", body: "{}" });
        toast(res.error ? `Ação: ${res.error}` : "Ação executada.");
      } else if (target.dataset.reject) {
        await api(`/api/actions/${target.dataset.reject}/reject`, { method: "POST", body: "{}" });
        toast("Ação rejeitada.");
      } else if (target.dataset.dismiss) {
        await api(`/api/suggestions/${target.dataset.dismiss}/dismiss`, { method: "POST", body: "{}" });
        toast("Sugestão dispensada.");
      } else if (target.dataset.forget) {
        await api(`/api/memories/${target.dataset.forget}`, { method: "DELETE" });
        toast("Memória excluída.");
      } else if (target.dataset.restoreWs) {
        const res = await api(`/api/workspaces/${target.dataset.restoreWs}/restore`, { method: "POST", body: "{}" });
        toast(res.action && res.action.status === "pending"
          ? "Workspace aguardando aprovação em Ações."
          : "Workspace processado.");
      } else if (target.dataset.deleteWs) {
        if (!confirm("Excluir este workspace salvo?")) return;
        await api(`/api/workspaces/${target.dataset.deleteWs}`, { method: "DELETE" });
        toast("Workspace excluído.");
      } else if (target.dataset.source) {
        await api(`/api/sources/${encodeURIComponent(target.dataset.source)}`, {
          method: "POST",
          body: JSON.stringify({ enabled: target.dataset.enabled === "1" }),
        });
        toast(`Fonte ${target.dataset.source} ${target.dataset.enabled === "1" ? "ativada" : "desativada"}.`);
      } else if (target.dataset.answerQid) {
        await api(`/api/questions/${encodeURIComponent(target.dataset.answerQid)}/answer`, {
          method: "POST",
          body: JSON.stringify({ answer: target.dataset.answerValue }),
        });
        toast("Resposta registrada. O Ambient aprendeu com ela.");
      } else if (target.dataset.dismissQid) {
        await api(`/api/questions/${encodeURIComponent(target.dataset.dismissQid)}/dismiss`, {
          method: "POST",
          body: "{}",
        });
        toast("Pergunta ignorada.");
      } else if (target.dataset.prefDelete) {
        await api(`/api/preferences/${target.dataset.prefDelete}`, { method: "DELETE" });
        toast("Preferência excluída.");
      } else if (target.dataset.prefEdit) {
        const current = ((state.data && state.data.interaction && state.data.interaction.preferences) || []).find(
          (p) => String(p.id) === String(target.dataset.prefEdit)
        );
        const value = prompt("Valor da preferência (editar é uma correção sua):", current ? current.value : "");
        if (value === null) return;
        await api(`/api/preferences/${target.dataset.prefEdit}`, {
          method: "PATCH",
          body: JSON.stringify({ value, status: "confirmed", source: "user" }),
        });
        toast("Preferência atualizada.");
      } else if (target.dataset.edit) {
        const id = target.dataset.edit;
        const current = state.memories.find((m) => String(m.id) === String(id));
        const value = prompt("Editar valor da memória:", current ? current.value : "");
        if (value === null) return;
        await api(`/api/memories/${id}`, { method: "PATCH", body: JSON.stringify({ value }) });
        toast("Memória atualizada.");
      }
      refresh();
    } catch (error) {
      toast(`Falha: ${error.message}`);
    }
  });

  $("btn-stop").addEventListener("click", async () => {
    const enabled = !(state.data && state.data.monitoring.enabled);
    await api("/api/monitoring", { method: "POST", body: JSON.stringify({ enabled }) });
    toast(enabled ? "Monitoramento ativado." : "Monitoramento pausado.");
    refresh();
  });

  $("btn-silent").addEventListener("click", async () => {
    const enabled = !(state.data && state.data.proactive.silent);
    await api("/api/silent", { method: "POST", body: JSON.stringify({ enabled }) });
    toast(enabled ? "Sugestões silenciadas." : "Sugestões reativadas.");
    refresh();
  });

  $("btn-proactive").addEventListener("click", async () => {
    const enabled = !(state.data && state.data.proactive.enabled);
    await api("/api/proactive", { method: "POST", body: JSON.stringify({ enabled }) });
    toast(enabled ? "Proatividade ativada." : "Proatividade pausada.");
    refresh();
  });

  $("btn-analyze").addEventListener("click", async () => {
    const button = $("btn-analyze");
    button.disabled = true;
    button.textContent = "Analisando…";
    try {
      const res = await api("/api/analyze", { method: "POST", body: "{}" });
      const decision = res.decision && res.decision.decision;
      toast(
        res.suggestion
          ? `Sugestão: ${res.suggestion.title}`
          : decision
          ? `Decisão: ${decision.kind} — ${decision.rationale}`
          : "Nada acionável agora."
      );
      await refresh();
    } catch (error) {
      toast(`Falha: ${error.message}`);
    } finally {
      button.disabled = false;
      button.textContent = "Analisar agora";
    }
  });

  $("btn-presence").addEventListener("click", async () => {
    const enabled = !(state.data && state.data.presence && state.data.presence.enabled);
    await api("/api/presence", { method: "POST", body: JSON.stringify({ enabled }) });
    toast(enabled ? "Presença discreta ativada." : "Presença discreta desativada.");
    refresh();
  });

  $("btn-save-workspace").addEventListener("click", async () => {
    const name = prompt("Nome do workspace (ex.: estudo, projeto-raft):");
    if (!name) return;
    try {
      await api("/api/workspaces", { method: "POST", body: JSON.stringify({ name }) });
      toast("Workspace salvo com as janelas atuais.");
      refresh();
    } catch (error) {
      toast(`Falha: ${error.message}`);
    }
  });

  $("btn-reload-caps").addEventListener("click", async () => {
    try {
      const res = await api("/api/capabilities/reload", { method: "POST", body: "{}" });
      const ok = (res.capabilities || []).filter((cap) => cap.ok).length;
      toast(`${ok} capacidade(s) carregada(s).`);
      refresh();
    } catch (error) {
      toast(`Falha: ${error.message}`);
    }
  });

  $("btn-purge").addEventListener("click", async () => {
    const res = await api("/api/memories/purge", { method: "POST", body: "{}" });
    toast(`${res.removed} memórias expiradas removidas.`);
    refresh();
  });

  $("btn-clear-obs").addEventListener("click", async () => {
    if (!confirm("Apagar todas as observações de uso?")) return;
    const res = await api("/api/memories?kind=observation", { method: "DELETE" });
    toast(`${res.deleted} observações apagadas.`);
    refresh();
  });

  let searchTimer = null;
  $("memory-query").addEventListener("input", (event) => {
    state.query = event.target.value.trim();
    clearTimeout(searchTimer);
    searchTimer = setTimeout(refresh, 250);
  });

  $("chat-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("chat-input");
    const message = input.value.trim();
    if (!message) return;
    input.value = "";
    state.chat.push({ role: "user", text: message });
    renderChat();
    try {
      const res = await api("/api/chat", { method: "POST", body: JSON.stringify({ message }) });
      const meta = `${res.provider} · ${res.latency_ms} ms${res.error ? " · erro: " + res.error : ""}`;
      state.chat.push({ role: "agent", text: res.answer, meta });
    } catch (error) {
      state.chat.push({ role: "agent", text: `Falha ao responder: ${error.message}` });
    }
    renderChat();
  });

  $("share-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const kind = $("share-kind").value;
    const value = $("share-value").value.trim();
    if (!value) return;
    const payload = { kind };
    if (kind === "text") payload.text = value;
    else if (kind === "project") payload.name = value;
    else if (kind === "url") payload.url = value;
    else payload.path = value;
    try {
      const res = await api("/api/semantic/share", { method: "POST", body: JSON.stringify(payload) });
      toast(res.value || "Contexto compartilhado.");
      $("share-value").value = "";
      refresh();
    } catch (error) {
      toast(`Falha ao compartilhar: ${error.message}`);
    }
  });

  $("ask-enabled").addEventListener("change", async (event) => {
    await api("/api/interaction", { method: "POST", body: JSON.stringify({ enabled: event.target.checked }) });
    toast(event.target.checked ? "Perguntas ativadas." : "Perguntas desativadas.");
    refresh();
  });

  $("btn-ask-save").addEventListener("click", async () => {
    const perHour = Math.max(0, Math.min(12, Number($("ask-frequency").value) || 0));
    await api("/api/interaction", { method: "POST", body: JSON.stringify({ questions_per_hour: perHour }) });
    toast(`Frequência máxima: ${perHour} pergunta(s)/hora.`);
    refresh();
  });

  $("idle-enabled").addEventListener("change", async (event) => {
    await api("/api/idle", { method: "POST", body: JSON.stringify({ enabled: event.target.checked }) });
    toast(event.target.checked ? "Detecção de inatividade ativada." : "Detecção de inatividade desativada.");
    refresh();
  });

  $("idle-threshold").addEventListener("change", async (event) => {
    const minutes = Math.max(1, Math.min(120, Number(event.target.value) || 5));
    await api("/api/idle", { method: "POST", body: JSON.stringify({ threshold_seconds: minutes * 60 }) });
    toast(`Inatividade considerada após ${minutes} min.`);
    refresh();
  });

  $("btn-idle-toggle").addEventListener("click", async () => {
    const idle = !(state.data && state.data.idle && state.data.idle.idle);
    await api("/api/idle", { method: "POST", body: JSON.stringify({ idle }) });
    toast(idle ? "Marcado como ausente: contagem pausada." : "Marcado como presente.");
    refresh();
  });

  const systemAction = async (action, body = {}, success) => {
    try {
      const res = await api(`/api/system/${action}`, { method: "POST", body: JSON.stringify(body) });
      toast(success);
      return res;
    } catch (error) {
      toast(`Falha em ${action}: ${error.message}`);
      return null;
    } finally {
      refresh();
    }
  };

  $("btn-svc-start").addEventListener("click", () => systemAction("start", {}, "Serviço iniciado."));
  $("btn-svc-stop").addEventListener("click", async () => {
    if (!confirm("Parar o serviço do Ambient? A interface deixará de responder até reiniciar.")) return;
    await systemAction("stop", {}, "Serviço parado.");
  });
  $("btn-svc-restart").addEventListener("click", async () => {
    if (!confirm("Reiniciar o Ambient agora? A interface fica alguns segundos fora do ar.")) return;
    await systemAction("restart", {}, "Serviço reiniciado.");
  });

  $("startup-toggle").addEventListener("change", async (event) => {
    const enable = event.target.checked;
    if (enable) {
      await systemAction("enable", { start: true }, "Início automático ativado.");
    } else {
      const stop = confirm("Início automático desativado. Parar o serviço agora?\n\nOK = parar · Cancelar = manter rodando.");
      await systemAction("disable", { stop }, "Início automático desativado.");
    }
  });

  $("btn-logs").addEventListener("click", loadLogs);

  $("btn-doctor").addEventListener("click", async () => {
    try {
      const report = await api("/api/doctor");
      const failed = (report.checks || []).filter((check) => !check.ok);
      toast(report.ok ? "Diagnóstico: tudo certo." : `Diagnóstico: ${failed.length} item(ns) para revisar.`);
      const box = $("system-logs");
      box.hidden = false;
      box.textContent = (report.checks || [])
        .map((check) => `[${check.ok ? "ok  " : "FALHA"}] ${check.name} — ${check.detail}${!check.ok && check.hint ? `\n        ${check.hint}` : ""}`)
        .join("\n");
    } catch (error) {
      toast(`Falha no diagnóstico: ${error.message}`);
    }
  });

  async function submitOnboarding(payload) {
    try {
      const res = await api("/api/onboarding", { method: "POST", body: JSON.stringify(payload) });
      const dialog = $("onboarding");
      if (dialog.open) dialog.close();
      toast(res.startup_error ? `Configurado, mas: ${res.startup_error}` : "Configuração salva.");
      refresh();
    } catch (error) {
      toast(`Falha ao salvar: ${error.message}`);
    }
  }

  $("btn-onboarding-save").addEventListener("click", () =>
    submitOnboarding({
      action: "complete",
      choices: {
        monitoring: $("ob-monitoring").checked,
        memory: $("ob-memory").checked,
        proactive: $("ob-proactive").checked,
        idle_detection: $("ob-idle").checked,
        startup: $("ob-startup").checked && !$("ob-startup").disabled,
      },
    })
  );

  $("btn-onboarding-later").addEventListener("click", () => submitOnboarding({ action: "defer" }));

  refresh();
  setInterval(refresh, 3000);
  renderChat();
})();
