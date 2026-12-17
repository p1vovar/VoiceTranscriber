(() => {
  const BUILTIN_FONTS = [
    { id: "system", label: "Системный (Segoe UI)", stack: '"Segoe UI", system-ui, -apple-system, sans-serif' },
    { id: "mono", label: "Моноширинный (Consolas)", stack: '"Cascadia Code", "JetBrains Mono", Consolas, monospace' },
    { id: "serif", label: "С засечками (Georgia)", stack: 'Georgia, "Times New Roman", serif' },
  ];

  const ACCENT_PALETTE = [
    { id: "slate",   400: "#94a3b8", 500: "#64748b", 600: "#475569" },
    { id: "zinc",    400: "#a1a1aa", 500: "#71717a", 600: "#52525b" },
    { id: "red",     400: "#f87171", 500: "#ef4444", 600: "#dc2626" },
    { id: "orange",  400: "#fb923c", 500: "#f97316", 600: "#ea580c" },
    { id: "amber",   400: "#fbbf24", 500: "#f59e0b", 600: "#d97706" },
    { id: "lime",    400: "#a3e635", 500: "#84cc16", 600: "#65a30d" },
    { id: "emerald", 400: "#34d399", 500: "#10b981", 600: "#059669" },
    { id: "teal",    400: "#2dd4bf", 500: "#14b8a6", 600: "#0d9488" },
    { id: "cyan",    400: "#22d3ee", 500: "#06b6d4", 600: "#0891b2" },
    { id: "sky",     400: "#38bdf8", 500: "#0ea5e9", 600: "#0284c7" },
    { id: "blue",    400: "#60a5fa", 500: "#3b82f6", 600: "#2563eb" },
    { id: "indigo",  400: "#818cf8", 500: "#6366f1", 600: "#4f46e5" },
    { id: "violet",  400: "#a78bfa", 500: "#8b5cf6", 600: "#7c3aed" },
    { id: "purple",  400: "#c084fc", 500: "#a855f7", 600: "#9333ea" },
    { id: "fuchsia", 400: "#e879f9", 500: "#d946ef", 600: "#c026d3" },
    { id: "rose",    400: "#fb7185", 500: "#f43f5e", 600: "#e11d48" },
  ];

  const SPEAKER_COLORS = [
    "#3b82f6",
    "#10b981",
    "#f59e0b",
    "#ec4899",
    "#8b5cf6",
    "#06b6d4",
    "#f97316",
    "#84cc16",
  ];

  function getSpeakerColor(speakerId) {
    const match = String(speakerId || "").match(/(\d+)$/);
    const idx = match ? Math.max(0, Number(match[1]) - 1) : 0;
    return SPEAKER_COLORS[idx % SPEAKER_COLORS.length];
  }

  function hexToRgba(hex, alpha) {
    const clean = hex.replace("#", "");
    const r = parseInt(clean.slice(0, 2), 16);
    const g = parseInt(clean.slice(2, 4), 16);
    const b = parseInt(clean.slice(4, 6), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  const state = {
    settings: {},
    history: [],
    themes: [],
    fonts: [],
    devices: [],
    models: [],
    hardware: {},
    activeItemId: null,
    viewMode: "text", // text | segments
    recording: false,
    paused: false,
    transcribing: false,
    appendPrefix: "",
    appendTargetId: null,
    pollTimer: null,
    saveTimer: null,
    loadedFonts: new Set(),
    toastTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  // ------------------------------------------------------------------
  // Helpers
  // ------------------------------------------------------------------
  function formatDuration(sec) {
    const total = Math.max(0, Math.floor(sec || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  function countWords(text) {
    const trimmed = (text || "").trim();
    if (!trimmed) return 0;
    return trimmed.split(/\s+/).length;
  }

  function showToast(message, type = "info") {
    const el = $("toast");
    el.textContent = message;
    el.className = `toast ${type}`;
    el.classList.remove("hidden");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  function updateIdleDockLabel() {
    if (state.recording) return;
    $("rec-state-label").textContent = state.activeItemId
      ? "Дозаписать в этот текст"
      : "Готов к записи";
  }

  function resetEditorToEmpty() {
    if (state.recording || state.transcribing) {
      showToast("Дождись окончания текущей записи или расшифровки");
      return;
    }
    state.activeItemId = null;
    state.appendPrefix = "";
    state.appendTargetId = null;
    $("transcript-title-input").value = "";
    $("transcript-editor").value = "";
    $("transcript-meta-text").textContent = "";
    $("transcript-segments").innerHTML = "";
    renderSpeakersBar(null);
    $("save-status").textContent = "Готов к работе";
    updateWordStats("");
    setTranscriptMode("text");
    updateIdleDockLabel();
    renderHistory();
  }

  // ------------------------------------------------------------------
  // Themes, Fonts & Appearance
  // ------------------------------------------------------------------
  async function registerCustomFonts(fonts) {
    for (const f of fonts) {
      if (state.loadedFonts.has(f.id)) continue;
      try {
        const face = new FontFace(f.family, `url(${f.data_url})`);
        await face.load();
        document.fonts.add(face);
        state.loadedFonts.add(f.id);
      } catch (err) {
        console.warn("Failed to load font:", f.filename, err);
      }
    }
  }

  function resolveFontStack(fontId) {
    const builtin = BUILTIN_FONTS.find((b) => b.id === fontId);
    if (builtin) return builtin.stack;
    const custom = state.fonts.find((f) => f.id === fontId);
    if (custom) return `"${custom.family}", "Segoe UI", sans-serif`;
    return BUILTIN_FONTS[0].stack;
  }

  function applyAppearance() {
    const s = state.settings;
    // Theme CSS
    const theme = state.themes.find((t) => t.id === s.theme) || state.themes[0];
    if (theme) {
      $("active-theme-style").textContent = theme.css;
    }

    // Scale & Typography
    const root = document.documentElement;
    const scale = Math.min(130, Math.max(85, Number(s.ui_scale) || 100));
    const fontSize = Math.min(28, Math.max(12, Number(s.transcript_font_size) || 16));
    const lineHeight = Math.min(2.1, Math.max(1.3, Number(s.transcript_line_height) || 1.65));

    root.style.setProperty("--ui-zoom", (scale / 100).toFixed(2));
    root.style.setProperty("--transcript-size", `${fontSize}px`);
    root.style.setProperty("--transcript-lh", String(lineHeight));
    root.style.setProperty("--font-ui", resolveFontStack(s.ui_font));
    root.style.setProperty("--font-transcript", resolveFontStack(s.transcript_font));

    // Accent color override (if user picked one from palette)
    const accentEntry = ACCENT_PALETTE.find((c) => c.id === s.accent_color);
    const shade = [400, 500, 600].includes(Number(s.accent_shade)) ? Number(s.accent_shade) : 500;
    if (accentEntry) {
      const mainHex = accentEntry[shade];
      const hoverHex = accentEntry[shade === 400 ? 500 : 600];
      root.style.setProperty("--accent", mainHex);
      root.style.setProperty("--accent-hover", hoverHex);
      root.style.setProperty("--accent-soft", hexToRgba(mainHex, 0.15));
      root.style.setProperty("--accent-glow", hexToRgba(mainHex, 0.36));
      root.style.setProperty("--wave-color", mainHex);
    } else {
      ["--accent", "--accent-hover", "--accent-soft", "--accent-glow", "--wave-color"].forEach(
        (prop) => root.style.removeProperty(prop)
      );
    }

    // Quick header pills
    $("pill-model").textContent = s.model || "large-v3-turbo";
    const langLabels = { auto: "Язык: Авто", ru: "Язык: Русский", en: "Язык: English" };
    $("pill-lang").textContent = langLabels[s.language] || s.language;

    const diarPill = $("pill-diar");
    if (diarPill) {
      const diarOn = s.diarization_enabled !== false;
      const spkCount = Number(s.diarization_speakers) || 0;
      diarPill.textContent = !diarOn
        ? "Спикеры: Выкл"
        : spkCount === 1
          ? "1 человек"
          : spkCount > 1
            ? `Спикеры: ${spkCount}`
            : "Спикеры: Авто";
      diarPill.classList.toggle("meta-pill-off", !diarOn);
    }

    // Redraw waveform in new theme colors if idle
    if (!state.recording) {
      drawWaveform(new Array(56).fill(0));
    }
  }

  // ------------------------------------------------------------------
  // Waveform Canvas
  // ------------------------------------------------------------------
  function drawWaveform(levels) {
    const canvas = $("waveform-canvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const width = Math.max(120, Math.floor(rect.width || 460));
    const height = Math.max(36, Math.floor(rect.height || 40));

    if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
      canvas.width = width * dpr;
      canvas.height = height * dpr;
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const styles = getComputedStyle(document.documentElement);
    const activeColor = styles.getPropertyValue("--wave-color").trim() || "#3b82f6";
    const idleColor = styles.getPropertyValue("--wave-idle").trim() || "rgba(148,163,184,0.22)";

    const count = levels.length || 56;
    const gap = 3;
    const barWidth = Math.max(2, (width - gap * (count - 1)) / count);
    const centerY = height / 2;
    const maxBarH = height - 6;

    for (let i = 0; i < count; i++) {
      const val = Math.max(0, Math.min(1, levels[i] || 0));
      const barH = Math.max(3, val * maxBarH);
      const x = i * (barWidth + gap);
      const y = centerY - barH / 2;

      ctx.fillStyle = state.recording && !state.paused && val > 0.02 ? activeColor : idleColor;
      ctx.beginPath();
      ctx.roundRect(x, y, barWidth, barH, barWidth / 2);
      ctx.fill();
    }
  }

  // ------------------------------------------------------------------
  // Recording Flow
  // ------------------------------------------------------------------
  function setShimmer(visible, text = "Расшифровываю...") {
    const el = $("shimmer-status");
    if (!visible) {
      el.classList.add("hidden");
      return;
    }
    $("shimmer-label").textContent = text;
    el.classList.remove("hidden");
  }

  function setRecordingUI(isRecording, isPaused = false) {
    state.recording = isRecording;
    state.paused = isPaused;

    $("btn-rec-main").classList.toggle("recording", isRecording);
    $("rec-timer").classList.toggle("recording", isRecording && !isPaused);
    $("btn-rec-cancel").classList.toggle("hidden", !isRecording);
    $("btn-rec-pause").classList.toggle("hidden", !isRecording);
    $("icon-pause").classList.toggle("hidden", isPaused);
    $("icon-play").classList.toggle("hidden", !isPaused);
    $("pill-live").classList.toggle(
      "hidden",
      !isRecording || isPaused || state.settings.realtime_enabled === false
    );

    if (!isRecording) {
      $("rec-timer").textContent = "00:00";
      updateIdleDockLabel();
      drawWaveform(new Array(56).fill(0));
      setShimmer(false);
    } else if (isPaused) {
      $("rec-state-label").textContent = "На паузе";
      setShimmer(false);
    } else {
      $("rec-state-label").textContent = state.appendTargetId
        ? "Дозапись..."
        : "Идёт запись...";
      if (state.settings.realtime_enabled !== false) {
        setShimmer(true, "Слушаю...");
      } else {
        setShimmer(true, "Идёт запись...");
      }
    }
  }

  function startStatusPolling() {
    stopStatusPolling();
    state.pollTimer = setInterval(async () => {
      if (!state.recording) return;
      try {
        const st = await window.pywebview.api.get_recording_status();
        if (!st.recording) {
          stopStatusPolling();
          setRecordingUI(false);
          return;
        }
        $("rec-timer").textContent = formatDuration(st.elapsed);
        drawWaveform(st.levels || []);
      } catch (_) {}
    }, 55);
  }

  function stopStatusPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  async function handleRecordToggle(fromHotkey = false) {
    if (!state.recording) {
      if (state.transcribing) {
        showToast("Дождись окончания текущей расшифровки");
        return;
      }
      const targetId = state.activeItemId || null;
      // Preserve existing text when appending to an open transcript
      state.appendTargetId = targetId;
      state.appendPrefix = targetId ? ($("transcript-editor").value || "").trimEnd() : "";

      const res = await window.pywebview.api.start_recording(targetId);
      if (!res.ok) {
        state.appendTargetId = null;
        state.appendPrefix = "";
        showToast(res.error || "Не удалось начать запись", "error");
        return;
      }
      setTranscriptMode("text");
      setRecordingUI(true, false);
      startStatusPolling();
    } else {
      stopStatusPolling();
      setRecordingUI(false);
      const res = await window.pywebview.api.stop_recording_and_transcribe(fromHotkey);
      if (!res.ok) {
        showToast(res.error || "Ошибка остановки записи", "error");
      }
    }
  }

  async function handleRecordPause() {
    if (!state.recording) return;
    const res = await window.pywebview.api.pause_recording();
    if (res.ok) {
      setRecordingUI(true, Boolean(res.paused));
    }
  }

  async function handleRecordCancel() {
    if (!state.recording) return;
    stopStatusPolling();
    await window.pywebview.api.cancel_recording();
    // Restore previous text if user cancelled an append recording
    if (state.appendTargetId) {
      $("transcript-editor").value = state.appendPrefix;
      updateWordStats(state.appendPrefix);
    } else {
      $("transcript-editor").value = "";
      updateWordStats("");
    }
    state.appendTargetId = null;
    state.appendPrefix = "";
    setRecordingUI(false);
    showToast("Запись отменена");
  }

  // ------------------------------------------------------------------
  // History & Transcript View
  // ------------------------------------------------------------------
  function renderHistory() {
    const query = ($("history-search").value || "").trim().toLowerCase();
    const list = $("history-list");
    const items = state.history.filter((item) => {
      if (!query) return true;
      const speakerNames = Object.values(item.speakers || {}).join(" ").toLowerCase();
      return (
        (item.title || "").toLowerCase().includes(query) ||
        (item.text || "").toLowerCase().includes(query) ||
        speakerNames.includes(query)
      );
    });

    $("history-count").textContent = String(state.history.length);
    list.innerHTML = "";

    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "history-empty";
      empty.textContent = query ? "Ничего не найдено" : "Пока нет расшифровок";
      list.appendChild(empty);
      return;
    }

    for (const item of items) {
      const row = document.createElement("div");
      row.className = `history-item${item.id === state.activeItemId ? " active" : ""}`;
      const iconSvg =
        item.source_type === "file"
          ? '<svg class="history-item-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/></svg>'
          : '<svg class="history-item-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/></svg>';

      row.innerHTML = `
        <div class="history-item-top">
          ${iconSvg}
          <span class="history-item-title"></span>
        </div>
        <div class="history-item-meta">
          <span class="history-item-date"></span>
          <span class="history-item-dur"></span>
        </div>
        <button class="history-delete" title="Удалить">
          <svg class="icon" style="width:14px;height:14px" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>
          </svg>
        </button>
      `;
      row.querySelector(".history-item-title").textContent = item.title || "Без названия";
      row.querySelector(".history-item-date").textContent = item.created_at || "";
      row.querySelector(".history-item-dur").textContent = formatDuration(item.duration);

      row.addEventListener("click", (e) => {
        if (e.target.closest(".history-delete")) return;
        openHistoryItem(item.id);
      });

      row.querySelector(".history-delete").addEventListener("click", async (e) => {
        e.stopPropagation();
        const res = await window.pywebview.api.delete_history_item(item.id);
        if (res.ok) {
          state.history = res.history || [];
          if (state.activeItemId === item.id) {
            resetEditorToEmpty();
          } else {
            renderHistory();
          }
          showToast("Удалено из истории");
        }
      });

      list.appendChild(row);
    }
  }

  function openHistoryItem(id, force = false) {
    if (!force && (state.recording || state.transcribing)) {
      showToast("Дождись окончания текущей записи или расшифровки");
      return;
    }
    const item = state.history.find((i) => i.id === id);
    if (!item) return;
    state.activeItemId = item.id;
    renderHistory();

    $("transcript-title-input").value = item.title || "";
    $("transcript-editor").value = item.text || "";

    const metaParts = [];
    if (item.created_at) metaParts.push(item.created_at);
    if (item.duration) metaParts.push(formatDuration(item.duration));
    const spkTotal = Object.keys(item.speakers || {}).length;
    if (spkTotal >= 2) metaParts.push(`Собеседников: ${spkTotal}`);
    if (item.language) metaParts.push(`Язык: ${item.language.toUpperCase()}`);
    if (item.device) metaParts.push(item.device.toUpperCase());
    $("transcript-meta-text").textContent = metaParts.join("  •  ");

    renderSpeakersBar(item);
    renderSegments(item.segments || [], item.speakers || {});
    updateWordStats(item.text || "");
    $("save-status").textContent = item.saved_path
      ? `Файл: ${item.saved_path}`
      : "Сохранено в истории";

    setTranscriptMode(state.viewMode);
    updateIdleDockLabel();
  }

  function renderSpeakersBar(item) {
    const bar = $("speakers-bar");
    const list = $("speakers-list");
    if (!bar || !list) return;

    const speakers = item && item.speakers && typeof item.speakers === "object" ? item.speakers : {};
    const entries = Object.entries(speakers);
    if (!item || !entries.length) {
      bar.classList.add("hidden");
      list.innerHTML = "";
      return;
    }

    bar.classList.remove("hidden");
    list.innerHTML = "";

    const fitInputWidth = (input) => {
      const len = Math.max(8, Math.min(26, (input.value || "").length + 2));
      input.style.width = `${len}ch`;
    };

    for (const [speakerId, speakerName] of entries) {
      const chip = document.createElement("div");
      chip.className = "speaker-chip";

      const dot = document.createElement("span");
      dot.className = "speaker-dot";
      dot.style.background = getSpeakerColor(speakerId);

      const input = document.createElement("input");
      input.type = "text";
      input.className = "speaker-name-input";
      input.value = speakerName || speakerId;
      input.maxLength = 60;
      input.setAttribute("data-speaker-id", speakerId);
      input.title = "Введи имя и нажми Enter";
      fitInputWidth(input);

      const editIcon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      editIcon.setAttribute("class", "speaker-edit-icon");
      editIcon.setAttribute("viewBox", "0 0 24 24");
      editIcon.setAttribute("fill", "none");
      editIcon.setAttribute("stroke", "currentColor");
      editIcon.setAttribute("stroke-width", "1.8");
      editIcon.setAttribute("stroke-linecap", "round");
      editIcon.setAttribute("stroke-linejoin", "round");
      editIcon.innerHTML =
        '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>';

      let currentName = speakerName || speakerId;
      let cancelled = false;
      let saving = false;

      const commitRename = async () => {
        if (cancelled) {
          cancelled = false;
          return;
        }
        if (saving) return;
        const proposed = input.value.trim();
        if (proposed === currentName) {
          input.value = currentName;
          fitInputWidth(input);
          return;
        }
        saving = true;
        try {
          await flushAutosave();
          const res = await window.pywebview.api.rename_speaker(item.id, speakerId, proposed);
          if (res && res.ok && res.item) {
            const idx = state.history.findIndex((i) => i.id === item.id);
            if (idx >= 0) state.history[idx] = res.item;
            currentName = (res.item.speakers && res.item.speakers[speakerId]) || currentName;
            input.value = currentName;
            fitInputWidth(input);
            $("transcript-editor").value = res.item.text || "";
            updateWordStats(res.item.text || "");
            renderSegments(res.item.segments || [], res.item.speakers || {});
            renderHistory();
            if (!res.unchanged) {
              $("save-status").textContent = `Сохранено в ${res.item.updated_at || ""}`;
              showToast(`«${res.old_name}» → «${res.new_name}»`, "success");
            }
          } else {
            input.value = currentName;
            fitInputWidth(input);
            if (res && res.error) showToast(res.error, "error");
          }
        } finally {
          saving = false;
        }
      };

      input.addEventListener("input", () => fitInputWidth(input));

      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          commitRename();
          input.blur();
        } else if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          cancelled = true;
          input.value = currentName;
          fitInputWidth(input);
          input.blur();
        }
      });

      input.addEventListener("blur", commitRename);

      chip.addEventListener("click", (e) => {
        if (e.target !== input) {
          input.focus();
          input.select();
        }
      });

      chip.appendChild(dot);
      chip.appendChild(input);
      chip.appendChild(editIcon);
      list.appendChild(chip);
    }
  }

  function renderSegments(segments, speakers = {}) {
    const container = $("transcript-segments");
    container.innerHTML = "";
    if (!segments.length) {
      const empty = document.createElement("div");
      empty.className = "history-empty";
      empty.textContent = "Таймкоды для этой записи отсутствуют";
      container.appendChild(empty);
      return;
    }
    const spkMap = speakers || {};
    for (const seg of segments) {
      const row = document.createElement("div");
      row.className = "segment-row";
      const time = document.createElement("span");
      time.className = "segment-time";
      time.textContent = `${formatDuration(seg.start)} - ${formatDuration(seg.end)}`;
      row.appendChild(time);

      if (seg.speaker && spkMap[seg.speaker]) {
        const spkBadge = document.createElement("button");
        spkBadge.type = "button";
        spkBadge.className = "segment-speaker";
        spkBadge.title = "Нажми, чтобы переименовать собеседника";
        const dot = document.createElement("span");
        dot.className = "speaker-dot";
        dot.style.background = getSpeakerColor(seg.speaker);
        const lbl = document.createElement("span");
        lbl.textContent = spkMap[seg.speaker];
        spkBadge.appendChild(dot);
        spkBadge.appendChild(lbl);
        spkBadge.addEventListener("click", () => {
          const targetInput = document.querySelector(
            `.speaker-name-input[data-speaker-id="${seg.speaker}"]`
          );
          if (targetInput) {
            targetInput.focus();
            targetInput.select();
          }
        });
        row.appendChild(spkBadge);
      }

      const text = document.createElement("div");
      text.className = "segment-text";
      text.textContent = seg.text || "";
      row.appendChild(text);
      container.appendChild(row);
    }
  }

  function setTranscriptMode(mode) {
    state.viewMode = mode;
    $("btn-mode-text").classList.toggle("active", mode === "text");
    $("btn-mode-segments").classList.toggle("active", mode === "segments");
    document.querySelector(".transcript-surface").classList.toggle("hidden", mode !== "text");
    $("transcript-segments").classList.toggle("hidden", mode !== "segments");
  }

  function updateWordStats(text) {
    const words = countWords(text);
    const chars = (text || "").length;
    $("word-stats").textContent = `${words} слов  •  ${chars} символов`;
  }

  async function flushAutosave() {
    if (!state.activeItemId || !state.saveTimer) return;
    clearTimeout(state.saveTimer);
    state.saveTimer = null;
    const id = state.activeItemId;
    const text = $("transcript-editor").value;
    const title = $("transcript-title-input").value;
    const res = await window.pywebview.api.update_transcript(id, text, title);
    if (res.ok && res.item) {
      const idx = state.history.findIndex((i) => i.id === id);
      if (idx >= 0) state.history[idx] = res.item;
      renderHistory();
      $("save-status").textContent = `Сохранено в ${res.item.updated_at || ""}`;
    }
  }

  function scheduleAutosave() {
    if (!state.activeItemId) return;
    $("save-status").textContent = "Сохранение...";
    clearTimeout(state.saveTimer);
    state.saveTimer = setTimeout(() => {
      state.saveTimer = null;
      const id = state.activeItemId;
      if (!id) return;
      const text = $("transcript-editor").value;
      const title = $("transcript-title-input").value;
      window.pywebview.api.update_transcript(id, text, title).then((res) => {
        if (res.ok && res.item) {
          const idx = state.history.findIndex((i) => i.id === id);
          if (idx >= 0) state.history[idx] = res.item;
          renderHistory();
          $("save-status").textContent = `Сохранено в ${res.item.updated_at || ""}`;
        }
      });
    }, 450);
  }

  // ------------------------------------------------------------------
  // Settings Modal
  // ------------------------------------------------------------------
  function renderThemesGrid() {
    const grid = $("themes-grid");
    grid.innerHTML = "";
    const activeTheme = state.settings.theme || "deep-slate";

    const groups = [
      { key: "standard", title: "Стандартные" },
      { key: "style", title: "Стили" },
      { key: "custom", title: "Свои" },
    ];

    for (const g of groups) {
      const items = state.themes.filter((t) => (t.category || "custom") === g.key);
      const section = document.createElement("div");
      section.className = "theme-group";

      const heading = document.createElement("div");
      heading.className = "theme-group-title";
      heading.textContent = g.title;
      section.appendChild(heading);

      if (!items.length) {
        const empty = document.createElement("div");
        empty.className = "theme-group-empty";
        empty.textContent = "Нажми «Загрузить .css» или закинь файл в папку тем";
        section.appendChild(empty);
      } else {
        for (const t of items) {
          const card = document.createElement("button");
          card.type = "button";
          card.className = `theme-card${t.id === activeTheme ? " active" : ""}`;
          card.innerHTML = `
            <div class="theme-swatch">
              <span class="theme-swatch-dot"></span>
            </div>
            <div class="theme-card-text">
              <div class="theme-card-name"></div>
              <div class="theme-card-desc"></div>
            </div>
          `;
          card.querySelector(".theme-swatch").style.background = t.bg;
          card.querySelector(".theme-swatch-dot").style.background = t.accent;
          card.querySelector(".theme-card-name").textContent = t.name;
          card.querySelector(".theme-card-desc").textContent = t.desc || `${t.id}.css`;
          card.addEventListener("click", async () => {
            await patchSettings({ theme: t.id });
            renderThemesGrid();
          });
          section.appendChild(card);
        }
      }
      grid.appendChild(section);
    }
  }

  function renderFontControls() {
    const options = [
      ...BUILTIN_FONTS.map((b) => ({ id: b.id, label: b.label })),
      ...state.fonts.map((f) => ({ id: f.id, label: `${f.family} (свой)` })),
    ];

    for (const selectId of ["select-ui-font", "select-transcript-font"]) {
      const sel = $(selectId);
      sel.innerHTML = "";
      for (const opt of options) {
        const o = document.createElement("option");
        o.value = opt.id;
        o.textContent = opt.label;
        sel.appendChild(o);
      }
    }
    $("select-ui-font").value = state.settings.ui_font || "system";
    $("select-transcript-font").value = state.settings.transcript_font || "system";

    const list = $("custom-fonts-list");
    list.innerHTML = "";
    if (!state.fonts.length) {
      const empty = document.createElement("div");
      empty.className = "history-empty";
      empty.textContent = "Свои шрифты ещё не загружены";
      list.appendChild(empty);
      return;
    }

    for (const f of state.fonts) {
      const row = document.createElement("div");
      row.className = "font-item";
      row.innerHTML = `
        <div class="font-item-info">
          <span class="font-item-name"></span>
          <span class="font-item-preview">Съешь ещё этих мягких французских булок, 12345</span>
        </div>
        <button class="btn btn-ghost btn-sm btn-danger-text">Удалить</button>
      `;
      row.querySelector(".font-item-name").textContent = `${f.family} (${f.filename})`;
      row.querySelector(".font-item-preview").style.fontFamily = `"${f.family}", sans-serif`;
      row.querySelector("button").addEventListener("click", async () => {
        const res = await window.pywebview.api.delete_font(f.filename);
        if (res.ok) {
          state.fonts = res.fonts || [];
          state.settings = res.settings || state.settings;
          renderFontControls();
          applyAppearance();
          showToast("Шрифт удалён");
        }
      });
      list.appendChild(row);
    }
  }

  function renderDevicesSelect() {
    const sel = $("select-mic");
    sel.innerHTML = "";
    const defOpt = document.createElement("option");
    defOpt.value = "";
    defOpt.textContent = "Системный микрофон по умолчанию";
    sel.appendChild(defOpt);

    for (const d of state.devices) {
      const o = document.createElement("option");
      o.value = String(d.id);
      o.textContent = d.is_default ? `${d.name} (по умолчанию)` : d.name;
      sel.appendChild(o);
    }
    sel.value = state.settings.mic_device != null ? String(state.settings.mic_device) : "";
  }

  function renderModelsSelect() {
    const sel = $("select-model");
    sel.innerHTML = "";
    for (const m of state.models) {
      const o = document.createElement("option");
      o.value = m.id;
      o.textContent = m.label;
      sel.appendChild(o);
    }
    sel.value = state.settings.model || "large-v3-turbo";
    updateModelDesc();
  }

  function updateModelDesc() {
    const id = $("select-model").value;
    const found = state.models.find((m) => m.id === id);
    $("model-desc").textContent = found ? found.desc : "";
  }

  function renderAccentPalette() {
    const container = $("accent-swatches");
    container.innerHTML = "";
    const activeColor = state.settings.accent_color || null;
    const shade = [400, 500, 600].includes(Number(state.settings.accent_shade))
      ? Number(state.settings.accent_shade)
      : 500;

    for (const c of ACCENT_PALETTE) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `accent-swatch${c.id === activeColor ? " active" : ""}`;
      btn.style.background = c[shade];
      btn.title = c.id;
      btn.addEventListener("click", async () => {
        await patchSettings({ accent_color: c.id });
        renderAccentPalette();
      });
      container.appendChild(btn);
    }

    document.querySelectorAll(".shade-btn").forEach((b) => {
      b.classList.toggle("active", Number(b.getAttribute("data-shade")) === shade);
    });
  }

  function renderReplacements() {
    $("toggle-replacements").checked = state.settings.replacements_enabled !== false;
    const list = $("replacements-list");
    list.innerHTML = "";
    const rules = state.settings.word_replacements || [];
    if (!rules.length) {
      const empty = document.createElement("div");
      empty.className = "history-empty";
      empty.textContent = "Правила замены пока не добавлены";
      list.appendChild(empty);
      return;
    }

    rules.forEach((rule, idx) => {
      const row = document.createElement("div");
      row.className = "font-item";
      row.innerHTML = `
        <div class="font-item-info">
          <span class="font-item-name">
            <span class="repl-from"></span>
            <span class="repl-arrow">→</span>
            <span class="repl-to"></span>
          </span>
        </div>
        <button class="btn btn-ghost btn-sm btn-danger-text">Удалить</button>
      `;
      row.querySelector(".repl-from").textContent = rule.find || "";
      row.querySelector(".repl-to").textContent = rule.replace || "";
      row.querySelector("button").addEventListener("click", async () => {
        const next = rules.filter((_, i) => i !== idx);
        await patchSettings({ word_replacements: next });
        renderReplacements();
      });
      list.appendChild(row);
    });
  }

  function renderStats() {
    const grid = $("stats-grid");
    const items = state.history || [];
    const totalCount = items.length;
    const micCount = items.filter((i) => i.source_type === "mic").length;
    const fileCount = items.filter((i) => i.source_type === "file").length;
    const totalWords = items.reduce((acc, i) => acc + countWords(i.text || ""), 0);
    const totalSec = items.reduce((acc, i) => acc + Number(i.duration || 0), 0);
    const totalMin = (totalSec / 60).toFixed(1);

    const langCounts = {};
    for (const i of items) {
      if (i.language) {
        const key = i.language.toUpperCase();
        langCounts[key] = (langCounts[key] || 0) + 1;
      }
    }
    const topLang =
      Object.entries(langCounts).sort((a, b) => b[1] - a[1])[0]?.[0] || "-";

    const cards = [
      { value: String(totalCount), label: "Всего расшифровок" },
      { value: String(totalWords), label: "Слов распознано" },
      { value: `${totalMin} мин`, label: "Аудио обработано" },
      { value: `${micCount} / ${fileCount}`, label: "Микрофон / Файлы" },
      { value: topLang, label: "Основной язык" },
    ];

    grid.innerHTML = "";
    for (const c of cards) {
      const el = document.createElement("div");
      el.className = "stat-card";
      el.innerHTML = `<div class="stat-value"></div><div class="stat-label"></div>`;
      el.querySelector(".stat-value").textContent = c.value;
      el.querySelector(".stat-label").textContent = c.label;
      grid.appendChild(el);
    }
  }

  function syncSettingsUI() {
    const s = state.settings;
    renderThemesGrid();
    renderAccentPalette();
    renderFontControls();
    renderReplacements();
    renderDevicesSelect();
    renderModelsSelect();
    renderStats();

    $("range-ui-scale").value = s.ui_scale ?? 100;
    $("val-ui-scale").textContent = `${s.ui_scale ?? 100}%`;

    $("range-font-size").value = s.transcript_font_size ?? 16;
    $("val-font-size").textContent = `${s.transcript_font_size ?? 16} px`;

    $("range-line-height").value = s.transcript_line_height ?? 1.65;
    $("val-line-height").textContent = Number(s.transcript_line_height ?? 1.65).toFixed(2);

    $("input-save-dir").value = s.save_dir || "";
    $("toggle-auto-save").checked = Boolean(s.auto_save);
    $("toggle-save-timestamps").checked = Boolean(s.save_timestamps);
    $("select-auto-format").value = s.auto_save_format || "txt";

    $("select-language").value = s.language || "auto";
    $("select-device").value = s.device || "auto";
    const beamVal = [2, 5, 8].includes(Number(s.beam_size)) ? String(Number(s.beam_size)) : "5";
    $("select-beam-size").value = beamVal;
    $("input-initial-prompt").value = s.initial_prompt || "";
    $("toggle-realtime").checked = s.realtime_enabled !== false;
    $("toggle-vad").checked = Boolean(s.vad_filter);
    const diarOn = s.diarization_enabled !== false;
    const diarSpk = Number(s.diarization_speakers ?? 0) || 0;
    const diarSens = Math.min(100, Math.max(0, Number(s.diarization_sensitivity ?? 50)));
    $("toggle-diarization").checked = diarOn;
    $("select-diarization-speakers").value = String(diarSpk);
    $("select-diarization-speakers").disabled = !diarOn;
    $("range-diarization-sensitivity").value = diarSens;
    $("val-diarization-sensitivity").textContent = `${diarSens}%`;
    const sensDisabled = !diarOn || diarSpk > 0;
    $("range-diarization-sensitivity").disabled = sensDisabled;
    $("wrap-diarization-sensitivity").classList.toggle("disabled", sensDisabled);

    $("toggle-hotkey").checked = Boolean(s.hotkey_enabled);
    $("input-hotkey").value = s.hotkey_combo || "ctrl+alt+r";
    $("toggle-hotkey-copy").checked = Boolean(s.hotkey_auto_copy);
  }

  async function patchSettings(patch) {
    state.settings = await window.pywebview.api.update_settings(patch);
    applyAppearance();
  }

  // ------------------------------------------------------------------
  // Backend Event Handler
  // ------------------------------------------------------------------
  window.__onBackendEvent = async (eventName, payload) => {
    if (eventName === "settings_updated") {
      if (payload && payload.settings) {
        const prevTheme = state.settings.theme;
        state.settings = payload.settings;
        if (prevTheme !== state.settings.theme) {
          state.themes = await window.pywebview.api.get_themes();
        }
        applyAppearance();
        if (window.location.hash === "#settings") {
          syncSettingsUI();
        }
      }
      return;
    }

    if (eventName === "themes_updated") {
      if (payload && payload.themes) {
        state.themes = payload.themes;
        applyAppearance();
        if (window.location.hash === "#settings") {
          renderThemesGrid();
        }
      }
      return;
    }

    if (eventName === "fonts_updated") {
      if (payload && payload.fonts) {
        state.fonts = payload.fonts;
        await registerCustomFonts(state.fonts);
        applyAppearance();
        if (window.location.hash === "#settings") {
          renderFontControls();
        }
      }
      return;
    }

    if (eventName === "history_updated") {
      if (payload && Array.isArray(payload.history)) {
        state.history = payload.history;
        if (window.location.hash === "#settings") {
          renderStats();
        }
      }
      return;
    }

    if (eventName === "apply_replacements_now") {
      if (state.recording || state.transcribing) return;
      const rules = state.settings.word_replacements || [];
      let text = $("transcript-editor").value || "";
      if (!rules.length || !text) return;
      for (const r of rules) {
        if (!r.find) continue;
        const escaped = r.find.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        text = text.replace(new RegExp(escaped, "gi"), () => r.replace || "");
      }
      $("transcript-editor").value = text;
      updateWordStats(text);
      scheduleAutosave();
      showToast("Замены применены к тексту", "success");
      return;
    }

    if (eventName === "live_state") {
      if (!state.recording || state.paused) return;
      if (payload.busy) {
        setShimmer(true, payload.message || "Расшифровываю...");
      } else {
        setShimmer(true, "Слушаю...");
      }
      return;
    }

    if (eventName === "live_transcript") {
      if (!state.recording) return;
      const chunk = (payload.text || "").trim();
      if (!chunk) return;
      const combined = state.appendPrefix ? `${state.appendPrefix} ${chunk}` : chunk;
      const editor = $("transcript-editor");
      editor.value = combined;
      editor.scrollTop = editor.scrollHeight;
      updateWordStats(combined);
      $("save-status").textContent = "В реальном времени";
      return;
    }

    if (eventName === "transcribe_start") {
      state.transcribing = true;
      if (window.location.hash === "#settings") return;
      const isAppend = Boolean(payload.append_to_id);
      if (!isAppend) {
        state.activeItemId = null;
        state.appendPrefix = "";
        renderSpeakersBar(null);
        renderHistory();
        $("transcript-title-input").value = payload.title || "";
        if (!state.settings.realtime_enabled) {
          $("transcript-editor").value = "";
        }
      }
      $("progress-title").textContent = isAppend
        ? "Финальная дозапись..."
        : payload.title || "Расшифровка...";
      $("progress-status").textContent = "Уточнение текста...";
      $("progress-bar-fill").style.width = "10%";
      $("progress-banner").classList.remove("hidden");
      $("transcript-meta-text").textContent = "Обработка...";
      setTranscriptMode("text");
      setShimmer(true, isAppend ? "Уточняю дозаписанный текст..." : "Расшифровываю...");
      return;
    }

    if (eventName === "transcribe_status") {
      const msg = payload.message || "";
      $("progress-status").textContent = msg;
      if (msg) setShimmer(true, msg);
      return;
    }

    if (eventName === "transcribe_progress") {
      const pct = Math.max(10, Math.min(99, Math.round((payload.progress || 0) * 100)));
      $("progress-bar-fill").style.width = `${pct}%`;
      $("progress-status").textContent = `Расшифровка... ${pct}%`;
      setShimmer(true, `Расшифровываю... ${pct}%`);
      if (payload.partial_text) {
        const prefix = payload.append_to_id ? state.appendPrefix : "";
        const combined = prefix ? `${prefix} ${payload.partial_text}` : payload.partial_text;
        const editor = $("transcript-editor");
        editor.value = combined;
        editor.scrollTop = editor.scrollHeight;
        updateWordStats(combined);
      }
      return;
    }

    if (eventName === "transcribe_done") {
      state.transcribing = false;
      const item = payload.item;
      if (window.location.hash === "#settings") {
        if (item) {
          if (payload.updated) {
            const idx = state.history.findIndex((i) => i.id === item.id);
            if (idx >= 0) state.history[idx] = item;
            else state.history.unshift(item);
          } else {
            state.history.unshift(item);
          }
          renderStats();
        }
        return;
      }
      $("progress-banner").classList.add("hidden");
      setShimmer(false);
      state.appendTargetId = null;
      state.appendPrefix = "";
      if (item) {
        if (payload.updated) {
          const idx = state.history.findIndex((i) => i.id === item.id);
          if (idx >= 0) state.history[idx] = item;
          else state.history.unshift(item);
          openHistoryItem(item.id, true);
          showToast("Текст дополнен", "success");
        } else {
          state.history.unshift(item);
          openHistoryItem(item.id, true);
          showToast("Готово, можно копировать", "success");
        }
      }
      return;
    }

    if (eventName === "transcribe_error") {
      state.transcribing = false;
      if (window.location.hash === "#settings") return;
      $("progress-banner").classList.add("hidden");
      setShimmer(false);
      state.appendTargetId = null;
      state.appendPrefix = "";
      showToast(payload.error || "Ошибка расшифровки", "error");
      return;
    }

    if (eventName === "hotkey_start") {
      if (!state.recording) handleRecordToggle(true);
      return;
    }

    if (eventName === "hotkey_stop") {
      if (state.recording) handleRecordToggle(true);
    }
  };

  // ------------------------------------------------------------------
  // DOM Event Bindings
  // ------------------------------------------------------------------
  function bindEvents() {
    $("btn-new-session").addEventListener("click", resetEditorToEmpty);

    $("history-search").addEventListener("input", renderHistory);

    // Recorder
    $("btn-rec-main").addEventListener("click", () => handleRecordToggle(false));
    $("btn-rec-pause").addEventListener("click", handleRecordPause);
    $("btn-rec-cancel").addEventListener("click", handleRecordCancel);

    // File pick
    $("btn-pick-file").addEventListener("click", async () => {
      if (state.recording) {
        showToast("Сначала останови или отмени текущую запись", "error");
        return;
      }
      const res = await window.pywebview.api.pick_media_file();
      if (!res.ok && !res.cancelled) {
        showToast(res.error || "Не удалось открыть файл", "error");
      }
    });

    // Visual drag overlay (ONLY for real external files, never when settings modal is open)
    let dragCounter = 0;
    const hideDragOverlay = () => {
      dragCounter = 0;
      $("drag-overlay").classList.add("hidden");
    };
    const isFileDrag = (e) => {
      const types = e.dataTransfer && e.dataTransfer.types ? Array.from(e.dataTransfer.types) : [];
      return types.includes("Files");
    };

    window.addEventListener("dragenter", (e) => {
      if (!isFileDrag(e) || !$("settings-modal").classList.contains("hidden")) return;
      e.preventDefault();
      dragCounter++;
      $("drag-overlay").classList.remove("hidden");
    });
    window.addEventListener("dragleave", (e) => {
      if (!isFileDrag(e)) return;
      e.preventDefault();
      dragCounter = Math.max(0, dragCounter - 1);
      if (dragCounter === 0) hideDragOverlay();
    });
    window.addEventListener("dragover", (e) => {
      if (isFileDrag(e)) e.preventDefault();
    });
    window.addEventListener("drop", (e) => {
      if (isFileDrag(e)) e.preventDefault();
      hideDragOverlay();
    });
    window.addEventListener("dragend", hideDragOverlay);
    window.addEventListener("blur", hideDragOverlay);
    $("btn-close-drag-overlay").addEventListener("click", hideDragOverlay);
    $("drag-overlay").addEventListener("click", (e) => {
      if (e.target === $("drag-overlay")) hideDragOverlay();
    });

    // Global Escape closes drag overlay or settings modal (or detached settings window)
    window.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      if (window.location.hash === "#settings") {
        window.pywebview.api.close_settings_window();
        return;
      }
      if (!$("drag-overlay").classList.contains("hidden")) {
        hideDragOverlay();
        return;
      }
      if (!$("settings-modal").classList.contains("hidden")) {
        $("settings-modal").classList.add("hidden");
      }
    });

    // Cancel transcription
    $("btn-cancel-transcribe").addEventListener("click", async () => {
      await window.pywebview.api.cancel_transcription();
      $("progress-status").textContent = "Отмена...";
    });

    // Quick toggle speaker diarization from workspace header pill
    $("pill-diar").addEventListener("click", async () => {
      const next = state.settings.diarization_enabled === false;
      await patchSettings({ diarization_enabled: next });
      showToast(
        next ? "Разделение по голосам включено" : "Разделение по голосам выключено"
      );
    });

    // Transcript actions
    $("btn-mode-text").addEventListener("click", () => setTranscriptMode("text"));
    $("btn-mode-segments").addEventListener("click", () => setTranscriptMode("segments"));

    $("transcript-editor").addEventListener("input", (e) => {
      updateWordStats(e.target.value);
      scheduleAutosave();
    });
    $("transcript-title-input").addEventListener("input", scheduleAutosave);

    $("btn-copy-text").addEventListener("click", async () => {
      const text = $("transcript-editor").value || "";
      if (!text.trim()) return;
      let copied = false;
      try {
        await navigator.clipboard.writeText(text);
        copied = true;
      } catch (_) {
        const res = await window.pywebview.api.copy_to_clipboard(text);
        copied = Boolean(res && res.ok);
      }
      if (copied) {
        showToast("Текст скопирован", "success");
      } else {
        showToast("Не удалось скопировать текст", "error");
      }
    });

    // Export dropdown
    $("btn-export-menu").addEventListener("click", (e) => {
      e.stopPropagation();
      $("export-dropdown").classList.toggle("hidden");
    });
    document.addEventListener("click", () => {
      $("export-dropdown").classList.add("hidden");
    });

    document.querySelectorAll("[data-export]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!state.activeItemId) {
          showToast("Сначала выбери или запиши расшифровку");
          return;
        }
        await flushAutosave();
        const kind = btn.getAttribute("data-export");
        let res;
        if (kind.startsWith("quick-")) {
          const raw = kind.replace("quick-", "");
          const forceTs = raw.endsWith("-ts") ? true : null;
          const fmt = raw.replace("-ts", "");
          res = await window.pywebview.api.save_to_default_folder(state.activeItemId, fmt, forceTs);
          if (res.ok && res.item) {
            const idx = state.history.findIndex((i) => i.id === state.activeItemId);
            if (idx >= 0) state.history[idx] = res.item;
            $("save-status").textContent = `Сохранено: ${res.path}`;
          }
        } else {
          const forceTs = kind.endsWith("-ts") ? true : null;
          const fmt = kind.replace("-ts", "");
          res = await window.pywebview.api.export_transcript(state.activeItemId, fmt, forceTs);
        }
        if (res && res.ok) {
          showToast(`Файл сохранён`, "success");
        } else if (res && !res.cancelled) {
          showToast(res.error || "Ошибка сохранения", "error");
        }
      });
    });

    // Settings Modal (open, close, maximize, drag by header)
    const settingsWin = $("settings-window");
    let modalOffset = { x: 0, y: 0 };

    const openSettingsModal = () => {
      hideDragOverlay();
      syncSettingsUI();
      modalOffset = { x: 0, y: 0 };
      settingsWin.style.transform = "";
      $("settings-modal").classList.remove("hidden");
    };
    const closeSettingsModal = () => {
      $("settings-modal").classList.add("hidden");
    };

    $("btn-open-settings").addEventListener("click", async () => {
      const res = await window.pywebview.api.open_settings_window();
      if (!res || !res.ok) openSettingsModal();
    });
    $("btn-close-settings").addEventListener("click", closeSettingsModal);
    $("btn-maximize-settings").addEventListener("click", () => {
      settingsWin.classList.toggle("maximized");
      if (!settingsWin.classList.contains("maximized")) {
        settingsWin.style.transform = `translate(${modalOffset.x}px, ${modalOffset.y}px)`;
      }
    });
    $("settings-modal").addEventListener("click", (e) => {
      if (e.target === $("settings-modal")) closeSettingsModal();
    });

    // Drag settings modal by its header (clamped so it never clips off-screen)
    let draggingModal = false;
    let dragStart = { x: 0, y: 0, ox: 0, oy: 0 };
    $("settings-drag-handle").addEventListener("mousedown", (e) => {
      if (e.target.closest("button") || settingsWin.classList.contains("maximized")) return;
      draggingModal = true;
      const zoom = Number(state.settings.ui_scale || 100) / 100;
      dragStart = { x: e.clientX / zoom, y: e.clientY / zoom, ox: modalOffset.x, oy: modalOffset.y };
      e.preventDefault();
    });
    window.addEventListener("mousemove", (e) => {
      if (!draggingModal) return;
      const zoom = Number(state.settings.ui_scale || 100) / 100;
      const rawX = dragStart.ox + (e.clientX / zoom - dragStart.x);
      const rawY = dragStart.oy + (e.clientY / zoom - dragStart.y);
      const maxLeft = -Math.max(0, window.innerWidth / zoom - settingsWin.offsetWidth - 40);
      const maxY = Math.max(0, (window.innerHeight / zoom - settingsWin.offsetHeight) / 2 - 16);
      modalOffset.x = Math.min(0, Math.max(maxLeft, rawX));
      modalOffset.y = Math.min(maxY, Math.max(-maxY, rawY));
      settingsWin.style.transform = `translate(${modalOffset.x}px, ${modalOffset.y}px)`;
    });
    window.addEventListener("mouseup", () => {
      draggingModal = false;
    });

    document.querySelectorAll(".settings-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        const target = tab.getAttribute("data-tab");
        document.querySelectorAll(".settings-tab").forEach((t) => t.classList.toggle("active", t === tab));
        document.querySelectorAll(".settings-pane").forEach((p) => {
          p.classList.toggle("active", p.getAttribute("data-pane") === target);
        });
        if (target === "stats") renderStats();
      });
    });

    // Accent shade & reset buttons
    document.querySelectorAll(".shade-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const shade = Number(btn.getAttribute("data-shade"));
        const patch = { accent_shade: shade };
        if (!state.settings.accent_color) patch.accent_color = "blue";
        await patchSettings(patch);
        renderAccentPalette();
      });
    });
    $("btn-reset-accent").addEventListener("click", async () => {
      await patchSettings({ accent_color: null, accent_shade: 500 });
      renderAccentPalette();
      showToast("Акцентный цвет сброшен");
    });

    $("btn-reset-appearance").addEventListener("click", async () => {
      state.settings = await window.pywebview.api.reset_settings("appearance");
      applyAppearance();
      syncSettingsUI();
      showToast("Масштаб, шрифты и цвета сброшены", "success");
    });

    $("btn-reset-window-size").addEventListener("click", async () => {
      await window.pywebview.api.reset_window_size();
      showToast("Размер окна сброшен (1220×800)");
    });

    $("btn-reset-all-settings").addEventListener("click", async () => {
      state.settings = await window.pywebview.api.reset_settings("all");
      applyAppearance();
      syncSettingsUI();
      showToast("Все настройки сброшены к стандартным", "success");
    });

    // Word replacements controls
    $("toggle-replacements").addEventListener("change", (e) => {
      patchSettings({ replacements_enabled: e.target.checked });
    });
    const addReplacement = async () => {
      const find = ($("input-repl-find").value || "").trim();
      const replace = ($("input-repl-to").value || "").trim();
      if (!find) return;
      const next = [...(state.settings.word_replacements || []), { find, replace }];
      $("input-repl-find").value = "";
      $("input-repl-to").value = "";
      await patchSettings({ word_replacements: next });
      renderReplacements();
      showToast("Правило замены добавлено", "success");
    };
    $("btn-add-replacement").addEventListener("click", addReplacement);
    $("input-repl-to").addEventListener("keydown", (e) => {
      if (e.key === "Enter") addReplacement();
    });
    $("btn-apply-replacements-now").addEventListener("click", async () => {
      const rules = state.settings.word_replacements || [];
      if (!rules.length) {
        showToast("Сначала добавь хотя бы одно правило");
        return;
      }
      if (window.location.hash === "#settings") {
        await window.pywebview.api.apply_replacements_to_open_text();
        showToast("Замены применены к тексту", "success");
        return;
      }
      let text = $("transcript-editor").value || "";
      if (!text) return;
      for (const r of rules) {
        if (!r.find) continue;
        const escaped = r.find.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        text = text.replace(new RegExp(escaped, "gi"), () => r.replace || "");
      }
      $("transcript-editor").value = text;
      updateWordStats(text);
      scheduleAutosave();
      showToast("Замены применены к тексту", "success");
    });

    // Appearance controls
    $("btn-import-theme").addEventListener("click", async () => {
      const res = await window.pywebview.api.import_theme();
      if (res && res.ok) {
        state.themes = res.themes || [];
        renderThemesGrid();
        applyAppearance();
        const count = (res.added || []).length;
        showToast(count ? `Загружено тем: ${count}` : "Не выбраны .css файлы", count ? "success" : "info");
      }
    });
    $("btn-reload-themes").addEventListener("click", async () => {
      state.themes = await window.pywebview.api.get_themes();
      renderThemesGrid();
      applyAppearance();
      showToast("Список тем обновлён");
    });
    $("btn-open-themes-dir").addEventListener("click", () => window.pywebview.api.open_folder("themes"));

    $("range-ui-scale").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      $("val-ui-scale").textContent = `${val}%`;
      state.settings.ui_scale = val;
      applyAppearance();
    });
    $("range-ui-scale").addEventListener("change", (e) => {
      patchSettings({ ui_scale: Number(e.target.value) });
    });

    $("range-font-size").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      $("val-font-size").textContent = `${val} px`;
      state.settings.transcript_font_size = val;
      applyAppearance();
    });
    $("range-font-size").addEventListener("change", (e) => {
      patchSettings({ transcript_font_size: Number(e.target.value) });
    });

    $("range-line-height").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      $("val-line-height").textContent = val.toFixed(2);
      state.settings.transcript_line_height = val;
      applyAppearance();
    });
    $("range-line-height").addEventListener("change", (e) => {
      patchSettings({ transcript_line_height: Number(e.target.value) });
    });

    // Fonts controls
    $("select-ui-font").addEventListener("change", (e) => patchSettings({ ui_font: e.target.value }));
    $("select-transcript-font").addEventListener("change", (e) => patchSettings({ transcript_font: e.target.value }));
    $("btn-open-fonts-dir").addEventListener("click", () => window.pywebview.api.open_folder("fonts"));
    $("btn-upload-font").addEventListener("click", async () => {
      const res = await window.pywebview.api.upload_font();
      if (res && res.ok) {
        state.fonts = res.fonts || [];
        await registerCustomFonts(state.fonts);
        renderFontControls();
        const count = (res.added || []).length;
        showToast(count ? `Загружено шрифтов: ${count}` : "Не выбраны файлы шрифтов", count ? "success" : "info");
      }
    });

    // Storage controls
    $("btn-pick-save-dir").addEventListener("click", async () => {
      const res = await window.pywebview.api.pick_save_dir();
      if (res.ok) {
        state.settings = res.settings;
        $("input-save-dir").value = res.save_dir;
        showToast("Папка сохранения обновлена", "success");
      }
    });
    $("btn-reset-save-dir").addEventListener("click", async () => {
      const res = await window.pywebview.api.reset_save_dir();
      if (res && res.ok) {
        state.settings = res.settings;
        $("input-save-dir").value = res.save_dir;
        showToast("Выбрана папка проекта по умолчанию", "success");
      }
    });
    $("btn-open-save-dir").addEventListener("click", () => window.pywebview.api.open_folder("save_dir"));
    $("toggle-auto-save").addEventListener("change", (e) => patchSettings({ auto_save: e.target.checked }));
    $("toggle-save-timestamps").addEventListener("change", (e) => patchSettings({ save_timestamps: e.target.checked }));
    $("select-auto-format").addEventListener("change", (e) => patchSettings({ auto_save_format: e.target.value }));

    // Engine & Audio controls
    $("select-model").addEventListener("change", (e) => {
      updateModelDesc();
      patchSettings({ model: e.target.value });
    });
    $("select-language").addEventListener("change", (e) => patchSettings({ language: e.target.value }));
    $("select-device").addEventListener("change", (e) => patchSettings({ device: e.target.value }));
    $("select-beam-size").addEventListener("change", (e) => patchSettings({ beam_size: Number(e.target.value) || 5 }));
    $("input-initial-prompt").addEventListener("change", (e) => patchSettings({ initial_prompt: e.target.value.trim() }));
    $("toggle-realtime").addEventListener("change", (e) => patchSettings({ realtime_enabled: e.target.checked }));
    $("toggle-vad").addEventListener("change", (e) => patchSettings({ vad_filter: e.target.checked }));
    $("toggle-diarization").addEventListener("change", (e) => {
      const enabled = e.target.checked;
      const spkCount = Number($("select-diarization-speakers").value) || 0;
      $("select-diarization-speakers").disabled = !enabled;
      const sensDisabled = !enabled || spkCount > 0;
      $("range-diarization-sensitivity").disabled = sensDisabled;
      $("wrap-diarization-sensitivity").classList.toggle("disabled", sensDisabled);
      patchSettings({ diarization_enabled: enabled });
    });
    $("select-diarization-speakers").addEventListener("change", (e) => {
      const spkCount = Number(e.target.value) || 0;
      const sensDisabled = !$("toggle-diarization").checked || spkCount > 0;
      $("range-diarization-sensitivity").disabled = sensDisabled;
      $("wrap-diarization-sensitivity").classList.toggle("disabled", sensDisabled);
      patchSettings({ diarization_speakers: spkCount });
    });
    $("range-diarization-sensitivity").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      $("val-diarization-sensitivity").textContent = `${val}%`;
      state.settings.diarization_sensitivity = val;
    });
    $("range-diarization-sensitivity").addEventListener("change", (e) => {
      patchSettings({ diarization_sensitivity: Number(e.target.value) });
    });

    $("btn-refresh-mics").addEventListener("click", async () => {
      state.devices = await window.pywebview.api.list_devices();
      renderDevicesSelect();
      showToast("Список микрофонов обновлён");
    });
    $("select-mic").addEventListener("change", (e) => {
      const val = e.target.value === "" ? null : Number(e.target.value);
      patchSettings({ mic_device: val });
    });

    // Hotkey controls
    $("toggle-hotkey").addEventListener("change", (e) => patchSettings({ hotkey_enabled: e.target.checked }));
    $("input-hotkey").addEventListener("change", (e) => patchSettings({ hotkey_combo: e.target.value.trim() }));
    $("toggle-hotkey-copy").addEventListener("change", (e) => patchSettings({ hotkey_auto_copy: e.target.checked }));
  }

  // ------------------------------------------------------------------
  // Bootstrap
  // ------------------------------------------------------------------
  async function init() {
    bindEvents();
    const data = await window.pywebview.api.get_initial_state();
    state.settings = data.settings || {};
    state.history = data.history || [];
    state.themes = data.themes || [];
    state.fonts = data.fonts || [];
    state.devices = data.devices || [];
    state.models = data.models || [];
    state.hardware = data.hardware || {};

    await registerCustomFonts(state.fonts);
    applyAppearance();

    if (window.location.hash === "#settings") {
      document.body.classList.add("settings-only");
      syncSettingsUI();
      $("settings-modal").classList.remove("hidden");
      return;
    }

    renderHistory();

    const hwPill = $("hw-indicator");
    if (state.hardware.cuda_available) {
      hwPill.classList.add("cuda");
      $("hw-label").textContent = "CUDA GPU готов";
    } else {
      hwPill.classList.add("cpu");
      $("hw-label").textContent = "Режим CPU";
    }

    drawWaveform(new Array(56).fill(0));
  }

  window.addEventListener("pywebviewready", init);
})();
