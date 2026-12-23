(() => {
  'use strict';

  const THEME_STORAGE_KEY = 'litellm-radar-theme';
  const PAGE_SIZE = 40;
  const MAX_TREND_DAYS = 21;

  const TIER_LABELS = {
    workspace: 'Cargo Workspace',
    bridge: 'Bridge & Router',
    other: '测试与打包',
  };

  const SECURITY_KIND_LABELS = {
    cve_base_image: '基础镜像 CVE',
    dependency_osv: '依赖安全',
    secret_masking: '凭据脱敏',
    auth_hardening: '鉴权加固',
    security_fix: '安全修复',
  };

  const CATEGORY_FALLBACK_NAMES = {
    mcp_agents: 'MCP、Agents 与发现',
    core_gateway: '核心网关、路由与 API',
    providers_models: '供应商、模型与 Cost Map',
    admin_auth_ui: 'Proxy 管理、RBAC、Auth 与 UI',
    security_breaking: '安全修复与破坏性变更',
    guardrails_obs: 'Guardrails、可观测性与日志',
    tests_ci_chore: '测试、打包、CI 与杂项',
    rust_perf: 'Rust 专项与性能优化',
  };

  const state = {
    index: null,
    days: [],
    currentDate: null,
    report: null,
    reportCache: new Map(),
    prUrlMap: new Map(),
    activeTab: 'rust',
    rustFilter: {
      tier: 'all',
      crate: null,
      sort: 'tier',
      query: '',
    },
    featuresFilter: {
      theme: 'all',
      cc: 'all',
      rustOnly: false,
      query: '',
      limit: PAGE_SIZE,
    },
  };

  // ---------- DOM References ----------
  const $ = (id) => document.getElementById(id);

  const dom = {
    prevDayBtn: $('prev-day-btn'),
    nextDayBtn: $('next-day-btn'),
    dateSelect: $('date-select'),
    themeToggle: $('theme-toggle'),
    mdReportLink: $('md-report-link'),
    errorBanner: $('error-banner'),
    loadingSkeleton: $('loading-skeleton'),
    dashboardContent: $('dashboard-content'),
    heroMetaRow: $('hero-meta-row'),
    heroHeading: $('hero-heading'),
    channelBar: $('channel-bar'),
    kpiSection: $('kpi-section'),
    briefingSummary: $('briefing-summary'),
    briefingRust: $('briefing-rust'),
    trendTitle: $('trend-title'),
    chartTrend: $('chart-trend'),
    chartCrates: $('chart-crates'),
    cratesHint: $('crates-hint'),
    chartCategories: $('chart-categories'),
    workspaceSection: $('workspace-section'),
    countRust: $('count-rust'),
    countReleases: $('count-releases'),
    countFeatures: $('count-features'),
    countCommunity: $('count-community'),
    rustTierFilters: $('rust-tier-filters'),
    activeCrateSlot: $('active-crate-slot'),
    rustSortSelect: $('rust-sort-select'),
    rustSearchInput: $('rust-search-input'),
    rustResultsStatus: $('rust-results-status'),
    rustPrList: $('rust-pr-list'),
    lensSection: $('lens-section'),
    releasesContent: $('releases-content'),
    featuresThemeFilters: $('features-theme-filters'),
    featuresCcFilters: $('features-cc-filters'),
    featuresRustOnly: $('features-rust-only'),
    featuresSearchInput: $('features-search-input'),
    featuresHighlightsSlot: $('features-highlights-slot'),
    featuresResultsStatus: $('features-results-status'),
    featuresPrList: $('features-pr-list'),
    featuresPagination: $('features-pagination'),
    communityContent: $('community-content'),
    footerMeta: $('footer-meta'),
    footerJsonLink: $('footer-json-link'),
    footerMdLink: $('footer-md-link'),
    tooltip: $('chart-tooltip'),
  };

  // ---------- Security & Formatting Helpers ----------
  function escapeHtml(value) {
    if (value === null || value === undefined) return '';
    return String(value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function safeUrl(url, fallback = '#') {
    if (typeof url !== 'string' || !url.trim()) return fallback;
    const trimmed = url.trim();
    if (
      trimmed.startsWith('https://') ||
      trimmed.startsWith('http://') ||
      trimmed.startsWith('./') ||
      trimmed.startsWith('../') ||
      /^[a-zA-Z0-9._-]+\//.test(trimmed)
    ) {
      return trimmed;
    }
    return fallback;
  }

  function resolveRelativePath(path) {
    if (!path) return '';
    if (path.startsWith('./') || path.startsWith('../') || path.startsWith('http://') || path.startsWith('https://')) {
      return path;
    }
    return `./${path.replace(/^\/+/, '')}`;
  }

  function formatNumber(n) {
    const num = Number(n || 0);
    return Number.isFinite(num) ? num.toLocaleString('en-US') : '0';
  }

  function formatSignedDiff(val, kind) {
    const num = Number(val || 0);
    return kind === 'add' ? `+${formatNumber(num)}` : `-${formatNumber(num)}`;
  }

  function formatShanghaiDateTime(isoStr, includeYear = true) {
    if (!isoStr) return '—';
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return String(isoStr);
    try {
      const parts = new Intl.DateTimeFormat('en-CA', {
        timeZone: 'Asia/Shanghai',
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      }).formatToParts(d);
      const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
      const hh = map.hour === '24' ? '00' : map.hour;
      return includeYear
        ? `${map.year}-${map.month}-${map.day} ${hh}:${map.minute}`
        : `${map.month}-${map.day} ${hh}:${map.minute}`;
    } catch {
      return isoStr.slice(0, 16).replace('T', ' ');
    }
  }

  function formatShanghaiDate(isoStr) {
    if (!isoStr) return '';
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return String(isoStr).slice(0, 10);
    try {
      return new Intl.DateTimeFormat('en-CA', {
        timeZone: 'Asia/Shanghai',
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
      }).format(d);
    } catch {
      return String(isoStr).slice(0, 10);
    }
  }

  function formatWeekdayZh(dateStr) {
    if (!dateStr) return '';
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateStr);
    if (!m) return '';
    const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 4, 0, 0));
    const names = ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六'];
    return names[d.getUTCDay()] || '';
  }

  function formatShortDate(dateStr) {
    return typeof dateStr === 'string' && dateStr.length >= 10 ? dateStr.slice(5, 10) : String(dateStr || '');
  }

  function linkifyRefs(rawText) {
    let html = escapeHtml(rawText);
    const repo = (state.index && state.index.repo) || 'BerriAI/litellm';

    // 1. Safe Markdown links [label](https://...)
    html = html.replace(
      /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      (full, label, url) => {
        if (/&(?:lt|gt|quot|#39);/.test(url)) return full;
        return `<a class="inline-pr-link" href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`;
      }
    );

    // 2. Inline code `...`
    html = html.replace(/`([^`]+)`/g, '<code class="inline-code">$1</code>');

    // 3. Bold **...**
    html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');

    // 4. Bare #12345 refs outside generated tags
    const parts = html.split(/(<a\b[^>]*>[\s\S]*?<\/a>|<code\b[^>]*>[\s\S]*?<\/code>)/g);
    return parts
      .map((part, idx) => {
        if (idx % 2 === 1) return part;
        return part.replace(/(^|[\s([（，、;；:：])#(\d{3,6})\b/g, (_m, prefix, num) => {
          const knownUrl = state.prUrlMap.get(Number(num));
          const href = safeUrl(knownUrl || `https://github.com/${repo}/pull/${num}`);
          return `${prefix}<a class="inline-pr-link" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">#${num}</a>`;
        });
      })
      .join('');
  }

  function normalizeChannelRelease(entry, fallbackRepo = 'BerriAI/litellm') {
    if (!entry) return null;
    if (typeof entry === 'string') {
      return {
        tag: entry,
        name: entry,
        published_at: '',
        url: `https://github.com/${fallbackRepo}/releases/tag/${encodeURIComponent(entry)}`,
      };
    }
    const tag = entry.tag || entry.tag_name || entry.name || '';
    if (!tag) return null;
    return {
      tag,
      name: entry.name || tag,
      published_at: entry.published_at || '',
      url: safeUrl(
        entry.url || entry.html_url,
        `https://github.com/${fallbackRepo}/releases/tag/${encodeURIComponent(tag)}`
      ),
    };
  }

  function niceCeiling(value) {
    const v = Math.max(1, Number(value) || 0);
    const mag = Math.pow(10, Math.floor(Math.log10(v)));
    const norm = v / mag;
    if (norm <= 1) return mag;
    if (norm <= 1.5) return 1.5 * mag;
    if (norm <= 2) return 2 * mag;
    if (norm <= 2.5) return 2.5 * mag;
    if (norm <= 3) return 3 * mag;
    if (norm <= 4) return 4 * mag;
    if (norm <= 5) return 5 * mag;
    if (norm <= 6) return 6 * mag;
    if (norm <= 8) return 8 * mag;
    return 10 * mag;
  }

  function buildPrUrlMap(report) {
    const map = new Map();
    if (!report) return map;
    for (const pr of report.prs || []) {
      if (pr && pr.number && pr.url) map.set(Number(pr.number), pr.url);
    }
    for (const pr of report.rust_changes || []) {
      if (pr && pr.number && pr.url) map.set(Number(pr.number), pr.url);
    }
    for (const item of report.breaking_changes || []) {
      if (item && item.number && item.url) map.set(Number(item.number), item.url);
    }
    for (const item of report.security_items || []) {
      if (item && item.number && item.url) map.set(Number(item.number), item.url);
    }
    for (const issue of (report.community && report.community.hot_issues) || []) {
      if (issue && issue.number && issue.url) map.set(Number(issue.number), issue.url);
    }
    return map;
  }

  // ---------- Theme Management ----------
  function initTheme() {
    let saved = null;
    try {
      saved = localStorage.getItem(THEME_STORAGE_KEY);
    } catch {
      saved = null;
    }
    const theme = saved === 'dark' ? 'dark' : 'light';
    applyTheme(theme, false);

    dom.themeToggle.addEventListener('click', () => {
      const current = document.documentElement.getAttribute('data-theme') || 'light';
      const next = current === 'dark' ? 'light' : 'dark';
      applyTheme(next, true);
    });
  }

  function applyTheme(theme, persist) {
    document.documentElement.setAttribute('data-theme', theme);
    dom.themeToggle.setAttribute(
      'aria-label',
      theme === 'dark' ? '当前深色主题，点击切换至浅色主题' : '当前浅色主题，点击切换至深色主题'
    );
    dom.themeToggle.title = theme === 'dark' ? '切换至浅色主题' : '切换至深色主题';
    if (persist) {
      try {
        localStorage.setItem(THEME_STORAGE_KEY, theme);
      } catch {
        // ignore storage quota / privacy mode errors
      }
    }
  }

  // ---------- Floating Chart Tooltip ----------
  let tooltipVisible = false;

  function showTooltip(html, clientX, clientY) {
    dom.tooltip.innerHTML = html;
    dom.tooltip.hidden = false;
    tooltipVisible = true;
    positionTooltip(clientX, clientY);
  }

  function positionTooltip(clientX, clientY) {
    if (!tooltipVisible) return;
    const pad = 14;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const rect = dom.tooltip.getBoundingClientRect();

    let x = clientX + pad;
    let y = clientY - rect.height - 10;

    if (x + rect.width > vw - 12) {
      x = clientX - rect.width - pad;
    }
    if (x < 12) x = 12;

    if (y < 12) {
      y = clientY + pad;
    }
    if (y + rect.height > vh - 12) {
      y = vh - rect.height - 12;
    }

    dom.tooltip.style.left = `${Math.round(x)}px`;
    dom.tooltip.style.top = `${Math.round(y)}px`;
  }

  function hideTooltip() {
    tooltipVisible = false;
    dom.tooltip.hidden = true;
  }

  // ---------- Error & Loading UI ----------
  function showError({ title, message, codeHint, showRetry = true }) {
    dom.loadingSkeleton.hidden = true;
    dom.dashboardContent.hidden = true;
    dom.errorBanner.hidden = false;
    dom.errorBanner.innerHTML = `
      <h2 class="error-title">${escapeHtml(title)}</h2>
      <p class="error-desc">${escapeHtml(message)}</p>
      ${codeHint ? `<div class="error-code mono">${escapeHtml(codeHint)}</div>` : ''}
      ${showRetry ? `<div><button type="button" class="btn-secondary" id="retry-load-btn">重新加载</button></div>` : ''}
    `;
    const retryBtn = $('retry-load-btn');
    if (retryBtn) {
      retryBtn.addEventListener('click', () => {
        dom.errorBanner.hidden = true;
        dom.loadingSkeleton.hidden = false;
        bootstrap();
      });
    }
  }

  // ---------- Data Fetching ----------
  async function fetchJson(url) {
    const res = await fetch(url, { cache: 'no-cache' });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status} (${url})`);
    }
    return res.json();
  }

  async function bootstrap() {
    try {
      const indexData = await fetchJson('./data/index.json');
      const days = Array.isArray(indexData.days) ? [...indexData.days] : [];
      // Ensure newest-first ordering
      days.sort((a, b) => String(b.date || '').localeCompare(String(a.date || '')));

      state.index = indexData;
      state.days = days;

      if (days.length === 0) {
        showError({
          title: '尚无归档日报数据',
          message: 'data/index.json 已加载，但尚未包含任何日期的采集报告。请等待每日采集任务完成或手动运行采集脚本。',
          codeHint: 'python3 scripts/collect_litellm_daily.py --backfill 5',
        });
        return;
      }

      populateDateSelector();

      const params = new URLSearchParams(window.location.search);
      const requestedDate = params.get('date');
      const matched = days.find((d) => d.date === requestedDate);
      const targetDate = matched
        ? matched.date
        : days.find((d) => d.date === indexData.latest_date)?.date || days[0].date;

      await selectDate(targetDate, { updateUrl: Boolean(requestedDate && !matched) });
    } catch (err) {
      if (window.location.protocol === 'file:') {
        showError({
          title: '无法通过 file:// 协议直接读取 JSON 数据',
          message: '浏览器安全策略会阻止本地静态文件直接 fetch 同目录的 JSON 报告。请部署至 GitHub Pages 访问，或在仓库根目录启动本地 HTTP 服务器后打开：',
          codeHint: 'python3 -m http.server 8000  # 然后访问 http://localhost:8000',
        });
      } else {
        showError({
          title: '加载雷达索引数据失败',
          message: `未能获取 ./data/index.json（${err.message || '网络错误'}）。请确认数据流水线已生成报告文件后重试。`,
          codeHint: './data/index.json',
        });
      }
    }
  }

  function populateDateSelector() {
    dom.dateSelect.innerHTML = state.days
      .map((day) => {
        const st = day.stats || {};
        const prCount = st.merged_prs ?? 0;
        const rustCount = st.rust_total_prs ?? 0;
        const relCount = st.releases ?? 0;
        const relMark = relCount > 0 ? ` · ${relCount} Rel` : '';
        const label = `${day.date} · ${prCount} PR · ${rustCount} Rust${relMark}`;
        return `<option value="${escapeHtml(day.date)}">${escapeHtml(label)}</option>`;
      })
      .join('');
    dom.dateSelect.disabled = false;
  }

  function updateDateNavControls() {
    const idx = state.days.findIndex((d) => d.date === state.currentDate);
    dom.dateSelect.value = state.currentDate || '';
    // days is newest-first: prev day (older) = idx + 1, next day (newer) = idx - 1
    dom.prevDayBtn.disabled = idx < 0 || idx >= state.days.length - 1;
    dom.nextDayBtn.disabled = idx <= 0;

    const dayEntry = state.days[idx];
    const mdPath = resolveRelativePath((dayEntry && dayEntry.markdown_path) || `reports/${state.currentDate}.md`);
    const jsonPath = resolveRelativePath((dayEntry && dayEntry.report_path) || `data/reports/${state.currentDate}.json`);

    dom.mdReportLink.href = safeUrl(mdPath);
    dom.mdReportLink.setAttribute('aria-disabled', 'false');
    dom.footerMdLink.href = safeUrl(mdPath);
    dom.footerJsonLink.href = safeUrl(jsonPath);
  }

  async function selectDate(date, { updateUrl = true } = {}) {
    const dayEntry = state.days.find((d) => d.date === date);
    if (!dayEntry) return;

    const isInitial = !state.report;
    if (!isInitial) {
      dom.dashboardContent.classList.add('is-switching');
    }

    try {
      let report = state.reportCache.get(date);
      if (!report) {
        const reportPath = resolveRelativePath(dayEntry.report_path || `data/reports/${date}.json`);
        report = await fetchJson(reportPath);
        state.reportCache.set(date, report);
      }

      state.currentDate = date;
      state.report = report;
      state.prUrlMap = buildPrUrlMap(report);

      // Reset day-scoped crate filter & pagination limit
      state.rustFilter.crate = null;
      state.featuresFilter.limit = PAGE_SIZE;

      if (updateUrl && window.history && window.history.replaceState) {
        const url = new URL(window.location.href);
        url.searchParams.set('date', date);
        window.history.replaceState({ date }, '', url.toString());
      }

      document.title = `${date} · LiteLLM 社区每日雷达`;

      updateDateNavControls();
      renderAll();

      dom.errorBanner.hidden = true;
      dom.loadingSkeleton.hidden = true;
      dom.dashboardContent.hidden = false;
      dom.dashboardContent.classList.remove('is-switching');
    } catch (err) {
      dom.dashboardContent.classList.remove('is-switching');
      showError({
        title: `加载 ${date} 日报失败`,
        message: `无法读取该日期的报告文件（${err.message || '请求失败'}）。`,
        codeHint: dayEntry.report_path || `data/reports/${date}.json`,
      });
    }
  }

  // ---------- Master Render ----------
  function renderAll() {
    hideTooltip();
    renderHero();
    renderKpis();
    renderBriefing();
    renderTrendChart();
    renderCratesChart();
    renderCategoriesChart();
    renderTabCounts();
    renderActiveTab();
    renderFooter();
  }

  // ---------- 1. Hero Editorial Strip ----------
  function renderHero() {
    const r = state.report;
    const weekday = formatWeekdayZh(r.date);
    const winStart = formatShanghaiDateTime(r.window_start, true);
    const winEnd = formatShanghaiDateTime(r.window_end, true);
    const aiLabel = r.ai_enriched
      ? `<span class="meta-tag-ai">AI 深度编校</span>`
      : `<span class="meta-tag-auto">自动化规则归档</span>`;

    dom.heroMetaRow.innerHTML = `
      <span>${escapeHtml(r.date)}${weekday ? ` · ${escapeHtml(weekday)}` : ''}</span>
      <span class="meta-sep" aria-hidden="true">/</span>
      <span>采集窗口 ${escapeHtml(winStart)} — ${escapeHtml(winEnd)} UTC+8</span>
      <span class="meta-sep" aria-hidden="true">/</span>
      ${aiLabel}
    `;

    const headlineText = r.headline_zh || `${r.date} LiteLLM 社区每日技术动态`;
    dom.heroHeading.innerHTML = `
      <span class="hero-date-stamp">${escapeHtml(r.date)}</span>
      <span class="hero-headline-text">${escapeHtml(headlineText)}</span>
    `;

    const channels = r.latest_channel_releases || (state.index && state.index.latest_releases) || {};
    const repo = (state.index && state.index.repo) || 'BerriAI/litellm';
    const items = [
      { key: 'stable', label: 'Stable', cls: 'stable', data: normalizeChannelRelease(channels.stable, repo) },
      { key: 'lts', label: 'LTS', cls: 'lts', data: normalizeChannelRelease(channels.lts, repo) },
      { key: 'prerelease', label: 'RC / Pre', cls: 'rc', data: normalizeChannelRelease(channels.prerelease, repo) },
    ].filter((item) => item.data);

    if (items.length === 0) {
      dom.channelBar.innerHTML = '';
      return;
    }

    dom.channelBar.innerHTML = `
      <span class="channel-bar-label mono">当前活跃渠道</span>
      ${items
        .map(
          (item) => `
          <a href="${escapeHtml(item.data.url)}" target="_blank" rel="noopener noreferrer" class="channel-link">
            <span class="channel-kind ${item.cls} mono">${item.label}</span>
            <span class="channel-version mono">${escapeHtml(item.data.tag)}</span>
            ${
              item.data.published_at
                ? `<span class="channel-date mono">${escapeHtml(formatShanghaiDate(item.data.published_at))}</span>`
                : ''
            }
          </a>
        `
        )
        .join('')}
    `;
  }

  // ---------- 2. KPI Metric Strip ----------
  function renderDeltaHtml(currentVal, prevVal, { invertWarn = false } = {}) {
    if (prevVal === null || prevVal === undefined) return '';
    const diff = Number(currentVal || 0) - Number(prevVal || 0);
    if (diff === 0) return `<span class="kpi-delta flat mono">±0</span>`;
    const sign = diff > 0 ? '+' : '';
    let cls = diff > 0 ? 'up' : 'down';
    if (invertWarn && diff > 0) cls = 'warn';
    return `<span class="kpi-delta ${cls} mono" title="较前一日变化">${sign}${formatNumber(diff)}</span>`;
  }

  function renderKpis() {
    const r = state.report;
    const st = r.stats || {};
    const currentIdx = state.days.findIndex((d) => d.date === state.currentDate);
    const prevSt = currentIdx >= 0 && currentIdx < state.days.length - 1 ? state.days[currentIdx + 1].stats || null : null;

    const secAndBreak = Number(st.breaking_changes || 0) + Number(st.security_fixes || 0);
    const prevSecAndBreak = prevSt
      ? Number(prevSt.breaking_changes || 0) + Number(prevSt.security_fixes || 0)
      : null;

    const releaseTags = (r.releases || []).map((rel) => rel.tag).filter(Boolean);
    const releaseSub =
      releaseTags.length > 0
        ? releaseTags.slice(0, 2).join(' · ') + (releaseTags.length > 2 ? ` +${releaseTags.length - 2}` : '')
        : '当日无新发版';

    const bridgeOtherNote =
      Number(st.rust_other_prs || 0) > 0 ? ` · 其他 ${formatNumber(st.rust_other_prs)}` : '';

    const cells = [
      {
        label: '新发布 Release',
        value: formatNumber(st.releases || 0),
        valueClass: (st.releases || 0) > 0 ? 'accent-teal' : '',
        delta: renderDeltaHtml(st.releases || 0, prevSt ? prevSt.releases : null),
        sub: escapeHtml(releaseSub),
        action: 'releases',
      },
      {
        label: '社区合入 PR',
        value: formatNumber(st.merged_prs || 0),
        valueClass: '',
        delta: renderDeltaHtml(st.merged_prs || 0, prevSt ? prevSt.merged_prs : null),
        sub: `main ${formatNumber(st.main_prs || 0)} · rc ${formatNumber(st.rc_prs || 0)} · lts ${formatNumber(st.lts_prs || 0)}`,
        action: 'features',
      },
      {
        label: 'Rust Workspace PR',
        value: formatNumber(st.rust_workspace_prs || 0),
        valueClass: 'accent-rust',
        delta: renderDeltaHtml(st.rust_workspace_prs || 0, prevSt ? prevSt.rust_workspace_prs : null),
        sub: `<span class="add">${formatSignedDiff(st.rust_additions || 0, 'add')}</span> / <span class="del">${formatSignedDiff(st.rust_deletions || 0, 'del')}</span> 行`,
        action: 'rust-workspace',
      },
      {
        label: 'Rust 桥接 / 路由 PR',
        value: formatNumber(st.rust_bridge_prs || 0),
        valueClass: (st.rust_bridge_prs || 0) > 0 ? 'accent-rust' : '',
        delta: renderDeltaHtml(st.rust_bridge_prs || 0, prevSt ? prevSt.rust_bridge_prs : null),
        sub: `router_rust / bridge${escapeHtml(bridgeOtherNote)}`,
        action: 'rust-bridge',
      },
      {
        label: '安全 & 破坏性变更',
        value: formatNumber(secAndBreak),
        valueClass: secAndBreak > 0 ? ((st.breaking_changes || 0) > 0 ? 'accent-amber' : 'accent-crimson') : '',
        delta: renderDeltaHtml(secAndBreak, prevSecAndBreak, { invertWarn: true }),
        sub: `破坏性 ${formatNumber(st.breaking_changes || 0)} · 安全修复 ${formatNumber(st.security_fixes || 0)}`,
        action: 'community',
      },
      {
        label: '社区 Issue 活跃度',
        value: `${formatNumber(st.issues_created || 0)} / ${formatNumber(st.issues_updated || 0)}`,
        valueClass: '',
        delta: renderDeltaHtml(st.issues_created || 0, prevSt ? prevSt.issues_created : null),
        sub: `新建 ${formatNumber(st.issues_created || 0)} · 更新 ${formatNumber(st.issues_updated || 0)}`,
        action: 'community',
      },
    ];

    dom.kpiSection.innerHTML = cells
      .map(
        (c) => `
        <button type="button" class="kpi-cell is-clickable" data-kpi-action="${c.action}">
          <div class="kpi-head">
            <span class="kpi-label">${escapeHtml(c.label)}</span>
            ${c.delta}
          </div>
          <div class="kpi-value mono ${c.valueClass}">${c.value}</div>
          <div class="kpi-sub mono">${c.sub}</div>
        </button>
      `
      )
      .join('');

    dom.kpiSection.querySelectorAll('[data-kpi-action]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const act = btn.getAttribute('data-kpi-action');
        if (act === 'rust-workspace') {
          state.rustFilter.tier = 'workspace';
          state.rustFilter.crate = null;
          switchTab('rust', true);
        } else if (act === 'rust-bridge') {
          state.rustFilter.tier = 'bridge';
          state.rustFilter.crate = null;
          switchTab('rust', true);
        } else if (act === 'releases' || act === 'features' || act === 'community') {
          switchTab(act, true);
        }
      });
    });
  }

  // ---------- 3. Daily Executive Briefing Panel ----------
  function renderBriefing() {
    const r = state.report;
    const bullets = Array.isArray(r.executive_summary_zh) ? r.executive_summary_zh : [];

    // Gather Breaking Changes + Release Action Required (deduplicated)
    const actionItems = [];
    const seenKeys = new Set();
    const normKey = (txt) => String(txt || '').replace(/\*\*/g, '').trim().slice(0, 64).toLowerCase();

    for (const bc of r.breaking_changes || []) {
      const text = bc.summary_zh || bc.title || '';
      const prKey = bc.number > 0 ? `pr:${bc.number}` : '';
      const txtKey = `txt:${normKey(bc.title || text)}`;
      if (prKey) seenKeys.add(prKey);
      seenKeys.add(txtKey);
      actionItems.push({
        label: bc.number > 0 ? `#${bc.number}` : bc.base_ref || bc.source || 'Breaking',
        text,
        url: bc.url,
      });
    }
    for (const rel of r.releases || []) {
      for (const act of rel.action_required || []) {
        const prMatch = /#(\d+)/.exec(act);
        const prKey = prMatch ? `pr:${prMatch[1]}` : '';
        const txtKey = `txt:${normKey(act)}`;
        if ((prKey && seenKeys.has(prKey)) || seenKeys.has(txtKey)) continue;
        if (prKey) seenKeys.add(prKey);
        seenKeys.add(txtKey);
        actionItems.push({ label: rel.tag, text: act, url: rel.url });
      }
    }

    const calloutHtml =
      actionItems.length > 0
        ? `
        <div class="action-callout" role="note">
          <div class="action-callout-head">
            <span class="action-callout-title">升级注意 / 破坏性变更（${actionItems.length}）</span>
            <button type="button" class="text-action-btn" id="jump-breaking-btn">查看全部 →</button>
          </div>
          <ul class="action-callout-list">
            ${actionItems
              .slice(0, 4)
              .map(
                (item) => `
              <li>
                ${
                  item.url
                    ? `<a class="inline-pr-link" href="${escapeHtml(safeUrl(item.url))}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.label)}</a>`
                    : `<span class="mono">${escapeHtml(item.label)}</span>`
                }
                ${linkifyRefs(item.text)}
              </li>
            `
              )
              .join('')}
          </ul>
        </div>
      `
        : '';

    dom.briefingSummary.innerHTML = `
      <div class="section-header">
        <div class="section-title-wrap">
          <span class="kicker mono">EXECUTIVE BRIEFING</span>
          <h2 class="section-heading">今日核心摘要</h2>
        </div>
      </div>
      ${
        bullets.length > 0
          ? `<ul class="summary-list">${bullets.map((b) => `<li>${linkifyRefs(b)}</li>`).join('')}</ul>`
          : `<p class="rust-spotlight-copy" style="color:var(--ink-muted)">当日暂无摘要条目。</p>`
      }
      ${calloutHtml}
    `;

    const jumpBtn = $('jump-breaking-btn');
    if (jumpBtn) {
      jumpBtn.addEventListener('click', () => {
        const hasRelAction = (r.releases || []).some((rel) => (rel.action_required || []).length > 0);
        const hasBreaking = (r.breaking_changes || []).length > 0;
        switchTab(hasBreaking ? 'community' : hasRelAction ? 'releases' : 'community', true);
      });
    }

    // Right Column: Rust Spotlight + Top Crates + Lens Quick Status
    const crates = Array.isArray(r.rust_crates) ? r.rust_crates : [];
    const topCrates = [...crates]
      .sort((a, b) => (b.pr_count || 0) - (a.pr_count || 0) || (b.additions + b.deletions) - (a.additions + a.deletions))
      .slice(0, 5);

    const lens = r.lens || {};
    const lensRel = normalizeChannelRelease(lens.latest_release, lens.repo || 'BerriAI/lens');
    const lensMergedCount = (lens.merged_prs || []).length;
    const lensOpenCount = (lens.new_open_prs || []).length;
    const rustTotal = (r.stats && r.stats.rust_total_prs) ?? (r.rust_changes || []).length;

    dom.briefingRust.innerHTML = `
      <div class="section-header">
        <div class="section-title-wrap">
          <span class="kicker rust mono">RUST TELEMETRY</span>
          <h2 class="section-heading">Rust 每日速览</h2>
        </div>
        <span class="mono" style="font-size:12px;color:var(--rust);font-weight:600">${formatNumber(rustTotal)} PR</span>
      </div>
      <p class="rust-spotlight-copy">${
        r.rust_spotlight_zh
          ? linkifyRefs(r.rust_spotlight_zh)
          : '当日未检测到显著 Rust Cargo Workspace 或桥接层改动。'
      }</p>

      <div class="briefing-subblock">
        <span class="subblock-label mono">高频改动 Crates</span>
        ${
          topCrates.length > 0
            ? `<div class="crate-chips">
                ${topCrates
                  .map(
                    (c) => `
                  <button type="button" class="crate-chip" data-filter-crate="${escapeHtml(c.crate)}">
                    <span>${escapeHtml(c.crate)}</span>
                    <span class="crate-chip-count">${formatNumber(c.pr_count)} PR</span>
                  </button>
                `
                  )
                  .join('')}
              </div>`
            : `<span class="mono" style="font-size:12px;color:var(--ink-muted)">当日无 Cargo Workspace Crate 修改</span>`
        }
      </div>

      <div class="briefing-subblock">
        <span class="subblock-label mono">伴生 Rust 仓库 · BerriAI/lens</span>
        <div class="lens-mini-row mono">
          <div class="lens-mini-stats">
            <a href="https://github.com/BerriAI/lens" target="_blank" rel="noopener noreferrer" class="lens-mini-link">BerriAI/lens ↗</a>
            <span>合入 ${formatNumber(lensMergedCount)}</span>
            <span>新开 PR ${formatNumber(lensOpenCount)}</span>
          </div>
          ${
            lensRel
              ? `<a href="${escapeHtml(lensRel.url)}" target="_blank" rel="noopener noreferrer" class="inline-pr-link">${escapeHtml(lensRel.tag)}</a>`
              : ''
          }
        </div>
      </div>
    `;

    dom.briefingRust.querySelectorAll('[data-filter-crate]').forEach((btn) => {
      btn.addEventListener('click', () => {
        filterByCrate(btn.getAttribute('data-filter-crate'));
      });
    });
  }

  // ---------- 4A. Custom SVG Trend Chart ----------
  function renderTrendChart() {
    const recentDesc = state.days.slice(0, MAX_TREND_DAYS);
    const series = [...recentDesc].reverse(); // chronological left -> right
    dom.trendTitle.textContent = `近 ${series.length} 日社区与 Rust 趋势`;

    if (series.length === 0) {
      dom.chartTrend.innerHTML = `<div class="chart-empty">暂无历史趋势数据</div>`;
      return;
    }

    const W = 520;
    const H = 292;
    const padL = 36;
    const padR = 12;
    const padT = 30;
    const padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const maxVal = Math.max(...series.map((d) => Number((d.stats && d.stats.merged_prs) || 0)), 1);
    const yMax = niceCeiling(maxVal * 1.15);
    const ticks = [0, 0.25, 0.5, 0.75, 1].map((t) => Math.round(yMax * t));

    const colW = plotW / series.length;
    const barW = Math.min(42, Math.max(12, colW * 0.54));
    const rustBarW = Math.max(8, barW * 0.68);
    const labelStep = series.length > 14 ? 3 : series.length > 8 ? 2 : 1;
    const showTopCounts = series.length <= 10;

    const yFor = (val) => padT + plotH - (Math.max(0, val) / yMax) * plotH;

    // Horizontal reference lines
    const gridLinesSvg = ticks
      .map((tick, idx) => {
        const y = yFor(tick);
        const cls = idx === 0 ? 'trend-baseline' : 'trend-grid-line';
        return `
          <line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" class="${cls}" />
          <text x="${padL - 8}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" class="trend-axis-text">${tick}</text>
        `;
      })
      .join('');

    // Rust trend polyline coordinates
    const linePts = series.map((day, idx) => {
      const rustVal = Number((day.stats && day.stats.rust_total_prs) || 0);
      const cx = padL + colW * idx + colW / 2;
      const cy = yFor(rustVal);
      return `${cx.toFixed(1)},${cy.toFixed(1)}`;
    });

    const colsSvg = series
      .map((day, idx) => {
        const st = day.stats || {};
        const total = Number(st.merged_prs || 0);
        const rust = Number(st.rust_total_prs || 0);
        const rels = Number(st.releases || 0);
        const isSelected = day.date === state.currentDate;

        const xCol = padL + colW * idx;
        const cx = xCol + colW / 2;
        const totalH = total > 0 ? Math.max(3, (total / yMax) * plotH) : 0;
        const totalY = padT + plotH - totalH;
        const rustH = rust > 0 ? Math.max(4, (rust / yMax) * plotH) : 0;
        const rustY = padT + plotH - rustH;

        const showLabel =
          isSelected || idx === 0 || idx === series.length - 1 || idx % labelStep === 0;

        const valLabelY = Math.max(padT - 2, totalY - 6);
        const topCountSvg =
          showTopCounts && total > 0
            ? `<text x="${cx.toFixed(1)}" y="${valLabelY.toFixed(1)}" text-anchor="middle" class="trend-val-label">${total}</text>`
            : '';

        // Release diamond marker cleanly above value label
        const markerY = Math.max(10, (showTopCounts ? valLabelY - 12 : totalY - 10));
        const releaseMarker =
          rels > 0
            ? `<polygon points="${cx.toFixed(1)},${(markerY - 4.5).toFixed(1)} ${(cx + 4.5).toFixed(1)},${markerY.toFixed(1)} ${cx.toFixed(1)},${(markerY + 4.5).toFixed(1)} ${(cx - 4.5).toFixed(1)},${markerY.toFixed(1)}" class="trend-release-marker" />`
            : '';

        return `
          <g class="trend-col ${isSelected ? 'is-selected' : ''}" data-trend-date="${escapeHtml(day.date)}" tabindex="0" role="button" aria-label="${escapeHtml(day.date)}：合入 ${total} PR，Rust ${rust} PR，发布 ${rels} 个版本">
            <rect x="${(xCol + 3).toFixed(1)}" y="4" width="${Math.max(8, colW - 6).toFixed(1)}" height="${H - 8}" rx="5" class="trend-hit-bg" />
            <rect x="${(cx - barW / 2).toFixed(1)}" y="${totalY.toFixed(1)}" width="${barW.toFixed(1)}" height="${totalH.toFixed(1)}" rx="2" class="trend-bar-total" />
            ${
              rust > 0
                ? `<rect x="${(cx - rustBarW / 2).toFixed(1)}" y="${rustY.toFixed(1)}" width="${rustBarW.toFixed(1)}" height="${rustH.toFixed(1)}" rx="1.5" class="trend-bar-rust" />`
                : ''
            }
            ${topCountSvg}
            ${releaseMarker}
            ${
              showLabel
                ? `<text x="${cx.toFixed(1)}" y="${H - 10}" text-anchor="middle" class="trend-axis-text">${escapeHtml(formatShortDate(day.date))}</text>`
                : ''
            }
          </g>
        `;
      })
      .join('');

    const trendLineSvg =
      series.length > 1
        ? `<polyline points="${linePts.join(' ')}" class="trend-rust-line" />`
        : '';

    const sumPrs = series.reduce((acc, d) => acc + Number((d.stats && d.stats.merged_prs) || 0), 0);
    const sumRust = series.reduce((acc, d) => acc + Number((d.stats && d.stats.rust_total_prs) || 0), 0);
    const sumRel = series.reduce((acc, d) => acc + Number((d.stats && d.stats.releases) || 0), 0);
    const rustPct = sumPrs > 0 ? ((sumRust / sumPrs) * 100).toFixed(1) : '0.0';

    dom.chartTrend.innerHTML = `
      <svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="近 ${series.length} 日合入 PR 与 Rust 改动趋势图">
        ${gridLinesSvg}
        ${colsSvg}
        ${trendLineSvg}
      </svg>
      <div class="trend-summary-strip mono">
        <div class="trend-stat-item">
          <span class="trend-stat-label">周期合入 PR</span>
          <span class="trend-stat-val">${formatNumber(sumPrs)}</span>
        </div>
        <div class="trend-stat-item">
          <span class="trend-stat-label">Rust 改动占比</span>
          <span class="trend-stat-val rust">${formatNumber(sumRust)} (${rustPct}%)</span>
        </div>
        <div class="trend-stat-item">
          <span class="trend-stat-label">累计发版</span>
          <span class="trend-stat-val teal">${formatNumber(sumRel)} Rel</span>
        </div>
      </div>
    `;

    const dayByDate = new Map(series.map((d) => [d.date, d]));

    dom.chartTrend.querySelectorAll('[data-trend-date]').forEach((el) => {
      const date = el.getAttribute('data-trend-date');
      const day = dayByDate.get(date);
      if (!day) return;

      const buildTip = () => {
        const st = day.stats || {};
        const isCurrent = date === state.currentDate;
        return `
          <div class="tt-title mono">
            <span>${escapeHtml(date)}</span>
            ${isCurrent ? `<span class="tt-val rust">当前查看</span>` : ''}
          </div>
          <div class="tt-row"><span>合入 PR</span><span class="tt-val mono">${formatNumber(st.merged_prs || 0)} (main ${formatNumber(st.main_prs || 0)})</span></div>
          <div class="tt-row"><span>Rust 总计</span><span class="tt-val rust mono">${formatNumber(st.rust_total_prs || 0)} PR</span></div>
          <div class="tt-row"><span>Workspace / Bridge</span><span class="tt-val mono">${formatNumber(st.rust_workspace_prs || 0)} / ${formatNumber(st.rust_bridge_prs || 0)}</span></div>
          <div class="tt-row"><span>Rust 增删行</span><span class="mono"><span class="tt-val add">+${formatNumber(st.rust_additions || 0)}</span> / <span class="tt-val del">-${formatNumber(st.rust_deletions || 0)}</span></span></div>
          <div class="tt-row"><span>新发 Release</span><span class="tt-val teal mono">${formatNumber(st.releases || 0)}</span></div>
          <div class="tt-foot">${isCurrent ? '当前展示此日期日报' : '点击切换至该日期'}</div>
        `;
      };

      el.addEventListener('mouseenter', (ev) => showTooltip(buildTip(), ev.clientX, ev.clientY));
      el.addEventListener('mousemove', (ev) => positionTooltip(ev.clientX, ev.clientY));
      el.addEventListener('mouseleave', hideTooltip);
      el.addEventListener('focus', () => {
        const rect = el.getBoundingClientRect();
        showTooltip(buildTip(), rect.left + rect.width / 2, rect.top);
      });
      el.addEventListener('blur', hideTooltip);
      el.addEventListener('click', () => {
        if (date !== state.currentDate) selectDate(date);
      });
      el.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          if (date !== state.currentDate) selectDate(date);
        }
      });
    });
  }

  // ---------- 4B. Rust Crates Horizontal SVG Bar Chart ----------
  function renderCratesChart() {
    const crates = Array.isArray(state.report.rust_crates) ? state.report.rust_crates : [];
    const sorted = [...crates]
      .sort(
        (a, b) =>
          (b.pr_count || 0) - (a.pr_count || 0) ||
          (Number(b.additions || 0) + Number(b.deletions || 0)) -
            (Number(a.additions || 0) + Number(a.deletions || 0))
      )
      .slice(0, 10);

    dom.cratesHint.textContent = state.rustFilter.crate
      ? `已筛选: ${state.rustFilter.crate}`
      : sorted.length > 0
        ? `共 ${crates.length} 个 · 点击筛选`
        : '无改动';

    if (sorted.length === 0) {
      dom.chartCrates.innerHTML = `<div class="chart-empty">当日无 <span class="mono">litellm/rust/crates/</span> 改动</div>`;
      return;
    }

    const maxPr = Math.max(...sorted.map((c) => Number(c.pr_count || 0)), 1);

    dom.chartCrates.innerHTML = `
      <div class="hbar-list">
        ${sorted
          .map((c) => {
            const pct = Math.max(4, Math.round((Number(c.pr_count || 0) / maxPr) * 100));
            const isActive = state.rustFilter.crate === c.crate;
            return `
            <button type="button" class="hbar-row ${isActive ? 'is-active' : ''}" data-crate-bar="${escapeHtml(c.crate)}">
              <div class="hbar-main">
                <div class="hbar-label-row">
                  <span class="hbar-name mono" title="${escapeHtml(c.crate)}">${escapeHtml(c.crate)}</span>
                  <span class="hbar-meta mono">
                    <span class="add">+${formatNumber(c.additions || 0)}</span>
                    <span class="del">-${formatNumber(c.deletions || 0)}</span>
                  </span>
                </div>
                <svg class="hbar-svg" viewBox="0 0 200 7" preserveAspectRatio="none" aria-hidden="true">
                  <rect x="0" y="0" width="200" height="7" rx="2" fill="var(--bar-track)"/>
                  <rect x="0" y="0" width="${(pct * 2).toFixed(1)}" height="7" rx="2" fill="var(--rust)" fill-opacity="${isActive ? '1' : '0.86'}"/>
                </svg>
              </div>
              <span class="hbar-count-pill mono">${formatNumber(c.pr_count || 0)}</span>
            </button>
          `;
          })
          .join('')}
      </div>
    `;

    const crateByName = new Map(sorted.map((c) => [c.crate, c]));
    dom.chartCrates.querySelectorAll('[data-crate-bar]').forEach((btn) => {
      const name = btn.getAttribute('data-crate-bar');
      const item = crateByName.get(name);
      if (!item) return;

      const buildTip = () => {
        const prs = (item.pr_numbers || []).slice(0, 8).map((n) => `#${n}`).join(', ');
        const more = (item.pr_numbers || []).length > 8 ? ` 等 ${item.pr_numbers.length} 个` : '';
        return `
          <div class="tt-title mono"><span>${escapeHtml(item.crate)}</span><span class="tt-val rust">${formatNumber(item.pr_count)} PR</span></div>
          <div class="tt-row"><span>代码变更</span><span class="mono"><span class="tt-val add">+${formatNumber(item.additions || 0)}</span> / <span class="tt-val del">-${formatNumber(item.deletions || 0)}</span></span></div>
          ${prs ? `<div class="tt-row"><span>涉及 PR</span><span class="tt-val mono">${escapeHtml(prs + more)}</span></div>` : ''}
          <div class="tt-foot">${state.rustFilter.crate === name ? '点击取消 Crate 筛选' : '点击筛选该 Crate 改动'}</div>
        `;
      };

      btn.addEventListener('mouseenter', (ev) => showTooltip(buildTip(), ev.clientX, ev.clientY));
      btn.addEventListener('mousemove', (ev) => positionTooltip(ev.clientX, ev.clientY));
      btn.addEventListener('mouseleave', hideTooltip);
      btn.addEventListener('click', () => filterByCrate(name));
    });
  }

  // ---------- 4C. Categories Proportional SVG Bar Chart ----------
  function renderCategoriesChart() {
    const rawCats = Array.isArray(state.report.categories) ? state.report.categories : [];
    const sorted = [...rawCats].sort((a, b) => Number(b.count || 0) - Number(a.count || 0));

    if (sorted.length === 0) {
      dom.chartCategories.innerHTML = `<div class="chart-empty">当日无分类统计数据</div>`;
      return;
    }

    const maxCount = Math.max(...sorted.map((c) => Number(c.count || 0)), 1);

    dom.chartCategories.innerHTML = `
      <div class="hbar-list">
        ${sorted
          .map((cat) => {
            const count = Number(cat.count || 0);
            const rustCount = Number(cat.rust_count || 0);
            const totalW = count > 0 ? Math.max(6, (count / maxCount) * 200) : 0;
            const rustW =
              rustCount > 0 && count > 0
                ? Math.min(totalW, Math.max(4, (rustCount / maxCount) * 200))
                : 0;
            const name = cat.name_zh || CATEGORY_FALLBACK_NAMES[cat.id] || cat.id;
            const isActive = state.activeTab === 'features' && state.featuresFilter.theme === cat.id;

            return `
            <button type="button" class="hbar-row ${isActive ? 'is-active' : ''}" data-cat-bar="${escapeHtml(cat.id)}">
              <div class="hbar-main">
                <div class="hbar-label-row">
                  <span class="hbar-name" title="${escapeHtml(name)}">${escapeHtml(name)}</span>
                  ${
                    rustCount > 0
                      ? `<span class="hbar-meta mono"><span class="rust-share">${formatNumber(rustCount)} Rust</span></span>`
                      : ''
                  }
                </div>
                <svg class="hbar-svg" viewBox="0 0 200 7" preserveAspectRatio="none" aria-hidden="true">
                  <rect x="0" y="0" width="200" height="7" rx="2" fill="var(--bar-track)"/>
                  ${totalW > 0 ? `<rect x="0" y="0" width="${totalW.toFixed(1)}" height="7" rx="2" fill="var(--bar-total-active)" fill-opacity="0.72"/>` : ''}
                  ${rustW > 0 ? `<rect x="0" y="0" width="${rustW.toFixed(1)}" height="7" rx="2" fill="var(--rust)"/>` : ''}
                </svg>
              </div>
              <span class="hbar-count-pill mono">${formatNumber(count)}</span>
            </button>
          `;
          })
          .join('')}
      </div>
    `;

    const catById = new Map(sorted.map((c) => [c.id, c]));
    dom.chartCategories.querySelectorAll('[data-cat-bar]').forEach((btn) => {
      const id = btn.getAttribute('data-cat-bar');
      const cat = catById.get(id);
      if (!cat) return;

      const buildTip = () => {
        const name = cat.name_zh || CATEGORY_FALLBACK_NAMES[cat.id] || cat.id;
        const tb = cat.type_breakdown || {};
        const tbStr = Object.entries(tb)
          .filter(([, v]) => Number(v) > 0)
          .sort((a, b) => Number(b[1]) - Number(a[1]))
          .map(([k, v]) => `${k}: ${v}`)
          .join(' · ');
        return `
          <div class="tt-title"><span>${escapeHtml(name)}</span><span class="tt-val mono">${formatNumber(cat.count || 0)} PR</span></div>
          <div class="tt-row"><span>涉及 Rust 改动</span><span class="tt-val rust mono">${formatNumber(cat.rust_count || 0)} PR</span></div>
          ${tbStr ? `<div class="tt-row"><span>类型分布</span><span class="tt-val mono">${escapeHtml(tbStr)}</span></div>` : ''}
          <div class="tt-foot">点击跳转至全量 PR 列表并筛选该领域</div>
        `;
      };

      btn.addEventListener('mouseenter', (ev) => showTooltip(buildTip(), ev.clientX, ev.clientY));
      btn.addEventListener('mousemove', (ev) => positionTooltip(ev.clientX, ev.clientY));
      btn.addEventListener('mouseleave', hideTooltip);
      btn.addEventListener('click', () => filterByCategory(id));
    });
  }

  // ---------- Cross-Chart Filter Actions ----------
  function filterByCrate(crateName) {
    state.rustFilter.crate = state.rustFilter.crate === crateName ? null : crateName;
    if (state.rustFilter.crate) {
      state.rustFilter.tier = 'all';
    }
    switchTab('rust', true);
    renderCratesChart();
  }

  function filterByCategory(catId) {
    state.featuresFilter.theme = state.featuresFilter.theme === catId ? 'all' : catId;
    state.featuresFilter.limit = PAGE_SIZE;
    switchTab('features', true);
    renderCategoriesChart();
  }

  // ---------- Tab Management ----------
  function renderTabCounts() {
    const r = state.report;
    const rustCount = (r.rust_changes || []).length;
    const relCount = (r.releases || []).length;
    const prCount = (r.prs || []).length;
    const comm = r.community || {};
    const communityCount =
      (r.breaking_changes || []).length +
      (r.security_items || []).length +
      (comm.security_advisories || []).length +
      (comm.hot_issues || []).length;

    dom.countRust.textContent = formatNumber(rustCount);
    dom.countReleases.textContent = formatNumber(relCount);
    dom.countFeatures.textContent = formatNumber(prCount);
    dom.countCommunity.textContent = formatNumber(communityCount);
  }

  function switchTab(tabName, scrollIntoView = false) {
    state.activeTab = tabName;
    document.querySelectorAll('.tab-btn').forEach((btn) => {
      const selected = btn.getAttribute('data-tab') === tabName;
      btn.setAttribute('aria-selected', selected ? 'true' : 'false');
    });
    document.querySelectorAll('.tab-panel').forEach((panel) => {
      panel.hidden = panel.id !== `panel-${tabName}`;
    });
    renderActiveTab();
    renderCategoriesChart();
    if (scrollIntoView) {
      const top = dom.workspaceSection.getBoundingClientRect().top + window.scrollY - 72;
      window.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
    }
  }

  function renderActiveTab() {
    if (!state.report) return;
    if (state.activeTab === 'rust') renderRustTab();
    else if (state.activeTab === 'releases') renderReleasesTab();
    else if (state.activeTab === 'features') renderFeaturesTab();
    else if (state.activeTab === 'community') renderCommunityTab();
  }

  // ---------- Tab 1: Rust Deep Dive ----------
  function renderRustTab() {
    const r = state.report;
    const allChanges = Array.isArray(r.rust_changes) ? r.rust_changes : [];
    const tierCounts = {
      all: allChanges.length,
      workspace: allChanges.filter((c) => c.tier === 'workspace').length,
      bridge: allChanges.filter((c) => c.tier === 'bridge').length,
      other: allChanges.filter((c) => c.tier !== 'workspace' && c.tier !== 'bridge').length,
    };

    const tiers = [
      { id: 'all', label: '全部', count: tierCounts.all },
      { id: 'workspace', label: 'Cargo Workspace', count: tierCounts.workspace },
      { id: 'bridge', label: 'Bridge & Router', count: tierCounts.bridge },
      { id: 'other', label: '测试与打包', count: tierCounts.other },
    ];

    dom.rustTierFilters.innerHTML = tiers
      .map(
        (t) => `
        <button type="button" class="filter-chip ${state.rustFilter.tier === t.id ? 'is-active rust-accent' : ''}" data-rust-tier="${t.id}">
          <span>${t.label}</span>
          <span class="chip-num mono">${formatNumber(t.count)}</span>
        </button>
      `
      )
      .join('');

    dom.rustTierFilters.querySelectorAll('[data-rust-tier]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.rustFilter.tier = btn.getAttribute('data-rust-tier');
        renderRustTab();
      });
    });

    // Active crate chip
    if (state.rustFilter.crate) {
      dom.activeCrateSlot.innerHTML = `
        <span class="active-crate-pill mono">
          crate: ${escapeHtml(state.rustFilter.crate)}
          <button type="button" class="active-crate-clear" id="clear-crate-btn" aria-label="清除 Crate 筛选" title="清除 Crate 筛选">×</button>
        </span>
      `;
      $('clear-crate-btn').addEventListener('click', () => {
        state.rustFilter.crate = null;
        renderCratesChart();
        renderRustTab();
      });
    } else {
      dom.activeCrateSlot.innerHTML = '';
    }

    dom.rustSortSelect.value = state.rustFilter.sort;
    dom.rustSearchInput.value = state.rustFilter.query;

    // Filter items
    const q = state.rustFilter.query.trim().toLowerCase();
    let filtered = allChanges.filter((item) => {
      if (state.rustFilter.tier === 'workspace' && item.tier !== 'workspace') return false;
      if (state.rustFilter.tier === 'bridge' && item.tier !== 'bridge') return false;
      if (state.rustFilter.tier === 'other' && (item.tier === 'workspace' || item.tier === 'bridge')) return false;
      if (state.rustFilter.crate && !(item.crates || []).includes(state.rustFilter.crate)) return false;
      if (q) {
        const hay = [
          `#${item.number}`,
          item.title,
          item.summary_zh,
          item.author,
          item.base_ref,
          item.cc_scope,
          ...(item.crates || []),
          ...(item.rust_files || []).map((f) => f.path),
        ]
          .filter(Boolean)
          .join(' ')
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    // Sort items
    const tierRank = { workspace: 0, bridge: 1, other: 2 };
    filtered = [...filtered].sort((a, b) => {
      if (state.rustFilter.sort === 'lines') {
        const aLines = Number(a.rust_additions || 0) + Number(a.rust_deletions || 0);
        const bLines = Number(b.rust_additions || 0) + Number(b.rust_deletions || 0);
        return bLines - aLines;
      }
      if (state.rustFilter.sort === 'recent') {
        return String(b.merged_at || '').localeCompare(String(a.merged_at || ''));
      }
      const tr = (tierRank[a.tier] ?? 2) - (tierRank[b.tier] ?? 2);
      if (tr !== 0) return tr;
      const aLines = Number(a.rust_additions || 0) + Number(a.rust_deletions || 0);
      const bLines = Number(b.rust_additions || 0) + Number(b.rust_deletions || 0);
      return bLines - aLines;
    });

    dom.rustResultsStatus.innerHTML = `
      <span>显示 ${formatNumber(filtered.length)} / ${formatNumber(allChanges.length)} 条 Rust 相关合入 PR</span>
      ${
        state.rustFilter.crate || state.rustFilter.tier !== 'all' || q
          ? `<button type="button" class="text-action-btn" id="reset-rust-filters" style="color:var(--rust)">重置筛选</button>`
          : ''
      }
    `;

    const resetBtn = $('reset-rust-filters');
    if (resetBtn) {
      resetBtn.addEventListener('click', () => {
        state.rustFilter = { tier: 'all', crate: null, sort: state.rustFilter.sort, query: '' };
        renderCratesChart();
        renderRustTab();
      });
    }

    if (filtered.length === 0) {
      dom.rustPrList.innerHTML = `
        <div class="empty-state">
          <p class="empty-state-title">未匹配到符合条件的 Rust 改动</p>
          <span>尝试切换分层筛选或清空关键词后重试。</span>
        </div>
      `;
    } else {
      dom.rustPrList.innerHTML = filtered.map(renderRustPrRow).join('');
      dom.rustPrList.querySelectorAll('[data-inline-crate]').forEach((btn) => {
        btn.addEventListener('click', () => {
          filterByCrate(btn.getAttribute('data-inline-crate'));
        });
      });
    }

    renderLensSection();
  }

  function renderRustPrRow(item) {
    const tierCls = item.tier === 'workspace' ? 'badge-workspace' : item.tier === 'bridge' ? 'badge-bridge' : 'badge-other';
    const tierLabel = TIER_LABELS[item.tier] || TIER_LABELS.other;
    const ccCls = item.cc_type === 'feat' ? 'feat' : item.cc_type === 'perf' ? 'perf' : '';
    const prHref = safeUrl(item.url);
    const hasZh = Boolean(item.summary_zh && item.summary_zh.trim() && item.summary_zh.trim() !== (item.title || '').trim());
    const files = Array.isArray(item.rust_files) ? item.rust_files : [];

    const cratesHtml = (item.crates || [])
      .map((crate) => {
        const isSel = state.rustFilter.crate === crate;
        return `<button type="button" class="crate-tag-btn ${isSel ? 'is-selected' : ''}" data-inline-crate="${escapeHtml(crate)}" title="点击筛选 crate: ${escapeHtml(crate)}">${escapeHtml(crate)}</button>`;
      })
      .join('');

    const filesHtml =
      files.length > 0
        ? `
        <details class="files-details">
          <summary class="files-summary mono">
            <svg class="files-chevron" width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M6 3.5L10.5 8L6 12.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>
            </svg>
            查看 ${formatNumber(files.length)} 个 Rust / 桥接改动文件
          </summary>
          <div class="files-table mono">
            ${files
              .map((f) => {
                const add = Number(f.additions || 0);
                const del = Number(f.deletions || 0);
                const tot = Math.max(1, add + del);
                const addPct = Math.round((add / tot) * 100);
                const delPct = 100 - addPct;
                return `
                <div class="file-item">
                  <span class="file-path">${escapeHtml(f.path)}</span>
                  <span class="file-diff">
                    <span class="diff-stat"><span class="add">+${formatNumber(add)}</span> <span class="del">-${formatNumber(del)}</span></span>
                    <span class="mini-diff-bar" aria-hidden="true">
                      <span class="mini-diff-add" style="width:${addPct}%"></span>
                      <span class="mini-diff-del" style="width:${delPct}%"></span>
                    </span>
                  </span>
                </div>
              `;
              })
              .join('')}
          </div>
        </details>
      `
        : '';

    return `
      <article class="pr-row">
        <div class="pr-row-head">
          <div class="pr-tags">
            <a href="${escapeHtml(prHref)}" target="_blank" rel="noopener noreferrer" class="pr-num mono">#${escapeHtml(item.number)}</a>
            <span class="badge ${tierCls} mono">${tierLabel}</span>
            ${item.base_ref ? `<span class="badge badge-branch mono">${escapeHtml(item.base_ref)}</span>` : ''}
            ${item.cc_type ? `<span class="badge badge-cc ${ccCls} mono">${escapeHtml(item.cc_type)}${item.cc_scope ? `(${escapeHtml(item.cc_scope)})` : ''}</span>` : ''}
            ${item.is_breaking ? `<span class="badge badge-breaking mono">BREAKING</span>` : ''}
            ${cratesHtml}
          </div>
          <div class="pr-metrics mono">
            <span class="diff-stat" title="Rust 改动行数（总计 +${formatNumber(item.total_additions || 0)} / -${formatNumber(item.total_deletions || 0)}）">
              <span class="add">+${formatNumber(item.rust_additions || 0)}</span>
              <span class="del">-${formatNumber(item.rust_deletions || 0)}</span>
            </span>
            ${item.author ? `<span>@${escapeHtml(item.author)}</span>` : ''}
            ${item.merged_at ? `<span>${escapeHtml(formatShanghaiDateTime(item.merged_at, false))}</span>` : ''}
          </div>
        </div>
        <div class="pr-body">
          ${
            hasZh
              ? `<div class="pr-summary-zh"><a href="${escapeHtml(prHref)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.summary_zh)}</a></div>
                 <div class="pr-title-en">${escapeHtml(item.title)}</div>`
              : `<a href="${escapeHtml(prHref)}" target="_blank" rel="noopener noreferrer" class="pr-title-primary">${escapeHtml(item.title)}</a>`
          }
        </div>
        ${filesHtml}
      </article>
    `;
  }

  function renderLensSection() {
    const lens = (state.report && state.report.lens) || {};
    const repo = lens.repo || 'BerriAI/lens';
    const rel = normalizeChannelRelease(lens.latest_release, repo);
    const merged = Array.isArray(lens.merged_prs) ? lens.merged_prs : [];
    const opened = Array.isArray(lens.new_open_prs) ? lens.new_open_prs : [];

    dom.lensSection.innerHTML = `
      <div class="lens-header">
        <div class="lens-title-wrap">
          <h3 class="lens-title mono">伴生 Rust 仓库 · <a href="https://github.com/${escapeHtml(repo)}" target="_blank" rel="noopener noreferrer" class="inline-pr-link">${escapeHtml(repo)} ↗</a></h3>
          <span class="lens-meta">Tracing & Investigation 独立 Rust 引擎</span>
        </div>
        <div class="lens-meta mono">
          ${
            rel
              ? `最新版本 <a href="${escapeHtml(rel.url)}" target="_blank" rel="noopener noreferrer" class="inline-pr-link">${escapeHtml(rel.tag)}</a>${rel.published_at ? ` (${escapeHtml(formatShanghaiDate(rel.published_at))})` : ''}`
              : '暂无版本记录'
          }
        </div>
      </div>
      <div class="lens-grid">
        <div class="lens-block">
          <div class="lens-block-title">
            <span>窗口内合入 PR</span>
            <span class="mono">${formatNumber(merged.length)}</span>
          </div>
          ${
            merged.length > 0
              ? `<ul class="lens-pr-list">
                  ${merged
                    .map(
                      (p) => `
                    <li class="lens-pr-item">
                      <div>
                        <a href="${escapeHtml(safeUrl(p.url))}" target="_blank" rel="noopener noreferrer" class="pr-num mono">#${escapeHtml(p.number)}</a>
                        <span>${escapeHtml(p.title)}</span>
                      </div>
                      <div class="lens-pr-meta mono">
                        ${p.author ? `@${escapeHtml(p.author)}` : ''}
                        ${p.rust_files_count !== undefined ? ` · ${formatNumber(p.rust_files_count)} 个 .rs 文件` : ''}
                        ${p.merged_at ? ` · ${escapeHtml(formatShanghaiDateTime(p.merged_at, false))}` : ''}
                      </div>
                    </li>
                  `
                    )
                    .join('')}
                </ul>`
              : `<div class="lens-pr-meta">该采集窗口内无新合入 PR。</div>`
          }
        </div>

        <div class="lens-block">
          <div class="lens-block-title">
            <span>窗口内新开 Rust PR</span>
            <span class="mono">${formatNumber(opened.length)}</span>
          </div>
          ${
            opened.length > 0
              ? `<ul class="lens-pr-list">
                  ${opened
                    .map(
                      (p) => `
                    <li class="lens-pr-item">
                      <div>
                        <a href="${escapeHtml(safeUrl(p.url))}" target="_blank" rel="noopener noreferrer" class="pr-num mono">#${escapeHtml(p.number)}</a>
                        <span>${escapeHtml(p.title)}</span>
                      </div>
                      <div class="lens-pr-meta mono">
                        ${p.author ? `@${escapeHtml(p.author)}` : ''}
                        ${p.rust_files_count !== undefined ? ` · ${formatNumber(p.rust_files_count)} 个 .rs 文件` : ''}
                        ${p.created_at ? ` · ${escapeHtml(formatShanghaiDateTime(p.created_at, false))}` : ''}
                      </div>
                    </li>
                  `
                    )
                    .join('')}
                </ul>`
              : `<div class="lens-pr-meta">该采集窗口内无新开 PR。</div>`
          }
        </div>
      </div>
    `;
  }

  // ---------- Tab 2: Releases ----------
  function renderReleasesTab() {
    const r = state.report;
    const releases = Array.isArray(r.releases) ? r.releases : [];
    const channels = r.latest_channel_releases || (state.index && state.index.latest_releases) || {};
    const repo = (state.index && state.index.repo) || 'BerriAI/litellm';

    const channelCards = [
      { key: 'stable', label: 'Latest Stable', cls: 'stable', desc: '稳定生产主渠道', data: normalizeChannelRelease(channels.stable, repo) },
      { key: 'lts', label: 'Active LTS', cls: 'lts', desc: '长期支持分支', data: normalizeChannelRelease(channels.lts, repo) },
      { key: 'prerelease', label: 'Latest RC / Pre', cls: 'rc', desc: '候选预发布版本', data: normalizeChannelRelease(channels.prerelease, repo) },
    ];

    const snapshotHtml = `
      <div class="channel-snapshot-grid">
        ${channelCards
          .map((c) =>
            c.data
              ? `
            <a href="${escapeHtml(c.data.url)}" target="_blank" rel="noopener noreferrer" class="channel-card">
              <div class="channel-card-top">
                <span class="channel-kind ${c.cls} mono">${c.label}</span>
                <span class="channel-card-date mono">${escapeHtml(c.data.published_at ? formatShanghaiDate(c.data.published_at) : '')}</span>
              </div>
              <div class="channel-card-tag mono">${escapeHtml(c.data.tag)}</div>
              <div class="channel-card-date">${c.desc} · GitHub Releases ↗</div>
            </a>
          `
              : `
            <div class="channel-card">
              <div class="channel-card-top"><span class="channel-kind ${c.cls} mono">${c.label}</span></div>
              <div class="channel-card-tag mono" style="color:var(--ink-muted)">—</div>
              <div class="channel-card-date">${c.desc}</div>
            </div>
          `
          )
          .join('')}
      </div>
    `;

    const channelBadgeMap = {
      stable: { cls: 'stable', label: 'Stable' },
      lts: { cls: 'lts', label: 'LTS' },
      rc: { cls: 'rc', label: 'RC' },
      dev: { cls: 'dev', label: 'Dev' },
    };

    const releasesHtml =
      releases.length === 0
        ? `
        <div class="empty-state">
          <p class="empty-state-title">${escapeHtml(r.date)} 采集窗口内无新版本发布</p>
          <span>上方已列出当前各渠道最新可用版本，可点击直达 GitHub Releases 页面。</span>
        </div>
      `
        : `
        <div class="releases-list">
          ${releases
            .map((rel) => {
              const ch = channelBadgeMap[rel.channel] || (rel.prerelease ? channelBadgeMap.rc : channelBadgeMap.stable);
              const actions = Array.isArray(rel.action_required) ? rel.action_required : [];
              const highlights = Array.isArray(rel.highlights) ? rel.highlights : [];
              const relUrl = safeUrl(rel.url);

              return `
              <article class="release-entry">
                <header class="release-entry-head">
                  <div class="release-identity">
                    <span class="channel-kind ${ch.cls} mono">${ch.label}</span>
                    <h3 class="release-tag-title mono">${escapeHtml(rel.name || rel.tag)}</h3>
                    ${rel.pr_count ? `<span class="badge badge-branch mono">${formatNumber(rel.pr_count)} PRs</span>` : ''}
                  </div>
                  <div class="release-meta-right mono">
                    ${rel.published_at ? `<span>${escapeHtml(formatShanghaiDateTime(rel.published_at, true))} UTC+8</span>` : ''}
                    <a href="${escapeHtml(relUrl)}" target="_blank" rel="noopener noreferrer" class="release-ext-btn">GitHub Release ↗</a>
                  </div>
                </header>

                ${
                  actions.length > 0
                    ? `
                  <div class="action-callout">
                    <div class="action-callout-head">
                      <span class="action-callout-title">Action Required / 升级必读（${actions.length}）</span>
                    </div>
                    <ul class="action-callout-list">
                      ${actions.map((a) => `<li>${linkifyRefs(a)}</li>`).join('')}
                    </ul>
                  </div>
                `
                    : ''
                }

                ${rel.summary_zh ? `<p class="release-summary">${linkifyRefs(rel.summary_zh)}</p>` : ''}

                ${
                  highlights.length > 0
                    ? `
                  <details class="highlights-details" ${highlights.length <= 10 ? 'open' : ''}>
                    <summary class="files-summary mono">
                      <svg class="files-chevron" width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                        <path d="M6 3.5L10.5 8L6 12.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>
                      </svg>
                      版本亮点与变更条目（${formatNumber(highlights.length)}）
                    </summary>
                    <ul class="highlights-list">
                      ${highlights.map((h) => `<li>${linkifyRefs(h)}</li>`).join('')}
                    </ul>
                  </details>
                `
                    : ''
                }
              </article>
            `;
            })
            .join('')}
        </div>
      `;

    dom.releasesContent.innerHTML = snapshotHtml + releasesHtml;
  }

  // ---------- Tab 3: All Features / PR Browser ----------
  function renderFeaturesTab() {
    const r = state.report;
    const allPrs = Array.isArray(r.prs) ? r.prs : [];
    const cats = Array.isArray(r.categories) ? r.categories : [];
    const catNameMap = new Map(cats.map((c) => [c.id, c.name_zh || CATEGORY_FALLBACK_NAMES[c.id] || c.id]));

    // Theme filter chips
    const sortedCats = [...cats].sort((a, b) => Number(b.count || 0) - Number(a.count || 0));
    const themeOptions = [{ id: 'all', name_zh: '全部领域', count: allPrs.length }, ...sortedCats];

    dom.featuresThemeFilters.innerHTML = themeOptions
      .map((t) => {
        const label = t.name_zh || CATEGORY_FALLBACK_NAMES[t.id] || t.id;
        return `
        <button type="button" class="filter-chip ${state.featuresFilter.theme === t.id ? 'is-active' : ''}" data-feat-theme="${escapeHtml(t.id)}">
          <span>${escapeHtml(label)}</span>
          <span class="chip-num mono">${formatNumber(t.count || 0)}</span>
        </button>
      `;
      })
      .join('');

    dom.featuresThemeFilters.querySelectorAll('[data-feat-theme]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.featuresFilter.theme = btn.getAttribute('data-feat-theme');
        state.featuresFilter.limit = PAGE_SIZE;
        renderCategoriesChart();
        renderFeaturesTab();
      });
    });

    // CC type filters
    const ccGroups = [
      { id: 'all', label: '全部类型' },
      { id: 'feat', label: 'feat' },
      { id: 'fix', label: 'fix' },
      { id: 'perf', label: 'perf' },
      { id: 'build_ci', label: 'build / ci' },
      { id: 'other', label: 'test / chore / 其他' },
    ];

    dom.featuresCcFilters.innerHTML = ccGroups
      .map(
        (g) => `
        <button type="button" class="filter-chip ${state.featuresFilter.cc === g.id ? 'is-active' : ''}" data-feat-cc="${g.id}">
          <span class="${g.id !== 'all' ? 'mono' : ''}">${g.label}</span>
        </button>
      `
      )
      .join('');

    dom.featuresCcFilters.querySelectorAll('[data-feat-cc]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.featuresFilter.cc = btn.getAttribute('data-feat-cc');
        state.featuresFilter.limit = PAGE_SIZE;
        renderFeaturesTab();
      });
    });

    dom.featuresRustOnly.checked = state.featuresFilter.rustOnly;
    dom.featuresSearchInput.value = state.featuresFilter.query;

    // Theme highlights box when a specific theme is selected
    const activeCat =
      state.featuresFilter.theme !== 'all'
        ? cats.find((c) => c.id === state.featuresFilter.theme)
        : null;

    if (activeCat && Array.isArray(activeCat.highlights_zh) && activeCat.highlights_zh.length > 0) {
      dom.featuresHighlightsSlot.innerHTML = `
        <div class="theme-highlights-box">
          <h3 class="theme-highlights-title">${escapeHtml(activeCat.name_zh || activeCat.id)} · 核心亮点</h3>
          <ul class="theme-highlights-list">
            ${activeCat.highlights_zh.map((h) => `<li>${linkifyRefs(h)}</li>`).join('')}
          </ul>
        </div>
      `;
    } else {
      dom.featuresHighlightsSlot.innerHTML = '';
    }

    // Filter PRs
    const q = state.featuresFilter.query.trim().toLowerCase();
    const filtered = allPrs.filter((pr) => {
      if (state.featuresFilter.theme !== 'all' && pr.category !== state.featuresFilter.theme) return false;
      if (state.featuresFilter.rustOnly && !pr.rust_tier) return false;
      const cc = (pr.cc_type || '').toLowerCase();
      if (state.featuresFilter.cc === 'feat' && cc !== 'feat') return false;
      if (state.featuresFilter.cc === 'fix' && cc !== 'fix') return false;
      if (state.featuresFilter.cc === 'perf' && cc !== 'perf') return false;
      if (state.featuresFilter.cc === 'build_ci' && cc !== 'build' && cc !== 'ci') return false;
      if (state.featuresFilter.cc === 'other' && ['feat', 'fix', 'perf', 'build', 'ci'].includes(cc)) return false;
      if (q) {
        const hay = [
          `#${pr.number}`,
          pr.title,
          pr.summary_zh,
          pr.author,
          pr.base_ref,
          pr.cc_type,
          pr.cc_scope,
          ...(pr.crates || []),
        ]
          .filter(Boolean)
          .join(' ')
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const visible = filtered.slice(0, state.featuresFilter.limit);
    const hasFilter =
      state.featuresFilter.theme !== 'all' ||
      state.featuresFilter.cc !== 'all' ||
      state.featuresFilter.rustOnly ||
      Boolean(q);

    dom.featuresResultsStatus.innerHTML = `
      <span>显示 ${formatNumber(visible.length)} / 匹配 ${formatNumber(filtered.length)} 条（当日总计 ${formatNumber(allPrs.length)} 条 PR）</span>
      ${hasFilter ? `<button type="button" class="text-action-btn" id="reset-features-filters" style="color:var(--rust)">重置筛选</button>` : ''}
    `;

    const resetBtn = $('reset-features-filters');
    if (resetBtn) {
      resetBtn.addEventListener('click', () => {
        state.featuresFilter = { theme: 'all', cc: 'all', rustOnly: false, query: '', limit: PAGE_SIZE };
        renderCategoriesChart();
        renderFeaturesTab();
      });
    }

    if (filtered.length === 0) {
      dom.featuresPrList.innerHTML = `
        <div class="empty-state">
          <p class="empty-state-title">没有符合条件的 PR 记录</p>
          <span>可尝试放宽领域、类型或关键词筛选条件。</span>
        </div>
      `;
      dom.featuresPagination.innerHTML = '';
      return;
    }

    dom.featuresPrList.innerHTML = visible
      .map((pr) => renderGeneralPrRow(pr, catNameMap))
      .join('');

    // Pagination bar
    if (visible.length < filtered.length) {
      const remaining = filtered.length - visible.length;
      const nextChunk = Math.min(PAGE_SIZE, remaining);
      dom.featuresPagination.innerHTML = `
        <span class="mono" style="font-size:12px;color:var(--ink-muted)">已展示 1–${formatNumber(visible.length)}，剩余 ${formatNumber(remaining)} 条</span>
        <div class="pagination-actions">
          <button type="button" class="btn-secondary" id="load-more-prs-btn">加载更多 (+${formatNumber(nextChunk)})</button>
          <button type="button" class="btn-secondary" id="show-all-prs-btn">展开全部 (${formatNumber(filtered.length)})</button>
        </div>
      `;
      $('load-more-prs-btn').addEventListener('click', () => {
        state.featuresFilter.limit += PAGE_SIZE;
        renderFeaturesTab();
      });
      $('show-all-prs-btn').addEventListener('click', () => {
        state.featuresFilter.limit = filtered.length;
        renderFeaturesTab();
      });
    } else {
      dom.featuresPagination.innerHTML = '';
    }
  }

  function renderGeneralPrRow(pr, catNameMap) {
    const prHref = safeUrl(pr.url);
    const ccCls = pr.cc_type === 'feat' ? 'feat' : pr.cc_type === 'perf' ? 'perf' : '';
    const catLabel = catNameMap.get(pr.category) || CATEGORY_FALLBACK_NAMES[pr.category] || pr.category || '';
    const hasZh = Boolean(pr.summary_zh && pr.summary_zh.trim() && pr.summary_zh.trim() !== (pr.title || '').trim());

    let rustBadge = '';
    if (pr.rust_tier === 'workspace') {
      rustBadge = `<span class="badge badge-workspace mono">Rust Workspace</span>`;
    } else if (pr.rust_tier === 'bridge') {
      rustBadge = `<span class="badge badge-bridge mono">Rust Bridge</span>`;
    } else if (pr.rust_tier) {
      rustBadge = `<span class="badge badge-other mono">Rust</span>`;
    }

    return `
      <article class="pr-row">
        <div class="pr-row-head">
          <div class="pr-tags">
            <a href="${escapeHtml(prHref)}" target="_blank" rel="noopener noreferrer" class="pr-num mono">#${escapeHtml(pr.number)}</a>
            ${pr.base_ref ? `<span class="badge badge-branch mono">${escapeHtml(pr.base_ref)}</span>` : ''}
            ${pr.cc_type ? `<span class="badge badge-cc ${ccCls} mono">${escapeHtml(pr.cc_type)}${pr.cc_scope ? `(${escapeHtml(pr.cc_scope)})` : ''}</span>` : ''}
            ${catLabel ? `<span class="badge badge-category">${escapeHtml(catLabel)}</span>` : ''}
            ${rustBadge}
            ${pr.is_breaking ? `<span class="badge badge-breaking mono">BREAKING</span>` : ''}
            ${pr.is_security ? `<span class="badge badge-security mono">SECURITY</span>` : ''}
          </div>
          <div class="pr-metrics mono">
            <span class="diff-stat">
              <span class="add">+${formatNumber(pr.additions || 0)}</span>
              <span class="del">-${formatNumber(pr.deletions || 0)}</span>
            </span>
            ${pr.changed_files ? `<span>${formatNumber(pr.changed_files)}f</span>` : ''}
            ${pr.author ? `<span>@${escapeHtml(pr.author)}</span>` : ''}
            ${pr.merged_at ? `<span>${escapeHtml(formatShanghaiDateTime(pr.merged_at, false))}</span>` : ''}
          </div>
        </div>
        <div class="pr-body">
          ${
            hasZh
              ? `<div class="pr-summary-zh"><a href="${escapeHtml(prHref)}" target="_blank" rel="noopener noreferrer">${escapeHtml(pr.summary_zh)}</a></div>
                 <div class="pr-title-en">${escapeHtml(pr.title)}</div>`
              : `<a href="${escapeHtml(prHref)}" target="_blank" rel="noopener noreferrer" class="pr-title-primary">${escapeHtml(pr.title)}</a>`
          }
        </div>
      </article>
    `;
  }

  // ---------- Tab 4: Security, Breaking & Community ----------
  function renderCommunityTab() {
    const r = state.report;
    const breaking = Array.isArray(r.breaking_changes) ? r.breaking_changes : [];
    const security = Array.isArray(r.security_items) ? r.security_items : [];
    const comm = r.community || {};
    const advisories = Array.isArray(comm.security_advisories) ? comm.security_advisories : [];
    const hotIssues = Array.isArray(comm.hot_issues) ? comm.hot_issues : [];
    const discussions = Array.isArray(comm.discussions) ? comm.discussions : [];

    const breakingHtml = `
      <section class="community-block">
        <div class="community-block-head">
          <h3 class="community-block-title amber">破坏性变更 · Breaking Changes</h3>
          <span class="mono" style="font-size:12px;color:var(--ink-muted)">${formatNumber(breaking.length)} 项</span>
        </div>
        ${
          breaking.length > 0
            ? `<div class="notice-list">
                ${breaking
                  .map(
                    (b) => `
                  <article class="notice-row amber">
                    <div class="notice-row-head mono">
                      ${
                        b.number > 0
                          ? `<a href="${escapeHtml(safeUrl(b.url))}" target="_blank" rel="noopener noreferrer" class="pr-num">#${escapeHtml(b.number)}</a>`
                          : b.url
                            ? `<a href="${escapeHtml(safeUrl(b.url))}" target="_blank" rel="noopener noreferrer" class="pr-num">${escapeHtml(b.base_ref || 'Release')}</a>`
                            : ''
                      }
                      ${b.base_ref ? `<span class="badge badge-branch">${escapeHtml(b.base_ref)}</span>` : ''}
                      ${b.source ? `<span class="badge badge-breaking">${escapeHtml(b.source)}</span>` : ''}
                    </div>
                    ${
                      b.summary_zh && b.summary_zh !== b.title
                        ? `<div class="pr-summary-zh"><a href="${escapeHtml(safeUrl(b.url))}" target="_blank" rel="noopener noreferrer">${escapeHtml(b.summary_zh)}</a></div>
                           <div class="pr-title-en">${linkifyRefs(b.title)}</div>`
                        : `<div class="pr-title-primary">${linkifyRefs(b.title || b.summary_zh)}</div>`
                    }
                  </article>
                `
                  )
                  .join('')}
              </div>`
            : `<div class="empty-state">当日未检测到破坏性变更。</div>`
        }
      </section>
    `;

    const securityHtml = `
      <section class="community-block">
        <div class="community-block-head">
          <h3 class="community-block-title crimson">安全修复与安全公告 · Security</h3>
          <span class="mono" style="font-size:12px;color:var(--ink-muted)">${formatNumber(security.length)} 修复 · ${formatNumber(advisories.length)} 公告</span>
        </div>
        ${
          advisories.length > 0
            ? `<div class="notice-list">
                ${advisories
                  .map((adv) => {
                    const url = safeUrl(adv.url || adv.html_url);
                    const id = adv.ghsa_id || adv.cve_id || 'GHSA';
                    const sev = adv.severity ? String(adv.severity).toUpperCase() : '';
                    return `
                    <article class="notice-row crimson">
                      <div class="notice-row-head mono">
                        <a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer" class="pr-num" style="color:var(--crimson)">${escapeHtml(id)}</a>
                        ${sev ? `<span class="badge badge-security">${escapeHtml(sev)}</span>` : ''}
                        ${adv.published_at ? `<span style="color:var(--ink-muted)">${escapeHtml(formatShanghaiDate(adv.published_at))}</span>` : ''}
                      </div>
                      <a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer" class="pr-title-primary">${escapeHtml(adv.summary || adv.title || id)}</a>
                    </article>
                  `;
                  })
                  .join('')}
              </div>`
            : ''
        }
        ${
          security.length > 0
            ? `<div class="notice-list">
                ${security
                  .map(
                    (s) => `
                  <article class="notice-row crimson">
                    <div class="notice-row-head mono">
                      <a href="${escapeHtml(safeUrl(s.url))}" target="_blank" rel="noopener noreferrer" class="pr-num" style="color:var(--crimson)">#${escapeHtml(s.number)}</a>
                      ${s.base_ref ? `<span class="badge badge-branch">${escapeHtml(s.base_ref)}</span>` : ''}
                      ${s.kind ? `<span class="badge badge-security">${escapeHtml(SECURITY_KIND_LABELS[s.kind] || s.kind)}</span>` : ''}
                    </div>
                    ${
                      s.summary_zh && s.summary_zh !== s.title
                        ? `<div class="pr-summary-zh"><a href="${escapeHtml(safeUrl(s.url))}" target="_blank" rel="noopener noreferrer">${escapeHtml(s.summary_zh)}</a></div>
                           <div class="pr-title-en">${escapeHtml(s.title)}</div>`
                        : `<a href="${escapeHtml(safeUrl(s.url))}" target="_blank" rel="noopener noreferrer" class="pr-title-primary">${escapeHtml(s.title)}</a>`
                    }
                  </article>
                `
                  )
                  .join('')}
              </div>`
            : advisories.length === 0
              ? `<div class="empty-state">当日无新增安全修复或 GHSA 公告。</div>`
              : ''
        }
      </section>
    `;

    const issuesHtml = `
      <section class="community-block">
        <div class="community-block-head">
          <h3 class="community-block-title">高优与热议 Issue</h3>
          <span class="mono" style="font-size:12px;color:var(--ink-muted)">新建 ${formatNumber(comm.issues_created || 0)} · 更新 ${formatNumber(comm.issues_updated || 0)}</span>
        </div>
        ${
          hotIssues.length > 0
            ? `<div>
                ${hotIssues
                  .map((iss) => {
                    const p = String(iss.priority || '').toLowerCase();
                    const pCls = p.includes('p0') ? 'priority-p0' : p.includes('p1') ? 'priority-p1' : 'badge-branch';
                    const stCls = String(iss.state || '').toLowerCase() === 'open' ? 'state-open' : 'state-closed';
                    const hasZh = Boolean(iss.summary_zh && iss.summary_zh !== iss.title);
                    return `
                    <article class="issue-row">
                      <div class="issue-meta mono">
                        <a href="${escapeHtml(safeUrl(iss.url))}" target="_blank" rel="noopener noreferrer" class="pr-num">#${escapeHtml(iss.number)}</a>
                        ${iss.state ? `<span class="badge ${stCls}">${escapeHtml(iss.state)}</span>` : ''}
                        ${iss.priority ? `<span class="badge ${pCls}">${escapeHtml(iss.priority)}</span>` : ''}
                        <span>${formatNumber(iss.comments || 0)} 条评论</span>
                        ${iss.updated_at ? `<span>${escapeHtml(formatShanghaiDateTime(iss.updated_at, false))}</span>` : ''}
                      </div>
                      ${
                        hasZh
                          ? `<div class="pr-summary-zh"><a href="${escapeHtml(safeUrl(iss.url))}" target="_blank" rel="noopener noreferrer">${escapeHtml(iss.summary_zh)}</a></div>
                             <div class="pr-title-en">${escapeHtml(iss.title)}</div>`
                          : `<a href="${escapeHtml(safeUrl(iss.url))}" target="_blank" rel="noopener noreferrer" class="pr-title-primary">${escapeHtml(iss.title)}</a>`
                      }
                    </article>
                  `;
                  })
                  .join('')}
              </div>`
            : `<div class="empty-state">当日暂无重点跟踪的 P0/P1 或高讨论 Issue。</div>`
        }
      </section>
    `;

    const discussionsHtml = `
      <section class="community-block">
        <div class="community-block-head">
          <h3 class="community-block-title">社区讨论与公告 · Discussions</h3>
          <span class="mono" style="font-size:12px;color:var(--ink-muted)">${formatNumber(discussions.length)} 条</span>
        </div>
        ${
          discussions.length > 0
            ? `<div>
                ${discussions
                  .map(
                    (d) => `
                  <article class="issue-row">
                    <div class="issue-meta mono">
                      <a href="${escapeHtml(safeUrl(d.url))}" target="_blank" rel="noopener noreferrer" class="pr-num">#${escapeHtml(d.number)}</a>
                      ${d.category ? `<span class="badge badge-category">${escapeHtml(d.category)}</span>` : ''}
                      <span>${formatNumber(d.comments || 0)} 回复</span>
                      ${d.updated_at ? `<span>${escapeHtml(formatShanghaiDateTime(d.updated_at, false))}</span>` : ''}
                    </div>
                    <a href="${escapeHtml(safeUrl(d.url))}" target="_blank" rel="noopener noreferrer" class="pr-title-primary">${escapeHtml(d.title)}</a>
                  </article>
                `
                  )
                  .join('')}
              </div>`
            : `<div class="empty-state">近期无活跃社区讨论更新。</div>`
        }
      </section>
    `;

    dom.communityContent.innerHTML = `
      <div class="community-layout">
        <div class="community-grid-2">
          ${breakingHtml}
          ${securityHtml}
        </div>
        <div class="community-grid-2">
          ${issuesHtml}
          ${discussionsHtml}
        </div>
      </div>
    `;
  }

  // ---------- Footer ----------
  function renderFooter() {
    const r = state.report;
    const gen = formatShanghaiDateTime(r.generated_at || (state.index && state.index.generated_at), true);
    dom.footerMeta.textContent = `LiteLLM 社区每日雷达 · 报告生成于 ${gen} UTC+8 · 已归档 ${state.days.length} 天`;
  }

  // ---------- Event Wiring ----------
  function bindEvents() {
    dom.dateSelect.addEventListener('change', (ev) => {
      if (ev.target.value) selectDate(ev.target.value);
    });

    dom.prevDayBtn.addEventListener('click', () => navigateDay(1));
    dom.nextDayBtn.addEventListener('click', () => navigateDay(-1));

    document.querySelectorAll('.tab-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        switchTab(btn.getAttribute('data-tab'), false);
      });
    });

    dom.rustSortSelect.addEventListener('change', (ev) => {
      state.rustFilter.sort = ev.target.value;
      renderRustTab();
    });

    dom.rustSearchInput.addEventListener('input', (ev) => {
      state.rustFilter.query = ev.target.value;
      renderRustTab();
    });

    dom.featuresRustOnly.addEventListener('change', (ev) => {
      state.featuresFilter.rustOnly = ev.target.checked;
      state.featuresFilter.limit = PAGE_SIZE;
      renderFeaturesTab();
    });

    dom.featuresSearchInput.addEventListener('input', (ev) => {
      state.featuresFilter.query = ev.target.value;
      state.featuresFilter.limit = PAGE_SIZE;
      renderFeaturesTab();
    });

    // Global keyboard shortcuts (Left/Right date switch, / to focus search)
    document.addEventListener('keydown', (ev) => {
      const tag = (ev.target && ev.target.tagName) || '';
      const isEditing = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (ev.target && ev.target.isContentEditable);
      if (isEditing || ev.metaKey || ev.ctrlKey || ev.altKey) return;

      if (ev.key === 'ArrowLeft') {
        if (!dom.prevDayBtn.disabled) {
          ev.preventDefault();
          navigateDay(1);
        }
      } else if (ev.key === 'ArrowRight') {
        if (!dom.nextDayBtn.disabled) {
          ev.preventDefault();
          navigateDay(-1);
        }
      } else if (ev.key === '/') {
        if (state.activeTab === 'rust') {
          ev.preventDefault();
          dom.rustSearchInput.focus();
        } else if (state.activeTab === 'features') {
          ev.preventDefault();
          dom.featuresSearchInput.focus();
        }
      }
    });

    window.addEventListener('scroll', hideTooltip, { passive: true });
  }

  function navigateDay(delta) {
    const idx = state.days.findIndex((d) => d.date === state.currentDate);
    const nextIdx = idx + delta;
    if (nextIdx >= 0 && nextIdx < state.days.length) {
      selectDate(state.days[nextIdx].date);
    }
  }

  // ---------- Initialize ----------
  initTheme();
  bindEvents();
  bootstrap();
})();
